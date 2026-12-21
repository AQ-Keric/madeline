"""Propiedad y cierre de los recursos de una ejecución de Madeline."""

import asyncio
import logging
import math
import os
import signal
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from itertools import count
from uuid import uuid4

log = logging.getLogger(__name__)
_trabajo_async = ContextVar("madeline_trabajo_async", default=None)


async def ejecutar_en_hilo(funcion, *args, **kwargs):
    """Un await cancelado no retira del registro a un trabajador ya despachado."""
    contexto = _trabajo_async.get()
    if contexto is None:
        return await asyncio.to_thread(funcion, *args, **kwargs)
    runtime, padre, recurso, nombre = contexto
    ticket = runtime.admitir(recurso, f"{nombre} (hilo)", padre=padre)
    variables = copy_context()
    variables.run(_trabajo_async.set, (runtime, ticket, recurso, nombre))
    arbitraje = threading.Lock()
    adquirido = False
    revocado = False

    def trabajar():
        nonlocal adquirido
        with arbitraje:
            if revocado or adquirido:
                return
            adquirido = True
        try:
            return variables.run(funcion, *args, **kwargs)
        finally:
            runtime.finalizar(ticket)

    def revocar_si_pendiente():
        nonlocal revocado
        with arbitraje:
            if adquirido or revocado:
                return
            revocado = True
        runtime.finalizar(ticket)

    try:
        futuro = runtime.loop.run_in_executor(None, trabajar)
    except BaseException:
        revocar_si_pendiente()
        raise

    def despachado(fin):
        if fin.cancelled() or fin.exception() is not None:
            revocar_si_pendiente()

    futuro.add_done_callback(despachado)
    return await asyncio.shield(futuro)


def hilo_reserva_recurso(runtime, recurso):
    return ticket_hilo_recurso(runtime, recurso) is not None


def ticket_hilo_recurso(runtime, recurso):
    contexto = _trabajo_async.get()
    if contexto is None or contexto[0] is not runtime or contexto[2] != recurso:
        return None
    with runtime._lock:
        return contexto[1] if contexto[1] in runtime._trabajos else None


@dataclass(frozen=True)
class PresupuestoCierre:
    drenaje: float = 10
    ollama: float = 16
    recursos: float = 2
    diagnostico: float = 2

    @classmethod
    def desde_entorno(cls):
        valores = {}
        for campo in ("drenaje", "ollama", "recursos", "diagnostico"):
            clave = f"MADELINE_CIERRE_{campo.upper()}_S"
            valores[campo] = float(os.getenv(clave, str(getattr(cls, campo))))
        return cls(**valores)

    def __post_init__(self):
        valores = (self.drenaje, self.ollama, self.recursos, self.diagnostico)
        if any(not math.isfinite(v) or not bajo <= v <= alto
               for v, (bajo, alto) in zip(valores, ((5, 30), (5, 30), (1, 5), (1, 5)))):
            raise ValueError("Presupuestos de cierre fuera de rango: 5–30/5–30/1–5/1–5 s")
        if sum(valores) > 60:
            raise ValueError("El presupuesto total de cierre no puede superar 60 s")


@dataclass(frozen=True)
class ResultadoCierre:
    intento: str
    completo: bool
    pendientes: tuple[str, ...]


class MadelineRuntime:
    def __init__(self, presupuesto, *, detener_ollama=None, cerrar_recursos=None,
                 revalidar_ollama=None, detalle_ollama=None, reloj=time.monotonic):
        self.loop = asyncio.get_running_loop()
        self.presupuesto = presupuesto
        self.reloj = reloj
        self._detener_ollama = detener_ollama
        self._revalidar_ollama = revalidar_ollama
        self._detalle_ollama = detalle_ollama
        self._cerrar_recursos = cerrar_recursos or {}
        self._lock = threading.Lock()
        self._ids = count(1)
        self._trabajos = {}
        self._cambio = asyncio.Event()
        self._cerrando = False
        self._cierre = None
        self._limpieza_tardia = None
        self._retiro_lifespan = None
        self._operaciones = {}
        self._intento = None
        self._arbitraje_reinicio = {}
        self.reinicio_programado = False
        self._fallos = {}

    @property
    def apagado_servidor(self):
        return self._arbitraje_reinicio.get("decision") == "apagado"

    def marcar_apagado_servidor(self):
        self._arbitraje_reinicio.setdefault("decision", "apagado")

    def autorizar_reemplazo(self):
        """Punto de no retorno en el loop, inmediatamente antes de execv."""
        if (not self.reinicio_programado or self._cierre is None or not self._cierre.done()
                or not self._cierre.result().completo):
            return False
        permiso = object()
        # setdefault arbitra en una sola operación, también frente al handler
        # Python de señales, que puede interrumpir este hilo.
        return self._arbitraje_reinicio.setdefault("decision", permiso) is permiso

    def nuevo_ticket(self):
        with self._lock:
            return next(self._ids)

    def admitir(self, recurso, nombre, *, padre=None, ticket=None):
        with self._lock:
            if self._cerrando and padre not in self._trabajos:
                raise RuntimeError("Madeline está cerrando; la operación no fue aceptada.")
            if ticket is None:
                ticket = next(self._ids)
            self._trabajos[ticket] = (recurso, nombre)
            return ticket

    def tiene_ticket(self, ticket):
        with self._lock:
            return ticket in self._trabajos

    def finalizar(self, ticket):
        with self._lock:
            trabajo = self._trabajos.pop(ticket, None)
            intento = self._intento
        if trabajo is None:
            return
        if intento:
            log.info("Cierre %s: terminó trabajo %s %s", intento, ticket, trabajo)
        try:
            self.loop.call_soon_threadsafe(self._cambio.set)
        except RuntimeError:
            if not self.loop.is_closed():
                raise

    @contextmanager
    def trabajo(self, recurso, nombre):
        ticket = self.admitir(recurso, nombre)
        try:
            yield
        finally:
            self.finalizar(ticket)

    async def ejecutar(self, recurso, nombre, funcion, *args, **kwargs):
        ticket = self.admitir(recurso, nombre)

        async def ejecutar():
            token = _trabajo_async.set((self, ticket, recurso, nombre))
            try:
                return await funcion(*args, **kwargs)
            finally:
                _trabajo_async.reset(token)

        tarea = self.loop.create_task(ejecutar())

        def terminado(fin):
            self.finalizar(ticket)
            if not fin.cancelled():
                fin.exception()

        tarea.add_done_callback(terminado)
        return await asyncio.shield(tarea)

    def _pendientes(self, recurso=None):
        with self._lock:
            return tuple(f"{i} {tipo}: {nombre}" for i, (tipo, nombre) in self._trabajos.items()
                         if recurso is None or recurso == tipo)

    async def _drenar(self, plazo, recurso=None):
        while True:
            self._cambio.clear()
            if not self._pendientes(recurso):
                return True
            restante = plazo - self.reloj()
            if restante <= 0:
                return False
            try:
                await asyncio.wait_for(self._cambio.wait(), restante)
            except TimeoutError:
                return False

    async def _operar(self, nombre, plazo, accion):
        if nombre not in self._operaciones and self.reloj() < plazo:
            async def ejecutar():
                resultado = await accion(plazo)
                return self.reloj(), resultado

            self._operaciones[nombre] = self.loop.create_task(ejecutar())
        tarea = self._operaciones.get(nombre)
        if tarea is None:
            return False
        await asyncio.wait((tarea,), timeout=max(0, plazo - self.reloj()))
        if not tarea.done():
            self._fallos[nombre] = "operación en curso al vencer el plazo"
            return False
        if tarea.cancelled():
            self._fallos[nombre] = "operación cancelada sin confirmación de cierre"
            return False
        try:
            final, resultado = tarea.result()
            if final > plazo:
                self._fallos[nombre] = "resultado posterior al plazo"
            return final <= plazo and bool(resultado)
        except Exception:
            self._fallos[nombre] = type(tarea.exception()).__name__
            log.exception("Cierre %s: fallo de %s", self._intento, nombre)
            return False

    async def _cerrar(self, inicio):
        p = self.presupuesto
        drenaje = inicio + p.drenaje
        detencion = drenaje + p.ollama
        recursos = detencion + p.recursos
        global_ = recursos + p.diagnostico
        pendientes = []
        if not await self._drenar(drenaje):
            pendientes.extend(self._pendientes() or ("plazo de drenaje agotado",))
        ollama_verificado = False
        if self._detener_ollama:
            plazo_ollama = min(detencion, self.reloj() + p.ollama)
            ollama_verificado = not self._pendientes("ollama") and await self._operar(
                "ollama", plazo_ollama, self._detener_ollama
            )
            if ollama_verificado and self._revalidar_ollama:
                ollama_verificado = await self._operar(
                    "ollama: revalidación", plazo_ollama, self._revalidar_ollama
                )
            if not ollama_verificado:
                pendientes.append("Ollama: detención sin verificar")
                if self._detalle_ollama is not None:
                    detalle = self._detalle_ollama()
                    if detalle:
                        pendientes.append(f"Ollama: {detalle}")
        plazo_recursos = min(recursos, self.reloj() + p.recursos)
        for nombre, cerrar in self._cerrar_recursos.items():
            if (not self._puede_cerrar_recurso(nombre, ollama_verificado)
                    or not await self._operar(nombre, plazo_recursos, cerrar)):
                pendientes.append(f"{nombre}: cierre sin verificar")
        if self.reloj() > global_:
            pendientes.append("plazo global agotado")
        pendientes.extend(f"{nombre}: {motivo}" for nombre, motivo in self._fallos.items())
        resultado = ResultadoCierre(self._intento, not pendientes, tuple(pendientes))
        if pendientes:
            log.error("Cierre %s INCOMPLETO: %s", self._intento, "; ".join(pendientes))
            self._limpieza_tardia = self.loop.create_task(self._limpiar_despues())
        return resultado

    def _puede_cerrar_recurso(self, nombre, ollama_verificado):
        if nombre == "ollama_transporte":
            return ollama_verificado and self._revalidar_ollama is not None and not self._pendientes("ollama")
        return not self._pendientes(nombre)

    async def _limpiar_despues(self):
        """Observa el trabajo aceptado mientras el proceso y su loop siguen vivos."""
        async def limpiar(nombre, accion, presupuesto):
            while not await self._drenar(self.reloj() + presupuesto, nombre):
                pass
            tarea = self._operaciones.get(nombre)
            if tarea is None:
                await self._operar(nombre, self.reloj() + presupuesto, accion)
                tarea = self._operaciones.get(nombre)
            termino = False
            if tarea is not None:
                # Vencer la espera no demuestra que la operación haya terminado.
                # Observarla conserva la exclusión también si nació en esta fase.
                await asyncio.wait((tarea,))
                if not tarea.cancelled() and tarea.exception() is None:
                    _, resultado = tarea.result()
                    termino = bool(resultado)
            log.info("Cierre %s: limpieza tardía de %s verificada=%s", self._intento, nombre, termino)
            return termino

        async def limpiar_local():
            verificado = await limpiar("ollama", self._detener_ollama, self.presupuesto.ollama)
            if verificado and self._revalidar_ollama:
                verificado = await limpiar("ollama: revalidación", self._revalidar_ollama, self.presupuesto.ollama)
            if "ollama_transporte" in self._cerrar_recursos:
                return self._puede_cerrar_recurso("ollama_transporte", verificado) and await limpiar(
                    "ollama_transporte", self._cerrar_recursos["ollama_transporte"], self.presupuesto.recursos
                )
            return verificado

        tareas = [limpiar(nombre, accion, self.presupuesto.recursos)
                  for nombre, accion in self._cerrar_recursos.items() if nombre != "ollama_transporte"]
        if self._detener_ollama:
            tareas.append(limpiar_local())
        resultados = await asyncio.gather(*tareas)
        if not all(resultados) or ("ollama_transporte" in self._cerrar_recursos and not self._detener_ollama):
            return False
        # También puede haber trabajos que no poseen un recurso cerrable.
        while not await self._drenar(self.reloj() + self.presupuesto.recursos):
            pass
        return True

    async def cerrar_runtime(self, *, apagado_servidor=False):
        if apagado_servidor:
            self.marcar_apagado_servidor()
        if self._cierre is None:
            with self._lock:
                self._cerrando = True
                self._intento = uuid4().hex
                inicio = self.reloj()
            self._cierre = self.loop.create_task(self._cerrar(inicio))
        return await asyncio.shield(self._cierre)

    @contextmanager
    def observar_senales_del_servidor(self):
        """Marca el apagado sin sustituir el ciclo de señales de Uvicorn."""
        anteriores = {}
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                anterior = signal.getsignal(sig)
                if not callable(anterior):
                    continue

                def observar(numero, marco, delegado=anterior):
                    self.marcar_apagado_servidor()
                    delegado(numero, marco)

                signal.signal(sig, observar)
                anteriores[sig] = (anterior, observar)
        try:
            yield
        finally:
            for sig, (anterior, observar) in anteriores.items():
                if signal.getsignal(sig) is observar:
                    signal.signal(sig, anterior)

    def programar_reinicio(self, ejecutar, demora=6):
        with self._lock:
            if self._cerrando or self.reinicio_programado or self.apagado_servidor:
                return False
            self.reinicio_programado = True

        async def reiniciar():
            resultado = await self.cerrar_runtime()
            if resultado.completo and not self.apagado_servidor:
                try:
                    ejecutar()
                except OSError:
                    log.exception("No se pudo reemplazar el proceso tras el cierre %s", resultado.intento)
            else:
                log.error("Reinicio cancelado para el cierre %s: %s",
                          resultado.intento, resultado.pendientes or ("apagado del servidor",))

        try:
            self.loop.call_soon_threadsafe(
                lambda: self.loop.call_later(demora, lambda: self.loop.create_task(reiniciar()))
            )
        except RuntimeError:
            with self._lock:
                self.reinicio_programado = False
            return False
        return True
