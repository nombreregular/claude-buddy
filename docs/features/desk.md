# Desk panel (optional)

A panel on the screen with buttons for the computer next to the Pi: **Wake the PC**, **Monitor to the PC** and **Monitor to the Mac** ("Prender la PC", "Monitor a la PC", "Monitor a la Mac" in Spanish). The **Desk** pill in the top bar opens it in place of the thread list; **Back** closes it (or it closes by itself after 25 s). A permission request closes it, like a thread's detail. Off unless you set it up.

Buddy does none of that itself. Each button tells Home Assistant through a **webhook** and an automation there does the work (Wake-on-LAN, and asking the Mac or the PC to switch the monitor input). Buddy keeps no Home Assistant token: whoever takes the SD card can, at worst, wake the PC or flip the monitor.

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

## Who switches the monitor

The monitor input is changed over DDC/CI (VCP code 60), and many monitors **only listen to the computer they are showing**. So each direction is sent by a different computer: "Monitor to the PC" by the **Mac** (`m1ddc`, asked by Home Assistant over SSH with a key locked to one script), "Monitor to the Mac" by the **PC** (NirSoft ControlMyMonitor, asked through HASS.Agent over MQTT). In the reference setup the PC is on DisplayPort (15) and the Mac on HDMI (17); use your monitor's codes. Because the Mac sends one direction, it has to stay awake and on the network.

The automation (webhook trigger, `local_only: true`, a `choose` on `trigger.json.accion`), the `shell_command`, the Mac's forced-command key, the Wake-on-LAN checklist and the Windows side are in the Spanish page, step by step: [docs/es/features/desk.md](../es/features/desk.md). The YAML is the same in both languages.

## What it does not do

- It does not know whether the PC came up or the monitor switched: it says whether Home Assistant got the request.
- The pill is only on the main screen (Claude desktop connected).
- The local API (port 8766) cannot reach it: only the screen, on loopback, with the page's token.
