# Escritorio (opcional)

Un panel en la pantalla con botones para la compu que está al lado de la Pi: **Prender la PC**, **Monitor a la PC** y **Monitor a la Mac**. Se abre con la píldora **Escritorio** de la barra de arriba, ocupa el lugar de la lista de hilos y se cierra con **Volver** (o solo a los 25 s). Un permiso que llega lo cierra, como al detalle de un hilo. Apagado si no lo configurás.

Buddy no hace nada de eso por su cuenta. Cada botón le avisa a Home Assistant por un **webhook** y una automatización de HA hace el trabajo (Wake-on-LAN, y cambiar la entrada del monitor a través del agente de la PC). Buddy no guarda ningún token de Home Assistant: quien se lleve la tarjeta SD puede, como mucho, prender la PC o mover el monitor.

## Qué manda Buddy

Un toque es un `POST` con cuerpo JSON a un solo webhook:

| Botón | Cuerpo |
|---|---|
| Prender la PC | `{"accion": "prender_pc"}` |
| Monitor a la PC | `{"accion": "monitor_pc"}` |
| Monitor a la Mac | `{"accion": "monitor_mac"}` |

- Solo esos tres nombres salen de la Pi, y solo los que prendiste en el archivo. Nada más de un pedido llega a Home Assistant.
- Un pedido por toque, en segundo plano, 3 s de timeout, sin reintentos. El botón dice **Enviando…**, después **Enviado** (Home Assistant lo recibió; no quiere decir que la PC ya prendió) o **No contestó**.
- El mismo botón otra vez dentro de 4 s es un rebote del dedo y no se manda (dice **Ya va**).
- No sigue redirecciones e ignora las variables de proxy: Buddy habla solo con la dirección de su archivo. La URL nunca se imprime ni se loguea, solo su host.

## En la Pi: `desk.json`

```json
{
  "webhook": "http://192.168.1.20:8123/api/webhook/<id largo al azar>",
  "buttons": ["prender_pc", "monitor_pc", "monitor_mac"]
}
```

| Llave | Qué es |
|---|---|
| `webhook` | Obligatoria. `http://` o `https://`, ruta `/api/webhook/<id>`. El id es la contraseña: al menos 16 caracteres de `A-Za-z0-9_-`. Hacé uno con `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`. Usá la IP de la **LAN** de Home Assistant, no la de Tailscale (con `local_only` HA podría no contar las 100.x como locales) |
| `buttons` | Opcional: cuáles y en qué orden. Por defecto los tres |

Va en `~/.config/claude-buddy/desk.json` con `chmod 600`. El daemon lo lee al arrancar:

```bash
systemctl --user restart claude-buddy
journalctl --user-unit claude-buddy -n 20    # "Escritorio: Home Assistant en 192.168.1.20:8123, botones prender_pc, monitor_pc, monitor_mac"
```

`--desk auto` (por defecto) usa ese archivo si existe y si no queda apagado sin decir nada; `--desk off` lo ignora; `--desk <archivo>` lee otro. Un archivo que falta o está mal es una línea de advertencia y el daemon sigue sin el panel. Sin pantalla (`--no-ui`) no hay panel.

## En Home Assistant: la automatización

Supone dos cosas que ya tenés o que salen de los pasos de Windows de abajo:

- un botón de Wake-on-LAN para la PC (la integración **Wake on LAN** crea `button.wake_on_lan_<mac>`), y
- dos botones que publica HASS.Agent desde la PC por MQTT: `button.<pc>_monitor_pc` y `button.<pc>_monitor_mac`.

Ajustes > Automatizaciones > Crear > Editar en YAML. Cambiá el id del webhook y los tres `entity_id`:

```yaml
alias: Buddy - escritorio
description: Botones de la pantalla de Claude Buddy (prender la PC, monitor a la PC o a la Mac)
mode: queued
max: 5
triggers:
  - trigger: webhook
    webhook_id: "PONÉ-ACÁ-TU-ID-LARGO-AL-AZAR"
    allowed_methods: [POST]
    local_only: true
variables:
  accion: "{{ trigger.json.accion | default('') }}"
  wol: button.wake_on_lan_aa_bb_cc_dd_ee_ff
  a_la_pc: button.pc_monitor_pc
  a_la_mac: button.pc_monitor_mac
actions:
  - choose:
      - conditions: "{{ accion == 'prender_pc' }}"
        sequence:
          - action: button.press
            target: { entity_id: "{{ wol }}" }
      - conditions: "{{ accion == 'monitor_pc' }}"
        sequence:
          # Si la PC está apagada (HASS.Agent no está en línea), primero se prende y se espera al agente.
          - if: "{{ is_state(a_la_pc, 'unavailable') }}"
            then:
              - action: button.press
                target: { entity_id: "{{ wol }}" }
              - wait_template: "{{ not is_state(a_la_pc, 'unavailable') }}"
                timeout: "00:03:00"
                continue_on_timeout: false
              - delay: "00:00:05"   # que Windows ya esté mandando imagen por HDMI
          - action: button.press
            target: { entity_id: "{{ a_la_pc }}" }
      - conditions: "{{ accion == 'monitor_mac' }}"
        sequence:
          # Con la PC apagada el monitor ya vuelve solo a la Mac (no tiene señal): no hay nada que hacer.
          - if: "{{ not is_state(a_la_mac, 'unavailable') }}"
            then:
              - action: button.press
                target: { entity_id: "{{ a_la_mac }}" }
```

`mode: queued` deja pasar un "prender" y un "monitor" seguidos sin pisarse. Para probarla sin la Pi:

```bash
curl -X POST -H 'Content-Type: application/json' -d '{"accion":"monitor_mac"}' http://<ha>:8123/api/webhook/<id>
```

## En la PC (Windows): HASS.Agent, MQTT y ControlMyMonitor

El monitor se cambia por DDC/CI desde la compu que **está mostrando** en ese momento; muchos monitores ignoran DDC por la entrada que no está activa. Por eso "Monitor a la Mac" lo hace la PC. Para "Monitor a la PC" la automatización también le pide a la PC: probá primero que tu monitor acepte ese pedido estando en la Mac (paso 4); si no lo acepta, mirá "Si el monitor ignora a la PC" abajo.

1. **Wake-on-LAN de verdad.** En la BIOS/UEFI: *Wake on LAN* o *Power On by PCI-E* encendido y *ErP* apagado. En Windows: Administrador de dispositivos > el adaptador de red > Administración de energía: *Permitir que este dispositivo reactive el equipo* y *Solo permitir un paquete mágico*; en Opciones avanzadas, *Wake on Magic Packet* = Habilitado. Panel de control > Opciones de energía > Elegir el comportamiento de los botones: desmarcá **Activar inicio rápido** (con inicio rápido un "apagar" no deja la placa escuchando). Probá apagándola y apretando el botón de WoL en Home Assistant.
2. **Un broker MQTT** (si Home Assistant no tiene uno). Con Home Assistant en Docker, un contenedor `eclipse-mosquitto:2` en la misma máquina, puerto 1883, `allow_anonymous false` y un usuario: `docker exec -it mosquitto mosquitto_passwd -c /mosquitto/config/passwd hassagent`. En Home Assistant: Ajustes > Dispositivos y servicios > Agregar integración > **MQTT**, broker `127.0.0.1`, ese usuario.
3. **ControlMyMonitor** (NirSoft, gratis, portable): bajalo de nirsoft.net y descomprimilo en `C:\Tools\ControlMyMonitor\`. En una terminal ahí:
   ```bat
   ControlMyMonitor.exe /smonitors
   ```
   Anotá el *Monitor Device Name* del monitor (algo como `\\.\DISPLAY1\Monitor0`).
4. **Probá el cambio a mano** con el monitor mostrando la PC: `ControlMyMonitor.exe /SetValue "\\.\DISPLAY1\Monitor0" 60 15` tiene que pasarlo a la entrada de la Mac (60 es el código VCP de la entrada; 15 = DisplayPort 1, 17 = HDMI 1, 18 = HDMI 2, 27 = USB-C; usá los de tu monitor). Después, con el monitor mostrando la Mac, `... 60 17` desde la PC: si vuelve a la PC, tu monitor acepta DDC por la entrada inactiva y la PC sola alcanza.
5. **HASS.Agent** (2.x, github.com/hass-agent/HASS.Agent): instalalo con tu usuario. En el asistente, **MQTT**: broker = la IP de la LAN de Home Assistant, puerto 1883, el usuario del paso 2, nombre de dispositivo `pc` (o el que quieras: es el prefijo de los `button.*`). La API de Home Assistant (token) **no hace falta** para esto: podés saltearla. Activá *Iniciar al iniciar sesión*.
6. **Dos comandos** en HASS.Agent > Commands > Add new, tipo **CustomCommand**:
   - nombre `monitor_pc`: `"C:\Tools\ControlMyMonitor\ControlMyMonitor.exe" /SetValue "\\.\DISPLAY1\Monitor0" 60 17`
   - nombre `monitor_mac`: `"C:\Tools\ControlMyMonitor\ControlMyMonitor.exe" /SetValue "\\.\DISPLAY1\Monitor0" 60 15`

   Guardá (*Store and activate commands*). En Home Assistant aparecen solos como `button.pc_monitor_pc` y `button.pc_monitor_mac` dentro del dispositivo de la PC.
7. **Sesión iniciada.** HASS.Agent corre en tu sesión: si la PC arranca y se queda en la pantalla de inicio de sesión, los botones siguen `unavailable` y "Monitor a la PC" espera hasta 3 min y se rinde. O dejás inicio de sesión automático (`netplwiz`, o Autologon de Sysinternals) o, después de prender, entrás vos y tocás el botón otra vez. El *Satellite Service* de HASS.Agent corre sin sesión, pero como servicio no ve los monitores: no sirve para ControlMyMonitor.
8. **Probá** desde Home Assistant (Herramientas para desarrolladores > Acciones > `button.press`) y después desde la pantalla de Buddy.

### Si el monitor ignora a la PC por la entrada inactiva

Entonces "Monitor a la PC" lo tiene que hacer la Mac, que es la que está mostrando. En la Mac, `m1ddc display serial=<serial> set input 17` lo hace (`m1ddc display list all detailed` da el serial). Para que Home Assistant se lo pida sin guardar ningún token, la vía más chica es una llave SSH de Home Assistant en la Mac limitada con `command="..."` en `authorized_keys` a un script que solo acepta `pc` o `mac`, y un `shell_command` en Home Assistant que lo llame. Agregalo como primer paso de la rama `monitor_pc` y dejá el botón de HASS.Agent como respaldo.

## Lo que no hace

- No sabe si la PC prendió o si el monitor cambió: dice si Home Assistant recibió el pedido. Lo demás lo ves en el monitor.
- El botón solo está en la pantalla principal (con Claude desktop conectado); con la pantalla de espera o con Bluetooth caído no hay panel.
- La API local (puerto 8766) no lo toca: solo la pantalla, en loopback, con el token de la página.
