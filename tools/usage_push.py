#!/usr/bin/env python3
"""Send how full the Claude plan windows are to the Claude Buddy screen (`POST /usage`, the usage meter).

Two places know the numbers, so there are two ways in:

    usage_push.py                       from ~/.cache/claude-buddy/usage.json, the file tools/usage_tap.py keeps while a
                                        Claude Code in a terminal runs its status line
    usage_push.py --desktop < plan.json  from what Claude desktop's usage card says: the `plan` object of the get_usage tool
                                        (the whole answer, with its "plan" key, works too) on stdin

The buddy wants a percentage and the SECONDS LEFT per window, so the Pi's clock never matters: a window that says when it
resets (`resetsAt`, a time) is turned into seconds here, with this machine's clock. Windows it does not know are skipped:
"5-hour limit" is the session, "Weekly · all models" the week, "Weekly · <model>" the week of that model (extra usage and
anything else are left out). At most 4 windows, a snapshot replaces the last one.

It posts to the same listener and with the same token as tools/notify.py and the census (it uses its functions, so the same
rules hold: http only to this machine or the tailnet, a token file that is yours and 0600, 3 seconds in all, never retried).
Exit codes: 0 delivered (the buddy's answer is on stdout), 1 not delivered or nothing to send (one fixed phrase on stderr,
never the token and never a label), 2 usage. Standard library only, and the Python 3.9 that ships with macOS.
"""
import datetime
import http.client
import json
import os
import re
import sys
import time
from typing import Any, BinaryIO, Dict, List, Mapping, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import notify  # noqa: E402  (the same folder: URL rule, token rule, the 3 second send)

USAGE_FILE = os.path.join(os.path.expanduser("~"), ".cache", "claude-buddy", "usage.json")
MAX_INPUT = 64 * 1024
MAX_WINDOWS = 4
LABEL_CHARS = 16
SPAN = re.compile(r"(\d+)\s*([dhm])")
HELP = """uso: usage_push.py [--desktop] [--insecure-url-ok]
  sin opciones   lee ~/.cache/claude-buddy/usage.json (lo escribe usage_tap.py desde la linea de estado de Claude Code)
  --desktop      lee de la entrada estandar el plan de la tarjeta de uso de Claude desktop (JSON)
URL en CLAUDE_BUDDY_URL (por defecto http://buddy:8766), token en CLAUDE_BUDDY_TOKEN_FILE
salida: 0 entregado, 1 no se pudo entregar o no habia nada, 2 uso incorrecto
"""


def number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value in (float("inf"), float("-inf")):
        return None
    return float(value)


def parse_time(text: Any) -> Optional[float]:
    """An ISO time as the desktop writes it ("2026-11-01T21:30:00.538Z") in epoch seconds, or None."""
    if not isinstance(text, str):
        return None
    found = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.\d+)?(?:Z|\+00:00)", text.strip())
    if not found:
        return None
    try:
        parts = [int(g) for g in found.groups()]
        stamp = datetime.datetime(parts[0], parts[1], parts[2], parts[3], parts[4], parts[5], tzinfo=datetime.timezone.utc)
    except ValueError:
        return None
    return stamp.timestamp()


def parse_span(text: Any) -> Optional[float]:
    """"8m", "5h 38m", "2d 3h" in seconds, or None when it is not that."""
    if not isinstance(text, str):
        return None
    pieces = SPAN.findall(text)
    if not pieces or SPAN.sub("", text).strip():
        return None
    return float(sum(int(n) * {"d": 86400, "h": 3600, "m": 60}[u] for n, u in pieces))


def window_key(label: str) -> Optional[Dict[str, str]]:
    """Which meter window a desktop label is: {"key": ..., "label": ...} or None for one the screen does not draw."""
    plain = " ".join(label.replace("·", " ").split())
    low = plain.lower()
    if "5-hour" in low or "5 hour" in low or "five-hour" in low:
        return {"key": "five_hour", "label": ""}
    if low.startswith("weekly"):
        rest = plain[len("weekly"):].strip()
        if not rest or rest.lower() in ("all models", "all"):
            return {"key": "week", "label": ""}
        return {"key": "week_model", "label": rest[:LABEL_CHARS]}
    return None


def from_desktop(raw: Any, now: float) -> List[Dict[str, Any]]:
    plan = raw.get("plan") if isinstance(raw, dict) and isinstance(raw.get("plan"), dict) else raw
    items = plan.get("windows") if isinstance(plan, dict) else None
    out: List[Dict[str, Any]] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("label"), str):
            continue
        which = window_key(item["label"])
        pct = number(item.get("percentUsed"))
        ends = parse_time(item.get("resetsAt"))
        left = ends - now if ends is not None else parse_span(item.get("resetsIn"))
        if which is None or pct is None or left is None or left <= 0:
            continue
        entry: Dict[str, Any] = {"key": which["key"], "pct": max(0.0, min(100.0, pct)), "resets_in": int(left)}
        if which["label"]:
            entry["label"] = which["label"]
        out.append(entry)
    return out[:MAX_WINDOWS]


def from_tap(raw: Any, now: float) -> List[Dict[str, Any]]:
    """What usage_tap.py wrote: {"five_hour": {"pct", "resets_at"}, "seven_day": {...}} (resets_at is epoch seconds)."""
    out: List[Dict[str, Any]] = []
    for name, key in (("five_hour", "five_hour"), ("seven_day", "week")):
        window = raw.get(name) if isinstance(raw, dict) else None
        pct = number(window.get("pct")) if isinstance(window, dict) else None
        ends = number(window.get("resets_at")) if isinstance(window, dict) else None
        if pct is not None and ends is not None and ends > now:
            out.append({"key": key, "pct": max(0.0, min(100.0, pct)), "resets_in": int(ends - now)})
    return out


def say(message: str) -> None:
    sys.stderr.write("usage_push: " + message + "\n")
    sys.stderr.flush()


def read_json(stream: Any) -> Any:
    data = stream.read(MAX_INPUT + 1)
    if len(data) > MAX_INPUT:
        raise ValueError("too big")
    return json.loads(data.decode("utf-8"))


def main(argv: List[str], env: Optional[Mapping[str, str]] = None, stdin: Optional[BinaryIO] = None,
         now: Optional[float] = None, usage_file: str = USAGE_FILE) -> int:
    env = os.environ if env is None else env
    try:
        return run(argv, env, stdin, time.time() if now is None else now, usage_file)
    except KeyboardInterrupt:
        say("interrumpido")
        return 1
    except Exception as exc:  # one phrase with the TYPE: never the text, which could hold the token
        say("fallo inesperado (%s)" % type(exc).__name__)
        return 1


def run(argv: List[str], env: Mapping[str, str], stdin: Optional[BinaryIO], now: float, usage_file: str) -> int:
    known = ("--desktop", "--insecure-url-ok", "--help")
    if any(a not in known for a in argv):
        say("opcion desconocida")
        sys.stderr.write(HELP)
        return 2
    if "--help" in argv:
        sys.stdout.write(HELP)
        return 0
    try:
        if "--desktop" in argv:
            windows = from_desktop(read_json(stdin if stdin is not None else sys.stdin.buffer), now)
        else:
            with open(usage_file, "rb") as handle:
                windows = from_tap(read_json(handle), now)
    except (OSError, ValueError, RecursionError):
        say("no hay numeros de uso que leer")
        return 1
    if not windows:
        say("no hay ninguna ventana de uso vigente para mandar")
        return 1
    insecure = "--insecure-url-ok" in argv
    url = (env.get("CLAUDE_BUDDY_URL") or "").strip() or notify.DEFAULT_URL
    problem = notify.url_problem(url, insecure)
    if problem:
        say(problem)
        return 1
    token = notify.read_token(env.get("CLAUDE_BUDDY_TOKEN_FILE") or notify.DEFAULT_TOKEN_FILE)
    if token is None:
        say("no hay un token que se pueda usar: el archivo tiene que ser un archivo tuyo, 0600 y de 16 o mas caracteres")
        return 1
    try:
        status, raw = notify.send(url, token, "POST", "/usage", {"v": 1, "windows": windows},
                                  not insecure and notify.url_problem(url, False) is None)
    except notify.PeerRefused:
        say("el nombre del buddy lleva a una direccion que no es de esta maquina ni de la tailnet: no le mando el token")
        return 1
    except (OSError, ValueError, http.client.HTTPException) as exc:
        say("no se pudo entregar (%s)" % type(exc).__name__)
        return 1
    if not 200 <= status < 300:
        say(notify.REFUSALS.get(status) or "buddy contesto %d" % status)
        return 1
    line = notify.answer_line(raw)
    if line is None:
        say("la respuesta del buddy no se entiende (%d): no se sabe si llego" % status)
        return 1
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    code = main(sys.argv[1:])
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    os._exit(code)
