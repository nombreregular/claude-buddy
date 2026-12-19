# Usage meter (optional)

How full your Claude plan is, on the screen: the 5-hour session, the week for all models and the week of one model (for example "Fable"), each with a percentage, a bar and when it resets. The bar turns amber from 80 percent and red from 95, and crossing either leaves a [notice](notices.md) once per window and period. Numbers that nobody refreshes for 30 minutes disappear (a stale percentage is worse than none); after 15 minutes they fade.

The meter takes the place of the "tokens today / approved / denied" row while it has fresh numbers and gives it back when they stop. Needs the [local API](../local-api.md).

## Where the numbers come from

The daemon cannot know them: Claude reports them only to the apps that show them, and the Hardware Buddy protocol carries none. Two sources are supported, both without reading any token or credential:

| Source | How |
|---|---|
| **Claude desktop** | Its usage card. Inside a Claude session the `get_usage` tool returns it; `tools/usage_push.py --desktop` takes that `plan` JSON on stdin |
| **Claude Code in a terminal** | The status line receives `rate_limits` on every reply. `tools/usage_tap.py` goes in front of your status line command, keeps only those numbers in `~/.cache/claude-buddy/usage.json` and passes the rest through untouched; `tools/usage_push.py` with no options sends that file |

```json
{"statusLine": {"type": "command",
  "command": "/usr/bin/python3 /path/to/claude-buddy/tools/usage_tap.py | bash /path/to/your-statusline.sh"}}
```

Claude desktop does not run the status line, so for it something has to ask for the numbers from time to time (for example a scheduled task that calls `get_usage` and pipes it to `usage_push.py --desktop`). Each such run is a Claude session: it costs usage of its own, so do not run it too often.

## `POST /usage`

`{"v":1,"windows":[{"key":"five_hour","pct":10,"resets_in":480},{"key":"week","pct":63,"resets_in":20280},{"key":"week_model","label":"Fable","pct":87,"resets_in":20280}]}` replaces the last snapshot. `resets_in` is the **seconds left**, not a clock time, so the Pi's clock never matters. At most 4 windows; `pct` is clamped to 0..100; a wrong type or shape is `400`. It shares the census request budget. In memory only: a daemon restart clears it (and does not repeat old alerts).

`tools/usage_push.py` has the same rules as `tools/notify.py` (same URL and token, 3 seconds, never retried, exit 0 delivered, 1 not delivered, 2 usage).

The view carries `usage: {windows: [{key, pct, resets_min, label?}], age_min}` or `null`; times are whole minutes so the view does not change every second. Demo mode shows invented numbers.
