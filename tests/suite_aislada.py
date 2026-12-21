"""Entrada de Python que usa el lanzador Linux, con el recorrido de sondas obligatorio."""

import os
from pathlib import Path
import sys
import unittest


if os.environ.get("MADELINE_PRUEBAS_LINUX") != "1" or not os.path.ismount("/madeline/data"):
    raise SystemExit("Ejecuta bash tests/ejecutar_aisladas.sh")

pruebas = Path(__file__).resolve().parent
proyecto = pruebas.parent
version = f"python{sys.version_info.major}.{sys.version_info.minor}"
sys.path[:0] = [str(pruebas), str(proyecto / "server"), str(proyecto),
                str(proyecto / ".venv" / "lib" / version / "site-packages")]

from aislamiento_escritorio import comprobar_infracciones

if sys.argv[1:2] == ["--auxiliar"]:
    exec(sys.argv[2])
    comprobar_infracciones()
    raise SystemExit(0)

from verificar_aislamiento import main as verificar, verificar_padre_e_hijo

verificar()
verificar_padre_e_hijo()
from test_madeline import TestAvatarAislado

regresion = unittest.TestSuite([TestAvatarAislado("test_esconder_solo_elimina_la_marca_interna")])
if not unittest.TextTestRunner(verbosity=2).run(regresion).wasSuccessful():
    raise SystemExit(1)
comprobar_infracciones()
if sys.argv[1:] == ["--sondas"]:
    print("Madeline: fase sondas completada", flush=True)
    raise SystemExit(0)
suite = unittest.defaultTestLoader.discover(str(pruebas))


class ResultadoAislado(unittest.TextTestResult):
    def startTest(self, test):
        from entorno import memoria

        # Los casos que llaman memoria directamente arrancan como un proceso
        # nuevo. La barrera permanece activa durante todo el caso de prueba.
        with memoria._lock_admision:
            if memoria._runtime is None and not memoria._activas_previas:
                memoria._permitir_admision_previa = True
        super().startTest(test)


resultado = unittest.TextTestRunner(verbosity=2, resultclass=ResultadoAislado).run(suite)
comprobar_infracciones()
if resultado.wasSuccessful():
    print("Madeline: fase suite completada", flush=True)
raise SystemExit(0 if resultado.wasSuccessful() else 1)
