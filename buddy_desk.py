"""The desk panel: a few buttons on the screen that ask Home Assistant to do things on the desk.

Today there are three, all about the computer next to the Pi: wake the PC (Wake-on-LAN), switch the monitor to the PC and
switch it back to the Mac. Buddy does none of that itself. A tap POSTs to one Home Assistant webhook with the button's
name, and an automation there does the work (docs/features/desk.md):

    {"accion": "prender_pc"}    wake the PC
    {"accion": "monitor_pc"}    monitor input to the PC
    {"accion": "monitor_mac"}   monitor input to the Mac

Buddy keeps no Home Assistant token: a webhook id only fires that one automation, and the automation only knows these
three names. Whoever takes the SD card can, at worst, wake the PC or flip the monitor.

Everything comes from one file on the Pi (`--desk`, default ~/.config/claude-buddy/desk.json, 0600), never from a request:

    {"webhook": "http://192.168.1.20:8123/api/webhook/<long random id>",
     "buttons": ["prender_pc", "monitor_pc", "monitor_mac"]}   optional: which buttons, in this order (default all)

Rules this module keeps:
- The page can only name a button from BUTTONS that the file turned on. Nothing else in a request reaches Home Assistant.
- One request per tap, in the background, 3 s timeout, no retries. The page learns how it went through the view.
- The same button again within COOLDOWN_S is not sent twice (a bounce of the finger must not wake the PC twice or flip
  the monitor back and forth).
- The webhook URL holds a secret (its id): it is never printed or logged; lines name only the host.
- No redirects and no proxies from the environment: Buddy talks to the address in the file and nowhere else.
"""
import asyncio
import json
import logging
import os
import re
import stat
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlsplit

log = logging.getLogger("buddy.desk")

BUTTONS = ("prender_pc", "monitor_pc", "monitor_mac")  # the only names that ever leave the Pi
TIMEOUT_S = 3.0
COOLDOWN_S = 4.0  # the same button again this soon is a bounce, not a second wish
SHOW_S = 8.0  # how long the view keeps the last tap's outcome for the page
MIN_ID_CHARS = 16  # the webhook id is the password: HA asks nothing else
WEBHOOK_PATH = "/api/webhook/"
ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
CONFIG_NAME = "desk.json"

SENDING, SENT, FAILED = "sending", "sent", "failed"


def default_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "claude-buddy" / CONFIG_NAME


@dataclass(frozen=True)
class DeskConfig:
    webhook: str
    buttons: Tuple[str, ...] = BUTTONS

    @property
    def host(self) -> str:
        """What may be said about the webhook: host and port, never the id."""
        return urlsplit(self.webhook).netloc

    def __repr__(self) -> str:  # the URL holds the secret id: keep it out of any traceback or debug print
        return f"DeskConfig(host={self.host!r}, buttons={self.buttons!r})"


def parse_config(data: Any) -> DeskConfig:
    """The panel's settings from the decoded JSON of desk.json. ValueError (in Spanish, without the id) when they are wrong."""
    if not isinstance(data, dict):
        raise ValueError("tiene que ser un objeto JSON con webhook y, si querés, buttons")
    unknown = sorted(set(data) - {"webhook", "buttons"})
    if unknown:
        raise ValueError(f"no conozco {', '.join(unknown)} (solo webhook y buttons)")
    url = data.get("webhook")
    if not isinstance(url, str) or not url.strip():
        raise ValueError("falta webhook (la URL del webhook de Home Assistant)")
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("webhook tiene que ser una URL http:// o https:// con su host")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("webhook no lleva usuario, contraseña, ?consulta ni #fragmento")
    if not parts.path.startswith(WEBHOOK_PATH):
        raise ValueError(f"webhook tiene que ser una URL {WEBHOOK_PATH}<id> de Home Assistant")
    webhook_id = parts.path[len(WEBHOOK_PATH):]
    if not ID_RE.match(webhook_id):
        raise ValueError("el id del webhook solo lleva letras, números, - y _")
    if len(webhook_id) < MIN_ID_CHARS:
        raise ValueError(f"el id del webhook es la contraseña: usá uno de al menos {MIN_ID_CHARS} caracteres al azar "
                         "(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')")
    buttons = data.get("buttons", list(BUTTONS))
    if not isinstance(buttons, list) or not buttons or not all(isinstance(b, str) for b in buttons):
        raise ValueError(f"buttons es una lista con algunos de {', '.join(BUTTONS)}")
    strange = [b for b in buttons if b not in BUTTONS]
    if strange:
        raise ValueError(f"no conozco el botón {', '.join(strange)} (solo {', '.join(BUTTONS)})")
    if len(set(buttons)) != len(buttons):
        raise ValueError("buttons repite un botón")
    return DeskConfig(webhook=url, buttons=tuple(buttons))


def load_config(spec: str) -> Tuple[Optional[DeskConfig], str, str]:
    """`--desk`: off, auto or a file. Returns (config, complaint, style). No config and no complaint: the panel is off and
    there is nothing to say (auto with no file). A world-readable file is a warning, not a stop."""
    if spec == "off":
        return None, "", ""
    path = default_config_path() if spec == "auto" else Path(spec).expanduser()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if spec == "auto":
            return None, "", ""
        return None, f"Escritorio apagado: no existe {path}", "33"
    except OSError as exc:
        return None, f"Escritorio apagado: no pude leer {path}: {exc.strerror or exc}", "33"
    try:
        config = parse_config(json.loads(text))
    except json.JSONDecodeError as exc:
        return None, f"Escritorio apagado: {path} no es JSON válido (línea {exc.lineno})", "33"
    except ValueError as exc:
        return None, f"Escritorio apagado: {path}: {exc}", "33"
    warning = ""
    try:
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            warning = f"{path} lo puede leer cualquier usuario del Pi y lleva el id del webhook: chmod 600 {path}"
    except OSError:
        pass
    return config, warning, "33" if warning else ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # a 3xx is an answer, not an address to follow


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def post_webhook(url: str, payload: Dict[str, Any], timeout: float = TIMEOUT_S) -> int:
    """One POST, JSON body. Returns the HTTP status; raises OSError (URLError, timeout) when nothing answered."""
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json"})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code


class DeskPanel:
    """The buttons the screen shows and what happened with the last tap.

    `press(name)` is what a tap does (from POST /desk): it checks the name, starts the request in the background and
    returns at once with "sending", "busy" (same button inside COOLDOWN_S) or raises ValueError for a name that is not
    on. `on_change` is called when the outcome is known, so the screen can redraw. `post(url, payload)` does the request
    in a worker thread; tests pass their own."""

    def __init__(self, config: DeskConfig, *, post: Callable[[str, Dict[str, Any]], int] = post_webhook,
                 clock: Callable[[], float] = time.monotonic,
                 notice: Optional[Callable[[str], None]] = None) -> None:
        self.config = config
        self._post = post
        self._clock = clock
        self._notice = notice
        self._listeners: list = []
        self._last: Optional[Dict[str, Any]] = None  # {"button", "state", "at"} of the last tap
        self._pressed: Dict[str, float] = {}  # button -> when it was last sent, on self._clock
        self._tasks: set = set()
        self._failing = False  # one line when it starts failing, one when it works again
        self.sends = 0  # requests made, for the tests

    def subscribe(self, fn: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(fn)
        return lambda: self._listeners.remove(fn) if fn in self._listeners else None

    def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()

    def view(self) -> Dict[str, Any]:
        """What the page needs: the buttons in order and, for SHOW_S after a tap, how it went (age in whole seconds)."""
        out: Dict[str, Any] = {"buttons": list(self.config.buttons), "last": None}
        last = self._last
        if last is not None:
            age = self._clock() - last["at"]
            if last["state"] == SENDING or age < SHOW_S:
                out["last"] = {"button": last["button"], "state": last["state"], "age": int(max(0.0, age))}
        return out

    def press(self, name: str) -> str:
        if name not in self.config.buttons:
            raise ValueError("that button is not on")
        now = self._clock()
        before = self._pressed.get(name)
        if before is not None and now - before < COOLDOWN_S:
            return "busy"
        self._pressed[name] = now
        self._last = {"button": name, "state": SENDING, "at": now}
        loop = asyncio.get_running_loop()
        task = loop.create_task(self._send(name, now))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        self._changed()
        return SENDING

    async def _send(self, name: str, at: float) -> None:
        loop = asyncio.get_running_loop()
        self.sends += 1
        state = FAILED
        try:
            status = await loop.run_in_executor(None, self._post, self.config.webhook, {"accion": name})
        except Exception as exc:  # nothing answered (timeout, refused, DNS)
            self._fail(f"escritorio: Home Assistant en {self.config.host} no contestó ({type(exc).__name__})")
        else:
            if 200 <= status < 300:
                state = SENT
                if self._failing:
                    self._failing = False
                    self._say(f"escritorio: Home Assistant en {self.config.host} contesta de nuevo")
            else:
                self._fail(f"escritorio: Home Assistant en {self.config.host} contestó {status}")
        log.info("escritorio: %s -> %s", name, state)
        if self._last is not None and self._last["at"] == at:  # a newer tap owns the outcome line now
            self._last = {"button": name, "state": state, "at": self._clock()}
            self._changed()

    def _changed(self) -> None:
        for fn in list(self._listeners):
            try:
                fn()
            except Exception:
                log.exception("desk listener failed")

    def _fail(self, text: str) -> None:
        if not self._failing:
            self._failing = True
            self._say(text)
        else:
            log.info("%s", text)

    def _say(self, text: str) -> None:
        if self._notice is not None:
            try:
                self._notice(text)
                return
            except Exception:
                pass
        log.warning("%s", text)


def start_desk(spec: str, say: Callable[..., None]) -> Optional[DeskPanel]:
    """The panel from `--desk` (off, auto or a file): None when there is no config or it is wrong (said through
    `say(text, style)`, never a reason to stop). Prints only the host, never the URL."""
    config, complaint, style = load_config(spec)
    if complaint:
        say(complaint, style)
    if config is None:
        return None
    panel = DeskPanel(config, notice=lambda text: say(text, "2"))
    say(f"Escritorio: Home Assistant en {config.host}, botones {', '.join(config.buttons)}")
    return panel
