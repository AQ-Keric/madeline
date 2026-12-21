"""Tests de la memoria a largo plazo (SQLite temporal, embeddings falsos)."""

import aislamiento_escritorio  # noqa: F401
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import entorno
import madeline_server as j
import memoria


def respuesta_groq_texto(texto: str):
    mensaje = SimpleNamespace(tool_calls=None, content=texto)
    return SimpleNamespace(choices=[SimpleNamespace(message=mensaje, finish_reason="stop")])


def textos_guardados():
    with memoria._operacion_memoria("lectura de prueba"), memoria._lock:
        return [f[0] for f in memoria._db().execute("SELECT texto FROM recuerdos ORDER BY id")]


class TestModuloMemoria(unittest.TestCase):
    def setUp(self):
        entorno.vaciar_memoria()

    def test_busca_lo_relevante_y_nada_mas(self):
        memoria.guardar("mi hermana se llama Ana")
        memoria.guardar("estoy aprendiendo Flutter para la app")
        self.assertIn("hermana", memoria.contexto_recuerdos("¿cómo se llama mi hermana?"))
        self.assertEqual(memoria.contexto_recuerdos("capital de Francia"), "")

    def test_dato_casi_igual_no_se_duplica(self):
        memoria.guardar("mi hermana se llama Ana")
        memoria.guardar("mi hermana se llama Ana")
        self.assertEqual(textos_guardados(), ["mi hermana se llama Ana"])

    def test_olvidar(self):
        memoria.guardar("mi perro se llama Toby")
        self.assertEqual(memoria.olvidar("mi perro"), "mi perro se llama Toby")
        self.assertEqual(textos_guardados(), [])
        self.assertIsNone(memoria.olvidar("la luna"))

    def test_olvidar_borra_charlas_que_repiten_el_dato(self):
        memoria.guardar("mi color favorito es el morado")
        memoria.guardar_conversacion("¿qué fondo me recomiendas?", "Uno morado, tu color favorito.")
        memoria.guardar_conversacion("¿qué es Flutter?", "Un framework de Google.")
        memoria.olvidar("mi color favorito")
        self.assertEqual(len(textos_guardados()), 1)
        self.assertIn("Flutter", textos_guardados()[0])

    def test_conversacion_reciente_no_se_repite(self):
        # Ya va en historial_chat: mandarla como recuerdo gastaría tokens dos veces.
        memoria.guardar_conversacion("¿qué es un transformer?", "Una arquitectura de redes neuronales.")
        self.assertEqual(memoria.buscar("transformer redes neuronales"), [])
        with memoria._operacion_memoria("actualización de prueba"), memoria._lock:
            memoria._db().execute("UPDATE recuerdos SET creado = ?", (time.time() - 86400,))
        memoria._cache = None
        self.assertEqual(len(memoria.buscar("transformer redes neuronales")), 1)

    def test_sin_ollama_usa_palabras_clave(self):
        with mock.patch.object(memoria, "_embedding", return_value=None):
            memoria.guardar("mi hermana se llama Ana")
            self.assertIn("hermana", memoria.contexto_recuerdos("¿cómo se llama mi hermana?"))
        with memoria._operacion_memoria("lectura de prueba"), memoria._lock:
            self.assertIsNone(memoria._db().execute("SELECT embedding FROM recuerdos").fetchone()[0])
        memoria.rellenar_embeddings()
        with memoria._operacion_memoria("lectura de prueba"), memoria._lock:
            self.assertIsNotNone(memoria._db().execute("SELECT embedding FROM recuerdos").fetchone()[0])

    def test_recuerdo_largo_se_recorta(self):
        memoria.guardar("Flutter es " + "x" * 400)
        recuerdo = memoria.buscar("Flutter")[0]
        self.assertLess(len(recuerdo), memoria.MAX_CARACTERES_RECUERDO + 20)

    def test_detecta_datos_personales(self):
        casos = {
            "estoy aprendiendo Flutter": "estoy aprendiendo Flutter",
            "abre firefox, mi perro se llama Toby": "mi perro se llama Toby",
            "no me gusta el reggaetón": "no me gusta el reggaetón",
            "vivo en Talca": "vivo en Talca",
        }
        for texto, esperado in casos.items():
            self.assertEqual(memoria.dato_personal(texto), esperado, texto)
        for texto in ["¿cómo se llama mi perro?", "sube el volumen", "me gusta",
                      "tengo hambre", "pon música"]:
            self.assertIsNone(memoria.dato_personal(texto), texto)


class TestRouterMemoria(unittest.TestCase):
    def test_pedidos(self):
        casos = {
            "recuerda que mi hermana se llama Ana": ("memoria_guardar", {"dato": "mi hermana se llama Ana"}),
            "Madeline, acuérdate de que el lunes tengo dentista": ("memoria_guardar", {"dato": "el lunes tengo dentista"}),
            "olvida lo de el dentista": ("memoria_olvidar", {"tema": "el dentista"}),
            "¿qué recuerdas de mi hermana?": ("memoria_consultar", {"tema": "mi hermana"}),
            "¿qué sabes de mí?": ("memoria_consultar", {"tema": ""}),
        }
        for texto, esperado in casos.items():
            self.assertEqual(j.router_local(texto), [esperado], texto)

    def test_no_choca_con_otras_ordenes(self):
        self.assertEqual(j.router_local("recuérdame en 10 minutos sacar la ropa")[0][0], "recordatorio")
        # "¿qué sabes de X?" es una pregunta general, va a Groq.
        self.assertIsNone(j.pedido_de_memoria("¿qué sabes de la segunda guerra mundial?"))
        self.assertIsNone(j.pedido_de_memoria("¿recuerdas cuándo fue la revolución francesa?"))


class TestMemoriaEnConversacion(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        entorno.vaciar_memoria()
        j.historial_chat.clear()
        parche = mock.patch.object(j, "procesar_salida_de_voz", mock.AsyncMock(return_value=None))
        parche.start()
        self.addCleanup(parche.stop)

    async def test_recuerda_sin_groq_y_luego_lo_usa(self):
        with mock.patch.object(j.client.chat.completions, "create",
                               return_value=respuesta_groq_texto("Se llama Ana.")) as create:
            await j.procesar_mensaje(j.ChatRequest(message="recuerda que mi hermana se llama Ana"))
            create.assert_not_called()

            await j.procesar_mensaje(j.ChatRequest(message="¿cómo se llama mi hermana?"))

        sistema = [m["content"] for m in create.call_args.kwargs["messages"] if m["role"] == "system"]
        self.assertTrue(any("mi hermana se llama Ana" in s for s in sistema))

    async def test_sin_recuerdos_relevantes_no_agrega_nada(self):
        memoria.guardar("mi hermana se llama Ana")
        with mock.patch.object(j.client.chat.completions, "create",
                               return_value=respuesta_groq_texto("París.")) as create:
            await j.procesar_mensaje(j.ChatRequest(message="¿cuál es la capital de Francia?"))
        sistema = [m for m in create.call_args.kwargs["messages"] if m["role"] == "system"]
        self.assertEqual(len(sistema), 1)

    async def test_guarda_charlas_y_datos_pero_no_ordenes(self):
        with mock.patch.object(j.client.chat.completions, "create",
                               return_value=respuesta_groq_texto("¡Qué bien! Es un gran framework.")):
            await j.procesar_mensaje(j.ChatRequest(message="estoy aprendiendo Flutter, ¿qué opinas?"))
        with mock.patch.object(j, "ajustar_volumen", return_value="Volumen al 50%"):
            await j.procesar_mensaje(j.ChatRequest(message="sube el volumen"))

        guardados = textos_guardados()
        self.assertIn("estoy aprendiendo Flutter", guardados)
        self.assertTrue(any(t.startswith("Keric preguntó: estoy aprendiendo Flutter") for t in guardados))
        self.assertFalse(any("volumen" in t for t in guardados))


class TestMemoriaEmbeddingsCoordinadosC2(unittest.IsolatedAsyncioTestCase):
    """Pruebas focalizadas de C2: memoria integrada con OllamaCoordinator y MadelineRuntime."""

    def setUp(self):
        entorno.vaciar_memoria()

    def _crear_runtime_con_proveedores(self, conversacion, *, detener_ollama=None):
        from core.runtime import MadelineRuntime, PresupuestoCierre

        rt = MadelineRuntime(PresupuestoCierre(), detener_ollama=detener_ollama)
        rt.proveedores = SimpleNamespace(conversacion=conversacion)
        return rt

    def _vincular_runtime_limpio(self, rt):
        memoria.vincular_runtime(rt)

        def limpiar():
            memoria.retirar_runtime(rt)
            with memoria._lock_admision:
                if memoria.runtime_actual() is None and memoria._activas_previas == 0:
                    memoria._permitir_admision_previa = True

        self.addCleanup(limpiar)

    def _crear_ollama_gestionado(self, *, unit_name="madeline-ollama-11435-mem.service",
                                 aislamiento_verificado=True, keep_alive="8m",
                                 resource_manager=None, embed_handler=None, captured_embed=None):
        import json
        import httpx
        from services.llm import OllamaCoordinator, OllamaProvider, OllamaServerManager
        from services.llm.providers.ollama_lifecycle import CommandResult
        from services.resource_manager import ResourceManager

        comandos = []

        def run_cmd(cmd, timeout=10.0):
            comandos.append(list(cmd))
            raise AssertionError(f"No debía invocarse comando externo: {cmd}")

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/embed":
                payload = json.loads(request.content.decode("utf-8"))
                if captured_embed is not None:
                    captured_embed.append(payload)
                if embed_handler is not None:
                    return embed_handler(request, payload)
                return httpx.Response(200, json={"embeddings": [[3.0, 4.0]]})
            if request.url.path == "/api/ps":
                return httpx.Response(200, json={"models": [{"model": memoria.MODELO_EMBED, "size_vram": 0}]})
            return httpx.Response(404)

        client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://127.0.0.1:11435")
        self.addCleanup(client.close)

        coord = OllamaCoordinator()
        mgr = OllamaServerManager(
            coordinator=coord,
            modo_gestionado=True,
            port=11435,
            keep_alive=keep_alive,
            command_runner=run_cmd,
            nvidia_smi_runner=lambda cmd, timeout=3.0: CommandResult(0, "", ""),
            register_atexit=False,
        )
        mgr._unit_name = unit_name
        mgr._aislamiento_verificado = aislamiento_verificado

        if resource_manager is None:
            resource_manager = mock.Mock(spec=ResourceManager)
            resource_manager.evaluar_admision.return_value.admitida = True

        prov = OllamaProvider(
            server_manager=mgr,
            coordinator=coord,
            resource_manager=resource_manager,
            sync_http_client=client,
            register_atexit=False,
        )
        return prov, mgr, comandos

    def _embedding_en_db(self, texto: str):
        with memoria._operacion_memoria("lectura embedding prueba"), memoria._lock:
            fila = memoria._db().execute(
                "SELECT embedding FROM recuerdos WHERE texto = ?", (texto,)
            ).fetchone()
        return None if fila is None else fila[0]

    def test_elimina_url_keep_alive_y_requests_legados(self):
        self.assertFalse(hasattr(memoria, "OLLAMA_URL"))
        self.assertFalse(hasattr(memoria, "KEEP_ALIVE"))
        self.assertFalse(hasattr(memoria, "requests"))

    async def test_sin_runtime_y_con_groq_degrada_sin_http(self):
        from services.llm import GroqProvider

        with mock.patch.object(memoria, "_embedding", side_effect=memoria._calcular_embedding_coordinado):
            # Sin runtime
            memoria.guardar("mi hermana se llama Ana")
            self.assertIsNone(self._embedding_en_db("mi hermana se llama Ana"))
            self.assertEqual(len(memoria.buscar("hermana Ana")), 1)

            # Con runtime GroqProvider
            groq = mock.Mock(spec=GroqProvider)
            rt = self._crear_runtime_con_proveedores(groq)
            self._vincular_runtime_limpio(rt)
            memoria.guardar("mi perro se llama Toby")
            self.assertIsNone(self._embedding_en_db("mi perro se llama Toby"))
            self.assertEqual(len(memoria.buscar("perro Toby")), 1)
            self.assertEqual(rt._pendientes("ollama"), ())

    async def test_runtime_ollama_inactivo_degrada_sin_iniciar_unidad(self):
        prov, mgr, comandos = self._crear_ollama_gestionado(unit_name=None, aislamiento_verificado=False)
        rt = self._crear_runtime_con_proveedores(prov)
        self._vincular_runtime_limpio(rt)

        with mock.patch.object(memoria, "_embedding", side_effect=memoria._calcular_embedding_coordinado), \
             mock.patch.object(mgr, "asegurar_servidor_activo") as asegurar:
            memoria.guardar("estoy aprendiendo Flutter")
            self.assertIsNone(self._embedding_en_db("estoy aprendiendo Flutter"))
            self.assertEqual(len(memoria.buscar("aprendiendo Flutter")), 1)
            memoria.rellenar_embeddings()
            self.assertIsNone(self._embedding_en_db("estoy aprendiendo Flutter"))

        asegurar.assert_not_called()
        self.assertEqual(comandos, [])
        self.assertEqual(rt._pendientes("ollama"), ())

    async def test_runtime_ollama_activo_normaliza_persiste_y_rellena_embeddings(self):
        import numpy as np

        captured_embed = []
        prov, mgr, comandos = self._crear_ollama_gestionado(
            keep_alive="12m",
            captured_embed=captured_embed,
        )
        rt = self._crear_runtime_con_proveedores(prov)
        self._vincular_runtime_limpio(rt)

        # Insertar fila previa con embedding NULL para probar rellenar_embeddings()
        with memoria._operacion_memoria("inserción NULL prueba"), memoria._lock:
            memoria._db().execute(
                "INSERT INTO recuerdos (tipo, texto, embedding, creado) VALUES ('dato', ?, NULL, ?)",
                ("recuerdo previo sin vector", time.time()),
            )
            memoria._db().commit()
        memoria._cache = None

        with mock.patch.object(memoria, "_embedding", side_effect=memoria._calcular_embedding_coordinado), \
             mock.patch.object(mgr, "_verificar_unidad_y_aislamiento"), \
             mock.patch.object(mgr, "descubrir_runners", return_value={}):
            memoria.guardar("mi color favorito es el azul")
            blob = self._embedding_en_db("mi color favorito es el azul")
            self.assertIsNotNone(blob)
            vec = np.frombuffer(blob, dtype=np.float32)
            self.assertTrue(np.allclose(vec, np.array([0.6, 0.8], dtype=np.float32)))
            self.assertAlmostEqual(float(np.linalg.norm(vec)), 1.0, places=5)

            resultados = memoria.buscar("¿cuál es mi color favorito?")
            self.assertTrue(len(resultados) >= 1)

            memoria.rellenar_embeddings()
            self.assertIsNotNone(self._embedding_en_db("recuerdo previo sin vector"))

        self.assertEqual(comandos, [])
        self.assertEqual(rt._pendientes("ollama"), ())
        self.assertTrue(captured_embed[0]["input"].startswith(memoria.PREFIJO_DOCUMENTO))
        self.assertTrue(captured_embed[1]["input"].startswith(memoria.PREFIJO_CONSULTA))
        self.assertTrue(captured_embed[2]["input"].startswith(memoria.PREFIJO_DOCUMENTO))
        for payload in captured_embed:
            self.assertEqual(payload["options"]["num_gpu"], 0)
            self.assertEqual(payload["keep_alive"], mgr.keep_alive)

    async def test_contencion_y_perfil_juego_degradan_y_cortan_relleno(self):
        import asyncio
        from services.resource_manager import ResourceManager

        # Caso 1: slot conversacional ocupado
        captured_embed = []
        prov, mgr, _ = self._crear_ollama_gestionado(captured_embed=captured_embed)
        rt = self._crear_runtime_con_proveedores(prov)
        self._vincular_runtime_limpio(rt)
        for texto in ("primero pendiente", "segundo pendiente"):
            with memoria._operacion_memoria("inserción NULL"), memoria._lock:
                memoria._db().execute(
                    "INSERT INTO recuerdos (tipo, texto, embedding, creado) VALUES ('dato', ?, NULL, ?)",
                    (texto, time.time()),
                )
                memoria._db().commit()
        memoria._cache = None

        with mock.patch.object(memoria, "_embedding", side_effect=memoria._calcular_embedding_coordinado), \
             mock.patch.object(memoria, "TIMEOUT_SLOT_EMBED", 0.05):
            async with mgr.coordinator.slot_conversacion(timeout=1.0) as ticket:
                mgr.coordinator.marcar_running(ticket)
                await asyncio.to_thread(memoria.guardar, "dato en contención")
                self.assertIsNone(self._embedding_en_db("dato en contención"))
                res = await asyncio.to_thread(memoria.buscar, "dato contención")
                self.assertEqual(len(res), 1)
                with mock.patch.object(prov, "generar_embedding_sync", wraps=prov.generar_embedding_sync) as spy:
                    await asyncio.to_thread(memoria.rellenar_embeddings)
                    self.assertEqual(spy.call_count, 1)
                mgr.coordinator.confirmar_fin(ticket)

        self.assertEqual(captured_embed, [])
        memoria.retirar_runtime(rt)
        with memoria._lock_admision:
            memoria._permitir_admision_previa = True

        # Caso 2: perfil JUEGO
        rm_juego = ResourceManager(
            fallback_habilitado=True,
            perfil_inicial="JUEGO",
            lector_ventana_activa=lambda: None,
            lector_clientes=lambda: [],
            lector_procesos=lambda: None,
        )
        prov_juego, _, _ = self._crear_ollama_gestionado(resource_manager=rm_juego, captured_embed=captured_embed)
        rt_juego = self._crear_runtime_con_proveedores(prov_juego)
        self._vincular_runtime_limpio(rt_juego)
        with mock.patch.object(memoria, "_embedding", side_effect=memoria._calcular_embedding_coordinado):
            memoria.guardar("partida de ajedrez")
            self.assertIsNone(self._embedding_en_db("partida de ajedrez"))
            self.assertEqual(len(memoria.buscar("partida ajedrez")), 1)
            with mock.patch.object(prov_juego, "generar_embedding_sync", wraps=prov_juego.generar_embedding_sync) as spy:
                memoria.rellenar_embeddings()
                self.assertEqual(spy.call_count, 1)
        self.assertEqual(captured_embed, [])

    async def test_cierre_runtime_rechaza_nuevos_y_drena_embedding_en_curso(self):
        import asyncio
        import threading

        # (a) Con runtime._cerrando = True retorna None sin llamar generar_embedding_sync
        prov_cerr, _, _ = self._crear_ollama_gestionado()
        rt_cerr = self._crear_runtime_con_proveedores(prov_cerr)
        self._vincular_runtime_limpio(rt_cerr)
        rt_cerr._cerrando = True
        with mock.patch.object(prov_cerr, "generar_embedding_sync") as gen:
            self.assertIsNone(memoria._calcular_embedding_coordinado("hola"))
            gen.assert_not_called()
        memoria.retirar_runtime(rt_cerr)
        with memoria._lock_admision:
            memoria._permitir_admision_previa = True

        # (b) Con embedding bloqueado en curso, runtime._pendientes("ollama") lo registra
        # y cerrar_runtime() drena antes de invocar detener_ollama.
        en_embed = threading.Event()
        liberar_embed = threading.Event()
        eventos = []

        async def detener_ollama(_):
            eventos.append("detener_ollama")
            return True

        def embed_bloqueado(request, payload):
            eventos.append("embed_inicio")
            en_embed.set()
            liberar_embed.wait(timeout=3.0)
            eventos.append("embed_fin")
            import httpx
            return httpx.Response(200, json={"embeddings": [[1.0, 0.0]]})

        prov, mgr, _ = self._crear_ollama_gestionado(embed_handler=embed_bloqueado)
        rt = self._crear_runtime_con_proveedores(prov, detener_ollama=detener_ollama)
        self._vincular_runtime_limpio(rt)

        with mock.patch.object(mgr, "_verificar_unidad_y_aislamiento"), \
             mock.patch.object(mgr, "descubrir_runners", return_value={}):
            tarea_embed = asyncio.create_task(
                asyncio.to_thread(memoria._calcular_embedding_coordinado, "texto largo")
            )
            self.assertTrue(await asyncio.to_thread(en_embed.wait, 2.0))
            self.assertTrue(any("embedding" in p for p in rt._pendientes("ollama")))
            tarea_cierre = asyncio.create_task(rt.cerrar_runtime())
            await asyncio.sleep(0.05)
            self.assertNotIn("detener_ollama", eventos)
            liberar_embed.set()
            vec = await asyncio.wait_for(tarea_embed, 2.0)
            resultado = await asyncio.wait_for(tarea_cierre, 2.0)

        self.assertIsNotNone(vec)
        self.assertTrue(resultado.completo)
        self.assertEqual(eventos, ["embed_inicio", "embed_fin", "detener_ollama"])
        self.assertEqual(rt._pendientes("ollama"), ())


class TestMemoriaConcurrenciaC3(unittest.IsolatedAsyncioTestCase):
    """Pruebas focalizadas de C3: no-bloqueo async, worker efímero acotado, resiliencia y rollback SQLite."""

    def setUp(self):
        entorno.vaciar_memoria()
        j.historial_chat.clear()
        self._prev_acciones = dict(j.acciones_locales_recientes)
        j.acciones_locales_recientes.update({"pc": None, "telefono": None})
        self.addCleanup(self._limpiar_estado)

    def _limpiar_estado(self):
        import threading

        hilo = memoria._hilo_segundo_plano
        if hilo is not None and hilo is not threading.current_thread():
            hilo.join(timeout=2.0)
        j.historial_chat.clear()
        j.acciones_locales_recientes.clear()
        j.acciones_locales_recientes.update(self._prev_acciones)
        with memoria._lock_admision:
            if memoria.runtime_actual() is None and memoria._activas_previas == 0:
                memoria._permitir_admision_previa = True
        entorno.vaciar_memoria()

    def _crear_runtime(self, *, cerrar_recursos=None):
        from core.runtime import MadelineRuntime, PresupuestoCierre

        return MadelineRuntime(PresupuestoCierre(), cerrar_recursos=cerrar_recursos)

    def _vincular_runtime_limpio(self, rt):
        memoria.vincular_runtime(rt)

        def limpiar():
            memoria.retirar_runtime(rt)
            with memoria._lock_admision:
                if memoria.runtime_actual() is None and memoria._activas_previas == 0:
                    memoria._permitir_admision_previa = True

        self.addCleanup(limpiar)

    async def test_memoria_y_repeticion_no_bloquean_event_loop(self):
        import asyncio
        import threading

        rt = self._crear_runtime()
        self._vincular_runtime_limpio(rt)
        guardar_real = memoria.guardar
        recuerdos_real = memoria.recuerdos_sobre

        with mock.patch.object(j.app.state, "runtime", rt, create=True), \
             mock.patch.object(j, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            # 1) memoria_guardar
            entro_g, liberar_g = threading.Event(), threading.Event()

            def guardar_bloqueado(*args, **kwargs):
                entro_g.set()
                liberar_g.wait(timeout=3.0)
                return guardar_real(*args, **kwargs)

            with self.subTest(caso="memoria_guardar"), \
                 mock.patch.object(memoria, "guardar", side_effect=guardar_bloqueado):
                tarea = asyncio.create_task(
                    j.procesar_mensaje(j.ChatRequest(message="recuerda que mi hermana se llama Ana"))
                )
                self.assertTrue(await asyncio.to_thread(entro_g.wait, 2.0))
                avanzo = False
                await asyncio.sleep(0)
                avanzo = True
                self.assertTrue(avanzo)
                liberar_g.set()
                resp = await asyncio.wait_for(tarea, 2.0)
                self.assertIsInstance(resp, j.ChatResponse)

            # 2) memoria_consultar
            entro_c, liberar_c = threading.Event(), threading.Event()

            def consultar_bloqueado(*args, **kwargs):
                entro_c.set()
                liberar_c.wait(timeout=3.0)
                return recuerdos_real(*args, **kwargs)

            with self.subTest(caso="memoria_consultar"), \
                 mock.patch.object(memoria, "recuerdos_sobre", side_effect=consultar_bloqueado):
                tarea = asyncio.create_task(
                    j.procesar_mensaje(j.ChatRequest(message="¿qué recuerdas de mi hermana?"))
                )
                self.assertTrue(await asyncio.to_thread(entro_c.wait, 2.0))
                avanzo = False
                await asyncio.sleep(0)
                avanzo = True
                self.assertTrue(avanzo)
                liberar_c.set()
                resp = await asyncio.wait_for(tarea, 2.0)
                self.assertIsInstance(resp, j.ChatResponse)

            # 3) REPETICION_ACCION sobre memoria_guardar
            await j.procesar_mensaje(j.ChatRequest(message="recuerda que mi perro se llama Toby"))
            entro_r, liberar_r = threading.Event(), threading.Event()

            def repetir_bloqueado(*args, **kwargs):
                entro_r.set()
                liberar_r.wait(timeout=3.0)
                return guardar_real(*args, **kwargs)

            with self.subTest(caso="repeticion_memoria_guardar"), \
                 mock.patch.object(memoria, "guardar", side_effect=repetir_bloqueado):
                tarea = asyncio.create_task(j.procesar_mensaje(j.ChatRequest(message="repítelo")))
                self.assertTrue(await asyncio.to_thread(entro_r.wait, 2.0))
                pendientes = rt._pendientes("SQLite")
                self.assertTrue(any("repetición memoria_guardar" in p for p in pendientes), pendientes)
                avanzo = False
                await asyncio.sleep(0)
                avanzo = True
                self.assertTrue(avanzo)
                liberar_r.set()
                resp = await asyncio.wait_for(tarea, 2.0)
                self.assertIsInstance(resp, j.ChatResponse)
            self.assertEqual(rt._pendientes("SQLite"), ())

    def test_worker_efimero_serializa_y_termina_al_vaciar_cola(self):
        import threading

        self.assertFalse(memoria.tiene_worker_segundo_plano_activo())
        lock_obs = threading.Lock()
        activas = 0
        max_concurrencia = 0
        ejecutadas = []
        todas_listas = threading.Event()

        def tarea(indice):
            nonlocal activas, max_concurrencia
            with lock_obs:
                activas += 1
                max_concurrencia = max(max_concurrencia, activas)
            time.sleep(0.005)
            with lock_obs:
                ejecutadas.append(indice)
                if len(ejecutadas) == 12:
                    todas_listas.set()
                activas -= 1

        for i in range(12):
            self.assertTrue(memoria._en_segundo_plano(tarea, i))

        self.assertTrue(todas_listas.wait(3.0))
        hilo = memoria._hilo_segundo_plano
        if hilo is not None:
            hilo.join(timeout=3.0)
        self.assertEqual(max_concurrencia, 1)
        self.assertEqual(ejecutadas, list(range(12)))
        self.assertFalse(memoria.tiene_worker_segundo_plano_activo())

    def test_iniciar_relleno_existente_deduplica(self):
        import threading

        entro, liberar = threading.Event(), threading.Event()
        llamadas = []

        def relleno_lento():
            llamadas.append(1)
            entro.set()
            liberar.wait(timeout=3.0)

        with mock.patch.object(memoria, "rellenar_embeddings", new=relleno_lento):
            primero = memoria.iniciar_relleno_existente()
            self.assertTrue(primero)
            self.assertTrue(entro.wait(2.0))
            segundo = memoria.iniciar_relleno_existente()
            self.assertFalse(segundo)
            hilo = memoria._hilo_segundo_plano
            liberar.set()
            if hilo is not None:
                hilo.join(timeout=3.0)

        self.assertEqual(len(llamadas), 1)
        self.assertFalse(memoria.tiene_worker_segundo_plano_activo())

    async def test_cola_saturada_no_fuga_tickets_sqlite(self):
        import asyncio
        import threading

        rt = self._crear_runtime()
        self._vincular_runtime_limpio(rt)
        entro, liberar = threading.Event(), threading.Event()
        ejecutadas = []

        def bloquear():
            entro.set()
            liberar.wait(timeout=3.0)

        def noop(idx):
            ejecutadas.append(idx)

        self.assertTrue(memoria._en_segundo_plano(bloquear))
        self.assertTrue(await asyncio.to_thread(entro.wait, 2.0))
        for i in range(memoria.MAX_TAREAS_SEGUNDO_PLANO):
            self.assertTrue(memoria._en_segundo_plano(noop, i))
        self.assertFalse(memoria._en_segundo_plano(noop, "excedente"))
        hilo = memoria._hilo_segundo_plano
        liberar.set()
        await asyncio.to_thread(hilo.join, 3.0)

        self.assertEqual(len(ejecutadas), memoria.MAX_TAREAS_SEGUNDO_PLANO)
        self.assertEqual(rt._pendientes("SQLite"), ())
        self.assertFalse(memoria.tiene_worker_segundo_plano_activo())

    async def test_fallo_thread_start_revierte_tickets_y_permite_reintento(self):
        import asyncio
        import threading

        rt = self._crear_runtime()
        self._vincular_runtime_limpio(rt)
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("no threads")):
            with self.assertRaisesRegex(RuntimeError, "no threads"):
                memoria._en_segundo_plano(lambda: None)

        self.assertEqual(rt._pendientes("SQLite"), ())
        self.assertIsNone(memoria._hilo_segundo_plano)
        self.assertEqual(len(memoria._cola_segundo_plano), 0)

        ok = threading.Event()
        self.assertTrue(memoria._en_segundo_plano(ok.set))
        self.assertTrue(await asyncio.to_thread(ok.wait, 2.0))
        hilo = memoria._hilo_segundo_plano
        if hilo is not None:
            await asyncio.to_thread(hilo.join, 2.0)
        self.assertEqual(rt._pendientes("SQLite"), ())

    async def test_excepcion_en_tarea_bg_no_mata_worker_ni_fuga_ticket(self):
        import asyncio
        import threading

        rt = self._crear_runtime()
        self._vincular_runtime_limpio(rt)
        ok = threading.Event()

        def fallar():
            raise ValueError("boom en bg")

        with mock.patch.object(memoria.log, "warning") as aviso:
            self.assertTrue(memoria._en_segundo_plano(fallar))
            self.assertTrue(memoria._en_segundo_plano(ok.set))
            self.assertTrue(await asyncio.to_thread(ok.wait, 2.0))
            hilo = memoria._hilo_segundo_plano
            if hilo is not None:
                await asyncio.to_thread(hilo.join, 2.0)

        aviso.assert_called_once()
        self.assertFalse(memoria.tiene_worker_segundo_plano_activo())
        self.assertEqual(rt._pendientes("SQLite"), ())

    async def test_base_exception_en_worker_limpia_estado_y_tickets(self):
        import asyncio
        import threading

        rt = self._crear_runtime()
        self._vincular_runtime_limpio(rt)
        entro, liberar = threading.Event(), threading.Event()
        pendiente_ejecutada = threading.Event()
        recuperada = threading.Event()

        def abortar_con_base_exception():
            entro.set()
            liberar.wait(timeout=3.0)
            raise KeyboardInterrupt("simulada")

        self.assertTrue(memoria._en_segundo_plano(abortar_con_base_exception))
        self.assertTrue(await asyncio.to_thread(entro.wait, 2.0))
        hilo = memoria._hilo_segundo_plano
        self.assertIsNotNone(hilo)
        self.assertTrue(memoria._en_segundo_plano(pendiente_ejecutada.set))
        liberar.set()
        await asyncio.to_thread(hilo.join, 3.0)

        self.assertFalse(pendiente_ejecutada.is_set())
        self.assertIsNone(memoria._hilo_segundo_plano)
        self.assertEqual(len(memoria._cola_segundo_plano), 0)
        self.assertEqual(rt._pendientes("SQLite"), ())

        self.assertTrue(memoria._en_segundo_plano(recuperada.set))
        self.assertTrue(await asyncio.to_thread(recuperada.wait, 2.0))
        hilo_nuevo = memoria._hilo_segundo_plano
        if hilo_nuevo is not None:
            await asyncio.to_thread(hilo_nuevo.join, 2.0)
        self.assertFalse(memoria.tiene_worker_segundo_plano_activo())
        self.assertEqual(rt._pendientes("SQLite"), ())

    async def test_cerrar_runtime_y_memoria_drenan_worker_bg(self):
        import asyncio
        import threading

        rt = self._crear_runtime()
        self._vincular_runtime_limpio(rt)
        entro, liberar, completada = threading.Event(), threading.Event(), threading.Event()

        def tarea_lenta():
            entro.set()
            liberar.wait(timeout=3.0)
            completada.set()

        self.assertTrue(memoria._en_segundo_plano(tarea_lenta))
        self.assertTrue(await asyncio.to_thread(entro.wait, 2.0))
        tarea_cierre = asyncio.create_task(rt.cerrar_runtime())
        await asyncio.sleep(0.05)
        self.assertFalse(tarea_cierre.done())
        liberar.set()
        resultado = await asyncio.wait_for(tarea_cierre, 2.0)
        memoria.cerrar()

        self.assertTrue(completada.is_set())
        self.assertTrue(resultado.completo)
        self.assertEqual(rt._pendientes("SQLite"), ())
        self.assertFalse(memoria.tiene_worker_segundo_plano_activo())
        self.assertIsNone(memoria._conexion)

    async def test_procesar_mensaje_omite_memoria_bg_si_runtime_cerrando(self):
        with mock.patch.object(j, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)), \
             mock.patch.object(j.client.chat.completions, "create", return_value=respuesta_groq_texto("ok")):
            with self.subTest(caso="dato_personal"), \
                 mock.patch.object(memoria, "guardar_en_segundo_plano", side_effect=RuntimeError("cerrando")):
                resp = await j.procesar_mensaje(j.ChatRequest(message="estoy aprendiendo Rust, ¿qué opinas?"))
                self.assertIsInstance(resp, j.ChatResponse)

            with self.subTest(caso="conversacion"), \
                 mock.patch.object(memoria, "guardar_conversacion", side_effect=RuntimeError("cerrando")):
                resp = await j.procesar_mensaje(j.ChatRequest(message="¿qué es un grafo?"))
                self.assertIsInstance(resp, j.ChatResponse)

    def test_estres_multihilo_sqlite_sin_errores(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        errores = []
        barrera = threading.Barrier(6)

        def trabajador(idx):
            try:
                barrera.wait(timeout=2.0)
                for n in range(10):
                    texto = f"dato hilo {idx} item {n}"
                    memoria.guardar(texto)
                    memoria.buscar(f"hilo {idx}")
                    memoria.recuerdos_sobre(f"item {n}")
                    if n % 3 == 0:
                        memoria.rellenar_embeddings()
                    if n % 4 == 0:
                        memoria.olvidar(f"hilo {idx} item {n}")
            except BaseException as exc:
                errores.append(exc)

        with ThreadPoolExecutor(max_workers=6) as pool:
            futuros = [pool.submit(trabajador, i) for i in range(6)]
            for f in futuros:
                f.result(timeout=10.0)

        self.assertEqual(errores, [])
        self.assertIsInstance(memoria.buscar("hilo"), list)

    def test_rollback_atomico_en_guardar_preserva_dato_previo(self):
        import sqlite3

        memoria.guardar("mi color favorito es el azul")
        with memoria._operacion_memoria("obtener conexión real"), memoria._lock:
            db_real = memoria._db()

        fallar_insert = [True]

        class ProxyConexion:
            def execute(self, sql, params=()):
                if fallar_insert[0] and sql.lstrip().upper().startswith("INSERT"):
                    fallar_insert[0] = False
                    raise sqlite3.OperationalError("fallo simulado en INSERT")
                return db_real.execute(sql, params)

            def commit(self):
                return db_real.commit()

            def rollback(self):
                return db_real.rollback()

            def __getattr__(self, name):
                return getattr(db_real, name)

        proxy = ProxyConexion()
        with mock.patch.object(memoria, "_db", return_value=proxy):
            with self.assertRaises(sqlite3.OperationalError):
                memoria.guardar("mi color favorito es el azul")

        # Guardar otro recuerdo sobre la misma conexión real no debe confirmar el DELETE abortado.
        memoria.guardar("mi libro favorito es Dune")
        with memoria._operacion_memoria("verificar rollback"), memoria._lock:
            self.assertIs(memoria._db(), db_real)
            textos = [f[0] for f in db_real.execute("SELECT texto FROM recuerdos ORDER BY id")]
        self.assertIn("mi color favorito es el azul", textos)
        self.assertIn("mi libro favorito es Dune", textos)

    def test_db_configura_busy_timeout_y_no_publica_conexion_si_falla_init(self):
        import sqlite3

        with memoria._operacion_memoria("verificar busy_timeout"), memoria._lock:
            busy_timeout = memoria._db().execute("PRAGMA busy_timeout").fetchone()[0]
        self.assertGreater(busy_timeout, 0)

        memoria.cerrar()
        self.assertIsNone(memoria._conexion)

        cerrada = []

        class ConexionFallaInit:
            def execute(self, sql, *args, **kwargs):
                if "CREATE TABLE" in sql:
                    raise sqlite3.OperationalError("fallo init simulado")
                return mock.Mock()

            def commit(self):
                pass

            def close(self):
                cerrada.append(True)

        with mock.patch.object(memoria.sqlite3, "connect", return_value=ConexionFallaInit()):
            with memoria._operacion_memoria("init fallido"), memoria._lock:
                with self.assertRaises(sqlite3.OperationalError):
                    memoria._db()

        self.assertEqual(cerrada, [True])
        self.assertIsNone(memoria._conexion)


if __name__ == "__main__":
    unittest.main()
