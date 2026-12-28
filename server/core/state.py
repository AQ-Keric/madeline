"""Estado central y adaptadores de compatibilidad delegados en GestorEstadoConversacional."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, MutableMapping, MutableSequence
from typing import Any, Iterator, Optional

try:
    from core.conversacion import (
        CategoriaAccion,
        ConfirmacionPendiente,
        DesambiguacionPendiente,
        FaseConversacional,
        GestorEstadoConversacional,
        InstantaneaEstadoConversacional,
        OpcionDesambiguacion,
        ORIGENES_CANONICOS,
        calcular_edad,
    )
    from core.models import AccionLocalReciente, TurnoConversacion
except ModuleNotFoundError as error:
    if error.name != "core":
        raise
    from server.core.conversacion import (
        CategoriaAccion,
        ConfirmacionPendiente,
        DesambiguacionPendiente,
        FaseConversacional,
        GestorEstadoConversacional,
        InstantaneaEstadoConversacional,
        OpcionDesambiguacion,
        ORIGENES_CANONICOS,
        calcular_edad,
    )
    from server.core.models import AccionLocalReciente, TurnoConversacion

gestor_estado_conversacional = GestorEstadoConversacional()


def _calcular_edad(timestamp: float) -> float:
    """Calcula la edad en segundos soportando tanto time.monotonic() como time.time()."""
    return calcular_edad(timestamp)
MAX_TURNOS = gestor_estado_conversacional.politica.max_turnos
MAX_HISTORIAL = 3

_LOCKS_ORIGEN = {
    "pc": asyncio.Lock(),
    "telefono": asyncio.Lock(),
}


def obtener_lock_origen(origen: str) -> asyncio.Lock:
    """Devuelve el lock de asyncio para serializar solicitudes del origen dado.
    Nota de concurrencia: Protege la secuencia de corrutinas en el event loop.
    Si una solicitud es cancelada, sale de 'async with' y libera este lock,
    aunque un hilo de trabajo previo (e.g. en to_thread) siga ejecutando."""
    if origen not in _LOCKS_ORIGEN:
        _LOCKS_ORIGEN[origen] = asyncio.Lock()
    return _LOCKS_ORIGEN[origen]


class _ListaTurnosCompat(MutableSequence):
    """Vista MutableSequence de los turnos de un origen en gestor_estado_conversacional."""

    def __init__(self, gestor: GestorEstadoConversacional, origen: str) -> None:
        self._gestor = gestor
        self._origen = origen

    def _validar_turno(self, valor: Any) -> TurnoConversacion:
        if not isinstance(valor, TurnoConversacion):
            raise TypeError(f"Se esperaba TurnoConversacion, recibido: {type(valor).__name__}")
        return valor

    def __getitem__(self, index):
        with self._gestor._lock:
            return self._gestor._estados[self._origen].turnos[index]

    def __setitem__(self, index, value):
        with self._gestor._lock:
            if isinstance(index, slice):
                valores = [self._validar_turno(v) for v in value]
                self._gestor._estados[self._origen].turnos[index] = valores
            else:
                self._gestor._estados[self._origen].turnos[index] = self._validar_turno(value)

    def __delitem__(self, index):
        with self._gestor._lock:
            del self._gestor._estados[self._origen].turnos[index]

    def __len__(self) -> int:
        with self._gestor._lock:
            return len(self._gestor._estados[self._origen].turnos)

    def insert(self, index: int, value: TurnoConversacion) -> None:
        turno = self._validar_turno(value)
        with self._gestor._lock:
            self._gestor._estados[self._origen].turnos.insert(index, turno)

    def clear(self) -> None:
        with self._gestor._lock:
            self._gestor._estados[self._origen].turnos.clear()

    def __eq__(self, other: Any) -> bool:
        with self._gestor._lock:
            propia = list(self._gestor._estados[self._origen].turnos)
        if isinstance(other, _ListaTurnosCompat):
            return propia == list(other)
        if isinstance(other, list):
            return propia == other
        return NotImplemented

    def __repr__(self) -> str:
        with self._gestor._lock:
            return repr(list(self._gestor._estados[self._origen].turnos))


class _MapaHistorialesCompat(MutableMapping):
    """Adaptador MutableMapping sobre los historiales canónicos del gestor."""

    def __init__(self, gestor: GestorEstadoConversacional) -> None:
        self._gestor = gestor
        self._vistas = {
            origen: _ListaTurnosCompat(gestor, origen)
            for origen in ORIGENES_CANONICOS
        }

    def __getitem__(self, key: str) -> _ListaTurnosCompat:
        return self._vistas[key]

    def __setitem__(self, key: str, value: Any) -> None:
        if key not in self._vistas:
            raise TypeError(f"Canal no canónico para historiales_por_origen: {key!r}")
        valores = list(value)
        for item in valores:
            if not isinstance(item, TurnoConversacion):
                raise TypeError(f"Se esperaba TurnoConversacion, recibido: {type(item).__name__}")
        with self._gestor._lock:
            self._gestor._estados[key].turnos[:] = valores

    def __delitem__(self, key: str) -> None:
        if key in self._vistas:
            raise TypeError(f"No se puede eliminar el canal canónico {key!r} de historiales_por_origen.")
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return iter(ORIGENES_CANONICOS)

    def __len__(self) -> int:
        return len(ORIGENES_CANONICOS)

    def clear(self) -> None:
        with self._gestor._lock:
            for origen in ORIGENES_CANONICOS:
                self._gestor._estados[origen].turnos.clear()

    def copy(self) -> dict[str, list[TurnoConversacion]]:
        with self._gestor._lock:
            return {
                origen: list(self._gestor._estados[origen].turnos)
                for origen in ORIGENES_CANONICOS
            }

    def __ior__(self, other: Any):
        self.update(other)
        return self


class _MapaAccionesCompat(MutableMapping):
    """Adaptador MutableMapping sobre las acciones locales recientes del gestor."""

    def __init__(self, gestor: GestorEstadoConversacional) -> None:
        self._gestor = gestor

    def __getitem__(self, key: str) -> Optional[AccionLocalReciente]:
        if key not in ORIGENES_CANONICOS:
            raise KeyError(key)
        with self._gestor._lock:
            return self._gestor._estados[key].accion_reciente

    def __setitem__(self, key: str, value: Optional[AccionLocalReciente]) -> None:
        if key not in ORIGENES_CANONICOS:
            raise TypeError(f"Canal no canónico para acciones_locales_recientes: {key!r}")
        with self._gestor._lock:
            self._gestor._estados[key].accion_reciente = value

    def __delitem__(self, key: str) -> None:
        if key in ORIGENES_CANONICOS:
            raise TypeError(f"No se puede eliminar el canal canónico {key!r} de acciones_locales_recientes.")
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return iter(ORIGENES_CANONICOS)

    def __len__(self) -> int:
        return len(ORIGENES_CANONICOS)

    def clear(self) -> None:
        with self._gestor._lock:
            for origen in ORIGENES_CANONICOS:
                self._gestor._estados[origen].accion_reciente = None

    def copy(self) -> dict[str, Optional[AccionLocalReciente]]:
        with self._gestor._lock:
            return {
                origen: self._gestor._estados[origen].accion_reciente
                for origen in ORIGENES_CANONICOS
            }

    def __ior__(self, other: Any):
        self.update(other)
        return self


class _VistaConfirmacionesCompat(MutableMapping):
    """Vista MutableMapping de confirmaciones legacy delegada al gestor."""

    def __init__(self, gestor: GestorEstadoConversacional) -> None:
        self._gestor = gestor

    def __getitem__(self, key: str) -> Any:
        if key not in ORIGENES_CANONICOS:
            raise KeyError(key)
        with self._gestor._lock:
            estado = self._gestor._estados[key]
            conf = estado.confirmacion
            if conf is None:
                return None
            data = estado.confirmacion_legacy if estado.confirmacion_legacy is not None else conf.args_copia()
            return {"data": data, "timestamp": conf.creada_en}

    def __setitem__(self, key: str, value: Any) -> None:
        canal = self._gestor._validar_origen(key)
        if value is None:
            self._gestor.limpiar_confirmacion(canal)
        elif isinstance(value, ConfirmacionPendiente):
            self._gestor._fijar_confirmacion_legacy(canal, value)
        elif isinstance(value, Mapping) and "data" in value and "timestamp" in value:
            self._gestor._fijar_confirmacion_legacy(
                canal,
                value["data"],
                timestamp=value["timestamp"],
            )
        else:
            self._gestor._fijar_confirmacion_legacy(canal, value)

    def __delitem__(self, key: str) -> None:
        if key in ORIGENES_CANONICOS:
            raise TypeError(f"No se puede eliminar el canal canónico {key!r} de _confirmaciones.")
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return iter(ORIGENES_CANONICOS)

    def __len__(self) -> int:
        return len(ORIGENES_CANONICOS)

    def clear(self) -> None:
        with self._gestor._lock:
            for origen in ORIGENES_CANONICOS:
                self._gestor.limpiar_confirmacion(origen)

    def __ior__(self, other: Any):
        self.update(other)
        return self


class _VistaUltimosResultadosCompat(MutableMapping):
    """Vista MutableMapping de últimos resultados delegada al gestor."""

    def __init__(self, gestor: GestorEstadoConversacional) -> None:
        self._gestor = gestor

    def __getitem__(self, key: str) -> Any:
        if key not in ORIGENES_CANONICOS:
            raise KeyError(key)
        with self._gestor._lock:
            estado = self._gestor._estados[key]
            return estado.ultimo_resultado_raw if estado.ultimo_resultado is not None else None

    def __setitem__(self, key: str, value: Any) -> None:
        canal = self._gestor._validar_origen(key)
        self._gestor.fijar_ultimo_resultado(canal, value)

    def __delitem__(self, key: str) -> None:
        if key in ORIGENES_CANONICOS:
            raise TypeError(f"No se puede eliminar el canal canónico {key!r} de _ultimos_resultados.")
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return iter(ORIGENES_CANONICOS)

    def __len__(self) -> int:
        return len(ORIGENES_CANONICOS)

    def clear(self) -> None:
        with self._gestor._lock:
            for origen in ORIGENES_CANONICOS:
                self._gestor.fijar_ultimo_resultado(origen, None)

    def __ior__(self, other: Any):
        self.update(other)
        return self


_CLAVES_RESERVADAS = ("cancion", "ultimo_resultado", "confirmacion_pendiente")


class MemoriaContextoDict(MutableMapping):
    """Adaptador MutableMapping de compatibilidad delegado en gestor_estado_conversacional.

    Las claves reservadas ('cancion', 'ultimo_resultado', 'confirmacion_pendiente')
    proyectan el estado del canal 'pc'. Para multiorigen usar los métodos explícitos:
    - obtener_confirmacion(origen) / fijar_confirmacion(datos, origen)
    - obtener_ultimo_resultado(origen) / fijar_ultimo_resultado(resultado, origen)
    - obtener_cancion(origen) / fijar_cancion(valor, origen)
    """

    def __init__(self, gestor: GestorEstadoConversacional) -> None:
        self._gestor = gestor
        self._extras: dict[Any, Any] = {}
        self._vista_confirmaciones = _VistaConfirmacionesCompat(gestor)
        self._vista_ultimos_resultados = _VistaUltimosResultadosCompat(gestor)

    @property
    def _confirmaciones(self) -> _VistaConfirmacionesCompat:
        return self._vista_confirmaciones

    @_confirmaciones.setter
    def _confirmaciones(self, mapping: Mapping[str, Any]) -> None:
        with self._gestor._lock:
            for origen in ORIGENES_CANONICOS:
                self._gestor.limpiar_confirmacion(origen)
            if isinstance(mapping, Mapping):
                for key, value in mapping.items():
                    if key in ORIGENES_CANONICOS:
                        self._vista_confirmaciones[key] = value

    @property
    def _ultimos_resultados(self) -> _VistaUltimosResultadosCompat:
        return self._vista_ultimos_resultados

    @_ultimos_resultados.setter
    def _ultimos_resultados(self, mapping: Mapping[str, Any]) -> None:
        with self._gestor._lock:
            for origen in ORIGENES_CANONICOS:
                self._gestor.fijar_ultimo_resultado(origen, None)
            if isinstance(mapping, Mapping):
                for key, value in mapping.items():
                    if key in ORIGENES_CANONICOS:
                        self._gestor.fijar_ultimo_resultado(key, value)

    def clear(self) -> None:
        with self._gestor._lock:
            for origen in ORIGENES_CANONICOS:
                self._gestor.limpiar_confirmacion(origen)
                self._gestor.fijar_ultimo_resultado(origen, None)
                self._gestor.limpiar_entidad(origen, "cancion")
            self._extras.clear()

    def obtener_confirmacion(self, origen: str = "pc") -> Optional[dict]:
        with self._gestor._lock:
            conf = self._gestor.obtener_confirmacion(origen)
            if conf is None:
                return None
            estado = self._gestor._estados[self._gestor._validar_origen(origen)]
            if estado.confirmacion_legacy is not None:
                return estado.confirmacion_legacy
            return conf.args_copia()

    def fijar_confirmacion(
        self,
        datos: Optional[dict],
        origen: str = "pc",
        *,
        comando: str = "energia",
        motivo: str = "",
    ) -> None:
        self._gestor._fijar_confirmacion_legacy(origen, datos, comando=comando, motivo=motivo)

    def obtener_ultimo_resultado(self, origen: str = "pc") -> Any:
        return self._gestor.obtener_ultimo_resultado(origen)

    def fijar_ultimo_resultado(self, resultado: Any, origen: str = "pc") -> None:
        self._gestor.fijar_ultimo_resultado(origen, resultado)

    def obtener_cancion(self, origen: str = "pc") -> Optional[str]:
        entidad = self._gestor.obtener_entidad(origen, "cancion")
        return entidad.valor if entidad is not None else None

    def fijar_cancion(self, valor: Optional[str], origen: str = "pc") -> None:
        if valor is None or valor == "":
            self._gestor.limpiar_entidad(origen, "cancion")
        else:
            self._gestor.registrar_entidad(origen, "cancion", str(valor))

    def __getitem__(self, key: Any) -> Any:
        if key == "confirmacion_pendiente":
            return self.obtener_confirmacion("pc")
        if key == "ultimo_resultado":
            return self.obtener_ultimo_resultado("pc")
        if key == "cancion":
            return self.obtener_cancion("pc")
        return self._extras[key]

    def __setitem__(self, key: Any, value: Any) -> None:
        if key == "confirmacion_pendiente":
            self.fijar_confirmacion(value, "pc")
        elif key == "ultimo_resultado":
            self.fijar_ultimo_resultado(value, "pc")
        elif key == "cancion":
            self.fijar_cancion(value, "pc")
        else:
            self._extras[key] = value

    def __delitem__(self, key: Any) -> None:
        if key == "confirmacion_pendiente":
            self.fijar_confirmacion(None, "pc")
        elif key == "ultimo_resultado":
            self.fijar_ultimo_resultado(None, "pc")
        elif key == "cancion":
            self.fijar_cancion(None, "pc")
        else:
            del self._extras[key]

    def __contains__(self, key: object) -> bool:
        return key in _CLAVES_RESERVADAS or key in self._extras

    def __iter__(self) -> Iterator[Any]:
        yield from _CLAVES_RESERVADAS
        yield from self._extras

    def __len__(self) -> int:
        return len(_CLAVES_RESERVADAS) + len(self._extras)

    def get(self, key: Any, default: Any = None) -> Any:
        if key in self:
            val = self[key]
            if key in ("confirmacion_pendiente", "ultimo_resultado"):
                return val if val is not None else default
            return val
        return default

    def __ior__(self, other: Any):
        self.update(other)
        return self


class HistorialChatCompat(MutableSequence):
    """Proyección dinámica de historiales_por_origen['pc'] en formato lista de dicts."""

    def __init__(self, gestor: GestorEstadoConversacional) -> None:
        self._gestor = gestor

    def _proyeccion(self) -> list[dict[str, str]]:
        with self._gestor._lock:
            salida: list[dict[str, str]] = []
            for turno in self._gestor._estados["pc"].turnos:
                salida.append({"role": "user", "content": turno.usuario})
                salida.append({"role": "assistant", "content": turno.asistente})
            return salida

    def __getitem__(self, index):
        return self._proyeccion()[index]

    def __setitem__(self, index, value):
        raise TypeError("historial_chat es una proyección de solo lectura; use historiales_por_origen['pc'].")

    def __delitem__(self, index):
        raise TypeError("historial_chat es una proyección de solo lectura; use historiales_por_origen['pc'].")

    def insert(self, index: int, value: Any) -> None:
        raise TypeError("historial_chat es una proyección de solo lectura; use historiales_por_origen['pc'].")

    def __len__(self) -> int:
        with self._gestor._lock:
            return 2 * len(self._gestor._estados["pc"].turnos)

    def __eq__(self, other: Any) -> bool:
        propia = self._proyeccion()
        if isinstance(other, HistorialChatCompat):
            return propia == other._proyeccion()
        if isinstance(other, list):
            return propia == other
        return NotImplemented

    def __repr__(self) -> str:
        return repr(self._proyeccion())

    def clear(self) -> None:
        self._gestor.limpiar_origen("pc", incluir_confirmacion=False)

    def sincronizar_desde_turnos(self, turnos: Any) -> None:
        with self._gestor._lock:
            actuales = self._gestor._estados["pc"].turnos
            copia = list(turnos)
            if copia is actuales or copia == actuales:
                return
            for item in copia:
                if not isinstance(item, TurnoConversacion):
                    raise TypeError(f"Se esperaba TurnoConversacion, recibido: {type(item).__name__}")
            actuales[:] = copia


historiales_por_origen = _MapaHistorialesCompat(gestor_estado_conversacional)
acciones_locales_recientes = _MapaAccionesCompat(gestor_estado_conversacional)
historial_chat = HistorialChatCompat(gestor_estado_conversacional)
memoria_contexto = MemoriaContextoDict(gestor_estado_conversacional)

__all__ = [
    "_calcular_edad",
    "CategoriaAccion",
    "DesambiguacionPendiente",
    "FaseConversacional",
    "InstantaneaEstadoConversacional",
    "OpcionDesambiguacion",
    "gestor_estado_conversacional",
    "historiales_por_origen",
    "MAX_TURNOS",
    "acciones_locales_recientes",
    "_LOCKS_ORIGEN",
    "obtener_lock_origen",
    "HistorialChatCompat",
    "historial_chat",
    "MAX_HISTORIAL",
    "MemoriaContextoDict",
    "memoria_contexto",
]
