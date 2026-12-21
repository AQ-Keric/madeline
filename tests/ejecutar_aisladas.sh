#!/usr/bin/env bash
# El lanzador falla antes de iniciar Python si falta alguna capa de aislamiento.
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
repo=$(pwd -P)

if (( $# > 1 )) || [[ ${1:-} != "" && ${1:-} != "--sondas" ]]; then
    echo 'Uso: bash tests/ejecutar_aisladas.sh [--sondas]' >&2
    exit 2
fi
for herramienta in bwrap cc python3-config; do
    if ! command -v "$herramienta" >/dev/null; then
        echo "Falta $herramienta. Consulta tests/AISLAMIENTO.md." >&2
        exit 2
    fi
done
if [[ ! -x .venv/bin/python ]]; then
    echo 'Falta el intérprete de .venv.' >&2
    exit 2
fi

soporte=$(mktemp -d /tmp/madeline-aislamiento-linux.XXXXXX)
marca="$repo/data/avatar_activo"
huella() {
    if [[ -e "$marca" || -L "$marca" ]]; then
        stat --printf='%d %i %s %y %z\n' -- "$marca"
    else
        printf 'ausente\n'
    fi
}
anterior=$(huella)
limpiar() {
    local resultado=$?
    trap - EXIT
    if [[ $(huella) != "$anterior" ]]; then
        echo 'La marca real del avatar cambió durante la ejecución.' >&2
        resultado=1
    else
        echo 'Marca real del avatar: metadatos sin cambios.'
    fi
    rm -rf -- "$soporte"
    exit "$resultado"
}
trap limpiar EXIT
# python3-config corresponde al intérprete de sistema que usa la .venv.
read -r -a cflags <<< "$(python3-config --embed --cflags)"
read -r -a ldflags <<< "$(python3-config --embed --ldflags)"
cc -std=c11 -Wall -Wextra -Werror "${cflags[@]}" tests/aislamiento_linux.c \
    "${ldflags[@]}" -lseccomp -o "$soporte/arranque"
printf 'marca externa ficticia\n' > "$soporte/avatar_activo"
readlink /proc/self/ns/pid > "$soporte/pid_namespace"
readlink /proc/self/ns/net > "$soporte/net_namespace"

bwrap --unshare-all --unshare-user --disable-userns --die-with-parent --new-session \
    --cap-drop ALL --clearenv \
    --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib /lib64 \
    --proc /proc --remount-ro /proc --dev /dev \
    --tmpfs /tmp --tmpfs /run --tmpfs /home --dir /home/pruebas \
    --ro-bind "$repo/server" /madeline/server --ro-bind "$repo/tests" /madeline/tests \
    --ro-bind "$repo/scripts/madeline_escucha.py" /madeline/scripts/madeline_escucha.py \
    --ro-bind "$repo/.venv" /madeline/.venv --tmpfs /madeline/data \
    --ro-bind "$soporte" /sondas --remount-ro / \
    --setenv HOME /home/pruebas --setenv PATH /usr/bin --setenv LC_ALL C.UTF-8 \
    --chdir /madeline \
    /sondas/arranque /madeline/.venv/bin/python -I -S -B tests/suite_aislada.py "$@" </dev/null 2>&1 \
    | tee "$soporte/resultado"

fase=suite
if [[ ${1:-} == "--sondas" ]]; then
    fase=sondas
fi
if ! grep -qx "Madeline: fase $fase completada" "$soporte/resultado"; then
    echo 'La ejecución terminó sin confirmar las comprobaciones internas.' >&2
    exit 1
fi
