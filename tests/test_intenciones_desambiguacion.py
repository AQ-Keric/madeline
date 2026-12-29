"""Pruebas unitarias e integración de Stage 4.5 — U-4.5 (desambiguación e intenciones).

Cubre los 8 criterios de aceptación:
1. Inmutabilidad profunda de DesambiguacionPendiente y OpcionDesambiguacion.
2. Precedencia estricta de fases incluyendo ESPERANDO_DESAMBIGUACION y fix L417.
3. Desambiguación Bluetooth multiturno con deduplicación por MAC y aliases.
4. Comandos contradictorios en la misma frase (0 ejecuciones, elige una).
5. Objetivos/destinos faltantes y "apaga" / "apágalo" con confirmación destructiva.
6. Referentes contextuales pronominales ("ciérrala", "ábrela", "muévela al escritorio 2").
7. Ciclo de vida: cancelación pura, descarte por nuevo comando, reintentos y TTL.
8. Aislamiento pc/telefono y cero falsos positivos / compatibilidad router_local.
"""

import aislamiento_escritorio  # noqa: F401
import entorno  # noqa: F401

import dataclasses
import time
import unittest
from types import MappingProxyType, SimpleNamespace
from unittest import mock

import madeline_server as ms
import memoria
from core.conversacion import (
    DesambiguacionPendiente,
    FaseConversacional,
    GestorEstadoConversacional,
    OpcionDesambiguacion,
)
from core.intenciones import (
    MotivoAmbiguedad,
    TipoIntencion,
    construir_desambiguacion_bluetooth,
    detectar_ambiguedad_directa,
    detectar_conflicto_comandos,
    interpretar_intencion,
    resolver_referente_contextual,
    resolver_respuesta_desambiguacion,
)
from resultado import EstadoResultado, Resultado
from services.llm import LLMResponse


class TestIntencionesDesambiguacionU45(unittest.IsolatedAsyncioTestCase):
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

    def test_01_inmutabilidad_profunda_y_rechazo_mutables(self):
        args_orig = {"dispositivo": "audífonos", "meta": {"k": [1, 2]}}
        op = OpcionDesambiguacion(
            etiqueta="audífonos",
            comando="desconectar_bluetooth",
            args=args_orig,
            aliases=["buds", "audifonos"],
        )
        args_orig["meta"]["k"].append(99)
        self.assertEqual(op.args["meta"]["k"], (1, 2))
        self.assertIsInstance(op.args, MappingProxyType)
        self.assertIsInstance(op.aliases, tuple)

        parciales = {"app_name": "steam"}
        desamb = DesambiguacionPendiente(
            motivo=MotivoAmbiguedad.DESTINO_FALTANTE.value,
            pregunta="¿A qué escritorio?",
            opciones=[op],
            creada_en=100.0,
            args_parciales=parciales,
        )
        parciales["app_name"] = "mutado"
        self.assertEqual(desamb.args_parciales["app_name"], "steam")
        self.assertIsInstance(desamb.opciones, tuple)

        g = GestorEstadoConversacional()
        g.fijar_desambiguacion("pc", desamb)
        snap = g.obtener_instantanea("pc", ahora=100.0)
        self.assertIs(snap.desambiguacion_pendiente, desamb)
        with self.assertRaises(TypeError):
            snap.desambiguacion_pendiente.args_parciales["x"] = 1
        with self.assertRaises(TypeError):
            snap.desambiguacion_pendiente.opciones[0].args["x"] = 1
        with self.assertRaises((AttributeError, dataclasses.FrozenInstanceError)):
            desamb.reintentos = 5

        with self.assertRaises(TypeError):
            OpcionDesambiguacion("mal", "cmd", {"bad": SimpleNamespace(a=1)})
        with self.assertRaises(TypeError):
            DesambiguacionPendiente("m", "p", (), 100.0, args_parciales={"bad": object()})
        with self.assertRaises(TypeError):
            DesambiguacionPendiente("m", "p", ("no-es-opcion",), 100.0)

    def test_02_precedencia_estricta_fases_y_fix_l417(self):
        g = GestorEstadoConversacional()
        t0 = 500.0
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.INACTIVA)

        # Entidad -> ACTIVA_TIBIA
        g.registrar_entidad("pc", "cancion", "Track", {}, timestamp=t0)
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.ACTIVA_TIBIA)

        # ACCION_VERIFICADA y ACCION_FALLIDA sin turnos calientes -> ACTIVA_CALIENTE (fix L417)
        g.registrar_accion_local(
            "pc",
            "ajustar_volumen",
            {"accion": "subir"},
            Resultado(True, "ok", estado=EstadoResultado.SUCCESS),
            timestamp=t0,
        )
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.ACTIVA_CALIENTE)
        g.registrar_accion_local(
            "pc",
            "ajustar_volumen",
            {"accion": "subir"},
            Resultado(False, "fail", estado=EstadoResultado.FAILURE),
            timestamp=t0,
        )
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.ACTIVA_CALIENTE)

        # PENDING supera ACTIVA_CALIENTE
        g.registrar_accion_local(
            "pc",
            "abrir_aplicacion",
            {"app_name": "Steam"},
            Resultado(True, "Abriendo", estado=EstadoResultado.PENDING),
            timestamp=t0,
        )
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.ACCION_EN_PROGRESO)

        # Desambiguación supera PENDING
        desamb = DesambiguacionPendiente("m", "¿Cuál?", (), t0, origen="pc")
        g.fijar_desambiguacion("pc", desamb)
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.ESPERANDO_DESAMBIGUACION)

        # Confirmación supera Desambiguación
        g.fijar_confirmacion("pc", "energia", {"accion": "apagar"}, timestamp=t0)
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.ESPERANDO_CONFIRMACION)

        # Al limpiar confirmación vuelve a ESPERANDO_DESAMBIGUACION
        g.limpiar_confirmacion("pc")
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.ESPERANDO_DESAMBIGUACION)

        # Al limpiar desambiguación vuelve a ACCION_EN_PROGRESO
        g.limpiar_desambiguacion("pc")
        self.assertEqual(g.obtener_instantanea("pc", ahora=t0).fase, FaseConversacional.ACCION_EN_PROGRESO)

    async def test_03_desambiguacion_bluetooth_multiturno_y_deduplicacion(self):
        dispositivos = {
            "alexa": "AA:BB:CC:11:22:33",
            "audifonos": "DD:EE:FF:44:55:66",
            "audífonos": "DD:EE:FF:44:55:66",
            "buds": "DD:EE:FF:44:55:66",
        }
        pend = construir_desambiguacion_bluetooth("desconectar", dispositivos, "pc", ahora=10.0)
        self.assertEqual(len(pend.opciones), 2)
        etiquetas = {op.etiqueta for op in pend.opciones}
        self.assertEqual(etiquetas, {"alexa", "audífonos"})
        op_aud = next(op for op in pend.opciones if op.etiqueta == "audífonos")
        self.assertIn("buds", op_aud.aliases)
        self.assertIn("audifonos", op_aud.aliases)

        with mock.patch.object(ms, "DISPOSITIVOS_BLUETOOTH", dispositivos), \
             mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)), \
             mock.patch.object(ms, "desconectar_bluetooth", return_value="Desconectado audífonos.") as desc_bt:
            r1 = await ms.procesar_mensaje(ms.ChatRequest(message="Desconéctate"), origen="pc")
            self.assertEqual(ms.gestor_estado_conversacional.obtener_instantanea("pc").fase, FaseConversacional.ESPERANDO_DESAMBIGUACION)
            self.assertIn("alexa", r1.response.lower())
            self.assertIn("audífonos", r1.response.lower())
            desc_bt.assert_not_called()

            # Responder usando alias "buds"
            r2 = await ms.procesar_mensaje(ms.ChatRequest(message="buds"), origen="pc")
            desc_bt.assert_called_once_with(dispositivo="audífonos")
            self.assertIn("audífonos", r2.response.lower())
            self.assertIsNone(ms.gestor_estado_conversacional.obtener_desambiguacion("pc"))

    async def test_04_comandos_contradictorios_no_ejecutan_ninguno(self):
        casos = [
            ("abre steam y cierra steam", "abrir_aplicacion", "cerrar_aplicacion"),
            ("enciende y apaga el bluetooth", "bluetooth", "bluetooth"),
            ("sube y baja el volumen", "volumen", "volumen"),
            ("conecta y desconecta alexa", "conectar_bluetooth", "desconectar_bluetooth"),
            ("muéstrate y escóndete", "mostrar_avatar", "mostrar_avatar"),
        ]
        for frase, cmd1, cmd2 in casos:
            with self.subTest(frase=frase):
                ms.gestor_estado_conversacional.reiniciar_todo()
                with mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)), \
                     mock.patch.object(ms, "ejecutar_comandos_locales_async", mock.AsyncMock(return_value=[("ok", {}, Resultado(True, "hecho"))])) as exec_local:
                    resp = await ms.procesar_mensaje(ms.ChatRequest(message=frase), origen="pc")
                    exec_local.assert_not_awaited()
                    self.assertEqual(
                        ms.gestor_estado_conversacional.obtener_instantanea("pc").fase,
                        FaseConversacional.ESPERANDO_DESAMBIGUACION,
                    )
                    pend = ms.gestor_estado_conversacional.obtener_desambiguacion("pc")
                    self.assertEqual(pend.motivo, MotivoAmbiguedad.COMANDOS_CONFLICTIVOS.value)
                    self.assertEqual(len(pend.opciones), 2)
                    self.assertEqual({pend.opciones[0].comando, pend.opciones[1].comando}, {cmd1, cmd2})
                    self.assertIn("contradictorias", resp.response.lower())

                    # Elegir primera opción ejecuta solo esa (o pide confirmación F-01 si es destructiva).
                    await ms.procesar_mensaje(ms.ChatRequest(message="1"), origen="pc")
                    exec_local.assert_awaited_once()
                    ejecutados = exec_local.await_args.args[0]
                    self.assertEqual(len(ejecutados), 1)
                    if pend.opciones[0].comando in ("cerrar_aplicacion", "cerrar_todo", "energia", "control_energia"):
                        self.assertEqual(ejecutados[0][0], "confirmar_accion")
                        self.assertNotIn(ejecutados[0][0], ("cerrar_aplicacion", "cerrar_todo", "energia", "control_energia"))
                    else:
                        self.assertEqual(ejecutados[0][0], pend.opciones[0].comando)

    async def test_05_objetivos_destinos_faltantes_y_apaga_ambiguo_seguro(self):
        with mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            for frase, motivo, cmd_base, slot in (
                ("abre", MotivoAmbiguedad.OBJETIVO_FALTANTE.value, "abrir_aplicacion", "app_name"),
                ("cierra", MotivoAmbiguedad.OBJETIVO_FALTANTE.value, "cerrar_aplicacion", "app_name"),
                ("cambia de escritorio", MotivoAmbiguedad.DESTINO_FALTANTE.value, "cambiar_escritorio", "escritorio"),
                ("mueve steam", MotivoAmbiguedad.DESTINO_FALTANTE.value, "mover_ventana", "escritorio"),
                ("mueve esta ventana", MotivoAmbiguedad.DESTINO_FALTANTE.value, "mover_ventana", "escritorio"),
            ):
                with self.subTest(frase=frase):
                    ms.gestor_estado_conversacional.reiniciar_todo()
                    await ms.procesar_mensaje(ms.ChatRequest(message=frase), origen="pc")
                    pend = ms.gestor_estado_conversacional.obtener_desambiguacion("pc")
                    self.assertIsNotNone(pend)
                    self.assertEqual(pend.motivo, motivo)
                    self.assertEqual(pend.comando_base, cmd_base)
                    self.assertEqual(pend.slot_faltante, slot)

            # "apaga" -> elegir "computadora" NO ejecuta energia directo, transita a ESPERANDO_CONFIRMACION.
            ms.gestor_estado_conversacional.reiniciar_todo()
            with mock.patch.object(ms, "control_energia", return_value="Apagando...") as energia:
                await ms.procesar_mensaje(ms.ChatRequest(message="apaga"), origen="pc")
                self.assertEqual(
                    ms.gestor_estado_conversacional.obtener_instantanea("pc").fase,
                    FaseConversacional.ESPERANDO_DESAMBIGUACION,
                )
                resp_conf = await ms.procesar_mensaje(ms.ChatRequest(message="computadora"), origen="pc")
                energia.assert_not_called()
                self.assertEqual(
                    ms.gestor_estado_conversacional.obtener_instantanea("pc").fase,
                    FaseConversacional.ESPERANDO_CONFIRMACION,
                )
                self.assertIn("confirmas", resp_conf.response.lower())

            # "apágalo" -> elegir "bluetooth" apaga bluetooth directamente.
            ms.gestor_estado_conversacional.reiniciar_todo()
            with mock.patch.object(ms, "controlar_bluetooth", return_value="Bluetooth apagado.") as bt_ctrl:
                await ms.procesar_mensaje(ms.ChatRequest(message="apágalo"), origen="pc")
                resp_bt = await ms.procesar_mensaje(ms.ChatRequest(message="bluetooth"), origen="pc")
                bt_ctrl.assert_called_once_with(accion="apagar")
                self.assertIn("bluetooth", resp_bt.response.lower())

    async def test_06_referentes_contextuales_pronominales(self):
        with mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            # Sin referente -> AMBIGUA
            await ms.procesar_mensaje(ms.ChatRequest(message="ciérrala"), origen="pc")
            pend = ms.gestor_estado_conversacional.obtener_desambiguacion("pc")
            self.assertIsNotNone(pend)
            self.assertEqual(pend.motivo, MotivoAmbiguedad.REFERENTE_CONTEXTUAL_FALTANTE.value)
            self.assertEqual(pend.comando_base, "cerrar_aplicacion")

            # Con entidad activa "aplicacion" -> resolver cada caso de forma independiente.
            ms.gestor_estado_conversacional.reiniciar_todo()
            ms.gestor_estado_conversacional.registrar_entidad("pc", "aplicacion", "steam", {})
            with mock.patch.object(ms, "mover_ventana", return_value="Movida.") as mover_win:
                await ms.procesar_mensaje(ms.ChatRequest(message="muévela al escritorio 2"), origen="pc")
                mover_win.assert_called_once_with(app_name="steam", escritorio=2)

            ms.gestor_estado_conversacional.reiniciar_todo()
            ms.gestor_estado_conversacional.registrar_entidad("pc", "aplicacion", "steam", {})
            with mock.patch.object(ms, "abrir_aplicacion", return_value="Abriendo Steam.") as abrir_app:
                await ms.procesar_mensaje(ms.ChatRequest(message="ábrela"), origen="pc")
                abrir_app.assert_called_once_with(app_name="steam")

            ms.gestor_estado_conversacional.reiniciar_todo()
            ms.gestor_estado_conversacional.registrar_entidad("pc", "aplicacion", "steam", {})
            with mock.patch.object(ms, "cerrar_aplicacion", return_value="Steam cerrado.") as cerrar_app:
                await ms.procesar_mensaje(ms.ChatRequest(message="ciérrala"), origen="pc")
                cerrar_app.assert_not_called()
                self.assertEqual(
                    ms.gestor_estado_conversacional.obtener_instantanea("pc").fase,
                    FaseConversacional.ESPERANDO_CONFIRMACION,
                )
                await ms.procesar_mensaje(ms.ChatRequest(message="sí"), origen="pc")
                cerrar_app.assert_called_once_with(app_name="steam")
            # Tras cerrar con SUCCESS, la entidad "aplicacion" queda limpia -> siguiente "ciérrala" es ambigua.
            self.assertIsNone(ms.gestor_estado_conversacional.obtener_entidad("pc", "aplicacion"))
            await ms.procesar_mensaje(ms.ChatRequest(message="ciérrala"), origen="pc")
            self.assertEqual(
                ms.gestor_estado_conversacional.obtener_instantanea("pc").fase,
                FaseConversacional.ESPERANDO_DESAMBIGUACION,
            )

    async def test_07_ciclo_vida_cancelacion_descarte_reintentos_y_ttl(self):
        t0 = 2000.0
        with mock.patch.object(ms, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            # Cancelación pura no pisa accion_reciente.
            ms.gestor_estado_conversacional.registrar_accion_local(
                "pc",
                "ajustar_volumen",
                {"accion": "subir"},
                Resultado(True, "Volumen arriba", estado=EstadoResultado.SUCCESS),
                timestamp=t0,
            )
            with mock.patch.object(time, "monotonic", return_value=t0), \
                 mock.patch.object(memoria, "dato_personal", return_value=None) as dato_personal:
                await ms.procesar_mensaje(ms.ChatRequest(message="Desconéctate"), origen="pc")
                await ms.procesar_mensaje(ms.ChatRequest(message="no"), origen="pc")
                dato_personal.assert_not_called()
            self.assertIsNone(ms.gestor_estado_conversacional.obtener_desambiguacion("pc"))
            self.assertEqual(ms.acciones_locales_recientes["pc"].comando, "ajustar_volumen")

            # Descarte por nuevo comando ("no, abre firefox" y "sube el volumen")
            with mock.patch.object(ms, "abrir_aplicacion", return_value="Abriendo firefox.") as abrir_ff:
                await ms.procesar_mensaje(ms.ChatRequest(message="Desconéctate"), origen="pc")
                await ms.procesar_mensaje(ms.ChatRequest(message="no, abre firefox"), origen="pc")
                abrir_ff.assert_called_once()
                self.assertIsNone(ms.gestor_estado_conversacional.obtener_desambiguacion("pc"))

            with mock.patch.object(ms, "ajustar_volumen", return_value="Volumen subido.") as subir_vol:
                await ms.procesar_mensaje(ms.ChatRequest(message="Desconéctate"), origen="pc")
                await ms.procesar_mensaje(ms.ChatRequest(message="sube el volumen"), origen="pc")
                subir_vol.assert_called_once()
                self.assertIsNone(ms.gestor_estado_conversacional.obtener_desambiguacion("pc"))

            # Reintentos acotados: max_reintentos=1 -> 1 repregunta preservando creada_en/ttl_s y luego AGOTADA
            with mock.patch.object(time, "monotonic", return_value=t0):
                await ms.procesar_mensaje(ms.ChatRequest(message="Desconéctate"), origen="pc")
                await ms.procesar_mensaje(ms.ChatRequest(message="blablabla"), origen="pc")
                pend_rep = ms.gestor_estado_conversacional.obtener_desambiguacion("pc")
                self.assertIsNotNone(pend_rep)
                self.assertEqual(pend_rep.reintentos, 1)
                self.assertEqual(pend_rep.creada_en, t0)
                self.assertEqual(pend_rep.ttl_s, 30.0)
                r_agot = await ms.procesar_mensaje(ms.ChatRequest(message="zzzzzz"), origen="pc")
                self.assertIsNone(ms.gestor_estado_conversacional.obtener_desambiguacion("pc"))
                self.assertIn("cancelé", r_agot.response.lower())

        # TTL 30s vigente vs 31s expirada
        g = GestorEstadoConversacional()
        d = DesambiguacionPendiente("m", "p", (), t0, ttl_s=30.0, origen="pc")
        g.fijar_desambiguacion("pc", d)
        self.assertIsNotNone(g.obtener_desambiguacion("pc", ahora=t0 + 30.0))
        self.assertIsNone(g.obtener_desambiguacion("pc", ahora=t0 + 31.0))

    async def test_08_aislamiento_pc_telefono_y_cero_falsos_positivos(self):
        # Aislamiento pc/telefono
        g = GestorEstadoConversacional()
        d_pc = DesambiguacionPendiente("m", "p", (), 100.0, origen="pc")
        g.fijar_desambiguacion("pc", d_pc)
        self.assertEqual(g.obtener_instantanea("pc", ahora=100.0).fase, FaseConversacional.ESPERANDO_DESAMBIGUACION)
        self.assertEqual(g.obtener_instantanea("telefono", ahora=100.0).fase, FaseConversacional.INACTIVA)
        self.assertIsNone(g.obtener_desambiguacion("telefono", ahora=100.0))

        # Contratos intactos de router_local
        self.assertEqual(ms.router_local("Desconéctate"), [("charla", {"tipo": "aclaracion_bt_desconectar"})])
        self.assertEqual(ms.router_local("conéctate"), [("charla", {"tipo": "aclaracion_bt_conectar"})])
        self.assertEqual(ms.router_local("apaga todo por favor"), [])

        # Cero falsos positivos en detectar_ambiguedad_directa / interpretar_intencion
        snap_vacio = g.obtener_instantanea("telefono", ahora=100.0)
        for frase in (
            "apaga todo por favor",
            "¿cómo abro una app?",
            "¿qué pasa si apago el pc?",
            "no abras nada",
            "nunca apagues el equipo",
        ):
            with self.subTest(frase=frase):
                inter = interpretar_intencion(
                    frase,
                    snap_vacio,
                    dispositivos_bt=ms.DISPOSITIVOS_BLUETOOTH,
                    resolver_app_fn=ms.resolver_app,
                    ahora=100.0,
                )
                self.assertEqual(inter.tipo, TipoIntencion.CONVERSACIONAL)
                self.assertIsNone(inter.desambiguacion)


if __name__ == "__main__":
    unittest.main()
