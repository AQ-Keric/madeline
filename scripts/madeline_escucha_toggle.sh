#!/bin/bash
# Pausa o reanuda la palabra de activación "Madeline" (Super+Shift+J).
PAUSA="/tmp/madeline_escucha_pausada"

if [ -f "$PAUSA" ]; then
    rm -f "$PAUSA"
    curl -s -m 2 -X POST "${MADELINE_URL:-http://127.0.0.1:8000}/callar" > /dev/null 2>&1 &
    notify-send "Madeline" "👂 Escucha activada: di \"Madeline\"." -t 2500 -u low
else
    touch "$PAUSA"
    notify-send "Madeline" "🔇 Escucha en pausa." -t 2500 -u low
fi
