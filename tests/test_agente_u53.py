"""Batería aislada de pruebas para Stage 5 — U-5.3.

Cubre:
1. Bucle multi-paso exitoso con perfil AGENT y sin fallback entre proveedores.
2. Topes duros (max_pasos, max_tool_calls, timeout_global_s, max_output_tokens,
   1 replanificación ante fallo recuperable + respuesta honesta).
3. Corte inmediato en NEEDS_CONFIRMATION (F-01) en paso intermedio.
4. Separación respuesta_voz vs detalle y callback on_inicio_plan fail-safe.
5. Preservación de thoughtSignature/partes_raw y usageMetadata en GeminiProvider
   (sin romper GroqProvider ni OllamaProvider).
6. Caché de prefijo en Gemini (systemInstruction estático y prefijo estable).
7. Freno real JUEGO con refresco TTL en ResourceManager.esta_en_modo_juego(),
   propagado a estado_sistema_detallado() y al PlanificadorAgente.
8. Optimización en frío de buscar_archivos_recientes (carpeta prioritaria y
   tiempo_max_s con reloj simulado).
9. Memoria ligera de sesión (ObjetoSesionReciente) y contexto_sesion_ligero.
10. Telemetría llm_metrics.jsonl fail-safe y libre de prompts/secretos.
"""

import aislamiento_escritorio  # noqa: F401
import entorno  # noqa: F401

import asyncio
from dataclasses import FrozenInstanceError
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import httpx

import madeline_server as ms
from core.agente import (
    ConfigAgente,
    PlanificadorAgente,
    formatear_respuesta_voz,
    requiere_modo_agente,
)
from core.conversacion import (
    GestorEstadoConversacional,
    PoliticaVigencia,
)
from core.models import ChatResponse
from resultado import EstadoResultado, Resultado
from services import archivos, system
from services.llm import (
    GeminiProvider,
    GroqProvider,
    LLMMessage,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
    LLMToolCall,
    LLMToolDefinition,
    LLMUsage,
    OllamaProvider,
    clasificar_error_metrica,
    registrar_metrica_llm,
    resolver_ruta_metricas,
)
from services.resource_manager import ResourceManager


class _FakeAgentProvider:
    def __init__(self, respuestas, nombre="gemini", model_agent="gemini-helium"):
        self.nombre = nombre
        self.default_model = "gemini-3.5-flash-lite"
        self.model_agent = model_agent
        self._respuestas = list(respuestas)
        self.solicitudes: list[LLMRequest] = []

    def resolver_modelo(self, *, model=None, perfil=None):
        if model is not None:
            return model
        if perfil == "agent":
            return self.model_agent
        return self.default_model

    async def generar_respuesta(self, solicitud: LLMRequest) -> LLMResponse:
        self.solicitudes.append(solicitud)
        item = self._respuestas.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def analizar_vision(self, imagen_bytes, extension, pregunta, model=None):
        return "ok"


class TestPlanificadorAgenteU53(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.raiz = Path(self._tmp.name) / "descargas"
        self.raiz.mkdir()
        self._prev_desc = os.environ.get("MADELINE_RUTA_DESCARGAS")
        self._prev_arch = os.environ.get("MADELINE_RUTAS_ARCHIVOS")
        self._prev_metrics = os.environ.get("MADELINE_LLM_METRICS_PATH")
        self.metrics_path = Path(self._tmp.name) / "metrics.jsonl"
        os.environ["MADELINE_RUTA_DESCARGAS"] = str(self.raiz)
        os.environ.pop("MADELINE_RUTAS_ARCHIVOS", None)
        os.environ["MADELINE_LLM_METRICS_PATH"] = str(self.metrics_path)

        self._prev_llm = ms._llm_inyectado
        self._prev_cb = ms.CALLBACK_INICIO_PLAN_AGENTE
        ms.gestor_estado_conversacional.reiniciar_todo()
        ms.memoria_contexto.clear()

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
        ms.CALLBACK_INICIO_PLAN_AGENTE = self._prev_cb
        ms.gestor_estado_conversacional.reiniciar_todo()
        ms.memoria_contexto.clear()
        if self._prev_desc is None:
            os.environ.pop("MADELINE_RUTA_DESCARGAS", None)
        else:
            os.environ["MADELINE_RUTA_DESCARGAS"] = self._prev_desc
        if self._prev_arch is None:
            os.environ.pop("MADELINE_RUTAS_ARCHIVOS", None)
        else:
            os.environ["MADELINE_RUTAS_ARCHIVOS"] = self._prev_arch
        if self._prev_metrics is None:
            os.environ.pop("MADELINE_LLM_METRICS_PATH", None)
        else:
            os.environ["MADELINE_LLM_METRICS_PATH"] = self._prev_metrics
        self._tmp.cleanup()

    def test_requiere_modo_agente_sin_falsos_positivos(self):
        tool_simple = LLMToolDefinition(nombre="ajustar_volumen", descripcion="vol", parametros={})
        tool_archivo = LLMToolDefinition(nombre="buscar_archivos_recientes", descripcion="arch", parametros={})

        self.assertFalse(requiere_modo_agente("hola", None))
        self.assertTrue(requiere_modo_agente("busca pdf", [tool_archivo]))
        self.assertTrue(requiere_modo_agente("sube el volumen y luego abre steam", [tool_simple]))
        self.assertTrue(requiere_modo_agente("organiza esto paso a paso", [tool_simple]))
        for simple in (
            "¿qué canción está sonando?",
            "cuánto es 2 + 2",
            "sube el volumen",
            "abre steam",
            "¿por qué hiciste eso?",
        ):
            self.assertFalse(requiere_modo_agente(simple, [tool_simple]), simple)

    async def test_bucle_multipaso_perfil_agent_y_sin_fallback(self):
        pdf = self.raiz / "factura.pdf"
        pdf.write_text("pdf", encoding="utf-8")

        fake = _FakeAgentProvider([
            LLMResponse(
                tool_calls=[LLMToolCall(id="c1", nombre="buscar_archivos_recientes", argumentos={"extension": "pdf"})],
                finish_reason="stop",
                modelo="gemini-helium",
                proveedor="gemini",
                usage=LLMUsage(prompt_tokens=100, output_tokens=20, cached_tokens=40, thought_tokens=10),
            ),
            LLMResponse(
                tool_calls=[LLMToolCall(id="c2", nombre="abrir_archivo", argumentos={"ruta": str(pdf)})],
                finish_reason="stop",
                modelo="gemini-helium",
                proveedor="gemini",
            ),
            LLMResponse(
                texto="Listo, **abrí** `factura.pdf` desde /home/keric/Descargas/PDFs/factura.pdf.",
                finish_reason="stop",
                modelo="gemini-helium",
                proveedor="gemini",
            ),
        ])
        ms._llm_inyectado = fake

        callbacks = []

        def cb_inicio(origen, info):
            callbacks.append((origen, info))
            raise RuntimeError("fallo inocuo del callback")

        ms.CALLBACK_INICIO_PLAN_AGENTE = cb_inicio

        rm_default = ResourceManager(perfil_inicial="DEFAULT")
        with mock.patch.object(ms, "obtener_resource_manager", return_value=rm_default), mock.patch.object(
            rm_default, "detectar_juego_activo", return_value=(None, False)
        ), mock.patch.object(archivos.subprocess, "Popen") as m_popen, mock.patch.object(
            archivos.shutil, "which", return_value="/usr/bin/xdg-open"
        ):
            res = await ms.procesar_mensaje(
                ms.ChatRequest(message="busca el archivo pdf y abre el primero"),
                origen="pc",
            )

        self.assertEqual(len(fake.solicitudes), 3)
        self.assertTrue(all(s.model == "gemini-helium" for s in fake.solicitudes))
        self.assertEqual(m_popen.call_count, 1)
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(callbacks[0][0], "pc")
        self.assertNotIn("**", res.response)
        self.assertNotIn("/home/keric/Descargas/PDFs/", res.response)
        self.assertIn("factura.pdf", res.response)
        self.assertIsNotNone(res.detalle)
        self.assertEqual(res.detalle["modo"], "agente")
        self.assertEqual(res.detalle["pasos_llm"], 3)
        self.assertEqual(res.detalle["total_tool_calls"], 2)

        # Verificar telemetría JSONL registrada con perfil="agent" y tokens
        self.assertTrue(self.metrics_path.is_file())
        metricas_lineas = [json.loads(l) for l in self.metrics_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(metricas_lineas), 3)
        self.assertTrue(all(m["perfil"] == "agent" for m in metricas_lineas))
        self.assertEqual([m["pasos_agente"] for m in metricas_lineas], [1, 2, 3])
        self.assertEqual(metricas_lineas[0]["cached_tokens"], 40)
        self.assertEqual(metricas_lineas[0]["thought_tokens"], 10)

        # Sin fallback ante error del proveedor
        fake_err = _FakeAgentProvider([LLMProviderError("caida simulada", provider="gemini")])
        ms._llm_inyectado = fake_err
        with mock.patch.object(ms, "obtener_resource_manager", return_value=rm_default), mock.patch.object(
            rm_default, "detectar_juego_activo", return_value=(None, False)
        ):
            with self.assertRaises(ms.HTTPException) as ctx:
                await ms.procesar_mensaje(ms.ChatRequest(message="busca el archivo pdf"), origen="pc")
        self.assertEqual(ctx.exception.status_code, 500)

    async def test_topes_duros_replanificacion_y_timeout(self):
        tools_def = [LLMToolDefinition(nombre="t1", descripcion="t1", parametros={})]

        # 1. max_pasos
        calls_p = [0]

        async def llm_siempre_tool(sol, *, perfil, paso_actual):
            calls_p[0] += 1
            return LLMResponse(tool_calls=[LLMToolCall(id=f"c{calls_p[0]}", nombre="t1", argumentos={})])

        async def tool_ok(fn_name, fn_args, **kw):
            return fn_name, Resultado(True, "paso ok", estado=EstadoResultado.SUCCESS), None

        plan_p = PlanificadorAgente(
            config=ConfigAgente(max_pasos=2, max_tool_calls_por_turno=6),
            ejecutar_tool_fn=tool_ok,
            llamar_llm_fn=llm_siempre_tool,
        )
        res_p = await plan_p.ejecutar(
            mensajes_iniciales=[LLMMessage.user("u")],
            tools_definiciones=tools_def,
            mensaje_usuario="u",
        )
        self.assertEqual(res_p.cortado_por, "max_pasos")
        self.assertEqual(res_p.pasos_llm, 2)
        self.assertFalse(res_p.ok)

        # 2. max_tool_calls_por_turno
        ejecutadas = []

        async def llm_muchas(sol, *, perfil, paso_actual):
            return LLMResponse(
                tool_calls=[
                    LLMToolCall(id=f"k{i}", nombre="t1", argumentos={})
                    for i in range(4)
                ]
            )

        async def tool_track(fn_name, fn_args, **kw):
            ejecutadas.append(1)
            return fn_name, Resultado(True, "ok", estado=EstadoResultado.SUCCESS), None

        plan_c = PlanificadorAgente(
            config=ConfigAgente(max_pasos=4, max_tool_calls_por_turno=2),
            ejecutar_tool_fn=tool_track,
            llamar_llm_fn=llm_muchas,
        )
        res_c = await plan_c.ejecutar(
            mensajes_iniciales=[LLMMessage.user("u")],
            tools_definiciones=tools_def,
            mensaje_usuario="u",
        )
        self.assertEqual(res_c.cortado_por, "max_tool_calls")
        self.assertEqual(len(ejecutadas), 2)

        # 3. 1 replanificación permitida; segundo fallo corta honestamente
        seq_llm = [0]

        async def llm_rep(sol, *, perfil, paso_actual):
            seq_llm[0] += 1
            return LLMResponse(tool_calls=[LLMToolCall(id=f"r{seq_llm[0]}", nombre="t1", argumentos={})])

        async def tool_falla(fn_name, fn_args, **kw):
            return fn_name, Resultado(False, "No encontré el archivo.", estado=EstadoResultado.FAILURE), None

        plan_r = PlanificadorAgente(
            config=ConfigAgente(max_pasos=4, max_replanificaciones=1),
            ejecutar_tool_fn=tool_falla,
            llamar_llm_fn=llm_rep,
        )
        res_r = await plan_r.ejecutar(
            mensajes_iniciales=[LLMMessage.user("u")],
            tools_definiciones=tools_def,
            mensaje_usuario="u",
        )
        self.assertEqual(res_r.cortado_por, "max_replanificaciones")
        self.assertEqual(res_r.pasos_llm, 2)
        self.assertFalse(res_r.ok)
        self.assertIn("no encontré", res_r.respuesta_voz.lower())

        # 4. timeout_global_s
        async def llm_lento(sol, *, perfil, paso_actual):
            await asyncio.sleep(0.5)
            return LLMResponse(texto="tarde")

        plan_t = PlanificadorAgente(
            config=ConfigAgente(timeout_global_s=0.05),
            ejecutar_tool_fn=tool_ok,
            llamar_llm_fn=llm_lento,
        )
        res_t = await plan_t.ejecutar(
            mensajes_iniciales=[LLMMessage.user("u")],
            tools_definiciones=tools_def,
            mensaje_usuario="u",
        )
        self.assertEqual(res_t.cortado_por, "timeout_global")
        self.assertFalse(res_t.ok)
        self.assertIn("tiempo", res_t.respuesta_voz.lower())

        # 5. max_pasos=1 con max_replanificaciones=1 -> cortado_por="max_pasos"
        plan_1 = PlanificadorAgente(
            config=ConfigAgente(max_pasos=1, max_replanificaciones=1),
            ejecutar_tool_fn=tool_falla,
            llamar_llm_fn=llm_rep,
        )
        res_1 = await plan_1.ejecutar(
            mensajes_iniciales=[LLMMessage.user("u")],
            tools_definiciones=tools_def,
            mensaje_usuario="u",
        )
        self.assertEqual(res_1.cortado_por, "max_pasos")
        self.assertFalse(res_1.ok)

        # 6. Timeout durante _ejecutar_tool -> cortado_por="timeout_global"
        async def llm_rapido_tool(sol, *, perfil, paso_actual):
            return LLMResponse(tool_calls=[LLMToolCall(id="slow1", nombre="t1", argumentos={})])

        async def tool_lenta(fn_name, fn_args, **kw):
            await asyncio.sleep(0.5)
            return fn_name, Resultado(True, "tarde", estado=EstadoResultado.SUCCESS), None

        plan_tl = PlanificadorAgente(
            config=ConfigAgente(timeout_global_s=0.05),
            ejecutar_tool_fn=tool_lenta,
            llamar_llm_fn=llm_rapido_tool,
        )
        res_tl = await plan_tl.ejecutar(
            mensajes_iniciales=[LLMMessage.user("u")],
            tools_definiciones=tools_def,
            mensaje_usuario="u",
        )
        self.assertEqual(res_tl.cortado_por, "timeout_global")
        self.assertFalse(res_tl.ok)

    async def test_corte_inmediato_f01_en_paso_intermedio(self):
        script = self.raiz / "instalar.sh"
        script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")

        fake = _FakeAgentProvider([
            LLMResponse(
                tool_calls=[LLMToolCall(id="f1", nombre="buscar_archivos_recientes", argumentos={"extension": "sh"})],
                finish_reason="stop",
            ),
            LLMResponse(
                tool_calls=[
                    LLMToolCall(id="f2", nombre="abrir_archivo", argumentos={"ruta": str(script)}),
                    LLMToolCall(id="f3", nombre="leer_contexto_escritorio", argumentos={}),
                ],
                finish_reason="stop",
            ),
            LLMResponse(texto="NO_DEBE_LLAMARSE"),
        ])
        ms._llm_inyectado = fake

        rm_default = ResourceManager(perfil_inicial="DEFAULT")
        with mock.patch.object(ms, "obtener_resource_manager", return_value=rm_default), mock.patch.object(
            rm_default, "detectar_juego_activo", return_value=(None, False)
        ), mock.patch.object(archivos.subprocess, "Popen") as m_popen:
            res = await ms.procesar_mensaje(
                ms.ChatRequest(message="busca el archivo instalar.sh y abrelo"),
                origen="pc",
            )

        self.assertEqual(len(fake.solicitudes), 2)
        m_popen.assert_not_called()
        self.assertTrue(res.detalle["requiere_confirmacion"])
        self.assertEqual(res.detalle["cortado_por"], "confirmacion_f01")
        self.assertEqual(res.detalle["total_tool_calls"], 2)
        self.assertIn("sí", res.response.lower())
        self.assertNotIn(str(self.raiz), res.response)
        self.assertIn("instalar.sh", res.response)

    def test_formatear_respuesta_voz_limpia_json_markdown_y_rutas(self):
        bruto = (
            "## Resultado\n"
            "- **Archivo:** `informe.pdf` en /home/keric/Imágenes/vacaciones.png.\n"
            "Anidado: {\"a\": {\"b\": {\"c\": {\"d\": {\"e\": {\"f\": 1}}}}}}.\n"
            "Lista: [\"a\", \"b\"].\n"
            "Control\x00\x07: .\n"
            "Segunda frase limpia. Tercera frase que sobra."
        )
        voz = formatear_respuesta_voz(bruto, max_chars=240)
        self.assertNotIn("##", voz)
        self.assertNotIn("**", voz)
        self.assertNotIn("`", voz)
        self.assertNotIn("{", voz)
        self.assertNotIn('["a"', voz)
        self.assertNotIn("\x00", voz)
        self.assertNotIn("\x07", voz)
        self.assertNotIn(": .", voz)
        self.assertNotIn("/home/keric/Imágenes/", voz)
        self.assertIn("vacaciones.png", voz)
        self.assertNotIn("Tercera frase", voz)
        self.assertLessEqual(len(voz), 240)

    async def test_chat_response_serializacion_registro_acciones_alucinacion_y_fast_juego(self):
        # ChatResponse omite 'detalle' cuando es None y lo incluye cuando tiene dict
        d_sin = ChatResponse(response="hola").model_dump()
        self.assertNotIn("detalle", d_sin)
        for k in ("response", "image_path", "audio_path", "audio_url", "transcripcion"):
            self.assertIn(k, d_sin)
        d_con = ChatResponse(response="hola", detalle={"modo": "agente"}).model_dump()
        self.assertEqual(d_con["detalle"], {"modo": "agente"})

        # registro["acciones"] guarda [fn_name, fn_args] en camino agéntico
        pdf = self.raiz / "reg.pdf"
        pdf.write_text("x", encoding="utf-8")
        fake_reg = _FakeAgentProvider([
            LLMResponse(tool_calls=[LLMToolCall(id="ra1", nombre="buscar_archivos_recientes", argumentos={"extension": "pdf"})]),
            LLMResponse(texto="Encontré reg.pdf."),
        ])
        ms._llm_inyectado = fake_reg
        registro = {"ruta": None, "acciones": []}
        rm_default = ResourceManager(perfil_inicial="DEFAULT")
        with mock.patch.object(ms, "obtener_resource_manager", return_value=rm_default), mock.patch.object(
            rm_default, "detectar_juego_activo", return_value=(None, False)
        ):
            await ms._procesar_mensaje(ms.ChatRequest(message="busca el archivo pdf"), origen="pc", registro=registro)
        self.assertEqual(registro["acciones"], [["buscar_archivos_recientes", {"extension": "pdf"}]])

        # Guarda anti-alucinación en camino agéntico cuando not res_agente.pasos
        fake_alu = _FakeAgentProvider([LLMResponse(texto="Listo, ya está abierta y lista.")])
        ms._llm_inyectado = fake_alu
        with mock.patch.object(ms, "obtener_resource_manager", return_value=rm_default), mock.patch.object(
            rm_default, "detectar_juego_activo", return_value=(None, False)
        ), mock.patch.object(ms, "router_local", return_value=[]):
            r_alu = await ms.procesar_mensaje(
                ms.ChatRequest(message="abre el archivo pdf y dime"),
                origen="pc",
            )
        self.assertIn("no se ejecutó ninguna herramienta", r_alu.response.lower())

        # Camino FAST bloquea analizar_pantalla cuando JUEGO está activo
        rm_juego = ResourceManager(perfil_inicial="JUEGO")
        fake_fast = _FakeAgentProvider([
            LLMResponse(tool_calls=[LLMToolCall(id="fj1", nombre="analizar_pantalla", argumentos={"pregunta": "que ves"})]),
        ])
        ms._llm_inyectado = fake_fast
        with mock.patch.object(ms, "obtener_resource_manager", return_value=rm_juego), mock.patch.object(
            ms, "analizar_pantalla", mock.AsyncMock(return_value="NO_DEBE_EJECUTARSE")
        ) as m_vis:
            r_fast_j = await ms.procesar_mensaje(
                ms.ChatRequest(message="mira la pantalla"),
                origen="pc",
            )
        m_vis.assert_not_called()
        self.assertIn("juego", r_fast_j.response.lower())

    async def test_cancelled_error_registra_metrica_cancelled(self):
        fake_cancel = _FakeAgentProvider([asyncio.CancelledError()])
        with self.assertRaises(asyncio.CancelledError):
            await ms._generar_con_proveedor(
                fake_cancel,
                LLMRequest(mensajes=[LLMMessage.user("hola")]),
                perfil="agent",
                pasos_agente=2,
            )
        lineas = [json.loads(l) for l in self.metrics_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(lineas), 1)
        self.assertFalse(lineas[0]["ok"])
        self.assertEqual(lineas[0]["error_code"], "cancelled")

    def test_freno_juego_ttl_en_resource_manager_system_y_agente(self):
        detectar_calls = [0]

        def fake_proc():
            detectar_calls[0] += 1
            return "celeste"

        rm = ResourceManager(
            perfil_inicial="DEFAULT",
            ttl_juego_activo_segundos=5.0,
            lector_ventana_activa=lambda: None,
            lector_clientes=lambda: [],
            lector_procesos=fake_proc,
        )
        en_j1, mot1, det1 = rm.esta_en_modo_juego()
        en_j2, mot2, det2 = rm.esta_en_modo_juego()
        self.assertTrue(en_j1 and en_j2)
        self.assertEqual((mot1, mot2), ("JUEGO_EN_EJECUCION", "JUEGO_EN_EJECUCION"))
        self.assertEqual((det1, det2), ("proceso:celeste", "proceso:celeste"))
        self.assertEqual(detectar_calls[0], 1)  # Caché TTL evitó segundo escaneo

        # Expiración TTL (>5 s) y limpieza en fijar_perfil()
        reloj_rm = [100.0]
        with mock.patch("services.resource_manager.time.monotonic", side_effect=lambda: reloj_rm[0]):
            rm_ttl = ResourceManager(
                perfil_inicial="DEFAULT",
                ttl_juego_activo_segundos=5.0,
                lector_ventana_activa=lambda: None,
                lector_clientes=lambda: [],
                lector_procesos=fake_proc,
            )
            rm_ttl.esta_en_modo_juego()
            self.assertEqual(detectar_calls[0], 2)
            reloj_rm[0] = 106.0
            rm_ttl.esta_en_modo_juego()
            self.assertEqual(detectar_calls[0], 3)
            rm_ttl.fijar_perfil("DEFAULT")
            self.assertIsNone(rm_ttl._cache_juego)
            self.assertIsNone(rm_ttl._cache_proc)

        det_sys = system.estado_sistema_detallado(
            rutas_raiz=[self.raiz],
            sensores_fn=lambda: {"ram_usada": 1024, "ram_total": 8192, "cpu_uso": 10.0, "cpu_temp": 50, "gpu_uso": None, "gpu_temp": None},
            resource_manager=rm,
        )
        self.assertTrue(det_sys["recursos"]["en_juego"])
        self.assertEqual(det_sys["recursos"]["motivo"], "JUEGO_EN_EJECUCION")
        self.assertEqual(det_sys["recursos"]["juego_detectado"], "proceso:celeste")

        # En modo JUEGO el agente recorta max_pasos/max_tool_calls/max_output_tokens y bloquea tool pesada
        async def _run():
            sols = []

            async def llm_j(sol, *, perfil, paso_actual):
                sols.append(sol)
                return LLMResponse(tool_calls=[LLMToolCall(id="j1", nombre="analizar_pantalla", argumentos={"pregunta": "x"})])

            async def tool_j(fn_name, fn_args, *, origen, mensaje_usuario, verificar_juego):
                self.assertTrue(verificar_juego)
                return fn_name, Resultado(False, "pospuesta", {"bloqueada_por": "PERFIL_JUEGO"}, EstadoResultado.FAILURE), None

            plan = PlanificadorAgente(
                config=ConfigAgente(max_pasos=4, max_tool_calls_por_turno=6, max_output_tokens=450),
                ejecutar_tool_fn=tool_j,
                llamar_llm_fn=llm_j,
                resource_manager=rm,
            )
            res = await plan.ejecutar(
                mensajes_iniciales=[LLMMessage.user("mira pantalla")],
                tools_definiciones=[LLMToolDefinition(nombre="analizar_pantalla", descripcion="v", parametros={})],
                mensaje_usuario="mira pantalla",
            )
            self.assertEqual(sols[0].max_tokens, 250)
            self.assertEqual(res.cortado_por, "bloqueo_juego")
            self.assertTrue(res.modo_juego)
            self.assertFalse(res.ok)

        asyncio.run(_run())


class TestGeminiPrefixYThoughtSignature(unittest.TestCase):
    def test_thought_signature_partes_raw_y_cache_prefijo(self):
        provider = GeminiProvider(api_key="AIzaTestKey1234567890", usar_entorno=False)
        data = {
            "modelVersion": "gemini-helium",
            "usageMetadata": {
                "promptTokenCount": 120,
                "candidatesTokenCount": 30,
                "cachedContentTokenCount": 80,
                "thoughtsTokenCount": 15,
                "totalTokenCount": 150,
            },
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"thought": True, "text": "razonando"},
                            {
                                "functionCall": {"id": "native_1", "name": "buscar_archivos_recientes", "args": {"extension": "pdf"}},
                                "thoughtSignature": "SIG_ABC_123",
                            },
                        ]
                    },
                }
            ],
        }
        resp = provider._procesar_respuesta(data, target_model="gemini-helium", api_key="AIzaTestKey1234567890")
        self.assertEqual(resp.tool_calls[0].thought_signature, "SIG_ABC_123")
        self.assertIsNotNone(resp.partes_raw)
        self.assertEqual(resp.usage.cached_tokens, 80)
        self.assertEqual(resp.usage.thought_tokens, 15)

        req1 = LLMRequest(
            mensajes=[
                LLMMessage.system("SYSTEM_ESTATICO"),
                LLMMessage.system("Recuerdo: le gusta Celeste", es_contexto_dinamico=True),
                LLMMessage.user("busca mi pdf"),
            ],
            contexto_dinamico="Fecha y hora: lunes 10:00",
        )
        p1 = provider._construir_payload(req1)
        self.assertEqual(p1["systemInstruction"], {"parts": [{"text": "SYSTEM_ESTATICO"}]})
        self.assertIn("Fecha y hora", p1["contents"][0]["parts"][0]["text"])
        self.assertIn("Celeste", p1["contents"][0]["parts"][0]["text"])

        req2 = LLMRequest(
            mensajes=[
                *req1.mensajes,
                LLMMessage.assistant(contenido=resp.texto, tool_calls=resp.tool_calls, partes_raw=resp.partes_raw),
                LLMMessage.tool_result("native_1", '{"ok":true}', nombre="buscar_archivos_recientes"),
            ],
            contexto_dinamico="Fecha y hora: lunes 10:00",
        )
        p2 = provider._construir_payload(req2)
        # Prefijo byte-a-byte idéntico entre iteraciones 1 y 2
        self.assertEqual(p1["systemInstruction"], p2["systemInstruction"])
        self.assertEqual(p1["contents"][0], p2["contents"][0])
        # partes_raw y thoughtSignature preservados + fr.id presente solo por ser ID nativo
        self.assertEqual(p2["contents"][1]["parts"][1]["thoughtSignature"], "SIG_ABC_123")
        self.assertEqual(p2["contents"][2]["parts"][0]["functionResponse"]["id"], "native_1")

        # ID sintético (sin id nativo) -> functionResponse sin "id"; usageMetadata parcial/corrupto/bool
        data_sint = {
            "modelVersion": "gemini-helium",
            "usageMetadata": {
                "promptTokenCount": True,
                "candidatesTokenCount": -5,
                "cachedContentTokenCount": "mal",
                "thoughtsTokenCount": 7,
            },
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"functionCall": {"name": "tool_a", "args": {"x": 1}}, "thoughtSignature": 123},
                            {"functionCall": {"name": "tool_b", "args": {"y": 2}}},
                        ]
                    },
                }
            ],
        }
        resp_s = provider._procesar_respuesta(data_sint, target_model="gemini-helium", api_key="AIzaTestKey1234567890")
        self.assertEqual(len(resp_s.tool_calls), 2)
        self.assertIsNone(resp_s.tool_calls[0].thought_signature)
        self.assertIsNone(resp_s.usage.prompt_tokens)
        self.assertIsNone(resp_s.usage.output_tokens)
        self.assertIsNone(resp_s.usage.cached_tokens)
        self.assertEqual(resp_s.usage.thought_tokens, 7)

        req_s = LLMRequest(
            mensajes=[
                LLMMessage.system("S"),
                LLMMessage.user("U"),
                LLMMessage.assistant(tool_calls=resp_s.tool_calls, partes_raw=resp_s.partes_raw),
                LLMMessage.tool_result(resp_s.tool_calls[0].id, '{"ok":true}', nombre="tool_a"),
                LLMMessage.tool_result(resp_s.tool_calls[1].id, '{"ok":true}', nombre="tool_b"),
            ]
        )
        ps = provider._construir_payload(req_s)
        self.assertNotIn("id", ps["contents"][2]["parts"][0]["functionResponse"])
        self.assertNotIn("id", ps["contents"][2]["parts"][1]["functionResponse"])

        # Solicitud sin USER con contexto dinámico
        req_sin_u = LLMRequest(
            mensajes=[LLMMessage.system("S"), LLMMessage.assistant("hola")],
            contexto_dinamico="Fecha: hoy",
        )
        p_su = provider._construir_payload(req_sin_u)
        self.assertEqual(p_su["contents"][0]["role"], "user")
        self.assertIn("Fecha: hoy", p_su["contents"][0]["parts"][0]["text"])

    def test_groq_y_ollama_contexto_dinamico_y_usage(self):
        groq_p = GroqProvider(api_key="test", usar_entorno=False)
        msgs_g = groq_p._convertir_mensajes(
            [
                LLMMessage.system("BASE"),
                LLMMessage.system("MEM", es_contexto_dinamico=True),
                LLMMessage.user("hola"),
            ],
            contexto_dinamico="FECHA",
        )
        sys_msgs = [m for m in msgs_g if m["role"] == "system"]
        self.assertEqual(len(sys_msgs), 1)
        self.assertIn("FECHA", sys_msgs[0]["content"])
        self.assertIn("MEM", sys_msgs[0]["content"])

        # Usage inmune a MagicMock
        fake_resp = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=None), finish_reason="stop")],
            model="m1",
            usage=SimpleNamespace(
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
                prompt_tokens_details=SimpleNamespace(cached_tokens=4),
            ),
        )
        out_g = groq_p._procesar_respuesta(fake_resp)
        self.assertEqual(out_g.usage.prompt_tokens, 10)
        self.assertEqual(out_g.usage.output_tokens, 5)
        self.assertEqual(out_g.usage.cached_tokens, 4)

        mock_resp = mock.MagicMock()
        mock_resp.choices = [SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=None), finish_reason="stop")]
        mock_resp.model = "m1"
        self.assertIsNone(groq_p._procesar_respuesta(mock_resp).usage)

        ollama_p = OllamaProvider(default_model="qwen2.5:3b", register_atexit=False)
        msgs_o = ollama_p._convertir_mensajes(
            [LLMMessage.system("BASE"), LLMMessage.user("hola")],
            contexto_dinamico="FECHA",
        )
        self.assertEqual(len([m for m in msgs_o if m["role"] == "system"]), 1)
        self.assertIn("FECHA", msgs_o[0]["content"])


class TestArchivosOptimizacionYSesionYMetricas(unittest.TestCase):
    def test_buscar_archivos_prioriza_categoria_y_timeout_blando(self):
        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp) / "descargas"
            raiz.mkdir()
            (raiz / "PDFs").mkdir()
            (raiz / "Otros").mkdir()
            (raiz / "PDFs" / "objetivo.pdf").write_text("pdf", encoding="utf-8")
            for i in range(5):
                (raiz / "Otros" / f"relleno_{i}.binx").write_text("x", encoding="utf-8")

            # Reloj simulado: 7 ticks bastan para escanear PDFs/objetivo.pdf
            # y agotar tiempo_max_s al llegar a Otros/relleno_0.binx.
            ticks = [0.0]

            def fake_clock():
                ticks[0] += 0.2
                return ticks[0]

            res = archivos.buscar_archivos_recientes(
                categoria="pdfs",
                raices=[raiz],
                tiempo_max_s=1.4,
                reloj=fake_clock,
            )
            self.assertTrue(res.ok)
            self.assertTrue(res.evidencia["tiempo_agotado"])
            self.assertTrue(res.evidencia["truncado_escaneo"])
            self.assertIn("objetivo.pdf", [a["nombre"] for a in res.evidencia["archivos"]])

            # Validación de tiempo_max_s inválido
            for malo in (float("nan"), float("inf"), True, 0, -1.0):
                with self.subTest(tiempo_max_s=malo):
                    r_bad = archivos.buscar_archivos_recientes(raices=[raiz], tiempo_max_s=malo)
                    self.assertFalse(r_bad.ok)
                    self.assertEqual(r_bad.evidencia.get("tipo_error"), "validacion_argumentos")

    def test_memoria_ligera_sesion_y_contexto_sesion_ligero(self):
        gestor = GestorEstadoConversacional(PoliticaVigencia(ttl_objeto_sesion_s=300.0, max_objetos_sesion=5))
        for i in range(7):
            gestor.registrar_objeto_sesion("pc", "archivo", f"doc_{i}.pdf", ruta=f"/d/doc_{i}.pdf", timestamp=10.0 + i)
        # Deduplicación mueve doc_3 al frente
        gestor.registrar_objeto_sesion("pc", "archivo", "doc_3.pdf", ruta="/d/doc_3.pdf", timestamp=20.0)
        objs_pc = gestor.obtener_objetos_sesion("pc", ahora=25.0)
        self.assertEqual(len(objs_pc), 5)
        self.assertEqual(objs_pc[0].etiqueta, "doc_3.pdf")
        self.assertEqual(gestor.obtener_objetos_sesion("telefono", ahora=25.0), ())
        with self.assertRaises(FrozenInstanceError):
            objs_pc[0].etiqueta = "mutado"  # type: ignore[misc]
        # Expiración TTL
        self.assertEqual(gestor.obtener_objetos_sesion("pc", ahora=400.0), ())

        ms.gestor_estado_conversacional.reiniciar_todo()
        ms.gestor_estado_conversacional.registrar_objeto_sesion(
            "pc", "archivo", "contrato.pdf", ruta="/d/contrato.pdf", recibo_id="rec_abc123"
        )
        ctx = ms.contexto_sesion_ligero("pc", "mueve ese archivo")
        self.assertIn("contrato.pdf", ctx)
        self.assertIn("rec_abc123", ctx)
        self.assertEqual(ms.contexto_sesion_ligero("pc", "¿qué es un archivo pdf?"), "")
        self.assertEqual(ms.contexto_sesion_ligero("pc", "¿cuál fue el último resultado de la u?"), "")
        ms.gestor_estado_conversacional.reiniciar_todo()

        # Secuencia buscar -> mover -> deshacer sin duplicados ni entradas fantasma
        g_seq = GestorEstadoConversacional()
        g_seq.registrar_resultado_herramienta(
            "pc",
            "buscar_archivos_recientes",
            Resultado(True, "ok", {"archivos": [{"nombre": "a.pdf", "ruta": "/d/a.pdf", "carpeta": "PDFs"}]}),
        )
        g_seq.registrar_resultado_herramienta(
            "pc",
            "mover_archivo",
            Resultado(True, "ok", {"origen": "/d/a.pdf", "destino": "/d/sub/a.pdf", "recibo_id": "rec_1"}),
        )
        objs_mov = g_seq.obtener_objetos_sesion("pc")
        self.assertEqual(len(objs_mov), 1)
        self.assertEqual(objs_mov[0].ruta, "/d/sub/a.pdf")
        self.assertEqual(objs_mov[0].recibo_id, "rec_1")
        g_seq.registrar_resultado_herramienta(
            "pc",
            "deshacer_movimiento_archivo",
            Resultado(True, "ok", {"origen": "/d/a.pdf", "destino": "/d/sub/a.pdf", "recibo_id": "rec_1"}),
        )
        objs_undo = g_seq.obtener_objetos_sesion("pc")
        self.assertEqual(len(objs_undo), 1)
        self.assertEqual(objs_undo[0].ruta, "/d/a.pdf")

    def test_telemetria_llm_metrics_segura_y_sin_secretos(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruta = Path(tmp) / "llm_metrics.jsonl"
            ok = registrar_metrica_llm(
                proveedor="gemini",
                perfil="agent",
                modelo="gemini-helium",
                latencia_ms=123.456,
                usage=LLMUsage(prompt_tokens=10, output_tokens=5, cached_tokens=4, thought_tokens=2),
                finish_reason="stop",
                num_tool_calls=1,
                pasos_agente=2,
                ok=True,
                ruta=ruta,
            )
            self.assertTrue(ok)
            err_code = clasificar_error_metrica(RuntimeError("AIzaSecret123 gsk_Secret456 texto del usuario"))
            registrar_metrica_llm(
                proveedor="gemini",
                perfil="agent",
                modelo="gemini-helium",
                latencia_ms=50.0,
                ok=False,
                error_code=err_code,
                ruta=ruta,
            )
            contenido = ruta.read_text(encoding="utf-8")
            self.assertNotIn("AIzaSecret123", contenido)
            self.assertNotIn("gsk_Secret456", contenido)
            self.assertNotIn("texto del usuario", contenido)
            lineas = [json.loads(l) for l in contenido.splitlines()]
            self.assertEqual(len(lineas), 2)
            claves_esperadas = {
                "ts_utc", "proveedor", "perfil", "modelo", "latencia_ms",
                "prompt_tokens", "output_tokens", "cached_tokens", "thought_tokens",
                "finish_reason", "num_tool_calls", "pasos_agente", "ok", "error_code",
            }
            self.assertEqual(set(lineas[0].keys()), claves_esperadas)
            self.assertEqual(lineas[1]["error_code"], "RuntimeError")

            # Modo desactivado y ruta inválida (fail-safe)
            self.assertIsNone(resolver_ruta_metricas("off"))
            self.assertIsNone(resolver_ruta_metricas("bad\x00path.jsonl"))
            self.assertFalse(
                registrar_metrica_llm(
                    proveedor="gemini", perfil="fast", modelo="m", latencia_ms=1.0, ruta="off"
                )
            )
            self.assertFalse(
                registrar_metrica_llm(
                    proveedor="gemini", perfil="fast", modelo="m", latencia_ms=1.0, ruta="bad\x00path.jsonl"
                )
            )

            # O_NOFOLLOW: symlink hacia archivo existente no se modifica
            if hasattr(os, "O_NOFOLLOW"):
                objetivo_sym = Path(tmp) / "no_tocar.jsonl"
                objetivo_sym.write_text("intacto\n", encoding="utf-8")
                enlace_sym = Path(tmp) / "symlink_metrics.jsonl"
                enlace_sym.symlink_to(objetivo_sym)
                self.assertFalse(
                    registrar_metrica_llm(
                        proveedor="gemini", perfil="fast", modelo="m", latencia_ms=1.0, ruta=enlace_sym
                    )
                )
                self.assertEqual(objetivo_sym.read_text(encoding="utf-8"), "intacto\n")


if __name__ == "__main__":
    unittest.main()
