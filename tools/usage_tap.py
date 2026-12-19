#!/usr/bin/env python3
"""Keep the plan-usage numbers Claude Code already hands to its status line, for the Claude Buddy screen.

Claude Code runs the `statusLine` command and gives it a JSON document on stdin; for Pro, Max and Ultra subscribers that
document has `rate_limits.five_hour` and `rate_limits.seven_day`, each with `used_percentage` (0 to 100) and `resets_at`
(Unix seconds). This program sits IN FRONT of whatever status line you already have: it copies those numbers (and only
those) to ~/.cache/claude-buddy/usage.json and passes stdin through to stdout untouched, so the bar looks the same.

    "statusLine": {"type": "command",
                   "command": "/usr/bin/python3 /path/to/claude-buddy/tools/usage_tap.py | bash /path/to/your-statusline.sh"}

No token is read and no network is used: Claude Code supplies the numbers. It never fails the status line: any problem is
swallowed and stdin is still passed through. Standard library only, and the Python 3.9 that ships with macOS.
"""
import json
import os
import sys
import tempfile
import time
from typing import Any, Dict, Optional

CACHE_DIR = os.path.join(os.path.expanduser("~"), ".cache", "claude-buddy")
USAGE_FILE = os.path.join(CACHE_DIR, "usage.json")
WINDOWS = ("five_hour", "seven_day")
MAX_STDIN = 1 << 20  # a status-line document is a few KB; refuse to hold more than 1 MB


def clean_window(value: Any, now: float) -> Optional[Dict[str, float]]:
    """One window as {"pct": 0..100, "resets_at": epoch}, or None when it is missing, malformed or already over."""
    if not isinstance(value, dict):
        return None
    pct, resets = value.get("used_percentage"), value.get("resets_at")
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or pct != pct:  # NaN is not a percentage
        return None
    if isinstance(resets, bool) or not isinstance(resets, (int, float)) or resets != resets:
        return None
    if resets <= now:  # Claude Code drops a window once it has reset: so do we, rather than show last week's number
        return None
    return {"pct": round(max(0.0, min(100.0, float(pct))), 1), "resets_at": int(resets)}


def read_previous(path: str, now: float) -> Dict[str, Dict[str, float]]:
    """What the file says now, minus the windows that have reset since (used to keep a window the new document omits)."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.loads(handle.read(65536))
    except (OSError, ValueError, RecursionError):
        return {}
    kept = {}
    if not isinstance(data, dict):
        return kept
    for name in WINDOWS:
        saved = data.get(name)
        if isinstance(saved, dict):
            window = clean_window({"used_percentage": saved.get("pct"), "resets_at": saved.get("resets_at")}, now)
            if window is not None:
                kept[name] = window
    return kept


def merge(document: Any, previous: Dict[str, Dict[str, float]], now: float) -> Optional[Dict[str, Any]]:
    """The new contents of the file, or None when the document has no rate limits at all (nothing to change)."""
    limits = document.get("rate_limits") if isinstance(document, dict) else None
    if not isinstance(limits, dict):
        return None
    out: Dict[str, Any] = {"seen": int(now)}
    found = False
    for name in WINDOWS:
        window = clean_window(limits.get(name), now)
        if window is not None:
            out[name] = window
            found = True
        elif name in previous:
            out[name] = previous[name]  # one window may be absent from a document while the other is there
    return out if found else None


def write_atomic(path: str, payload: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".usage-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, separators=(",", ":")) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main() -> int:
    raw = sys.stdin.buffer.read(MAX_STDIN)
    try:
        now = time.time()
        document = json.loads(raw.decode("utf-8", "replace"))
        payload = merge(document, read_previous(USAGE_FILE, now), now)
        if payload is not None:
            write_atomic(USAGE_FILE, payload)
    except Exception:  # the status line must never break because of this
        pass
    try:
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
