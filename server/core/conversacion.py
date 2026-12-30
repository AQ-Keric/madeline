"""Modelo formal y profundamente inmutable del estado conversacional de Madeline (U-4.4).

Centraliza en un único gestor multiorigen (`GestorEstadoConversacional`):
- Historial de turnos por origen (`pc`, `telefono`) con políticas de vigencia.
- Acción local reciente con clasificación semántica exhaustiva (56 comandos).
- Confirmación pendiente atómica con resolución prioritaria de cancelación.
- Último resultado y entidades activas acotadas (LRU).
- Instantáneas (`InstantaneaEstadoConversacional`) profundamente inmutables.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import Enum
import logging
from pathlib import PurePath
import re
import threading
import time
from types import MappingProxyType
from typing import Any, Optional

try:
    from core.models import AccionLocalReciente, TurnoConversacion
    from resultado import EstadoResultado, Resultado, normalizar_resultado
except ModuleNotFoundError as error:
    if error.name not in ("core", "resultado"):
        raise
    from server.core.models import AccionLocalReciente, TurnoConversacion
    from server.resultado import EstadoResultado, Resultado, normalizar_resultado

log = logging.getLogger(__name__)

ORIGENES_CANONICOS: tuple[str, ...] = ("pc", "telefono")


class FaseConversacional(str, Enum):
    INACTIVA = "inactiva"
    ESPERANDO_CONFIRMACION = "esperando_confirmacion"
    ESPERANDO_DESAMBIGUACION = "esperando_desambiguacion"
    ACCION_EN_PROGRESO = "accion_en_progreso"
    ACTIVA_CALIENTE = "activa_caliente"
    ACTIVA_TIBIA = "activa_tibia"


class NaturalezaComando(str, Enum):
    CONTROL_CONFIRMACION = "control_confirmacion"
    INFORMATIVO = "informativo"
    OPERATIVO = "operativo"
    DESCONOCIDO = "desconocido"


class CategoriaAccion(str, Enum):
    REQUIERE_CONFIRMACION = "requiere_confirmacion"
    ACCION_PENDIENTE = "accion_pendiente"
    ACCION_VERIFICADA = "accion_verificada"
    ACCION_FALLIDA = "accion_fallida"
    RESULTADO_INFORMATIVO = "resultado_informativo"
    CONSULTA_INFORMATIVA_FALLIDA = "consulta_informativa_fallida"
    ACCION_DESCONOCIDA = "accion_desconocida"


COMANDOS_CONTROL_CONFIRMACION: frozenset[str] = frozenset({
    "confirmacion_cancelada",
    "confirmar_accion",
})

COMANDOS_INFORMATIVOS: frozenset[str] = frozenset({
    "analizar_pantalla",
    "buscar_archivos_recientes",
    "buscar_en_web",
    "charla",
    "clima",
    "estado_sistema",
    "info_cancion",
    "leer_contexto_escritorio",
    "listar_salidas_audio",
    "memoria_consultar",
    "obtener_perfil_musical",
    "reporte_clima",
    "respuesta_busqueda",
    "ver_agenda",
    "ver_recados",
    "verificar_actualizaciones",
})

COMANDOS_OPERATIVOS: frozenset[str] = frozenset({
    "abrir_aplicacion",
    "abrir_archivo",
    "abrir_pestanas_busqueda",
    "abrir_radio_musica",
    "activar_escena",
    "agregar_recado",
    "ajustar_volumen",
    "bluetooth",
    "borrar_recado",
    "cambiar_escritorio",
    "cambiar_salida_audio",
    "captura",
    "cerrar_aplicacion",
    "cerrar_todo",
    "conectar_bluetooth",
    "control_aeri",
    "control_energia",
    "control_multimedia",
    "controlar_bluetooth",
    "controlar_microfono",
    "copiar_al_portapapeles",
    "crear_evento",
    "desconectar_bluetooth",
    "deshacer_escena",
    "deshacer_movimiento_archivo",
    "energia",
    "memoria_guardar",
    "memoria_olvidar",
    "mostrar_avatar",
    "mover_archivo",
    "mover_ventana",
    "multimedia",
    "radio_musica",
    "recordatorio",
    "reiniciar_servidor",
    "reproducir_musica_aeri",
    "tomar_captura",
    "volumen",
})

assert COMANDOS_CONTROL_CONFIRMACION.isdisjoint(COMANDOS_INFORMATIVOS)
assert COMANDOS_CONTROL_CONFIRMACION.isdisjoint(COMANDOS_OPERATIVOS)
assert COMANDOS_INFORMATIVOS.isdisjoint(COMANDOS_OPERATIVOS)
assert len(COMANDOS_CONTROL_CONFIRMACION | COMANDOS_INFORMATIVOS | COMANDOS_OPERATIVOS) == 56

PATRON_CONFIRMAR = re.compile(
    r"\b(s[ií]|confirmo|dale|procede|afirmativo|adelante|hazlo|hágalo|hagalo)\b",
    re.IGNORECASE,
)
PATRON_CANCELAR = re.compile(
    r"\b(no|cancela|cancelar|negativo|olv[ií]dalo)\b",
    re.IGNORECASE,
)
PATRON_REPETICION_CONF = re.compile(
    r"\b(otra\s+vez|de\s+nuevo|nuevamente|rep[ií]telo|repitelo|repite)\b",
    re.IGNORECASE,
)

_TIPOS_ESCALARES_INMUTABLES = (type(None), bool, int, float, complex, str, bytes)
_TIPOS_STDLIB_INMUTABLES = (Enum, date, datetime, timedelta, PurePath)


def calcular_edad(timestamp: float, ahora: Optional[float] = None) -> float:
    """Calcula la edad en segundos soportando tanto time.monotonic() como time.time()."""
    if timestamp > 1_000_000_000:
        return max(0.0, time.time() - timestamp)
    referencia = time.monotonic() if ahora is None else ahora
    return max(0.0, referencia - timestamp)


def clasificar_naturaleza_comando(comando: str) -> NaturalezaComando:
    """Clasifica un comando según el catálogo canónico de 56 comandos."""
    if comando in COMANDOS_CONTROL_CONFIRMACION:
        return NaturalezaComando.CONTROL_CONFIRMACION
    if comando in COMANDOS_INFORMATIVOS:
        return NaturalezaComando.INFORMATIVO
    if comando in COMANDOS_OPERATIVOS:
        return NaturalezaComando.OPERATIVO
    return NaturalezaComando.DESCONOCIDO


def _extraer_estado_resultado(resultado: Any) -> EstadoResultado:
    if isinstance(resultado, Resultado):
        return resultado.estado
    if isinstance(resultado, ResultadoSnapshot):
        return resultado.estado
    normalizado = normalizar_resultado(resultado)
    return normalizado.estado


def clasificar_categoria_accion(
    comando: str,
    resultado: Any,
    *,
    confirmacion_activa: bool = False,
) -> CategoriaAccion:
    """Clasifica la categoría semántica de una acción a partir de su naturaleza y estado."""
    naturaleza = clasificar_naturaleza_comando(comando)
    estado = _extraer_estado_resultado(resultado)

    if naturaleza == NaturalezaComando.OPERATIVO:
        if estado == EstadoResultado.SUCCESS:
            return CategoriaAccion.ACCION_VERIFICADA
        if estado == EstadoResultado.FAILURE:
            return CategoriaAccion.ACCION_FALLIDA
        if estado == EstadoResultado.PENDING:
            return CategoriaAccion.ACCION_PENDIENTE
        return CategoriaAccion.REQUIERE_CONFIRMACION

    if naturaleza == NaturalezaComando.INFORMATIVO:
        if estado == EstadoResultado.SUCCESS:
            return CategoriaAccion.RESULTADO_INFORMATIVO
        if estado == EstadoResultado.FAILURE:
            return CategoriaAccion.CONSULTA_INFORMATIVA_FALLIDA
        if estado == EstadoResultado.PENDING:
            log.warning("Comando informativo '%s' devolvió estado PENDING; se trata como informativo.", comando)
            return CategoriaAccion.RESULTADO_INFORMATIVO
        return CategoriaAccion.REQUIERE_CONFIRMACION if confirmacion_activa else CategoriaAccion.RESULTADO_INFORMATIVO

    if naturaleza == NaturalezaComando.CONTROL_CONFIRMACION:
        if comando == "confirmar_accion" or estado == EstadoResultado.NEEDS_CONFIRMATION:
            return CategoriaAccion.REQUIERE_CONFIRMACION
        return CategoriaAccion.RESULTADO_INFORMATIVO

    if estado == EstadoResultado.NEEDS_CONFIRMATION and confirmacion_activa:
        return CategoriaAccion.REQUIERE_CONFIRMACION
    log.warning("Comando desconocido '%s' clasificado como ACCION_DESCONOCIDA (estado=%s).", comando, estado)
    return CategoriaAccion.ACCION_DESCONOCIDA


@dataclass(frozen=True, slots=True)
class PoliticaVigencia:
    ttl_confirmacion_s: float = 30.0
    ttl_desambiguacion_s: float = 30.0
    max_reintentos_desambiguacion: int = 1
    ttl_turno_caliente_s: float = 60.0
    ttl_accion_reciente_s: float = 120.0
    ttl_turno_tibio_s: float = 300.0
    ttl_entidad_activa_s: float = 300.0
    ttl_ultimo_resultado_s: float = 300.0
    ttl_objeto_sesion_s: float = 300.0
    max_turnos: int = 1
    max_entidades_activas: int = 4
    max_objetos_sesion: int = 5


@dataclass(frozen=True, slots=True)
class TurnoSnapshot:
    usuario: str
    asistente: str
    timestamp: float


@dataclass(frozen=True, slots=True)
class ResultadoSnapshot:
    ok: bool
    mensaje: str
    estado: EstadoResultado
    evidencia: Mapping[str, Any]

    def __str__(self) -> str:
        return self.mensaje

    def evidencia_copia(self) -> dict[str, Any]:
        return _descongelar_mapping(self.evidencia)


@dataclass(frozen=True, slots=True)
class AccionRecienteSnapshot:
    comando: str
    args: Mapping[str, Any]
    resultado: ResultadoSnapshot
    categoria: CategoriaAccion
    timestamp: float
    origen: str

    def args_copia(self) -> dict[str, Any]:
        return _descongelar_mapping(self.args)


@dataclass(frozen=True, slots=True)
class ConfirmacionPendiente:
    comando: str
    args: Mapping[str, Any]
    creada_en: float
    ttl_s: float = 30.0
    origen: str = "pc"
    motivo: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "args", _congelar_mapping(self.args, estricto=False))

    def args_copia(self) -> dict[str, Any]:
        return _descongelar_mapping(self.args)


@dataclass(frozen=True, slots=True)
class EntidadActiva:
    tipo: str
    valor: str
    metadatos: Mapping[str, Any]
    actualizada_en: float
    ttl_s: float = 300.0
    origen: str = "pc"

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadatos", _congelar_mapping(self.metadatos, estricto=False))


@dataclass(frozen=True, slots=True)
class ResultadoReciente:
    valor: Any
    actualizado_en: float
    ttl_s: float = 300.0


@dataclass(frozen=True, slots=True)
class OpcionDesambiguacion:
    etiqueta: str
    comando: str
    args: Mapping[str, Any]
    aliases: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "args", _congelar_mapping(self.args, estricto=True))
        object.__setattr__(self, "aliases", tuple(str.__str__(str(a)) for a in self.aliases))

    def args_copia(self) -> dict[str, Any]:
        return _descongelar_mapping(self.args)


@dataclass(frozen=True, slots=True)
class DesambiguacionPendiente:
    motivo: str
    pregunta: str
    opciones: tuple[OpcionDesambiguacion, ...]
    creada_en: float
    ttl_s: float = 30.0
    origen: str = "pc"
    comando_base: str = ""
    slot_faltante: str = ""
    args_parciales: Mapping[str, Any] = MappingProxyType({})
    reintentos: int = 0

    def __post_init__(self) -> None:
        opciones_tuple = tuple(self.opciones)
        for op in opciones_tuple:
            if not isinstance(op, OpcionDesambiguacion):
                raise TypeError(
                    f"Cada elemento de opciones debe ser OpcionDesambiguacion, recibido: {type(op).__name__}"
                )
        object.__setattr__(self, "opciones", opciones_tuple)
        object.__setattr__(self, "args_parciales", _congelar_mapping(self.args_parciales, estricto=True))


@dataclass(frozen=True, slots=True)
class ObjetoSesionReciente:
    tipo: str
    etiqueta: str
    ruta: Optional[str] = None
    recibo_id: Optional[str] = None
    categoria: Optional[str] = None
    tool: str = ""
    metadatos: Mapping[str, Any] = MappingProxyType({})
    actualizado_en: float = 0.0
    ttl_s: float = 300.0
    origen: str = "pc"

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadatos", _congelar_mapping(self.metadatos, estricto=False))


@dataclass(frozen=True, slots=True)
class InstantaneaEstadoConversacional:
    origen: str
    fase: FaseConversacional
    evaluada_en: float
    turnos_calientes: tuple[TurnoSnapshot, ...]
    turnos_tibios: tuple[TurnoSnapshot, ...]
    accion_reciente: Optional[AccionRecienteSnapshot]
    confirmacion_pendiente: Optional[ConfirmacionPendiente]
    ultimo_resultado: Any
    entidades_activas: Mapping[str, EntidadActiva]
    desambiguacion_pendiente: Optional[DesambiguacionPendiente] = None
    objetos_sesion: tuple[ObjetoSesionReciente, ...] = ()


_TIPOS_SNAPSHOT = (
    TurnoSnapshot,
    ResultadoSnapshot,
    AccionRecienteSnapshot,
    ConfirmacionPendiente,
    OpcionDesambiguacion,
    DesambiguacionPendiente,
    EntidadActiva,
    ObjetoSesionReciente,
    ResultadoReciente,
    InstantaneaEstadoConversacional,
)


def _congelar_clave(clave: Any, *, estricto: bool) -> Any:
    if type(clave) in _TIPOS_ESCALARES_INMUTABLES:
        return clave
    if isinstance(clave, _TIPOS_STDLIB_INMUTABLES) and not isinstance(clave, Resultado):
        return clave
    if estricto:
        raise TypeError(f"Clave no admitida en estado conversacional estricto: {type(clave).__name__}")
    return str.__str__(str(clave))


def _congelar_mapping(mapping: Optional[Mapping[Any, Any]], *, estricto: bool = False) -> Mapping[Any, Any]:
    if mapping is None:
        return MappingProxyType({})
    if not isinstance(mapping, Mapping):
        if estricto:
            raise TypeError(f"Se esperaba Mapping, recibido: {type(mapping).__name__}")
        return MappingProxyType({})
    return MappingProxyType({
        _congelar_clave(k, estricto=estricto): _congelar_valor(v, estricto=estricto)
        for k, v in mapping.items()
    })


def _congelar_valor(valor: Any, *, estricto: bool = False) -> Any:
    # Resultado hereda de str: debe comprobarse antes de cualquier comprobación de str.
    if isinstance(valor, Resultado):
        return ResultadoSnapshot(
            ok=bool(valor.ok),
            mensaje=str.__str__(str(valor.mensaje)),
            estado=valor.estado,
            evidencia=_congelar_mapping(valor.evidencia, estricto=estricto),
        )
    if isinstance(valor, _TIPOS_SNAPSHOT):
        return valor
    if type(valor) in _TIPOS_ESCALARES_INMUTABLES:
        return valor
    if isinstance(valor, _TIPOS_STDLIB_INMUTABLES):
        return valor
    if isinstance(valor, TurnoConversacion):
        return TurnoSnapshot(
            usuario=str.__str__(str(valor.usuario)),
            asistente=str.__str__(str(valor.asistente)),
            timestamp=float(valor.timestamp),
        )
    if isinstance(valor, AccionLocalReciente):
        res_snap = _congelar_valor(normalizar_resultado(valor.resultado, valor.comando), estricto=estricto)
        categoria = clasificar_categoria_accion(valor.comando, res_snap)
        return AccionRecienteSnapshot(
            comando=str.__str__(str(valor.comando)),
            args=_congelar_mapping(valor.args, estricto=estricto),
            resultado=res_snap,
            categoria=categoria,
            timestamp=float(valor.timestamp),
            origen=str.__str__(str(valor.origen)),
        )
    if isinstance(valor, Mapping):
        return _congelar_mapping(valor, estricto=estricto)
    if isinstance(valor, (list, tuple)):
        if type(valor) not in (list, tuple):
            if estricto:
                raise TypeError(f"Subclase de secuencia no admitida en estado estricto: {type(valor).__name__}")
            return str.__str__(str(valor))
        return tuple(_congelar_valor(x, estricto=estricto) for x in valor)
    if isinstance(valor, (set, frozenset)):
        if type(valor) not in (set, frozenset):
            if estricto:
                raise TypeError(f"Subclase de conjunto no admitida en estado estricto: {type(valor).__name__}")
            return str.__str__(str(valor))
        return frozenset(_congelar_valor(x, estricto=estricto) for x in valor)
    if isinstance(valor, (bytearray, memoryview)):
        return bytes(valor)
    if estricto:
        raise TypeError(f"Tipo no admitido en estado conversacional estricto: {type(valor).__name__}")
    texto = str(valor)
    return texto if type(texto) is str else str.__str__(texto)


def _descongelar_valor(valor: Any) -> Any:
    if isinstance(valor, Mapping):
        return {k: _descongelar_valor(v) for k, v in valor.items()}
    if type(valor) is tuple:
        return [_descongelar_valor(x) for x in valor]
    if type(valor) is frozenset:
        return {_descongelar_valor(x) for x in valor}
    return valor


def _descongelar_mapping(mapping: Mapping[Any, Any]) -> dict[str, Any]:
    return {k: _descongelar_valor(v) for k, v in mapping.items()}


def evaluar_fase_conversacional(
    *,
    confirmacion_vigente: bool,
    desambiguacion_vigente: bool = False,
    accion_reciente: Optional[AccionRecienteSnapshot],
    turnos_calientes: tuple[TurnoSnapshot, ...],
    turnos_tibios: tuple[TurnoSnapshot, ...],
    entidades_activas: Mapping[str, EntidadActiva],
    ultimo_resultado_vigente: bool,
    objetos_sesion: tuple[ObjetoSesionReciente, ...] = (),
) -> FaseConversacional:
    """Evalúa la fase conversacional respetando precedencia estricta."""
    if confirmacion_vigente:
        return FaseConversacional.ESPERANDO_CONFIRMACION
    if desambiguacion_vigente:
        return FaseConversacional.ESPERANDO_DESAMBIGUACION
    if accion_reciente is not None and accion_reciente.categoria == CategoriaAccion.ACCION_PENDIENTE:
        return FaseConversacional.ACCION_EN_PROGRESO
    if turnos_calientes or (
        accion_reciente is not None
        and accion_reciente.categoria in (
            CategoriaAccion.ACCION_VERIFICADA,
            CategoriaAccion.ACCION_FALLIDA,
        )
    ):
        return FaseConversacional.ACTIVA_CALIENTE
    if turnos_tibios or accion_reciente is not None or entidades_activas or objetos_sesion or ultimo_resultado_vigente:
        return FaseConversacional.ACTIVA_TIBIA
    return FaseConversacional.INACTIVA


class _EstadoConversacionalOrigen:
    """Estado interno mutable privado para un único origen canónico."""

    __slots__ = (
        "origen",
        "turnos",
        "accion_reciente",
        "confirmacion",
        "confirmacion_legacy",
        "desambiguacion",
        "ultimo_resultado",
        "ultimo_resultado_raw",
        "entidades_activas",
        "objetos_sesion",
        "ultima_actividad",
    )

    def __init__(self, origen: str) -> None:
        self.origen = origen
        self.turnos: list[TurnoConversacion] = []
        self.accion_reciente: Optional[AccionLocalReciente] = None
        self.confirmacion: Optional[ConfirmacionPendiente] = None
        self.confirmacion_legacy: Any = None
        self.desambiguacion: Optional[DesambiguacionPendiente] = None
        self.ultimo_resultado: Optional[ResultadoReciente] = None
        self.ultimo_resultado_raw: Any = None
        self.entidades_activas: dict[str, EntidadActiva] = {}
        self.objetos_sesion: list[ObjetoSesionReciente] = []
        self.ultima_actividad: Optional[float] = None


class GestorEstadoConversacional:
    """Única fuente de verdad del estado conversacional multiorigen."""

    def __init__(self, politica: Optional[PoliticaVigencia] = None) -> None:
        self.politica = politica or PoliticaVigencia()
        self._lock = threading.RLock()
        self._estados: dict[str, _EstadoConversacionalOrigen] = {
            origen: _EstadoConversacionalOrigen(origen)
            for origen in ORIGENES_CANONICOS
        }

    def _validar_origen(self, origen: str) -> str:
        if not isinstance(origen, str):
            raise ValueError(f"Origen inválido: {origen!r}")
        normalizado = origen.lower().strip()
        if normalizado not in self._estados:
            raise ValueError(f"Origen desconocido: {origen!r}. Permitidos: {ORIGENES_CANONICOS}")
        return normalizado

    def _estado(self, origen: str) -> _EstadoConversacionalOrigen:
        return self._estados[self._validar_origen(origen)]

    def purgar_expirados(self, origen: str, ahora: Optional[float] = None) -> None:
        referencia = time.monotonic() if ahora is None else ahora
        with self._lock:
            estado = self._estado(origen)
            estado.turnos[:] = [
                t for t in estado.turnos
                if calcular_edad(t.timestamp, ahora=referencia) <= self.politica.ttl_turno_tibio_s
            ]
            if (
                estado.accion_reciente is not None
                and calcular_edad(estado.accion_reciente.timestamp, ahora=referencia)
                > self.politica.ttl_accion_reciente_s
            ):
                estado.accion_reciente = None
            if (
                estado.confirmacion is not None
                and calcular_edad(estado.confirmacion.creada_en, ahora=referencia)
                > estado.confirmacion.ttl_s
            ):
                estado.confirmacion = None
                estado.confirmacion_legacy = None
            if (
                estado.desambiguacion is not None
                and calcular_edad(estado.desambiguacion.creada_en, ahora=referencia)
                > estado.desambiguacion.ttl_s
            ):
                estado.desambiguacion = None
            if (
                estado.ultimo_resultado is not None
                and calcular_edad(estado.ultimo_resultado.actualizado_en, ahora=referencia)
                > estado.ultimo_resultado.ttl_s
            ):
                estado.ultimo_resultado = None
                estado.ultimo_resultado_raw = None
            expiradas = [
                tipo for tipo, ent in estado.entidades_activas.items()
                if calcular_edad(ent.actualizada_en, ahora=referencia) > ent.ttl_s
            ]
            for tipo in expiradas:
                del estado.entidades_activas[tipo]
            estado.objetos_sesion[:] = [
                obj for obj in estado.objetos_sesion
                if calcular_edad(obj.actualizado_en, ahora=referencia) <= obj.ttl_s
            ]

    def obtener_instantanea(
        self,
        origen: str,
        ahora: Optional[float] = None,
    ) -> InstantaneaEstadoConversacional:
        referencia = time.monotonic() if ahora is None else ahora
        with self._lock:
            canal = self._validar_origen(origen)
            self.purgar_expirados(canal, ahora=referencia)
            estado = self._estados[canal]

            calientes: list[TurnoSnapshot] = []
            tibios: list[TurnoSnapshot] = []
            for turno in estado.turnos:
                snap = TurnoSnapshot(
                    usuario=str.__str__(str(turno.usuario)),
                    asistente=str.__str__(str(turno.asistente)),
                    timestamp=float(turno.timestamp),
                )
                edad = calcular_edad(turno.timestamp, ahora=referencia)
                if edad <= self.politica.ttl_turno_caliente_s:
                    calientes.append(snap)
                else:
                    tibios.append(snap)

            accion_snap: Optional[AccionRecienteSnapshot] = None
            if estado.accion_reciente is not None:
                acc = estado.accion_reciente
                res_norm = normalizar_resultado(acc.resultado, acc.comando)
                res_snap = _congelar_valor(res_norm, estricto=False)
                categoria = clasificar_categoria_accion(
                    acc.comando,
                    res_snap,
                    confirmacion_activa=estado.confirmacion is not None,
                )
                accion_snap = AccionRecienteSnapshot(
                    comando=str.__str__(str(acc.comando)),
                    args=_congelar_mapping(acc.args, estricto=False),
                    resultado=res_snap,
                    categoria=categoria,
                    timestamp=float(acc.timestamp),
                    origen=canal,
                )

            ultimo_res = estado.ultimo_resultado.valor if estado.ultimo_resultado is not None else None
            entidades_proxy = MappingProxyType(dict(estado.entidades_activas))
            objetos_snap = tuple(reversed(estado.objetos_sesion))
            turnos_calientes = tuple(calientes)
            turnos_tibios = tuple(tibios)
            fase = evaluar_fase_conversacional(
                confirmacion_vigente=estado.confirmacion is not None,
                desambiguacion_vigente=estado.desambiguacion is not None,
                accion_reciente=accion_snap,
                turnos_calientes=turnos_calientes,
                turnos_tibios=turnos_tibios,
                entidades_activas=entidades_proxy,
                ultimo_resultado_vigente=estado.ultimo_resultado is not None,
                objetos_sesion=objetos_snap,
            )
            return InstantaneaEstadoConversacional(
                origen=canal,
                fase=fase,
                evaluada_en=referencia,
                turnos_calientes=turnos_calientes,
                turnos_tibios=turnos_tibios,
                accion_reciente=accion_snap,
                confirmacion_pendiente=estado.confirmacion,
                ultimo_resultado=ultimo_res,
                entidades_activas=entidades_proxy,
                desambiguacion_pendiente=estado.desambiguacion,
                objetos_sesion=objetos_snap,
            )

    def registrar_turno(
        self,
        origen: str,
        usuario: str,
        asistente: str,
        timestamp: Optional[float] = None,
    ) -> TurnoSnapshot:
        ahora = time.monotonic() if timestamp is None else float(timestamp)
        with self._lock:
            estado = self._estado(origen)
            turno = TurnoConversacion(
                usuario=str(usuario),
                asistente=str(asistente),
                timestamp=ahora,
            )
            estado.turnos.append(turno)
            if self.politica.max_turnos > 0 and len(estado.turnos) > self.politica.max_turnos:
                estado.turnos[:] = estado.turnos[-self.politica.max_turnos:]
            estado.ultima_actividad = ahora
            return TurnoSnapshot(
                usuario=turno.usuario,
                asistente=turno.asistente,
                timestamp=turno.timestamp,
            )

    def registrar_entidad(
        self,
        origen: str,
        tipo: str,
        valor: str,
        metadatos: Optional[Mapping[str, Any]] = None,
        *,
        ttl_s: Optional[float] = None,
        timestamp: Optional[float] = None,
    ) -> EntidadActiva:
        ahora = time.monotonic() if timestamp is None else float(timestamp)
        ttl = self.politica.ttl_entidad_activa_s if ttl_s is None else float(ttl_s)
        meta_congelados = _congelar_mapping(metadatos, estricto=True)
        with self._lock:
            canal = self._validar_origen(origen)
            estado = self._estados[canal]
            entidad = EntidadActiva(
                tipo=str(tipo),
                valor=str(valor),
                metadatos=meta_congelados,
                actualizada_en=ahora,
                ttl_s=ttl,
                origen=canal,
            )
            if tipo not in estado.entidades_activas and len(estado.entidades_activas) >= self.politica.max_entidades_activas:
                candidato = min(
                    (k for k in estado.entidades_activas if k != tipo),
                    key=lambda k: estado.entidades_activas[k].actualizada_en,
                )
                del estado.entidades_activas[candidato]
            estado.entidades_activas[tipo] = entidad
            estado.ultima_actividad = ahora
            return entidad

    def obtener_entidad(
        self,
        origen: str,
        tipo: str,
        ahora: Optional[float] = None,
    ) -> Optional[EntidadActiva]:
        referencia = time.monotonic() if ahora is None else ahora
        with self._lock:
            estado = self._estado(origen)
            entidad = estado.entidades_activas.get(tipo)
            if entidad is None:
                return None
            if calcular_edad(entidad.actualizada_en, ahora=referencia) > entidad.ttl_s:
                del estado.entidades_activas[tipo]
                return None
            return entidad

    def limpiar_entidad(self, origen: str, tipo: str) -> None:
        with self._lock:
            estado = self._estado(origen)
            estado.entidades_activas.pop(tipo, None)

    def registrar_objeto_sesion(
        self,
        origen: str,
        tipo: str,
        etiqueta: str,
        *,
        ruta: Optional[str] = None,
        recibo_id: Optional[str] = None,
        categoria: Optional[str] = None,
        tool: str = "",
        metadatos: Optional[Mapping[str, Any]] = None,
        ttl_s: Optional[float] = None,
        timestamp: Optional[float] = None,
    ) -> ObjetoSesionReciente:
        ahora = time.monotonic() if timestamp is None else float(timestamp)
        ttl = self.politica.ttl_objeto_sesion_s if ttl_s is None else float(ttl_s)
        meta_congelados = _congelar_mapping(metadatos, estricto=False)
        ruta_norm = str(ruta) if ruta is not None else None
        recibo_norm = str(recibo_id) if recibo_id is not None else None
        with self._lock:
            canal = self._validar_origen(origen)
            estado = self._estados[canal]
            estado.objetos_sesion[:] = [
                o
                for o in estado.objetos_sesion
                if calcular_edad(o.actualizado_en, ahora=ahora) <= o.ttl_s
                and (
                    (o.tipo, o.ruta) != (str(tipo), ruta_norm)
                    if ruta_norm is not None
                    else (o.tipo, o.ruta, o.recibo_id) != (str(tipo), ruta_norm, recibo_norm)
                )
            ]
            obj = ObjetoSesionReciente(
                tipo=str(tipo),
                etiqueta=str(etiqueta),
                ruta=ruta_norm,
                recibo_id=recibo_norm,
                categoria=str(categoria) if categoria is not None else None,
                tool=str(tool),
                metadatos=meta_congelados,
                actualizado_en=ahora,
                ttl_s=ttl,
                origen=canal,
            )
            estado.objetos_sesion.append(obj)
            if self.politica.max_objetos_sesion > 0 and len(estado.objetos_sesion) > self.politica.max_objetos_sesion:
                estado.objetos_sesion[:] = estado.objetos_sesion[-self.politica.max_objetos_sesion:]
            estado.ultima_actividad = ahora
            return obj

    def obtener_objetos_sesion(
        self,
        origen: str,
        *,
        tipo: Optional[str] = None,
        ahora: Optional[float] = None,
    ) -> tuple[ObjetoSesionReciente, ...]:
        referencia = time.monotonic() if ahora is None else ahora
        with self._lock:
            estado = self._estado(origen)
            estado.objetos_sesion[:] = [
                o for o in estado.objetos_sesion
                if calcular_edad(o.actualizado_en, ahora=referencia) <= o.ttl_s
            ]
            items = list(reversed(estado.objetos_sesion))
            if tipo is not None:
                items = [o for o in items if o.tipo == tipo]
            return tuple(items)

    def limpiar_objetos_sesion(self, origen: str) -> None:
        with self._lock:
            estado = self._estado(origen)
            estado.objetos_sesion.clear()

    def _registrar_objetos_desde_resultado(
        self,
        canal: str,
        nombre_tool: str,
        args_dict: Mapping[str, Any],
        res_norm: Resultado,
        ahora: float,
    ) -> None:
        if not res_norm.ok:
            return
        evidencia = res_norm.evidencia if isinstance(res_norm.evidencia, Mapping) else {}
        if nombre_tool == "buscar_archivos_recientes":
            archivos_ev = evidencia.get("archivos")
            if isinstance(archivos_ev, list):
                for item in reversed(archivos_ev[:3]):
                    if isinstance(item, Mapping):
                        ruta = item.get("ruta")
                        nombre = item.get("nombre") or (PurePath(str(ruta)).name if ruta else "")
                        if nombre:
                            self.registrar_objeto_sesion(
                                canal,
                                "archivo",
                                str(nombre),
                                ruta=str(ruta) if ruta is not None else None,
                                categoria=str(item.get("carpeta")) if item.get("carpeta") is not None else None,
                                tool=nombre_tool,
                                timestamp=ahora,
                            )
        elif nombre_tool == "abrir_archivo":
            ruta = evidencia.get("ruta") or args_dict.get("ruta")
            if ruta:
                etiqueta = evidencia.get("nombre") or PurePath(str(ruta)).name
                self.registrar_objeto_sesion(
                    canal,
                    "archivo",
                    str(etiqueta),
                    ruta=str(ruta),
                    tool=nombre_tool,
                    timestamp=ahora,
                )
        elif nombre_tool == "mover_archivo":
            destino = evidencia.get("destino")
            origen_mov = evidencia.get("origen")
            recibo_id = evidencia.get("recibo_id")
            if destino:
                if origen_mov and str(origen_mov) != str(destino):
                    with self._lock:
                        estado = self._estados[canal]
                        estado.objetos_sesion[:] = [
                            o for o in estado.objetos_sesion
                            if o.ruta != str(origen_mov)
                        ]
                self.registrar_objeto_sesion(
                    canal,
                    "archivo",
                    PurePath(str(destino)).name,
                    ruta=str(destino),
                    recibo_id=str(recibo_id) if recibo_id is not None else None,
                    tool=nombre_tool,
                    metadatos={"origen": origen_mov, "destino": destino},
                    timestamp=ahora,
                )
        elif nombre_tool == "deshacer_movimiento_archivo":
            restaurado = evidencia.get("restaurado") or evidencia.get("origen")
            destino_prev = evidencia.get("destino")
            recibo_id = evidencia.get("recibo_id") or args_dict.get("recibo_id")
            recibo_norm = str(recibo_id) if recibo_id is not None else None
            destino_norm = str(destino_prev) if destino_prev is not None else None
            if restaurado:
                with self._lock:
                    estado = self._estados[canal]
                    estado.objetos_sesion[:] = [
                        o for o in estado.objetos_sesion
                        if not (
                            (recibo_norm is not None and o.recibo_id == recibo_norm)
                            or (destino_norm is not None and o.ruta == destino_norm)
                        )
                    ]
                self.registrar_objeto_sesion(
                    canal,
                    "archivo",
                    PurePath(str(restaurado)).name,
                    ruta=str(restaurado),
                    recibo_id=recibo_norm,
                    tool=nombre_tool,
                    timestamp=ahora,
                )

    def _procesar_entidad_cancion(self, origen: str, resultado_msg: str, ahora: float) -> None:
        prefijo = "Actualmente está sonando:"
        if resultado_msg.startswith(prefijo):
            texto = resultado_msg[len(prefijo):].strip()
            if texto:
                self.registrar_entidad(
                    origen,
                    "cancion",
                    texto,
                    {},
                    ttl_s=self.politica.ttl_entidad_activa_s,
                    timestamp=ahora,
                )
                return
        self.limpiar_entidad(origen, "cancion")

    def registrar_accion_local(
        self,
        origen: str,
        comando: str,
        args: Mapping[str, Any],
        resultado: Any,
        *,
        timestamp: Optional[float] = None,
    ) -> Optional[AccionRecienteSnapshot]:
        ahora = time.monotonic() if timestamp is None else float(timestamp)
        res_orig = resultado if isinstance(resultado, Resultado) else normalizar_resultado(resultado, comando)
        evidencia_clonada = _descongelar_mapping(_congelar_mapping(res_orig.evidencia, estricto=False))
        res_norm = Resultado(
            ok=res_orig.ok,
            mensaje=res_orig.mensaje,
            evidencia=evidencia_clonada,
            estado=res_orig.estado,
        )
        naturaleza = clasificar_naturaleza_comando(comando)
        args_copia = _descongelar_mapping(_congelar_mapping(args, estricto=False)) if isinstance(args, Mapping) else {}

        with self._lock:
            canal = self._validar_origen(origen)
            estado = self._estados[canal]
            estado.ultima_actividad = ahora

            if naturaleza == NaturalezaComando.CONTROL_CONFIRMACION:
                self.fijar_ultimo_resultado(canal, res_norm, timestamp=ahora)
                if comando == "confirmacion_cancelada":
                    self.limpiar_confirmacion(canal)
                return None

            accion = AccionLocalReciente(
                comando=comando,
                args=args_copia,
                resultado=res_norm,
                timestamp=ahora,
                origen=canal,
            )
            estado.accion_reciente = accion
            self.fijar_ultimo_resultado(canal, res_norm, timestamp=ahora)

            if comando == "info_cancion":
                self._procesar_entidad_cancion(canal, str(res_norm), ahora)
            elif naturaleza == NaturalezaComando.OPERATIVO:
                if (
                    comando == "abrir_aplicacion"
                    and res_norm.ok
                    and res_norm.estado in (EstadoResultado.SUCCESS, EstadoResultado.PENDING)
                ):
                    app_name = str(args_copia.get("app_name") or args_copia.get("aplicacion") or "").strip()
                    if app_name:
                        self.registrar_entidad(
                            canal,
                            "aplicacion",
                            app_name,
                            {},
                            ttl_s=self.politica.ttl_entidad_activa_s,
                            timestamp=ahora,
                        )
                elif res_norm.estado == EstadoResultado.SUCCESS:
                    if comando == "mover_ventana" and isinstance(res_norm.evidencia, Mapping) and res_norm.evidencia.get("address"):
                        address = str(res_norm.evidencia["address"])
                        valor_ventana = str(args_copia.get("app_name") or args_copia.get("ventana") or address)
                        meta: dict[str, Any] = {"address": address}
                        if "escritorio" in res_norm.evidencia:
                            meta["escritorio"] = res_norm.evidencia["escritorio"]
                        elif "escritorio" in args_copia:
                            meta["escritorio"] = args_copia["escritorio"]
                        if "clase" in res_norm.evidencia:
                            meta["clase"] = str(res_norm.evidencia["clase"])
                        self.registrar_entidad(
                            canal,
                            "ventana",
                            valor_ventana,
                            meta,
                            ttl_s=self.politica.ttl_entidad_activa_s,
                            timestamp=ahora,
                        )
                    elif comando == "cerrar_aplicacion" and res_norm.ok:
                        self.limpiar_entidad(canal, "aplicacion")

            self._registrar_objetos_desde_resultado(canal, comando, args_copia, res_norm, ahora)

            res_snap = _congelar_valor(res_norm, estricto=False)
            categoria = clasificar_categoria_accion(
                comando,
                res_snap,
                confirmacion_activa=estado.confirmacion is not None,
            )
            return AccionRecienteSnapshot(
                comando=comando,
                args=_congelar_mapping(args_copia, estricto=False),
                resultado=res_snap,
                categoria=categoria,
                timestamp=ahora,
                origen=canal,
            )

    def registrar_resultado_herramienta(
        self,
        origen: str,
        nombre_tool: str,
        resultado: Any,
        *,
        args: Optional[Mapping[str, Any]] = None,
        timestamp: Optional[float] = None,
    ) -> None:
        ahora = time.monotonic() if timestamp is None else float(timestamp)
        with self._lock:
            canal = self._validar_origen(origen)
            self._estados[canal].ultima_actividad = ahora
            if isinstance(resultado, (str, Resultado)):
                self.fijar_ultimo_resultado(canal, str(resultado), timestamp=ahora)
            else:
                self.fijar_ultimo_resultado(canal, resultado, timestamp=ahora)
            if nombre_tool == "info_cancion":
                self._procesar_entidad_cancion(canal, str(resultado), ahora)
            res_norm = resultado if isinstance(resultado, Resultado) else normalizar_resultado(resultado, nombre_tool)
            args_dict = args if isinstance(args, Mapping) else {}
            if (
                nombre_tool == "abrir_aplicacion"
                and res_norm.ok
                and res_norm.estado in (EstadoResultado.SUCCESS, EstadoResultado.PENDING)
            ):
                ev_map = res_norm.evidencia if isinstance(res_norm.evidencia, Mapping) else {}
                app_name = str(
                    args_dict.get("app_name")
                    or args_dict.get("aplicacion")
                    or ev_map.get("app_name")
                    or ""
                ).strip()
                if app_name:
                    self.registrar_entidad(
                        canal,
                        "aplicacion",
                        app_name,
                        {},
                        ttl_s=self.politica.ttl_entidad_activa_s,
                        timestamp=ahora,
                    )
            elif (
                nombre_tool == "cerrar_aplicacion"
                and res_norm.ok
                and res_norm.estado == EstadoResultado.SUCCESS
            ):
                self.limpiar_entidad(canal, "aplicacion")
            self._registrar_objetos_desde_resultado(canal, nombre_tool, args_dict, res_norm, ahora)

    def fijar_confirmacion(
        self,
        origen: str,
        comando: str,
        args: Mapping[str, Any],
        *,
        motivo: str = "",
        ttl_s: Optional[float] = None,
        timestamp: Optional[float] = None,
    ) -> ConfirmacionPendiente:
        ahora = time.monotonic() if timestamp is None else float(timestamp)
        ttl = self.politica.ttl_confirmacion_s if ttl_s is None else float(ttl_s)
        args_congelados = _congelar_mapping(args, estricto=True)
        with self._lock:
            canal = self._validar_origen(origen)
            estado = self._estados[canal]
            conf = ConfirmacionPendiente(
                comando=str(comando),
                args=args_congelados,
                creada_en=ahora,
                ttl_s=ttl,
                origen=canal,
                motivo=str(motivo),
            )
            estado.confirmacion = conf
            estado.confirmacion_legacy = None
            estado.ultima_actividad = ahora
            return conf

    def _fijar_confirmacion_legacy(
        self,
        origen: str,
        datos: Any,
        *,
        comando: str = "energia",
        motivo: str = "",
        timestamp: Optional[float] = None,
    ) -> Optional[ConfirmacionPendiente]:
        with self._lock:
            canal = self._validar_origen(origen)
            estado = self._estados[canal]
            if datos is None:
                estado.confirmacion = None
                estado.confirmacion_legacy = None
                return None
            if isinstance(datos, ConfirmacionPendiente):
                estado.confirmacion = datos
                estado.confirmacion_legacy = None
                estado.ultima_actividad = datos.creada_en
                return datos
            ahora = time.monotonic() if timestamp is None else float(timestamp)
            if isinstance(datos, Mapping):
                cmd_val = datos.get("comando")
                cmd = cmd_val if isinstance(cmd_val, str) and cmd_val else str(comando)
                conf = ConfirmacionPendiente(
                    comando=cmd,
                    args=_congelar_mapping(datos, estricto=False),
                    creada_en=ahora,
                    ttl_s=self.politica.ttl_confirmacion_s,
                    origen=canal,
                    motivo=str(motivo),
                )
                estado.confirmacion = conf
                estado.confirmacion_legacy = None
            else:
                conf = ConfirmacionPendiente(
                    comando=str(comando),
                    args={},
                    creada_en=ahora,
                    ttl_s=self.politica.ttl_confirmacion_s,
                    origen=canal,
                    motivo=str(motivo),
                )
                estado.confirmacion = conf
                estado.confirmacion_legacy = datos
            estado.ultima_actividad = ahora
            return conf

    def obtener_confirmacion(
        self,
        origen: str,
        ahora: Optional[float] = None,
    ) -> Optional[ConfirmacionPendiente]:
        referencia = time.monotonic() if ahora is None else ahora
        with self._lock:
            estado = self._estado(origen)
            conf = estado.confirmacion
            if conf is None:
                return None
            if calcular_edad(conf.creada_en, ahora=referencia) > conf.ttl_s:
                estado.confirmacion = None
                estado.confirmacion_legacy = None
                return None
            return conf

    def limpiar_confirmacion(self, origen: str) -> None:
        with self._lock:
            estado = self._estado(origen)
            estado.confirmacion = None
            estado.confirmacion_legacy = None

    def resolver_confirmacion(
        self,
        origen: str,
        texto: str,
        ahora: Optional[float] = None,
    ) -> tuple[str, Optional[ConfirmacionPendiente]]:
        referencia = time.monotonic() if ahora is None else ahora
        with self._lock:
            estado = self._estado(origen)
            conf = estado.confirmacion
            if conf is None:
                return "SIN_CONFIRMACION", None
            if calcular_edad(conf.creada_en, ahora=referencia) > conf.ttl_s:
                estado.confirmacion = None
                estado.confirmacion_legacy = None
                return "EXPIRADA", None
            estado.confirmacion = None
            estado.confirmacion_legacy = None
            if PATRON_CANCELAR.search(texto):
                return "CANCELADA", conf
            if PATRON_REPETICION_CONF.search(texto):
                return "DESCARTADA_POR_NUEVO_MENSAJE", conf
            if PATRON_CONFIRMAR.search(texto):
                return "CONFIRMADA", conf
            return "DESCARTADA_POR_NUEVO_MENSAJE", conf

    def fijar_ultimo_resultado(
        self,
        origen: str,
        valor: Any,
        *,
        timestamp: Optional[float] = None,
    ) -> None:
        ahora = time.monotonic() if timestamp is None else float(timestamp)
        with self._lock:
            estado = self._estado(origen)
            if valor is None:
                estado.ultimo_resultado = None
                estado.ultimo_resultado_raw = None
            else:
                estado.ultimo_resultado_raw = valor
                estado.ultimo_resultado = ResultadoReciente(
                    valor=_congelar_valor(valor, estricto=False),
                    actualizado_en=ahora,
                    ttl_s=self.politica.ttl_ultimo_resultado_s,
                )
            estado.ultima_actividad = ahora

    def obtener_ultimo_resultado(
        self,
        origen: str,
        ahora: Optional[float] = None,
    ) -> Any:
        referencia = time.monotonic() if ahora is None else ahora
        with self._lock:
            estado = self._estado(origen)
            rec = estado.ultimo_resultado
            if rec is None:
                return None
            if calcular_edad(rec.actualizado_en, ahora=referencia) > rec.ttl_s:
                estado.ultimo_resultado = None
                estado.ultimo_resultado_raw = None
                return None
            return estado.ultimo_resultado_raw

    def fijar_desambiguacion(
        self,
        origen: str,
        desambiguacion: DesambiguacionPendiente,
    ) -> DesambiguacionPendiente:
        if not isinstance(desambiguacion, DesambiguacionPendiente):
            raise TypeError(f"Se esperaba DesambiguacionPendiente, recibido: {type(desambiguacion).__name__}")
        with self._lock:
            canal = self._validar_origen(origen)
            estado = self._estados[canal]
            ajustada = (
                desambiguacion
                if desambiguacion.origen == canal
                else DesambiguacionPendiente(
                    motivo=desambiguacion.motivo,
                    pregunta=desambiguacion.pregunta,
                    opciones=desambiguacion.opciones,
                    creada_en=desambiguacion.creada_en,
                    ttl_s=desambiguacion.ttl_s,
                    origen=canal,
                    comando_base=desambiguacion.comando_base,
                    slot_faltante=desambiguacion.slot_faltante,
                    args_parciales=desambiguacion.args_parciales,
                    reintentos=desambiguacion.reintentos,
                )
            )
            estado.desambiguacion = ajustada
            estado.ultima_actividad = ajustada.creada_en
            return ajustada

    def obtener_desambiguacion(
        self,
        origen: str,
        ahora: Optional[float] = None,
    ) -> Optional[DesambiguacionPendiente]:
        referencia = time.monotonic() if ahora is None else ahora
        with self._lock:
            estado = self._estado(origen)
            desamb = estado.desambiguacion
            if desamb is None:
                return None
            if calcular_edad(desamb.creada_en, ahora=referencia) > desamb.ttl_s:
                estado.desambiguacion = None
                return None
            return desamb

    def limpiar_desambiguacion(self, origen: str) -> None:
        with self._lock:
            estado = self._estado(origen)
            estado.desambiguacion = None

    def consumir_desambiguacion(
        self,
        origen: str,
        ahora: Optional[float] = None,
    ) -> tuple[str, Optional[DesambiguacionPendiente]]:
        referencia = time.monotonic() if ahora is None else ahora
        with self._lock:
            estado = self._estado(origen)
            desamb = estado.desambiguacion
            if desamb is None:
                return "SIN_DESAMBIGUACION", None
            estado.desambiguacion = None
            if calcular_edad(desamb.creada_en, ahora=referencia) > desamb.ttl_s:
                return "EXPIRADA", None
            return "VIGENTE", desamb

    def limpiar_origen(
        self,
        origen: str,
        *,
        incluir_confirmacion: bool = True,
        incluir_desambiguacion: bool = True,
    ) -> None:
        with self._lock:
            estado = self._estado(origen)
            estado.turnos.clear()
            estado.accion_reciente = None
            estado.ultimo_resultado = None
            estado.ultimo_resultado_raw = None
            estado.entidades_activas.clear()
            estado.objetos_sesion.clear()
            if incluir_confirmacion:
                estado.confirmacion = None
                estado.confirmacion_legacy = None
            if incluir_desambiguacion:
                estado.desambiguacion = None
            estado.ultima_actividad = None

    def reiniciar_todo(self) -> None:
        with self._lock:
            for origen in ORIGENES_CANONICOS:
                self.limpiar_origen(origen, incluir_confirmacion=True, incluir_desambiguacion=True)
