"""Batería de pruebas de Stage 4.4 — U-4.4 (estado conversacional formal e inmutable).

Cubre los 9 criterios de aceptación:
1. Inmutabilidad real y validación estricta de tipos.
2. Precedencia determinista de fases conversacionales.
3. Catálogo exhaustivo de 43 comandos reales y clasificación semántica.
4. Aislamiento estricto entre canales ``pc`` y ``telefono``.
5. Entidad ``cancion`` aislada por origen con TTL y limpieza.
6. Ciclo completo de confirmaciones y precedencia antes de corrección/repetición.
7. Vigencia uniforme (fronteras 30/31, 60/61, 120/121, 300/301) y cota LRU.
8. Adaptadores MutableMapping/MutableSequence y cancelación de repetición de memoria.
9. Contratos HTTP Android/Flutter por origen.
"""

import aislamiento_escritorio  # noqa: F401
import entorno  # noqa: F401

import asyncio
import dataclasses
import os
import threading
import time
import unittest
from types import MappingProxyType, SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

import core.conversacion as conv
import core.state as state
import madeline_server as ms
import memoria
from core.conversacion import (
    COMANDOS_CONTROL_CONFIRMACION,
    COMANDOS_INFORMATIVOS,
    COMANDOS_OPERATIVOS,
    CategoriaAccion,
    FaseConversacional,
    GestorEstadoConversacional,
    NaturalezaComando,
    PoliticaVigencia,
    ResultadoSnapshot,
    clasificar_categoria_accion,
    clasificar_naturaleza_comando,
    evaluar_fase_conversacional,
)
from core.models import AccionLocalReciente, TurnoConversacion
from resultado import EstadoResultado, Resultado
from services.llm import LLMResponse


class _SubStrMutable(str):
    def __new__(cls, texto):
        inst = super().__new__(cls, texto)
        inst.extra = []
        return inst


class _ObjetoArbitrario:
    def __init__(self, valor):
        self.valor = valor

    def __str__(self):
        return f"obj:{self.valor}"


class TestEstadoConversacionalU44(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._prev_acciones = dict(ms.acciones_locales_recientes)
        self._prev_llm_inyectado = ms._llm_inyectado
        ms.gestor_estado_conversacional.reiniciar_todo()
        ms.memoria_contexto.clear()
        ms._llm_inyectado = None
        entorno.vaciar_memoria()
        self.addCleanup(self._limpiar)

    def _limpiar(self):
        hilo = memoria._hilo_segundo_plano
        if hilo is not None:
            hilo.join(timeout=2.0)
        ms.gestor_estado_conversacional.reiniciar_todo()
        ms.memoria_contexto.clear()
        ms.acciones_locales_recientes.update(self._prev_acciones)
        ms._llm_inyectado = self._prev_llm_inyectado
        with memoria._lock_admision:
            if memoria.runtime_actual() is None and memoria._activas_previas == 0:
                memoria._permitir_admision_previa = True
        entorno.vaciar_memoria()

    def test_01_inmutabilidad_real_y_validacion_estricta(self):
        g = GestorEstadoConversacional()
        t0 = 100.0
        args_orig = {"lista": [1, 2], "meta": {"k": "v"}}
        evid_orig = {"address": "0xabc", "tags": ["a"]}
        res = Resultado(True, "movida", evidencia=evid_orig, estado=EstadoResultado.SUCCESS)

        g.registrar_turno("pc", "hola", "qué tal", timestamp=t0)
        g.registrar_accion_local("pc", "mover_ventana", args_orig, res, timestamp=t0)
        g.fijar_confirmacion("pc", "energia", {"accion": "apagar", "anidado": {"x": 1}}, timestamp=t0)

        # Mutar estructuras de entrada no afecta al estado interno.
        args_orig["lista"].append(99)
        args_orig["meta"]["k"] = "mutado"
        evid_orig["tags"].append("mutado")
        res.evidencia["address"] = "0x999"

        snap = g.obtener_instantanea("pc", ahora=t0)
        self.assertIsInstance(snap.entidades_activas, MappingProxyType)
        self.assertIsInstance(snap.accion_reciente.resultado, ResultadoSnapshot)
        self.assertEqual(snap.accion_reciente.args["lista"], (1, 2))
        self.assertEqual(snap.accion_reciente.args["meta"]["k"], "v")
        self.assertEqual(snap.accion_reciente.resultado.evidencia["address"], "0xabc")
        self.assertEqual(snap.accion_reciente.resultado.evidencia["tags"], ("a",))

        with self.assertRaises(TypeError):
            snap.entidades_activas["otra"] = None
        with self.assertRaises(TypeError):
            snap.accion_reciente.args["otra"] = 1
        with self.assertRaises(TypeError):
            snap.accion_reciente.resultado.evidencia["otra"] = 1
        with self.assertRaises(TypeError):
            snap.confirmacion_pendiente.args["otra"] = 1
        with self.assertRaises(TypeError):
            snap.turnos_calientes[0] = None
        with self.assertRaises((AttributeError, dataclasses.FrozenInstanceError)):
            snap.fase = FaseConversacional.INACTIVA

        # Validación estricta en APIs tipadas.
        for malo in (SimpleNamespace(a=1), _ObjetoArbitrario("x"), _SubStrMutable("s")):
            with self.subTest(malo=type(malo).__name__):
                with self.assertRaises(TypeError):
                    g.fijar_confirmacion("pc", "energia", {"bad": malo}, timestamp=t0)
                with self.assertRaises(TypeError):
                    g.registrar_entidad("pc", "tema", "valor", {"bad": malo}, timestamp=t0)

        # Degradación no estricta a str puro en ultimo_resultado.
        g.fijar_ultimo_resultado("pc", _ObjetoArbitrario("hola"), timestamp=t0)
        snap2 = g.obtener_instantanea("pc", ahora=t0)
        self.assertIs(type(snap2.ultimo_resultado), str)
        self.assertEqual(snap2.ultimo_resultado, "obj:hola")

    def test_02_precedencia_determinista_de_fases(self):
        g = GestorEstadoConversacional()
        t0 = 200.0
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.INACTIVA)

        # Entidad sola -> ACTIVA_TIBIA
        g.registrar_entidad("pc", "cancion", "Track 1", {}, timestamp=t0)
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.ACTIVA_TIBIA)

        # Turno caliente supera ACTIVA_TIBIA
        g.registrar_turno("pc", "u", "a", timestamp=t0)
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.ACTIVA_CALIENTE)

        # PENDING supera ACTIVA_CALIENTE
        g.registrar_accion_local(
            "pc",
            "abrir_aplicacion",
            {"app_name": "Steam"},
            Resultado(True, "Abriendo Steam...", estado=EstadoResultado.PENDING),
            timestamp=t0,
        )
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.ACCION_EN_PROGRESO)

        # Confirmación supera PENDING
        g.fijar_confirmacion("pc", "energia", {"accion": "apagar"}, timestamp=t0)
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.ESPERANDO_CONFIRMACION)

        # Cancelar confirmación con PENDING vigente -> ACCION_EN_PROGRESO
        estado_c, _ = g.resolver_confirmacion("pc", "no, olvídalo", ahora=t0 + 1)
        self.assertEqual(estado_c, "CANCELADA")
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0 + 1).fase, FaseConversacional.ACCION_EN_PROGRESO)

        # Expirar confirmación con acción verificada reciente (sin turnos calientes) -> ACTIVA_CALIENTE (fix L417)
        g_sin_turnos = GestorEstadoConversacional()
        g_sin_turnos.registrar_accion_local(
            "pc",
            "ajustar_volumen",
            {"accion": "subir"},
            Resultado(True, "Volumen arriba", estado=EstadoResultado.SUCCESS),
            timestamp=t0 + 1,
        )
        self.assertEqual(g_sin_turnos.obtener_instantanea("pc", ahora=t0 + 1).fase, FaseConversacional.ACTIVA_CALIENTE)
        g_sin_turnos.registrar_accion_local(
            "pc",
            "ajustar_volumen",
            {"accion": "subir"},
            Resultado(False, "Falló volumen", estado=EstadoResultado.FAILURE),
            timestamp=t0 + 2,
        )
        self.assertEqual(g_sin_turnos.obtener_instantanea("pc", ahora=t0 + 2).fase, FaseConversacional.ACTIVA_CALIENTE)

        # Expirar confirmación con turno caliente (sin PENDING) -> ACTIVA_CALIENTE
        g.registrar_accion_local(
            "pc",
            "ajustar_volumen",
            {"accion": "subir"},
            Resultado(True, "Volumen arriba", estado=EstadoResultado.SUCCESS),
            timestamp=t0 + 1,
        )
        g.fijar_confirmacion("pc", "energia", {"accion": "apagar"}, timestamp=t0 + 1)
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0 + 32).fase, FaseConversacional.ACTIVA_CALIENTE)

        # Función pura directa
        self.assertEqual(
            evaluar_fase_conversacional(
                confirmacion_vigente=False,
                accion_reciente=None,
                turnos_calientes=(),
                turnos_tibios=(),
                entidades_activas={},
                ultimo_resultado_vigente=False,
            ),
            FaseConversacional.INACTIVA,
        )

    def test_03_catalogo_exhaustivo_43_comandos_y_clasificacion(self):
        todos = COMANDOS_CONTROL_CONFIRMACION | COMANDOS_INFORMATIVOS | COMANDOS_OPERATIVOS
        self.assertEqual(len(todos), 56)
        self.assertTrue(COMANDOS_CONTROL_CONFIRMACION.isdisjoint(COMANDOS_INFORMATIVOS))
        self.assertTrue(COMANDOS_CONTROL_CONFIRMACION.isdisjoint(COMANDOS_OPERATIVOS))
        self.assertTrue(COMANDOS_INFORMATIVOS.isdisjoint(COMANDOS_OPERATIVOS))

        # Contraste dinámico con TOOLS_FUNCIONES y comandos clave de madeline_server.
        esperados = set(ms.TOOLS_FUNCIONES.keys()) | {
            "control_energia",
            "respuesta_busqueda",
            "confirmacion_cancelada",
            "confirmar_accion",
            "charla",
            "clima",
            "captura",
            "bluetooth",
            "energia",
            "memoria_guardar",
            "memoria_olvidar",
            "memoria_consultar",
            "multimedia",
            "radio_musica",
            "recordatorio",
            "volumen",
        }
        faltantes = esperados - todos
        self.assertEqual(faltantes, set(), f"Comandos sin catalogar: {faltantes}")

        self.assertEqual(clasificar_naturaleza_comando("captura"), NaturalezaComando.OPERATIVO)
        self.assertEqual(clasificar_naturaleza_comando("tomar_captura"), NaturalezaComando.OPERATIVO)
        self.assertEqual(clasificar_naturaleza_comando("analizar_pantalla"), NaturalezaComando.INFORMATIVO)

        self.assertEqual(
            clasificar_categoria_accion(
                "clima",
                Resultado(False, "Sin red", estado=EstadoResultado.FAILURE),
            ),
            CategoriaAccion.CONSULTA_INFORMATIVA_FALLIDA,
        )
        with mock.patch.object(conv.log, "warning") as aviso:
            self.assertEqual(
                clasificar_categoria_accion(
                    "comando_inexistente_xyz",
                    Resultado(True, "ok", estado=EstadoResultado.SUCCESS),
                ),
                CategoriaAccion.ACCION_DESCONOCIDA,
            )
            aviso.assert_called_once()
        with mock.patch.object(conv.log, "warning") as aviso_p:
            self.assertEqual(
                clasificar_categoria_accion(
                    "clima",
                    Resultado(True, "cargando", estado=EstadoResultado.PENDING),
                ),
                CategoriaAccion.RESULTADO_INFORMATIVO,
            )
            aviso_p.assert_called_once()

        # CONTROL_CONFIRMACION y tools LLM no sobreescriben accion_reciente.
        g = GestorEstadoConversacional()
        g.registrar_accion_local(
            "pc",
            "ajustar_volumen",
            {"accion": "subir"},
            Resultado(True, "ok", estado=EstadoResultado.SUCCESS),
            timestamp=10.0,
        )
        g.registrar_accion_local("pc", "confirmacion_cancelada", {}, "Cancelado.", timestamp=11.0)
        g.registrar_resultado_herramienta("pc", "buscar_en_web", "Resultado web", timestamp=12.0)
        self.assertEqual(g.obtener_instantanea("pc", ahora=12.0).accion_reciente.comando, "ajustar_volumen")

    def test_04_aislamiento_estricto_pc_telefono(self):
        g = GestorEstadoConversacional()
        t0 = 50.0
        g.registrar_turno("pc", "u_pc", "a_pc", timestamp=t0)
        g.registrar_turno("telefono", "u_tel", "a_tel", timestamp=t0)
        g.registrar_accion_local(
            "pc",
            "ajustar_volumen",
            {"accion": "subir"},
            Resultado(True, "pc vol", estado=EstadoResultado.SUCCESS),
            timestamp=t0,
        )
        g.registrar_accion_local(
            "telefono",
            "abrir_aplicacion",
            {"app_name": "Steam"},
            Resultado(True, "tel steam", estado=EstadoResultado.PENDING),
            timestamp=t0,
        )
        g.fijar_confirmacion("pc", "energia", {"accion": "apagar"}, timestamp=t0)
        g.registrar_entidad("telefono", "cancion", "Solo Teléfono", {}, timestamp=t0)

        snap_pc = g.obtener_instantanea("pc", ahora=t0)
        snap_tel = g.obtener_instantanea("telefono", ahora=t0)
        self.assertEqual(snap_pc.fase, FaseConversacional.ESPERANDO_CONFIRMACION)
        self.assertEqual(snap_tel.fase, FaseConversacional.ACCION_EN_PROGRESO)
        self.assertEqual(snap_pc.turnos_calientes[0].usuario, "u_pc")
        self.assertEqual(snap_tel.turnos_calientes[0].usuario, "u_tel")
        self.assertNotIn("cancion", snap_pc.entidades_activas)
        self.assertEqual(snap_tel.entidades_activas["cancion"].valor, "Solo Teléfono")

    def test_05_cancion_por_origen_con_ttl_y_limpieza(self):
        t0 = 300.0
        with mock.patch.object(time, "monotonic", return_value=t0):
            ms.gestor_estado_conversacional.registrar_accion_local(
                "pc",
                "info_cancion",
                {},
                Resultado(True, "Actualmente está sonando: Resurrections - Lena Raine", estado=EstadoResultado.SUCCESS),
            )
            self.assertEqual(ms.memoria_contexto["cancion"], "Resurrections - Lena Raine")
            self.assertIsNone(ms.memoria_contexto.obtener_cancion("telefono"))
            self.assertIn("Resurrections", ms.contexto_para_pregunta("¿quién canta esta canción?", origen="pc"))
            self.assertEqual(ms.contexto_para_pregunta("¿quién canta esta canción?", origen="telefono"), "")

        # Expira tras > 300 s
        with mock.patch.object(time, "monotonic", return_value=t0 + 301.0):
            self.assertIsNone(ms.memoria_contexto["cancion"])
            self.assertEqual(ms.contexto_para_pregunta("¿quién canta esta canción?", origen="pc"), "")

        # Se limpia cuando no hay canción sonando
        with mock.patch.object(time, "monotonic", return_value=t0 + 400.0):
            ms.gestor_estado_conversacional.registrar_accion_local(
                "pc",
                "info_cancion",
                {},
                Resultado(True, "Actualmente está sonando: First Steps", estado=EstadoResultado.SUCCESS),
            )
            self.assertEqual(ms.memoria_contexto["cancion"], "First Steps")
            ms.gestor_estado_conversacional.registrar_resultado_herramienta(
                "pc", "info_cancion", "No hay música sonando ahora."
            )
            self.assertIsNone(ms.memoria_contexto["cancion"])

    async def test_06_ciclo_completo_confirmaciones_y_precedencia(self):
        with mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)), \
             mock.patch.object(ms, "control_energia", return_value="Apagando...") as energia, \
             mock.patch.object(ms, "cerrar_todo", return_value="Cerrando todo...") as cerrar_todo:
            # 1) energia: confirmar ejecuta una sola vez y no deja confirmación pendiente.
            ms.memoria_contexto.fijar_confirmacion({"accion": "apagar"}, origen="pc", comando="energia")
            resp1 = await ms.procesar_mensaje(ms.ChatRequest(message="sí"), origen="pc")
            self.assertIn("Apagando", resp1.response)
            energia.assert_called_once_with(accion="apagar")
            self.assertIsNone(ms.gestor_estado_conversacional.obtener_confirmacion("pc"))

            # Un segundo "sí" no repite energia.
            with mock.patch.object(ms, "obtener_llm_provider_async", return_value=mock.Mock(
                nombre="groq",
                generar_respuesta=mock.AsyncMock(return_value=LLMResponse(texto="¿Sí qué?")),
            )):
                await ms.procesar_mensaje(ms.ChatRequest(message="sí"), origen="pc")
            energia.assert_called_once()

            # 2) cerrar_todo preserva comando original
            ms.memoria_contexto.fijar_confirmacion({}, origen="telefono", comando="cerrar_todo")
            resp2 = await ms.procesar_mensaje(ms.ChatRequest(message="confirmo"), origen="telefono")
            self.assertIn("Cerrando todo", resp2.response)
            cerrar_todo.assert_called_once()

            # 3) "no, olvídalo" y "hazlo otra vez" resuelven/consumen antes de corrección/repetición
            ms.memoria_contexto.fijar_confirmacion({"accion": "apagar"}, origen="pc", comando="energia")
            resp_cancel = await ms.procesar_mensaje(ms.ChatRequest(message="no, olvídalo"), origen="pc")
            self.assertIn("Cancelado", resp_cancel.response)
            self.assertIsNone(ms.gestor_estado_conversacional.obtener_confirmacion("pc"))

            # Con ultima acción energia previa, "hazlo otra vez" descarta la confirmación
            # pendiente anterior y procesar_repeticion_accion pide una nueva confirmación
            # segura sin ejecutar energía de nuevo.
            ms.memoria_contexto.fijar_confirmacion({"accion": "apagar"}, origen="pc", comando="energia")
            resp_rep_energia = await ms.procesar_mensaje(ms.ChatRequest(message="hazlo otra vez"), origen="pc")
            self.assertIsInstance(resp_rep_energia, ms.ChatResponse)
            self.assertIn("¿Confirmas", resp_rep_energia.response)
            energia.assert_called_once()

            # Con una acción no destructiva previa, "hazlo otra vez" y "hazlo de nuevo"
            # descartan/consumen la confirmación pendiente sin dejarla activa ni ejecutar energía.
            ms.gestor_estado_conversacional.registrar_accion_local(
                "pc",
                "ajustar_volumen",
                {"accion": "setear", "porcentaje": 50},
                Resultado(True, "Volumen al 50%.", estado=EstadoResultado.SUCCESS),
            )
            with mock.patch.object(ms, "ajustar_volumen", return_value="Volumen al 50%."):
                ms.memoria_contexto.fijar_confirmacion({"accion": "apagar"}, origen="pc", comando="energia")
                resp_desc = await ms.procesar_mensaje(ms.ChatRequest(message="hazlo otra vez"), origen="pc")
                self.assertIsInstance(resp_desc, ms.ChatResponse)
                self.assertIsNone(ms.gestor_estado_conversacional.obtener_confirmacion("pc"))
                energia.assert_called_once()

                ms.memoria_contexto.fijar_confirmacion({"accion": "apagar"}, origen="pc", comando="energia")
                resp_desc2 = await ms.procesar_mensaje(ms.ChatRequest(message="hazlo de nuevo"), origen="pc")
                self.assertIsInstance(resp_desc2, ms.ChatResponse)
                self.assertIsNone(ms.gestor_estado_conversacional.obtener_confirmacion("pc"))
                energia.assert_called_once()

        # 4) Frontera TTL confirmación 30.0 / 30.1
        g = GestorEstadoConversacional()
        g.fijar_confirmacion("pc", "energia", {"accion": "apagar"}, timestamp=100.0)
        self.assertIsNotNone(g.obtener_confirmacion("pc", ahora=130.0))
        self.assertIsNone(g.obtener_confirmacion("pc", ahora=131.0))

    async def test_07_vigencia_uniforme_y_cota_entidades(self):
        g = GestorEstadoConversacional(PoliticaVigencia(max_entidades_activas=4))
        t0 = 1000.0
        g.fijar_confirmacion("pc", "energia", {"accion": "apagar"}, timestamp=t0)
        g.registrar_turno("pc", "hola", "hola", timestamp=t0)
        g.registrar_accion_local(
            "pc",
            "abrir_aplicacion",
            {"app_name": "Steam"},
            Resultado(True, "Abriendo", estado=EstadoResultado.PENDING),
            timestamp=t0,
        )
        g.fijar_ultimo_resultado("pc", "ultimo", timestamp=t0)

        self.assertEqual(g.obtener_instantanea("pc", ahora=t0 + 30.0).fase, FaseConversacional.ESPERANDO_CONFIRMACION)
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0 + 31.0).fase, FaseConversacional.ACCION_EN_PROGRESO)
        self.assertEqual(len(g.obtener_instantanea("pc", ahora=t0 + 60.0).turnos_calientes), 1)
        self.assertEqual(len(g.obtener_instantanea("pc", ahora=t0 + 61.0).turnos_tibios), 1)
        self.assertIsNotNone(g.obtener_instantanea("pc", ahora=t0 + 120.0).accion_reciente)
        self.assertIsNone(g.obtener_instantanea("pc", ahora=t0 + 121.0).accion_reciente)
        self.assertIsNotNone(g.obtener_instantanea("pc", ahora=t0 + 300.0).ultimo_resultado)
        self.assertIsNone(g.obtener_instantanea("pc", ahora=t0 + 301.0).ultimo_resultado)
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0 + 301.0).fase, FaseConversacional.INACTIVA)

        # Cota LRU = 4 entidades
        for i in range(5):
            g.registrar_entidad("pc", f"e{i}", f"v{i}", {}, timestamp=t0 + i)
        snap = g.obtener_instantanea("pc", ahora=t0 + 5.0)
        self.assertEqual(len(snap.entidades_activas), 4)
        self.assertNotIn("e0", snap.entidades_activas)
        self.assertIn("e4", snap.entidades_activas)

        # PENDING expirada (> 120 s) no debe decir que sigue cargando en procesar_mensaje.
        with mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)), \
             mock.patch.object(time, "monotonic", return_value=t0):
            ms.gestor_estado_conversacional.registrar_accion_local(
                "pc",
                "abrir_aplicacion",
                {"app_name": "Steam"},
                Resultado(True, "Abriendo", estado=EstadoResultado.PENDING),
                timestamp=t0,
            )
        stub_generar = mock.AsyncMock(
            return_value=LLMResponse(texto="No tengo constancia de esa apertura.", finish_reason="stop")
        )
        with mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)), \
             mock.patch.object(ms, "obtener_llm_provider_async", return_value=mock.Mock(nombre="groq")), \
             mock.patch.object(ms, "_generar_con_proveedor", stub_generar), \
             mock.patch.object(time, "monotonic", return_value=t0 + 121.0):
            resp = await ms.procesar_mensaje(ms.ChatRequest(message="¿ya abrió?"), origen="pc")
            self.assertNotIn("cargando en segundo plano", resp.response)
            stub_generar.assert_awaited_once()

    async def test_08_adaptadores_compat_y_cancelacion_repeticion_memoria(self):
        self.assertIs(ms.gestor_estado_conversacional, state.gestor_estado_conversacional)
        self.assertIs(ms.historiales_por_origen, state.historiales_por_origen)
        self.assertIs(ms.acciones_locales_recientes, state.acciones_locales_recientes)
        self.assertIs(ms.memoria_contexto, state.memoria_contexto)
        self.assertIs(ms.historial_chat, state.historial_chat)

        lista_pc = ms.historiales_por_origen["pc"]
        turno1 = TurnoConversacion("u1", "a1", timestamp=time.monotonic())
        lista_pc.append(turno1)
        self.assertEqual(len(ms.historial_chat), 2)
        self.assertEqual(ms.historial_chat[0], {"role": "user", "content": "u1"})
        turno2 = TurnoConversacion("u2", "a2", timestamp=time.monotonic())
        lista_pc[0] = turno2
        self.assertEqual(ms.historial_chat[0]["content"], "u2")
        self.assertEqual(lista_pc.pop(), turno2)
        self.assertEqual(len(ms.historial_chat), 0)
        ms.historiales_por_origen["pc"] = [turno1]
        self.assertIs(ms.historiales_por_origen["pc"], lista_pc)
        self.assertEqual(len(ms.gestor_estado_conversacional.obtener_instantanea("pc").turnos_calientes), 1)

        with self.assertRaises(TypeError):
            del ms.historiales_por_origen["pc"]
        with self.assertRaises(TypeError):
            del ms.acciones_locales_recientes["pc"]

        ms.historiales_por_origen.update({"telefono": [turno2]})
        ms.historiales_por_origen |= {"pc": [turno1]}
        ms.acciones_locales_recientes.clear()
        self.assertIsNone(ms.acciones_locales_recientes["pc"])
        self.assertIsNone(ms.acciones_locales_recientes["telefono"])

        # Round-trip de _confirmaciones y _ultimos_resultados legacy
        ms.memoria_contexto._confirmaciones["pc"] = {"data": {"accion": "apagar"}, "timestamp": time.monotonic()}
        prev_conf = dict(ms.memoria_contexto._confirmaciones)
        ms.memoria_contexto._confirmaciones = prev_conf
        self.assertEqual(ms.memoria_contexto.obtener_confirmacion("pc"), {"accion": "apagar"})

        ms.memoria_contexto._ultimos_resultados["telefono"] = "res_tel"
        prev_res = dict(ms.memoria_contexto._ultimos_resultados)
        ms.memoria_contexto._ultimos_resultados = prev_res
        self.assertEqual(ms.memoria_contexto.obtener_ultimo_resultado("telefono"), "res_tel")

        # CancelledError durante REPETICION_ACCION de memoria no escribe estado tardío.
        entro, liberar = threading.Event(), threading.Event()
        ts_inicial = time.monotonic()
        ms.gestor_estado_conversacional.registrar_accion_local(
            "pc",
            "memoria_guardar",
            {"dato": "mi color es verde"},
            Resultado(True, "guardado inicial", estado=EstadoResultado.SUCCESS),
            timestamp=ts_inicial,
        )

        def guardar_lento(**_kwargs):
            entro.set()
            liberar.wait(timeout=3.0)
            return Resultado(True, "escritura tardía", estado=EstadoResultado.SUCCESS)

        with mock.patch.object(ms, "memoria_guardar", side_effect=guardar_lento), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            tarea = asyncio.create_task(ms.procesar_mensaje(ms.ChatRequest(message="repítelo"), origen="pc"))
            self.assertTrue(await asyncio.to_thread(entro.wait, 2.0))
            tarea.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await tarea
            liberar.set()
            await asyncio.sleep(0.05)

        acc_final = ms.acciones_locales_recientes["pc"]
        self.assertEqual(str(acc_final.resultado), "guardado inicial")

    def test_09_contratos_http_android_flutter_por_origen(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test"}), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value="/audios/c.mp3")):
            os.environ.pop("MADELINE_LLM_PROVIDER", None)
            with TestClient(ms.app, client=("127.0.0.1", 50000)) as client:
                runtime = ms.app.state.runtime
                resp_pc = LLMResponse(texto="Respuesta PC", finish_reason="stop", modelo="test", proveedor="groq")
                resp_tel = LLMResponse(texto="Respuesta Tel", finish_reason="stop", modelo="test", proveedor="groq")
                with mock.patch.object(
                    runtime.proveedores.conversacion,
                    "generar_respuesta",
                    mock.AsyncMock(side_effect=[resp_pc, resp_tel]),
                ):
                    r1 = client.post("/comando_texto?origen=pc", json={"texto": "¿qué es un árbol?"})
                    r2 = client.post("/comando_texto?origen=telefono", json={"texto": "¿qué es un grafo?"})

                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r2.status_code, 200)
                claves = {"response", "audio_path", "audio_url", "image_path", "transcripcion"}
                self.assertEqual(set(r1.json().keys()), claves)
                self.assertEqual(set(r2.json().keys()), claves)
                self.assertEqual(ms.historiales_por_origen["pc"][0].asistente, "Respuesta PC")
                self.assertEqual(ms.historiales_por_origen["telefono"][0].asistente, "Respuesta Tel")


if __name__ == "__main__":
    unittest.main()
