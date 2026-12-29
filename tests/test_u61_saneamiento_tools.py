"""Tests dedicados de Stage 6 — U-6.1 (saneamiento de tools, bluetooth, B1, F-01 y visión)."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from typing import Any
import unittest
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
SERVER_DIR = ROOT_DIR / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from core.conversacion import (  # noqa: E402
    COMANDOS_INFORMATIVOS,
    COMANDOS_OPERATIVOS,
    DesambiguacionPendiente,
    GestorEstadoConversacional,
    OpcionDesambiguacion,
)
from core.intenciones import resolver_referente_contextual  # noqa: E402
from resultado import EstadoResultado, Resultado  # noqa: E402
from services.llm import (  # noqa: E402
    GeminiProvider,
    LLMResponse,
    LLMToolCall,
    LLMUsage,
    RespuestaVisionTexto,
)


async def _paso_runtime_mock(_recurso: str, _etiqueta: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
    import madeline_server

    if fn is madeline_server.ejecutar_en_hilo:
        return args[0](*args[1:], **kwargs)
    res = fn(*args, **kwargs)
    return await res if inspect.isawaitable(res) else res


class TestU61SaneamientoTools(unittest.TestCase):
    """Batería aislada de aceptación para Stage 6 — U-6.1."""

    def setUp(self) -> None:
        import madeline_server

        self._tmpdir = tempfile.TemporaryDirectory()
        self.metrics_path = Path(self._tmpdir.name) / "llm_metrics.jsonl"
        self._env_patch = mock.patch.dict(
            os.environ,
            {"MADELINE_LLM_METRICS_PATH": str(self.metrics_path)},
        )
        self._env_patch.start()
        self._log_conv_patch = mock.patch.object(
            madeline_server,
            "LOG_CONVERSACIONES",
            str(Path(self._tmpdir.name) / "conversaciones.jsonl"),
        )
        self._log_sin_tema_patch = mock.patch.object(
            madeline_server,
            "LOG_SIN_TEMA",
            str(Path(self._tmpdir.name) / "frases_sin_tema.log"),
        )
        self._log_conv_patch.start()
        self._log_sin_tema_patch.start()
        madeline_server.gestor_estado_conversacional.reiniciar_todo()
        madeline_server.memoria_contexto["confirmacion_pendiente"] = None

    def tearDown(self) -> None:
        import madeline_server

        madeline_server.gestor_estado_conversacional.reiniciar_todo()
        madeline_server.memoria_contexto["confirmacion_pendiente"] = None
        self._log_sin_tema_patch.stop()
        self._log_conv_patch.stop()
        self._env_patch.stop()
        self._tmpdir.cleanup()

    # ------------------------------------------------------------
    # 1. actualizar_sistema eliminada; verificar_actualizaciones conservada
    # ------------------------------------------------------------

    def test_actualizar_sistema_eliminada_y_verificar_conservada(self):
        import madeline_server

        nombres_tools = {t["function"]["name"] for t in madeline_server.tools}
        nombres_cat = {t["function"]["name"] for t in madeline_server.catalogo_unificado_gemini()}

        self.assertEqual(len(madeline_server.tools), 26)
        self.assertEqual(len(nombres_cat), 33)
        self.assertNotIn("actualizar_sistema", nombres_tools)
        self.assertNotIn("actualizar_sistema", madeline_server.TOOLS_FUNCIONES)
        self.assertIsNone(madeline_server.catalogo_tools.obtener("actualizar_sistema"))
        self.assertNotIn("actualizar_sistema", nombres_cat)
        self.assertNotIn("actualizar_sistema", COMANDOS_OPERATIVOS)
        self.assertFalse(hasattr(madeline_server, "actualizar_sistema"))
        self.assertEqual(madeline_server.router_local("actualiza el sistema"), [])
        self.assertEqual(madeline_server.router_local("actualízate"), [])
        self.assertNotIn(
            "actualizar_sistema",
            {t["function"]["name"] for t in madeline_server.tools_necesarias("actualiza el sistema")},
        )

        # verificar_actualizaciones (solo lectura) intacta
        self.assertIn("verificar_actualizaciones", nombres_tools)
        self.assertIn("verificar_actualizaciones", madeline_server.TOOLS_FUNCIONES)
        self.assertIsNotNone(madeline_server.catalogo_tools.obtener("verificar_actualizaciones"))
        self.assertIn("verificar_actualizaciones", nombres_cat)
        self.assertIn("verificar_actualizaciones", COMANDOS_INFORMATIVOS)
        self.assertEqual(
            madeline_server.router_local("¿tengo actualizaciones pendientes?"),
            [("verificar_actualizaciones", {})],
        )

    # ------------------------------------------------------------
    # 2. buscar_en_web deshabilitada del catálogo activo y fail-closed
    # ------------------------------------------------------------

    def test_buscar_en_web_deshabilitada_y_bloqueada_fail_closed(self):
        import madeline_server

        nombres_tools = {t["function"]["name"] for t in madeline_server.tools}
        nombres_cat = {t["function"]["name"] for t in madeline_server.catalogo_unificado_gemini()}
        self.assertNotIn("buscar_en_web", nombres_tools)
        self.assertNotIn("buscar_en_web", madeline_server.TOOLS_FUNCIONES)
        self.assertIsNone(madeline_server.catalogo_tools.obtener("buscar_en_web"))
        self.assertNotIn("buscar_en_web", nombres_cat)
        self.assertIn("buscar_en_web", madeline_server._TOOLS_OCULTAS_LLM)
        self.assertNotIn("buscar_en_web", madeline_server.SYSTEM_PROMPT)

        prov_gemini = SimpleNamespace(nombre="gemini")
        prov_groq = SimpleNamespace(nombre="groq")
        # Búsqueda no negada/no conceptual: Groq recibe [], Gemini recibe catálogo estable de 33 sin buscar_en_web
        frase_busqueda = "busca información sobre el telescopio james webb"
        self.assertEqual(madeline_server.tools_necesarias(frase_busqueda), [])
        self.assertEqual(madeline_server.resolver_tools_para_proveedor(prov_groq, frase_busqueda), [])
        res_gemini = madeline_server.resolver_tools_para_proveedor(prov_gemini, frase_busqueda)
        nombres_gemini = {t["function"]["name"] for t in res_gemini}
        self.assertEqual(len(res_gemini), 33)
        self.assertNotIn("buscar_en_web", nombres_gemini)

        for frase in (
            "no abras steam",
            "si apago el pc ¿qué pasa?",
            "¿qué es flutter?",
        ):
            with self.subTest(frase=frase):
                self.assertEqual(madeline_server.tools_necesarias(frase), [])
                self.assertEqual(madeline_server.resolver_tools_para_proveedor(prov_gemini, frase), [])
                self.assertEqual(madeline_server.resolver_tools_para_proveedor(prov_groq, frase), [])

        # Si el LLM alucina buscar_en_web, se rechaza fail-closed sin ejecutar la función real
        prov_fake = SimpleNamespace(
            nombre="gemini",
            default_model="gemini-3.5-flash-lite",
            generar_respuesta=mock.AsyncMock(
                return_value=LLMResponse(
                    tool_calls=[
                        LLMToolCall(
                            id="tc_web",
                            nombre="buscar_en_web",
                            argumentos={"consulta": "test"},
                        )
                    ],
                    modelo="gemini-3.5-flash-lite",
                    proveedor="gemini",
                )
            ),
        )
        with (
            mock.patch.object(madeline_server, "obtener_llm_provider_async", mock.AsyncMock(return_value=prov_fake)),
            mock.patch.object(madeline_server, "ejecutar_trabajo_runtime", side_effect=_paso_runtime_mock),
            mock.patch.object(madeline_server, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)),
            mock.patch.object(madeline_server.memoria, "contexto_recuerdos", return_value=""),
            mock.patch.object(madeline_server.memoria, "dato_personal", return_value=None),
            mock.patch.object(madeline_server.memoria, "guardar_conversacion"),
            mock.patch.object(madeline_server, "buscar_en_web") as mock_web,
        ):
            resp = asyncio.run(
                madeline_server.procesar_mensaje(
                    madeline_server.ChatRequest(message="dime algo reciente"),
                    origen="pc",
                )
            )
        mock_web.assert_not_called()
        self.assertIn("no encontrada", resp.response.lower())

    # ------------------------------------------------------------
    # 3. Reparación de Bluetooth (stderr, ANSI, adaptador, emparejados, desconectar)
    # ------------------------------------------------------------

    def test_bluetooth_adaptador_stderr_emparejados_mac_y_ambiguedad(self):
        import madeline_server

        # (a) Schema sin enum estático
        tools_dict = {t["function"]["name"]: t["function"] for t in madeline_server.tools}
        self.assertNotIn("enum", tools_dict["conectar_bluetooth"]["parameters"]["properties"]["dispositivo"])
        self.assertNotIn("enum", tools_dict["desconectar_bluetooth"]["parameters"]["properties"]["dispositivo"])

        # (b) Lectura de stderr + limpieza ANSI en controlar_bluetooth
        cpe = subprocess.CalledProcessError(
            returncode=1,
            cmd=["bluetoothctl", "power", "on"],
            output="",
            stderr="\x1b[31mFailed to set power on: org.bluez.Error.Blocked (rfkill)\x1b[0m",
        )
        with mock.patch.object(madeline_server.subprocess, "run", side_effect=cpe):
            res_rf = madeline_server.controlar_bluetooth("encender")
        self.assertFalse(res_rf.ok)
        self.assertIn("rfkill", res_rf.mensaje.lower())
        self.assertNotIn("\x1b", res_rf.mensaje)

        # (c) verificar_adaptador_bluetooth detecta Powered: no / No default controller
        with mock.patch.object(
            madeline_server.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=0, stdout="Controller AA:BB:CC:DD:EE:FF\n\tPowered: no\n", stderr=""),
        ):
            ok_ap, msg_ap = madeline_server.verificar_adaptador_bluetooth()
        self.assertIs(ok_ap, False)
        self.assertIn("apagado", msg_ap.lower())

        with mock.patch.object(
            madeline_server.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=1, stdout="", stderr="No default controller available"),
        ):
            ok_nd, msg_nd = madeline_server.verificar_adaptador_bluetooth()
        self.assertIs(ok_nd, False)
        self.assertIn("adaptador", msg_nd.lower())

        # (d) Descubrimiento dinámico con fallback paired-devices + validación MAC
        def _fake_paired(cmd, **kwargs):
            if cmd == ["bluetoothctl", "devices", "Paired"]:
                return SimpleNamespace(returncode=1, stdout="", stderr="Invalid command")
            return SimpleNamespace(
                returncode=0,
                stdout=(
                    "Device INVALID_MAC Fake\n"
                    "Device -bad-mac Bad\n"
                    "Device 11:22:33:44:55:66 Sony WH-1000XM4\n"
                    "Device AA:BB:CC:DD:EE:11 JBL Go 3\n"
                    "Device AA:BB:CC:DD:EE:22 JBL Flip 6\n"
                ),
                stderr="",
            )

        with mock.patch.object(madeline_server.subprocess, "run", side_effect=_fake_paired):
            emp = madeline_server.listar_dispositivos_bluetooth_emparejados()
        self.assertEqual(len(emp), 3)
        self.assertEqual(emp[0], ("11:22:33:44:55:66", "Sony WH-1000XM4"))

        # Subcadena única resuelve MAC real; ambigüedad se rechaza sin adivinar
        with mock.patch.object(madeline_server, "listar_dispositivos_bluetooth_emparejados", return_value=emp):
            mac_ok, nombre_ok, err_ok = madeline_server.resolver_dispositivo_bluetooth("sony")
            self.assertEqual((mac_ok, nombre_ok, err_ok), ("11:22:33:44:55:66", "Sony WH-1000XM4", None))

            mac_amb, _, err_amb = madeline_server.resolver_dispositivo_bluetooth("jbl")
            self.assertIsNone(mac_amb)
            self.assertIn("varios dispositivos", (err_amb or "").lower())

            # Alias estático DISPOSITIVOS_BLUETOOTH sigue teniendo prioridad
            mac_alias, _, err_alias = madeline_server.resolver_dispositivo_bluetooth("alexa")
            self.assertEqual(mac_alias, madeline_server.DISPOSITIVOS_BLUETOOTH["alexa"])
            self.assertIsNone(err_alias)

        # (e) conectar_bluetooth usa stderr cuando stdout viene vacío y corta si adaptador apagado
        with (
            mock.patch.object(madeline_server, "resolver_dispositivo_bluetooth", return_value=("11:22:33:44:55:66", "Sony", None)),
            mock.patch.object(madeline_server, "verificar_adaptador_bluetooth", return_value=(False, "El adaptador Bluetooth está apagado. Enciéndelo primero.")),
            mock.patch.object(madeline_server.subprocess, "run") as mock_run,
        ):
            res_off = madeline_server.conectar_bluetooth("sony")
        self.assertFalse(res_off.ok)
        self.assertIn("apagado", res_off.mensaje.lower())
        mock_run.assert_not_called()

        with (
            mock.patch.object(madeline_server, "resolver_dispositivo_bluetooth", return_value=("11:22:33:44:55:66", "Sony", None)),
            mock.patch.object(madeline_server, "verificar_adaptador_bluetooth", return_value=(True, "")),
            mock.patch.object(madeline_server, "verificar_conexion_bluetooth", return_value=False),
            mock.patch.object(
                madeline_server.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=1, stdout="", stderr="\x1b[31mFailed to connect: br-connection-page-timeout\x1b[0m"),
            ),
        ):
            res_err = madeline_server.conectar_bluetooth("sony")
        self.assertFalse(res_err.ok)
        self.assertIn("br-connection-page-timeout", res_err.mensaje)
        self.assertNotIn("\x1b", res_err.mensaje)

        # (f) desconectar_bluetooth verificado
        with (
            mock.patch.object(madeline_server, "resolver_dispositivo_bluetooth", return_value=("11:22:33:44:55:66", "Sony", None)),
            mock.patch.object(madeline_server, "verificar_conexion_bluetooth", return_value=False),
            mock.patch.object(
                madeline_server.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout="Successful disconnected", stderr=""),
            ),
        ):
            res_desc = madeline_server.desconectar_bluetooth("sony")
        self.assertTrue(res_desc.ok)
        self.assertEqual(res_desc.estado, EstadoResultado.SUCCESS)
        self.assertIn("Desconectado de Sony", res_desc.mensaje)

        # (g) controlar_bluetooth("apagar") con "Powered: no" en salida -> ok=True
        with mock.patch.object(
            madeline_server.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=0, stdout="Changing power off succeeded\nPowered: no\n", stderr=""),
        ):
            res_apagar = madeline_server.controlar_bluetooth("apagar")
        self.assertTrue(res_apagar.ok)
        self.assertEqual(res_apagar.estado, EstadoResultado.SUCCESS)

        # (h) Falsos positivos vs bloqueos reales en verificar_adaptador_bluetooth
        for texto_ok in ("Blocked: no\nPowered: yes\n", "Soft blocked: no\nPowered: yes\n"):
            with self.subTest(salida=texto_ok):
                with mock.patch.object(
                    madeline_server.subprocess,
                    "run",
                    return_value=SimpleNamespace(returncode=0, stdout=texto_ok, stderr=""),
                ):
                    ok_b, msg_b = madeline_server.verificar_adaptador_bluetooth()
                self.assertIs(ok_b, True)
                self.assertEqual(msg_b, "")

        for texto_bloq in (
            "Blocked: yes\n",
            "Soft blocked: yes\n",
            "org.bluez.Error.Blocked\n",
        ):
            with self.subTest(salida=texto_bloq):
                with mock.patch.object(
                    madeline_server.subprocess,
                    "run",
                    return_value=SimpleNamespace(returncode=0, stdout=texto_bloq, stderr=""),
                ):
                    ok_bl, msg_bl = madeline_server.verificar_adaptador_bluetooth()
                self.assertIs(ok_bl, False)
                self.assertIn("bloqueado", msg_bl.lower())

        # (i) conectar_bluetooth dinámico con adaptador apagado falla por adaptador antes de resolver
        with (
            mock.patch.object(
                madeline_server,
                "verificar_adaptador_bluetooth",
                return_value=(False, "El adaptador Bluetooth está apagado. Enciéndelo primero."),
            ),
            mock.patch.object(madeline_server, "resolver_dispositivo_bluetooth") as mock_res_bt,
        ):
            res_dyn_off = madeline_server.conectar_bluetooth("sony")
        self.assertFalse(res_dyn_off.ok)
        self.assertIn("apagado", res_dyn_off.mensaje.lower())
        self.assertNotIn("no encontré", res_dyn_off.mensaje.lower())
        mock_res_bt.assert_not_called()

        # (j) returncode=0, verificado=None y stderr="Error: Device not available" -> ok=False
        with (
            mock.patch.object(madeline_server, "verificar_adaptador_bluetooth", return_value=(True, "")),
            mock.patch.object(madeline_server, "resolver_dispositivo_bluetooth", return_value=("11:22:33:44:55:66", "Sony", None)),
            mock.patch.object(madeline_server, "verificar_conexion_bluetooth", return_value=None),
            mock.patch.object(
                madeline_server.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout="", stderr="Error: Device not available"),
            ),
        ):
            res_na = madeline_server.conectar_bluetooth("sony")
        self.assertFalse(res_na.ok)
        self.assertIn("not available", res_na.mensaje.lower())

        # (k) verificar_conexion_bluetooth rechaza MAC inválida sin invocar subprocess.run
        with mock.patch.object(madeline_server.subprocess, "run") as mock_run_inv:
            self.assertIsNone(madeline_server.verificar_conexion_bluetooth("--invalid"))
        mock_run_inv.assert_not_called()

        # (l) devices Paired con returncode=0 y stdout="" no ejecuta fallback paired-devices
        llamadas_emp: list[list[str]] = []

        def _fake_paired_vacio(cmd, **kwargs):
            llamadas_emp.append(list(cmd))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(madeline_server.subprocess, "run", side_effect=_fake_paired_vacio):
            emp_vacio = madeline_server.listar_dispositivos_bluetooth_emparejados()
        self.assertEqual(emp_vacio, [])
        self.assertEqual(llamadas_emp, [["bluetoothctl", "devices", "Paired"]])

    # ------------------------------------------------------------
    # 4. Cierre de B1: abrir_aplicacion PENDING registra entidad aplicacion
    # ------------------------------------------------------------

    def test_b1_abrir_aplicacion_pending_registra_entidad_y_cerrar_la_limpia(self):
        # Vía registrar_accion_local
        g1 = GestorEstadoConversacional()
        g1.registrar_accion_local(
            "pc",
            "abrir_aplicacion",
            {"app_name": "discord"},
            Resultado(ok=True, mensaje="He dado la orden de abrir discord.", estado=EstadoResultado.PENDING),
            timestamp=100.0,
        )
        snap1 = g1.obtener_instantanea("pc", ahora=101.0)
        self.assertIn("aplicacion", snap1.entidades_activas)
        self.assertEqual(snap1.entidades_activas["aplicacion"].valor, "discord")
        est, cmds, desamb = resolver_referente_contextual("ábrelo", snap1, ahora=101.0)
        self.assertEqual(est, "RESUELTA")
        self.assertEqual(cmds, [("abrir_aplicacion", {"app_name": "discord"})])
        self.assertIsNone(desamb)

        # cerrar_aplicacion con SUCCESS la limpia
        g1.registrar_accion_local(
            "pc",
            "cerrar_aplicacion",
            {"app_name": "discord"},
            Resultado(ok=True, mensaje="Cerrado discord.", estado=EstadoResultado.SUCCESS),
            timestamp=102.0,
        )
        self.assertNotIn("aplicacion", g1.obtener_instantanea("pc", ahora=103.0).entidades_activas)

        # Vía registrar_resultado_herramienta (incluyendo fallback a evidencia["app_name"])
        g2 = GestorEstadoConversacional()
        g2.registrar_resultado_herramienta(
            "pc",
            "abrir_aplicacion",
            Resultado(
                ok=True,
                mensaje="Abriendo steam...",
                evidencia={"app_name": "steam"},
                estado=EstadoResultado.PENDING,
            ),
            args={},
            timestamp=200.0,
        )
        snap2 = g2.obtener_instantanea("pc", ahora=201.0)
        self.assertEqual(snap2.entidades_activas["aplicacion"].valor, "steam")

        g2.registrar_resultado_herramienta(
            "pc",
            "cerrar_aplicacion",
            Resultado(ok=True, mensaje="Cerrado steam.", estado=EstadoResultado.SUCCESS),
            args={"app_name": "steam"},
            timestamp=202.0,
        )
        self.assertNotIn("aplicacion", g2.obtener_instantanea("pc", ahora=203.0).entidades_activas)

        # Guardas adicionales B1: ok=False+PENDING no registra, cerrar PENDING/FAILURE no limpia, aislamiento pc/telefono
        g3 = GestorEstadoConversacional()
        g3.registrar_accion_local(
            "pc",
            "abrir_aplicacion",
            {"app_name": "kitty"},
            Resultado(ok=False, mensaje="Falló apertura.", estado=EstadoResultado.PENDING),
            timestamp=300.0,
        )
        self.assertNotIn("aplicacion", g3.obtener_instantanea("pc", ahora=301.0).entidades_activas)

        g3.registrar_accion_local(
            "pc",
            "abrir_aplicacion",
            {"app_name": "kitty"},
            Resultado(ok=True, mensaje="Abriendo kitty.", estado=EstadoResultado.PENDING),
            timestamp=302.0,
        )
        self.assertEqual(g3.obtener_instantanea("pc", ahora=303.0).entidades_activas["aplicacion"].valor, "kitty")
        self.assertNotIn("aplicacion", g3.obtener_instantanea("telefono", ahora=303.0).entidades_activas)

        for est_no_limpia in (EstadoResultado.PENDING, EstadoResultado.FAILURE):
            g3.registrar_accion_local(
                "pc",
                "cerrar_aplicacion",
                {"app_name": "kitty"},
                Resultado(ok=(est_no_limpia == EstadoResultado.PENDING), mensaje="no final", estado=est_no_limpia),
                timestamp=304.0,
            )
            self.assertEqual(g3.obtener_instantanea("pc", ahora=305.0).entidades_activas["aplicacion"].valor, "kitty")

    # ------------------------------------------------------------
    # 5. Cierre de borde F-01 en desambiguación (cerrar_aplicacion y cerrar_todo)
    # ------------------------------------------------------------

    def test_f01_desambiguacion_cerrar_aplicacion_y_cerrar_todo(self):
        import madeline_server

        # (a) Desambiguación -> cerrar_aplicacion
        desamb_app = DesambiguacionPendiente(
            motivo="comandos_conflictivos",
            pregunta="¿Prefieres abrir discord o cerrar discord?",
            opciones=(
                OpcionDesambiguacion(etiqueta="abrir discord", comando="abrir_aplicacion", args={"app_name": "discord"}),
                OpcionDesambiguacion(etiqueta="cerrar discord", comando="cerrar_aplicacion", args={"app_name": "discord"}),
            ),
            creada_en=time.monotonic(),
            ttl_s=60.0,
            origen="pc",
        )
        madeline_server.gestor_estado_conversacional.fijar_desambiguacion("pc", desamb_app)
        with (
            mock.patch.object(madeline_server, "cerrar_aplicacion") as mock_cerrar,
            mock.patch.object(madeline_server, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)),
        ):
            resp = asyncio.run(
                madeline_server.procesar_mensaje(
                    madeline_server.ChatRequest(message="cerrar discord"),
                    origen="pc",
                )
            )
        mock_cerrar.assert_not_called()
        self.assertIn("Confirmas", resp.response)
        conf = madeline_server.gestor_estado_conversacional.obtener_instantanea("pc").confirmacion_pendiente
        self.assertIsNotNone(conf)
        self.assertEqual(conf.comando, "cerrar_aplicacion")

        # (b) Desambiguación -> cerrar_todo (también envuelto en confirmar_accion)
        madeline_server.gestor_estado_conversacional.reiniciar_todo()
        desamb_todo = DesambiguacionPendiente(
            motivo="objetivo_faltante",
            pregunta="¿Seguro que quieres cerrar todo?",
            opciones=(
                OpcionDesambiguacion(
                    etiqueta="cerrar todo",
                    comando="confirmar_accion",
                    args={"comando": "cerrar_todo"},
                ),
            ),
            creada_en=time.monotonic(),
            ttl_s=60.0,
            origen="pc",
        )
        madeline_server.gestor_estado_conversacional.fijar_desambiguacion("pc", desamb_todo)
        with (
            mock.patch.object(madeline_server, "cerrar_todo") as mock_cerrar_todo,
            mock.patch.object(madeline_server, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)),
        ):
            resp_todo = asyncio.run(
                madeline_server.procesar_mensaje(
                    madeline_server.ChatRequest(message="cerrar todo"),
                    origen="pc",
                )
            )
        mock_cerrar_todo.assert_not_called()
        self.assertIn("Confirmas", resp_todo.response)
        conf_todo = madeline_server.gestor_estado_conversacional.obtener_instantanea("pc").confirmacion_pendiente
        self.assertIsNotNone(conf_todo)
        self.assertEqual(conf_todo.comando, "cerrar_todo")

        # (c) Lista mixta [("abrir_aplicacion", ...), ("cerrar_aplicacion", ...)] -> exige F-01
        madeline_server.gestor_estado_conversacional.reiniciar_todo()
        desamb_mix = DesambiguacionPendiente(
            motivo="objetivo_faltante",
            pregunta="¿Qué cambio quieres aplicar?",
            opciones=(
                OpcionDesambiguacion(etiqueta="cambiar a steam", comando="abrir_aplicacion", args={"app_name": "steam"}),
            ),
            creada_en=time.monotonic(),
            ttl_s=60.0,
            origen="pc",
        )
        madeline_server.gestor_estado_conversacional.fijar_desambiguacion("pc", desamb_mix)
        with (
            mock.patch.object(
                madeline_server,
                "resolver_respuesta_desambiguacion",
                return_value=(
                    "RESUELTA",
                    [("abrir_aplicacion", {"app_name": "steam"}), ("cerrar_aplicacion", {"app_name": "discord"})],
                    None,
                ),
            ),
            mock.patch.object(madeline_server, "abrir_aplicacion") as mock_abrir_mix,
            mock.patch.object(madeline_server, "cerrar_aplicacion") as mock_cerrar_mix,
            mock.patch.object(madeline_server, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)),
        ):
            resp_mix = asyncio.run(
                madeline_server.procesar_mensaje(
                    madeline_server.ChatRequest(message="cambiar a steam"),
                    origen="pc",
                )
            )
        mock_abrir_mix.assert_not_called()
        mock_cerrar_mix.assert_not_called()
        self.assertIn("Confirmas", resp_mix.response)
        self.assertEqual(
            madeline_server.gestor_estado_conversacional.obtener_instantanea("pc").confirmacion_pendiente.comando,
            "cerrar_aplicacion",
        )

        # (d) confirmar_accion envolviendo cerrar_aplicacion -> preserva cerrar_aplicacion y app_name
        madeline_server.gestor_estado_conversacional.reiniciar_todo()
        madeline_server.gestor_estado_conversacional.fijar_desambiguacion("pc", desamb_mix)
        with (
            mock.patch.object(
                madeline_server,
                "resolver_respuesta_desambiguacion",
                return_value=(
                    "RESUELTA",
                    [("confirmar_accion", {"comando": "cerrar_aplicacion", "app_name": "steam"})],
                    None,
                ),
            ),
            mock.patch.object(madeline_server, "cerrar_aplicacion") as mock_cerrar_env,
            mock.patch.object(madeline_server, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)),
        ):
            resp_env = asyncio.run(
                madeline_server.procesar_mensaje(
                    madeline_server.ChatRequest(message="cerrar steam"),
                    origen="pc",
                )
            )
        mock_cerrar_env.assert_not_called()
        self.assertIn("steam", resp_env.response.lower())
        conf_env = madeline_server.gestor_estado_conversacional.obtener_instantanea("pc").confirmacion_pendiente
        self.assertEqual(conf_env.comando, "cerrar_aplicacion")
        self.assertEqual(dict(conf_env.args), {"app_name": "steam"})

        # (e) Flujo de energía tras desambiguación preservado
        madeline_server.gestor_estado_conversacional.reiniciar_todo()
        madeline_server.gestor_estado_conversacional.fijar_desambiguacion("pc", desamb_mix)
        with (
            mock.patch.object(
                madeline_server,
                "resolver_respuesta_desambiguacion",
                return_value=("RESUELTA", [("energia", {"accion": "reiniciar"})], None),
            ),
            mock.patch.object(madeline_server, "control_energia") as mock_energia,
            mock.patch.object(madeline_server, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)),
        ):
            resp_en = asyncio.run(
                madeline_server.procesar_mensaje(
                    madeline_server.ChatRequest(message="reiniciar"),
                    origen="pc",
                )
            )
        mock_energia.assert_not_called()
        self.assertIn("reiniciar", resp_en.response.lower())
        conf_en = madeline_server.gestor_estado_conversacional.obtener_instantanea("pc").confirmacion_pendiente
        self.assertEqual(conf_en.comando, "energia")
        self.assertEqual(dict(conf_en.args), {"accion": "reiniciar"})

    # ------------------------------------------------------------
    # 6. Telemetría usage en visión (RespuestaVisionTexto + analizar_pantalla)
    # ------------------------------------------------------------

    def test_vision_respuesta_texto_usage_y_metrica_analizar_pantalla(self):
        import madeline_server

        # (a) GeminiProvider.analizar_vision devuelve RespuestaVisionTexto(str) con usage
        prov = GeminiProvider(api_key="AIzaSyFAKE_TEST_KEY", usar_entorno=False)
        payload_resp = {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": "Veo un escritorio con terminal."}]},
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 310,
                "candidatesTokenCount": 14,
                "totalTokenCount": 324,
            },
        }
        with mock.patch.object(prov, "_post_generate_content", mock.AsyncMock(return_value=payload_resp)):
            res_vis = asyncio.run(prov.analizar_vision(b"\x89PNG\r\n", "png", "¿qué ves?"))

        self.assertIsInstance(res_vis, str)
        self.assertIsInstance(res_vis, RespuestaVisionTexto)
        self.assertEqual(res_vis, "Veo un escritorio con terminal.")
        self.assertIsNotNone(res_vis.usage)
        self.assertEqual(res_vis.usage.prompt_tokens, 310)
        self.assertEqual(res_vis.usage.output_tokens, 14)

        # (b) analizar_pantalla registra prompt_tokens/output_tokens en llm_metrics.jsonl
        img_path = Path(self._tmpdir.name) / "cap_test.png"
        img_path.write_bytes(b"\x89PNG\r\nfake")

        prov_vis_real = SimpleNamespace(
            nombre="gemini",
            default_vision_model="gemini-3.5-flash-lite",
            analizar_vision=mock.AsyncMock(
                return_value=RespuestaVisionTexto(
                    "Hay una ventana de código abierta.",
                    usage=LLMUsage(prompt_tokens=250, output_tokens=19, total_tokens=269),
                )
            ),
        )
        with (
            mock.patch.object(madeline_server, "tomar_captura", return_value="CAPTURA_LISTA:cap_u61"),
            mock.patch.object(madeline_server, "ruta_captura_disponible", return_value=str(img_path)),
            mock.patch.object(madeline_server, "obtener_vision_provider_async", mock.AsyncMock(return_value=prov_vis_real)),
            mock.patch.object(madeline_server, "ejecutar_trabajo_runtime", side_effect=_paso_runtime_mock),
        ):
            res_ap = asyncio.run(madeline_server.analizar_pantalla("¿qué hay?"))
        self.assertTrue(res_ap.ok)
        self.assertEqual(type(res_ap.mensaje), str)
        self.assertEqual(res_ap.mensaje, "Hay una ventana de código abierta.")

        # (c) Tolera proveedor que devuelve str plano -> usage=None
        prov_vis_str = SimpleNamespace(
            nombre="groq",
            default_vision_model="qwen/qwen3.8-27b",
            analizar_vision=mock.AsyncMock(return_value="Texto plano sin usage."),
        )
        with (
            mock.patch.object(madeline_server, "tomar_captura", return_value="CAPTURA_LISTA:cap_u61_2"),
            mock.patch.object(madeline_server, "ruta_captura_disponible", return_value=str(img_path)),
            mock.patch.object(madeline_server, "obtener_vision_provider_async", mock.AsyncMock(return_value=prov_vis_str)),
            mock.patch.object(madeline_server, "ejecutar_trabajo_runtime", side_effect=_paso_runtime_mock),
        ):
            res_ap2 = asyncio.run(madeline_server.analizar_pantalla("¿qué hay?"))
        self.assertTrue(res_ap2.ok)

        lineas = [json.loads(l) for l in self.metrics_path.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual(len(lineas), 2)
        self.assertEqual(lineas[0]["perfil"], "vision")
        self.assertEqual(lineas[0]["prompt_tokens"], 250)
        self.assertEqual(lineas[0]["output_tokens"], 19)
        self.assertEqual(lineas[1]["perfil"], "vision")
        self.assertIsNone(lineas[1]["prompt_tokens"])


if __name__ == "__main__":
    unittest.main()
