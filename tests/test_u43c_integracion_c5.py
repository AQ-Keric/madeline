"""Suite de integración automatizada con mocks para C5 de U-4.3C.

AVISO EXPLÍCITO:
Estas pruebas ejercitan la integración entre C1, C2, C3, C4 y los contratos
HTTP/JSON de Android/Flutter dentro de ``TestClient(madeline_server.app)`` con
``lifespan`` real, utilizando **mocks** para proveedores remotos, transporte
HTTP de Ollama y ciclo de vida de ``systemd --user``.

NO sustituyen la validación E2E real con ``systemd --user`` + Ollama +
``nvidia-smi``. En estas pruebas con mocks se utiliza una unidad sintética
sin cgroup real de ``systemd --user``, por lo que ``server_manager.detener``
y ``revalidar_limpieza_tras_detencion`` se mockean aquí (la terminación real
por ``cgroup.kill``/``pidfd`` se verifica en ``test_runtime.py`` y en E2E real).
"""

import aislamiento_escritorio  # noqa: F401
import entorno  # noqa: F401

import asyncio
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import httpx
import numpy as np
from fastapi.testclient import TestClient

import agenda
import madeline_server as ms
import memoria
import recados
from services import hyprland, screen, system
from services.llm import (
    LLMConnectionError,
    LLMRateLimitError,
    LLMResponse,
    LLMTimeoutError,
    OllamaProvider,
)
from services.llm.providers.ollama_lifecycle import CommandResult  # noqa: F401
from services.resource_manager import ResourceManager

ES_E2E_REAL = False


class TestIntegracionU43CC5(unittest.TestCase):
    """Integración C1+C2+C3+C4 y contratos Android/Flutter con mocks (NO E2E real)."""

    ES_E2E_REAL = False

    def setUp(self):
        self._prev_acciones = dict(ms.acciones_locales_recientes)
        self._prev_llm_inyectado = ms._llm_inyectado
        self._prev_stt_inyectado = ms._stt_inyectado
        ms.acciones_locales_recientes.update({"pc": None, "telefono": None})
        ms.historial_chat.clear()
        ms.historiales_por_origen["pc"].clear()
        ms.historiales_por_origen["telefono"].clear()
        ms._llm_inyectado = None
        ms._stt_inyectado = None
        entorno.vaciar_memoria()
        self.addCleanup(self._limpiar_estado)

    def _limpiar_estado(self):
        hilo = memoria._hilo_segundo_plano
        if hilo is not None:
            hilo.join(timeout=2.0)
        ms.acciones_locales_recientes.clear()
        ms.acciones_locales_recientes.update(self._prev_acciones)
        ms.historial_chat.clear()
        ms.historiales_por_origen["pc"].clear()
        ms.historiales_por_origen["telefono"].clear()
        ms._llm_inyectado = self._prev_llm_inyectado
        ms._stt_inyectado = self._prev_stt_inyectado
        with memoria._lock_admision:
            if memoria.runtime_actual() is None and memoria._activas_previas == 0:
                memoria._permitir_admision_previa = True
        entorno.vaciar_memoria()

    def _cerrar_async_client(self, client: httpx.AsyncClient):
        if not client.is_closed:
            asyncio.run(client.aclose())

    def _borrar_si_existe(self, ruta: str):
        try:
            os.remove(ruta)
        except OSError:
            pass

    def _crear_async_client_ollama(self, captured_chat: list[dict], respuesta_texto: str = "Respuesta local."):
        async def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/api/chat":
                captured_chat.append(json.loads(request.content.decode("utf-8")))
                linea = json.dumps({
                    "model": "qwen2.5:3b",
                    "message": {"content": respuesta_texto},
                    "done": True,
                })
                return httpx.Response(200, content=(linea + "\n").encode("utf-8"))
            if path == "/api/ps":
                return httpx.Response(200, json={"models": [{"model": "qwen2.5:3b", "size_vram": 0}]})
            return httpx.Response(404)

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="http://127.0.0.1:11435",
        )
        self.addCleanup(self._cerrar_async_client, client)
        return client

    def test_contrato_android_flutter_y_factory_con_groq_predeterminado(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test"}), \
             mock.patch.object(ms, "crear_proveedor_llm", wraps=ms.crear_proveedor_llm) as spy_factory, \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value="/audios/resp.mp3")):
            os.environ.pop("MADELINE_LLM_PROVIDER", None)
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                runtime = ms.app.state.runtime
                self.assertEqual(ms.obtener_llm_provider().nombre, "groq")
                spy_factory.assert_called()
                respuesta_mock = LLMResponse(
                    texto="Un árbol binario tiene hasta dos hijos.",
                    finish_reason="stop",
                    modelo="test",
                    proveedor="groq",
                )
                with mock.patch.object(
                    runtime.proveedores.conversacion,
                    "generar_respuesta",
                    mock.AsyncMock(return_value=respuesta_mock),
                ):
                    resp = client.post(
                        "/comando_texto?origen=telefono",
                        json={"texto": "¿qué es un árbol binario?"},
                    )

            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(
                set(data.keys()),
                {"response", "audio_path", "audio_url", "image_path", "transcripcion"},
            )
            self.assertEqual(data["response"], "Un árbol binario tiene hasta dos hijos.")
            self.assertEqual(data["audio_path"], "/audios/resp.mp3")
            self.assertEqual(data["audio_url"], "/audios/resp.mp3")
            self.assertIsNone(data["transcripcion"])
            self.assertFalse(hasattr(ms.app.state, "runtime"))

    def test_sin_fallback_automatico_groq_a_ollama_en_errores_http(self):
        casos = (
            ("conexion", LLMConnectionError("sin red", provider="groq"), 500, None),
            ("timeout", LLMTimeoutError("timeout", provider="groq"), 504, None),
            ("rate_limit", LLMRateLimitError("429", provider="groq"), 200, ms.MENSAJE_SIN_CUOTA),
        )
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "test"}), \
             mock.patch.object(
                 OllamaProvider,
                 "__init__",
                 side_effect=AssertionError("No debe instanciarse OllamaProvider"),
             ), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                runtime = ms.app.state.runtime
                for indice, (nombre, error, status_esperado, texto_esperado) in enumerate(casos, start=1):
                    with self.subTest(caso=nombre), mock.patch.object(
                        runtime.proveedores.conversacion,
                        "generar_respuesta",
                        mock.AsyncMock(side_effect=error),
                    ):
                        resp = client.post(
                            "/comando_texto?origen=telefono",
                            json={"texto": f"pregunta de prueba {indice}"},
                        )
                        self.assertEqual(resp.status_code, status_esperado)
                        if texto_esperado is not None:
                            self.assertIn(texto_esperado, resp.json()["response"])

    def test_contrato_android_flutter_con_ollama_explicito_mantiene_stt_y_vision_en_groq(self):
        captured_chat: list[dict] = []
        async_client = self._crear_async_client_ollama(captured_chat, respuesta_texto="Es una función que se llama a sí misma.")
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp.write(b"\x89PNG\r\n\x1a\n")
            ruta_png = tmp.name
        self.addCleanup(self._borrar_si_existe, ruta_png)

        def marcar_gpu_ok(mgr):
            mgr._nvidia_telemetria_estado = "SIN_PROCESOS_GPU"
            return "SIN_PROCESOS_GPU"

        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "ollama", "GROQ_API_KEY": "test"}), \
             mock.patch.object(ms, "crear_proveedor_llm", wraps=ms.crear_proveedor_llm) as spy_factory, \
             mock.patch.object(
                 ResourceManager,
                 "evaluar_admision",
                 return_value=SimpleNamespace(admitida=True, motivo="OK"),
             ), \
             mock.patch.object(
                 ResourceManager,
                 "evaluar_continuidad",
                 return_value=SimpleNamespace(debe_cancelar=False, motivo="OK"),
             ), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value="/audios/ollama.mp3")), \
             mock.patch.object(ms, "interrumpir_voz_pc"):
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                runtime = ms.app.state.runtime
                conv = runtime.proveedores.conversacion
                mgr = conv.server_manager
                conv._external_client = async_client
                spy_factory.assert_called()
                self.assertEqual(conv.nombre, "ollama")
                self.assertEqual(runtime.proveedores.stt.nombre, "groq")
                self.assertEqual(runtime.proveedores.vision.nombre, "groq")

                # Unidad sintética sin cgroup real de systemd --user; se mockean
                # detener/revalidar aquí (cgroup.kill/pidfd se prueba en test_runtime.py).
                mgr.detener = mock.Mock(return_value=True)
                mgr.revalidar_limpieza_tras_detencion = mock.Mock(return_value=True)
                with mock.patch.object(mgr, "asegurar_servidor_activo"), \
                     mock.patch.object(mgr, "descubrir_runners", return_value={}), \
                     mock.patch.object(
                         mgr,
                         "verificar_nvidia_smi_sin_procesos",
                         side_effect=lambda: marcar_gpu_ok(mgr),
                     ):
                    # 1) Texto -> Ollama
                    resp_texto = client.post(
                        "/comando_texto?origen=telefono",
                        json={"texto": "¿qué es la recursión?"},
                    )
                    self.assertEqual(resp_texto.status_code, 200)
                    data_texto = resp_texto.json()
                    self.assertEqual(
                        set(data_texto.keys()),
                        {"response", "audio_path", "audio_url", "image_path", "transcripcion"},
                    )
                    self.assertEqual(len(captured_chat), 1)
                    self.assertEqual(captured_chat[0]["options"]["num_gpu"], 0)
                    self.assertEqual(captured_chat[0]["keep_alive"], conv.keep_alive)

                    # 2) Audio -> STT Groq + respuesta Ollama
                    with mock.patch.object(
                        runtime.proveedores.stt,
                        "transcribir",
                        mock.AsyncMock(return_value="¿qué es un grafo?"),
                    ):
                        resp_audio = client.post(
                            "/comando_audio?origen=telefono",
                            files={"audio": ("audio.wav", b"audio", "audio/wav")},
                        )
                    self.assertEqual(resp_audio.status_code, 200)
                    data_audio = resp_audio.json()
                    self.assertEqual(data_audio["transcripcion"], "¿qué es un grafo?")
                    self.assertEqual(len(captured_chat), 2)

                    # 3) Visión -> Groq (nunca OllamaProvider.analizar_vision)
                    with mock.patch.object(ms, "tomar_captura", return_value="CAPTURA_LISTA:cap_c5"), \
                         mock.patch.object(ms, "ruta_captura_disponible", return_value=ruta_png), \
                         mock.patch.object(
                             OllamaProvider,
                             "analizar_vision",
                             mock.AsyncMock(side_effect=AssertionError("No debe usar visión Ollama")),
                         ) as vision_ollama, \
                         mock.patch.object(
                             runtime.proveedores.vision,
                             "analizar_vision",
                             mock.AsyncMock(return_value="Veo tu escritorio"),
                         ) as vision_groq:
                        res_vision = client.portal.call(ms.analizar_pantalla, "¿Qué ves?")
                    vision_ollama.assert_not_awaited()
                    vision_groq.assert_awaited_once()
                    self.assertIn("Veo tu escritorio", str(res_vision))

        self.assertFalse(hasattr(ms.app.state, "runtime"))

    def test_endpoints_android_complementarios_compatibles_con_ollama(self):
        sensores_mock = {
            "ram_usada": 4000,
            "ram_total": 16000,
            "cpu_uso": 20.0,
            "cpu_temp": 55,
            "gpu_uso": "0%",
            "gpu_temp": "40",
        }
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "ollama", "GROQ_API_KEY": "test"}), \
             mock.patch.object(system, "leer_sensores", return_value=sensores_mock), \
             mock.patch.object(screen, "capturas_en_bandeja", return_value=[]), \
             mock.patch.object(hyprland, "leer_escritorios", return_value=([1, 2], 1)), \
             mock.patch.object(recados, "listar", return_value=[]), \
             mock.patch.object(agenda, "eventos_entre", return_value=[]):
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                r_sensores = client.get("/sensores")
                self.assertEqual(r_sensores.status_code, 200)
                self.assertEqual(
                    set(r_sensores.json().keys()),
                    {"ram_usada", "ram_total", "cpu_uso", "cpu_temp", "gpu_uso", "gpu_temp"},
                )

                r_bandeja = client.get("/bandeja")
                self.assertEqual(r_bandeja.status_code, 200)
                self.assertIn("capturas", r_bandeja.json())

                r_apps = client.get("/deck/apps")
                self.assertEqual(r_apps.status_code, 200)
                self.assertIn("apps", r_apps.json())

                r_estado = client.get("/deck/estado")
                self.assertEqual(r_estado.status_code, 200)
                self.assertEqual(
                    set(r_estado.json().keys()),
                    {"escritorios", "activo", "bluetooth", "avatar"},
                )

                r_recados = client.get("/recados")
                self.assertEqual(r_recados.status_code, 200)
                self.assertIn("recados", r_recados.json())

                r_agenda = client.get("/agenda?dias=7")
                self.assertEqual(r_agenda.status_code, 200)
                self.assertEqual(set(r_agenda.json().keys()), {"eventos", "error"})

    def test_integracion_c1_c2_c3_c4_ollama_embeddings_y_no_arranque(self):
        captured_embed: list[dict] = []
        captured_chat: list[dict] = []
        async_client = self._crear_async_client_ollama(captured_chat)

        def sync_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/embed":
                captured_embed.append(json.loads(request.content.decode("utf-8")))
                return httpx.Response(200, json={"embeddings": [[3.0, 4.0]]})
            if request.url.path == "/api/ps":
                return httpx.Response(200, json={"models": [{"model": memoria.MODELO_EMBED, "size_vram": 0}]})
            return httpx.Response(404)

        sync_client = httpx.Client(
            transport=httpx.MockTransport(sync_handler),
            base_url="http://127.0.0.1:11435",
        )
        self.addCleanup(sync_client.close)

        def embedding_en_db(texto: str):
            with memoria._operacion_memoria("lectura embedding c5"), memoria._lock:
                fila = memoria._db().execute(
                    "SELECT embedding FROM recuerdos WHERE texto = ?",
                    (texto,),
                ).fetchone()
            return None if fila is None else fila[0]

        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "ollama", "GROQ_API_KEY": "test"}), \
             mock.patch.object(memoria, "_embedding", side_effect=memoria._calcular_embedding_coordinado), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                runtime = ms.app.state.runtime
                conv = runtime.proveedores.conversacion
                mgr = conv.server_manager
                conv._external_client = async_client
                conv._sync_external_client = sync_client

                # Unidad sintética sin cgroup real de systemd --user; se mockean
                # detener/revalidar para completar la salida del lifespan en mocks.
                mgr.detener = mock.Mock(return_value=True)
                mgr.revalidar_limpieza_tras_detencion = mock.Mock(return_value=True)

                # Subcaso A: unidad inactiva -> no arranca Ollama, degrada a NULL y palabras clave.
                mgr._unit_name = None
                mgr._aislamiento_verificado = False
                with mock.patch.object(mgr, "asegurar_servidor_activo") as asegurar:
                    memoria.guardar("mi gata se llama Luna")
                    self.assertIsNone(embedding_en_db("mi gata se llama Luna"))
                    self.assertEqual(len(memoria.buscar("gata Luna")), 1)
                asegurar.assert_not_called()

                # Subcaso B: unidad verificada activa + perfil normal -> vector normalizado y CPU-only.
                mgr._unit_name = "madeline-ollama-11435-c5.service"
                mgr._aislamiento_verificado = True

                def marcar_gpu_ok():
                    mgr._nvidia_telemetria_estado = "SIN_PROCESOS_GPU"
                    return "SIN_PROCESOS_GPU"

                with mock.patch.object(mgr, "_verificar_unidad_y_aislamiento"), \
                     mock.patch.object(mgr, "descubrir_runners", return_value={}), \
                     mock.patch.object(mgr, "verificar_nvidia_smi_sin_procesos", side_effect=marcar_gpu_ok), \
                     mock.patch.object(
                         ResourceManager,
                         "evaluar_admision",
                         return_value=SimpleNamespace(admitida=True, motivo="OK"),
                     ):
                    memoria.guardar("mi café favorito es espresso")
                    blob = embedding_en_db("mi café favorito es espresso")
                    self.assertIsNotNone(blob)
                    vec = np.frombuffer(blob, dtype=np.float32)
                    self.assertAlmostEqual(float(np.linalg.norm(vec)), 1.0, places=5)
                    self.assertTrue(np.allclose(vec, np.array([0.6, 0.8], dtype=np.float32)))
                    self.assertEqual(len(captured_embed), 1)
                    self.assertEqual(captured_embed[-1]["options"]["num_gpu"], 0)
                    self.assertEqual(captured_embed[-1]["keep_alive"], conv.keep_alive)

                # Subcaso C: perfil JUEGO -> bloquea embeddings y conversación sin enviar HTTP.
                rm_juego = ResourceManager(
                    fallback_habilitado=True,
                    perfil_inicial="JUEGO",
                    lector_ventana_activa=lambda: None,
                    lector_clientes=lambda: [],
                    lector_procesos=lambda: None,
                )
                conv._resource_manager = rm_juego
                captured_embed.clear()
                captured_chat.clear()
                with mock.patch.object(mgr, "_verificar_unidad_y_aislamiento"), \
                     mock.patch.object(mgr, "descubrir_runners", return_value={}), \
                     mock.patch.object(mgr, "verificar_nvidia_smi_sin_procesos", side_effect=marcar_gpu_ok):
                    memoria.guardar("partida nueva")
                    self.assertIsNone(embedding_en_db("partida nueva"))
                    self.assertEqual(len(memoria.buscar("partida nueva")), 1)
                    self.assertEqual(captured_embed, [])

                    resp_juego = client.post(
                        "/comando_texto?origen=telefono",
                        json={"texto": "¿cuál es la capital de Japón?"},
                    )
                    self.assertEqual(resp_juego.status_code, 500)
                    detalle = resp_juego.json().get("detail", "")
                    self.assertTrue(
                        "PERFIL_JUEGO" in detalle or "ResourceManager" in detalle,
                        detalle,
                    )
                    self.assertEqual(captured_chat, [])

        self.assertFalse(hasattr(ms.app.state, "runtime"))

    def test_diferenciacion_explicita_mocks_vs_e2e_real(self):
        self.assertFalse(ES_E2E_REAL)
        self.assertFalse(self.ES_E2E_REAL)
        prov = OllamaProvider(register_atexit=False)
        self.assertEqual(prov.base_url, "http://127.0.0.1:11435")
        self.assertNotIn("11434", prov.base_url)


if __name__ == "__main__":
    unittest.main()
