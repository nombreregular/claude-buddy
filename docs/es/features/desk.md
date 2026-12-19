# Escritorio (opcional)

Un panel en la pantalla con botones para la compu que está al lado de la Pi: **Prender la PC**, **Monitor a la PC** y **Monitor a la Mac**. Se abre con la píldora **Escritorio** de la barra de arriba, ocupa el lugar de la lista de hilos y se cierra con **Volver** (o solo a los 25 s). Un permiso que llega lo cierra, como al detalle de un hilo. Apagado si no lo configurás.

Buddy no hace nada de eso por su cuenta. Cada botón le avisa a Home Assistant por un **webhook** y una automatización de HA hace el trabajo (Wake-on-LAN, y pedirle a la Mac o a la PC que cambie la entrada del monitor). Buddy no guarda ningún token de Home Assistant: quien se lleve la tarjeta SD puede, como mucho, prender la PC o mover el monitor.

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

## Quién mueve el monitor

El monitor se cambia por DDC/CI (código VCP 60, la entrada), y muchos monitores **solo escuchan a la compu que están mostrando**: por la entrada inactiva ignoran todo. Así que cada sentido lo manda una compu distinta:

| Botón | Quién lo manda | Con qué |
|---|---|---|
| Monitor a la PC | la **Mac** (el monitor la está mostrando) | `m1ddc`, pedido por Home Assistant por SSH con una llave limitada a un solo script |
| Monitor a la Mac | la **PC** (el monitor la está mostrando) | ControlMyMonitor, pedido por Home Assistant a HASS.Agent por MQTT |

Los códigos de entrada son los de tu monitor. En el equipo de referencia la PC va por DisplayPort (**15**) y la Mac por HDMI (**17**); los comunes son 15 = DisplayPort 1, 16 = DisplayPort 2, 17 = HDMI 1, 18 = HDMI 2, 27 = USB-C. Confirmalos antes con `ControlMyMonitor.exe /GetValue <monitor> 60` o `m1ddc get input` desde la compu que se está viendo.

Como "Monitor a la PC" sale de la Mac, **la Mac tiene que estar despierta y en la red** (ver abajo). Si está dormida, el botón no hace nada.

## En Home Assistant: la automatización

Supone tres cosas que salen de los pasos de abajo:

- un botón de Wake-on-LAN para la PC (la integración **Wake on LAN** crea `button.wake_on_lan_<mac>`),
- un `shell_command` que le pide a la Mac pasar el monitor a la PC, y
- el botón que publica HASS.Agent desde la PC: `button.<pc>_monitor_mac`. Además dice si la PC está en línea: un botón de HASS.Agent está en `unknown` hasta que se aprieta y en `unavailable` cuando el agente no está conectado.

En `configuration.yaml` (o en un paquete):

```yaml
shell_command:
  # La llave solo puede correr el script de la Mac (command= en authorized_keys): "pc" es lo único que se le pide.
  buddy_monitor_pc: >-
    ssh -i /config/.ssh/buddy_desk -o BatchMode=yes -o ConnectTimeout=5
    -o UserKnownHostsFile=/config/.ssh/known_hosts usuario@mac.local pc
```

Ajustes > Automatizaciones > Crear > Editar en YAML. Cambiá el id del webhook y los `entity_id`:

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
  a_la_mac: button.pc_monitor_mac
actions:
  - choose:
      - conditions: "{{ accion == 'prender_pc' }}"
        sequence:
          - action: button.press
            target: { entity_id: "{{ wol }}" }
      - conditions: "{{ accion == 'monitor_pc' }}"
        sequence:
          # Si la PC está apagada (HASS.Agent no está en línea), primero se prende y se espera a que Windows esté arriba:
          # con la PC sin señal el monitor rebota solo a la Mac.
          - if: "{{ is_state(a_la_mac, 'unavailable') }}"
            then:
              - action: button.press
                target: { entity_id: "{{ wol }}" }
              - wait_template: "{{ not is_state(a_la_mac, 'unavailable') }}"
                timeout: "00:03:00"
                continue_on_timeout: false
              - delay: "00:00:05"
          - action: shell_command.buddy_monitor_pc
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

## En la Mac: el script y la llave de Home Assistant

1. `brew install m1ddc` y buscá el serial del monitor: `m1ddc display list all detailed` (*AN Serial*). Con el serial el script lo encuentra aunque cambie el número de pantalla.
2. Un script que solo acepta lo que Home Assistant puede pedir, por ejemplo `~/.local/bin/monitor-desde-ha`:
   ```zsh
   #!/bin/zsh
   # Corre como command= de la llave de Home Assistant: SSH_ORIGINAL_COMMAND es lo que pidió.
   case "${SSH_ORIGINAL_COMMAND:-}" in
     pc) exec /opt/homebrew/bin/m1ddc display serial=<serial> set input 15 ;;
     *)  echo "no" >&2; exit 2 ;;
   esac
   ```
3. Una llave propia para esto en Home Assistant (`ssh-keygen -t ed25519 -N '' -f /config/.ssh/buddy_desk` dentro del contenedor) y su `.pub` en `~/.ssh/authorized_keys` de la Mac, limitada:
   ```
   command="/Users/<vos>/.local/bin/monitor-desde-ha",restrict,from="<ip de HA>" ssh-ed25519 AAAA... home-assistant-buddy
   ```
   Con `restrict` no hay terminal, reenvío de puertos ni agente; `from=` la deja entrar solo desde la IP de Home Assistant.
4. *Sesión remota* (Ajustes > General > Compartir) prendida. La primera vez, desde el contenedor de HA: `ssh -i /config/.ssh/buddy_desk -o UserKnownHostsFile=/config/.ssh/known_hosts usuario@mac.local pc` para aceptar la huella.
5. **Que no se duerma.** Con corriente, Ajustes > Batería > Opciones: *Evitar el reposo automático cuando la pantalla está apagada* y *Activar con acceso a la red*. Con la tapa cerrada una MacBook duerme salvo en modo "tapa cerrada" (corriente + pantalla externa + teclado), y al pasar el monitor a la PC puede perder la pantalla y dormirse igual; `sudo pmset -a disablesleep 1` lo evita del todo (también a batería: ojo con meterla en una mochila).

## En la PC (Windows): HASS.Agent, MQTT y ControlMyMonitor

1. **Wake-on-LAN de verdad.** En la BIOS/UEFI: *Wake on LAN* o *Power On by PCI-E* encendido y *ErP* apagado. En Windows: Administrador de dispositivos > el adaptador de red > Administración de energía: *Permitir que este dispositivo reactive el equipo* y *Solo permitir un paquete mágico*; en Opciones avanzadas, *Wake on Magic Packet* = Habilitado. Panel de control > Opciones de energía > Elegir el comportamiento de los botones: desmarcá **Activar inicio rápido** (con inicio rápido un "apagar" no deja la placa escuchando). Probá apagándola y apretando el botón de WoL en Home Assistant.
2. **Un broker MQTT** (si Home Assistant no tiene uno). Con Home Assistant en Docker, un contenedor `eclipse-mosquitto:2` en la misma máquina, puerto 1883, `allow_anonymous false` y un usuario: `docker exec -it mosquitto mosquitto_passwd -c /mosquitto/config/passwd hassagent`. En Home Assistant: Ajustes > Dispositivos y servicios > Agregar integración > **MQTT**, broker `127.0.0.1`, ese usuario.
3. **ControlMyMonitor** (NirSoft, gratis, portable): bajalo de nirsoft.net y descomprimilo en `C:\Tools\ControlMyMonitor\`. `ControlMyMonitor.exe /smonitors` da el *Monitor Device Name* (algo como `\\.\DISPLAY1\Monitor0`).
4. **Probá a mano** con el monitor mostrando la PC: `ControlMyMonitor.exe /SetValue "\\.\DISPLAY1\Monitor0" 60 17` tiene que pasarlo a la Mac (17 en el equipo de referencia; usá el código de la entrada de tu Mac).
5. **HASS.Agent** (2.x, github.com/hass-agent/HASS.Agent): instalalo con tu usuario. En el asistente, **MQTT**: broker = la IP de la LAN de Home Assistant, puerto 1883, el usuario del paso 2, nombre de dispositivo `pc` (o el que quieras: es el prefijo de los `button.*`). La API de Home Assistant (token) **no hace falta**: podés saltearla. Activá *Iniciar al iniciar sesión*.
6. **Un comando** en HASS.Agent > Commands > Add new, tipo **CustomCommand**, nombre `monitor_mac`: `"C:\Tools\ControlMyMonitor\ControlMyMonitor.exe" /SetValue "\\.\DISPLAY1\Monitor0" 60 17`. Guardá (*Store and activate commands*); en Home Assistant aparece como `button.pc_monitor_mac`. (Un `monitor_pc` desde la PC no sirve: cuando hace falta, el monitor está mostrando la Mac y no la escucha.)
7. **Sesión iniciada.** HASS.Agent corre en tu sesión: si la PC arranca y se queda en la pantalla de inicio de sesión, el botón sigue `unavailable` y "Monitor a la PC" espera hasta 3 min y se rinde. O dejás inicio de sesión automático (`netplwiz`, o Autologon de Sysinternals) o, después de prender, entrás vos y tocás el botón otra vez. El *Satellite Service* de HASS.Agent corre sin sesión, pero como servicio no ve los monitores: no sirve para ControlMyMonitor.
8. **Probá** desde Home Assistant (Herramientas para desarrolladores > Acciones) y después desde la pantalla de Buddy.

## Lo que no hace

- No sabe si la PC prendió o si el monitor cambió: dice si Home Assistant recibió el pedido. Lo demás lo ves en el monitor.
- El botón solo está en la pantalla principal (con Claude desktop conectado); con la pantalla de espera o con Bluetooth caído no hay panel.
- La API local (puerto 8766) no lo toca: solo la pantalla, en loopback, con el token de la página.
