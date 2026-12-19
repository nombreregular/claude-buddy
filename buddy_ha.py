"""The permission light: a Home Assistant webhook fired when a permission starts or stops waiting.

The broker knows at every moment whether a permission is waiting, whatever its source (Claude desktop over BLE, Claude Code
in a terminal, Hermes). This module watches it and POSTs to one Home Assistant webhook:

    {"estado": "pide", "luz": "light.escritorio", "pendientes": 1}   the queue went from empty to not empty
    {"estado": "listo", "luz": "light.escritorio", "pendientes": 0}  it emptied again (only after a "pide")

An automation in Home Assistant (docs/features/ha-light.md) makes the light blink. Buddy keeps no Home Assistant token: a
webhook id only fires that one automation, so the worst a stolen SD card gives away is making a light blink.

Everything comes from one file on the Pi (`--ha`, default ~/.config/claude-buddy/ha.json, 0600), never from a request:

    {"webhook": "http://192.168.1.20:8123/api/webhook/<long random id>",
     "light": "light.escritorio",   optional: sent as "luz", for the automation to pick the bulb
     "night": false}                optional: blink inside the night window too (default false)

Rules this module keeps:
- Never on the path of an approval. The broker's listener only records the wanted state; one background task sends it,
  2 s timeout, no retries. A failure is one log line and the permission is on the screen as always.
- Coalescing: if a permission comes and goes before anything was sent, nothing is sent.
- At night (the `--night` window, on the Mac's clock like the screen) it does not blink unless "night" is true. A
  permission that started at night stays dark even if the night ends while it waits.
- The webhook URL holds a secret (its id): it is never printed or logged; lines name only the host.
- No redirects and no proxies from the environment: Buddy talks to the address in the file and nowhere else.
"""
import asyncio
import json
import logging
import os
import re
import stat
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from buddy_ui import format_night
from urllib.parse import urlsplit

log = logging.getLogger("buddy.ha")

TIMEOUT_S = 2.0
MIN_ID_CHARS = 16  # the webhook id is the password: HA asks nothing else
WEBHOOK_PATH = "/api/webhook/"
LIGHT_RE = re.compile(r"^light\.[a-z0-9_]{1,64}$")
ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
CONFIG_NAME = "ha.json"
ASK, DONE = "pide", "listo"


def default_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "claude-buddy" / CONFIG_NAME


@dataclass(frozen=True)
class HaConfig:
    webhook: str
    light: str = ""
    night: bool = False

    @property
    def host(self) -> str:
        """What may be said about the webhook: host and port, never the id."""
        return urlsplit(self.webhook).netloc

    def __repr__(self) -> str:  # the URL holds the secret id: keep it out of any traceback or debug print
        return f"HaConfig(host={self.host!r}, light={self.light!r}, night={self.night!r})"


def parse_config(data: Any) -> HaConfig:
    """The light's settings from the decoded JSON of ha.json. ValueError (in Spanish, without the id) when they are wrong."""
    if not isinstance(data, dict):
        raise ValueError("tiene que ser un objeto JSON con webhook, light y night")
    unknown = sorted(set(data) - {"webhook", "light", "night"})
    if unknown:
        raise ValueError(f"no conozco {', '.join(unknown)} (solo webhook, light y night)")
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
    light = data.get("light", "")
    if light is None:
        light = ""
    if not isinstance(light, str) or (light and not LIGHT_RE.match(light)):
        raise ValueError("light tiene que ser un entity_id de luz, por ejemplo light.escritorio")
    night = data.get("night", False)
    if not isinstance(night, bool):
        raise ValueError("night es true o false")
    return HaConfig(webhook=url, light=light, night=night)


def load_config(spec: str) -> Tuple[Optional[HaConfig], str, str]:
    """`--ha`: off, auto or a file. Returns (config, complaint, style). No config and no complaint: the light is off and
    there is nothing to say (auto with no file). A world-readable file is a warning, not a stop."""
    if spec == "off":
        return None, "", ""
    path = default_config_path() if spec == "auto" else Path(spec).expanduser()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if spec == "auto":
            return None, "", ""
        return None, f"Luz apagada: no existe {path}", "33"
    except OSError as exc:
        return None, f"Luz apagada: no pude leer {path}: {exc.strerror or exc}", "33"
    try:
        config = parse_config(json.loads(text))
    except json.JSONDecodeError as exc:
        return None, f"Luz apagada: {path} no es JSON válido (línea {exc.lineno})", "33"
    except ValueError as exc:
        return None, f"Luz apagada: {path}: {exc}", "33"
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


class PermissionLight:
    """Follows the broker and tells Home Assistant when a permission starts and stops waiting.

    `is_night` says whether we are inside the night window right now. `post(url, payload)` does the request (it runs in
    a worker thread); tests pass their own. Call `attach(broker)` inside the running loop and `close()` on the way out."""

    def __init__(self, config: HaConfig, *, is_night: Callable[[], bool] = lambda: False,
                 post: Callable[[str, Dict[str, Any]], int] = post_webhook,
                 notice: Optional[Callable[[str], None]] = None) -> None:
        self.config = config
        self._is_night = is_night
        self._post = post
        self._notice = notice
        self._broker: Any = None
        self._unsubscribe: Optional[Callable[[], None]] = None
        self._lit = False  # a "pide" is owed to HA (sent or about to be) with no "listo" after it
        self._quiet = False  # the current permission run started at night: no blink, so no "listo" either
        self._want = DONE  # the last state decided
        self._sent = DONE  # the last state handed to HA (or given up on)
        self._pending_count = 0
        self._task: Optional["asyncio.Task[None]"] = None
        self._failing = False  # one line when it starts failing, one when it works again
        self.sends = 0  # requests made, for the tests and the status line

    def attach(self, broker: Any) -> None:
        self._broker = broker
        self._unsubscribe = broker.subscribe(self._on_approval)
        self._update()  # a permission may already be waiting

    def close(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self._task is not None and not self._task.done():
            self._task.cancel()

    # -- deciding ---------------------------------------------------------------------

    def _on_approval(self, event: str, approval: Any) -> None:
        self._update()

    def _night_now(self) -> bool:
        try:
            return bool(self._is_night())
        except Exception:  # never let the clock break the broker's listeners
            log.exception("night check failed; treating it as day")
            return False

    def _update(self) -> None:
        count = len(self._broker.pending()) if self._broker is not None else 0
        self._pending_count = count
        if count and not self._lit and not self._quiet:
            if self._night_now() and not self.config.night:
                self._quiet = True
                self._say("luz: es de noche, no parpadea")
                return
            self._lit = True
            self._queue(ASK)
        elif not count:
            self._quiet = False
            if self._lit:
                self._lit = False
                self._queue(DONE)

    # -- sending ----------------------------------------------------------------------

    def _queue(self, state: str) -> None:
        self._want = state
        if self._task is None or self._task.done():
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                log.warning("no event loop: the light cannot be told %s", state)
                return
            self._task = loop.create_task(self._pump())

    async def _pump(self) -> None:
        loop = asyncio.get_running_loop()
        await asyncio.sleep(0)  # let a burst of broker events settle into one state
        while self._sent != self._want:
            state = self._want
            payload: Dict[str, Any] = {"estado": state, "pendientes": self._pending_count}
            if self.config.light:
                payload["luz"] = self.config.light
            self.sends += 1
            try:
                status = await loop.run_in_executor(None, self._post, self.config.webhook, payload)
            except Exception as exc:  # nothing answered (timeout, refused, DNS): the screen still has the permission
                self._fail(f"luz: Home Assistant en {self.config.host} no contestó ({type(exc).__name__})")
            else:
                if 200 <= status < 300:
                    if self._failing:
                        self._failing = False
                        self._say(f"luz: Home Assistant en {self.config.host} contesta de nuevo")
                else:
                    self._fail(f"luz: Home Assistant en {self.config.host} contestó {status}")
            self._sent = state  # no retries: the automation restores the light by itself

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


def start_light(spec: str, night: Optional[Tuple[int, int]], broker: Any,
                in_window: Callable[[Optional[Tuple[int, int]]], bool],
                say: Callable[..., None]) -> Optional[PermissionLight]:
    """Turn the light on from `--ha` (off, auto or a file): None when there is no config or it is wrong (said through
    `say(text, style)`, never a reason to stop). `night` is the --night window (kept even with --no-ui: the light is what
    would wake people up) and `in_window(night)` answers on the screen's clock. Prints only the host, never the URL.
    Must run inside the event loop."""
    config, complaint, style = load_config(spec)
    if complaint:  # a reason it is off, or a warning about a file others can read
        say(complaint, style)
    if config is None:
        return None
    light = PermissionLight(config, is_night=lambda: in_window(night), notice=lambda text: say(text, "2"))
    light.attach(broker)
    if night is None:
        when = "siempre (sin modo noche)"
    elif config.night:
        when = "también de noche"
    else:
        when = f"menos de noche ({format_night(night)})"
    say(f"Luz de permiso: Home Assistant en {config.host}, luz {config.light or 'la que elija la automatización'}, parpadea {when}")
    return light
