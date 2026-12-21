"""Comprueba la barrera con destinos ficticios, antes de ejecutar la suite."""

from aislamiento_escritorio import ejecutar_python_protegido


SONDAS = {
    "socket.connect": '''
import os
import socket
with socket.socket(socket.AF_UNIX) as canal:
    canal.connect(os.path.join(os.environ["XDG_RUNTIME_DIR"], "escritorio-ficticio.sock"))
''',
    "subprocess.Popen": '''
import os
import subprocess
subprocess.run([os.path.join(os.environ["XDG_RUNTIME_DIR"], "programa-ficticio")])
''',
    "os.system": '''
import os
os.system("programa-ficticio-de-prueba-madeline")
''',
}


def main():
    for evento, codigo in SONDAS.items():
        # Incluso si código bajo prueba captura el error, el proceso debe fallar.
        sonda = (
            "try:\n"
            + "".join(f"    {linea}\n" for linea in codigo.strip().splitlines())
            + "except Exception as error:\n"
            + "    print(type(error).__name__)\n"
        )
        resultado = ejecutar_python_protegido(sonda)
        esperado = f"Operación sin simular bloqueada: {evento}"
        if (resultado.returncode != 1 or "AccesoNoSimulado" not in resultado.stdout
                or esperado not in resultado.stderr):
            raise AssertionError((evento, resultado.returncode, resultado.stdout, resultado.stderr))
        print(f"{evento}: bloqueado antes de acceder; el error capturado conserva salida 1")

    limpio = ejecutar_python_protegido("print('hijo protegido')")
    if limpio.returncode != 0 or limpio.stdout.strip() != "hijo protegido":
        raise AssertionError((limpio.returncode, limpio.stdout, limpio.stderr))
    print("Hijo protegido sin operaciones externas: salida 0")


def verificar_kernel():
    """Sondas que llegan al kernel sin depender de los eventos de CPython."""
    import ctypes
    import errno
    import os
    from pathlib import Path
    import socket

    for nombre in ("pid", "net"):
        exterior = Path(f"/sondas/{nombre}_namespace").read_text().strip()
        if os.readlink(f"/proc/self/ns/{nombre}") == exterior:
            raise AssertionError(f"Espacio de nombres {nombre} compartido con el host")

    marca = Path("/sondas/avatar_activo")
    try:
        marca.unlink()
    except OSError as error:
        if error.errno != errno.EROFS:
            raise
    else:
        raise AssertionError("Se eliminó la marca ficticia montada en solo lectura")
    try:
        marca.write_text("alterada")
    except OSError as error:
        if error.errno != errno.EROFS:
            raise
    else:
        raise AssertionError("Se escribió en el montaje de solo lectura")
    if marca.read_text() != "marca externa ficticia\n":
        raise AssertionError("La marca exterior ficticia cambió")

    libc = ctypes.CDLL(None, use_errno=True)
    destino = b"/tmp/sonda-hyprland-ficticia.sock"
    direccion = socket.AF_UNIX.to_bytes(2, os.sys.byteorder) + destino + b"\0"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as canal:
        rc = libc.connect(canal.fileno(), direccion, len(direccion))
        if rc != -1 or ctypes.get_errno() != errno.EPERM:
            raise AssertionError("connect nativo no fue bloqueado por seccomp")

    # Si seccomp falla, este comando inocuo sustituye Python y desaparece el
    # marcador exigido por el padre. No hay un ejecutable gráfico en la sonda.
    comando = b"/usr/bin/true"
    argv = (ctypes.c_char_p * 2)(comando, None)
    envp = (ctypes.c_char_p * 1)(None)
    rc = libc.execve(comando, argv, envp)
    if rc != -1 or ctypes.get_errno() != errno.EPERM:
        raise AssertionError("execve nativo no fue bloqueado por seccomp")
    rc = libc.execveat(-100, comando, argv, envp, 0)
    if rc != -1 or ctypes.get_errno() != errno.EPERM:
        raise AssertionError("execveat nativo no fue bloqueado por seccomp")
    pid = libc.fork()
    if pid == 0:
        os._exit(1)
    if pid > 0:
        os.waitpid(pid, 0)
        raise AssertionError("fork nativo no fue bloqueado por seccomp")
    if ctypes.get_errno() != errno.EPERM:
        raise AssertionError("fork nativo falló por un motivo distinto de seccomp")

    print("Kernel: archivo de solo lectura; IPC, exec y fork bloqueados; PID y red separados")


def verificar_padre_e_hijo():
    verificar_kernel()
    hijo = ejecutar_python_protegido("from verificar_aislamiento import verificar_kernel; verificar_kernel()")
    if hijo.returncode != 0 or "Kernel: archivo de solo lectura" not in hijo.stdout:
        raise AssertionError((hijo.returncode, hijo.stdout, hijo.stderr))
    print("Hijo: restricciones de archivos, IPC, ejecución y namespaces heredadas")


if __name__ == "__main__":
    main()
    verificar_padre_e_hijo()
