"""Aceptación de selección conversacional y ciclo de vida C1/C4."""

import aislamiento_escritorio  # noqa: F401

import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import os
import signal
import sqlite3
import threading
import unittest
from unittest import mock

import httpx

import entorno  # noqa: F401
import madeline_server as servidor
from core.runtime import MadelineRuntime, PresupuestoCierre, ejecutar_en_hilo
from fastapi import FastAPI
from fastapi.testclient import TestClient
from services.llm import LLMConnectionError, LLMRequest, LLMMessage, LLMResponse, OllamaProvider
from services.llm.providers.ollama_lifecycle import OllamaServerManager
from services.resource_manager import MotivoDecision, ResourceManager


class TestFinalizacionLifespan(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(mock.patch.dict(os.environ, {
            "MADELINE_LLM_PROVIDER": "ollama", "GROQ_API_KEY": "",
        }))
        self.enterContext(mock.patch.object(MadelineRuntime, "observar_senales_del_servidor",
                                            return_value=nullcontext()))
        self.cerrar_memoria_real = servidor.memoria.cerrar
        self.cerrar_sqlite = self.enterContext(mock.patch.object(servidor.memoria, "cerrar"))
        self.app = FastAPI(lifespan=servidor.lifespan)
        self.addCleanup(servidor.memoria.vincular_runtime, servidor.memoria._runtime)

    def assert_retirado(self):
        self.assertFalse(hasattr(self.app.state, "runtime"))
        self.assertIsNone(servidor.memoria._runtime)

    async def test_supervisor_prearmado_resiste_interrupciones_repetidas(self):
        memoria = servidor.memoria
        bloqueo = type(servidor._lock_proveedores)
        salir = bloqueo.__aexit__
        cerrar = MadelineRuntime._cerrar
        loop = asyncio.get_running_loop()
        crear_future = loop.create_future
        crear_tarea = asyncio.create_task
        original = KeyboardInterrupt("después de liberar la publicación")
        fallos = [KeyboardInterrupt("primer aviso"), KeyboardInterrupt("segundo aviso")]
        en_embedding, en_drenaje = asyncio.Event(), asyncio.Event()
        liberar = threading.Event()
        cierre_contado = []
        interrumpido = False

        class SalidaInterrumpida(asyncio.Future):
            def cancel(self, *args, **kwargs):
                if fallos:
                    raise fallos.pop(0)
                return super().cancel(*args, **kwargs)

        aviso = SalidaInterrumpida()
        primer_future = True

        def crear_future_con_aviso():
            nonlocal primer_future
            if primer_future:
                primer_future = False
                return aviso
            return crear_future()

        def embedding(_texto):
            loop.call_soon_threadsafe(en_embedding.set)
            if not liberar.wait(5):
                raise TimeoutError("consumidor sin liberar")
            return None

        async def salir_interrumpido(mutex, *exc):
            nonlocal interrumpido
            await salir(mutex, *exc)
            if not interrumpido:
                interrumpido = True
                raise original

        async def cerrar_observado(runtime, inicio):
            cierre_contado.append(runtime)
            en_drenaje.set()
            return await cerrar(runtime, inicio)

        async def arrancar():
            with mock.patch.object(loop, "create_future", side_effect=crear_future_con_aviso):
                try:
                    async with self.app.router.lifespan_context(self.app):
                        self.fail("El lifespan no debía llegar al cuerpo")
                except KeyboardInterrupt as exc:
                    return exc

        def comprobar_tarea_prearmada(corutina, *args, **kwargs):
            if interrumpido and asyncio.current_task() is arranque:
                corutina.close()
                self.fail("El arranque intentó crear la recuperación después de la interrupción")
            return crear_tarea(corutina, *args, **kwargs)

        conexion = sqlite3.connect(":memory:", check_same_thread=False)
        conexion.execute("CREATE TABLE recuerdos (id INTEGER PRIMARY KEY, tipo, texto, embedding, creado)")
        self.addCleanup(conexion.close)
        self.cerrar_sqlite.side_effect = self.cerrar_memoria_real
        with mock.patch.object(memoria, "_conexion", conexion), \
             mock.patch.object(memoria, "_embedding", side_effect=embedding), \
             mock.patch.object(memoria.sqlite3, "connect", wraps=sqlite3.connect) as conectar, \
             mock.patch.object(bloqueo, "__aexit__", salir_interrumpido), \
             mock.patch.object(MadelineRuntime, "_cerrar", cerrar_observado), \
             mock.patch.object(asyncio, "create_task", side_effect=comprobar_tarea_prearmada):
            trabajo = crear_tarea(asyncio.to_thread(memoria.guardar, "previo"))
            try:
                await asyncio.wait_for(en_embedding.wait(), 2)
                arranque = crear_tarea(arrancar())
                await asyncio.wait_for(en_drenaje.wait(), 2)
                a = self.app.state.runtime
                self.assertIs(memoria.runtime_actual(), a)
                self.assertEqual(cierre_contado, [a])
                self.assertEqual(len(a._pendientes("SQLite")), 1)
                self.assertFalse(arranque.done())
                self.cerrar_sqlite.assert_not_called()
            finally:
                liberar.set()
            self.assertEqual(await asyncio.wait_for(trabajo, 2), "previo")
            self.assertIs(await asyncio.wait_for(arranque, 2), original)
            notas = original.__notes__
            self.assertTrue(any("primer aviso" in nota for nota in notas))
            self.assertTrue(any("segundo aviso" in nota for nota in notas))
            self.cerrar_sqlite.assert_called_once()
            self.assertTrue((await a.cerrar_runtime()).completo)
            self.assert_retirado()
            b = FastAPI(lifespan=servidor.lifespan)
            async with b.router.lifespan_context(b):
                self.assertIs(memoria.runtime_actual(), b.state.runtime)
                self.assertIsNot(b.state.runtime, a)
            self.assertEqual(len(cierre_contado), 2)
            with self.assertRaisesRegex(RuntimeError, "cerrada"):
                memoria.guardar("posterior")
            conectar.assert_not_called()

    async def test_mutex_revierte_adquisicion_interrumpida_sin_liberar_otro_dueno(self):
        bloqueo = servidor._BloqueoPublicacion()
        tomado = bloqueo._tomar
        liberar = bloqueo._liberar
        adquiridos = []
        liberados = []
        original = KeyboardInterrupt("adquisición interna")

        def interrumpir(identidad):
            if tomado(identidad):
                adquiridos.append(identidad)
                raise original
            return False

        def observar_liberacion(identidad):
            if bloqueo._propietario is identidad:
                liberados.append(identidad)
            liberar(identidad)

        with mock.patch.object(bloqueo, "_liberar", side_effect=observar_liberacion):
            with mock.patch.object(bloqueo, "_tomar", side_effect=interrumpir):
                with self.assertRaises(KeyboardInterrupt) as exc:
                    await bloqueo.__aenter__()
            self.assertIs(exc.exception, original)
            self.assertEqual(liberados, adquiridos)
            self.assertIsNone(bloqueo._propietario)

            orden = []

            async def entrar(nombre, listo):
                listo.set()
                async with bloqueo:
                    orden.append(nombre)

            async with bloqueo:
                legitimo = bloqueo._propietario
                listos = [asyncio.Event() for _ in range(3)]
                tareas = [asyncio.create_task(entrar(i, evento)) for i, evento in enumerate(listos)]
                await asyncio.gather(*(evento.wait() for evento in listos))
                self.assertEqual(len(bloqueo._esperando), 3)
                tareas[0].cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await tareas[0]
                self.assertIs(bloqueo._propietario, legitimo)
                self.assertEqual(liberados, adquiridos)
                self.assertFalse(orden)
            await asyncio.wait_for(asyncio.gather(*tareas[1:]), 2)
            self.assertCountEqual(orden, [1, 2])
            self.assertEqual(liberados.count(legitimo), 1)
            self.assertEqual(len(set(liberados)), 4)
            self.assertIsNone(bloqueo._propietario)
            self.assertFalse(bloqueo._esperando)

    async def test_lifespan_protege_el_traspaso_al_salir_de_publicacion(self):
        memoria = servidor.memoria
        clase_bloqueo = type(servidor._lock_proveedores)
        salir = clase_bloqueo.__aexit__
        vincular = memoria.vincular_runtime
        cerrar = MadelineRuntime._cerrar

        for etapa in ("antes", "interrupción", "error", "cancelación", "compartido", "incompleto"):
            with self.subTest(etapa=etapa), mock.patch.object(memoria, "_permitir_admision_previa", True):
                a, b = (FastAPI(lifespan=servidor.lifespan) for _ in range(2))
                conexion = sqlite3.connect(":memory:", check_same_thread=False)
                conexion.execute("CREATE TABLE recuerdos (id INTEGER PRIMARY KEY, tipo, texto, embedding, creado)")
                self.addCleanup(conexion.close)
                loop = asyncio.get_running_loop()
                en_embedding = asyncio.Event()
                en_cierre = asyncio.Event()
                liberar = threading.Event()
                inyectado = False
                precedentes = []
                intentos = []
                error = (ValueError(etapa) if etapa in ("error", "compartido", "incompleto")
                         else KeyboardInterrupt(etapa))

                def embedding(_texto):
                    loop.call_soon_threadsafe(en_embedding.set)
                    if not liberar.wait(5):
                        raise TimeoutError("consumidor sin liberar")
                    return None

                def interrumpir_antes(runtime):
                    if etapa == "antes" and not inyectado:
                        self.assertIsNone(memoria.runtime_actual())
                        raise error
                    vincular(runtime)

                async def contar(runtime, inicio):
                    intentos.append(runtime)
                    en_cierre.set()
                    return await cerrar(runtime, inicio)

                async def salir_y_fallar(bloqueo, *exc):
                    nonlocal inyectado
                    await salir(bloqueo, *exc)
                    if inyectado or etapa == "antes" or exc[0] is not None:
                        return
                    inyectado = True
                    runtime = a.state.runtime
                    self.assertIs(memoria.runtime_actual(), runtime)
                    if etapa == "compartido":
                        espera = asyncio.create_task(runtime.cerrar_runtime())
                        await asyncio.wait_for(en_cierre.wait(), 2)
                        precedentes.append((espera, runtime._cierre))
                    if etapa == "cancelación":
                        asyncio.current_task().cancel("traspaso")
                        await asyncio.Event().wait()
                    raise error

                async def arrancar(app):
                    try:
                        async with app.router.lifespan_context(app):
                            self.fail("El cuerpo del lifespan no debía comenzar")
                    except (ValueError, KeyboardInterrupt, asyncio.CancelledError) as exc:
                        return exc

                self.cerrar_sqlite.reset_mock()
                self.cerrar_sqlite.side_effect = (
                    OSError("cierre físico del traspaso") if etapa == "incompleto" else self.cerrar_memoria_real
                )
                with mock.patch.object(memoria, "_conexion", conexion), \
                     mock.patch.object(memoria, "_embedding", side_effect=embedding), \
                     mock.patch.object(memoria.sqlite3, "connect", wraps=sqlite3.connect) as conectar, \
                     mock.patch.object(MadelineRuntime, "_cerrar", contar), \
                     mock.patch.object(clase_bloqueo, "__aexit__", salir_y_fallar):
                    trabajador = asyncio.create_task(asyncio.to_thread(memoria.guardar, "previo"))
                    try:
                        await asyncio.wait_for(en_embedding.wait(), 2)
                        with mock.patch.object(memoria, "vincular_runtime", side_effect=interrumpir_antes):
                            arranque = asyncio.create_task(arrancar(a))
                            if etapa == "antes":
                                self.assertIs(await asyncio.wait_for(arranque, 2), error)
                                self.assertFalse(hasattr(a.state, "runtime"))
                                self.assertIsNone(memoria.runtime_actual())
                                self.assertEqual(intentos, [])
                            else:
                                await asyncio.wait_for(en_cierre.wait(), 2)
                        if etapa == "antes":
                            contexto_b = b.router.lifespan_context(b)
                            await contexto_b.__aenter__()
                            recuperado = b.state.runtime
                            salida = asyncio.create_task(contexto_b.__aexit__(None, None, None))
                            await asyncio.wait_for(en_cierre.wait(), 2)
                        else:
                            recuperado = a.state.runtime
                            salida = arranque
                            self.assertFalse(arranque.done())
                        self.assertEqual(intentos, [recuperado])
                        self.assertEqual(len(recuperado._pendientes("SQLite")), 1)
                        self.cerrar_sqlite.assert_not_called()
                        liberar.set()
                        self.assertEqual(await asyncio.wait_for(trabajador, 2), "previo")
                        excepcion = await asyncio.wait_for(salida, 2)
                        if etapa == "cancelación":
                            self.assertIsInstance(excepcion, asyncio.CancelledError)
                            self.assertEqual(excepcion.args, ("traspaso",))
                        elif etapa != "antes":
                            self.assertIs(excepcion, error)
                        if precedentes:
                            espera, tarea_original = precedentes[0]
                            self.assertIs(recuperado._cierre, tarea_original)
                            self.assertIs(await espera, await recuperado.cerrar_runtime())
                        self.assertEqual(intentos, [recuperado])
                        self.cerrar_sqlite.assert_called_once()
                        if etapa == "incompleto":
                            self.assertFalse((await recuperado.cerrar_runtime()).completo)
                            self.assertFalse(await recuperado._limpieza_tardia)
                            self.assertTrue(any("INCOMPLETO" in nota and "SQLite" in nota
                                                for nota in error.__notes__))
                            self.assertIs(memoria.runtime_actual(), recuperado)
                            with self.assertRaisesRegex(RuntimeError, "posee la conexión"):
                                async with b.router.lifespan_context(b):
                                    self.fail("B adquirió durante un cierre incompleto")
                            with self.assertRaisesRegex(RuntimeError, "no fue aceptada"):
                                memoria.guardar("posterior")
                            memoria.vincular_runtime(None)
                        else:
                            self.assertIsNone(memoria.runtime_actual())
                            self.assertFalse(hasattr(a.state, "runtime"))
                            if etapa != "antes":
                                async with b.router.lifespan_context(b):
                                    segundo = b.state.runtime
                                    self.assertIs(memoria.runtime_actual(), segundo)
                                self.assertEqual(intentos, [recuperado, segundo])
                                self.assertEqual(self.cerrar_sqlite.call_count, 2)
                            with self.assertRaisesRegex(RuntimeError, "cerrada"):
                                memoria.guardar("posterior")
                        conectar.assert_not_called()
                    finally:
                        liberar.set()

    async def test_interrupcion_de_confirmacion_recupera_el_ticket_sqlite(self):
        memoria = servidor.memoria
        for frontera in ("antes", "después", "revocación", "cierre"):
            with self.subTest(frontera=frontera), mock.patch.object(memoria, "_permitir_admision_previa", True):
                conexion = sqlite3.connect(":memory:", check_same_thread=False)
                conexion.execute("CREATE TABLE recuerdos (id INTEGER PRIMARY KEY, tipo, texto, embedding, creado)")
                self.addCleanup(conexion.close)
                self.addCleanup(memoria.vincular_runtime, None)
                error = KeyboardInterrupt(frontera)
                en_embedding = asyncio.Event()
                en_drenaje = asyncio.Event()
                liberar = threading.Event()
                loop = asyncio.get_running_loop()
                construidos = []
                construir = servidor._construir_runtime
                vincular = memoria.vincular_runtime
                admitir = MadelineRuntime.admitir
                finalizar = MadelineRuntime.finalizar
                fallo_revocacion = frontera == "revocación"

                def embedding(_texto):
                    loop.call_soon_threadsafe(en_embedding.set)
                    if not liberar.wait(5):
                        raise TimeoutError("consumidor sin liberar")
                    return None

                def construir_y_observar(*args):
                    runtime = construir(*args)
                    construidos.append(runtime)
                    drenar = runtime._drenar

                    async def observar(*args):
                        en_drenaje.set()
                        return await drenar(*args)

                    runtime._drenar = observar
                    return runtime

                def interrumpir_admision(runtime, recurso, nombre, **kwargs):
                    ticket = admitir(runtime, recurso, nombre, **kwargs)
                    if runtime is construidos[0] and kwargs.get("ticket") is not None:
                        raise error
                    return ticket

                def interrumpir_confirmacion(runtime):
                    vincular(runtime)
                    if runtime is construidos[0]:
                        estado = memoria._propiedad
                        self.assertIs(estado.runtime, runtime)
                        self.assertTrue(runtime.tiene_ticket(estado.ticket_previo))
                        vincular(runtime)
                        self.assertIs(memoria._propiedad, estado)
                        raise error

                def finalizar_ticket(runtime, ticket):
                    nonlocal fallo_revocacion
                    if fallo_revocacion and runtime is construidos[0]:
                        fallo_revocacion = False
                        raise OSError("revocación interrumpida")
                    finalizar(runtime, ticket)

                async def intentar_a(app):
                    try:
                        async with app.router.lifespan_context(app):
                            self.fail("A llegó a yield pese a la interrupción")
                    except KeyboardInterrupt as exc:
                        return exc

                a = FastAPI(lifespan=servidor.lifespan)
                b = FastAPI(lifespan=servidor.lifespan)
                self.cerrar_sqlite.reset_mock()
                self.cerrar_sqlite.side_effect = (
                    OSError("cierre físico fallido") if frontera == "cierre" else self.cerrar_memoria_real
                )
                if frontera in ("antes", "revocación"):
                    interrupcion = mock.patch.object(MadelineRuntime, "admitir", interrumpir_admision)
                else:
                    interrupcion = mock.patch.object(memoria, "vincular_runtime", interrumpir_confirmacion)
                with mock.patch.object(memoria, "_conexion", conexion), \
                     mock.patch.object(memoria, "_embedding", side_effect=embedding), \
                     mock.patch.object(memoria.sqlite3, "connect", wraps=sqlite3.connect) as conectar, \
                     mock.patch.object(servidor, "_construir_runtime", side_effect=construir_y_observar), \
                     mock.patch.object(MadelineRuntime, "finalizar", finalizar_ticket), interrupcion:
                    trabajador = asyncio.create_task(asyncio.to_thread(memoria.guardar, "consumidor previo"))
                    try:
                        await asyncio.wait_for(en_embedding.wait(), 2)
                        arranque = asyncio.create_task(intentar_a(a))
                        if frontera == "antes":
                            self.assertIs(await asyncio.wait_for(arranque, 2), error)
                            self.assertFalse(hasattr(a.state, "runtime"))
                            self.assertIsNone(memoria.runtime_actual())
                            self.assertFalse(construidos[0]._pendientes("SQLite"))
                            contexto = b.router.lifespan_context(b)
                            await contexto.__aenter__()
                            cierre = asyncio.create_task(contexto.__aexit__(None, None, None))
                            propietario = b.state.runtime
                        else:
                            await asyncio.wait_for(en_drenaje.wait(), 2)
                            cierre = arranque
                            propietario = a.state.runtime
                            with self.assertRaisesRegex(RuntimeError, "posee la conexión"):
                                async with b.router.lifespan_context(b):
                                    self.fail("B adquirió mientras se recuperaba A")
                        await asyncio.wait_for(en_drenaje.wait(), 2)
                        self.assertIs(memoria.runtime_actual(), propietario)
                        self.assertEqual(len(propietario._pendientes("SQLite")), 1)
                        self.assertFalse(cierre.done())
                        self.cerrar_sqlite.assert_not_called()
                        liberar.set()
                        self.assertEqual(await asyncio.wait_for(trabajador, 2), "consumidor previo")
                        resultado = await asyncio.wait_for(cierre, 2)
                        if frontera != "antes":
                            self.assertIs(resultado, error)
                        self.assertFalse(propietario._pendientes("SQLite"))
                        if frontera == "revocación":
                            self.assertTrue(any("revocación interrumpida" in nota for nota in error.__notes__))
                        if frontera == "cierre":
                            self.assertTrue(any("INCOMPLETO" in nota and "SQLite" in nota for nota in error.__notes__))
                            self.assertFalse((await propietario.cerrar_runtime()).completo)
                            self.assertIs(memoria.runtime_actual(), propietario)
                            with self.assertRaisesRegex(RuntimeError, "no fue aceptada"):
                                memoria.guardar("posterior")
                        else:
                            self.cerrar_sqlite.assert_called_once()
                            self.assertFalse(hasattr(a.state, "runtime"))
                            self.assertIsNone(memoria.runtime_actual())
                            with self.assertRaisesRegex(RuntimeError, "cerrada"):
                                memoria.guardar("posterior")
                            if frontera != "antes":
                                async with b.router.lifespan_context(b):
                                    self.assertIs(memoria.runtime_actual(), b.state.runtime)
                            self.assertIsNone(memoria.runtime_actual())
                        conectar.assert_not_called()
                    finally:
                        liberar.set()

    async def test_publicacion_fallida_conserva_consumidores_para_el_siguiente_runtime(self):
        memoria = servidor.memoria
        for etapa in ("estado", "transferencia"):
            with self.subTest(etapa=etapa), mock.patch.object(memoria, "_permitir_admision_previa", True):
                conexion = sqlite3.connect(":memory:", check_same_thread=False)
                conexion.execute("CREATE TABLE recuerdos (id INTEGER PRIMARY KEY, tipo, texto, embedding, creado)")
                arrancar = threading.Event()
                en_embedding = [threading.Event() for _ in range(3)]
                continuar = [threading.Event() for _ in range(3)]
                admitir = MadelineRuntime.admitir

                def embedding(texto):
                    indice = int(texto)
                    en_embedding[indice].set()
                    if not continuar[indice].wait(5):
                        raise TimeoutError("embedding sin liberar")
                    return None

                def guardar(indice):
                    if not arrancar.wait(5):
                        raise TimeoutError("publicación sin iniciar")
                    return memoria.guardar(str(indice))

                class EstadoFallido:
                    def __setattr__(self, nombre, runtime):
                        super().__setattr__(nombre, runtime)
                        arrancar.set()
                        if not all(evento.wait(2) for evento in en_embedding):
                            raise TimeoutError("consumidores sin admitir")
                        if etapa == "estado":
                            raise ValueError("publicación fallida")

                    def __delattr__(self, nombre):
                        # El primer consumidor termina durante el rollback.
                        continuar[0].set()
                        trabajos[0].result(2)
                        super().__delattr__(nombre)

                def fallar_transferencia(runtime, recurso, nombre, **kwargs):
                    if recurso == "SQLite":
                        raise ValueError("publicación fallida")
                    return admitir(runtime, recurso, nombre, **kwargs)

                fallida = FastAPI(lifespan=servidor.lifespan)
                fallida.state = EstadoFallido()
                siguiente = FastAPI(lifespan=servidor.lifespan)
                self.cerrar_sqlite.reset_mock()
                self.cerrar_sqlite.side_effect = self.cerrar_memoria_real
                with mock.patch.object(memoria, "_conexion", conexion), \
                     mock.patch.object(memoria, "_embedding", side_effect=embedding), \
                     mock.patch.object(memoria.sqlite3, "connect", wraps=sqlite3.connect) as conectar, \
                     ThreadPoolExecutor(max_workers=3) as executor:
                    trabajos = [executor.submit(guardar, indice) for indice in range(3)]
                    try:
                        parche = (mock.patch.object(MadelineRuntime, "admitir", fallar_transferencia)
                                  if etapa == "transferencia" else nullcontext())
                        with parche, self.assertRaisesRegex(ValueError, "publicación fallida"):
                            async with fallida.router.lifespan_context(fallida):
                                self.fail("A publicó pese al fallo")
                        self.assertFalse(hasattr(fallida.state, "runtime"))
                        self.assertIsNone(memoria._runtime)
                        contexto = siguiente.router.lifespan_context(siguiente)
                        await contexto.__aenter__()
                        runtime = siguiente.state.runtime
                        self.assertEqual(len(runtime._pendientes("SQLite")), 1)
                        en_drenaje = asyncio.Event()
                        drenar = runtime._drenar

                        async def observar(*args):
                            en_drenaje.set()
                            return await drenar(*args)

                        with mock.patch.object(runtime, "_drenar", side_effect=observar):
                            salida = asyncio.create_task(contexto.__aexit__(None, None, None))
                            await asyncio.wait_for(en_drenaje.wait(), 2)
                            self.assertFalse(salida.done())
                            self.cerrar_sqlite.assert_not_called()
                            continuar[2].set()
                            self.assertEqual(await asyncio.wait_for(asyncio.wrap_future(trabajos[2]), 2), "2")
                            self.assertEqual(len(runtime._pendientes("SQLite")), 1)
                            self.assertFalse(salida.done())
                            self.cerrar_sqlite.assert_not_called()
                            continuar[1].set()
                            self.assertEqual(await asyncio.wait_for(asyncio.wrap_future(trabajos[1]), 2), "1")
                            await asyncio.wait_for(salida, 2)
                        self.assertTrue((await runtime.cerrar_runtime()).completo)
                        self.cerrar_sqlite.assert_called_once()
                        self.assertIsNone(memoria._conexion)
                        with self.assertRaisesRegex(RuntimeError, "cerrada"):
                            memoria.guardar("posterior")
                        conectar.assert_not_called()
                    finally:
                        arrancar.set()
                        for evento in continuar:
                            evento.set()
                conexion.close()

    async def test_resolucion_async_procesa_control_y_cancelacion_con_mutex_ocupado(self):
        loop = asyncio.get_running_loop()
        retenido = threading.Event()
        cancelar = threading.Event()
        liberar = threading.Event()
        control = asyncio.Event()

        def retener():
            with servidor._lock_proveedores:
                retenido.set()
                if not cancelar.wait(3):
                    raise TimeoutError("resolución no solicitada")
                loop.call_soon_threadsafe(control.set)
                loop.call_soon_threadsafe(consumidor.cancel)
                if not liberar.wait(3):
                    raise TimeoutError("mutex sin liberar")

        with ThreadPoolExecutor(max_workers=1) as executor, \
             mock.patch.object(servidor, "_crear_proveedores") as crear, \
             mock.patch.object(servidor, "_llm_inyectado", None):
            a = executor.submit(retener)
            try:
                self.assertTrue(await asyncio.to_thread(retenido.wait, 2))
                consumidor = asyncio.create_task(servidor.obtener_llm_provider_async())
                loop.call_soon(cancelar.set)
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(consumidor, 2)
                self.assertTrue(control.is_set())
                self.assertFalse(a.done())
                self.assertFalse(servidor._lock_proveedores._esperando)
            finally:
                cancelar.set()
                liberar.set()
            await asyncio.wait_for(asyncio.wrap_future(a), 2)
            crear.assert_not_called()
            self.assertIsNone(servidor.memoria._runtime)

    def test_retiro_elimina_waiter_del_loop_cerrado_y_despierta_otro(self):
        bloqueo = servidor._BloqueoPublicacion()
        loop_b = asyncio.new_event_loop()
        loop_c = asyncio.new_event_loop()
        adquisiciones = []

        async def entrar(nombre):
            async with bloqueo:
                adquisiciones.append(nombre)

        with bloqueo:
            b = loop_b.create_task(entrar("B"))
            loop_b.run_until_complete(asyncio.sleep(0))
            c = loop_c.create_task(entrar("C"))
            loop_c.run_until_complete(asyncio.sleep(0))
            self.assertEqual(len(bloqueo._esperando), 2)
            b.cancel()
            # Este caso fuerza un cierre sin dejar que el task procese cancel().
            b._log_destroy_pending = False
            loop_b.close()
        try:
            self.assertTrue(all(not futuro.get_loop().is_closed() for futuro in bloqueo._esperando))
            loop_c.run_until_complete(asyncio.wait_for(c, 2))
            self.assertEqual(adquisiciones, ["C"])
            self.assertFalse(bloqueo._esperando)
        finally:
            b.get_coro().close()
            if not c.done():
                c.cancel()
                loop_c.run_until_complete(asyncio.gather(c, return_exceptions=True))
            loop_c.close()

    async def test_memoria_admite_antes_del_embedding_y_no_reabre_despues_del_cierre(self):
        for previa in (True, False):
            with self.subTest(previa=previa):
                conexion = sqlite3.connect(":memory:", check_same_thread=False)
                conexion.execute("CREATE TABLE recuerdos (id INTEGER PRIMARY KEY, tipo, texto, embedding, creado)")
                eventos = []
                iniciado, liberar = threading.Event(), threading.Event()
                reloj = asyncio.get_running_loop()
                en_embedding = asyncio.Event()
                en_drenaje = asyncio.Event()
                self.cerrar_sqlite.side_effect = lambda: (
                    eventos.append("cierre"), self.cerrar_memoria_real()
                )

                def embedding(texto, consulta=False):
                    if texto != "admitida":
                        self.fail("Un trabajo rechazado llegó al embedding")
                    iniciado.set()
                    reloj.call_soon_threadsafe(en_embedding.set)
                    if not liberar.wait(3):
                        raise TimeoutError("embedding bloqueado")
                    eventos.append("embedding")
                    return None

                with mock.patch.object(servidor.memoria, "_permitir_admision_previa", True), \
                     mock.patch.object(servidor.memoria, "_conexion", conexion), \
                     mock.patch.object(servidor.memoria, "_embedding", side_effect=embedding), \
                     mock.patch.object(servidor.memoria.sqlite3, "connect", wraps=sqlite3.connect) as conectar:
                    contexto = self.app.router.lifespan_context(self.app)
                    if not previa:
                        await contexto.__aenter__()
                    operacion = asyncio.create_task(asyncio.to_thread(servidor.memoria.guardar, "admitida"))
                    try:
                        await asyncio.wait_for(en_embedding.wait(), 2)
                        self.assertTrue(iniciado.is_set())
                        if previa:
                            self.assertIsNone(servidor.memoria._runtime)
                            await contexto.__aenter__()
                        runtime = self.app.state.runtime
                        self.assertEqual(len(runtime._pendientes("SQLite")), 1)
                        drenar = runtime._drenar

                        async def observar(*args):
                            en_drenaje.set()
                            return await drenar(*args)

                        with mock.patch.object(runtime, "_drenar", side_effect=observar):
                            salida = asyncio.create_task(contexto.__aexit__(None, None, None))
                            await asyncio.wait_for(en_drenaje.wait(), 2)
                            intentos = await asyncio.gather(*(
                                asyncio.to_thread(servidor.memoria.guardar, "rechazada") for _ in range(3)
                            ), return_exceptions=True)
                            self.assertTrue(all(isinstance(exc, RuntimeError) for exc in intentos))
                            self.assertFalse(salida.done())
                            self.assertEqual(eventos, [])
                    finally:
                        liberar.set()
                    self.assertEqual(await asyncio.wait_for(operacion, 2), "admitida")
                    await asyncio.wait_for(salida, 2)
                    self.assertEqual(eventos, ["embedding", "cierre"])
                    self.assertTrue((await runtime.cerrar_runtime()).completo)
                    with self.assertRaisesRegex(RuntimeError, "cerrada"):
                        servidor.memoria.guardar("después")
                    self.assertIsNone(servidor.memoria._conexion)
                    conectar.assert_not_called()

    async def test_espera_de_publicacion_cancelable_en_otro_loop(self):
        iniciando, continuar = threading.Event(), threading.Event()
        crear = servidor._crear_proveedores
        construidos = []

        def construir(**kwargs):
            construidos.append(threading.get_ident())
            iniciando.set()
            if not continuar.wait(3):
                raise TimeoutError("publicación bloqueada")
            return crear(**kwargs)

        async def ocupar():
            async with self.app.router.lifespan_context(self.app):
                pass

        segunda = FastAPI(lifespan=servidor.lifespan)

        async def iniciar_b():
            async with segunda.router.lifespan_context(segunda):
                self.fail("B publicó después de cancelarse")

        with mock.patch.object(servidor, "_crear_proveedores", side_effect=construir), \
             ThreadPoolExecutor(max_workers=1) as executor:
            a = executor.submit(asyncio.run, ocupar())
            try:
                self.assertTrue(await asyncio.to_thread(iniciando.wait, 2))
                cancelada_antes = asyncio.create_task(iniciar_b())
                cancelada_antes.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await cancelada_antes
                b = asyncio.create_task(iniciar_b())
                control = asyncio.Event()
                asyncio.get_running_loop().call_soon(control.set)
                await asyncio.wait_for(control.wait(), 2)
                self.assertFalse(b.done())
                self.assertEqual(len(servidor._lock_proveedores._esperando), 1)
                asyncio.get_running_loop().call_soon_threadsafe(b.cancel)
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(b, 2)
                self.assertFalse(continuar.is_set())
                self.assertFalse(servidor._lock_proveedores._esperando)
                self.assertFalse(hasattr(segunda.state, "runtime"))
            finally:
                continuar.set()
            await asyncio.wait_for(asyncio.wrap_future(a), 3)
        self.assertEqual(len(construidos), 1)
        self.assert_retirado()

    async def test_retiro_despierta_otro_loop_sin_borrar_al_nuevo_propietario(self):
        retirando, terminar = threading.Event(), threading.Event()
        retirar = servidor.memoria.retirar_runtime
        propietarios = []

        def retirar_bloqueado(runtime):
            if runtime is propietarios[0]:
                retirando.set()
                if not terminar.wait(3):
                    raise TimeoutError("retiro bloqueado")
            retirar(runtime)

        async def ocupar():
            async with self.app.router.lifespan_context(self.app):
                propietarios.append(self.app.state.runtime)

        segunda = FastAPI(lifespan=servidor.lifespan)
        publicado = asyncio.Event()
        terminar_b = asyncio.Event()

        async def siguiente():
            async with segunda.router.lifespan_context(segunda):
                propietarios.append(segunda.state.runtime)
                publicado.set()
                await terminar_b.wait()

        with mock.patch.object(servidor.memoria, "retirar_runtime", side_effect=retirar_bloqueado), \
             ThreadPoolExecutor(max_workers=1) as executor:
            a = executor.submit(asyncio.run, ocupar())
            self.assertTrue(await asyncio.to_thread(retirando.wait, 2))
            b = asyncio.create_task(siguiente())
            try:
                await asyncio.sleep(0)
                self.assertFalse(publicado.is_set())
                self.assertEqual(len(servidor._lock_proveedores._esperando), 1)
                self.assertIs(servidor.memoria._runtime, propietarios[0])
                terminar.set()
                await asyncio.wait_for(publicado.wait(), 2)
                await asyncio.wait_for(asyncio.wrap_future(a), 2)
                servidor._retirar_runtime_lifespan(self.app, propietarios[0])
                self.assertIs(servidor.memoria._runtime, propietarios[1])
                self.assertIs(segunda.state.runtime, propietarios[1])
            finally:
                terminar.set()
                terminar_b.set()
            await asyncio.wait_for(b, 2)
        self.assertEqual(len(propietarios), 2)
        self.assertIsNone(servidor.memoria._runtime)

    async def test_cancelacion_al_adquirir_publicar_y_retirar_no_abandona_propiedad(self):
        for fase in ("adquirir", "publicar", "retirar"):
            with self.subTest(fase=fase):
                app = FastAPI(lifespan=servidor.lifespan)
                iniciar = servidor._iniciar_runtime
                vincular = servidor.memoria.vincular_runtime
                retirar = servidor.memoria.retirar_runtime
                destino = None

                def iniciar_luego_cancelar(aplicacion, **kwargs):
                    destino.cancel()
                    return iniciar(aplicacion, **kwargs)

                def publicar_luego_cancelar(runtime):
                    vincular(runtime)
                    destino.cancel()

                def retirar_luego_cancelar(runtime):
                    destino.cancel()
                    retirar(runtime)

                async def servir():
                    nonlocal destino
                    destino = asyncio.current_task()
                    async with app.router.lifespan_context(app):
                        await asyncio.sleep(0)

                if fase == "adquirir":
                    parche = mock.patch.object(servidor, "_iniciar_runtime", side_effect=iniciar_luego_cancelar)
                elif fase == "publicar":
                    parche = mock.patch.object(servidor.memoria, "vincular_runtime",
                                               side_effect=publicar_luego_cancelar)
                else:
                    parche = mock.patch.object(servidor.memoria, "retirar_runtime",
                                               side_effect=retirar_luego_cancelar)
                with parche, self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(servir(), 3)
                self.assertIsNone(servidor.memoria._runtime)
                self.assertFalse(hasattr(app.state, "runtime"))

    async def test_sqlite_tiene_un_propietario_entre_dos_aplicaciones(self):
        segunda = FastAPI(lifespan=servidor.lifespan)
        conexion = sqlite3.connect(":memory:", check_same_thread=False)
        cierres = []
        self.addCleanup(conexion.close)
        self.enterContext(mock.patch.object(servidor.memoria, "_conexion", conexion))
        self.enterContext(mock.patch.object(servidor.memoria, "_cache", None))

        def cerrar():
            cierres.append("SQLite")
            self.cerrar_memoria_real()

        self.cerrar_sqlite.side_effect = cerrar
        contexto = self.app.router.lifespan_context(self.app)
        await contexto.__aenter__()
        anterior = self.app.state.runtime
        ticket = anterior.admitir("SQLite", "lector de A")
        try:
            with mock.patch.object(servidor, "_crear_proveedores", wraps=servidor._crear_proveedores) as crear:
                with self.assertRaisesRegex(RuntimeError, "posee la conexión SQLite"):
                    async with segunda.router.lifespan_context(segunda):
                        self.fail("B adquirió SQLite de A")
                crear.assert_not_called()
            self.assertFalse(hasattr(segunda.state, "runtime"))
            self.assertIs(servidor.memoria._runtime, anterior)
            self.assertEqual(conexion.execute("SELECT 1").fetchone(), (1,))

            esperando = asyncio.Event()
            drenar = anterior._drenar

            async def observar_drenaje(*args):
                esperando.set()
                return await drenar(*args)

            with mock.patch.object(anterior, "_drenar", side_effect=observar_drenaje):
                salida = asyncio.create_task(contexto.__aexit__(None, None, None))
                await asyncio.wait_for(esperando.wait(), 2)
                self.assertFalse(salida.done())
                self.assertEqual(cierres, [])
                self.assertEqual(conexion.execute("SELECT 2").fetchone(), (2,))
                with self.assertRaisesRegex(RuntimeError, "posee la conexión SQLite"):
                    async with segunda.router.lifespan_context(segunda):
                        self.fail("B adquirió SQLite durante el drenaje")
        finally:
            anterior.finalizar(ticket)
        await asyncio.wait_for(salida, 2)
        self.assertTrue((await anterior.cerrar_runtime()).completo)
        self.assertEqual(cierres, ["SQLite"])
        with self.assertRaises(sqlite3.ProgrammingError):
            conexion.execute("SELECT 3")
        self.assert_retirado()
        self.cerrar_sqlite.side_effect = None
        async with segunda.router.lifespan_context(segunda):
            nuevo = segunda.state.runtime
            self.assertIsNot(nuevo, anterior)
            self.assertIs(servidor.memoria._runtime, nuevo)

    async def test_incompleto_distingue_excepcion_del_llamador_y_del_cuerpo(self):
        for falla_cuerpo in (False, True):
            with self.subTest(falla_cuerpo=falla_cuerpo):
                app = FastAPI(lifespan=servidor.lifespan)
                error_externo = ValueError("error ya capturado")
                error_cuerpo = LookupError("error del cuerpo")
                self.cerrar_sqlite.side_effect = OSError("falló SQLite")
                try:
                    raise error_externo
                except ValueError:
                    esperado = LookupError if falla_cuerpo else RuntimeError
                    with self.assertRaises(esperado) as error:
                        async with app.router.lifespan_context(app):
                            anterior = app.state.runtime
                            if falla_cuerpo:
                                raise error_cuerpo
                if falla_cuerpo:
                    self.assertIs(error.exception, error_cuerpo)
                    self.assertTrue(any("incompleto" in nota for nota in error_cuerpo.__notes__))
                else:
                    self.assertIn("incompleto", str(error.exception))
                self.assertFalse(hasattr(error_externo, "__notes__"))
                self.assertFalse(await anterior._limpieza_tardia)
                self.assertFalse((await anterior.cerrar_runtime()).completo)
                self.assertIs(app.state.runtime, anterior)
                self.assertIs(servidor.memoria._runtime, anterior)
                self.cerrar_sqlite.assert_called_once()
                # Cada variante simula un proceso independiente.
                servidor.memoria.vincular_runtime(None)
                self.cerrar_sqlite.reset_mock()

    async def test_cancelar_teardown_espera_retiro_y_permite_otro_lifespan(self):
        contexto = self.app.router.lifespan_context(self.app)
        await contexto.__aenter__()
        anterior = self.app.state.runtime
        bloqueado, terminar = asyncio.Event(), asyncio.Event()

        async def cerrar_sqlite(_):
            bloqueado.set()
            await terminar.wait()
            self.cerrar_sqlite()
            return True

        anterior._cerrar_recursos["SQLite"] = cerrar_sqlite
        salida = asyncio.create_task(contexto.__aexit__(None, None, None))
        try:
            await asyncio.wait_for(bloqueado.wait(), 2)
            salida.cancel()
            await asyncio.sleep(0)
            self.assertFalse(salida.done())
            self.assertIs(self.app.state.runtime, anterior)
            self.assertIs(servidor.memoria._runtime, anterior)
            salida.cancel()
        finally:
            terminar.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(salida, 2)

        resultado = await anterior.cerrar_runtime()
        self.assertTrue(resultado.completo)
        self.cerrar_sqlite.assert_called_once()
        self.assert_retirado()
        async with self.app.router.lifespan_context(self.app):
            self.assertIsNot(self.app.state.runtime, anterior)
        self.assert_retirado()

    async def test_fallo_al_entrar_contexto_limpia_antes_de_propagar(self):
        error = ValueError("entrada fallida")
        bloqueado, terminar = asyncio.Event(), asyncio.Event()
        publicados = []

        async def cerrar_sqlite(_):
            bloqueado.set()
            await terminar.wait()
            self.cerrar_sqlite()
            return True

        @contextmanager
        def fallar_entrada():
            anterior = self.app.state.runtime
            publicados.append(anterior)
            anterior._cerrar_recursos["SQLite"] = cerrar_sqlite
            raise error
            yield

        async def servir():
            async with self.app.router.lifespan_context(self.app):
                self.fail("El lifespan llegó a yield pese a fallar su contexto")

        with mock.patch.object(MadelineRuntime, "observar_senales_del_servidor", side_effect=fallar_entrada):
            tarea = asyncio.create_task(servir())
            try:
                await asyncio.wait_for(bloqueado.wait(), 2)
                self.assertIs(self.app.state.runtime, publicados[0])
                self.assertIs(servidor.memoria._runtime, publicados[0])
                self.cerrar_sqlite.assert_not_called()
            finally:
                terminar.set()
            with self.assertRaises(ValueError) as exc:
                await asyncio.wait_for(tarea, 2)
        self.assertIs(exc.exception, error)
        self.assertTrue((await publicados[0].cerrar_runtime()).completo)
        self.cerrar_sqlite.assert_called_once()
        self.assert_retirado()
        async with self.app.router.lifespan_context(self.app):
            self.assertIsNot(self.app.state.runtime, publicados[0])
        self.assert_retirado()

    async def test_incompleto_conserva_referencias_hasta_limpieza_tardia_verificada(self):
        for sqlite_seguro in (True, False):
            with self.subTest(sqlite_seguro=sqlite_seguro):
                contexto = self.app.router.lifespan_context(self.app)
                await contexto.__aenter__()
                anterior = self.app.state.runtime
                reloj = [0.0]
                anterior.reloj = lambda: reloj[0]
                anterior._detener_ollama = mock.AsyncMock(return_value=True)
                anterior._revalidar_ollama = mock.AsyncMock(return_value=True)
                ticket = anterior.admitir("SQLite", "lector de prueba")
                if not sqlite_seguro:
                    anterior._cerrar_recursos["SQLite"] = mock.AsyncMock(side_effect=OSError("SQLite"))
                espera_drenaje = asyncio.Event()
                drenar = anterior._drenar

                async def observar_drenaje(*args):
                    espera_drenaje.set()
                    return await drenar(*args)

                with mock.patch.object(anterior, "_drenar", side_effect=observar_drenaje):
                    salida = asyncio.create_task(contexto.__aexit__(None, None, None))
                    await asyncio.wait_for(espera_drenaje.wait(), 2)
                    reloj[0] = 10
                    anterior._cambio.set()
                    with self.assertRaisesRegex(RuntimeError, "incompleto"):
                        await asyncio.wait_for(salida, 2)
                resultado = await anterior.cerrar_runtime()
                self.assertFalse(resultado.completo)
                self.assertIs(self.app.state.runtime, anterior)
                self.assertIs(servidor.memoria._runtime, anterior)
                segunda = FastAPI(lifespan=servidor.lifespan)
                with self.assertRaisesRegex(RuntimeError, "posee la conexión SQLite"):
                    async with segunda.router.lifespan_context(segunda):
                        self.fail("B adquirió SQLite antes de la limpieza tardía")
                anterior.finalizar(ticket)

                self.assertEqual(await asyncio.wait_for(anterior._limpieza_tardia, 2), sqlite_seguro)
                self.assertIs(await anterior.cerrar_runtime(), resultado)
                self.assertFalse(resultado.completo)
                if sqlite_seguro:
                    self.assert_retirado()
                    self.cerrar_sqlite.assert_called_once()
                    async with segunda.router.lifespan_context(segunda):
                        nuevo = segunda.state.runtime
                        self.assertIs(servidor.memoria._runtime, nuevo)
                        servidor._retirar_runtime_lifespan(self.app, anterior)
                        self.assertIs(servidor.memoria._runtime, nuevo)
                        self.assertIs(segunda.state.runtime, nuevo)
                    self.cerrar_sqlite.reset_mock()
                else:
                    self.assertIs(self.app.state.runtime, anterior)
                    self.assertIs(servidor.memoria._runtime, anterior)
                    self.cerrar_sqlite.assert_not_called()

    async def test_retirar_runtime_comprueba_identidad_y_admite_repeticion(self):
        anterior, nuevo = object(), object()
        self.app.state.runtime = nuevo
        servidor.memoria.vincular_runtime(anterior)
        servidor._retirar_runtime_lifespan(self.app, anterior)
        self.assertIs(self.app.state.runtime, nuevo)
        self.assertIsNone(servidor.memoria._runtime)
        servidor.memoria.vincular_runtime(nuevo)
        servidor._retirar_runtime_lifespan(self.app, anterior)
        servidor._retirar_runtime_lifespan(self.app, anterior)
        self.assertIs(self.app.state.runtime, nuevo)
        self.assertIs(servidor.memoria._runtime, nuevo)

    async def test_limpieza_tardia_con_mutex_ocupado_programa_y_completa_retiro_lifespan(self):
        contexto = self.app.router.lifespan_context(self.app)
        await contexto.__aenter__()
        anterior = self.app.state.runtime
        reloj = [0.0]
        anterior.reloj = lambda: reloj[0]
        anterior._detener_ollama = mock.AsyncMock(return_value=True)
        anterior._revalidar_ollama = mock.AsyncMock(return_value=True)
        ticket = anterior.admitir("SQLite", "lector de prueba")
        espera_drenaje = asyncio.Event()
        drenar = anterior._drenar

        async def observar_drenaje(*args):
            espera_drenaje.set()
            return await drenar(*args)

        with mock.patch.object(anterior, "_drenar", side_effect=observar_drenaje):
            salida = asyncio.create_task(contexto.__aexit__(None, None, None))
            await asyncio.wait_for(espera_drenaje.wait(), 2)
            reloj[0] = 10
            anterior._cambio.set()
            with self.assertRaisesRegex(RuntimeError, "incompleto"):
                await asyncio.wait_for(salida, 2)

        self.assertIs(self.app.state.runtime, anterior)
        self.assertIs(servidor.memoria._runtime, anterior)
        self.assertIsNone(anterior._retiro_lifespan)

        with servidor._lock_proveedores:
            anterior.finalizar(ticket)
            self.assertTrue(await asyncio.wait_for(anterior._limpieza_tardia, 2))
            await asyncio.sleep(0)
            self.assertIsNotNone(anterior._retiro_lifespan)
            self.assertFalse(anterior._retiro_lifespan.done())
            self.assertIs(self.app.state.runtime, anterior)
            self.assertIs(servidor.memoria._runtime, anterior)

        await asyncio.wait_for(anterior._retiro_lifespan, 2)
        self.assert_retirado()
        self.cerrar_sqlite.assert_called_once()

        segunda = FastAPI(lifespan=servidor.lifespan)
        async with segunda.router.lifespan_context(segunda):
            nuevo = segunda.state.runtime
            self.assertIs(servidor.memoria._runtime, nuevo)
            self.assertIs(segunda.state.runtime, nuevo)
        self.cerrar_sqlite.reset_mock()

    async def test_vincular_con_fallo_tras_confirmar_asigna_runtime_al_cliente_groq(self):
        vincular_real = servidor.memoria.vincular_runtime
        cerrar_real = MadelineRuntime.cerrar_runtime
        for modo, clave_anterior, clave_nueva in (
            ("adopcion", "clave-compartida", "clave-compartida"),
            ("reemplazo", "clave-anterior", "clave-nueva"),
        ):
            with self.subTest(modo=modo):
                with mock.patch.dict(os.environ, {"GROQ_API_KEY": clave_anterior}):
                    os.environ.pop("MADELINE_LLM_PROVIDER", None)
                    previos = servidor._crear_proveedores(
                        configuracion=servidor.ConfiguracionProveedores.desde_entorno()
                    )
                anterior = previos.cliente_groq
                self.addCleanup(anterior.close)
                self.addCleanup(setattr, servidor, "_proveedores_compatibles", None)
                servidor._proveedores_compatibles = previos
                publicados = []
                estado_en_cierre = {}
                fallo = RuntimeError(f"fallo tras confirmar ({modo})")

                def vincular_y_fallar(rt):
                    publicados.append(rt)
                    vincular_real(rt)
                    raise fallo

                async def observar_cierre(self_rt, *, apagado_servidor=False):
                    if self_rt in publicados:
                        prestamos = self_rt.proveedores.cliente_groq._prestamos_madeline
                        estado_en_cierre["runtime"] = prestamos._runtime
                        estado_en_cierre["transfiriendo"] = prestamos._transfiriendo
                        estado_en_cierre["sellado"] = prestamos._sellado
                        if modo == "reemplazo":
                            estado_en_cierre["anterior_sellado"] = anterior._prestamos_madeline._sellado
                    return await cerrar_real(self_rt, apagado_servidor=apagado_servidor)

                with mock.patch.dict(os.environ, {"GROQ_API_KEY": clave_nueva}):
                    os.environ.pop("MADELINE_LLM_PROVIDER", None)
                    with mock.patch.object(servidor.memoria, "vincular_runtime", side_effect=vincular_y_fallar), \
                         mock.patch.object(MadelineRuntime, "cerrar_runtime", autospec=True,
                                           side_effect=observar_cierre):
                        with self.assertRaises(RuntimeError) as exc:
                            async with self.app.router.lifespan_context(self.app):
                                self.fail("El lifespan completó entrada tras fallar vincular_runtime")

                self.assertIs(exc.exception, fallo)
                self.assertEqual(len(publicados), 1)
                rt = publicados[0]
                cliente_confirmado = rt.proveedores.cliente_groq
                self.assertIsNotNone(cliente_confirmado)
                if modo == "adopcion":
                    self.assertIs(cliente_confirmado, anterior)
                else:
                    self.assertIsNot(cliente_confirmado, anterior)
                    self.assertTrue(estado_en_cierre["anterior_sellado"])
                self.assertIs(estado_en_cierre["runtime"], rt)
                self.assertFalse(estado_en_cierre["transfiriendo"])
                self.assertFalse(estado_en_cierre["sellado"])
                self.assert_retirado()

                with mock.patch.dict(os.environ, {"GROQ_API_KEY": clave_nueva}):
                    os.environ.pop("MADELINE_LLM_PROVIDER", None)
                    async with self.app.router.lifespan_context(self.app):
                        self.assertIsNot(self.app.state.runtime, rt)
                self.assert_retirado()

    async def test_liberar_bloqueo_despierta_demas_waiters_si_uno_falla(self):
        bloqueo = servidor._BloqueoPublicacion()
        loop = asyncio.get_running_loop()
        primero = loop.create_future()
        segundo = loop.create_future()
        error = RuntimeError("fallo al despertar waiter")
        identidad = object()
        bloqueo._propietario = identidad
        bloqueo._esperando.update((primero, segundo))
        call_real = loop.call_soon_threadsafe
        llamadas = []

        def fallar_el_primero(callback, *args):
            llamadas.append(args[0])
            if len(llamadas) == 1:
                raise error
            return call_real(callback, *args)

        with mock.patch.object(loop, "call_soon_threadsafe", side_effect=fallar_el_primero):
            with self.assertRaises(RuntimeError) as exc:
                bloqueo._liberar(identidad)

        self.assertIs(exc.exception, error)
        self.assertEqual(len(llamadas), 2)
        fallido, despertado = llamadas
        self.assertFalse(fallido.done())
        self.assertIsNone(await asyncio.wait_for(despertado, 1))
        self.assertIsNone(bloqueo._propietario)
        self.assertEqual(bloqueo._esperando, set())

    async def test_lifespan_normal_publica_y_retira_una_vez(self):
        eventos = []

        @contextmanager
        def observar():
            publicado = self.app.state.runtime
            eventos.append("entrada")
            try:
                yield
            finally:
                self.assertIs(self.app.state.runtime, publicado)
                self.cerrar_sqlite.assert_called_once()
                eventos.append("salida")

        with mock.patch.object(MadelineRuntime, "observar_senales_del_servidor", side_effect=observar):
            async with self.app.router.lifespan_context(self.app):
                runtime = self.app.state.runtime
                self.assertIs(servidor.memoria._runtime, runtime)
                self.cerrar_sqlite.assert_not_called()
                self.assertEqual(eventos, ["entrada"])
        self.assertEqual(eventos, ["entrada", "salida"])
        self.assert_retirado()
        self.assertTrue((await runtime.cerrar_runtime()).completo)
        self.cerrar_sqlite.assert_called_once()


class TestSeleccionRuntime(unittest.TestCase):
    def test_groq_predeterminado_comparte_cliente_y_proveedor_con_vision(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test"}):
            os.environ.pop("MADELINE_LLM_PROVIDER", None)
            with TestClient(servidor.app):
                runtime = servidor.app.state.runtime
                self.assertEqual(servidor.obtener_llm_provider().nombre, "groq")
                self.assertIs(servidor.obtener_vision_provider(), servidor.obtener_llm_provider())
                self.assertIs(servidor.client, runtime.proveedores.cliente_groq)
                self.assertIsNone(runtime._detener_ollama)
            self.assertFalse(hasattr(servidor.app.state, "runtime"))

    def test_ollama_sin_clave_inicia_y_groq_falla_en_sus_modalidades(self):
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "ollama"}):
            os.environ.pop("GROQ_API_KEY", None)
            with TestClient(servidor.app, client=("127.0.0.1", 50000)) as cliente:
                conversacion = servidor.obtener_llm_provider()
                self.assertEqual(conversacion.nombre, "ollama")
                self.assertEqual(servidor.obtener_vision_provider().nombre, "groq")
                self.assertIsNone(conversacion.server_manager._unit_name)
                with mock.patch.object(servidor, "tomar_captura") as captura:
                    resultado = asyncio.run(servidor.analizar_pantalla("¿Qué hay?"))
                captura.assert_not_called()
                self.assertIn("GROQ_API_KEY", resultado.mensaje)
                with mock.patch.object(servidor, "interrumpir_voz_pc"):
                    respuesta = cliente.post("/comando_audio?origen=telefono",
                                            files={"audio": ("audio.wav", b"audio", "audio/wav")})
                self.assertEqual(respuesta.status_code, 500)
                self.assertIn("GROQ_API_KEY", respuesta.json()["detail"])
                self.assertIsNone(conversacion.server_manager._unit_name)

    def test_seleccion_local_no_modifica_fallback_y_respeta_juego(self):
        gestor = ResourceManager(fallback_habilitado=False, perfil_inicial="JUEGO",
                                 lector_ventana_activa=lambda: None)
        proveedor = servidor.crear_proveedor_llm("ollama", resource_manager=gestor, register_atexit=False)
        self.assertFalse(gestor.es_fallback_habilitado())
        self.assertEqual(gestor.evaluar_admision().motivo, MotivoDecision.FALLBACK_DESHABILITADO)
        self.assertEqual(gestor.evaluar_continuidad(seleccion_explicita=True).motivo,
                         MotivoDecision.PERFIL_JUEGO)
        with self.assertRaisesRegex(servidor.LLMError, "PERFIL_JUEGO"):
            proveedor._evaluar_admision_recursos()

    def test_resumen_usa_modelo_del_proveedor_y_no_conmuta_tras_fallar(self):
        proveedor = mock.Mock()
        proveedor.nombre = "ollama"
        proveedor.generar_respuesta = mock.AsyncMock(
            side_effect=[LLMResponse(texto="Resultado local"), LLMConnectionError("sin servicio")]
        )
        with mock.patch.object(servidor, "obtener_llm_provider_async", return_value=proveedor) as elegir:
            respuesta = asyncio.run(servidor.resumir_busqueda("consulta", "resultados\n1. Alternativa"))
            degradada = asyncio.run(servidor.resumir_busqueda("consulta", "resultados\n1. Alternativa"))
        self.assertEqual(respuesta, "Resultado local")
        self.assertEqual(degradada, "Esto es lo que encontré: Alternativa")
        self.assertEqual(elegir.call_count, 2)
        for llamada in proveedor.generar_respuesta.await_args_list:
            self.assertIsNone(llamada.args[0].model)

    def test_groq_sin_clave_falla_al_iniciar_lifespan(self):
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq"}):
            os.environ.pop("GROQ_API_KEY", None)
            with self.assertRaisesRegex(servidor.LLMConfigurationError, "GROQ_API_KEY"):
                with TestClient(servidor.app):
                    self.fail("Inició conversación Groq sin credencial")
        self.assertFalse(hasattr(servidor.app.state, "runtime"))

    def test_ollama_sin_lifespan_no_crea_un_segundo_propietario(self):
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "ollama"}), \
             mock.patch.object(servidor, "crear_proveedor_llm") as fabrica:
            with self.assertRaisesRegex(servidor.LLMConfigurationError, "ciclo de vida"):
                servidor.obtener_llm_provider()
        fabrica.assert_not_called()

    def test_presupuestos_invalidos(self):
        with self.assertRaises(ValueError):
            PresupuestoCierre(drenaje=30, ollama=30)
        with self.assertRaises(ValueError):
            PresupuestoCierre(ollama=float("nan"))

    def test_ollama_con_clave_groq_mantiene_vision_y_stt_en_groq_e_inyeccion_vision(self):
        doble = mock.Mock(nombre="doble")
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "ollama", "GROQ_API_KEY": "test"}):
            with TestClient(servidor.app):
                runtime = servidor.app.state.runtime
                self.assertEqual(runtime.proveedores.conversacion.nombre, "ollama")
                self.assertEqual(runtime.proveedores.vision.nombre, "groq")
                self.assertIsNot(runtime.proveedores.vision, runtime.proveedores.conversacion)
                self.assertIs(runtime.proveedores.vision._client, runtime.proveedores.cliente_groq)
                self.assertEqual(runtime.proveedores.stt.nombre, "groq")
                self.assertIs(runtime.proveedores.stt._client, runtime.proveedores.cliente_groq)
                with mock.patch.object(servidor, "_llm_inyectado", None):
                    servidor.fijar_llm_provider(doble)
                    self.assertIs(servidor._llm_inyectado, doble)
                    self.assertIs(servidor.obtener_vision_provider(), runtime.proveedores.vision)
                    self.assertIsNot(servidor.obtener_vision_provider(), doble)
            self.assertFalse(hasattr(servidor.app.state, "runtime"))

        previo_compat = servidor._proveedores_compatibles
        try:
            with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "test"}):
                with mock.patch.object(servidor, "_llm_inyectado", None):
                    servidor.fijar_llm_provider(doble)
                    self.assertIs(servidor.obtener_vision_provider(), doble)
        finally:
            actual_compat = servidor._proveedores_compatibles
            if actual_compat is not previo_compat:
                if actual_compat is not None and actual_compat.cliente_groq is not None:
                    actual_compat.cliente_groq.close()
                servidor._proveedores_compatibles = previo_compat


class TestCierreRuntime(unittest.IsolatedAsyncioTestCase):
    async def test_cierre_normal_invalida_reinicio_antes_de_lifespan(self):
        delegado = mock.Mock()
        senales = {signal.SIGINT: delegado, signal.SIGTERM: delegado}

        def registrar(numero, manejador):
            senales[numero] = manejador

        runtime = MadelineRuntime(PresupuestoCierre())
        reemplazar = mock.Mock()
        with mock.patch("core.runtime.signal.getsignal", side_effect=senales.__getitem__), \
             mock.patch("core.runtime.signal.signal", side_effect=registrar):
            with runtime.observar_senales_del_servidor():
                self.assertTrue(runtime.programar_reinicio(reemplazar, demora=0))
                senales[signal.SIGTERM](signal.SIGTERM, None)
                await runtime.cerrar_runtime()
                await asyncio.sleep(0)
                reemplazar.assert_not_called()
            self.assertIs(senales[signal.SIGTERM], delegado)
        delegado.assert_called_once_with(signal.SIGTERM, None)

    async def test_cierre_compartido_y_cancelacion_del_esperador(self):
        entro = asyncio.Event()
        continuar = asyncio.Event()

        async def detener(_plazo):
            entro.set()
            await continuar.wait()
            return True

        cierre = mock.AsyncMock(side_effect=detener)
        runtime = MadelineRuntime(PresupuestoCierre(), detener_ollama=cierre)
        uno = asyncio.create_task(runtime.cerrar_runtime())
        await entro.wait()
        dos = asyncio.create_task(runtime.cerrar_runtime(apagado_servidor=True))
        uno.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await uno
        continuar.set()
        resultado = await dos
        self.assertTrue(resultado.completo)
        self.assertIs(resultado, await runtime.cerrar_runtime())
        self.assertTrue(runtime.apagado_servidor)
        cierre.assert_awaited_once()
        with self.assertRaisesRegex(RuntimeError, "cerrando"):
            runtime.admitir("SQLite", "escritura nueva")

    async def test_plazos_no_trasladan_tiempo_sobrante(self):
        ahora = 20.0
        detener = mock.AsyncMock(return_value=True)
        cerrar = mock.AsyncMock(return_value=True)
        runtime = MadelineRuntime(PresupuestoCierre(), reloj=lambda: ahora,
                                   detener_ollama=detener, cerrar_recursos={"SQLite": cerrar})
        self.assertTrue((await runtime.cerrar_runtime()).completo)
        detener.assert_awaited_once_with(36.0)
        cerrar.assert_awaited_once_with(22.0)

    async def test_incompleto_conserva_hilo_y_limpia_sin_autorizar_execv(self):
        cronometro = [0.0]
        empezo = threading.Event()
        liberar = threading.Event()
        cerrado = asyncio.Event()

        def trabajar():
            empezo.set()
            liberar.wait(5)

        async def cerrar_sqlite(_plazo):
            cerrado.set()
            return True

        cerrar = mock.AsyncMock(side_effect=cerrar_sqlite)
        runtime = MadelineRuntime(PresupuestoCierre(), reloj=lambda: cronometro[0],
                                   cerrar_recursos={"SQLite": cerrar})
        solicitante = asyncio.create_task(runtime.ejecutar("SQLite", "escritura",
                                                           ejecutar_en_hilo, trabajar))
        try:
            self.assertTrue(await asyncio.to_thread(empezo.wait, 2))
            solicitante.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await solicitante
            reiniciar = mock.Mock()
            self.assertTrue(runtime.programar_reinicio(reiniciar, demora=0))
            while runtime._cierre is None:
                await asyncio.sleep(0)
            cronometro[0] = 100
            # Admite que el cierre ya esté esperando la señal de un trabajador.
            runtime._cambio.set()
            resultado = await asyncio.wait_for(runtime.cerrar_runtime(), 2)
            self.assertFalse(resultado.completo)
            self.assertTrue(any("escritura" in pendiente for pendiente in resultado.pendientes))
            cerrar.assert_not_awaited()
            reiniciar.assert_not_called()
            liberar.set()
            await asyncio.wait_for(cerrado.wait(), 2)
            await runtime._limpieza_tardia
            self.assertIs(resultado, await runtime.cerrar_runtime())
            cerrar.assert_awaited_once()
            reiniciar.assert_not_called()
        finally:
            liberar.set()

    async def test_execv_simulado_solamente_tras_detencion_verificada(self):
        for verificado in (True, False):
            with self.subTest(verificado=verificado):
                detener = mock.AsyncMock(return_value=verificado)
                runtime = MadelineRuntime(PresupuestoCierre(), detener_ollama=detener)
                reemplazar = mock.Mock()
                self.assertTrue(runtime.programar_reinicio(reemplazar, demora=0))
                self.assertFalse(runtime.programar_reinicio(reemplazar, demora=0))
                while runtime._cierre is None:
                    await asyncio.sleep(0)
                resultado = await runtime.cerrar_runtime()
                await asyncio.sleep(0)
                self.assertEqual(resultado.completo, verificado)
                self.assertEqual(reemplazar.call_count, int(verificado))
                if runtime._limpieza_tardia:
                    await runtime._limpieza_tardia

    async def test_detencion_tardia_no_reabre_el_cierre(self):
        reloj = [0.0]
        detener = mock.AsyncMock(return_value=True)
        runtime = MadelineRuntime(PresupuestoCierre(), detener_ollama=detener, reloj=lambda: reloj[0])
        ticket = runtime.admitir("ollama", "inferencia activa")
        espera = asyncio.create_task(runtime.cerrar_runtime())
        while runtime._cierre is None:
            await asyncio.sleep(0)
        reloj[0] = 40
        resultado = await espera
        self.assertFalse(resultado.completo)
        detener.assert_not_awaited()
        runtime.finalizar(ticket)
        await runtime._limpieza_tardia
        detener.assert_awaited_once_with(56)
        self.assertIs(resultado, await runtime.cerrar_runtime())
        self.assertFalse(runtime.programar_reinicio(mock.Mock(), demora=0))

    async def test_detencion_en_curso_solo_se_revalida(self):
        reloj = [0.0]
        termina = asyncio.Event()
        comenzo = asyncio.Event()

        async def detener(_plazo):
            comenzo.set()
            await termina.wait()
            return True

        detencion = mock.AsyncMock(side_effect=detener)
        revalidacion = mock.AsyncMock(return_value=True)
        fisico = mock.AsyncMock()
        transporte = httpx.MockTransport(lambda req: httpx.Response(200))
        transporte.aclose = fisico
        cliente = httpx.AsyncClient(transport=transporte)

        async def cerrar(_):
            await cliente.aclose()
            return True

        runtime = MadelineRuntime(
            PresupuestoCierre(), detener_ollama=detencion, revalidar_ollama=revalidacion,
            reloj=lambda: reloj[0], cerrar_recursos={"ollama_transporte": cerrar},
        )
        # Un timeout mínimo de espera con reloj lógico, sin dormir 16 s.
        espera = asyncio.create_task(runtime.cerrar_runtime())
        while runtime._cierre is None:
            await asyncio.sleep(0)
        reloj[0] = 25.99
        await comenzo.wait()
        resultado = await asyncio.wait_for(espera, 2)
        self.assertFalse(resultado.completo)
        self.assertIn("Ollama: detención sin verificar", resultado.pendientes)
        revalidacion.assert_not_awaited()
        self.assertFalse(cliente.is_closed)
        fisico.assert_not_awaited()
        termina.set()
        await runtime._limpieza_tardia
        detencion.assert_awaited_once()
        revalidacion.assert_awaited_once()
        self.assertTrue(cliente.is_closed)
        fisico.assert_awaited_once()
        self.assertIs(resultado, await runtime.cerrar_runtime())

    async def test_transporte_ollama_depende_de_prueba_positiva_y_drenaje(self):
        class Transporte(httpx.MockTransport):
            cierres = 0

            async def aclose(self):
                self.cierres += 1

        for caso in ("normal", "rechazada", "rechazo_final", "error", "consumidores"):
            with self.subTest(caso=caso):
                fisico = Transporte(lambda req: httpx.Response(200))
                cliente = httpx.AsyncClient(transport=fisico)
                independiente = mock.AsyncMock(return_value=True)
                sqlite = mock.AsyncMock(return_value=True)
                inicio_revalidacion = asyncio.Event()
                liberar_revalidacion = asyncio.Event()
                reloj = [0.0]

                async def detener(_plazo):
                    if caso == "error":
                        raise OSError("evidencia inaccesible")
                    return caso != "rechazada"

                async def revalidar(_plazo):
                    inicio_revalidacion.set()
                    if caso == "consumidores":
                        await liberar_revalidacion.wait()
                    return caso != "rechazo_final"

                async def cerrar(_plazo):
                    await cliente.aclose()
                    return True

                runtime = MadelineRuntime(
                    PresupuestoCierre(), detener_ollama=detener, revalidar_ollama=revalidar,
                    cerrar_recursos={"ollama_transporte": cerrar, "Groq": independiente, "SQLite": sqlite},
                    reloj=lambda: reloj[0],
                )
                if caso == "consumidores":
                    ollama = runtime.admitir("ollama", "inferencia")
                    lector = runtime.admitir("SQLite", "lectura")
                    espera = asyncio.create_task(runtime.cerrar_runtime())
                    while runtime._cierre is None:
                        await asyncio.sleep(0)
                    reloj[0] = 10
                    resultado = await espera
                    self.assertEqual(len(runtime._pendientes()), 2)
                    sqlite.assert_not_awaited()
                    self.assertFalse(cliente.is_closed)
                    runtime.finalizar(ollama)
                else:
                    resultado = await runtime.cerrar_runtime()

                if caso == "consumidores":
                    await asyncio.wait_for(inicio_revalidacion.wait(), 2)
                    self.assertEqual(fisico.cierres, 0)
                    self.assertFalse(cliente.is_closed)
                    self.assertIs(await runtime.cerrar_runtime(), resultado)
                    with self.assertRaises(RuntimeError):
                        runtime.admitir("ollama", "solicitud nueva")
                    repetida = asyncio.create_task(runtime._limpiar_despues())
                    if caso == "consumidores":
                        sqlite.assert_not_awaited()
                        self.assertEqual(len(runtime._pendientes("SQLite")), 1)
                        runtime.finalizar(lector)
                    liberar_revalidacion.set()
                    await asyncio.gather(runtime._limpieza_tardia, repetida)
                    self.assertIs(await runtime.cerrar_runtime(), resultado)

                if runtime._limpieza_tardia:
                    await runtime._limpieza_tardia
                if caso in ("rechazada", "error"):
                    self.assertFalse(inicio_revalidacion.is_set())
                seguro = caso in ("normal", "consumidores")
                self.assertEqual(fisico.cierres, int(seguro))
                self.assertEqual(cliente.is_closed, seguro)
                self.assertEqual(resultado.completo, caso == "normal")
                independiente.assert_awaited_once()
                sqlite.assert_awaited_once()
                if not seguro:
                    await cliente.aclose()

    async def test_timeout_de_detencion_iniciada_tarde_no_autoriza_cierre(self):
        for fin in ("exito", "error", "cancelacion"):
            with self.subTest(fin=fin):
                reloj = [0.0]
                inicio, liberar, vencio, observando = (asyncio.Event() for _ in range(4))
                eventos = []
                fisico = httpx.MockTransport(lambda req: httpx.Response(200))
                cierre_fisico = mock.AsyncMock(side_effect=lambda: eventos.append("HTTPX"))
                fisico.aclose = cierre_fisico
                cliente = httpx.AsyncClient(transport=fisico)

                async def detener(_):
                    eventos.append("detener")
                    inicio.set()
                    await liberar.wait()
                    if fin == "error":
                        raise OSError("detención fallida")
                    eventos.append("detención finalizada")
                    return True

                async def revalidar(_):
                    eventos.append("revalidar")
                    return True

                async def cerrar(_):
                    await cliente.aclose()
                    return True

                runtime = MadelineRuntime(
                    PresupuestoCierre(), detener_ollama=detener, revalidar_ollama=revalidar,
                    cerrar_recursos={"ollama_transporte": cerrar}, reloj=lambda: reloj[0],
                )
                ticket = runtime.admitir("ollama", "inferencia")
                espera = asyncio.create_task(runtime.cerrar_runtime())
                while runtime._cierre is None:
                    await asyncio.sleep(0)
                reloj[0] = 10
                resultado = await espera
                self.assertFalse(resultado.completo)
                self.assertEqual(runtime._pendientes("ollama"), (f"{ticket} ollama: inferencia",))
                self.assertNotIn("ollama", runtime._operaciones)
                wait = asyncio.wait

                async def vencer(tareas, **kwargs):
                    if runtime._operaciones.get("ollama") in tareas:
                        if kwargs.get("timeout") is not None and not vencio.is_set():
                            await inicio.wait()
                            vencio.set()
                            return set(), set(tareas)
                        observando.set()
                    return await wait(tareas, **kwargs)

                with mock.patch("core.runtime.asyncio.wait", side_effect=vencer):
                    runtime.finalizar(ticket)
                    await vencio.wait()
                    duplicada = asyncio.create_task(runtime._limpiar_despues())
                    await observando.wait()
                    self.assertEqual(eventos, ["detener"])
                    self.assertFalse(cliente.is_closed)
                    cierre_fisico.assert_not_awaited()
                    self.assertIs(resultado, await runtime.cerrar_runtime())
                    if fin == "cancelacion":
                        runtime._operaciones["ollama"].cancel()
                    else:
                        liberar.set()
                    await asyncio.gather(runtime._limpieza_tardia, duplicada)
                self.assertIs(resultado, await runtime.cerrar_runtime())
                with self.assertRaises(RuntimeError):
                    runtime.admitir("ollama", "otra inferencia")
                self.assertEqual(eventos.count("detener"), 1)
                if fin == "exito":
                    self.assertEqual(eventos, ["detener", "detención finalizada", "revalidar", "HTTPX"])
                    cierre_fisico.assert_awaited_once()
                else:
                    self.assertEqual(eventos, ["detener"])
                    self.assertFalse(cliente.is_closed)
                    await cliente.aclose()


class TestDetencionGestionada(unittest.TestCase):
    def test_plazo_y_propiedad_antes_de_detener(self):
        comando = mock.Mock()
        gestor = OllamaServerManager(command_runner=comando, register_atexit=False)
        gestor._unit_name = "madeline-ollama-11435-prueba.service"
        with mock.patch.object(gestor, "_verificar_propiedad_serializada", return_value=(False, "ajena")):
            self.assertFalse(gestor.detener(plazo=servidor.time.monotonic() + 1))
        comando.assert_not_called()

    def test_detencion_verificada_por_cgroup_kill_y_pidfd_sin_stopunit(self):
        import tempfile
        from services.llm.providers.ollama_lifecycle import CommandResult, EstadoProceso, RunnerHandle

        def crear_entorno(tmp_dir):
            cg_root = os.path.join(tmp_dir, "cgroup")
            cg_rel = "/user.slice/madeline-ollama-11435-k.service"
            cg_abs = os.path.join(cg_root, cg_rel.lstrip("/"))
            proc_root = os.path.join(tmp_dir, "proc")
            os.makedirs(cg_abs, exist_ok=True)
            os.makedirs(proc_root, exist_ok=True)
            procs_path = os.path.join(cg_abs, "cgroup.procs")
            events_path = os.path.join(cg_abs, "cgroup.events")
            kill_path = os.path.join(cg_abs, "cgroup.kill")
            with open(procs_path, "w", encoding="utf-8") as fh:
                fh.write("5000\n")
            with open(events_path, "w", encoding="utf-8") as fh:
                fh.write("populated 1\n")
            with open(kill_path, "wb") as fh:
                fh.write(b"")
            return cg_root, cg_rel, cg_abs, proc_root, procs_path, events_path, kill_path

        def cerrar_fd_seguro(fd):
            try:
                os.close(fd)
            except OSError:
                pass

        # Caso feliz: SIGTERM por pidfd no vacía aún el cgroup -> cgroup.kill recibe b"1" sin stop.
        with tempfile.TemporaryDirectory() as tmp_dir:
            cg_root, cg_rel, cg_abs, proc_root, procs_path, events_path, kill_path = crear_entorno(tmp_dir)
            st_raiz = os.stat(cg_root)
            st_cg = os.stat(cg_abs)
            st_kill = os.stat(kill_path)
            dup_fd = os.open(os.devnull, os.O_RDONLY)
            self.addCleanup(cerrar_fd_seguro, dup_fd)

            unidad = "madeline-ollama-11435-k.service"
            comandos = []
            senales = []
            kill_bytes = []
            terminado = [False]
            os_write_real = os.write

            def run_cmd(cmd, **kwargs):
                comandos.append(cmd[2])
                if terminado[0]:
                    salida = (
                        f"Id={unidad}\nLoadState=loaded\nActiveState=inactive\n"
                        f"SubState=dead\nMainPID=0\nControlGroup=\nInvocationID=inv-propia\n"
                    )
                else:
                    salida = (
                        f"Id={unidad}\nLoadState=loaded\nActiveState=active\n"
                        f"SubState=running\nMainPID=5000\nControlGroup={cg_rel}\nInvocationID=inv-propia\n"
                    )
                return CommandResult(0, salida, "")

            def signaler(fd, sig):
                senales.append((fd, sig))

            def write_spy(fd, data):
                st_fd = os.fstat(fd)
                if (st_fd.st_dev, st_fd.st_ino) == (st_kill.st_dev, st_kill.st_ino):
                    kill_bytes.append(data)
                    with open(procs_path, "w", encoding="utf-8") as fh:
                        fh.write("")
                    with open(events_path, "w", encoding="utf-8") as fh:
                        fh.write("populated 0\n")
                    terminado[0] = True
                return os_write_real(fd, data)

            gestor = OllamaServerManager(
                proc_root=proc_root,
                cgroup_root=cg_root,
                command_runner=run_cmd,
                pidfd_signaler=signaler,
                stop_timeout_s=0.5,
                register_atexit=False,
            )
            gestor._unit_name = unidad
            gestor._control_group = cg_rel
            gestor._main_pid = 5000
            gestor._main_starttime = 123456
            gestor._invocation_id = "inv-propia"
            gestor._inodo_socket_original = 777
            gestor._ultimo_inodo_socket = 777
            gestor._familia_socket = "tcp"
            gestor._identidad_raiz_cgroup = (st_raiz.st_dev, st_raiz.st_ino)
            gestor._identidad_cgroup = (st_cg.st_dev, st_cg.st_ino)
            gestor._runners = {5000: RunnerHandle(pid=5000, starttime=123456, pidfd=dup_fd, en_cgroup=True)}

            prefijo = "services.llm.providers.ollama_lifecycle."
            with mock.patch.object(gestor, "descubrir_runners"), \
                 mock.patch(prefijo + "os.write", side_effect=write_spy), \
                 mock.patch(prefijo + "parsear_stat_proc", return_value=mock.Mock(starttime=123456)), \
                 mock.patch(prefijo + "_verificar_proc_cgroup_pertenece", return_value=True), \
                 mock.patch(
                     prefijo + "_ping_pidfd_vivo",
                     side_effect=lambda _fd: EstadoProceso.MUERTO if terminado[0] else EstadoProceso.VIVO,
                 ), \
                 mock.patch(
                     prefijo + "inodo_socket_sigue_escuchando",
                     side_effect=lambda *a, **kw: False if terminado[0] else True,
                 ):
                self.assertTrue(gestor.detener())

            self.assertNotIn("stop", comandos)
            self.assertTrue(all(c == "show" for c in comandos), comandos)
            self.assertEqual(kill_bytes, [b"1"])
            self.assertIn((dup_fd, signal.SIGTERM), senales)
            self.assertIsNone(gestor.unit_name)
            self.assertFalse(gestor.coordinator.tiene_inferencia_sin_verificar())

        # Casos negativos: InvocationID distinto o identidad de cgroup cambiada.
        for motivo_neg in ("invocation_id", "cgroup_ino"):
            with self.subTest(caso=motivo_neg), tempfile.TemporaryDirectory() as tmp_dir:
                cg_root, cg_rel, cg_abs, proc_root, _p, _e, kill_path = crear_entorno(tmp_dir)
                st_raiz = os.stat(cg_root)
                st_cg = os.stat(cg_abs)
                st_kill = os.stat(kill_path)
                unidad = "madeline-ollama-11435-k.service"
                comandos = []
                kill_bytes = []
                os_write_real = os.write

                def run_cmd_neg(cmd, **kwargs):
                    comandos.append(cmd[2])
                    inv = "inv-otra" if motivo_neg == "invocation_id" else "inv-propia"
                    salida = (
                        f"Id={unidad}\nLoadState=loaded\nActiveState=active\n"
                        f"SubState=running\nMainPID=5000\nControlGroup={cg_rel}\nInvocationID={inv}\n"
                    )
                    return CommandResult(0, salida, "")

                def write_spy_neg(fd, data):
                    st_fd = os.fstat(fd)
                    if (st_fd.st_dev, st_fd.st_ino) == (st_kill.st_dev, st_kill.st_ino):
                        kill_bytes.append(data)
                    return os_write_real(fd, data)

                gestor = OllamaServerManager(
                    proc_root=proc_root,
                    cgroup_root=cg_root,
                    command_runner=run_cmd_neg,
                    register_atexit=False,
                )
                gestor._unit_name = unidad
                gestor._control_group = cg_rel
                gestor._main_pid = 5000
                gestor._main_starttime = 123456
                gestor._invocation_id = "inv-propia"
                gestor._identidad_raiz_cgroup = (st_raiz.st_dev, st_raiz.st_ino)
                gestor._identidad_cgroup = (
                    (st_cg.st_dev, st_cg.st_ino + 1)
                    if motivo_neg == "cgroup_ino"
                    else (st_cg.st_dev, st_cg.st_ino)
                )

                prefijo = "services.llm.providers.ollama_lifecycle."
                with mock.patch.object(gestor, "descubrir_runners"), \
                     mock.patch(prefijo + "os.write", side_effect=write_spy_neg), \
                     mock.patch(prefijo + "parsear_stat_proc", return_value=mock.Mock(starttime=123456)), \
                     mock.patch(prefijo + "_verificar_proc_cgroup_pertenece", return_value=True):
                    self.assertFalse(gestor.detener())

                self.assertEqual(kill_bytes, [])
                self.assertNotIn("stop", comandos)
                self.assertEqual(gestor.unit_name, unidad)

    def test_terminacion_kernel_fail_closed_si_fallan_cgroup_kill_y_sigkill(self):
        import tempfile
        from services.llm.providers.ollama_lifecycle import CommandResult, EstadoProceso, RunnerHandle

        def cerrar_fd_seguro(fd):
            try:
                os.close(fd)
            except OSError:
                pass

        def crear_entorno(tmp_dir):
            cg_root = os.path.join(tmp_dir, "cgroup")
            cg_rel = "/user.slice/madeline-ollama-11435-fc.service"
            cg_abs = os.path.join(cg_root, cg_rel.lstrip("/"))
            proc_root = os.path.join(tmp_dir, "proc")
            os.makedirs(cg_abs, exist_ok=True)
            os.makedirs(proc_root, exist_ok=True)
            procs_path = os.path.join(cg_abs, "cgroup.procs")
            events_path = os.path.join(cg_abs, "cgroup.events")
            kill_path = os.path.join(cg_abs, "cgroup.kill")
            with open(procs_path, "w", encoding="utf-8") as fh:
                fh.write("5000\n")
            with open(events_path, "w", encoding="utf-8") as fh:
                fh.write("populated 1\n")
            with open(kill_path, "wb") as fh:
                fh.write(b"")
            return cg_root, cg_rel, cg_abs, proc_root, procs_path, events_path, kill_path

        def configurar_gestor(cg_root, cg_rel, cg_abs, proc_root, unidad, run_cmd, signaler, runners):
            st_raiz = os.stat(cg_root)
            st_cg = os.stat(cg_abs)
            gestor = OllamaServerManager(
                proc_root=proc_root,
                cgroup_root=cg_root,
                command_runner=run_cmd,
                pidfd_signaler=signaler,
                stop_timeout_s=0.05,
                register_atexit=False,
            )
            gestor._unit_name = unidad
            gestor._control_group = cg_rel
            gestor._main_pid = 5000
            gestor._main_starttime = 123456
            gestor._invocation_id = "inv-propia"
            gestor._inodo_socket_original = 777
            gestor._ultimo_inodo_socket = 777
            gestor._familia_socket = "tcp"
            gestor._identidad_raiz_cgroup = (st_raiz.st_dev, st_raiz.st_ino)
            gestor._identidad_cgroup = (st_cg.st_dev, st_cg.st_ino)
            gestor._runners = runners
            return gestor

        def vaciar_cgroup(procs_path, events_path, terminado):
            with open(procs_path, "w", encoding="utf-8") as fh:
                fh.write("")
            with open(events_path, "w", encoding="utf-8") as fh:
                fh.write("populated 0\n")
            terminado[0] = True

        prefijo = "services.llm.providers.ollama_lifecycle."
        unidad = "madeline-ollama-11435-fc.service"
        os_open_real = os.open
        os_write_real = os.write

        subcasos = (
            "sigterm_insuficiente_cgroup_kill_y_sigkill_fallan",
            "sigkill_incompleto_con_multiples_runners",
            "escritura_corta_cgroup_kill_fail_closed",
            "sigkill_respaldo_completo_exitoso",
            "sigterm_vacia_cgroup_en_frontera_antes_de_sigkill",
        )
        for caso in subcasos:
            with self.subTest(caso=caso), tempfile.TemporaryDirectory() as tmp_dir:
                cg_root, cg_rel, cg_abs, proc_root, procs_path, events_path, kill_path = crear_entorno(tmp_dir)
                st_kill = os.stat(kill_path)
                fd1 = os_open_real(os.devnull, os.O_RDONLY)
                self.addCleanup(cerrar_fd_seguro, fd1)
                runners = {5000: RunnerHandle(pid=5000, starttime=123456, pidfd=fd1, en_cgroup=True)}
                fd2 = None
                if caso == "sigkill_incompleto_con_multiples_runners":
                    fd2 = os_open_real(os.devnull, os.O_RDONLY)
                    self.addCleanup(cerrar_fd_seguro, fd2)
                    runners[5001] = RunnerHandle(pid=5001, starttime=123457, pidfd=fd2, en_cgroup=True)

                comandos = []
                terminado = [False]

                def run_cmd(cmd, **kwargs):
                    comandos.append(cmd[2])
                    if terminado[0]:
                        salida = (
                            f"Id={unidad}\nLoadState=loaded\nActiveState=inactive\n"
                            f"SubState=dead\nMainPID=0\nControlGroup=\nInvocationID=inv-propia\n"
                        )
                    else:
                        salida = (
                            f"Id={unidad}\nLoadState=loaded\nActiveState=active\n"
                            f"SubState=running\nMainPID=5000\nControlGroup={cg_rel}\nInvocationID=inv-propia\n"
                        )
                    return CommandResult(0, salida, "")

                def signaler(fd, sig):
                    if sig == signal.SIGTERM:
                        return None
                    if caso == "sigterm_insuficiente_cgroup_kill_y_sigkill_fallan":
                        raise PermissionError("sigkill denegado")
                    if caso == "sigkill_incompleto_con_multiples_runners":
                        if fd == fd2:
                            raise PermissionError("sigkill denegado para 5001")
                        return None
                    if caso == "escritura_corta_cgroup_kill_fail_closed":
                        raise OSError("sigkill falló")
                    if caso == "sigkill_respaldo_completo_exitoso":
                        vaciar_cgroup(procs_path, events_path, terminado)
                        return None
                    if caso == "sigterm_vacia_cgroup_en_frontera_antes_de_sigkill":
                        raise ProcessLookupError("ya murió")
                    return None

                def open_spy(path, flags, mode=0o777, *, dir_fd=None):
                    if path == "cgroup.kill" and caso != "escritura_corta_cgroup_kill_fail_closed":
                        if caso == "sigterm_vacia_cgroup_en_frontera_antes_de_sigkill":
                            vaciar_cgroup(procs_path, events_path, terminado)
                        raise PermissionError("cgroup.kill denegado")
                    return os_open_real(path, flags, mode, dir_fd=dir_fd)

                def write_spy(fd, data):
                    st_fd = os.fstat(fd)
                    if (
                        caso == "escritura_corta_cgroup_kill_fail_closed"
                        and (st_fd.st_dev, st_fd.st_ino) == (st_kill.st_dev, st_kill.st_ino)
                    ):
                        return 0
                    return os_write_real(fd, data)

                gestor = configurar_gestor(cg_root, cg_rel, cg_abs, proc_root, unidad, run_cmd, signaler, runners)
                with mock.patch.object(gestor, "descubrir_runners"), \
                     mock.patch(prefijo + "os.open", side_effect=open_spy), \
                     mock.patch(prefijo + "os.write", side_effect=write_spy), \
                     mock.patch(prefijo + "parsear_stat_proc", return_value=mock.Mock(starttime=123456)), \
                     mock.patch(prefijo + "_verificar_proc_cgroup_pertenece", return_value=True), \
                     mock.patch(
                         prefijo + "_ping_pidfd_vivo",
                         side_effect=lambda _fd: EstadoProceso.MUERTO if terminado[0] else EstadoProceso.VIVO,
                     ), \
                     mock.patch(
                         prefijo + "inodo_socket_sigue_escuchando",
                         side_effect=lambda *a, **kw: False if terminado[0] else True,
                     ):
                    resultado = gestor.detener()
                    self.assertNotIn("stop", comandos)

                    if caso in (
                        "sigterm_insuficiente_cgroup_kill_y_sigkill_fallan",
                        "sigkill_incompleto_con_multiples_runners",
                        "escritura_corta_cgroup_kill_fail_closed",
                    ):
                        self.assertFalse(resultado)
                        self.assertFalse(gestor._detencion_verificada_por_kernel)
                        self.assertEqual(gestor.coordinator.estado_actual_snapshot()["estado_endpoint"], "DEGRADADO")
                        if caso in (
                            "sigterm_insuficiente_cgroup_kill_y_sigkill_fallan",
                            "sigkill_incompleto_con_multiples_runners",
                        ):
                            self.assertEqual(gestor.unit_name, unidad)
                        if caso == "sigterm_insuficiente_cgroup_kill_y_sigkill_fallan":
                            vaciar_cgroup(procs_path, events_path, terminado)
                            self.assertFalse(gestor.revalidar_limpieza_tras_detencion())
                            self.assertIn("falta exclusión", gestor.coordinator.motivo_estado)
                    else:
                        self.assertTrue(resultado)
                        self.assertIsNone(gestor.unit_name)


class TestReservasAntesDelExecutor(unittest.IsolatedAsyncioTestCase):
    async def test_contexto_encolado_ya_reserva_sqlite_al_iniciar_el_cierre(self):
        entraron = asyncio.Event()
        encolados = []
        cerrar = mock.AsyncMock(return_value=True)
        runtime = MadelineRuntime(PresupuestoCierre(), cerrar_recursos={"SQLite": cerrar})

        def encolar(funcion):
            self.assertTrue(any("(hilo)" in p for p in runtime._pendientes("SQLite")))
            futuro = Future()
            encolados.append((funcion, futuro))
            entraron.set()
            return futuro

        self.addCleanup(servidor.memoria.vincular_runtime, servidor.memoria.runtime_actual())
        servidor.memoria.vincular_runtime(runtime)
        with ThreadPoolExecutor(max_workers=1) as ejecutor, \
             mock.patch.object(runtime.loop, "_default_executor", ejecutor), \
             mock.patch.object(ejecutor, "submit", side_effect=encolar), \
             mock.patch.object(servidor.app.state, "runtime", runtime, create=True), \
             mock.patch.object(servidor.memoria, "_embedding", return_value=None), \
             mock.patch.object(servidor.memoria, "_por_palabras_clave", return_value=[]) as buscar:
            peticion = asyncio.create_task(servidor.ejecutar_trabajo_runtime(
                "SQLite", "contexto", ejecutar_en_hilo, servidor.memoria.contexto_recuerdos, "dato"
            ))
            await entraron.wait()
            cierre = asyncio.create_task(runtime.cerrar_runtime())
            await asyncio.sleep(0)
            peticion.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await peticion
            self.assertFalse(cierre.done())
            buscar.assert_not_called()
            cerrar.assert_not_awaited()
            funcion, futuro = encolados.pop()
            futuro.set_result(funcion())
            self.assertTrue((await cierre).completo)
        buscar.assert_called_once()
        self.assertFalse(runtime._pendientes())
        cerrar.assert_awaited_once()

    async def test_rechazo_del_executor_revierte_solo_el_ticket_del_hilo(self):
        runtime = MadelineRuntime(PresupuestoCierre())
        funcion = mock.Mock()

        def rechazar(trabajo):
            self.assertEqual(len(runtime._pendientes("SQLite")), 2)
            raise RuntimeError("executor cerrado")

        with ThreadPoolExecutor(max_workers=1) as ejecutor, \
             mock.patch.object(runtime.loop, "_default_executor", ejecutor), \
             mock.patch.object(ejecutor, "submit", side_effect=rechazar):
            with self.assertRaisesRegex(RuntimeError, "executor cerrado"):
                await runtime.ejecutar("SQLite", "recuerdos", ejecutar_en_hilo, funcion)
        self.assertFalse(runtime._pendientes())
        funcion.assert_not_called()
        self.assertTrue((await runtime.cerrar_runtime()).completo)

    async def test_submit_encola_y_falla_antes_de_adquirir(self):
        cola = []
        trabajo = mock.Mock()
        cerrar = mock.AsyncMock(return_value=True)
        runtime = MadelineRuntime(PresupuestoCierre(), cerrar_recursos={"SQLite": cerrar})

        def encolar_y_fallar(_executor, funcion):
            cola.append(funcion)
            raise RuntimeError("falló después de encolar")

        with mock.patch.object(runtime.loop, "run_in_executor", side_effect=encolar_y_fallar):
            with self.assertRaisesRegex(RuntimeError, "después de encolar"):
                await runtime.ejecutar("SQLite", "lector", ejecutar_en_hilo, trabajo)
        self.assertEqual(runtime._pendientes(), ())
        self.assertTrue((await runtime.cerrar_runtime()).completo)
        cola.pop()()
        trabajo.assert_not_called()
        cerrar.assert_awaited_once()

    async def test_submit_falla_despues_de_que_el_hilo_adquiere(self):
        entro = threading.Event()
        salir = threading.Event()
        cerrar = mock.AsyncMock(return_value=True)
        runtime = MadelineRuntime(PresupuestoCierre(), cerrar_recursos={"SQLite": cerrar})

        def trabajar():
            entro.set()
            self.assertTrue(salir.wait(3))

        with ThreadPoolExecutor(max_workers=1) as executor:
            def despachar_y_fallar(_executor, funcion):
                executor.submit(funcion)
                self.assertTrue(entro.wait(3))
                raise RuntimeError("falló después de adquirir")

            try:
                with mock.patch.object(runtime.loop, "run_in_executor", side_effect=despachar_y_fallar):
                    with self.assertRaisesRegex(RuntimeError, "después de adquirir"):
                        await runtime.ejecutar("SQLite", "lector", ejecutar_en_hilo, trabajar)
                self.assertEqual(len(runtime._pendientes("SQLite")), 1)
                cierre = asyncio.create_task(runtime.cerrar_runtime())
                await asyncio.sleep(0)
                self.assertFalse(cierre.done())
                cerrar.assert_not_awaited()
            finally:
                salir.set()
        self.assertTrue((await cierre).completo)
        self.assertEqual(runtime._pendientes(), ())
        cerrar.assert_awaited_once()

    async def test_futuro_fallido_o_cancelado_revoca_trabajo_pendiente(self):
        for fallo in (True, False):
            with self.subTest(fallo=fallo):
                futuro = asyncio.get_running_loop().create_future()
                encolado = asyncio.Event()
                cola = []
                trabajo = mock.Mock()
                cerrar = mock.AsyncMock(return_value=True)
                runtime = MadelineRuntime(PresupuestoCierre(), cerrar_recursos={"SQLite": cerrar})

                def despachar(_executor, funcion):
                    cola.append(funcion)
                    encolado.set()
                    return futuro

                with mock.patch.object(runtime.loop, "run_in_executor", side_effect=despachar):
                    peticion = asyncio.create_task(runtime.ejecutar("SQLite", "lector", ejecutar_en_hilo, trabajo))
                    await encolado.wait()
                    self.assertEqual(len(runtime._pendientes("SQLite")), 2)
                    if fallo:
                        futuro.set_exception(ValueError("executor no inició el trabajo"))
                    else:
                        futuro.cancel()
                    with self.assertRaises(ValueError if fallo else asyncio.CancelledError):
                        await peticion
                self.assertEqual(runtime._pendientes(), ())
                self.assertTrue((await runtime.cerrar_runtime()).completo)
                cola.pop()()
                trabajo.assert_not_called()
                cerrar.assert_awaited_once()

    async def test_adquisicion_gana_al_callback_de_cancelacion(self):
        for cancelar_primero in (True, False):
            with self.subTest(cancelar_primero=cancelar_primero):
                await self._comprobar_adquisicion_y_cancelacion(cancelar_primero)

    async def _comprobar_adquisicion_y_cancelacion(self, cancelar_primero):
        futuro = asyncio.get_running_loop().create_future()
        encolado = asyncio.Event()
        entro, salir = threading.Event(), threading.Event()
        cola = []
        cerrar = mock.AsyncMock(return_value=True)
        runtime = MadelineRuntime(PresupuestoCierre(), cerrar_recursos={"SQLite": cerrar})

        def despachar(_executor, funcion):
            cola.append(funcion)
            encolado.set()
            return futuro

        def trabajar():
            entro.set()
            self.assertTrue(salir.wait(3))

        with ThreadPoolExecutor(max_workers=1) as executor:
            with mock.patch.object(runtime.loop, "run_in_executor", side_effect=despachar):
                peticion = asyncio.create_task(runtime.ejecutar("SQLite", "lector", ejecutar_en_hilo, trabajar))
                await encolado.wait()
                # El futuro ya está cancelado. Su callback no ha corrido aún
                # porque esta corrutina conserva el turno del loop.
                if cancelar_primero:
                    futuro.cancel()
                trabajador = executor.submit(cola.pop())
                try:
                    self.assertTrue(entro.wait(3))
                    if not cancelar_primero:
                        futuro.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await peticion
                    self.assertEqual(len(runtime._pendientes("SQLite")), 1)
                    drenando = asyncio.Event()
                    drenar = runtime._drenar

                    async def observar_drenaje(*args):
                        drenando.set()
                        return await drenar(*args)

                    with mock.patch.object(runtime, "_drenar", side_effect=observar_drenaje):
                        cierre = asyncio.create_task(runtime.cerrar_runtime())
                        await drenando.wait()
                        self.assertFalse(cierre.done())
                        cerrar.assert_not_awaited()
                        salir.set()
                        self.assertTrue((await cierre).completo)
                finally:
                    salir.set()
                trabajador.result(timeout=3)
        self.assertEqual(runtime._pendientes(), ())
        cerrar.assert_awaited_once()

    async def test_dos_finalizaciones_no_pierden_avisos_ni_duplican_cierre(self):
        cerrar = mock.AsyncMock(return_value=True)
        runtime = MadelineRuntime(PresupuestoCierre(), cerrar_recursos={"SQLite": cerrar})
        reservas = [runtime.admitir("SQLite", "lectura") for _ in range(2)]
        barrera = threading.Barrier(2)

        def terminar(ticket):
            barrera.wait(timeout=2)
            runtime.finalizar(ticket)
            runtime.finalizar(ticket)

        cierre = asyncio.create_task(runtime.cerrar_runtime())
        await asyncio.sleep(0)
        cerrar.assert_not_awaited()
        await asyncio.gather(*(asyncio.to_thread(terminar, ticket) for ticket in reservas))
        self.assertTrue((await cierre).completo)
        self.assertFalse(runtime._pendientes())
        cerrar.assert_awaited_once()

    async def test_fallo_del_cliente_groq_deja_diagnostico_y_no_repite_el_cierre(self):
        cerrar_groq = mock.AsyncMock(side_effect=OSError("transporte bloqueado"))
        cerrar_sqlite = mock.AsyncMock(return_value=True)
        runtime = MadelineRuntime(
            PresupuestoCierre(), cerrar_recursos={"Groq": cerrar_groq, "SQLite": cerrar_sqlite}
        )
        resultado = await runtime.cerrar_runtime()
        await runtime._limpieza_tardia
        self.assertFalse(resultado.completo)
        self.assertIn("Groq: OSError", resultado.pendientes)
        self.assertIs(resultado, await runtime.cerrar_runtime())
        cerrar_groq.assert_awaited_once()
        cerrar_sqlite.assert_awaited_once()

    async def test_cancelar_limpieza_como_al_apagar_loop_no_cierra_sqlite_activo(self):
        reloj = [0.0]
        cerrar = mock.AsyncMock(return_value=True)
        runtime = MadelineRuntime(PresupuestoCierre(), reloj=lambda: reloj[0],
                                   cerrar_recursos={"SQLite": cerrar})
        ticket = runtime.admitir("SQLite", "lector")
        espera = asyncio.create_task(runtime.cerrar_runtime())
        while runtime._cierre is None:
            await asyncio.sleep(0)
        reloj[0] = 40
        runtime._cambio.set()
        resultado = await asyncio.wait_for(espera, 2)
        await asyncio.sleep(0)
        runtime._limpieza_tardia.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await runtime._limpieza_tardia
        self.assertFalse(resultado.completo)
        self.assertTrue(any("lector" in pendiente for pendiente in runtime._pendientes()))
        cerrar.assert_not_awaited()
        runtime.finalizar(ticket)
        self.assertIs(resultado, await runtime.cerrar_runtime())
        self.assertIn("SQLite: cierre sin verificar", resultado.pendientes)

    async def test_apagado_en_impresion_previa_impide_execv(self):
        runtime = MadelineRuntime(PresupuestoCierre())
        runtime.reinicio_programado = True
        self.assertTrue((await runtime.cerrar_runtime()).completo)
        self.addCleanup(servidor.memoria.vincular_runtime, servidor.memoria._runtime)
        servidor.memoria.vincular_runtime(runtime)
        with mock.patch.object(servidor.app.state, "runtime", runtime, create=True), \
             mock.patch("builtins.print", side_effect=lambda *a, **kw: runtime.marcar_apagado_servidor()), \
             mock.patch.object(servidor.os, "execv") as execv:
            self.assertIs(servidor._runtime_activo(), runtime)
            servidor._reemplazar_proceso_madeline()
        self.assertTrue(runtime.apagado_servidor)
        execv.assert_not_called()

    async def test_reemplazo_verificado_consume_el_permiso_una_sola_vez(self):
        runtime = MadelineRuntime(PresupuestoCierre())
        runtime.reinicio_programado = True
        await runtime.cerrar_runtime()
        self.addCleanup(servidor.memoria.vincular_runtime, servidor.memoria._runtime)
        servidor.memoria.vincular_runtime(runtime)
        with mock.patch.object(servidor.app.state, "runtime", runtime, create=True), \
             mock.patch.object(servidor.os, "execv") as execv:
            self.assertIs(servidor._runtime_activo(), runtime)
            servidor._reemplazar_proceso_madeline()
            servidor._reemplazar_proceso_madeline()
        execv.assert_called_once()

    async def test_timeout_de_revalidacion_en_limpieza_tardia_observa_verificacion(self):
        for fin in ("exito", "error", "cancelacion"):
            with self.subTest(fin=fin):
                reloj = [0.0]
                inicio, liberar, vencio, observando = (asyncio.Event() for _ in range(4))
                eventos = []
                fisico = httpx.MockTransport(lambda req: httpx.Response(200))
                cierre_fisico = mock.AsyncMock(side_effect=lambda: eventos.append("HTTPX"))
                fisico.aclose = cierre_fisico
                cliente = httpx.AsyncClient(transport=fisico)

                async def detener(_):
                    eventos.append("detener")
                    return True

                async def revalidar(_):
                    eventos.append("revalidar")
                    inicio.set()
                    await liberar.wait()
                    if fin == "error":
                        raise OSError("revalidación fallida")
                    eventos.append("revalidación finalizada")
                    return True

                async def cerrar(_):
                    await cliente.aclose()
                    return True

                runtime = MadelineRuntime(
                    PresupuestoCierre(), detener_ollama=detener, revalidar_ollama=revalidar,
                    cerrar_recursos={"ollama_transporte": cerrar}, reloj=lambda: reloj[0],
                )
                ticket = runtime.admitir("ollama", "inferencia")
                espera = asyncio.create_task(runtime.cerrar_runtime())
                while runtime._cierre is None:
                    await asyncio.sleep(0)
                reloj[0] = 10
                resultado = await espera
                self.assertFalse(resultado.completo)
                self.assertNotIn("ollama: revalidación", runtime._operaciones)
                wait = asyncio.wait

                async def vencer(tareas, **kwargs):
                    if runtime._operaciones.get("ollama: revalidación") in tareas:
                        if kwargs.get("timeout") is not None and not vencio.is_set():
                            await inicio.wait()
                            vencio.set()
                            return set(), set(tareas)
                        observando.set()
                    return await wait(tareas, **kwargs)

                with mock.patch("core.runtime.asyncio.wait", side_effect=vencer):
                    runtime.finalizar(ticket)
                    await vencio.wait()
                    await observando.wait()
                    self.assertEqual(eventos, ["detener", "revalidar"])
                    self.assertFalse(cliente.is_closed)
                    cierre_fisico.assert_not_awaited()
                    if fin == "cancelacion":
                        runtime._operaciones["ollama: revalidación"].cancel()
                    else:
                        liberar.set()
                    verificado = await asyncio.wait_for(runtime._limpieza_tardia, 2)

                self.assertEqual(eventos.count("revalidar"), 1)
                if fin == "exito":
                    self.assertTrue(verificado)
                    self.assertEqual(eventos, ["detener", "revalidar", "revalidación finalizada", "HTTPX"])
                    cierre_fisico.assert_awaited_once()
                else:
                    self.assertFalse(verificado)
                    self.assertEqual(eventos, ["detener", "revalidar"])
                    self.assertFalse(cliente.is_closed)
                    cierre_fisico.assert_not_awaited()
                    await cliente.aclose()

    async def test_programar_reinicio_con_loop_cerrado_revierte_bandera(self):
        runtime = MadelineRuntime(PresupuestoCierre())
        with mock.patch.object(runtime.loop, "call_soon_threadsafe", side_effect=RuntimeError("Event loop is closed")):
            self.assertFalse(runtime.programar_reinicio(lambda: None))
        self.assertFalse(runtime.reinicio_programado)


class TestContratosAuditados(unittest.TestCase):
    def test_fabrica_rechaza_ollama_sin_gobernanza(self):
        with mock.patch("services.llm.factory._obtener_resource_manager_si_existe", return_value=None):
            with self.assertRaisesRegex(servidor.LLMConfigurationError, "ResourceManager"):
                servidor.crear_proveedor_llm("ollama")

    def test_proveedor_sin_gestor_no_llega_al_transporte(self):
        proveedor = OllamaProvider(register_atexit=False)
        with mock.patch.object(proveedor, "_get_client") as transporte:
            with self.assertRaisesRegex(servidor.LLMError, "ResourceManager"):
                asyncio.run(proveedor.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("consulta")])))
        transporte.assert_not_called()
        self.assertFalse(proveedor.coordinator.tiene_consumidor_activo())

    def test_juego_activado_durante_arranque_impide_despacho(self):
        gestor = mock.Mock(spec=ResourceManager)
        denegada = mock.Mock(admitida=False, motivo=MotivoDecision.PERFIL_JUEGO, detalle="JUEGO")
        gestor.evaluar_admision.side_effect = [mock.Mock(admitida=True), denegada]
        unidad = mock.Mock(spec=OllamaServerManager)
        unidad.coordinator = servidor.crear_proveedor_llm(
            "ollama", resource_manager=gestor, register_atexit=False
        ).coordinator
        unidad.modo_gestionado = True
        cliente = mock.Mock()
        proveedor = OllamaProvider(server_manager=unidad, resource_manager=gestor, http_client=cliente)
        with self.assertRaisesRegex(servidor.LLMError, "PERFIL_JUEGO"):
            asyncio.run(proveedor.generar_respuesta(LLMRequest(mensajes=[LLMMessage.user("consulta")])))
        cliente.stream.assert_not_called()
        self.assertFalse(proveedor.coordinator.tiene_consumidor_activo())

    def test_runtime_adopta_y_cierra_cliente_historico_sin_duplicarlo(self):
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "test"}):
            servidor._cerrar_fachada_compatible()
            historico = servidor.client
            with mock.patch.object(historico, "close", wraps=historico.close) as cerrar:
                with TestClient(servidor.app):
                    self.assertIs(servidor.client, historico)
                    self.assertIsNone(servidor._proveedores_compatibles)
                self.assertTrue(historico.is_closed())
                servidor._cerrar_fachada_compatible()
                cerrar.assert_called_once()

    def test_lifespan_rechaza_transferencia_con_prestamo_activo(self):
        for nueva_clave in ("original", "distinta"):
            with self.subTest(nueva_clave=nueva_clave), \
                 mock.patch("groq._base_client.get_platform", return_value="Linux"), \
                 mock.patch.dict(os.environ, {
                "MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "original",
            }):
                servidor._cerrar_fachada_compatible()
                entro, salir = threading.Event(), threading.Event()

                def enviar(_cliente, request, **kwargs):
                    entro.set()
                    self.assertTrue(salir.wait(3))
                    return httpx.Response(200, json={"id": "prueba", "choices": []}, request=request)

                with mock.patch.object(httpx.Client, "send", new=enviar):
                    anterior = servidor.client
                with ThreadPoolExecutor(max_workers=1) as executor:
                    peticion = executor.submit(anterior.chat.completions.create,
                                               model="prueba", messages=[])
                    try:
                        self.assertTrue(entro.wait(3))
                        with mock.patch.dict(os.environ, {"GROQ_API_KEY": nueva_clave}):
                            with self.assertRaisesRegex(RuntimeError, "préstamos activos"):
                                with TestClient(servidor.app):
                                    self.fail("Se transfirió un cliente en uso")
                        self.assertFalse(anterior.is_closed())
                        self.assertIs(servidor.client, anterior)
                    finally:
                        salir.set()
                    self.assertEqual(peticion.result(timeout=3).id, "prueba")
                with mock.patch.dict(os.environ, {"GROQ_API_KEY": nueva_clave}):
                    with TestClient(servidor.app):
                        self.assertEqual(servidor.client is anterior, nueva_clave == "original")
                        self.assertEqual(anterior.is_closed(), nueva_clave != "original")
                self.assertTrue(anterior.is_closed())

    def test_respuesta_groq_abierta_conserva_prestamo_hasta_close(self):
        def enviar(_cliente, request, **kwargs):
            return httpx.Response(200, stream=httpx.ByteStream(b"prueba"), request=request)

        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "test"}):
            servidor._cerrar_fachada_compatible()
            with mock.patch.object(httpx.Client, "send", new=enviar):
                anterior = servidor.client
            respuesta = anterior._client.send(httpx.Request("GET", "https://example.invalid"))
            try:
                with self.assertRaisesRegex(RuntimeError, "préstamos activos"):
                    with TestClient(servidor.app):
                        self.fail("Se transfirió un cliente con respuesta abierta")
                self.assertFalse(anterior.is_closed())
            finally:
                respuesta.close()
                respuesta.close()
            with TestClient(servidor.app):
                self.assertIs(servidor.client, anterior)
            self.assertTrue(anterior.is_closed())

    def test_derivado_sdk_no_cierra_transporte_historico_ni_transferido(self):
        def enviar(_cliente, request, **kwargs):
            return httpx.Response(200, stream=httpx.ByteStream(b'{"data":[]}'), request=request)

        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "test"}), \
             mock.patch("groq._base_client.get_platform", return_value="Linux"):
            servidor._cerrar_fachada_compatible()
            with mock.patch.object(httpx.Client, "send", new=enviar):
                anterior = servidor.client
            with anterior.models.with_streaming_response.list() as respuesta:
                derivado = anterior.with_options(timeout=1)
                derivado.close()
                self.assertFalse(anterior.is_closed())
                self.assertFalse(respuesta.is_closed)
                with self.assertRaisesRegex(RuntimeError, "préstamos activos"):
                    with TestClient(servidor.app):
                        self.fail("Se transfirió un cliente con respuesta abierta")
                self.assertEqual(respuesta.read(), b'{"data":[]}')
            with TestClient(servidor.app):
                self.assertIs(servidor.client, anterior)
                derivado.with_options(timeout=2).close()
                derivado.close()
                with derivado.models.with_streaming_response.list() as respuesta:
                    self.assertEqual(respuesta.read(), b'{"data":[]}')
                self.assertFalse(anterior.is_closed())
            self.assertTrue(anterior.is_closed())

    def test_dos_hilos_no_liberan_respuesta_antes_del_cierre_real(self):
        entro, salir = threading.Event(), threading.Event()
        cierres = []

        class StreamBloqueado(httpx.SyncByteStream):
            def close(self):
                cierres.append("cierre")
                entro.set()
                if not salir.wait(3):
                    raise TimeoutError("no se liberó el cierre")

        def enviar(_cliente, request, **kwargs):
            return httpx.Response(200, stream=StreamBloqueado(), request=request)

        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "test"}):
            servidor._cerrar_fachada_compatible()
            with mock.patch.object(httpx.Client, "send", new=enviar):
                anterior = servidor.client
            respuesta = anterior._client.send(httpx.Request("GET", "https://example.invalid"))
            with ThreadPoolExecutor(max_workers=2) as executor:
                primero = executor.submit(respuesta.close)
                try:
                    self.assertTrue(entro.wait(3))
                    segundo = executor.submit(respuesta.close)
                    segundo.result(timeout=3)
                    with self.assertRaisesRegex(RuntimeError, "préstamos activos"):
                        anterior.close()
                    self.assertFalse(anterior.is_closed())
                finally:
                    salir.set()
                primero.result(timeout=3)
            self.assertEqual(cierres, ["cierre"])
            with TestClient(servidor.app):
                self.assertIs(servidor.client, anterior)
            self.assertTrue(anterior.is_closed())

    def test_transferencia_sellada_rechaza_prestamo_y_limpia_si_falla_factory(self):
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "test"}):
            servidor._cerrar_fachada_compatible()
            anterior = servidor.client
            prestamos = anterior._prestamos_madeline
            derivado = anterior.with_options()

            def fallar_factory(*args, **kwargs):
                with self.assertRaisesRegex(RuntimeError, "no admite préstamos"):
                    prestamos._prestar()
                derivado.close()
                self.assertFalse(anterior.is_closed())
                raise ValueError("fallo de factory")

            with mock.patch.object(servidor, "crear_proveedor_llm", side_effect=fallar_factory), \
                 mock.patch.object(prestamos, "descartar", wraps=prestamos.descartar) as cerrar:
                with self.assertRaisesRegex(ValueError, "fallo de factory"):
                    with TestClient(servidor.app):
                        self.fail("Arrancó con una factory fallida")
                self.assertIs(servidor.client, anterior)
                self.assertFalse(anterior.is_closed())
                cerrar.assert_not_called()
                servidor._cerrar_fachada_compatible()
                derivado.close()
                cerrar.assert_called_once()
            self.assertTrue(anterior.is_closed())

    def test_groq_resuelve_una_vez_y_revierte_fallos_en_cada_fase(self):
        sdk_clase = servidor.Groq

        for fase in ("resolucion", "factory_temprana", "construccion", "adopcion", "publicacion"):
            with self.subTest(fase=fase), mock.patch.dict(os.environ, {
                "MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "test",
            }), mock.patch("groq._base_client.get_platform", return_value="Linux"):
                servidor._cerrar_fachada_compatible()
                transporte = httpx.Client(transport=httpx.MockTransport(
                    lambda req: httpx.Response(200, json={"data": []}, request=req)
                ))
                with mock.patch.object(servidor, "Groq", return_value=sdk_clase(
                    api_key="test", http_client=transporte,
                )):
                    anterior = servidor.client
                propietario = servidor._proveedores_compatibles
                error = ValueError(fase)
                if fase == "resolucion":
                    fallo = mock.patch.object(servidor, "resolver_nombre_proveedor", side_effect=error)
                elif fase == "factory_temprana":
                    fallo = mock.patch.object(servidor, "_crear_proveedores", side_effect=error)
                elif fase == "construccion":
                    fallo = mock.patch.object(servidor, "MadelineRuntime", side_effect=error)
                elif fase == "adopcion":
                    fallo = mock.patch.object(anterior._prestamos_madeline, "vincular", side_effect=error)
                else:
                    fallo = mock.patch.object(servidor.memoria, "vincular_runtime", side_effect=error)

                with fallo, self.assertRaisesRegex(ValueError, fase):
                    with TestClient(servidor.app):
                        self.fail("Publicó un runtime con inicialización fallida")
                self.assertFalse(hasattr(servidor.app.state, "runtime"))
                self.assertIsNone(servidor.memoria._runtime)
                self.assertIs(servidor._proveedores_compatibles, propietario)
                self.assertFalse(transporte.is_closed)
                self.assertEqual(anterior.models.list().data, [])
                with mock.patch.object(servidor, "resolver_nombre_proveedor",
                                       side_effect=["groq", ValueError("segunda lectura")]) as resolver:
                    with TestClient(servidor.app):
                        self.assertIs(servidor.client, anterior)
                        self.assertEqual(anterior.models.list().data, [])
                    resolver.assert_called_once()
                self.assertTrue(transporte.is_closed)

    def test_groq_reversion_con_cierre_concurrente_descarta_solo_cliente_nuevo(self):
        sdk_clase = servidor.Groq
        sdk_clientes = []

        def crear_sdk(**kwargs):
            transporte = httpx.Client(transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={"data": []}, request=req)
            ))
            cliente = sdk_clase(http_client=transporte, **kwargs)
            sdk_clientes.append(cliente)
            return cliente

        fallo_en_curso, revertir = threading.Event(), threading.Event()

        def construir_fallido(*args, **kwargs):
            fallo_en_curso.set()
            if not revertir.wait(3):
                raise TimeoutError("reversión ficticia")
            raise ValueError("construcción interrumpida")

        def arrancar():
            with TestClient(servidor.app):
                self.fail("Publicó el runtime fallido")

        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "original"}), \
             mock.patch.object(servidor, "Groq", side_effect=crear_sdk), \
             mock.patch("groq._base_client.get_platform", return_value="Linux"):
            servidor._cerrar_fachada_compatible()
            anterior = servidor.client
            with mock.patch.dict(os.environ, {"GROQ_API_KEY": "nueva"}), \
                 mock.patch.object(servidor, "_construir_runtime", side_effect=construir_fallido), \
                 ThreadPoolExecutor(max_workers=1) as executor:
                arranque = executor.submit(arrancar)
                try:
                    self.assertTrue(fallo_en_curso.wait(3))
                    with self.assertRaisesRegex(RuntimeError, "durante la transferencia"):
                        anterior.close()
                    self.assertFalse(anterior._client.is_closed)
                finally:
                    revertir.set()
                with self.assertRaisesRegex(ValueError, "construcción interrumpida"):
                    arranque.result(timeout=3)
            self.assertEqual(len(sdk_clientes), 2)
            self.assertTrue(sdk_clientes[1]._client.is_closed)
            self.assertIs(servidor.client, anterior)
            self.assertEqual(anterior.models.list().data, [])
            anterior.close()
            self.assertTrue(anterior._client.is_closed)
            servidor._cerrar_fachada_compatible()

    def test_groq_lease_del_stream_antes_de_que_httpx_entregue_respuesta(self):
        for caso in ("lectura_y_cierre", "lectura", "normal", "envio"):
            with self.subTest(caso=caso), mock.patch("groq._base_client.get_platform", return_value="Linux"):
                entro, seguir = threading.Event(), threading.Event()

                class Stream(httpx.SyncByteStream):
                    activo = True
                    cierres = 0
                    fallar_cierre = caso == "lectura_y_cierre"

                    def __iter__(self):
                        if caso.startswith("lectura"):
                            raise httpx.ReadError("lectura interrumpida")
                        yield b'{"data": []}'

                    def close(self):
                        self.cierres += 1
                        if self.fallar_cierre:
                            entro.set()
                            if not seguir.wait(3):
                                raise TimeoutError("cierre del stream bloqueado")
                            raise OSError("el stream sigue activo")
                        self.activo = False

                stream = Stream()

                class Fisico(httpx.MockTransport):
                    cierres = 0

                    def close(self):
                        self.cierres += 1

                def enviar(req):
                    if caso == "envio":
                        raise httpx.ConnectError("sin respuesta")
                    return httpx.Response(200, stream=stream, request=req)

                fisico = Fisico(enviar)
                sdk = servidor.Groq(api_key="test", max_retries=0, http_client=httpx.Client(transport=fisico))
                propietario = servidor.PrestamosGroq(sdk)
                if caso == "lectura_y_cierre":
                    with ThreadPoolExecutor(max_workers=1) as executor:
                        llamada = executor.submit(sdk.models.list)
                        try:
                            self.assertTrue(entro.wait(3))
                            with self.assertRaisesRegex(RuntimeError, "préstamos activos"):
                                sdk.close()
                            self.assertEqual(fisico.cierres, 0)
                        finally:
                            seguir.set()
                        with self.assertRaises(Exception):
                            llamada.result(timeout=3)
                    self.assertEqual(propietario._activos, 1)
                    self.assertTrue(stream.activo)
                    self.assertIn(propietario, servidor._streams_groq_pendientes)
                    with self.assertRaisesRegex(RuntimeError, "préstamos activos"):
                        sdk.close()
                    stream.fallar_cierre = False
                    propietario.reintentar_streams()
                    propietario.reintentar_streams()
                    self.assertFalse(stream.activo)
                    self.assertEqual(stream.cierres, 2)
                    self.assertNotIn(propietario, servidor._streams_groq_pendientes)
                elif caso == "normal":
                    self.assertEqual(sdk.models.list().data, [])
                    self.assertFalse(stream.activo)
                    self.assertEqual(stream.cierres, 1)
                else:
                    with self.assertRaises(Exception):
                        sdk.models.list()
                    self.assertEqual(stream.cierres, int(caso == "lectura"))
                    if caso == "lectura":
                        self.assertFalse(stream.activo)
                self.assertEqual(propietario._activos, 0)
                sdk.close()
                self.assertEqual(fisico.cierres, 1)

    def test_groq_close_de_la_misma_respuesta_espera_al_lector_bloqueado(self):
        leyendo, continuar = threading.Event(), threading.Event()
        eventos = []

        class Lector(httpx.SyncByteStream):
            def __iter__(self):
                leyendo.set()
                if not continuar.wait(3):
                    raise TimeoutError("lector bloqueado")
                eventos.append("lectura terminó")
                yield b"contenido"

            def close(self):
                eventos.append("stream cerrado")

        class Fisico(httpx.MockTransport):
            def close(self):
                eventos.append("HTTPX cerrado")

        def enviar(req):
            respuesta = httpx.Response(200, stream=Lector(), request=req)
            respuestas.append(respuesta)
            return respuesta

        respuestas = []
        fisico = Fisico(enviar)
        sdk = servidor.Groq(api_key="test", http_client=httpx.Client(transport=fisico))
        propietario = servidor.PrestamosGroq(sdk)
        derivado = sdk.copy()
        with mock.patch("groq._base_client.get_platform", return_value="Linux"):
            with derivado.models.with_streaming_response.list() as respuesta, \
                 ThreadPoolExecutor(max_workers=2) as executor:
                lectura = executor.submit(lambda: list(respuesta.iter_bytes()))
                try:
                    self.assertTrue(leyendo.wait(3))
                    self.assertEqual(propietario._activos, 1)
                    with self.assertRaises(httpx.StreamConsumed):
                        list(respuesta.iter_bytes())
                    executor.submit(respuesta.close).result(timeout=3)
                    self.assertTrue(respuestas[0].is_closed)
                    self.assertFalse(lectura.done())
                    self.assertEqual(propietario._activos, 1)
                    self.assertEqual(eventos, [])
                    with self.assertRaisesRegex(RuntimeError, "préstamos activos"):
                        propietario.sellar_transferencia()
                    with self.assertRaisesRegex(RuntimeError, "préstamos activos"):
                        sdk.close()
                    self.assertFalse(sdk.is_closed())
                finally:
                    continuar.set()
                with self.assertRaisesRegex(httpx.ReadError, "interrumpida por el cierre"):
                    lectura.result(timeout=3)
            self.assertEqual(eventos, ["lectura terminó", "stream cerrado"])
            self.assertEqual(propietario._activos, 0)
        sdk.close()
        sdk.close()
        self.assertEqual(eventos, ["lectura terminó", "stream cerrado", "HTTPX cerrado"])

    def test_groq_lectura_interrumpida_no_entrega_cuerpo_parcial_completo(self):
        for modo in ("read", "buffer", "eof"):
            with self.subTest(modo=modo), mock.patch("groq._base_client.get_platform", return_value="Linux"):
                leyendo, continuar = threading.Event(), threading.Event()
                eventos, entregados, respuestas = [], [], []

                class Lector(httpx.SyncByteStream):
                    def __iter__(self):
                        yield b"prefijo"
                        leyendo.set()
                        if not continuar.wait(3):
                            raise TimeoutError("lector bloqueado")
                        eventos.append("lectura física terminó")
                        if modo != "eof":
                            yield b"-sufijo"

                    def close(self):
                        eventos.append("stream cerrado")

                class Fisico(httpx.MockTransport):
                    def close(self):
                        eventos.append("HTTPX cerrado")

                def responder(peticion):
                    respuesta = httpx.Response(200, stream=Lector(), request=peticion)
                    respuestas.append(respuesta)
                    return respuesta

                sdk = servidor.Groq(api_key="test", http_client=httpx.Client(transport=Fisico(responder)))
                propietario = servidor.PrestamosGroq(sdk)
                with sdk.models.with_streaming_response.list() as respuesta, \
                     ThreadPoolExecutor(max_workers=1) as executor:
                    leer = respuesta.read if modo != "buffer" else lambda: entregados.extend(
                        respuesta.iter_bytes(chunk_size=64)
                    )
                    lectura = executor.submit(leer)
                    try:
                        self.assertTrue(leyendo.wait(3))
                        self.assertEqual(respuestas[0].num_bytes_downloaded, len(b"prefijo"))
                        respuesta.close()
                        respuesta.close()
                        self.assertEqual(propietario._activos, 1)
                        self.assertEqual(eventos, [])
                        with self.assertRaisesRegex(RuntimeError, "préstamos activos"):
                            sdk.close()
                    finally:
                        continuar.set()
                    with self.assertRaisesRegex(httpx.ReadError, "interrumpida por el cierre"):
                        lectura.result(timeout=3)
                    with self.assertRaises(httpx.ResponseNotRead):
                        _ = respuestas[0].content
                    self.assertEqual(entregados, [])
                    self.assertEqual(propietario._activos, 0)
                sdk.close()
                self.assertEqual(eventos, ["lectura física terminó", "stream cerrado", "HTTPX cerrado"])

    def test_groq_agotamiento_natural_y_cierre_antes_de_leer(self):
        for modo in ("read", "bytes", "raw", "texto", "lineas", "cerrado"):
            with self.subTest(modo=modo), mock.patch("groq._base_client.get_platform", return_value="Linux"):
                eventos = []
                respuestas = []

                class Lector(httpx.SyncByteStream):
                    def __iter__(self):
                        eventos.append("lectura")
                        yield b"primera\n"
                        yield b"segunda"

                    def close(self):
                        eventos.append("stream cerrado")

                def responder(req):
                    respuesta = httpx.Response(200, stream=Lector(), request=req)
                    respuestas.append(respuesta)
                    return respuesta

                sdk = servidor.Groq(api_key="test", http_client=httpx.Client(transport=httpx.MockTransport(responder)))
                propietario = servidor.PrestamosGroq(sdk)
                with sdk.models.with_streaming_response.list() as respuesta:
                    http = respuestas[0]
                    if modo == "cerrado":
                        respuesta.close()
                        with self.assertRaises(httpx.StreamClosed):
                            respuesta.read()
                        self.assertEqual(eventos, ["stream cerrado"])
                    else:
                        if modo == "read":
                            self.assertEqual(respuesta.read(), b"primera\nsegunda")
                        elif modo == "bytes":
                            self.assertEqual(b"".join(respuesta.iter_bytes()), b"primera\nsegunda")
                        elif modo == "raw":
                            self.assertEqual(b"".join(http.iter_raw()), b"primera\nsegunda")
                        elif modo == "texto":
                            self.assertEqual("".join(respuesta.iter_text()), "primera\nsegunda")
                        else:
                            self.assertEqual(list(respuesta.iter_lines()), ["primera", "segunda"])
                        respuesta.close()
                        if modo == "read":
                            self.assertEqual(respuesta.read(), b"primera\nsegunda")
                        self.assertEqual(eventos, ["lectura", "stream cerrado"])
                    self.assertEqual(propietario._activos, 0)
                sdk.close()

    def test_groq_stream_rechaza_segundo_lector_y_sella_iteradores_no_iniciados(self):
        class Dueño:
            def _retirar_stream_fallido(self, stream):
                pass

        eventos = []

        class Fisico(httpx.SyncByteStream):
            def __iter__(self):
                try:
                    eventos.append("lector subyacente")
                    yield b"primero"
                    raise AssertionError("Se leyó otro bloque después de sellar el stream")
                finally:
                    eventos.append("iterador finalizado")

            def close(self):
                eventos.append("cierre físico")

        for primero in ("lectura", "cierre"):
            with self.subTest(primero=primero):
                eventos.clear()
                stream = servidor.StreamGroq(Fisico(), Dueño(), lambda: eventos.append("préstamo liberado"))
                lector = iter(stream)
                if primero == "lectura":
                    self.assertEqual(next(lector), b"primero")
                    with self.assertRaisesRegex(RuntimeError, "lector activo"):
                        next(iter(stream))
                stream.close()
                stream.close()
                with self.assertRaisesRegex(RuntimeError, "no admite lecturas"):
                    next(iter(stream))
                if primero == "lectura":
                    self.assertTrue(stream._lector)
                    self.assertEqual(stream._estado, "drenando")
                    self.assertEqual(eventos, ["lector subyacente"])
                    lector.close()
                    self.assertEqual(eventos[:2], ["lector subyacente", "iterador finalizado"])
                else:
                    with self.assertRaisesRegex(RuntimeError, "no admite lecturas"):
                        next(lector)
                self.assertFalse(stream._lector)
                self.assertEqual(stream._estado, "cerrado")
                self.assertEqual(eventos[-2:], ["cierre físico", "préstamo liberado"])
                self.assertEqual(eventos.count("cierre físico"), 1)

    def test_groq_cierre_reentrante_con_error_del_lector_y_reintento(self):
        for falla_cierre in (False, True):
            with self.subTest(falla_cierre=falla_cierre):
                eventos = []
                pendientes = set()

                class Dueño:
                    def _registrar_stream_fallido(self, stream):
                        pendientes.add(stream)

                    def _retirar_stream_fallido(self, stream):
                        pendientes.discard(stream)

                class Fisico(httpx.SyncByteStream):
                    fallar = falla_cierre

                    def __iter__(self):
                        stream.close()
                        eventos.append("lector pidió cierre")
                        raise httpx.ReadError("lectura fallida")
                        yield b""

                    def close(self):
                        eventos.append("intento físico")
                        if self.fallar:
                            raise OSError("cierre fallido")

                fisico = Fisico()
                stream = servidor.StreamGroq(fisico, Dueño(), lambda: eventos.append("préstamo liberado"))
                error = OSError if falla_cierre else httpx.ReadError
                with self.assertRaises(error):
                    next(iter(stream))
                self.assertFalse(stream._lector)
                self.assertEqual(eventos[:2], ["lector pidió cierre", "intento físico"])
                if falla_cierre:
                    self.assertEqual(stream._estado, "fallido")
                    self.assertEqual(pendientes, {stream})
                    self.assertNotIn("préstamo liberado", eventos)
                    fisico.fallar = False
                    stream.close()
                stream.close()
                self.assertEqual(stream._estado, "cerrado")
                self.assertFalse(pendientes)
                self.assertEqual(eventos.count("préstamo liberado"), 1)
                self.assertEqual(eventos.count("intento físico"), 2 if falla_cierre else 1)

    def test_groq_fallo_de_una_respuesta_no_libera_al_otro_lector(self):
        eventos = []
        leyendo, continuar = threading.Event(), threading.Event()

        class Stream(httpx.SyncByteStream):
            def __init__(self, nombre):
                self.nombre = nombre

            def __iter__(self):
                if self.nombre == "fallida":
                    raise httpx.ReadError("lectura fallida")
                leyendo.set()
                if not continuar.wait(3):
                    raise TimeoutError("lector bloqueado")
                yield b"contenido"

            def close(self):
                eventos.append(self.nombre)

        nombres = iter(("activa", "fallida"))
        fisico = httpx.MockTransport(
            lambda req: httpx.Response(200, stream=Stream(next(nombres)), request=req)
        )
        sdk = servidor.Groq(api_key="test", http_client=httpx.Client(transport=fisico))
        propietario = servidor.PrestamosGroq(sdk)
        with mock.patch("groq._base_client.get_platform", return_value="Linux"):
            with sdk.copy().models.with_streaming_response.list() as activa, \
                 ThreadPoolExecutor(max_workers=1) as executor:
                lectura = executor.submit(lambda: list(activa.iter_bytes()))
                try:
                    self.assertTrue(leyendo.wait(3))
                    with self.assertRaises(httpx.ReadError):
                        with sdk.with_options().models.with_streaming_response.list() as fallida:
                            list(fallida.iter_bytes())
                    self.assertEqual(eventos, ["fallida"])
                    self.assertEqual(propietario._activos, 1)
                    self.assertFalse(lectura.done())
                    with self.assertRaisesRegex(RuntimeError, "préstamos activos"):
                        sdk.close()
                    self.assertFalse(sdk.is_closed())
                finally:
                    continuar.set()
                self.assertEqual(lectura.result(timeout=3), [b"contenido"])
        self.assertEqual(eventos, ["fallida", "activa"])
        self.assertEqual(propietario._activos, 0)
        sdk.close()

    def test_groq_streams_de_derivados_drenan_por_separado(self):
        class Stream(httpx.SyncByteStream):
            cierres = 0

            def __iter__(self):
                yield b'{"data": []}'

            def close(self):
                self.cierres += 1

        streams = []

        def enviar(req):
            stream = Stream()
            streams.append(stream)
            return httpx.Response(200, stream=stream, request=req)

        sdk = servidor.Groq(api_key="test", http_client=httpx.Client(transport=httpx.MockTransport(enviar)))
        propietario = servidor.PrestamosGroq(sdk)
        copia, opciones = sdk.copy(), sdk.with_options(timeout=1)
        with mock.patch("groq._base_client.get_platform", return_value="Linux"):
            with copia.models.with_streaming_response.list() as primera, \
                 opciones.models.with_streaming_response.list() as segunda:
                self.assertEqual(propietario._activos, 2)
                copia.close()
                opciones.close()
                self.assertFalse(sdk.is_closed())
                with ThreadPoolExecutor(max_workers=2) as executor:
                    cierres = (executor.submit(primera.close), executor.submit(segunda.close))
                    for cierre in cierres:
                        cierre.result(timeout=3)
                self.assertEqual(propietario._activos, 0)
        sdk.close()
        self.assertEqual([stream.cierres for stream in streams], [1, 1])

    def test_ollama_explicito_ignora_cierre_groq_pendiente_sin_adoptarlo(self):
        class Fisico(httpx.MockTransport):
            intentos = 0
            fallar = True

            def close(self):
                self.intentos += 1
                if self.fallar:
                    raise OSError("cierre Groq pendiente")

        fisico = Fisico(lambda req: httpx.Response(200))
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "test"}):
            servidor._cerrar_fachada_compatible()
            sdk = servidor.Groq(api_key="test", http_client=httpx.Client(transport=fisico))
            with mock.patch.object(servidor, "Groq", return_value=sdk):
                anterior = servidor.client
            with self.assertRaises(OSError):
                anterior.close()
            propietario = anterior._prestamos_madeline
            try:
                with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "ollama", "GROQ_API_KEY": ""}):
                    with TestClient(servidor.app):
                        runtime = servidor.app.state.runtime
                        self.assertEqual(runtime.proveedores.conversacion.nombre, "ollama")
                        self.assertIsNone(runtime.proveedores.cliente_groq)
                        self.assertIn(propietario, servidor._cierres_groq_pendientes)
                        self.assertEqual(fisico.intentos, 1)
                    with mock.patch.object(servidor, "crear_proveedor_llm", side_effect=ValueError("falla Ollama")):
                        with self.assertRaisesRegex(ValueError, "falla Ollama"):
                            with TestClient(servidor.app):
                                self.fail("Se ocultó el error de Ollama")
                    self.assertEqual(fisico.intentos, 1)
                with self.assertRaises(ExceptionGroup):
                    with TestClient(servidor.app):
                        self.fail("Se adoptó el transporte Groq pendiente")
                self.assertEqual(fisico.intentos, 2)
                self.assertIn(propietario, servidor._cierres_groq_pendientes)
            finally:
                fisico.fallar = False
                servidor._cerrar_fachada_compatible()
            self.assertEqual(fisico.intentos, 3)
            self.assertNotIn(propietario, servidor._cierres_groq_pendientes)

    def test_groq_reintenta_cierre_fisico_anterior_y_nuevo_con_dueño(self):
        class Fisico(httpx.MockTransport):
            def __init__(self):
                super().__init__(lambda req: httpx.Response(200, json={"data": []}))
                self.abierto = True
                self.intentos = 0
                self.fallar = True

            def close(self):
                self.intentos += 1
                if self.fallar:
                    raise OSError("cierre físico rechazado")
                self.abierto = False

        clase_sdk = servidor.Groq

        for ambos in (False, True):
            with self.subTest(ambos=ambos), mock.patch.dict(os.environ, {
                "MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "anterior",
            }), mock.patch("groq._base_client.get_platform", return_value="Linux"):
                servidor._cerrar_fachada_compatible()
                creados = []

                def crear(**kwargs):
                    fisico = Fisico()
                    fisico.fallar = not creados or len(creados) == 1 and ambos
                    sdk = clase_sdk(http_client=httpx.Client(transport=fisico), **kwargs)
                    creados.append((sdk, fisico))
                    return sdk

                with mock.patch.object(servidor, "Groq", side_effect=crear):
                    anterior = servidor.client
                    derivado = anterior.with_options()
                    derivado.close()
                    self.assertEqual(creados[0][1].intentos, 0)
                    with mock.patch.dict(os.environ, {"GROQ_API_KEY": "nueva"}):
                        with self.assertRaisesRegex(OSError, "cierre físico"):
                            with TestClient(servidor.app):
                                self.fail("Se publicó pese a fallar la retirada")
                        self.assertFalse(hasattr(servidor.app.state, "runtime"))
                        nuevo, fisico_nuevo = creados[1]
                        fisico_anterior = creados[0][1]
                        self.assertTrue(anterior._client.is_closed)
                        self.assertTrue(fisico_anterior.abierto)
                        self.assertEqual(fisico_nuevo.abierto, ambos)
                        esperados = {anterior._prestamos_madeline}
                        if ambos:
                            esperados.add(nuevo._prestamos_madeline)
                        self.assertEqual(servidor._cierres_groq_pendientes, esperados)

                        fisico_anterior.fallar = False
                        anterior.close()
                        anterior.close()
                        self.assertEqual(fisico_anterior.intentos, 2)
                        self.assertFalse(fisico_anterior.abierto)
                        fisico_nuevo.fallar = False
                        with TestClient(servidor.app):
                            self.assertEqual(servidor.client.models.list().data, [])
                            self.assertFalse(servidor._cierres_groq_pendientes)
                        self.assertFalse(fisico_nuevo.abierto)
                        self.assertEqual(fisico_nuevo.intentos, 2 if ambos else 1)
                        self.assertTrue(all(not fisico.abierto for _, fisico in creados))

    def test_groq_no_repite_fisicos_confirmados_ni_cierra_en_paralelo(self):
        entro, liberar = threading.Event(), threading.Event()
        cierres = []

        class Principal(httpx.MockTransport):
            def close(self):
                cierres.append("principal")

        class Proxy(httpx.MockTransport):
            fallar = True

            def close(self):
                cierres.append("proxy")
                entro.set()
                if not liberar.wait(3):
                    raise TimeoutError("cierre físico ficticio")
                if self.fallar:
                    raise OSError("proxy incompleto")

        principal, proxy = Principal(lambda req: httpx.Response(200)), Proxy(lambda req: httpx.Response(200))
        http = httpx.Client(transport=principal, mounts={"all://": proxy, "https://": principal})
        sdk = servidor.Groq(api_key="test", http_client=http)
        propietario = servidor.PrestamosGroq(sdk)
        with ThreadPoolExecutor(max_workers=1) as executor:
            cierre = executor.submit(sdk.close)
            try:
                self.assertTrue(entro.wait(3))
                self.assertTrue(http.is_closed)
                with self.assertRaisesRegex(RuntimeError, "en curso"):
                    sdk.close()
            finally:
                liberar.set()
            with self.assertRaisesRegex(OSError, "proxy incompleto"):
                cierre.result(timeout=3)
        self.assertIn(propietario, servidor._cierres_groq_pendientes)
        proxy.fallar = False
        sdk.close()
        sdk.close()
        self.assertEqual(cierres, ["principal", "proxy", "proxy"])
        self.assertNotIn(propietario, servidor._cierres_groq_pendientes)

    def test_groq_publicacion_fallida_despues_de_retira_fisicamente_anterior(self):
        cerrados = []
        clase_sdk = servidor.Groq

        class Fisico(httpx.MockTransport):
            def close(self):
                cerrados.append(self)

        class EstadoFallido:
            def __setattr__(self, nombre, valor):
                raise ValueError("no se pudo publicar")

        async def intentar(app):
            servidor._iniciar_runtime(app)

        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "anterior"}):
            servidor._cerrar_fachada_compatible()
            creados = []

            def crear(**kwargs):
                fisico = Fisico(lambda req: httpx.Response(200))
                creados.append(fisico)
                return clase_sdk(http_client=httpx.Client(transport=fisico), **kwargs)

            with mock.patch.object(servidor, "Groq", side_effect=crear):
                anterior = servidor.client
                app = mock.Mock(state=EstadoFallido())
                with mock.patch.dict(os.environ, {"GROQ_API_KEY": "nueva"}):
                    with self.assertRaisesRegex(ValueError, "no se pudo publicar"):
                        asyncio.run(intentar(app))
                self.assertEqual(cerrados, creados)
                self.assertTrue(anterior.is_closed())
                self.assertFalse(hasattr(app.state, "runtime"))
                self.assertIsNone(servidor.memoria._runtime)
                self.assertFalse(servidor._cierres_groq_pendientes)
                self.assertIsNot(servidor.client, anterior)
                servidor._cerrar_fachada_compatible()

    def test_groq_cierre_publico_no_se_intercala_con_transferencia(self):
        def enviar(_cliente, request, **kwargs):
            return httpx.Response(200, json={"data": []}, request=request)

        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "test"}), \
             mock.patch("groq._base_client.get_platform", return_value="Linux"):
            servidor._cerrar_fachada_compatible()
            with mock.patch.object(httpx.Client, "send", new=enviar):
                anterior = servidor.client
            entro, seguir = threading.Event(), threading.Event()
            crear = servidor._crear_proveedores

            def crear_bloqueado(**argumentos):
                entro.set()
                if not seguir.wait(3):
                    raise TimeoutError("transferencia ficticia")
                return crear(**argumentos)

            def arrancar():
                with TestClient(servidor.app):
                    self.assertIs(servidor.client, anterior)
                    self.assertEqual(servidor.client.models.list().data, [])

            with mock.patch.object(servidor, "_crear_proveedores", side_effect=crear_bloqueado), \
                 ThreadPoolExecutor(max_workers=1) as executor:
                arranque = executor.submit(arrancar)
                try:
                    self.assertTrue(entro.wait(3))
                    for _ in range(2):
                        with self.assertRaisesRegex(RuntimeError, "durante la transferencia"):
                            anterior.close()
                    self.assertFalse(anterior.is_closed())
                finally:
                    seguir.set()
                arranque.result(timeout=3)
            anterior.close()
            self.assertTrue(anterior.is_closed())

    def test_groq_transporte_previamente_cerrado_se_reemplaza(self):
        def enviar(cliente, request, **kwargs):
            self.assertFalse(cliente.is_closed)
            return httpx.Response(200, json={"data": []}, request=request)

        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "test"}), \
             mock.patch("groq._base_client.get_platform", return_value="Linux"), \
             mock.patch.object(httpx.Client, "send", new=enviar):
            servidor._cerrar_fachada_compatible()
            anterior = servidor.client
            anterior.close()
            anterior.close()
            with TestClient(servidor.app):
                nuevo = servidor.client
                self.assertIsNot(nuevo, anterior)
                self.assertEqual(nuevo.models.list().data, [])
            self.assertTrue(nuevo.is_closed())

    def test_groq_rechaza_transporte_cerrado_por_debajo_del_sdk_durante_transferencia(self):
        with mock.patch.dict(os.environ, {"MADELINE_LLM_PROVIDER": "groq", "GROQ_API_KEY": "test"}):
            servidor._cerrar_fachada_compatible()
            anterior = servidor.client
            crear = servidor._crear_proveedores

            def simular_cierre(**argumentos):
                proveedores = crear(**argumentos)
                httpx.Client.close(anterior._client)
                return proveedores

            with mock.patch.object(servidor, "_crear_proveedores", side_effect=simular_cierre):
                with self.assertRaisesRegex(RuntimeError, "transporte Groq cerrado"):
                    with TestClient(servidor.app):
                        self.fail("Se adoptó un transporte cerrado")
            self.assertFalse(hasattr(servidor.app.state, "runtime"))
            self.assertIsNot(servidor.client, anterior)
            servidor._cerrar_fachada_compatible()

    def test_modelo_stt_permanece_fijo_durante_el_lifespan(self):
        with mock.patch.dict(os.environ, {
            "MADELINE_LLM_PROVIDER": "groq",
            "GROQ_API_KEY": "test",
            "MADELINE_WHISPER_MODELO": "modelo-inicial",
        }):
            with TestClient(servidor.app):
                os.environ["MADELINE_WHISPER_MODELO"] = "modelo-posterior"
                proveedor = servidor.obtener_stt_provider()
                with mock.patch.object(servidor.client.audio.transcriptions, "create",
                                       return_value=mock.Mock(text="hola")) as transcribir:
                    self.assertEqual(asyncio.run(proveedor.transcribir(b"audio", "voz.wav")), "hola")
                self.assertEqual(transcribir.call_args.kwargs["model"], "modelo-inicial")

    def test_stop_requiere_identidad_propia_y_respuesta_coherente(self):
        from services.llm.providers.ollama_lifecycle import CommandResult
        unidad = "madeline-ollama-11435-prueba.service"
        original = (f"Id={unidad}\nLoadState=loaded\nActiveState=active\nSubState=running\n"
                    "ControlGroup=/unidad\nMainPID=42\n")
        casos = {
            "otra": original.replace(unidad, "otra.service"),
            "contradictoria": "Id=otra.service\nLoadState=not-found\nActiveState=active\nSubState=running\n",
            "sin_id": original.split("\n", 1)[1],
            "desconocido": original.replace("loaded", "desconocido"),
            "duplicado": original + "Id=otra.service\n",
            "timeout": None,
            "propia": original,
        }

        async def retener(coordinador):
            async with coordinador.slot_conversacion() as ticket:
                coordinador.marcar_running(ticket, verificar_fin=True)
                coordinador.marcar_draining(ticket)

        for caso, salida in casos.items():
            with self.subTest(caso=caso):
                comandos = []

                def ejecutar(cmd, **kwargs):
                    comandos.append(cmd[2])
                    if salida is None:
                        raise TimeoutError("show ficticio")
                    if cmd[2] == "stop":
                        return CommandResult(0, "", "")
                    return CommandResult(0, salida, "")

                gestor = OllamaServerManager(command_runner=ejecutar, register_atexit=False)
                gestor._unit_name = unidad
                gestor._control_group = "/unidad"
                gestor._main_pid = 42
                gestor._main_starttime = 1234
                asyncio.run(retener(gestor.coordinator))
                prefijo = "services.llm.providers.ollama_lifecycle."
                with mock.patch.object(gestor, "descubrir_runners"), \
                     mock.patch.object(gestor, "_cgroup_vacio", return_value=True), \
                     mock.patch(prefijo + "parsear_stat_proc", return_value=mock.Mock(starttime=1234)), \
                     mock.patch(prefijo + "_verificar_proc_cgroup_pertenece", return_value=True):
                    self.assertFalse(gestor.detener())
                self.assertEqual(comandos, ["show"])
                if caso == "propia":
                    self.assertIn("identidad de cgroup", gestor.coordinator.motivo_estado)
                self.assertEqual(gestor.unit_name, unidad)
                self.assertTrue(gestor.coordinator.tiene_inferencia_sin_verificar())

    def test_pid_ausente_o_cambiado_impide_la_detencion(self):
        from services.llm.providers.ollama_lifecycle import CommandResult

        for pid in (None, 0, 43):
            with self.subTest(pid=pid):
                salida = ("Id=madeline-ollama-11435-prueba.service\nLoadState=loaded\n"
                          "ActiveState=active\nSubState=running\nControlGroup=/unidad\n")
                if pid is not None:
                    salida += f"MainPID={pid}\n"
                comando = mock.Mock(return_value=CommandResult(0, salida, ""))
                gestor = OllamaServerManager(command_runner=comando, register_atexit=False)
                gestor._unit_name = "madeline-ollama-11435-prueba.service"
                gestor._control_group = "/unidad"
                gestor._main_pid = 42
                gestor._main_starttime = 1234
                with mock.patch.object(gestor, "descubrir_runners"):
                    self.assertFalse(gestor.detener(plazo=servidor.time.monotonic() + 1))
                self.assertEqual([c.args[0][2] for c in comando.call_args_list], ["show"])

    def test_stop_no_se_despacha_si_cambia_proceso_invocacion_o_job(self):
        from services.llm.providers.ollama_lifecycle import CommandResult

        unidad = "madeline-ollama-11435-prueba.service"
        prefijo = "services.llm.providers.ollama_lifecycle."
        for cambio in ("pid_reciclado", "unidad_reemplazada", "otra_invocacion", "job_reinicio"):
            with self.subTest(cambio=cambio):
                momento = {"inicio": 1234, "invocacion": "1" * 32}
                comandos = []

                def ejecutar(cmd, **kwargs):
                    comandos.append(cmd[2])
                    self.assertIn("InvocationID", cmd)
                    self.assertIn("Job", cmd)
                    if cambio == "otra_invocacion":
                        momento["invocacion"] = "2" * 32
                    job = "99" if cambio == "job_reinicio" else "0"
                    salida = (f"Id={unidad}\nLoadState=loaded\nActiveState=active\nSubState=running\n"
                              f"ControlGroup=/unidad\nMainPID=42\nJob={job}\n"
                              f'InvocationID={momento["invocacion"]}\n')
                    return CommandResult(0, salida, "")

                def comprobar_cgroup(*args, **kwargs):
                    if cambio == "pid_reciclado":
                        momento["inicio"] = 2000
                    if cambio == "unidad_reemplazada":
                        momento["invocacion"] = "2" * 32
                    return True

                gestor = OllamaServerManager(command_runner=ejecutar, register_atexit=False)
                gestor._unit_name = unidad
                gestor._control_group = "/unidad"
                gestor._main_pid = 42
                gestor._main_starttime = 1234
                coord = gestor.coordinator

                async def retener():
                    async with coord.slot_conversacion() as ticket:
                        coord.marcar_running(ticket, verificar_fin=True)
                        coord.marcar_draining(ticket)

                asyncio.run(retener())
                with mock.patch.object(gestor, "descubrir_runners"), \
                     mock.patch(prefijo + "parsear_stat_proc",
                                side_effect=lambda *_a, **_kw: mock.Mock(starttime=momento["inicio"])), \
                     mock.patch(prefijo + "_verificar_proc_cgroup_pertenece", side_effect=comprobar_cgroup):
                    self.assertFalse(gestor.detener())
                self.assertEqual(comandos, ["show"])
                self.assertEqual(gestor.unit_name, unidad)
                self.assertEqual(coord.estado_actual_snapshot()["ticket_estado"], "DRAINING")
                if cambio == "job_reinicio":
                    self.assertIn("trabajo pendiente", coord.motivo_estado)
                if cambio == "pid_reciclado":
                    self.assertEqual(momento["inicio"], 2000)
                if cambio in ("unidad_reemplazada", "otra_invocacion"):
                    self.assertEqual(momento["invocacion"], "2" * 32)

    def test_drenaje_interno_tambien_verifica_la_unidad_antes_de_stop(self):
        from services.llm.providers.ollama_lifecycle import CommandResult

        async def retener(coordinador):
            async with coordinador.slot_conversacion() as ticket:
                coordinador.marcar_running(ticket, verificar_fin=True)
                coordinador.marcar_draining(ticket)

        ejecutar = mock.Mock(return_value=CommandResult(
            0, "LoadState=loaded\nActiveState=active\nControlGroup=/unidad\nMainPID=0\n", ""
        ))
        gestor = OllamaServerManager(command_runner=ejecutar, register_atexit=False)
        gestor._unit_name = "madeline-ollama-11435-prueba.service"
        gestor._control_group = "/unidad"
        gestor._main_pid = 42
        gestor._main_starttime = 1234
        asyncio.run(retener(gestor.coordinator))
        with mock.patch.object(gestor, "descubrir_runners"):
            self.assertFalse(gestor.detener())
        self.assertTrue(gestor.coordinator.tiene_inferencia_sin_verificar())
        self.assertEqual([c.args[0][2] for c in ejecutar.call_args_list], ["show"])
