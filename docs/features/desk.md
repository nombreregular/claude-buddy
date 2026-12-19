# Desk panel (optional)

A panel on the screen with buttons for the computer next to the Pi: **Wake the PC**, **Monitor to the PC** and **Monitor to the Mac** ("Prender la PC", "Monitor a la PC", "Monitor a la Mac" in Spanish). The **Desk** pill in the top bar opens it in place of the thread list; **Back** closes it (or it closes by itself after 25 s). A permission request closes it, like a thread's detail. Off unless you set it up.

Buddy does none of that itself. Each button tells Home Assistant through a **webhook** and an automation there does the work (Wake-on-LAN, and switching the monitor input through the PC's agent). Buddy keeps no Home Assistant token: whoever takes the SD card can, at worst, wake the PC or flip the monitor.

## What Buddy sends

A tap is a `POST` with a JSON body to one webhook:

| Button | Body |
|---|---|
| Wake the PC | `{"accion": "prender_pc"}` |
| Monitor to the PC | `{"accion": "monitor_pc"}` |
| Monitor to the Mac | `{"accion": "monitor_mac"}` |

- Only those three names ever leave the Pi, and only the ones the file turns on. Nothing else from a request reaches Home Assistant.
- One request per tap, in the background, 3 s timeout, no retries. The button says **Sending…**, then **Sent** (Home Assistant got it; not that the PC is already up) or **No answer**.
- The same button again within 4 s is a finger bounce and is not sent (it says **On its way**).
- No redirects are followed and proxy variables are ignored. The URL is never printed or logged, only its host.

## On the Pi: `desk.json`

```json
{
  "webhook": "http://192.168.1.20:8123/api/webhook/<long random id>",
  "buttons": ["prender_pc", "monitor_pc", "monitor_mac"]
}
```

| Key | Meaning |
|---|---|
| `webhook` | Required. `http://` or `https://`, path `/api/webhook/<id>`. The id is the password: at least 16 characters of `A-Za-z0-9_-` (`python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`). Use Home Assistant's **LAN** address, not its Tailscale one |
| `buttons` | Optional: which ones and in what order. All three by default |

Put it at `~/.config/claude-buddy/desk.json`, `chmod 600`, and restart the daemon (`systemctl --user restart claude-buddy`); the journal says `Escritorio: Home Assistant en <host>, botones ...`. `--desk auto` (the default) uses that file if it exists, `--desk off` ignores it, `--desk <file>` reads another. A missing or wrong file is one warning and the daemon goes on without the panel. No screen (`--no-ui`), no panel.

## In Home Assistant and on the PC

The automation (webhook trigger, `local_only: true`, a `choose` on `trigger.json.accion`), the Wake-on-LAN checklist and the Windows side (MQTT broker, HASS.Agent with two CustomCommands that run NirSoft ControlMyMonitor `/SetValue <monitor> 60 <input>`) are in the Spanish page, step by step: [docs/es/features/desk.md](../es/features/desk.md). The YAML is the same in both languages.

Why the PC switches the monitor: DDC/CI commands are best sent from the computer the monitor is **showing**; many monitors ignore them on an inactive input. Test yours (step 4 there). If it ignores the PC while showing the Mac, let the Mac do "Monitor to the PC" (`m1ddc display serial=<serial> set input 17`) through a forced-command SSH key from Home Assistant, and keep the HASS.Agent button as the fallback.

## What it does not do

- It does not know whether the PC came up or the monitor switched: it says whether Home Assistant got the request.
- The pill is only on the main screen (Claude desktop connected).
- The local API (port 8766) cannot reach it: only the screen, on loopback, with the page's token.
