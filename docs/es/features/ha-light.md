# Luz de permiso (opcional)

Cuando hay un permiso esperando y no estás mirando la pantalla, una luz del cuarto parpadea. La Pi le avisa a Home Assistant con un **webhook** y una automatización de allá hace pulsar el foco. Apagada hasta que la configurés.

Buddy no guarda ningún token de Home Assistant. Un token de larga duración puede hacer todo lo que tu usuario hace en la casa; un id de webhook solo dispara esa automatización. Quien se lleve la tarjeta SD, como mucho, hace parpadear una luz.

## Qué manda Buddy

Cuentan todas las fuentes de permisos (Claude desktop por Bluetooth, Claude Code en una terminal, Hermes): el daemon mira su única cola de aprobaciones y manda un `POST` con un cuerpo JSON:

| Cuándo | Cuerpo |
|---|---|
| La cola pasa de vacía a no vacía | `{"estado": "pide", "pendientes": 1, "luz": "light.escritorio"}` |
| Se vacía otra vez (contestado, retirado o vencido) | `{"estado": "listo", "pendientes": 0, "luz": "light.escritorio"}` |

- Un pedido por cambio, en segundo plano, 2 s de tope, sin reintentos. Un Home Assistant caído nunca atrasa un permiso: sale en la pantalla como siempre, y la terminal dice una vez que Home Assistant no contestó (y una vez cuando vuelve a contestar).
- Un segundo permiso mientras espera el primero no vuelve a parpadear. Un permiso contestado antes de que saliera nada no manda nada.
- `luz` va solo si pusiste `light`. Nada del permiso en sí (herramienta, comando, sesión) se manda nunca.
- No sigue redirecciones e ignora las variables de proxy: Buddy le habla solo a la dirección de su archivo, nunca a una que le manden.

## En la Pi: `ha.json`

```json
{
  "webhook": "http://192.168.1.20:8123/api/webhook/<id largo al azar>",
  "light": "light.escritorio",
  "night": false
}
```

| Llave | Qué es |
|---|---|
| `webhook` | Obligatoria. `http://` o `https://`, ruta `/api/webhook/<id>`. El id es la contraseña: al menos 16 caracteres de `A-Za-z0-9_-`. Hacé uno con `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`. Usá la dirección de la **LAN** de Home Assistant, no la de Tailscale (ver abajo) |
| `light` | Opcional. El `entity_id` del foco (`light.<nombre>`), que va como `luz` para que la automatización sepa cuál hacer parpadear. Sin él, elige la automatización |
| `night` | Opcional, por defecto `false`: dentro de la franja de noche (`--night`, de 23:00 a 07:00 por defecto, con la hora de tu compu) la luz no parpadea. Un permiso que empezó de noche sigue sin parpadear aunque la noche termine mientras espera. `true` parpadea a cualquier hora. Con `--night off` no hay noche y siempre parpadea |

Ponelo en `~/.config/claude-buddy/ha.json` y hacele `chmod 600` (un archivo que otros pueden leer funciona, con un aviso). El daemon lo lee una vez al arrancar; reinicialo después de cambiarlo:

```bash
systemctl --user restart claude-buddy
journalctl --user-unit claude-buddy -n 20    # "Luz de permiso: Home Assistant en 192.168.1.20:8123, ..."
```

`--ha auto` (por defecto) usa ese archivo si existe y se queda apagada sin decir nada si no; `--ha off` lo ignora; `--ha <archivo>` lee otro. Un archivo que falta o está mal es una línea de aviso y el daemon sigue sin la luz. La URL nunca se imprime ni se registra, solo su host.

## En Home Assistant: la automatización

Ajustes > Automatizaciones > Crear > Editar en YAML. Cambiá el id del webhook por el tuyo y el foco por defecto por tu Yeelight. La Yeelight necesita **LAN Control** prendido en la app de Yeelight.

```yaml
alias: Buddy - luz de permiso
description: Hace parpadear una luz mientras Claude Buddy tiene un permiso esperando
mode: restart
triggers:
  - trigger: webhook
    webhook_id: "PONE-TU-ID-LARGO-AL-AZAR"
    allowed_methods: [POST]
    local_only: true
variables:
  foco: "{{ trigger.json.luz | default('light.escritorio') }}"
actions:
  - choose:
      - conditions: "{{ trigger.json.estado == 'pide' }}"
        sequence:
          - action: scene.create
            data:
              scene_id: buddy_antes
              snapshot_entities: "{{ [foco] }}"
          - action: yeelight.start_flow
            target:
              entity_id: "{{ foco }}"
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
              entity_id: scene.buddy_antes
      - conditions: "{{ trigger.json.estado == 'listo' }}"
        sequence:
          - action: scene.turn_on
            target:
              entity_id: scene.buddy_antes
            continue_on_error: true
```

Cómo se porta:

- `pide` guarda cómo está el foco (`scene.create`), lo hace pulsar 3 veces en ámbar y lo deja como estaba. El flujo tiene una cantidad fija de pulsos, así que una Pi que se reinicia a la mitad nunca deja la luz parpadeando.
- `listo` corta un parpadeo que sigue (`mode: restart` frena la corrida de `pide`) y deja el foco como estaba. Si el parpadeo ya terminó, vuelve a poner lo que ya había.
- `local_only: true` (el valor por defecto de Home Assistant) solo acepta pedidos de tu red. Su documentación no dice si las direcciones de Tailscale (100.x) cuentan como locales; por eso `ha.json` apunta a la dirección de la LAN.
- Para parpadear de otra forma se cambia solo la automatización: `light.turn_on` con `flash: short` sirve para muchos focos, pero no todas las integraciones lo respetan; por eso el ejemplo usa el flujo propio de Yeelight. Una Yeelight acepta 60 comandos por minuto; esto usa unos diez por permiso.

Sin probar todavía contra un Home Assistant real: el YAML de arriba sigue la documentación de Home Assistant (disparador webhook, `scene.create`, `yeelight.start_flow`), pero falta la primera corrida real. Si un paso falla, la traza de la automatización (Ajustes > Automatizaciones > la automatización > Trazas) dice cuál.

## Probarla

`buddy.py demo --ha ~/.config/claude-buddy/ha.json` corre la demo guionada; su permiso aparece a los 30 segundos de cada vuelta de 100 y se va a los 90, así que la luz debería parpadear a los 0:30 y recibir `listo` a los 1:30 (o cuando toques). En la demo la luz se usa solo si se pasa `--ha`, así grabar un video no hace parpadear el cuarto por sorpresa.

Sin Home Assistant, un endpoint de mentira muestra lo que llega:

```bash
python3 -c "
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        print(self.rfile.read(int(self.headers['Content-Length'])).decode(), flush=True)
        self.send_response(200); self.send_header('Content-Length', '0'); self.end_headers()
http.server.HTTPServer(('127.0.0.1', 18123), H).serve_forever()"
```

con `"webhook": "http://127.0.0.1:18123/api/webhook/prueba-0123456789abcdef"` en un `ha.json` de prueba.
