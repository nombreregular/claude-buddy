#!/bin/bash
# Pone la pantalla del Pi en modo demo (datos inventados, para videos) y la devuelve sola al servicio normal.
#
#   tools/demo.sh [start] [MINUTOS] [es|en]   para el servicio, corre `buddy.py demo` y programa la vuelta (30 y en por defecto)
#   tools/demo.sh stop                        vuelve ya al servicio normal
#   tools/demo.sh status                      dice si el demo está corriendo y cuánto falta
#
# Se corre EN el Pi, con el servicio de usuario `claude-buddy` (ver claude-buddy.service). Mientras dure el demo el Pi no está
# conectado a Claude desktop: no llegan permisos ni hilos. La vuelta es un temporizador de systemd (no depende de esta terminal).
set -eu

SERVICE="claude-buddy"
DEMO="buddy-demo"
BACK="buddy-demo-back"
HERE="$(cd "$(dirname "$0")/.." && pwd -P)"
PY="$HERE/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3)"

say() { printf '%s\n' "$*"; }
cmd="${1:-start}"
case "$cmd" in
  start)
    minutes="${2:-30}"; lang="${3:-en}"
    case "$minutes" in ''|*[!0-9]*) say "error: MINUTOS tiene que ser un número entero" >&2; exit 2 ;; esac
    [ "$minutes" -ge 1 ] && [ "$minutes" -le 240 ] || { say "error: MINUTOS entre 1 y 240" >&2; exit 2; }
    case "$lang" in es|en) ;; *) say "error: el idioma es es o en" >&2; exit 2 ;; esac
    systemctl --user stop "$BACK.timer" "$DEMO.service" 2>/dev/null || true
    # primero la vuelta, así si algo falla después el servicio igual se reanuda
    systemd-run --user --quiet --unit="$BACK" --on-active="${minutes}min" \
      /bin/sh -c "systemctl --user stop $DEMO; systemctl --user start $SERVICE"
    systemctl --user stop "$SERVICE"
    systemd-run --user --quiet --unit="$DEMO" -p RuntimeMaxSec="$((minutes * 60 + 60))" \
      "$PY" "$HERE/buddy.py" demo --lang "$lang"
    say "Modo demo ($lang) por $minutes min. Para volver ya: $0 stop"
    ;;
  stop)
    systemctl --user stop "$BACK.timer" "$DEMO.service" 2>/dev/null || true
    systemctl --user start "$SERVICE"
    say "Servicio normal de vuelta."
    ;;
  status)
    if systemctl --user is-active --quiet "$DEMO.service"; then
      say "Demo corriendo."
      systemctl --user list-timers --no-pager 2>/dev/null | grep "$BACK" || true
    else
      say "Demo apagado (servicio: $(systemctl --user is-active "$SERVICE" || true))."
    fi
    ;;
  *) say "uso: $0 [start [MINUTOS] [es|en] | stop | status]" >&2; exit 2 ;;
esac
