#!/bin/bash

PID_FILE="/tmp/madeline_mic.pid"
AUDIO_REF_FILE="/tmp/madeline_mic.audio"
LOCK_FILE="/tmp/madeline_mic.lock"
MADELINE_URL="${MADELINE_URL:-http://127.0.0.1:8000}"

exec 9>"$LOCK_FILE"
flock -x 9

if [ -f "$PID_FILE" ]; then
    # ------------------------------------------
    # SOLTAR WIN+J (Detener y enviar)
    # ------------------------------------------
    PID=$(cat "$PID_FILE" 2>/dev/null)
    AUDIO_FILE=$(cat "$AUDIO_REF_FILE" 2>/dev/null)
    rm -f "$PID_FILE" "$AUDIO_REF_FILE"

    if ! [[ "$PID" =~ ^[0-9]+$ ]]; then
        [ -n "$AUDIO_FILE" ] && rm -f "$AUDIO_FILE"
        flock -u 9
        exec 9>&-
        notify-send "Madeline" "Error: PID de grabación inválido." -t 3000 -u critical
        exit 1
    fi

    # ¡Magia! Esperamos medio segundo para atrapar la última palabra
    sleep 0.6

    kill -INT "$PID" 2>/dev/null
    for _ in $(seq 1 30); do
        kill -0 "$PID" 2>/dev/null || break
        sleep 0.05
    done
    if kill -0 "$PID" 2>/dev/null; then
        kill -TERM "$PID" 2>/dev/null
        for _ in $(seq 1 10); do
            kill -0 "$PID" 2>/dev/null || break
            sleep 0.05
        done
    fi

    flock -u 9
    exec 9>&-

    notify-send "Madeline" "Procesando orden..." -t 2000 -u low

    if [ -z "$AUDIO_FILE" ] || [ ! -f "$AUDIO_FILE" ]; then
        notify-send "Madeline" "Error: Audio vacío." -t 3000 -u critical
        exit 1
    fi

    FILE_SIZE=$(stat -c%s "$AUDIO_FILE" 2>/dev/null)
    if [ -z "$FILE_SIZE" ] || [ "$FILE_SIZE" -lt 100 ]; then
        notify-send "Madeline" "Error: Audio vacío." -t 3000 -u critical
        rm -f "$AUDIO_FILE"
        exit 1
    fi

    # Mandamos el audio DIRECTO a nuestra API local
    RESPUESTA=$(curl -s -m 120 -X POST "${MADELINE_URL}/comando_audio" \
         -H "accept: application/json" \
         -F "audio=@${AUDIO_FILE}")
    CODIGO=$?

    rm -f "$AUDIO_FILE"

    # Antes la respuesta se descartaba: si Madeline fallaba o no
    # entendía, no te enterabas. Ahora se muestra el error (o lo que
    # respondió) en una notificación.
    if [ $CODIGO -ne 0 ] || [ -z "$RESPUESTA" ]; then
        notify-send "Madeline" "No pude contactar al servidor." -t 4000 -u critical
        exit 1
    fi

    ERROR=$(echo "$RESPUESTA" | jq -r '.detail // empty' 2>/dev/null)
    if [ -n "$ERROR" ]; then
        notify-send "Madeline" "$ERROR" -t 4000 -u critical
        exit 1
    fi

    TEXTO=$(echo "$RESPUESTA" | jq -r '.response // empty' 2>/dev/null)
    [ -n "$TEXTO" ] && notify-send "Madeline" "$TEXTO" -t 6000 -u low
    exit 0
fi

# ------------------------------------------
# PRESIONAR WIN+J (Grabar)
# ------------------------------------------
AUDIO_FILE=$(mktemp /tmp/madeline_voz.XXXXXX.wav) || {
    flock -u 9
    exec 9>&-
    notify-send "Madeline" "Error: No pude crear archivo temporal." -t 3000 -u critical
    exit 1
}

notify-send "Madeline" "🎙️ Escuchando..." -t 2000 -u low

# Callamos a Madeline apenas empieza la grabación (en segundo plano,
# para no atrasar el micrófono), así no se graba su propia voz.
curl -s -m 2 -X POST "${MADELINE_URL}/callar" > /dev/null 2>&1 &

parecord --file-format=wav --channels=1 --rate=16000 "$AUDIO_FILE" 2>/dev/null &
echo $! > "$PID_FILE"
printf '%s' "$AUDIO_FILE" > "$AUDIO_REF_FILE"

flock -u 9
exec 9>&-
