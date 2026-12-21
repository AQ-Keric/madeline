# Suite aislada de Madeline

## Ejecución oficial

El lanzador oficial y obligatorio para la suite completa de Python es
`tests/ejecutar_aisladas.sh`. Desde la raíz del repositorio, ejecuta:

```bash
bash tests/ejecutar_aisladas.sh
```

Está prohibido ejecutar la suite completa directamente con `pytest` o
`python -m unittest discover` fuera del aislamiento, incluidos los accesos
desde editores o CI. Configura esos entornos para invocar el lanzador oficial.

## Requisitos

- Linux con Bash, Bubblewrap (`bwrap`), espacios de nombres de usuario
  habilitados y seccomp. El lanzador usa la distribución de bibliotecas de
  CachyOS bajo `/usr/lib`.
- Un compilador C disponible como `cc`, encabezados UAPI de Linux y libseccomp
  con sus encabezados de desarrollo.
- CPython de sistema con biblioteca, encabezados y `python3-config --embed`.
  La `.venv` del repositorio debe usar ese mismo CPython y tener instaladas
  las dependencias de `requirements.txt`.

## Sondas y fallos

Para validar el aislamiento sin cargar la suite completa, ejecuta:

```bash
bash tests/ejecutar_aisladas.sh --sondas
```

Las sondas comprueban en el proceso principal y en un auxiliar el bloqueo de
ejecución externa, conexiones IPC y escrituras sobre un archivo ficticio de
solo lectura. También ejecutan la regresión de la marca del avatar. La
ejecución completa repite estas comprobaciones antes de descubrir las pruebas.

Si falta una dependencia, no puede instalarse una barrera o falla una
comprobación previa, el lanzador termina con error antes de ejecutar la suite.
Un fallo de la suite, una infracción registrada o la ausencia de la
confirmación interna de finalización también producen un código de salida
distinto de cero. Revisa el primer error y repite `--sondas` después de
corregirlo. Si el host no admite el aislamiento, usa el mismo lanzador en una
VM Linux dedicada, sin montar el escritorio, la carpeta personal ni otros
datos reales. El lanzador carece de un modo con aislamiento reducido.

## Alcance del aislamiento

Bubblewrap crea espacios de nombres independientes de PID, red e IPC, monta
`/proc` en solo lectura y construye `/home`, `/run`, `/tmp` y los datos del
proyecto sobre almacenamiento temporal. Solo expone el sistema de dependencias,
el código, las pruebas y las sondas de solo lectura. El lanzador nativo
crea los auxiliares antes de inicializar CPython y aplica seccomp en cada
proceso. El filtro bloquea toda ejecución externa y la creación de nuevos
procesos, permite hilos y bloquea conexiones a sockets, el envío a destinos
explícitos y el paso de descriptores. Cada comprobación de importación usa
un auxiliar distinto con un CPython recién inicializado, sin cargar `site`.
El hook de auditoría de Python identifica los intentos no simulados y los hace
visibles como error de suite, incluso si Madeline captura la excepción.

La marca del avatar, el estado de teclado y los archivos locales con rutas
fijas bajo `data/` se resuelven en un montaje temporal. Las rutas absolutas de
capturas, bandeja y audios bajo `/tmp` también quedan en un montaje temporal.
El lanzador contrasta los metadatos de la marca real antes y después, sin
leer su contenido ni pasarla a la suite. La regresión de avatar comprueba la
marca ficticia interna y una segunda marca ficticia de solo lectura.
