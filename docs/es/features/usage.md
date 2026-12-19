# Medidor de uso (opcional)

Qué tan lleno está tu plan de Claude, en la pantalla: la sesión de 5 horas, la semana de todos los modelos y la semana de un modelo (por ejemplo "Fable"), cada una con su porcentaje, una barra y cuándo se reinicia. La barra pasa a ámbar desde el 80 por ciento y a rojo desde el 95, y cruzar cualquiera de los dos deja un [aviso](notices.md) una vez por ventana y período. Los números que nadie refresca en 30 minutos desaparecen (un porcentaje viejo es peor que ninguno); a los 15 minutos se atenúan.

Mientras hay números frescos, el medidor ocupa el lugar de la fila "tokens hoy / aprobadas / denegadas" y se la devuelve cuando se acaban. Necesita la [API local](../local-api.md).

## De dónde salen los números

El daemon no puede saberlos: Claude solo se los dice a las apps que los muestran y el protocolo Hardware Buddy no trae ninguno. Hay dos fuentes, las dos sin leer ningún token ni credencial:

| Fuente | Cómo |
|---|---|
| **Claude desktop** | Su tarjeta de uso. Dentro de una sesión de Claude la herramienta `get_usage` la devuelve; `tools/usage_push.py --desktop` toma por la entrada estándar ese JSON del `plan` |
| **Claude Code en una terminal** | La línea de estado recibe `rate_limits` en cada respuesta. `tools/usage_tap.py` va delante de tu comando de línea de estado, guarda solo esos números en `~/.cache/claude-buddy/usage.json` y deja pasar todo lo demás intacto; `tools/usage_push.py` sin opciones manda ese archivo |

```json
{"statusLine": {"type": "command",
  "command": "/usr/bin/python3 /ruta/a/claude-buddy/tools/usage_tap.py | bash /ruta/a/tu-linea-de-estado.sh"}}
```

Claude desktop no corre la línea de estado, así que alguien tiene que pedirle los números de vez en cuando (por ejemplo una tarea programada que llame a `get_usage` y se lo pase a `usage_push.py --desktop`). Cada corrida así es una sesión de Claude: gasta uso propio, no la hagas muy seguido.

## `POST /usage`

`{"v":1,"windows":[{"key":"five_hour","pct":10,"resets_in":480},{"key":"week","pct":63,"resets_in":20280},{"key":"week_model","label":"Fable","pct":87,"resets_in":20280}]}` reemplaza el último reporte. `resets_in` son los **segundos que faltan**, no una hora del reloj, así que el reloj del Pi no importa. Hasta 4 ventanas; `pct` se recorta a 0..100; un tipo o forma equivocados es `400`. Comparte el presupuesto de pedidos del censo. Solo en memoria: reiniciar el daemon lo borra (y no repite avisos viejos).

`tools/usage_push.py` sigue las mismas reglas que `tools/notify.py` (misma URL y token, 3 segundos, nunca reintenta, salida 0 entregado, 1 no entregado, 2 uso incorrecto).

La vista trae `usage: {windows: [{key, pct, resets_min, label?}], age_min}` o `null`; los tiempos van en minutos enteros para que la vista no cambie cada segundo. El modo demo muestra números inventados.
