"""Suite de integración end-to-end del núcleo cognitivo (Stage 4.6 — U-4.6).

AVISO EXPLÍCITO:
Estas pruebas ejercitan de extremo a extremo la integración entre ``U-4.1``,
``U-4.2``, ``U-4.3`` (A/B/C), ``U-4.4`` y ``U-4.5`` dentro de
``TestClient(madeline_server.app)`` con ``lifespan`` real, utilizando
**mocks** en fronteras externas (LLM remoto, STT, transporte HTTP de Ollama,
subprocesos, Hyprland, Bluetooth, energía, capturas y TTS).

NO sustituyen la validación E2E real con ``systemd --user`` + Ollama +
``nvidia-smi``, Groq API real, app Android física ni ``flutter test``.
En las pruebas bajo ``MADELINE_LLM_PROVIDER=ollama``, se mockean
``server_manager.detener`` y ``revalidar_limpieza_tras_detencion`` porque se
utiliza una unidad sintética sin cgroup real de ``systemd --user``.
"""

import aislamiento_escritorio  # noqa: F401
import entorno  # noqa: F401

import asyncio
import inspect
import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import httpx
from fastapi.testclient import TestClient

import agenda
import madeline_server as ms
import memoria
import recados
from core.conversacion import (
    DesambiguacionPendiente,
    FaseConversacional,
    OpcionDesambiguacion,
)
from resultado import EstadoResultado, Resultado
from services import hyprland, screen, system
from services.llm import (
    LLMRateLimitError,
    LLMResponse,
    LLMTimeoutError,
    LLMToolCallRejectionError,
    OllamaProvider,
)
from services.resource_manager import ResourceManager

ES_E2E_REAL = False


class TestIntegracionNucleoU46(unittest.TestCase):
    """Integración C1–C8 del núcleo cognitivo con mocks (NO E2E real)."""

    ES_E2E_REAL = False

    def setUp(self):
        self._prev_acciones = dict(ms.acciones_locales_recientes)
        self._prev_llm_inyectado = ms._llm_inyectado
        self._prev_stt_inyectado = ms._stt_inyectado
        ms.gestor_estado_conversacional.reiniciar_todo()
        ms.memoria_contexto.clear()
        ms.acciones_locales_recientes.update({"pc": None, "telefono": None})
        ms._llm_inyectado = None
        ms._stt_inyectado = None
        entorno.vaciar_memoria()
        self.addCleanup(self._limpiar_estado)

    def _limpiar_estado(self):
        hilo = memoria._hilo_segundo_plano
        if hilo is not None:
            hilo.join(timeout=2.0)
        ms.gestor_estado_conversacional.reiniciar_todo()
        ms.memoria_contexto.clear()
        ms.acciones_locales_recientes.clear()
        ms.acciones_locales_recientes.update(self._prev_acciones)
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

    def _crear_async_client_ollama(
        self,
        captured_chat: list[dict],
        respuesta_texto: str = "Respuesta local CPU-only.",
    ) -> httpx.AsyncClient:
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

    def _embedding_en_db(self, texto: str):
        with memoria._operacion_memoria("lectura embedding u46"), memoria._lock:
            fila = memoria._db().execute(
                "SELECT embedding FROM recuerdos WHERE texto = ?",
                (texto,),
            ).fetchone()
        return None if fila is None else fila[0]

    def test_c1_lifespan_runtime_y_drenaje_http(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test"}), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            os.environ.pop("MADELINE_LLM_PROVIDER", None)
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                runtime = ms.app.state.runtime
                self.assertEqual(ms.obtener_llm_provider().nombre, "groq")
                self.assertIs(memoria.runtime_actual(), runtime)

                r_root = client.get("/")
                self.assertEqual(r_root.status_code, 200)

                with mock.patch.object(
                    runtime.proveedores.conversacion,
                    "generar_respuesta",
                    mock.AsyncMock(side_effect=AssertionError("No debe invocar LLM para saludo")),
                ) as gen_llm:
                    r_hola = client.post("/comando_texto?origen=pc", json={"texto": "hola"})
                self.assertEqual(r_hola.status_code, 200)
                gen_llm.assert_not_awaited()

            self.assertFalse(hasattr(ms.app.state, "runtime"))
            self.assertIsNone(memoria.runtime_actual())

    def test_c2_pipeline_cognitivo_multiturno_groq_y_ollama_sin_fallback(self):
        solicitudes_groq = []

        async def responder_groq(solicitud):
            solicitudes_groq.append(solicitud)
            return LLMResponse(
                texto="Te gusta el té verde.",
                finish_reason="stop",
                modelo="test",
                proveedor="groq",
            )

        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test"}), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)), \
             mock.patch.object(
                 ms,
                 "abrir_aplicacion",
                 return_value=Resultado(True, "Abriendo Steam", estado=EstadoResultado.SUCCESS),
             ) as abrir_app, \
             mock.patch.object(
                 ms,
                 "mover_ventana",
                 return_value=Resultado(True, "Ventana movida", estado=EstadoResultado.SUCCESS),
             ) as mover_win, \
             mock.patch.object(ms, "control_energia", return_value="Apagando sistema.") as energia:
            os.environ.pop("MADELINE_LLM_PROVIDER", None)
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                runtime = ms.app.state.runtime
                # Paso 1: "abre steam" -> registra entidad "aplicacion": "steam"
                r1 = client.post("/comando_texto?origen=pc", json={"texto": "abre steam"})
                self.assertEqual(r1.status_code, 200)
                abrir_app.assert_called_once()
                ent_app = ms.gestor_estado_conversacional.obtener_entidad("pc", "aplicacion")
                self.assertIsNotNone(ent_app)

                # Paso 2: "muévela al escritorio 2" -> referente contextual sin LLM
                r2 = client.post("/comando_texto?origen=pc", json={"texto": "muévela al escritorio 2"})
                self.assertEqual(r2.status_code, 200)
                mover_win.assert_called_once_with(app_name=ent_app.valor, escritorio=2)

                # Paso 3: "apaga" -> ESPERANDO_DESAMBIGUACION
                r3 = client.post("/comando_texto?origen=pc", json={"texto": "apaga"})
                self.assertEqual(r3.status_code, 200)
                self.assertEqual(
                    ms.gestor_estado_conversacional.obtener_instantanea("pc").fase,
                    FaseConversacional.ESPERANDO_DESAMBIGUACION,
                )
                energia.assert_not_called()

                # Paso 4: "computadora" -> ESPERANDO_CONFIRMACION (sin ejecutar energia)
                r4 = client.post("/comando_texto?origen=pc", json={"texto": "computadora"})
                self.assertEqual(r4.status_code, 200)
                self.assertEqual(
                    ms.gestor_estado_conversacional.obtener_instantanea("pc").fase,
                    FaseConversacional.ESPERANDO_CONFIRMACION,
                )
                energia.assert_not_called()

                # Paso 5: "sí" -> ejecuta control_energia una sola vez
                r5 = client.post("/comando_texto?origen=pc", json={"texto": "sí"})
                self.assertEqual(r5.status_code, 200)
                energia.assert_called_once_with(accion="apagar")
                self.assertIsNone(ms.gestor_estado_conversacional.obtener_confirmacion("pc"))

                # Paso 6: recuerdo + pregunta conceptual -> contexto inyectado en LLMRequest
                memoria.guardar("a Keric le gusta el té verde")
                with mock.patch.object(
                    runtime.proveedores.conversacion,
                    "generar_respuesta",
                    mock.AsyncMock(side_effect=responder_groq),
                ), mock.patch.object(
                    OllamaProvider,
                    "__init__",
                    side_effect=AssertionError("No debe instanciarse OllamaProvider"),
                ):
                    r6 = client.post("/comando_texto?origen=pc", json={"texto": "¿qué bebida me gusta?"})
                    self.assertEqual(r6.status_code, 200)
                    r7 = client.post("/comando_texto?origen=pc", json={"texto": "¿por qué es buena esa bebida?"})
                    self.assertEqual(r7.status_code, 200)

                self.assertEqual(len(solicitudes_groq), 2)
                textos_1 = " ".join(m.contenido or "" for m in solicitudes_groq[0].mensajes)
                self.assertIn("té verde", textos_1.lower())
                textos_2 = " ".join(m.contenido or "" for m in solicitudes_groq[1].mensajes)
                self.assertIn("¿qué bebida me gusta?", textos_2.lower())

        # Repetir pregunta conceptual con Ollama explícito (sin fallback a Groq).
        captured_chat: list[dict] = []
        async_client = self._crear_async_client_ollama(captured_chat, respuesta_texto="Respuesta Ollama.")
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "ollama", "GROQ_API_KEY": "test"}), \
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
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                conv = ms.app.state.runtime.proveedores.conversacion
                mgr = conv.server_manager
                conv._external_client = async_client
                mgr.detener = mock.Mock(return_value=True)
                mgr.revalidar_limpieza_tras_detencion = mock.Mock(return_value=True)

                def marcar_gpu_ok():
                    mgr._nvidia_telemetria_estado = "SIN_PROCESOS_GPU"
                    return "SIN_PROCESOS_GPU"

                with mock.patch.object(mgr, "asegurar_servidor_activo"), \
                     mock.patch.object(mgr, "descubrir_runners", return_value={}), \
                     mock.patch.object(mgr, "verificar_nvidia_smi_sin_procesos", side_effect=marcar_gpu_ok):
                    r_ol = client.post("/comando_texto?origen=pc", json={"texto": "¿qué es un grafo?"})
                self.assertEqual(r_ol.status_code, 200)
                self.assertEqual(len(captured_chat), 1)
                self.assertEqual(captured_chat[0]["options"]["num_gpu"], 0)
                self.assertEqual(captured_chat[0]["keep_alive"], conv.keep_alive)

    def test_c3_modalidades_independientes_con_ollama_explicito(self):
        captured_chat: list[dict] = []
        async_client = self._crear_async_client_ollama(captured_chat, respuesta_texto="Es un árbol balanceado.")
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp.write(b"\x89PNG\r\n\x1a\n")
            ruta_png = tmp.name
        self.addCleanup(self._borrar_si_existe, ruta_png)

        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "ollama", "GROQ_API_KEY": "test"}), \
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
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value="/audios/u46.mp3")), \
             mock.patch.object(ms, "interrumpir_voz_pc"):
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                runtime = ms.app.state.runtime
                conv = runtime.proveedores.conversacion
                mgr = conv.server_manager
                conv._external_client = async_client
                mgr.detener = mock.Mock(return_value=True)
                mgr.revalidar_limpieza_tras_detencion = mock.Mock(return_value=True)

                self.assertEqual(conv.nombre, "ollama")
                self.assertEqual(runtime.proveedores.stt.nombre, "groq")
                self.assertEqual(runtime.proveedores.vision.nombre, "groq")

                def marcar_gpu_ok():
                    mgr._nvidia_telemetria_estado = "SIN_PROCESOS_GPU"
                    return "SIN_PROCESOS_GPU"

                with mock.patch.object(mgr, "asegurar_servidor_activo"), \
                     mock.patch.object(mgr, "descubrir_runners", return_value={}), \
                     mock.patch.object(mgr, "verificar_nvidia_smi_sin_procesos", side_effect=marcar_gpu_ok):
                    with mock.patch.object(
                        runtime.proveedores.stt,
                        "transcribir",
                        mock.AsyncMock(return_value="¿qué es un árbol AVL?"),
                    ) as stt_mock:
                        resp_audio = client.post(
                            "/comando_audio?origen=telefono",
                            files={"audio": ("audio.wav", b"audio", "audio/wav")},
                        )
                    self.assertEqual(resp_audio.status_code, 200)
                    stt_mock.assert_awaited_once()
                    self.assertEqual(resp_audio.json()["transcripcion"], "¿qué es un árbol AVL?")
                    self.assertEqual(len(captured_chat), 1)
                    self.assertEqual(captured_chat[0]["options"]["num_gpu"], 0)

                    with mock.patch.object(ms, "tomar_captura", return_value="CAPTURA_LISTA:cap_u46_v"), \
                         mock.patch.object(ms, "ruta_captura_disponible", return_value=ruta_png), \
                         mock.patch.object(
                             OllamaProvider,
                             "analizar_vision",
                             mock.AsyncMock(side_effect=AssertionError("No debe usar visión Ollama")),
                         ) as vision_ollama, \
                         mock.patch.object(
                             runtime.proveedores.vision,
                             "analizar_vision",
                             mock.AsyncMock(return_value="Veo tu editor"),
                         ) as vision_groq:
                        res_vis = client.portal.call(ms.analizar_pantalla, "¿Qué ves?")
                    vision_ollama.assert_not_awaited()
                    vision_groq.assert_awaited_once()
                    self.assertIn("Veo tu editor", str(res_vis))

    def test_c4_gobernanza_recursos_juego_memoria_y_router_sin_llm(self):
        captured_chat: list[dict] = []
        captured_embed: list[dict] = []
        async_client = self._crear_async_client_ollama(captured_chat)

        def sync_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/embed":
                captured_embed.append(json.loads(request.content.decode("utf-8")))
                return httpx.Response(200, json={"embeddings": [[1.0, 0.0]]})
            if request.url.path == "/api/ps":
                return httpx.Response(200, json={"models": [{"model": memoria.MODELO_EMBED, "size_vram": 0}]})
            return httpx.Response(404)

        sync_client = httpx.Client(
            transport=httpx.MockTransport(sync_handler),
            base_url="http://127.0.0.1:11435",
        )
        self.addCleanup(sync_client.close)

        rm_juego = ResourceManager(
            fallback_habilitado=True,
            perfil_inicial="JUEGO",
            lector_ventana_activa=lambda: None,
            lector_clientes=lambda: [],
            lector_procesos=lambda: None,
        )
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "ollama", "GROQ_API_KEY": "test"}), \
             mock.patch.object(memoria, "_embedding", side_effect=memoria._calcular_embedding_coordinado), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                runtime = ms.app.state.runtime
                conv = runtime.proveedores.conversacion
                mgr = conv.server_manager
                conv._external_client = async_client
                conv._sync_external_client = sync_client
                conv._resource_manager = rm_juego
                mgr._unit_name = "madeline-ollama-11435-u46.service"
                mgr._aislamiento_verificado = True
                mgr.detener = mock.Mock(return_value=True)
                mgr.revalidar_limpieza_tras_detencion = mock.Mock(return_value=True)

                with mock.patch.object(mgr, "asegurar_servidor_activo") as asegurar, \
                     mock.patch.object(mgr, "_verificar_unidad_y_aislamiento"), \
                     mock.patch.object(mgr, "descubrir_runners", return_value={}), \
                     mock.patch.object(mgr, "verificar_nvidia_smi_sin_procesos"):
                    # 1) Memoria guarda con embedding NULL y busca por palabras clave
                    memoria.guardar("dato durante juego")
                    self.assertIsNone(self._embedding_en_db("dato durante juego"))
                    self.assertEqual(len(memoria.buscar("dato durante juego")), 1)
                    self.assertEqual(captured_embed, [])
                    asegurar.assert_not_called()

                    # 2) Router + desambiguación Bluetooth funcionan sin LLM
                    with mock.patch.object(ms, "desconectar_bluetooth", return_value="Audífonos desconectados.") as desc_bt:
                        r_bt1 = client.post("/comando_texto?origen=pc", json={"texto": "Desconéctate"})
                        self.assertEqual(r_bt1.status_code, 200)
                        r_bt2 = client.post("/comando_texto?origen=pc", json={"texto": "audífonos"})
                        self.assertEqual(r_bt2.status_code, 200)
                        desc_bt.assert_called_once()
                    self.assertEqual(captured_chat, [])

                    # 3) Pregunta conceptual bloqueada por PERFIL_JUEGO sin HTTP /api/chat
                    r_juego = client.post(
                        "/comando_texto?origen=telefono",
                        json={"texto": "¿cuál es la capital de Japón?"},
                    )
                    self.assertEqual(r_juego.status_code, 500)
                    detalle = r_juego.json().get("detail", "")
                    self.assertTrue("PERFIL_JUEGO" in detalle or "ResourceManager" in detalle, detalle)
                    self.assertEqual(captured_chat, [])

                    # 4) memoria_consultar responde vía palabras clave sin LLM
                    r_mem = client.post("/comando_texto?origen=pc", json={"texto": "¿qué recuerdas de juego?"})
                    self.assertEqual(r_mem.status_code, 200)
                    self.assertIn("juego", r_mem.json()["response"].lower())
                    self.assertEqual(captured_chat, [])

    def test_c5_aislamiento_multiorigen_concurrencia_e_inmutabilidad(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test"}), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            os.environ.pop("MADELINE_LLM_PROVIDER", None)
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                client.post("/comando_texto?origen=pc", json={"texto": "Desconéctate"})
                client.post("/comando_texto?origen=telefono", json={"texto": "apaga la pc"})

                snap_pc = ms.gestor_estado_conversacional.obtener_instantanea("pc")
                snap_tel = ms.gestor_estado_conversacional.obtener_instantanea("telefono")
                self.assertEqual(snap_pc.fase, FaseConversacional.ESPERANDO_DESAMBIGUACION)
                self.assertEqual(snap_tel.fase, FaseConversacional.ESPERANDO_CONFIRMACION)

                with self.assertRaises(TypeError):
                    snap_pc.entidades_activas["x"] = None
                with self.assertRaises(TypeError):
                    snap_pc.desambiguacion_pendiente.args_parciales["x"] = 1
                with self.assertRaises(TypeError):
                    snap_tel.confirmacion_pendiente.args["x"] = 1

                ms.memoria_contexto.fijar_cancion("Track PC", origen="pc")
                ms.memoria_contexto.fijar_cancion("Track Cel", origen="telefono")
                self.assertEqual(ms.memoria_contexto.obtener_cancion("pc"), "Track PC")
                self.assertEqual(ms.memoria_contexto.obtener_cancion("telefono"), "Track Cel")

                # Cancelar en pc no toca la confirmación pendiente de telefono.
                client.post("/comando_texto?origen=pc", json={"texto": "no"})
                self.assertIsNone(ms.gestor_estado_conversacional.obtener_desambiguacion("pc"))
                self.assertIsNotNone(ms.gestor_estado_conversacional.obtener_confirmacion("telefono"))

    def test_c6_costuras_borde_u44_u45_precedencia_captura_y_seguimiento(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp.write(b"\x89PNG\r\n\x1a\n")
            ruta_png = tmp.name
        self.addCleanup(self._borrar_si_existe, ruta_png)

        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test"}), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            os.environ.pop("MADELINE_LLM_PROVIDER", None)
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                # 1) Precedencia ESPERANDO_CONFIRMACION > ESPERANDO_DESAMBIGUACION
                ms.gestor_estado_conversacional.fijar_confirmacion("pc", "energia", {"accion": "apagar"})
                desamb = DesambiguacionPendiente(
                    motivo="prueba",
                    pregunta="¿Qué opción eliges?",
                    opciones=(OpcionDesambiguacion("op1", "volumen", {"accion": "subir", "porcentaje": 10}),),
                    creada_en=time.monotonic(),
                    origen="pc",
                )
                ms.gestor_estado_conversacional.fijar_desambiguacion("pc", desamb)
                self.assertEqual(
                    ms.gestor_estado_conversacional.obtener_instantanea("pc").fase,
                    FaseConversacional.ESPERANDO_CONFIRMACION,
                )
                # "blablabla" descarta la confirmación y atiende la desambiguación en el mismo turno (REPREGUNTAR).
                r_prec = client.post("/comando_texto?origen=pc", json={"texto": "blablabla"})
                self.assertEqual(r_prec.status_code, 200)
                self.assertIsNone(ms.gestor_estado_conversacional.obtener_confirmacion("pc"))
                pend = ms.gestor_estado_conversacional.obtener_desambiguacion("pc")
                self.assertIsNotNone(pend)
                self.assertEqual(pend.reintentos, 1)

                # 2) Cancelar desambiguación preserva accion_reciente y permite "hazlo otra vez".
                ms.gestor_estado_conversacional.reiniciar_todo()
                ms.gestor_estado_conversacional.registrar_accion_local(
                    "pc",
                    "volumen",
                    {"accion": "subir", "porcentaje": 10},
                    Resultado(True, "Volumen arriba", estado=EstadoResultado.SUCCESS),
                )
                client.post("/comando_texto?origen=pc", json={"texto": "Desconéctate"})
                client.post("/comando_texto?origen=pc", json={"texto": "no"})
                self.assertEqual(ms.acciones_locales_recientes["pc"].comando, "volumen")
                with mock.patch.object(ms, "ajustar_volumen", return_value="Volumen subido.") as subir_vol:
                    r_rep = client.post("/comando_texto?origen=pc", json={"texto": "hazlo otra vez"})
                    self.assertEqual(r_rep.status_code, 200)
                    subir_vol.assert_called_once()

                # 3) Desambiguación resuelta que emite captura devuelve image_path="/captura/cap_u46".
                desamb_cap = DesambiguacionPendiente(
                    motivo="prueba_captura",
                    pregunta="¿Tomo captura?",
                    opciones=(OpcionDesambiguacion("captura", "captura", {}),),
                    creada_en=time.monotonic(),
                    origen="telefono",
                )
                ms.gestor_estado_conversacional.fijar_desambiguacion("telefono", desamb_cap)
                with mock.patch.object(ms, "tomar_captura", return_value="CAPTURA_LISTA:cap_u46"), \
                     mock.patch.object(ms, "ruta_captura_disponible", return_value=ruta_png):
                    r_cap = client.post("/comando_texto?origen=telefono", json={"texto": "1"})
                self.assertEqual(r_cap.status_code, 200)
                self.assertEqual(r_cap.json()["image_path"], "/captura/cap_u46")

                # 4) CORRECCION_USUARIO tras ESPERANDO_DESAMBIGUACION ("no, abre firefox")
                client.post("/comando_texto?origen=pc", json={"texto": "Desconéctate"})
                with mock.patch.object(ms, "abrir_aplicacion", return_value="Abriendo firefox.") as abrir_ff:
                    r_corr = client.post("/comando_texto?origen=pc", json={"texto": "no, abre firefox"})
                self.assertEqual(r_corr.status_code, 200)
                abrir_ff.assert_called_once()
                self.assertIsNone(ms.gestor_estado_conversacional.obtener_desambiguacion("pc"))

                # 5) Conflicto "sube y baja el volumen" -> opción 1 incluye porcentaje=10 sin KeyError en nucleo_local.
                with mock.patch.object(ms, "ajustar_volumen", return_value="Subí el volumen un 10%.") as subir_vol:
                    r_conf = client.post("/comando_texto?origen=pc", json={"texto": "sube y baja el volumen"})
                    self.assertEqual(r_conf.status_code, 200)
                    r_res = client.post("/comando_texto?origen=pc", json={"texto": "1"})
                self.assertEqual(r_res.status_code, 200)
                self.assertIn("10%", r_res.json()["response"])
                subir_vol.assert_called_once_with(accion="subir", porcentaje=10)

    def test_c7_contratos_http_android_legacy_y_diferenciacion_mocks(self):
        self.assertFalse(ES_E2E_REAL)
        self.assertFalse(self.ES_E2E_REAL)
        self.assertEqual(OllamaProvider(register_atexit=False).base_url, "http://127.0.0.1:11435")

        # Contratos legacy
        self.assertEqual(ms.router_local("Desconéctate"), [("charla", {"tipo": "aclaracion_bt_desconectar"})])
        self.assertEqual(ms.router_local("conéctate"), [("charla", {"tipo": "aclaracion_bt_conectar"})])
        self.assertEqual(ms.router_local("apaga todo por favor"), [])
        self.assertEqual(list(inspect.signature(ms._calcular_edad).parameters.keys()), ["timestamp"])
        self.assertIn("cancion", ms.memoria_contexto)
        self.assertIn("pc", ms.historiales_por_origen)
        self.assertEqual(len(ms.historial_chat), 0)

        sensores_mock = {
            "ram_usada": 4000,
            "ram_total": 16000,
            "cpu_uso": 20.0,
            "cpu_temp": 55,
            "gpu_uso": "0%",
            "gpu_temp": "40",
        }
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test"}), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value="/audios/c7.mp3")), \
             mock.patch.object(system, "leer_sensores", return_value=sensores_mock), \
             mock.patch.object(screen, "capturas_en_bandeja", return_value=[]), \
             mock.patch.object(hyprland, "leer_escritorios", return_value=([1, 2], 1)), \
             mock.patch.object(recados, "listar", return_value=[]), \
             mock.patch.object(agenda, "eventos_entre", return_value=[]):
            os.environ.pop("MADELINE_LLM_PROVIDER", None)
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                self.assertEqual(client.get("/").status_code, 200)
                self.assertEqual(
                    set(client.get("/sensores").json().keys()),
                    {"ram_usada", "ram_total", "cpu_uso", "cpu_temp", "gpu_uso", "gpu_temp"},
                )
                self.assertIn("capturas", client.get("/bandeja").json())
                self.assertIn("apps", client.get("/deck/apps").json())
                self.assertEqual(
                    set(client.get("/deck/estado").json().keys()),
                    {"escritorios", "activo", "bluetooth", "avatar"},
                )
                self.assertIn("recados", client.get("/recados").json())
                self.assertEqual(set(client.get("/agenda?dias=7").json().keys()), {"eventos", "error"})

                runtime = ms.app.state.runtime
                with mock.patch.object(
                    runtime.proveedores.conversacion,
                    "generar_respuesta",
                    mock.AsyncMock(return_value=LLMResponse(texto="ok", finish_reason="stop")),
                ):
                    r_txt = client.post("/comando_texto?origen=telefono", json={"texto": "¿qué es un grafo?"})
                self.assertEqual(r_txt.status_code, 200)
                self.assertEqual(
                    set(r_txt.json().keys()),
                    {"response", "audio_path", "audio_url", "image_path", "transcripcion"},
                )

    def test_c8_degradacion_errores_proveedor_y_teardown_limpio(self):
        # Bajo Groq: rate limit -> 200 sin cuota, timeout -> 504, tool rejection -> reintento único sin tools.
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "test"}), \
             mock.patch.object(
                 OllamaProvider,
                 "__init__",
                 side_effect=AssertionError("No debe instanciarse OllamaProvider"),
             ), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                conv_groq = ms.app.state.runtime.proveedores.conversacion
                with mock.patch.object(
                    conv_groq,
                    "generar_respuesta",
                    mock.AsyncMock(side_effect=LLMRateLimitError("429", provider="groq")),
                ):
                    r_rl = client.post("/comando_texto?origen=telefono", json={"texto": "pregunta uno"})
                self.assertEqual(r_rl.status_code, 200)
                self.assertIn(ms.MENSAJE_SIN_CUOTA, r_rl.json()["response"])

                with mock.patch.object(
                    conv_groq,
                    "generar_respuesta",
                    mock.AsyncMock(side_effect=LLMTimeoutError("timeout", provider="groq")),
                ):
                    r_to = client.post("/comando_texto?origen=telefono", json={"texto": "pregunta dos"})
                self.assertEqual(r_to.status_code, 504)

                llamadas_rej = []

                async def rechazar_y_reintentar(solicitud):
                    llamadas_rej.append(solicitud)
                    if len(llamadas_rej) == 1:
                        raise LLMToolCallRejectionError("tool rechazada", provider="groq")
                    return LLMResponse(texto="Respuesta tras reintento.", finish_reason="stop")

                tool_dummy = [{
                    "type": "function",
                    "function": {"name": "estado_sistema", "description": "estado", "parameters": {"type": "object"}},
                }]
                with mock.patch.object(ms, "tools_necesarias", return_value=tool_dummy), \
                     mock.patch.object(conv_groq, "generar_respuesta", mock.AsyncMock(side_effect=rechazar_y_reintentar)):
                    r_rej = client.post("/comando_texto?origen=telefono", json={"texto": "pregunta tres"})
                self.assertEqual(r_rej.status_code, 200)
                self.assertIn("Respuesta tras reintento.", r_rej.json()["response"])
                self.assertEqual(len(llamadas_rej), 2)
                self.assertIsNotNone(llamadas_rej[0].tools)
                self.assertIsNone(llamadas_rej[1].tools)

            self.assertFalse(hasattr(ms.app.state, "runtime"))
            self.assertIsNone(memoria.runtime_actual())

        # Bajo Ollama: LLMRateLimitError -> 429 (sin responder_sin_cuota ni caer a Groq).
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "ollama", "GROQ_API_KEY": "test"}), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)), \
             mock.patch.object(ms, "responder_sin_cuota", mock.AsyncMock(side_effect=AssertionError("No debe usar sin cuota de Groq"))):
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                conv_ol = ms.app.state.runtime.proveedores.conversacion
                mgr = conv_ol.server_manager
                mgr.detener = mock.Mock(return_value=True)
                mgr.revalidar_limpieza_tras_detencion = mock.Mock(return_value=True)
                with mock.patch.object(
                    conv_ol,
                    "generar_respuesta",
                    mock.AsyncMock(side_effect=LLMRateLimitError("busy", provider="ollama")),
                ):
                    r_429 = client.post("/comando_texto?origen=telefono", json={"texto": "pregunta cuatro"})
                self.assertEqual(r_429.status_code, 429)

            self.assertFalse(hasattr(ms.app.state, "runtime"))
            self.assertIsNone(memoria.runtime_actual())


if __name__ == "__main__":
    unittest.main()
