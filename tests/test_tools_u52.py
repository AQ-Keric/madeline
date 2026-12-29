"""Batería aislada de pruebas para Stage 5 — U-5.2.

Cubre:
1. CatalogoTools (niveles de permiso, Pydantic extra="forbid", LLMToolDefinition,
   poda de evidencia, gancho ResourceManager en JUEGO, bloqueo de _confirmado_f01).
2. F-01 unificado: HTTP /deck/accion + chat/voz (control_energia, cerrar_todo,
   cerrar_aplicacion y abrir_archivo ejecutable -> NEEDS_CONFIRMATION -> sí/no).
3. services/archivos.py: fail-closed, rechazo de rutas peligrosas/sensibles,
   traversal, symlinks, buscar_archivos_recientes (disco secundario por categoría),
   abrir_archivo seguro vs ejecutables/scripts, mover_archivo sin sobrescritura y
   recibos/deshacer con todas las guardas.
4. services/contexto_escritorio.py: ventana activa + wl-paste mockeados, timeout,
   MIME no textual, truncado 2000 chars y degradación limpia.
5. estado_sistema_detallado() y estado_sistema() en madeline_server.py.
6. tools_necesarias() y clasificación exhaustiva de los 48 comandos.
"""

import aislamiento_escritorio  # noqa: F401
import entorno  # noqa: F401

import errno
import os
from pathlib import Path
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

import madeline_server as ms
from core.conversacion import (
    COMANDOS_CONTROL_CONFIRMACION,
    COMANDOS_INFORMATIVOS,
    COMANDOS_OPERATIVOS,
    FaseConversacional,
    NaturalezaComando,
    clasificar_naturaleza_comando,
)
from resultado import EstadoResultado, Resultado
from routers import deck as router_deck
from services import archivos, contexto_escritorio, system
from services.llm import LLMResponse, LLMToolCall
from services.resource_manager import ResourceManager
from tools import (
    CatalogoTools,
    EspecificacionTool,
    GestorConfirmacionesF01,
    GestorRecibos,
    NivelPermiso,
    args_canonicos,
    gestor_recibos,
    mensaje_confirmacion_http,
    podar_evidencia,
)


class _FakeLLM:
    def __init__(self, respuesta: LLMResponse):
        self.nombre = "groq"
        self._respuesta = respuesta

    async def generar_respuesta(self, solicitud):
        return self._respuesta

    async def analizar_vision(self, imagen_bytes, extension, pregunta, model=None):
        return "ok"


class _ArgsEstrictos(BaseModel):
    model_config = ConfigDict(extra="forbid")
    texto: str
    cantidad: int = 1


class TestCatalogoTools(unittest.IsolatedAsyncioTestCase):
    async def test_registro_validacion_esquemas_y_poda(self):
        cat = CatalogoTools()
        llamadas = []

        def eco(texto: str, cantidad: int = 1) -> Resultado:
            llamadas.append((texto, cantidad))
            return Resultado(
                ok=True,
                mensaje=f"eco:{texto}",
                evidencia={
                    "largo": "x" * 600,
                    "lista": list(range(20)),
                    "anidado": {"a": {"b": {"c": {"d": {"e": "profundo"}}}}},
                },
                estado=EstadoResultado.SUCCESS,
            )

        cat.registrar(
            EspecificacionTool(
                nombre="eco",
                descripcion="Herramienta de eco.",
                parametros_schema={
                    "type": "object",
                    "properties": {"texto": {"type": "string"}, "cantidad": {"type": "integer"}},
                    "required": ["texto"],
                },
                nivel_permiso=NivelPermiso.LECTURA,
                ejecutor=eco,
                modelo_args=_ArgsEstrictos,
            )
        )

        defs = cat.definiciones_llm()
        self.assertEqual(len(defs), 1)
        self.assertEqual(defs[0].nombre, "eco")
        schemas = cat.esquemas_openai()
        self.assertEqual(schemas[0]["function"]["name"], "eco")

        # Rechazo de extra="forbid"
        res_extra = await cat.ejecutar_tool("eco", {"texto": "hola", "extra": 1})
        self.assertFalse(res_extra.ok)
        self.assertEqual(res_extra.evidencia.get("tipo_error"), "validacion_argumentos")
        self.assertEqual(llamadas, [])

        # Rechazo de clave reservada interna _confirmado_f01
        res_res = await cat.ejecutar_tool("eco", {"texto": "hola", "_confirmado_f01": True})
        self.assertFalse(res_res.ok)
        self.assertEqual(res_res.evidencia.get("tipo_error"), "validacion_argumentos")
        self.assertEqual(llamadas, [])

        # Tool inexistente
        res_missing = await cat.ejecutar_tool("inexistente", {})
        self.assertFalse(res_missing.ok)

        # Ejecución válida con poda determinista
        res_ok = await cat.ejecutar_tool("eco", {"texto": "hola"})
        self.assertTrue(res_ok.ok)
        self.assertEqual(llamadas, [("hola", 1)])
        self.assertLessEqual(len(res_ok.evidencia["largo"]), 400)
        self.assertEqual(len(res_ok.evidencia["lista"]), 12)
        self.assertEqual(res_ok.evidencia["anidado"]["a"]["b"]["c"], "{'d': {'e': 'profundo'}}")

        # Poda no muta el diccionario original
        original = {"lista": list(range(20)), "cadena": "a" * 500}
        podado = podar_evidencia(original, max_str=100, max_items=5)
        self.assertEqual(len(original["lista"]), 20)
        self.assertEqual(len(original["cadena"]), 500)
        self.assertEqual(len(podado["lista"]), 5)
        self.assertEqual(len(podado["cadena"]), 100)

    async def test_gancho_resource_manager_y_fail_closed_f01(self):
        cat = CatalogoTools()
        ejecutado = []

        cat.registrar(
            EspecificacionTool(
                nombre="pesada",
                descripcion="Tool pesada.",
                parametros_schema={"type": "object", "properties": {}},
                nivel_permiso=NivelPermiso.REVERSIBLE,
                ejecutor=lambda: ejecutado.append("pesada") or "ok",
                bloqueada_en_juego=True,
            )
        )
        cat.registrar(
            EspecificacionTool(
                nombre="destructiva",
                descripcion="Tool destructiva.",
                parametros_schema={"type": "object", "properties": {}},
                nivel_permiso=NivelPermiso.SENSIBLE_F01,
                ejecutor=lambda: ejecutado.append("destructiva") or "ok",
            )
        )

        rm_juego = ResourceManager(perfil_inicial="JUEGO")
        res_juego = await cat.ejecutar_tool(
            "pesada", {}, resource_manager=rm_juego, verificar_juego=True
        )
        self.assertFalse(res_juego.ok)
        self.assertEqual(res_juego.evidencia.get("bloqueada_por"), "PERFIL_JUEGO")
        self.assertEqual(ejecutado, [])

        rm_default = ResourceManager(perfil_inicial="DEFAULT")
        with mock.patch.object(rm_default, "detectar_juego_activo", return_value=(None, False)):
            res_ok = await cat.ejecutar_tool(
                "pesada", {}, resource_manager=rm_default, verificar_juego=True
            )
        self.assertTrue(res_ok.ok)
        self.assertEqual(ejecutado, ["pesada"])

        # SENSIBLE_F01 sin gestor_estado -> fail-closed NEEDS_CONFIRMATION sin ejecutar
        res_f01 = await cat.ejecutar_tool("destructiva", {}, gestor_estado=None)
        self.assertFalse(res_f01.ok)
        self.assertEqual(res_f01.estado, EstadoResultado.NEEDS_CONFIRMATION)
        self.assertEqual(ejecutado, ["pesada"])


class TestF01Unificado(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.raiz = Path(self._tmp.name) / "descargas"
        self.raiz.mkdir()
        self._prev_desc = os.environ.get("MADELINE_RUTA_DESCARGAS")
        self._prev_arch = os.environ.get("MADELINE_RUTAS_ARCHIVOS")
        os.environ["MADELINE_RUTA_DESCARGAS"] = str(self.raiz)
        os.environ.pop("MADELINE_RUTAS_ARCHIVOS", None)

        self._prev_llm = ms._llm_inyectado
        ms.gestor_estado_conversacional.reiniciar_todo()
        ms.memoria_contexto.clear()
        router_deck.limpiar_confirmaciones_deck()
        gestor_recibos.limpiar()

        p_voz = mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None))
        p_voz.start()
        self.addCleanup(p_voz.stop)

        p_mem_get = mock.patch.object(ms.memoria, "contexto_recuerdos", return_value="")
        p_mem_get.start()
        self.addCleanup(p_mem_get.stop)

        p_mem_save = mock.patch.object(ms.memoria, "guardar_conversacion", return_value=None)
        p_mem_save.start()
        self.addCleanup(p_mem_save.stop)

        self.addCleanup(self._cleanup)

    def _cleanup(self):
        ms._llm_inyectado = self._prev_llm
        ms.gestor_estado_conversacional.reiniciar_todo()
        ms.memoria_contexto.clear()
        router_deck.limpiar_confirmaciones_deck()
        gestor_recibos.limpiar()
        if self._prev_desc is None:
            os.environ.pop("MADELINE_RUTA_DESCARGAS", None)
        else:
            os.environ["MADELINE_RUTA_DESCARGAS"] = self._prev_desc
        if self._prev_arch is None:
            os.environ.pop("MADELINE_RUTAS_ARCHIVOS", None)
        else:
            os.environ["MADELINE_RUTAS_ARCHIVOS"] = self._prev_arch
        self._tmp.cleanup()

    def test_http_deck_challenge_mismatch_y_ttl(self):
        cliente = TestClient(ms.app, client=("127.0.0.1", 50000))
        with mock.patch.object(router_deck.system, "control_energia", return_value="Apagando") as m_eng:
            r1 = cliente.post("/deck/accion", json={"tool": "control_energia", "args": {"accion": "apagar"}})
            self.assertEqual(r1.status_code, 409)
            datos = r1.json()
            self.assertTrue(datos["requiere_confirmacion"])
            nonce = datos["confirmacion_id"]
            self.assertEqual(datos["mensaje_confirmacion"], "¿Apago el PC?")
            m_eng.assert_not_called()

            # Mismatch de args quema el nonce
            r_bad = cliente.post(
                "/deck/accion",
                json={"tool": "control_energia", "args": {"accion": "reiniciar"}, "confirmacion_id": nonce},
            )
            self.assertEqual(r_bad.status_code, 409)
            m_eng.assert_not_called()

            # Reuso del nonce quemado falla
            r_reuse = cliente.post(
                "/deck/accion",
                json={"tool": "control_energia", "args": {"accion": "apagar"}, "confirmacion_id": nonce},
            )
            self.assertEqual(r_reuse.status_code, 409)
            m_eng.assert_not_called()

            # Nuevo nonce válido ejecuta una sola vez
            r2 = cliente.post("/deck/accion", json={"tool": "control_energia", "args": {"accion": "apagar"}})
            nonce2 = r2.json()["confirmacion_id"]
            r_ok = cliente.post(
                "/deck/accion",
                json={"tool": "control_energia", "args": {"accion": "apagar"}, "confirmacion_id": nonce2},
            )
            self.assertEqual(r_ok.status_code, 200)
            m_eng.assert_called_once_with(accion="apagar")

            # Replay del mismo nonce falla
            r_replay = cliente.post(
                "/deck/accion",
                json={"tool": "control_energia", "args": {"accion": "apagar"}, "confirmacion_id": nonce2},
            )
            self.assertEqual(r_replay.status_code, 409)

        # Expiración por TTL en GestorConfirmacionesF01
        reloj_val = [100.0]
        gestor = GestorConfirmacionesF01(ttl_s=30.0, reloj=lambda: reloj_val[0])
        ch = gestor.emitir_challenge("cerrar_todo", {})
        reloj_val[0] = 131.0
        self.assertFalse(gestor.consumir_challenge(ch["confirmacion_id"], "cerrar_todo", {}))

    async def test_chat_voz_f01_confirmar_y_cancelar(self):
        script = self.raiz / "instalar.sh"
        script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")

        casos = [
            ("control_energia", {"accion": "apagar"}, "control_energia", "energia"),
            ("cerrar_todo", {}, "cerrar_todo", "cerrar_todo"),
            ("cerrar_aplicacion", {"app_name": "discord"}, "cerrar_aplicacion", "cerrar_aplicacion"),
            ("abrir_archivo", {"ruta": str(script)}, "abrir_archivo", "abrir_archivo"),
        ]

        for idx, (tool_name, args, patch_target, cmd_esperado) in enumerate(casos):
            with self.subTest(tool=tool_name):
                ms.gestor_estado_conversacional.reiniciar_todo()
                ms._llm_inyectado = _FakeLLM(
                    LLMResponse(tool_calls=[LLMToolCall(id=f"tc_{idx}", nombre=tool_name, argumentos=args)])
                )

                if tool_name == "abrir_archivo":
                    patcher = mock.patch.object(
                        archivos.subprocess, "Popen", return_value=mock.MagicMock()
                    )
                else:
                    patcher = mock.patch.object(ms, patch_target, return_value=f"OK:{tool_name}")

                with patcher as m_exec, mock.patch.object(archivos.shutil, "which", return_value="/usr/bin/xdg-open"):
                    # 1. Tool call pide confirmación y NO ejecuta
                    r1 = await ms.procesar_mensaje(ms.ChatRequest(message="haz esta acción especial"), origen="pc")
                    self.assertIn("sí", r1.response.lower())
                    m_exec.assert_not_called()
                    snap = ms.gestor_estado_conversacional.obtener_instantanea("pc")
                    self.assertEqual(snap.fase, FaseConversacional.ESPERANDO_CONFIRMACION)
                    self.assertEqual(snap.confirmacion_pendiente.comando, cmd_esperado)

                    # 2. "sí" ejecuta
                    await ms.procesar_mensaje(ms.ChatRequest(message="sí"), origen="pc")
                    self.assertEqual(m_exec.call_count, 1)

                    # 3. Repetir y responder "no" cancela sin ejecutar
                    m_exec.reset_mock()
                    await ms.procesar_mensaje(ms.ChatRequest(message="haz esta acción especial"), origen="pc")
                    r_cancel = await ms.procesar_mensaje(ms.ChatRequest(message="no"), origen="pc")
                    self.assertIn("cancelado", r_cancel.response.lower())
                    m_exec.assert_not_called()

    async def test_f01_multitool_hace_break_y_no_sobrescribe(self):
        casos = [
            (
                LLMToolCall(id="m1", nombre="cerrar_todo", argumentos={}),
                LLMToolCall(id="m2", nombre="ajustar_volumen", argumentos={"accion": "subir"}),
                "ajustar_volumen",
                "cerrar_todo",
            ),
            (
                LLMToolCall(id="m3", nombre="control_energia", argumentos={"accion": "apagar"}),
                LLMToolCall(id="m4", nombre="cerrar_aplicacion", argumentos={"app_name": "discord"}),
                "cerrar_aplicacion",
                "energia",
            ),
        ]
        for tc1, tc2, target_segunda, cmd_esperado in casos:
            with self.subTest(primera=tc1.nombre, segunda=tc2.nombre):
                ms.gestor_estado_conversacional.reiniciar_todo()
                ms._llm_inyectado = _FakeLLM(LLMResponse(tool_calls=[tc1, tc2]))
                with mock.patch.object(ms, target_segunda, return_value="NO_DEBE_EJECUTARSE") as m_seg:
                    r = await ms.procesar_mensaje(ms.ChatRequest(message="haz esta acción especial"), origen="pc")
                    self.assertIn("sí", r.response.lower())
                    m_seg.assert_not_called()
                    snap = ms.gestor_estado_conversacional.obtener_instantanea("pc")
                    self.assertEqual(snap.fase, FaseConversacional.ESPERANDO_CONFIRMACION)
                    self.assertEqual(snap.confirmacion_pendiente.comando, cmd_esperado)

    async def test_repeticion_cerrar_app_y_abrir_archivo_ejecutable_piden_f01(self):
        script = self.raiz / "peligroso.sh"
        script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")

        # Repetición de cerrar_aplicacion
        ms.gestor_estado_conversacional.reiniciar_todo()
        ms.gestor_estado_conversacional.registrar_accion_local(
            "pc",
            "cerrar_aplicacion",
            {"app_name": "discord"},
            Resultado(ok=True, mensaje="cerrada", estado=EstadoResultado.SUCCESS),
        )
        with mock.patch.object(ms, "cerrar_aplicacion", return_value="OK") as m_cerrar:
            r_rep = await ms.procesar_mensaje(ms.ChatRequest(message="hazlo de nuevo"), origen="pc")
            self.assertIn("sí", r_rep.response.lower())
            m_cerrar.assert_not_called()
            snap = ms.gestor_estado_conversacional.obtener_instantanea("pc")
            self.assertEqual(snap.confirmacion_pendiente.comando, "cerrar_aplicacion")

        # Repetición de abrir_archivo ejecutable
        ms.gestor_estado_conversacional.reiniciar_todo()
        ms.gestor_estado_conversacional.registrar_accion_local(
            "pc",
            "abrir_archivo",
            {"ruta": str(script)},
            Resultado(ok=True, mensaje="abierto", estado=EstadoResultado.SUCCESS),
        )
        with mock.patch.object(archivos.subprocess, "Popen") as m_popen:
            r_rep2 = await ms.procesar_mensaje(ms.ChatRequest(message="hazlo de nuevo"), origen="pc")
            self.assertIn("sí", r_rep2.response.lower())
            m_popen.assert_not_called()
            snap2 = ms.gestor_estado_conversacional.obtener_instantanea("pc")
            self.assertEqual(snap2.confirmacion_pendiente.comando, "abrir_archivo")

    def test_contextvar_f01_ligada_a_comando_y_args_canon(self):
        script1 = self.raiz / "uno.sh"
        script2 = self.raiz / "dos.sh"
        script1.write_text("#!/bin/sh\necho 1\n", encoding="utf-8")
        script2.write_text("#!/bin/sh\necho 2\n", encoding="utf-8")

        tok = ms._confirmacion_f01_activa.set(
            ("abrir_archivo", args_canonicos({"ruta": str(script1)}))
        )
        try:
            with mock.patch.object(archivos.subprocess, "Popen") as m_popen, mock.patch.object(
                archivos.shutil, "which", return_value="/usr/bin/xdg-open"
            ):
                # Mismatch de ruta NO autoriza script2
                res_bad = ms.ejecutar_comando_local("abrir_archivo", {"ruta": str(script2)})
                self.assertEqual(res_bad.estado, EstadoResultado.NEEDS_CONFIRMATION)
                m_popen.assert_not_called()

                # Coincidencia exacta sí autoriza script1
                res_ok = ms.ejecutar_comando_local("abrir_archivo", {"ruta": str(script1)})
                self.assertTrue(res_ok.ok)
                self.assertEqual(m_popen.call_count, 1)
        finally:
            ms._confirmacion_f01_activa.reset(tok)

    def test_mensaje_confirmacion_http_sin_app_name_no_lanza_keyerror(self):
        msg = mensaje_confirmacion_http("cerrar_aplicacion", {})
        self.assertIn("la aplicación", msg)


class TestArchivosService(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.raiz = self.base / "descargas"
        self.raiz_sec = self.base / "secundario"
        self.fuera = self.base / "fuera"
        self.raiz.mkdir()
        self.raiz_sec.mkdir()
        self.fuera.mkdir()
        self.gestor = GestorRecibos()
        self._prev_desc = os.environ.get("MADELINE_RUTA_DESCARGAS")
        self._prev_arch = os.environ.get("MADELINE_RUTAS_ARCHIVOS")
        os.environ.pop("MADELINE_RUTA_DESCARGAS", None)
        os.environ.pop("MADELINE_RUTAS_ARCHIVOS", None)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        if self._prev_desc is None:
            os.environ.pop("MADELINE_RUTA_DESCARGAS", None)
        else:
            os.environ["MADELINE_RUTA_DESCARGAS"] = self._prev_desc
        if self._prev_arch is None:
            os.environ.pop("MADELINE_RUTAS_ARCHIVOS", None)
        else:
            os.environ["MADELINE_RUTAS_ARCHIVOS"] = self._prev_arch
        self._tmp.cleanup()

    def test_fail_closed_y_raices_peligrosas(self):
        self.assertEqual(archivos.obtener_raices_autorizadas(), ())
        res = archivos.buscar_archivos_recientes()
        self.assertFalse(res.ok)
        self.assertEqual(res.evidencia.get("tipo_error"), "sin_raices_autorizadas")

        ssh_dir = self.base / ".ssh"
        ssh_dir.mkdir()
        gcloud_dir = self.base / ".config" / "gcloud"
        gcloud_dir.mkdir(parents=True)
        peligrosas = ["/", str(Path.home()), "/etc", str(ssh_dir), str(gcloud_dir), "relativa/dir"]
        self.assertEqual(archivos.obtener_raices_autorizadas(peligrosas), ())

    def test_traversal_symlinks_y_archivos_sensibles(self):
        secreto_fuera = self.fuera / "secreto.txt"
        secreto_fuera.write_text("top secret", encoding="utf-8")
        enlace_escape = self.raiz / "escape.txt"
        enlace_escape.symlink_to(secreto_fuera)

        env_file = self.raiz / ".env"
        env_file.write_text("API_KEY=123", encoding="utf-8")
        env_local = self.raiz / ".env.local"
        env_local.write_text("API_KEY=456", encoding="utf-8")
        id_rsa = self.raiz / "id_rsa"
        id_rsa.write_text("key", encoding="utf-8")
        pem = self.raiz / "cert.pem"
        pem.write_text("cert", encoding="utf-8")

        for ruta_bad in (
            str(self.raiz / ".." / "fuera" / "secreto.txt"),
            str(enlace_escape),
            str(env_file),
            str(env_local),
            str(id_rsa),
            str(pem),
        ):
            with self.subTest(ruta=ruta_bad):
                p, err = archivos.validar_ruta_autorizada(
                    ruta_bad, debe_existir=True, solo_archivo=True, raices=[self.raiz]
                )
                self.assertIsNone(p)
                self.assertIsNotNone(err)

    def test_buscar_archivos_recientes_categorias_cotas_y_filtros(self):
        carpeta_docs = self.raiz_sec / "Documentos"
        carpeta_docs.mkdir()
        archivo_cat = carpeta_docs / "informe_final.xyz"
        archivo_cat.write_text("datos", encoding="utf-8")

        carpeta_imgs = self.raiz / "fotos"
        carpeta_imgs.mkdir()
        img = carpeta_imgs / "vacaciones.png"
        img.write_bytes(b"png")

        # Archivo sensible y symlink que deben ignorarse
        (self.raiz / ".env").write_text("SECRET=1", encoding="utf-8")
        ext_file = self.fuera / "ajeno.pdf"
        ext_file.write_text("x", encoding="utf-8")
        (self.raiz / "link.pdf").symlink_to(ext_file)

        # Profundidad 4 permitida vs 5 ignorada
        d4 = self.raiz / "a" / "b" / "c" / "d"
        d4.mkdir(parents=True)
        ok_d4 = d4 / "prof4.pdf"
        ok_d4.write_text("ok", encoding="utf-8")
        d5 = d4 / "e"
        d5.mkdir()
        bad_d5 = d5 / "prof5.pdf"
        bad_d5.write_text("no", encoding="utf-8")

        # Archivo antiguo para filtro de días
        viejo = self.raiz / "viejo.pdf"
        viejo.write_text("old", encoding="utf-8")
        hace_10_dias = time.time() - (10 * 86400)
        os.utime(viejo, (hace_10_dias, hace_10_dias))

        # 12 archivos recientes para verificar tope 10
        for i in range(12):
            (self.raiz / f"nota_{i:02d}.txt").write_text(f"n{i}", encoding="utf-8")

        res_cat = archivos.buscar_archivos_recientes(
            categoria="documentos", consulta="informe", raices=[self.raiz, self.raiz_sec]
        )
        self.assertTrue(res_cat.ok)
        self.assertEqual([a["nombre"] for a in res_cat.evidencia["archivos"]], ["informe_final.xyz"])

        res_ext = archivos.buscar_archivos_recientes(
            extension="pdf", dias=2, raices=[self.raiz, self.raiz_sec]
        )
        nombres_pdf = [a["nombre"] for a in res_ext.evidencia["archivos"]]
        self.assertEqual(nombres_pdf, ["prof4.pdf"])

        res_tope = archivos.buscar_archivos_recientes(limite=50, raices=[self.raiz, self.raiz_sec])
        self.assertEqual(len(res_tope.evidencia["archivos"]), 10)
        self.assertGreaterEqual(res_tope.evidencia["total_encontrados"], 14)

        # dias=0 devuelve archivos modificados hoy (no [])
        res_hoy = archivos.buscar_archivos_recientes(dias=0, raices=[self.raiz])
        self.assertTrue(res_hoy.ok)
        self.assertGreater(len(res_hoy.evidencia["archivos"]), 0)
        self.assertNotIn("viejo.pdf", [a["nombre"] for a in res_hoy.evidencia["archivos"]])

        # Validaciones estrictas: dias=NaN y limite=True
        res_nan = archivos.buscar_archivos_recientes(dias=float("nan"), raices=[self.raiz])
        self.assertFalse(res_nan.ok)
        self.assertEqual(res_nan.evidencia.get("tipo_error"), "validacion_argumentos")
        res_bool = archivos.buscar_archivos_recientes(limite=True, raices=[self.raiz])
        self.assertFalse(res_bool.ok)
        self.assertEqual(res_bool.evidencia.get("tipo_error"), "validacion_argumentos")

    def test_abrir_archivo_seguro_y_ejecutables_f01(self):
        doc = self.raiz / "apuntes.txt"
        doc.write_text("hola mundo", encoding="utf-8")
        lanzados = []
        res_ok = archivos.abrir_archivo(
            str(doc), raices=[self.raiz], launcher=lambda cmd: lanzados.append(cmd)
        )
        self.assertTrue(res_ok.ok)
        self.assertEqual(lanzados, [["xdg-open", str(doc.resolve())]])

        # Extensiones peligrosas
        for ext in (".sh", ".py", ".desktop", ".AppImage"):
            f = self.raiz / f"prueba{ext}"
            f.write_text("contenido", encoding="utf-8")
            r = archivos.abrir_archivo(str(f), raices=[self.raiz], launcher=lambda cmd: lanzados.append(cmd))
            self.assertFalse(r.ok)
            self.assertEqual(r.estado, EstadoResultado.NEEDS_CONFIRMATION)

        # Shebang sin extensión
        shebang = self.raiz / "run_me"
        shebang.write_bytes(b"#!/usr/bin/env bash\necho ok\n")
        self.assertEqual(
            archivos.abrir_archivo(str(shebang), raices=[self.raiz], launcher=lanzados.append).estado,
            EstadoResultado.NEEDS_CONFIRMATION,
        )

        # Binario ELF sin extensión
        elf = self.raiz / "binario"
        elf.write_bytes(b"\x7fELF\x02\x01\x01\x00")
        self.assertEqual(
            archivos.abrir_archivo(str(elf), raices=[self.raiz], launcher=lanzados.append).estado,
            EstadoResultado.NEEDS_CONFIRMATION,
        )

        # Bit +x en archivo plano
        plus_x = self.raiz / "plano.txt"
        plus_x.write_text("texto", encoding="utf-8")
        os.chmod(plus_x, 0o755)
        self.assertEqual(
            archivos.abrir_archivo(str(plus_x), raices=[self.raiz], launcher=lanzados.append).estado,
            EstadoResultado.NEEDS_CONFIRMATION,
        )

        # Con confirmación interna otorgada sí abre
        lanzados.clear()
        r_conf = archivos.abrir_archivo(
            str(plus_x), _confirmado_f01=True, raices=[self.raiz], launcher=lanzados.append
        )
        self.assertTrue(r_conf.ok)
        self.assertEqual(len(lanzados), 1)

    def test_mover_y_deshacer_con_todas_las_guardas(self):
        orig = self.raiz / "documento.pdf"
        orig.write_text("contenido original", encoding="utf-8")
        sub = self.raiz / "archivo"
        sub.mkdir()

        # No sobrescribe existente
        existente = sub / "existente.pdf"
        existente.write_text("no tocar", encoding="utf-8")
        r_col = archivos.mover_archivo(str(orig), str(existente), raices=[self.raiz], gestor=self.gestor)
        self.assertFalse(r_col.ok)
        self.assertEqual(r_col.evidencia.get("tipo_error"), "destino_existente")
        self.assertEqual(existente.read_text(encoding="utf-8"), "no tocar")

        # Movimiento válido con recibo
        r_mov = archivos.mover_archivo(str(orig), str(sub), raices=[self.raiz], gestor=self.gestor)
        self.assertTrue(r_mov.ok)
        recibo_id = r_mov.evidencia["recibo_id"]
        dest = sub / "documento.pdf"
        self.assertFalse(orig.exists())
        self.assertTrue(dest.is_file())

        # Deshacer exitoso
        r_undo = archivos.deshacer_movimiento_archivo(recibo_id, raices=[self.raiz], gestor=self.gestor)
        self.assertTrue(r_undo.ok)
        self.assertTrue(orig.is_file())
        self.assertFalse(dest.exists())

        # Doble deshacer rechazado
        r_doble = archivos.deshacer_movimiento_archivo(recibo_id, raices=[self.raiz], gestor=self.gestor)
        self.assertFalse(r_doble.ok)
        self.assertEqual(r_doble.evidencia.get("tipo_error"), "recibo_consumido")

        # Colisión en origen al deshacer
        r_mov2 = archivos.mover_archivo(str(orig), str(sub), raices=[self.raiz], gestor=self.gestor)
        rid2 = r_mov2.evidencia["recibo_id"]
        orig.write_text("nuevo ocupante", encoding="utf-8")
        r_undo_col = archivos.deshacer_movimiento_archivo(rid2, raices=[self.raiz], gestor=self.gestor)
        self.assertFalse(r_undo_col.ok)
        self.assertEqual(r_undo_col.evidencia.get("tipo_error"), "colision_origen")
        self.assertEqual(orig.read_text(encoding="utf-8"), "nuevo ocupante")

        # Destino eliminado antes de deshacer
        orig.unlink()
        (sub / "documento.pdf").unlink()
        r_undo_miss = archivos.deshacer_movimiento_archivo(rid2, raices=[self.raiz], gestor=self.gestor)
        self.assertFalse(r_undo_miss.ok)
        self.assertEqual(r_undo_miss.evidencia.get("tipo_error"), "destino_invalido")

        # Ruta fuera de raíz revocada
        orig2 = self.raiz_sec / "movido.txt"
        orig2.write_text("hola", encoding="utf-8")
        r_mov3 = archivos.mover_archivo(
            str(orig2), str(self.raiz / "movido.txt"), raices=[self.raiz, self.raiz_sec], gestor=self.gestor
        )
        rid3 = r_mov3.evidencia["recibo_id"]
        r_undo_rev = archivos.deshacer_movimiento_archivo(rid3, raices=[self.raiz], gestor=self.gestor)
        self.assertFalse(r_undo_rev.ok)
        self.assertEqual(r_undo_rev.evidencia.get("tipo_error"), "origen_no_autorizado")

        # Expiración TTL
        reloj = [0.0]
        g_ttl = GestorRecibos(ttl_default_s=10.0, reloj=lambda: reloj[0])
        orig3 = self.raiz / "ttl.txt"
        orig3.write_text("ttl", encoding="utf-8")
        r_mov4 = archivos.mover_archivo(str(orig3), str(sub / "ttl.txt"), raices=[self.raiz], gestor=g_ttl)
        rid4 = r_mov4.evidencia["recibo_id"]
        reloj[0] = 11.0
        r_exp = archivos.deshacer_movimiento_archivo(rid4, raices=[self.raiz], gestor=g_ttl)
        self.assertFalse(r_exp.ok)
        self.assertIn(r_exp.evidencia.get("tipo_error"), ("recibo_no_encontrado", "recibo_expirado"))

        # Destino terminado en / inexistente y origen symlink interno
        orig_slash = self.raiz / "para_slash.txt"
        orig_slash.write_text("slash", encoding="utf-8")
        r_slash = archivos.mover_archivo(
            str(orig_slash),
            f"{self.raiz / 'no_existe'}/",
            raices=[self.raiz],
            gestor=self.gestor,
        )
        self.assertFalse(r_slash.ok)
        self.assertEqual(r_slash.evidencia.get("tipo_error"), "destino_directorio_inexistente")

        objetivo_interno = self.raiz / "real.txt"
        objetivo_interno.write_text("real", encoding="utf-8")
        symlink_interno = self.raiz / "enlace_interno.txt"
        symlink_interno.symlink_to(objetivo_interno)
        r_sym = archivos.mover_archivo(
            str(symlink_interno),
            str(sub / "destino_sym.txt"),
            raices=[self.raiz],
            gestor=self.gestor,
        )
        self.assertFalse(r_sym.ok)
        self.assertEqual(r_sym.evidencia.get("tipo_error"), "origen_symlink")
        self.assertTrue(objetivo_interno.is_file())

        # Deshacer rechaza archivo reemplazado (st_ino/st_size distintos) sin consumir recibo
        orig4 = self.raiz / "integridad.txt"
        orig4.write_text("original", encoding="utf-8")
        r_mov5 = archivos.mover_archivo(str(orig4), str(sub / "integridad.txt"), raices=[self.raiz], gestor=self.gestor)
        rid5 = r_mov5.evidencia["recibo_id"]
        dest5 = sub / "integridad.txt"
        dest5.unlink()
        dest5.write_text("reemplazado con otro contenido", encoding="utf-8")
        r_mod = archivos.deshacer_movimiento_archivo(rid5, raices=[self.raiz], gestor=self.gestor)
        self.assertFalse(r_mod.ok)
        self.assertEqual(r_mod.evidencia.get("tipo_error"), "archivo_modificado")
        self.assertFalse(self.gestor.obtener(rid5).consumido)

    def test_mover_y_deshacer_con_fallback_copia_eperm(self):
        orig = self.raiz / "fallback.txt"
        orig.write_text("contenido fallback", encoding="utf-8")
        dest = self.raiz / "fallback_movido.txt"

        with mock.patch("os.link", side_effect=OSError(errno.EPERM, "not supported")):
            r_mov = archivos.mover_archivo(str(orig), str(dest), raices=[self.raiz], gestor=self.gestor)
        self.assertTrue(r_mov.ok)
        self.assertFalse(orig.exists())
        self.assertTrue(dest.is_file())
        rid = r_mov.evidencia["recibo_id"]
        self.assertEqual(self.gestor.obtener(rid).st_ino, os.stat(dest).st_ino)

        with mock.patch("os.link", side_effect=OSError(errno.EPERM, "not supported")):
            r_undo = archivos.deshacer_movimiento_archivo(rid, raices=[self.raiz], gestor=self.gestor)
        self.assertTrue(r_undo.ok)
        self.assertTrue(orig.is_file())
        self.assertFalse(dest.exists())
        self.assertEqual(orig.read_text(encoding="utf-8"), "contenido fallback")

    def test_categorias_descargas_y_exclusion_temporales(self):
        # Subcarpetas y extensiones de las nuevas categorías
        (self.raiz / "PDFs").mkdir()
        pdf_en_sub = self.raiz / "PDFs" / "guia.pdf"
        pdf_en_sub.write_text("pdf", encoding="utf-8")

        (self.raiz / "Documentos").mkdir()
        doc_xyz = self.raiz / "Documentos" / "informe_final.xyz"
        doc_xyz.write_text("doc", encoding="utf-8")

        (self.raiz / "Otros").mkdir()
        en_otros = self.raiz / "Otros" / "nota_rara.binx"
        en_otros.write_text("otros", encoding="utf-8")

        suelto_desc = self.raiz / "suelto.zzz"
        suelto_desc.write_text("suelto", encoding="utf-8")

        png_suelto = self.raiz / "foto.png"
        png_suelto.write_bytes(b"png")

        # Extensiones nuevas por categoría
        por_categoria = {
            "pdfs": ["guia.pdf"],
            "documentos": ["guia.pdf", "informe_final.xyz", "app.log"],
            "imagenes": ["foto.png", "captura.jfif"],
            "comprimidos": ["pack.tgz"],
            "instaladores": ["app.apk"],
            "minecraft": ["mapa.litematic", "shader.mcpack"],
            "emulacion": ["juego.cia", "rom.gba"],
            "isos": ["linux.iso", "disco.img"],
            "codigo": ["sketch.ino", "config.xml", "analisis.r", "tpl.hbs", "diag.mdj", "pcb.fzz"],
            "torrents": ["ubuntu.torrent"],
            "fuentes": ["inter.woff2"],
        }

        for nombre in (
            "app.log", "captura.jfif", "pack.tgz", "app.apk",
            "mapa.litematic", "shader.mcpack", "juego.cia", "rom.gba",
            "linux.iso", "disco.img", "sketch.ino", "config.xml",
            "analisis.r", "tpl.hbs", "diag.mdj", "pcb.fzz",
            "ubuntu.torrent", "inter.woff2",
        ):
            (self.raiz / nombre).write_text("x", encoding="utf-8")

        # Subcarpetas por categoría (sin extensión conocida)
        (self.raiz / "Minecraft").mkdir()
        (self.raiz / "Minecraft" / "notas_mc.dat").write_text("mc", encoding="utf-8")
        (self.raiz / "ROMs").mkdir()
        (self.raiz / "ROMs" / "save_emu.dat").write_text("emu", encoding="utf-8")
        (self.raiz / "Fuentes").mkdir()
        (self.raiz / "Fuentes" / "licencia.dat").write_text("font", encoding="utf-8")

        por_categoria["minecraft"].append("notas_mc.dat")
        por_categoria["emulacion"].append("save_emu.dat")
        por_categoria["fuentes"].append("licencia.dat")

        for categoria, esperados in por_categoria.items():
            with self.subTest(categoria=categoria):
                res = archivos.buscar_archivos_recientes(categoria=categoria, limite=10, raices=[self.raiz])
                self.assertTrue(res.ok)
                encontrados = {a["nombre"] for a in res.evidencia["archivos"]}
                self.assertTrue(set(esperados) <= encontrados, f"{categoria}: {encontrados}")

        # Categoría "otros" incluye Otros/ y sueltos desconocidos, pero excluye Documentos/ y .png
        res_otros = archivos.buscar_archivos_recientes(categoria="otros", limite=10, raices=[self.raiz])
        self.assertTrue(res_otros.ok)
        nombres_otros = {a["nombre"] for a in res_otros.evidencia["archivos"]}
        self.assertIn("nota_rara.binx", nombres_otros)
        self.assertIn("suelto.zzz", nombres_otros)
        self.assertNotIn("informe_final.xyz", nombres_otros)
        self.assertNotIn("foto.png", nombres_otros)

        # Exclusión de temporales de navegador (incl. doble extensión y mayúsculas)
        temporales = (
            "bajada.part",
            "archivo.zip.part",
            "MAYUS.PART",
            "curso.crdownload",
            "temp.tmp",
            "otro.download",
        )
        for nombre_tmp in temporales:
            (self.raiz / nombre_tmp).write_text("parcial", encoding="utf-8")

        res_sin = archivos.buscar_archivos_recientes(limite=10, raices=[self.raiz])
        self.assertTrue(res_sin.ok)
        self.assertTrue(
            set(temporales).isdisjoint({a["nombre"] for a in res_sin.evidencia["archivos"]})
        )

        res_cons = archivos.buscar_archivos_recientes(consulta="archivo.zip", raices=[self.raiz])
        self.assertEqual(res_cons.evidencia["archivos"], [])

        res_ext = archivos.buscar_archivos_recientes(extension="part", raices=[self.raiz])
        self.assertEqual(res_ext.evidencia["archivos"], [])

        res_ext_cr = archivos.buscar_archivos_recientes(extension="crdownload", raices=[self.raiz])
        self.assertEqual(res_ext_cr.evidencia["archivos"], [])


class TestContextoEscritorio(unittest.TestCase):
    def test_ventana_y_portapapeles_texto_truncado_y_shell_false(self):
        llamadas = []

        def fake_runner(cmd, **kwargs):
            llamadas.append((cmd, kwargs))
            if "--list-types" in cmd:
                return SimpleNamespace(returncode=0, stdout="image/png\ntext/plain;charset=utf-8\n")
            return SimpleNamespace(returncode=0, stdout="A" * 2500)

        res = contexto_escritorio.leer_contexto_escritorio(
            ventana_fn=lambda: {"class": "zen", "title": "T" * 300, "workspace": {"id": 2}},
            runner=fake_runner,
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.evidencia["ventana"]["clase"], "zen")
        self.assertEqual(len(res.evidencia["ventana"]["titulo"]), 200)
        self.assertEqual(res.evidencia["ventana"]["escritorio"], 2)
        clip = res.evidencia["portapapeles"]
        self.assertTrue(clip["disponible"])
        self.assertEqual(clip["mime"], "text/plain;charset=utf-8")
        self.assertTrue(clip["truncado"])
        self.assertEqual(len(clip["texto"]), 2000)
        self.assertEqual(clip["largo_original"], 2500)
        for _, kw in llamadas:
            self.assertFalse(kw.get("shell"))
            self.assertEqual(kw.get("timeout"), 1.5)

    def test_mime_no_textual_timeout_y_degradacion_sin_wl_paste(self):
        # Solo image/png -> rechazo no textual
        clip_img = contexto_escritorio.leer_portapapeles(
            runner=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="image/png\n")
        )
        self.assertFalse(clip_img["disponible"])
        self.assertEqual(clip_img["motivo"], "contenido_no_textual")

        # Timeout en wl-paste
        def fake_timeout(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=1.5)

        clip_to = contexto_escritorio.leer_portapapeles(runner=fake_timeout)
        self.assertFalse(clip_to["disponible"])
        self.assertEqual(clip_to["motivo"], "timeout")

        # Sin wl-paste y sin Hyprland -> degradación limpia
        res_deg = contexto_escritorio.leer_contexto_escritorio(
            ventana_fn=lambda: None,
            which_fn=lambda _bin: None,
        )
        self.assertTrue(res_deg.ok)
        self.assertIsNone(res_deg.evidencia["ventana"])
        self.assertEqual(res_deg.evidencia["portapapeles"]["motivo"], "wl_paste_no_disponible")

        # Ignora MIME con carácter nulo \x00
        clip_nul = contexto_escritorio.leer_portapapeles(
            runner=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="text/plain\x00bad\n")
        )
        self.assertFalse(clip_nul["disponible"])
        self.assertEqual(clip_nul["motivo"], "contenido_no_textual")


class TestEstadoSistemaYCatalogo48(unittest.TestCase):
    def test_estado_sistema_detallado_y_madeline_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            sensores_mock = {
                "ram_usada": 4096,
                "ram_total": 16384,
                "cpu_uso": 25.0,
                "cpu_temp": 55,
                "gpu_uso": None,
                "gpu_temp": None,
            }
            rm = ResourceManager(perfil_inicial="JUEGO")
            uso_mock = SimpleNamespace(total=100 * 1024**3, used=40 * 1024**3, free=60 * 1024**3)
            det = system.estado_sistema_detallado(
                rutas_raiz=[tmp],
                sensores_fn=lambda: sensores_mock,
                resource_manager=rm,
                disk_usage_fn=lambda _p: uso_mock,
            )
            self.assertEqual(det["sensores"], sensores_mock)
            self.assertEqual(len(det["discos"]), 1)
            self.assertEqual(det["discos"][0]["libre_gb"], 60.0)
            self.assertTrue(det["recursos"]["en_juego"])
            self.assertEqual(det["recursos"]["motivo"], "PERFIL_JUEGO")

            with mock.patch.object(ms, "leer_sensores", return_value=sensores_mock):
                res = ms.estado_sistema()
            self.assertIsInstance(res, Resultado)
            self.assertTrue(res.ok)
            self.assertIn("RAM 4,0 gigas ocupadas de 16,0", str(res))
            self.assertIn("sensores", res.evidencia)
            self.assertIn("discos", res.evidencia)
            self.assertIn("recursos", res.evidencia)

    def test_tools_necesarias_y_clasificacion_48_comandos(self):
        todos = COMANDOS_CONTROL_CONFIRMACION | COMANDOS_INFORMATIVOS | COMANDOS_OPERATIVOS
        self.assertEqual(len(todos), 52)
        self.assertEqual(clasificar_naturaleza_comando("buscar_archivos_recientes"), NaturalezaComando.INFORMATIVO)
        self.assertEqual(clasificar_naturaleza_comando("leer_contexto_escritorio"), NaturalezaComando.INFORMATIVO)
        self.assertEqual(clasificar_naturaleza_comando("abrir_archivo"), NaturalezaComando.OPERATIVO)
        self.assertEqual(clasificar_naturaleza_comando("mover_archivo"), NaturalezaComando.OPERATIVO)
        self.assertEqual(clasificar_naturaleza_comando("deshacer_movimiento_archivo"), NaturalezaComando.OPERATIVO)

        def nombres(texto):
            return {t["function"]["name"] for t in ms.tools_necesarias(texto)}

        self.assertTrue(
            {"buscar_archivos_recientes", "abrir_archivo", "mover_archivo", "deshacer_movimiento_archivo"}
            <= nombres("búscame el archivo pdf en descargas")
        )
        self.assertIn("leer_contexto_escritorio", nombres("lee lo que copie en el portapapeles"))
        self.assertEqual(nombres("¿cómo abro un archivo pdf?"), {"buscar_en_web"})
        self.assertEqual(nombres("¿qué es un archivo pdf?"), set())
        self.assertEqual(nombres("no quiero deshacer el movimiento del archivo"), {"buscar_en_web"})
        self.assertEqual(nombres("para qué sirve una mandarina"), {"buscar_en_web"})
        for frase in (
            "cuánto tiempo falta para abril",
            "una rama del árbol",
            "cuéntame un chiste",
        ):
            self.assertEqual(nombres(frase), set())

    def test_enum_categorias_y_frases_naturales_archivos(self):
        spec = ms.catalogo_tools.obtener("buscar_archivos_recientes")
        enum_actual = spec.parametros_schema["properties"]["categoria"]["enum"]
        self.assertEqual(
            enum_actual,
            [
                "pdfs", "documentos", "imagenes", "videos", "musica", "audio",
                "comprimidos", "instaladores", "minecraft", "emulacion",
                "isos", "codigo", "torrents", "fuentes", "otros",
            ],
        )

        def nombres(texto):
            return {t["function"]["name"] for t in ms.tools_necesarias(texto)}

        tools_archivos = {
            "buscar_archivos_recientes",
            "abrir_archivo",
            "mover_archivo",
            "deshacer_movimiento_archivo",
        }
        for frase in (
            "busca el zip que bajé",
            "¿qué descargué hoy en emulación?",
            "abre el instalador apk",
            "busca la iso",
            "busca el mod de minecraft",
            "busca el torrent",
            "abre la carpeta de fotos",
            "busca esa fuente",
        ):
            with self.subTest(frase=frase):
                self.assertTrue(tools_archivos <= nombres(frase), nombres(frase))

        self.assertEqual(nombres("¿qué es una iso?"), set())
        self.assertEqual(nombres("¿cómo abro un archivo zip?"), {"buscar_en_web"})
        self.assertEqual(nombres("no abras el instalador"), {"buscar_en_web"})


if __name__ == "__main__":
    unittest.main()
