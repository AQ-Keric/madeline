"""Pruebas unitarias y de integración aisladas para GeminiProvider (Stage 5 — U-5.1).

Todas las pruebas se ejecutan sin red real, sin leer `.env` y sin llamadas
a APIs externas, utilizando `httpx.MockTransport` y mocks en fronteras.

Cubre:
1. Validación diferida (A-04): import y construcción sin GEMINI_API_KEY; error
   recién al ejecutar llamadas; validación previa de inputs de visión y modelo.
2. Perfiles FAST / AGENT / VISION, defaults, lectura de env vars,
   `generar_con_perfil` (sin mutar LLMRequest) y rechazo de configs inválidas.
3. Seguridad: header exclusivo `x-goog-api-key`, query string vacía, `__repr__`
   sin secreto y sanitización `[REDACTED]` en errores HTTP/transporte.
4. Generación de texto, `systemInstruction` multi-mensaje, `thinkingConfig`,
   omisión con `"none"`, filtrado de partes `thought=True` y mapeo de `finishReason`.
5. Visión nativa (`inlineData`, PNG/JPG/JPEG, limpieza `<think>` y markdown,
   rechazo de entradas inválidas).
6. Tool calling estructurado: `functionDeclarations`, sanitización recursiva
   de JSON Schema, `tool_choice`, múltiples `functionCall`, historial multi-turno
   con `TOOL`, fusión de turnos consecutivos y `MALFORMED_FUNCTION_CALL`.
7. Mapeo exhaustivo de errores HTTP/transporte/JSON/blockReason.
8. Integración con fábrica, `madeline_server.py` y `MadelineRuntime`: default
   `"groq"`, `gemini` sin `GROQ_API_KEY`, STT en Groq, cero fallback automático,
   invalidación de `_proveedores_compatibles`, `aclose()` en lifespan y mensajes
   de cuota diferenciados en `procesar_mensaje` y `analizar_pantalla`.
"""

from __future__ import annotations

import aislamiento_escritorio  # noqa: F401
import entorno  # noqa: F401

import asyncio
import base64
import copy
import json
import os
import tempfile
import unittest
from unittest import mock

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

import madeline_server as ms
import memoria
from services.llm import (
    GeminiPerfil,
    GeminiProvider,
    GroqProvider,
    LLMConfigurationError,
    LLMConnectionError,
    LLMMalformedResponseError,
    LLMMessage,
    LLMProvider,
    LLMProviderError,
    LLMRateLimitError,
    LLMRequest,
    LLMResponse,
    LLMRole,
    LLMTimeoutError,
    LLMToolCall,
    LLMToolCallRejectionError,
    LLMToolChoice,
    LLMToolDefinition,
    LLMValidationError,
    crear_proveedor_llm,
)
from services.llm.factory import DEFAULT_LLM_PROVIDER, resolver_nombre_proveedor
from services.llm.providers.gemini import (
    DEFAULT_GEMINI_BASE_URL,
    DEFAULT_GEMINI_MAX_OUTPUT_TOKENS,
    DEFAULT_GEMINI_MODEL_AGENT,
    DEFAULT_GEMINI_MODEL_FAST,
    DEFAULT_GEMINI_MODEL_VISION,
    DEFAULT_GEMINI_TIMEOUT,
    _sanitizar_schema_gemini,
    _sanitizar_texto,
)
from services.stt import GroqSTTProvider


def _respuesta_texto_gemini(
    texto: str,
    *,
    finish_reason: str = "STOP",
    model_version: str = "gemini-3.5-flash-lite",
    extra_parts: list[dict] | None = None,
) -> dict:
    parts = list(extra_parts) if extra_parts else []
    parts.append({"text": texto})
    return {
        "candidates": [
            {
                "content": {"role": "model", "parts": parts},
                "finishReason": finish_reason,
            }
        ],
        "modelVersion": model_version,
    }


def _crear_mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class TestGeminiValidacionDiferidaYConfig(unittest.TestCase):
    """Bloques 1 y 2: validación diferida (A-04), perfiles y validaciones de config."""

    def test_import_y_construccion_sin_api_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            prov = GeminiProvider()
            self.assertIsInstance(prov, LLMProvider)
            self.assertEqual(prov.nombre, "gemini")
            self.assertEqual(prov.perfil, GeminiPerfil.FAST)
            self.assertEqual(prov.default_model, DEFAULT_GEMINI_MODEL_FAST)
            self.assertEqual(prov.model_fast, DEFAULT_GEMINI_MODEL_FAST)
            self.assertEqual(prov.model_agent, DEFAULT_GEMINI_MODEL_AGENT)
            self.assertEqual(prov.default_vision_model, DEFAULT_GEMINI_MODEL_VISION)
            self.assertEqual(prov.max_output_tokens, DEFAULT_GEMINI_MAX_OUTPUT_TOKENS)
            self.assertEqual(prov.timeout, DEFAULT_GEMINI_TIMEOUT)
            self.assertEqual(prov.base_url, DEFAULT_GEMINI_BASE_URL)
            self.assertIsNone(prov.thinking_level)

    def test_falla_recien_al_llamar_sin_api_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            prov = GeminiProvider()
            req = LLMRequest(mensajes=[LLMMessage.user("Hola")])
            with self.assertRaises(LLMConfigurationError) as ctx:
                asyncio.run(prov.generar_respuesta(req))
            self.assertEqual(ctx.exception.provider, "gemini")

            with self.assertRaises(LLMConfigurationError) as ctx_v:
                asyncio.run(prov.analizar_vision(b"\x89PNG\r\n", "png", "¿Qué ves?"))
            self.assertEqual(ctx_v.exception.provider, "gemini")

    def test_validacion_vision_y_modelo_antes_de_exigir_clave(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            prov = GeminiProvider()
            with self.assertRaises(LLMValidationError):
                asyncio.run(prov.analizar_vision(b"bytes", "gif", "¿Qué ves?"))
            with self.assertRaises(LLMValidationError):
                asyncio.run(prov.analizar_vision(b"", "png", "¿Qué ves?"))
            with self.assertRaises(LLMValidationError):
                asyncio.run(prov.analizar_vision(b"bytes", "png", "   "))
            with self.assertRaises(LLMValidationError):
                asyncio.run(prov.analizar_vision(b"bytes", "png", "ok", model="../evil"))
            with self.assertRaises(LLMValidationError):
                asyncio.run(prov.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("hi")], model="foo?key=abc")))

    def test_lectura_env_vars_y_perfiles(self):
        env = {
            "GEMINI_MODEL_FAST": "models/gemini-fast-custom",
            "GEMINI_MODEL_AGENT": "gemini-agent-custom",
            "GEMINI_MODEL_VISION": "gemini-vision-custom",
            "GEMINI_MAX_OUTPUT_TOKENS": "512",
            "GEMINI_THINKING_LEVEL": "HIGH",
            "GEMINI_TIMEOUT": "30.5",
            "GEMINI_BASE_URL": "https://example.googleapis.com/v1beta/",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            prov = GeminiProvider(perfil="agent")
            self.assertEqual(prov.perfil, GeminiPerfil.AGENT)
            self.assertEqual(prov.model_fast, "gemini-fast-custom")
            self.assertEqual(prov.model_agent, "gemini-agent-custom")
            self.assertEqual(prov.default_vision_model, "gemini-vision-custom")
            self.assertEqual(prov.default_model, "gemini-agent-custom")
            self.assertEqual(prov.max_output_tokens, 512)
            self.assertEqual(prov.thinking_level, "high")
            self.assertEqual(prov.timeout, 30.5)
            self.assertEqual(prov.base_url, "https://example.googleapis.com/v1beta")

    def test_rechazo_configuraciones_invalidas(self):
        casos = [
            {"max_output_tokens": 0},
            {"max_output_tokens": -5},
            {"max_output_tokens": 65537},
            {"max_output_tokens": True},
            {"max_output_tokens": "abc"},
            {"thinking_level": "ultra"},
            {"thinking_level": ""},
            {"perfil": "vision"},
            {"perfil": "desconocido"},
            {"timeout": 0},
            {"timeout": -1.0},
            {"timeout": float("inf")},
            {"timeout": True},
            {"base_url": "ftp://example.com/v1"},
            {"base_url": "http://remote.example.com/v1beta"},
            {"base_url": "https://example.com/v1?key=secret"},
            {"base_url": "https://example.com/v1#frag"},
            {"base_url": "https://example.com/v1\\evil"},
            {"base_url": "https://example.com/v1;params=1"},
            {"base_url": "https://example.com/v1\nheader"},
            {"base_url": "https://example.com/v1 beta"},
            {"base_url": "https://user:pass@example.com/v1"},
            {"model_fast": "../etc/passwd"},
            {"model_agent": "gemini?key=123"},
            {"default_vision_model": "modelo con espacio"},
            {"default_model": "a/b"},
        ]
        for kwargs in casos:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(LLMConfigurationError):
                    GeminiProvider(usar_entorno=False, **kwargs)

        # Loopback HTTP explícito permitido
        prov_local = GeminiProvider(base_url="http://127.0.0.1:8080/v1beta/", usar_entorno=False)
        self.assertEqual(prov_local.base_url, "http://127.0.0.1:8080/v1beta")

    def test_generar_con_perfil_no_muta_solicitud(self):
        urls: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            urls.append(str(request.url))
            return httpx.Response(200, json=_respuesta_texto_gemini("Listo"))

        async def _run():
            async with _crear_mock_client(handler) as client:
                prov = GeminiProvider(api_key="test-key-1234", usar_entorno=False, http_client=client)
                req = LLMRequest(mensajes=[LLMMessage.user("Hola")])
                await prov.generar_con_perfil(req, GeminiPerfil.AGENT)
                self.assertIsNone(req.model)
                await prov.generar_con_perfil(req, GeminiPerfil.VISION)
                self.assertIsNone(req.model)
                await prov.generar_con_perfil(req, "fast")
                self.assertIsNone(req.model)

        asyncio.run(_run())
        self.assertTrue(urls[0].endswith(f"/models/{DEFAULT_GEMINI_MODEL_AGENT}:generateContent"))
        self.assertTrue(urls[1].endswith(f"/models/{DEFAULT_GEMINI_MODEL_VISION}:generateContent"))
        self.assertTrue(urls[2].endswith(f"/models/{DEFAULT_GEMINI_MODEL_FAST}:generateContent"))


class TestGeminiSeguridad(unittest.TestCase):
    """Bloque 3: cabecera exclusiva, query vacía, repr y sanitización [REDACTED]."""

    def test_header_exclusivo_query_vacia_y_repr_seguro(self):
        clave = "AIzaSySecretTestKey1234567890"
        capturadas: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            capturadas.append(request)
            return httpx.Response(200, json=_respuesta_texto_gemini("Hola Keric"))

        async def _run():
            async with _crear_mock_client(handler) as client:
                prov = GeminiProvider(api_key=clave, usar_entorno=False, http_client=client)
                self.assertNotIn(clave, repr(prov))
                self.assertNotIn("AIza", repr(prov))
                resp = await prov.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("Hola")]))
                self.assertEqual(resp.texto, "Hola Keric")
                self.assertNotIn(clave, client.headers.get("x-goog-api-key", ""))

        asyncio.run(_run())
        self.assertEqual(len(capturadas), 1)
        req = capturadas[0]
        self.assertEqual(req.headers.get("x-goog-api-key"), clave)
        self.assertEqual(req.url.query, b"")

    def test_sanitizacion_en_errores_http_y_transporte(self):
        clave = "AIzaSyLeakySecretValue987654321"
        codigos_y_excs = [
            (401, LLMConfigurationError),
            (403, LLMConfigurationError),
            (429, LLMRateLimitError),
            (500, LLMProviderError),
        ]
        for status, exc_cls in codigos_y_excs:
            with self.subTest(status=status):
                async def handler(_req: httpx.Request, st=status) -> httpx.Response:
                    return httpx.Response(
                        st,
                        json={
                            "error": {
                                "message": (
                                    f"Fallo con {clave} y x-goog-api-key: {clave} "
                                    f"y ?key={clave} y otra=AIzaAnotherKey9999999999"
                                )
                            }
                        },
                    )

                async def _run():
                    async with _crear_mock_client(handler) as client:
                        prov = GeminiProvider(api_key=clave, usar_entorno=False, http_client=client)
                        with self.assertRaises(exc_cls) as ctx:
                            await prov.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("test")]))
                        msg = str(ctx.exception)
                        self.assertNotIn(clave, msg)
                        self.assertNotIn("AIzaAnotherKey9999999999", msg)
                        self.assertIn("[REDACTED]", msg)

                asyncio.run(_run())

        for transporte_exc, esperada in (
            (httpx.ReadTimeout(f"timeout {clave}"), LLMTimeoutError),
            (httpx.ConnectError(f"conn fail ?key={clave}"), LLMConnectionError),
        ):
            with self.subTest(exc=type(transporte_exc).__name__):
                async def handler_exc(_req: httpx.Request, e=transporte_exc):
                    raise e

                async def _run_exc():
                    async with _crear_mock_client(handler_exc) as client:
                        prov = GeminiProvider(api_key=clave, usar_entorno=False, http_client=client)
                        with self.assertRaises(esperada) as ctx:
                            await prov.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("test")]))
                        msg = str(ctx.exception)
                        self.assertNotIn(clave, msg)
                        self.assertIn("[REDACTED]", msg)

                asyncio.run(_run_exc())

    def test_sanitizar_texto_variantes_codificadas_y_json(self):
        clave = "secret/key+with=chars"
        from urllib.parse import quote, quote_plus
        muestras = [
            f'{{"x-goog-api-key": "{clave}"}}',
            f"{{'api_key': '{clave}'}}",
            f"https://example.com/path%3Fkey%3D{quote(clave, safe='')}",
            f"https://example.com/path?a=1%26key%3D{quote_plus(clave)}",
            f"https://usuario:clave_oculta@example.com/v1beta",
            f"error literal {quote(clave, safe='')} y {quote_plus(clave)}",
        ]
        for texto in muestras:
            with self.subTest(texto=texto):
                limpio = _sanitizar_texto(texto, clave)
                self.assertNotIn(clave, limpio)
                self.assertNotIn(quote(clave, safe=""), limpio)
                self.assertNotIn("clave_oculta", limpio)
                self.assertIn("[REDACTED]", limpio)

    def test_aclose_propio_recreacion_inyectado_e_idempotencia(self):
        async def _run():
            # Cliente propio: cierra, es idempotente y se recrea en uso posterior
            prov = GeminiProvider(api_key="k", usar_entorno=False)
            c1 = prov._get_client()
            self.assertFalse(c1.is_closed)
            await prov.aclose()
            self.assertTrue(c1.is_closed)
            await prov.aclose()
            c2 = prov._get_client()
            self.assertIsNot(c1, c2)
            self.assertFalse(c2.is_closed)
            await prov.aclose()
            self.assertTrue(c2.is_closed)

            # Cliente inyectado: permanece abierto tras aclose()
            async with _crear_mock_client(lambda _r: httpx.Response(200, json=_respuesta_texto_gemini("ok"))) as ext:
                prov_ext = GeminiProvider(api_key="k", usar_entorno=False, http_client=ext)
                await prov_ext.aclose()
                self.assertFalse(ext.is_closed)

        asyncio.run(_run())


class TestGeminiTextoYThinking(unittest.TestCase):
    """Bloque 4: texto, systemInstruction multi-mensaje, thinkingConfig y thought=True."""

    def test_system_multi_mensaje_thinking_y_filtrado_thought(self):
        payloads: list[dict] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            payloads.append(json.loads(request.content.decode("utf-8")))
            data = _respuesta_texto_gemini(
                "Hola Keric, todo en orden.",
                finish_reason="MAX_TOKENS",
                model_version="gemini-3.5-flash-lite-001",
                extra_parts=[{"text": "razonamiento interno secreto", "thought": True}],
            )
            return httpx.Response(200, json=data)

        async def _run():
            async with _crear_mock_client(handler) as client:
                prov = GeminiProvider(api_key="key-test", usar_entorno=False, http_client=client)
                req = LLMRequest(
                    mensajes=[
                        LLMMessage.system("Regla 1"),
                        LLMMessage.system("Regla 2"),
                        LLMMessage.user("¿Cómo estás?"),
                    ],
                    temperature=0.4,
                    max_tokens=200,
                    reasoning_effort="low",
                )
                resp = await prov.generar_respuesta(req)
                self.assertEqual(resp.texto, "Hola Keric, todo en orden.")
                self.assertNotIn("secreto", resp.texto or "")
                self.assertEqual(resp.finish_reason, "length")
                self.assertEqual(resp.modelo, "gemini-3.5-flash-lite-001")
                self.assertEqual(resp.proveedor, "gemini")

        asyncio.run(_run())
        p = payloads[0]
        self.assertEqual(
            p["systemInstruction"],
            {"parts": [{"text": "Regla 1"}, {"text": "Regla 2"}]},
        )
        self.assertEqual(p["generationConfig"]["maxOutputTokens"], 200)
        self.assertEqual(p["generationConfig"]["temperature"], 0.4)
        self.assertEqual(p["generationConfig"]["thinkingConfig"], {"thinkingLevel": "LOW"})

    def test_thinking_none_omite_thinking_config(self):
        payloads: list[dict] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json=_respuesta_texto_gemini("Ok"))

        async def _run():
            async with _crear_mock_client(handler) as client:
                prov = GeminiProvider(
                    api_key="key-test",
                    thinking_level="none",
                    usar_entorno=False,
                    http_client=client,
                )
                req = LLMRequest(
                    mensajes=[LLMMessage.user("Hola")],
                    reasoning_effort="high",
                )
                resp = await prov.generar_respuesta(req)
                self.assertEqual(resp.finish_reason, "stop")

        asyncio.run(_run())
        self.assertNotIn("thinkingConfig", payloads[0]["generationConfig"])

    def test_reasoning_effort_none_omite_thinking_config(self):
        payloads: list[dict] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json=_respuesta_texto_gemini("Ok"))

        async def _run():
            async with _crear_mock_client(handler) as client:
                prov = GeminiProvider(api_key="key-test", usar_entorno=False, http_client=client)
                req = LLMRequest(mensajes=[LLMMessage.user("Hola")], reasoning_effort="none")
                await prov.generar_respuesta(req)

        asyncio.run(_run())
        self.assertNotIn("thinkingConfig", payloads[0]["generationConfig"])


class TestGeminiVision(unittest.TestCase):
    """Bloque 5: visión nativa con inlineData y limpieza de respuesta."""

    def test_vision_inline_data_y_limpieza(self):
        payloads: list[dict] = []
        imagen = b"\x89PNG\r\n\x1a\nfalso"

        async def handler(request: httpx.Request) -> httpx.Response:
            payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json=_respuesta_texto_gemini(
                    "<think>analizando...</think>Veo una **terminal** abierta.",
                    extra_parts=[{"text": "oculto", "thought": True}],
                ),
            )

        async def _run():
            async with _crear_mock_client(handler) as client:
                prov = GeminiProvider(
                    api_key="key-vision",
                    max_output_tokens=1000,
                    usar_entorno=False,
                    http_client=client,
                )
                texto = await prov.analizar_vision(imagen, "jpg", "¿Qué ves en pantalla?")
                self.assertEqual(texto, "Veo una terminal abierta.")

        asyncio.run(_run())
        p = payloads[0]
        parts = p["contents"][0]["parts"]
        self.assertEqual(parts[1]["inlineData"]["mimeType"], "image/jpeg")
        self.assertEqual(parts[1]["inlineData"]["data"], base64.b64encode(imagen).decode("utf-8"))
        self.assertEqual(p["generationConfig"]["maxOutputTokens"], 300)
        self.assertNotIn("thinkingConfig", p["generationConfig"])

    def test_vision_finish_reason_bloqueado_lanza_error(self):
        async def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"candidates": [{"finishReason": "SAFETY", "content": {"parts": []}}]},
            )

        async def _run():
            async with _crear_mock_client(handler) as client:
                prov = GeminiProvider(api_key="k", usar_entorno=False, http_client=client)
                with self.assertRaises(LLMProviderError) as ctx:
                    await prov.analizar_vision(b"\x89PNG\r\n", "png", "¿Qué ves?")
                self.assertIn("SAFETY", str(ctx.exception))

        asyncio.run(_run())


class TestGeminiToolCalling(unittest.TestCase):
    """Bloque 6: tool calling estructurado, sanitización de schemas y multi-turno."""

    def test_schema_sanitizacion_tool_choice_y_multiples_function_calls(self):
        payloads: list[dict] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {"functionCall": {"id": "id_explicito", "name": "abrir_app", "args": {"app": "steam"}}},
                                    {"functionCall": {"name": "estado_sistema"}},
                                ],
                            },
                            "finishReason": "STOP",
                        }
                    ],
                    "modelVersion": "gemini-helium",
                },
            )

        tools = [
            LLMToolDefinition(
                nombre="abrir_app",
                descripcion="Abre una aplicación",
                parametros={
                    "$schema": "http://json-schema.org/draft-07/schema#",
                    "$id": "abrir_app",
                    "title": "AbrirApp",
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "app": {
                            "type": ["string", "null"],
                            "default": "zen",
                            "examples": ["steam"],
                        }
                    },
                    "required": ["app"],
                },
            ),
            LLMToolDefinition(
                nombre="estado_sistema",
                descripcion="Obtiene el estado",
                parametros={},
            ),
        ]

        async def _run():
            async with _crear_mock_client(handler) as client:
                prov = GeminiProvider(api_key="k", usar_entorno=False, http_client=client)
                for choice, esperado in (
                    (LLMToolChoice.auto(), {"mode": "AUTO"}),
                    (LLMToolChoice.none(), {"mode": "NONE"}),
                    (LLMToolChoice.required(), {"mode": "ANY"}),
                    (LLMToolChoice.specific("abrir_app"), {"mode": "ANY", "allowedFunctionNames": ["abrir_app"]}),
                ):
                    req = LLMRequest(
                        mensajes=[LLMMessage.user("Haz algo")],
                        tools=tools,
                        tool_choice=choice,
                    )
                    resp = await prov.generar_respuesta(req)
                    self.assertEqual(len(resp.tool_calls), 2)
                    self.assertEqual(resp.tool_calls[0].id, "id_explicito")
                    self.assertEqual(resp.tool_calls[0].argumentos, {"app": "steam"})
                    self.assertTrue(resp.tool_calls[1].id.startswith("gemini_call_"))
                    self.assertNotEqual(resp.tool_calls[1].id, resp.tool_calls[0].id)
                    self.assertEqual(resp.tool_calls[1].argumentos, {})
                    self.assertEqual(payloads[-1]["toolConfig"]["functionCallingConfig"], esperado)

        asyncio.run(_run())
        decls = payloads[0]["tools"][0]["functionDeclarations"]
        self.assertNotIn("$schema", decls[0]["parameters"])
        self.assertNotIn("$id", decls[0]["parameters"])
        self.assertNotIn("title", decls[0]["parameters"])
        self.assertNotIn("additionalProperties", decls[0]["parameters"])
        prop_app = decls[0]["parameters"]["properties"]["app"]
        self.assertEqual(prop_app["type"], "string")
        self.assertTrue(prop_app["nullable"])
        self.assertNotIn("default", prop_app)
        self.assertNotIn("examples", prop_app)
        self.assertNotIn("parameters", decls[1])

    def test_historial_multiturno_tool_y_fusion_turnos_user(self):
        payloads: list[dict] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json=_respuesta_texto_gemini("Listo, completado."))

        mensajes = [
            LLMMessage.user("Primero"),
            LLMMessage.user("Segundo"),
            LLMMessage.assistant(
                contenido="Voy a verificar.",
                tool_calls=[
                    LLMToolCall(id="tc_1", nombre="leer_hora", argumentos={}),
                    LLMToolCall(id="tc_2", nombre="leer_clima", argumentos={"dia": "hoy"}),
                ],
            ),
            LLMMessage.tool_result("tc_1", json.dumps({"hora": "14:00"})),
            LLMMessage.tool_result("tc_2", "Despejado 22C", nombre="leer_clima"),
        ]

        async def _run():
            async with _crear_mock_client(handler) as client:
                prov = GeminiProvider(api_key="k", usar_entorno=False, http_client=client)
                resp = await prov.generar_respuesta(LLMRequest(mensajes=mensajes))
                self.assertEqual(resp.texto, "Listo, completado.")

        asyncio.run(_run())
        contents = payloads[0]["contents"]
        self.assertEqual(len(contents), 3)
        self.assertEqual(contents[0]["role"], "user")
        self.assertEqual(contents[0]["parts"], [{"text": "Primero"}, {"text": "Segundo"}])
        self.assertEqual(contents[1]["role"], "model")
        self.assertEqual(contents[2]["role"], "user")
        self.assertEqual(
            contents[2]["parts"],
            [
                {"functionResponse": {"name": "leer_hora", "response": {"hora": "14:00"}}},
                {"functionResponse": {"name": "leer_clima", "response": {"result": "Despejado 22C"}}},
            ],
        )

    def test_args_no_dict_y_malformed_function_call(self):
        async def handler_args_mal(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [{"functionCall": {"name": "fn", "args": "no-dict"}}],
                            },
                            "finishReason": "STOP",
                        }
                    ]
                },
            )

        async def handler_malformed(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"candidates": [{"finishReason": "MALFORMED_FUNCTION_CALL"}]},
            )

        async def handler_malformed_texto_vacio(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": ""}]},
                            "finishReason": "MALFORMED_FUNCTION_CALL",
                        }
                    ]
                },
            )

        async def handler_malformed_texto_parcial(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": "parcial"}]},
                            "finishReason": "MALFORMED_FUNCTION_CALL",
                        }
                    ]
                },
            )

        async def _run():
            async with _crear_mock_client(handler_args_mal) as c1:
                prov1 = GeminiProvider(api_key="k", usar_entorno=False, http_client=c1)
                with self.assertRaises(LLMMalformedResponseError):
                    await prov1.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("hi")]))

            for h in (handler_malformed, handler_malformed_texto_vacio, handler_malformed_texto_parcial):
                async with _crear_mock_client(h) as c2:
                    prov2 = GeminiProvider(api_key="k", usar_entorno=False, http_client=c2)
                    with self.assertRaises(LLMToolCallRejectionError):
                        await prov2.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("hi")]))

        asyncio.run(_run())

    def test_colision_tc_id_sintetico_y_monotonia(self):
        async def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {"functionCall": {"id": "gemini_call_1", "name": "a", "args": {}}},
                                    {"functionCall": {"name": "b", "args": {}}},
                                ],
                            },
                            "finishReason": "STOP",
                        }
                    ]
                },
            )

        async def handler_sin_ids(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [{"functionCall": {"name": "c", "args": {}}}],
                            },
                            "finishReason": "STOP",
                        }
                    ]
                },
            )

        async def _run():
            async with _crear_mock_client(handler) as c1:
                prov = GeminiProvider(api_key="k", usar_entorno=False, http_client=c1)
                r1 = await prov.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("1")]))
                self.assertEqual(r1.tool_calls[0].id, "gemini_call_1")
                self.assertNotEqual(r1.tool_calls[1].id, "gemini_call_1")

            async with _crear_mock_client(handler_sin_ids) as c2:
                prov._external_client = c2
                r2 = await prov.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("2")]))
                self.assertNotEqual(r2.tool_calls[0].id, r1.tool_calls[1].id)

        asyncio.run(_run())

    def test_sanitizar_schema_no_muta_y_union_types(self):
        original = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "properties": {
                "a": {"type": ["string", "integer"]},
                "b": {"type": ["string", "integer", "null"]},
                "c": {"type": "null"},
            },
        }
        snapshot = copy.deepcopy(original)
        san = _sanitizar_schema_gemini(original)
        self.assertEqual(original, snapshot)
        self.assertEqual(san["properties"]["a"], {"anyOf": [{"type": "string"}, {"type": "integer"}]})
        self.assertEqual(
            san["properties"]["b"],
            {"nullable": True, "anyOf": [{"type": "string"}, {"type": "integer"}]},
        )
        self.assertEqual(san["properties"]["c"], {"nullable": True})


class TestGeminiMapeoErrores(unittest.TestCase):
    """Bloque 7: mapeo completo de errores HTTP, JSON y promptFeedback."""

    def test_mapeo_codigos_y_payloads_error(self):
        casos = [
            (400, {"error": {"status": "INVALID_ARGUMENT", "message": "API key not valid.", "details": [{"reason": "API_KEY_INVALID"}]}}, LLMConfigurationError),
            (400, {"error": {"message": "Invalid function declaration schema"}}, LLMToolCallRejectionError),
            (400, {"error": {"message": "MALFORMED_FUNCTION_CALL"}}, LLMToolCallRejectionError),
            (400, {"error": {"message": "Bad prompt payload"}}, LLMProviderError),
            (400, {"error": {"message": "Invalid toolbar configuration"}}, LLMProviderError),
            (400, {"error": {"message": "Unsupported toolkit version"}}, LLMProviderError),
            (400, {"error": {"message": "Bad devtools parameter"}}, LLMProviderError),
            (403, {"error": {"message": "Permission denied"}}, LLMConfigurationError),
            (429, {"error": {"message": "Quota exceeded"}}, LLMRateLimitError),
            (408, {"error": {"message": "Request timeout"}}, LLMTimeoutError),
            (504, {"error": {"message": "Deadline exceeded"}}, LLMTimeoutError),
            (500, {"error": {"message": "Internal error"}}, LLMProviderError),
        ]
        for status, body, esperada in casos:
            with self.subTest(status=status, body=body):
                async def handler(_req: httpx.Request, st=status, b=body) -> httpx.Response:
                    return httpx.Response(st, json=b)

                async def _run():
                    async with _crear_mock_client(handler) as client:
                        prov = GeminiProvider(api_key="k", usar_entorno=False, http_client=client)
                        with self.assertRaises(esperada):
                            await prov.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("hi")]))

                asyncio.run(_run())

    def test_json_corrupto_block_reason_y_cause_none(self):
        clave = "AIzaSyCauseLeakCheck1234567890"

        async def handler_json_invalido(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"{no-es-json")

        async def handler_timeout(_req: httpx.Request):
            raise httpx.ReadTimeout(f"timeout {clave}")

        async def handler_bloqueado(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})

        async def _run():
            async with _crear_mock_client(handler_json_invalido) as c1:
                prov1 = GeminiProvider(api_key=clave, usar_entorno=False, http_client=c1)
                with self.assertRaises(LLMMalformedResponseError) as ctx_json:
                    await prov1.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("hi")]))
                self.assertIsNone(ctx_json.exception.__cause__)

            async with _crear_mock_client(handler_timeout) as c_t:
                prov_t = GeminiProvider(api_key=clave, usar_entorno=False, http_client=c_t)
                with self.assertRaises(LLMTimeoutError) as ctx_t:
                    await prov_t.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("hi")]))
                self.assertIsNone(ctx_t.exception.__cause__)
                self.assertNotIn(clave, str(ctx_t.exception))

            async with _crear_mock_client(handler_bloqueado) as c2:
                prov2 = GeminiProvider(api_key=clave, usar_entorno=False, http_client=c2)
                with self.assertRaises(LLMProviderError) as ctx:
                    await prov2.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("hi")]))
                self.assertIn("SAFETY", str(ctx.exception))

        asyncio.run(_run())


class TestGeminiIntegracionServidor(unittest.TestCase):
    """Bloque 8: fábrica, madeline_server.py, MadelineRuntime, lifespan y sin fallback."""

    def setUp(self):
        self._prev_llm_inyectado = ms._llm_inyectado
        self._prev_stt_inyectado = ms._stt_inyectado
        self._prev_compat = ms._proveedores_compatibles
        ms._llm_inyectado = None
        ms._stt_inyectado = None
        ms._proveedores_compatibles = None
        ms.gestor_estado_conversacional.reiniciar_todo()
        entorno.vaciar_memoria()
        self.addCleanup(self._limpiar)

    def _limpiar(self):
        ms._llm_inyectado = self._prev_llm_inyectado
        ms._stt_inyectado = self._prev_stt_inyectado
        if ms._proveedores_compatibles is not None:
            cliente = ms._proveedores_compatibles.cliente_groq
            if cliente is not None and not cliente.is_closed():
                prestamos = cliente._prestamos_madeline
                if prestamos.sellar_transferencia(necesaria=False):
                    prestamos.descartar()
        ms._proveedores_compatibles = self._prev_compat
        ms.gestor_estado_conversacional.reiniciar_todo()
        with memoria._lock_admision:
            if memoria.runtime_actual() is None and memoria._activas_previas == 0:
                memoria._permitir_admision_previa = True
        entorno.vaciar_memoria()

    def test_fabrica_default_groq_y_gemini_sin_fallback(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(DEFAULT_LLM_PROVIDER, "groq")
            self.assertEqual(resolver_nombre_proveedor(), "groq")
            p_default = crear_proveedor_llm(groq_usar_entorno=False)
            self.assertIsInstance(p_default, GroqProvider)

            p_gemini = crear_proveedor_llm(
                "gemini",
                gemini_perfil="agent",
                gemini_max_output_tokens=400,
                gemini_thinking_level="low",
                gemini_usar_entorno=False,
            )
            self.assertIsInstance(p_gemini, GeminiProvider)
            self.assertEqual(p_gemini.perfil, GeminiPerfil.AGENT)
            self.assertEqual(p_gemini.max_output_tokens, 400)
            self.assertEqual(p_gemini.thinking_level, "low")

        with self.assertRaises(LLMConfigurationError) as ctx:
            resolver_nombre_proveedor("desconocido")
        self.assertIn("gemini", str(ctx.exception))

    def test_lifespan_gemini_sin_groq_api_key_y_aclose(self):
        cerrado = {"ok": False}
        orig_aclose = GeminiProvider.aclose

        async def _spy_aclose(self_prov):
            cerrado["ok"] = True
            await orig_aclose(self_prov)

        env = {"MADELINE_LLM_PROVIDER": "gemini", "GROQ_API_KEY": ""}
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
            GeminiProvider, "aclose", new=_spy_aclose
        ):
            with TestClient(ms.app):
                rt = ms._runtime_activo()
                self.assertIsNotNone(rt)
                self.assertIsInstance(rt.proveedores.conversacion, GeminiProvider)
                self.assertIs(rt.proveedores.vision, rt.proveedores.conversacion)
                self.assertIsInstance(rt.proveedores.stt, GroqSTTProvider)
                self.assertIsNone(rt.proveedores.cliente_groq)
                self.assertIn("Gemini", rt._cerrar_recursos)
        self.assertTrue(cerrado["ok"])

    def test_invalidacion_cache_proveedores_compatibles_al_cambiar_proveedor(self):
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": ""}, clear=False):
            p1 = ms._proveedores()
            self.assertEqual(p1.conversacion.nombre, "groq")

        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "gemini", "GROQ_API_KEY": ""}, clear=False):
            p2 = ms._proveedores()
            self.assertEqual(p2.conversacion.nombre, "gemini")
            self.assertIsInstance(p2.conversacion, GeminiProvider)
            self.assertIs(p2.vision, p2.conversacion)
            # Forzar creación de cliente propio y verificar cierre al volver a groq
            cliente_gemini = p2.conversacion._get_client()
            self.assertFalse(cliente_gemini.is_closed)

        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": ""}, clear=False):
            p3 = ms._proveedores()
            self.assertEqual(p3.conversacion.nombre, "groq")
            self.assertTrue(cliente_gemini.is_closed)

    def test_sin_fallback_y_mensaje_cuota_gemini_en_procesar_mensaje(self):
        gemini_fake = GeminiProvider(api_key="test-key", usar_entorno=False)
        ms._llm_inyectado = gemini_fake

        with mock.patch.object(
            gemini_fake,
            "generar_respuesta",
            new=mock.AsyncMock(side_effect=LLMRateLimitError("429 Gemini", provider="gemini")),
        ), mock.patch.object(
            ms,
            "procesar_salida_de_voz",
            new=mock.AsyncMock(return_value=None),
        ), mock.patch.object(
            GroqProvider,
            "generar_respuesta",
            new=mock.AsyncMock(side_effect=AssertionError("No debe hacer fallback a Groq")),
        ):
            resp = asyncio.run(
                ms.procesar_mensaje(ms.ChatRequest(message="Contame un dato curioso sobre Júpiter"), origen="pc")
            )
            self.assertEqual(resp.response, ms.MENSAJE_SIN_CUOTA_GEMINI)
            self.assertIn("Gemini", resp.response)

        # Error no-cuota propaga HTTP 500 sin fallback automático a Groq
        with mock.patch.object(
            gemini_fake,
            "generar_respuesta",
            new=mock.AsyncMock(side_effect=LLMProviderError("500 Gemini", provider="gemini")),
        ), mock.patch.object(
            GroqProvider,
            "generar_respuesta",
            new=mock.AsyncMock(side_effect=AssertionError("No debe hacer fallback a Groq")),
        ):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(
                    ms.procesar_mensaje(ms.ChatRequest(message="¿Por qué el cielo es azul?"), origen="pc")
                )
            self.assertEqual(ctx.exception.status_code, 500)

        # Groq 429 en procesar_mensaje conserva mensaje específico de Groq
        groq_fake = GroqProvider(usar_entorno=False)
        ms._llm_inyectado = groq_fake
        with mock.patch.object(
            groq_fake,
            "generar_respuesta",
            new=mock.AsyncMock(side_effect=LLMRateLimitError("429 Groq", provider="groq")),
        ), mock.patch.object(
            ms,
            "procesar_salida_de_voz",
            new=mock.AsyncMock(return_value=None),
        ):
            resp_groq_pm = asyncio.run(
                ms.procesar_mensaje(ms.ChatRequest(message="¿Cuántos planetas hay?"), origen="pc")
            )
            self.assertEqual(resp_groq_pm.response, ms.MENSAJE_SIN_CUOTA)

        # Ollama 429 en procesar_mensaje devuelve HTTP 429
        ollama_fake = mock.MagicMock()
        ollama_fake.nombre = "ollama"
        ollama_fake.generar_respuesta = mock.AsyncMock(
            side_effect=LLMRateLimitError("429 Ollama", provider="ollama")
        )
        ms._llm_inyectado = ollama_fake
        with self.assertRaises(HTTPException) as ctx_ollama:
            asyncio.run(
                ms.procesar_mensaje(ms.ChatRequest(message="¿Cuánto dura un día en Marte?"), origen="pc")
            )
        self.assertEqual(ctx_ollama.exception.status_code, 429)

        # Retrocompatibilidad de responder_sin_cuota por defecto (Groq)
        with mock.patch.object(ms, "procesar_salida_de_voz", new=mock.AsyncMock(return_value=None)):
            resp_groq = asyncio.run(ms.responder_sin_cuota("pc"))
            self.assertEqual(resp_groq.response, ms.MENSAJE_SIN_CUOTA)

    def test_analizar_pantalla_con_gemini_y_cuota_diferenciada(self):
        fd, ruta_tmp = tempfile.mkstemp(suffix=".png")
        os.write(fd, b"\x89PNG\r\n\x1a\ntest")
        os.close(fd)
        self.addCleanup(lambda: os.path.exists(ruta_tmp) and os.remove(ruta_tmp))

        env = {"MADELINE_LLM_PROVIDER": "gemini", "GROQ_API_KEY": ""}
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
            ms, "tomar_captura", return_value="CAPTURA_LISTA:cap_test"
        ), mock.patch.object(
            ms, "ruta_captura_disponible", return_value=ruta_tmp
        ):
            with TestClient(ms.app) as client:
                rt = ms._runtime_activo()
                with mock.patch.object(
                    rt.proveedores.vision,
                    "analizar_vision",
                    new=mock.AsyncMock(side_effect=LLMRateLimitError("429", provider="gemini")),
                ):
                    res = client.portal.call(ms.analizar_pantalla, "¿Qué ves?")
                    self.assertFalse(res.ok)
                    self.assertEqual(res.mensaje, ms.MENSAJE_SIN_CUOTA_GEMINI)
                    self.assertEqual(res.evidencia.get("tipo_error"), "rate_limit")

        # Recrear archivo temporal para verificar que Groq conserva su mensaje exacto
        fd2, ruta_tmp2 = tempfile.mkstemp(suffix=".png")
        os.write(fd2, b"\x89PNG\r\n\x1a\ntest2")
        os.close(fd2)
        self.addCleanup(lambda: os.path.exists(ruta_tmp2) and os.remove(ruta_tmp2))
        groq_fake = GroqProvider(usar_entorno=False)
        with mock.patch.object(
            ms, "tomar_captura", return_value="CAPTURA_LISTA:cap_test_groq"
        ), mock.patch.object(
            ms, "ruta_captura_disponible", return_value=ruta_tmp2
        ), mock.patch.object(
            ms, "obtener_vision_provider_async", new=mock.AsyncMock(return_value=groq_fake)
        ), mock.patch.object(
            groq_fake,
            "analizar_vision",
            new=mock.AsyncMock(side_effect=LLMRateLimitError("429", provider="groq")),
        ):
            res_groq = asyncio.run(ms.analizar_pantalla("¿Qué ves?"))
            self.assertFalse(res_groq.ok)
            self.assertEqual(res_groq.mensaje, ms.MENSAJE_SIN_CUOTA)
            self.assertEqual(res_groq.evidencia.get("tipo_error"), "rate_limit")


if __name__ == "__main__":
    unittest.main()
