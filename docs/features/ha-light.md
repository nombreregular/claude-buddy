# Permission light (optional)

When a permission is waiting and you are not looking at the screen, a light in the room blinks. The Pi tells Home Assistant through a **webhook** and an automation there makes the bulb pulse. Off unless you set it up.

Buddy keeps no Home Assistant token. A long-lived token can do everything your user can do in the house; a webhook id only fires that one automation. Whoever takes the SD card can, at worst, make a light blink.

## What Buddy sends

Every permission source counts (Claude desktop over Bluetooth, Claude Code in a terminal, Hermes): the daemon watches its one approval queue and sends `POST` with a JSON body:

| When | Body |
|---|---|
| The queue goes from empty to not empty | `{"estado": "pide", "pendientes": 1, "luz": "light.desk"}` |
| It empties again (answered, withdrawn or expired) | `{"estado": "listo", "pendientes": 0, "luz": "light.desk"}` |

- One request per change, in the background, 2 s timeout, no retries. A Home Assistant that is down never delays a permission: it is on the screen as always, and the terminal says once that Home Assistant did not answer (and once when it does again).
- A second permission while the first one waits does not blink again. A permission answered before anything was sent sends nothing.
- `luz` is there only if you set `light`. Nothing about the permission itself (tool, command, session) is ever sent.
- No redirects are followed and proxy variables are ignored: Buddy talks only to the address in its file, never to one it is sent.

## On the Pi: `ha.json`

```json
{
  "webhook": "http://192.168.1.20:8123/api/webhook/<long random id>",
  "light": "light.desk",
  "night": false
}
```

| Key | Meaning |
|---|---|
| `webhook` | Required. `http://` or `https://`, path `/api/webhook/<id>`. The id is the password: at least 16 characters of `A-Za-z0-9_-`. Make one with `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`. Use Home Assistant's **LAN** address, not its Tailscale one (see below) |
| `light` | Optional. The bulb's `entity_id` (`light.<name>`), sent as `luz` so the automation knows which one to blink. Without it, the automation picks |
| `night` | Optional, default `false`: inside the night window (`--night`, 23:00 to 07:00 by default, on your computer's clock) the light does not blink. A permission that started at night stays dark even if the night ends while it waits. `true` blinks at any hour. With `--night off` there is no night and it always blinks |

Put it at `~/.config/claude-buddy/ha.json` and `chmod 600` it (a file others can read works, with a warning). The daemon reads it once at start; restart it after a change:

```bash
systemctl --user restart claude-buddy
journalctl --user-unit claude-buddy -n 20    # "Luz de permiso: Home Assistant en 192.168.1.20:8123, ..."
```

`--ha auto` (the default) uses that file if it exists and stays off without a word if it does not; `--ha off` ignores it; `--ha <file>` reads another. A missing or wrong file is one warning line and the daemon goes on without the light. The URL is never printed or logged, only its host.

## In Home Assistant: the automation

Settings > Automations > Create > Edit in YAML. Replace the webhook id with yours and the default bulb with your Yeelight. The Yeelight needs **LAN Control** turned on in the Yeelight app.

```yaml
alias: Buddy - permission light
description: Blinks a light while Claude Buddy has a permission waiting
mode: restart
triggers:
  - trigger: webhook
    webhook_id: "PUT-YOUR-LONG-RANDOM-ID-HERE"
    allowed_methods: [POST]
    local_only: true
variables:
  bulb: "{{ trigger.json.luz | default('light.desk') }}"
actions:
  - choose:
      - conditions: "{{ trigger.json.estado == 'pide' }}"
        sequence:
          - action: scene.create
            data:
              scene_id: buddy_before
              snapshot_entities: "{{ [bulb] }}"
          - action: yeelight.start_flow
            target:
              entity_id: "{{ bulb }}"
            data:
              count: 3
              action: recover
              transitions:
                - RGBTransition: [255, 140, 0, 250, 100]
                - SleepTransition: [250]
                - RGBTransition: [255, 140, 0, 250, 1]
                - SleepTransition: [250]
          - delay: { seconds: 4 }
          - action: scene.turn_on
            target:
              entity_id: scene.buddy_before
      - conditions: "{{ trigger.json.estado == 'listo' }}"
        sequence:
          - action: scene.turn_on
            target:
              entity_id: scene.buddy_before
            continue_on_error: true
```

How it behaves:

- `pide` saves how the bulb is (`scene.create`), pulses it 3 times in amber and puts it back. The flow has a fixed count, so a Pi that restarts in the middle never leaves the light blinking.
- `listo` cuts a blink that is still going (`mode: restart` stops the `pide` run) and puts the bulb back. If the blink already finished, it puts back what was already there.
- `local_only: true` (Home Assistant's default) accepts requests from your network only. Its documentation does not say whether Tailscale addresses (100.x) count as local, which is why `ha.json` should point at the LAN address.
- To blink a different way, change only the automation: `light.turn_on` with `flash: short` works for many bulbs, but not every integration honours it, which is why the example uses Yeelight's own flow. A Yeelight takes 60 commands a minute; this uses about ten per permission.

Not yet tried against a real Home Assistant: the YAML above follows the Home Assistant documentation (webhook trigger, `scene.create`, `yeelight.start_flow`) but the first real run is still to come. If a step fails, the automation's trace (Settings > Automations > the automation > Traces) says which one.

## Trying it

`buddy.py demo --ha ~/.config/claude-buddy/ha.json` runs the scripted demo; its permission appears 30 seconds into each 100-second loop and goes away at 90, so the light should blink at 0:30 and get `listo` at 1:30 (or when you tap). In the demo the light is used only when `--ha` is given, so recording a video does not blink the room by surprise.

Without Home Assistant, a fake endpoint shows what arrives:

```bash
python3 -c "
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        print(self.rfile.read(int(self.headers['Content-Length'])).decode(), flush=True)
        self.send_response(200); self.send_header('Content-Length', '0'); self.end_headers()
http.server.HTTPServer(('127.0.0.1', 18123), H).serve_forever()"
```

with `"webhook": "http://127.0.0.1:18123/api/webhook/test-0123456789abcdef"` in a test `ha.json`.
