"""Protección de la suite, incluida la importación de Madeline y sus hijos de prueba."""

import atexit
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import traceback


if os.environ.get("MADELINE_PRUEBAS_LINUX") != "1" or not os.path.ismount("/madeline/data"):
    raise SystemExit("Ejecuta bash tests/ejecutar_aisladas.sh")


class AccesoNoSimulado(RuntimeError):
    """La prueba intentó realizar una operación que requiere un doble."""


_auxiliares = [
    tuple(map(int, auxiliar.split(",")))
    for auxiliar in os.environ.pop("MADELINE_AUXILIARES", "").split(";") if auxiliar
]
_hijos = set()
_infracciones = []
_directorio = tempfile.TemporaryDirectory(prefix="madeline-escritorio-test-")
os.environ["XDG_RUNTIME_DIR"] = _directorio.name
os.environ.setdefault(
    "MADELINE_HISTORIAL_MUSICA_PATH",
    os.path.join(_directorio.name, "historial_musica.json"),
)
os.environ.setdefault(
    "MADELINE_CACHE_LASTFM_PATH",
    os.path.join(_directorio.name, "cache_lastfm.json"),
)
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["GROQ_API_KEY"] = "test"
for variable in ("HYPRLAND_INSTANCE_SIGNATURE", "WAYLAND_DISPLAY", "DISPLAY",
                 "DBUS_SESSION_BUS_ADDRESS", "PULSE_SERVER", "PIPEWIRE_REMOTE"):
    os.environ.pop(variable, None)


def _vigilar(evento, argumentos):
    detalle = ""
    if evento in {"subprocess.Popen", "os.posix_spawn"}:
        ejecutable = argumentos[0]
        detalle = f" {os.path.basename(os.fsdecode(ejecutable))}"
    elif evento == "socket.bind":
        if argumentos[0].family != socket.AF_UNIX:
            return
    elif evento in {"socket.connect", "socket.sendto", "socket.sendmsg"}:
        if argumentos[0].family not in (socket.AF_UNIX, socket.AF_INET, socket.AF_INET6):
            return
    elif evento == "os.kill":
        if argumentos[0] in _hijos:
            return
    elif evento not in {"os.system", "os.exec", "os.fork",
                        "os.forkpty", "pty.spawn", "os.killpg"}:
        return
    pila = traceback.extract_stack()[:-1]
    origen = [f"{Path(marco.filename).name}:{marco.lineno}"
              for marco in pila if Path(marco.filename).parent.name in {"tests", "server", "services"}]
    mensaje = f"Operación sin simular bloqueada: {evento}{detalle} ({' → '.join(origen[-4:])})"
    _infracciones.append(mensaje)
    print(mensaje, file=sys.stderr, flush=True)
    raise AccesoNoSimulado(mensaje)


def comprobar_infracciones():
    if _infracciones:
        raise AccesoNoSimulado("\n".join(_infracciones))


def _avisar_infracciones():
    if _infracciones:
        print("\n" + "\n".join(_infracciones), file=sys.stderr, flush=True)
        sys.stdout.flush()
        _directorio.cleanup()
        # unittest o la aplicación pueden haber capturado el error inicial.
        os._exit(1)


sys.addaudithook(_vigilar)
atexit.register(_avisar_infracciones)


_run = subprocess.run


def _run_con_version_simulada(*args, **kwargs):
    comando = args[0] if args else kwargs.get("args")
    # La detección de versión ocurre al importar el servicio Hyprland.
    if comando in (["Hyprland", "--version"], ["hyprctl", "version"]):
        return subprocess.CompletedProcess(comando, 0, stdout="Hyprland 0.57.0\n", stderr="")
    return _run(*args, **kwargs)


subprocess.run = _run_con_version_simulada


_which = shutil.which


def _which_sin_avatar(comando, *args, **kwargs):
    # La marca local puede pedir lanzar Quickshell al importar el servidor.
    if comando == "qs":
        return None
    return _which(comando, *args, **kwargs)


shutil.which = _which_sin_avatar


class _Auxiliar:
    def __init__(self, pid, salida, error):
        self.pid = pid
        self.returncode = None
        self._salida = salida
        self._error = error

    def poll(self):
        if self.returncode is None:
            pid, estado = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.returncode = os.waitstatus_to_exitcode(estado)
        return self.returncode

    def wait(self, timeout=10):
        vencimiento = time.monotonic() + timeout
        while self.poll() is None:
            if time.monotonic() >= vencimiento:
                raise subprocess.TimeoutExpired("Python auxiliar aislado", timeout)
            time.sleep(0.01)
        return self.returncode

    def terminate(self):
        os.kill(self.pid, signal.SIGTERM)

    def kill(self):
        os.kill(self.pid, signal.SIGKILL)

    def resultados(self):
        for descriptor in (self._salida, self._error):
            os.lseek(descriptor, 0, os.SEEK_SET)
            with open(descriptor, encoding="utf-8", closefd=False) as archivo:
                yield archivo.read()


@contextmanager
def python_protegido(codigo):
    """Entrega el código a un hijo creado antes de inicializar Python."""
    if not _auxiliares:
        raise RuntimeError("No quedan auxiliares Linux preiniciados")
    pid, entrada, salida, error = _auxiliares.pop(0)
    proceso = _Auxiliar(pid, salida, error)
    _hijos.add(pid)
    try:
        with open(entrada, "wb") as canal:
            canal.write(codigo.encode("utf-8") + b"\0")
        yield proceso
    finally:
        try:
            if proceso.poll() is None:
                proceso.kill()
                proceso.wait()
        finally:
            _hijos.discard(pid)
            os.close(salida)
            os.close(error)


def ejecutar_python_protegido(codigo, *, timeout=10):
    with python_protegido(codigo) as proceso:
        estado = proceso.wait(timeout)
        stdout, stderr = proceso.resultados()
    return subprocess.CompletedProcess("Python auxiliar aislado", estado, stdout, stderr)
