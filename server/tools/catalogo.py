"""Catálogo formal de herramientas, niveles de permiso y ejecución segura (U-5.2)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import Enum
import inspect
import math
from typing import Any, Callable, Literal, Optional, Sequence, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

try:
    from resultado import EstadoResultado, Resultado, normalizar_resultado
    from services.llm import LLMToolDefinition
    from services import audio as _audio_svc
    from services import contexto_escritorio as _ctx_escritorio_svc
    from services import escenas as _escenas_svc
    from services import memoria_musica as _memoria_musica_svc
    from services import musica_aeri as _musica_aeri_svc
    from tools.permisos_f01 import (
        mensaje_confirmacion_voz,
        solicitar_confirmacion_conversacional,
    )
except ModuleNotFoundError as error:
    if error.name not in ("resultado", "services", "tools"):
        raise
    from server.resultado import EstadoResultado, Resultado, normalizar_resultado
    from server.services.llm import LLMToolDefinition
    from server.services import audio as _audio_svc
    from server.services import contexto_escritorio as _ctx_escritorio_svc
    from server.services import escenas as _escenas_svc
    from server.services import memoria_musica as _memoria_musica_svc
    from server.services import musica_aeri as _musica_aeri_svc
    from server.tools.permisos_f01 import (
        mensaje_confirmacion_voz,
        solicitar_confirmacion_conversacional,
    )

_CLAVES_INTERNAS_PROHIBIDAS: frozenset[str] = frozenset({"_confirmado_f01"})
_PERFILES_JUEGO_NORM: frozenset[str] = frozenset({
    "juego",
    "modo juego",
    "modo_juego",
    "perfil_juego",
    "perfil_mmo",
    "game",
    "gaming",
})


class NivelPermiso(str, Enum):
    """Nivel formal de permiso de cada herramienta registrada."""

    LECTURA = "lectura"
    REVERSIBLE = "reversible"
    SENSIBLE_F01 = "sensible_f01"


def podar_evidencia(
    valor: Any,
    *,
    max_str: int = 400,
    max_items: int = 12,
    max_depth: int = 4,
) -> Any:
    """Poda recursiva y determinista de estructuras de evidencia sin mutar el original."""
    if valor is None or isinstance(valor, (bool, int, float)):
        return valor
    if isinstance(valor, str):
        if len(valor) <= max_str:
            return valor
        if max_str <= 3:
            return valor[:max_str]
        return valor[: max_str - 3] + "..."
    if max_depth <= 0:
        texto = str(valor)
        return podar_evidencia(texto, max_str=max_str, max_items=max_items, max_depth=1)
    if isinstance(valor, dict):
        nuevo: dict[Any, Any] = {}
        for idx, (k, v) in enumerate(valor.items()):
            if idx >= max_items:
                nuevo["_truncado"] = len(valor) - max_items
                break
            clave = k if isinstance(k, (str, int, float, bool)) or k is None else str(k)
            nuevo[clave] = podar_evidencia(
                v,
                max_str=max_str,
                max_items=max_items,
                max_depth=max_depth - 1,
            )
        return nuevo
    if isinstance(valor, (list, tuple)):
        items = [
            podar_evidencia(
                item,
                max_str=max_str,
                max_items=max_items,
                max_depth=max_depth - 1,
            )
            for item in valor[:max_items]
        ]
        return items
    return podar_evidencia(str(valor), max_str=max_str, max_items=max_items, max_depth=1)


def _evaluar_bloqueo_juego(resource_manager: Any) -> tuple[bool, str]:
    """Evalúa si ResourceManager bloquea por perfil JUEGO o juego activo devolviendo el motivo."""
    if resource_manager is None:
        return False, "OK"

    esta_juego_fn = getattr(resource_manager, "esta_en_modo_juego", None)
    if callable(esta_juego_fn):
        try:
            res = esta_juego_fn()
            if isinstance(res, tuple):
                en_juego = bool(res[0])
                motivo = str(res[1]) if len(res) > 1 and res[1] else ("PERFIL_JUEGO" if en_juego else "OK")
                return en_juego, motivo
            en_juego = bool(res)
            return en_juego, ("PERFIL_JUEGO" if en_juego else "OK")
        except Exception:
            pass

    tiene_perfil = False
    perfil: Any = None
    if hasattr(resource_manager, "perfil_activo"):
        tiene_perfil = True
        perfil = getattr(resource_manager, "perfil_activo", None)
    elif callable(getattr(resource_manager, "obtener_perfil", None)):
        tiene_perfil = True
        try:
            perfil = resource_manager.obtener_perfil()
        except Exception:
            perfil = None

    if tiene_perfil and perfil is not None:
        es_juego_fn = getattr(resource_manager, "es_perfil_juego", None)
        evaluado = False
        if callable(es_juego_fn) and isinstance(perfil, str):
            try:
                if bool(es_juego_fn(perfil)):
                    return True, "PERFIL_JUEGO"
                evaluado = True
            except Exception:
                evaluado = False
        if not evaluado:
            raw = getattr(perfil, "value", getattr(perfil, "name", perfil))
            norm = str(raw).strip().lower()
            if norm in _PERFILES_JUEGO_NORM or "juego" in norm or "gaming" in norm:
                return True, "PERFIL_JUEGO"

        detectar_fn = getattr(resource_manager, "detectar_juego_activo", None)
        if callable(detectar_fn):
            try:
                resultado_det = detectar_fn()
                juego_det = resultado_det[0] if isinstance(resultado_det, tuple) else resultado_det
                if juego_det:
                    return True, "JUEGO_EN_EJECUCION"
            except Exception:
                pass
        return False, "OK"

    evaluar_fn = getattr(resource_manager, "evaluar_admision", None)
    if callable(evaluar_fn):
        try:
            decision = evaluar_fn()
            motivo = getattr(decision, "motivo", None)
            motivo_raw = getattr(motivo, "value", motivo)
            motivo_up = str(motivo_raw).strip().upper()
            if motivo_up in ("PERFIL_JUEGO", "JUEGO_EN_EJECUCION"):
                return True, motivo_up
        except Exception:
            return False, "OK"

    return False, "OK"


def _es_perfil_juego_activo(resource_manager: Any) -> bool:
    """Evalúa de forma defensiva si ResourceManager indica perfil JUEGO o juego activo."""
    en_juego, _ = _evaluar_bloqueo_juego(resource_manager)
    return en_juego


@dataclass(frozen=True)
class EspecificacionTool:
    """Definición formal y política de ejecución de una herramienta."""

    nombre: str
    descripcion: str
    parametros_schema: dict[str, Any]
    nivel_permiso: NivelPermiso
    ejecutor: Callable[..., Any]
    modelo_args: Optional[type[BaseModel]] = None
    requiere_confirmacion_dinamica: Optional[Callable[[dict[str, Any]], tuple[bool, str]]] = None
    bloqueada_en_juego: bool = False
    max_evidencia_str: int = 400
    pasa_mensaje_usuario: bool = False
    comando_confirmado: Optional[str] = None
    acepta_confirmacion_interna: bool = False

    def a_llm_tool_definition(self) -> LLMToolDefinition:
        """Convierte la especificación a LLMToolDefinition agnóstico."""
        return LLMToolDefinition(
            nombre=self.nombre,
            descripcion=self.descripcion,
            parametros=self.parametros_schema,
        )

    def a_openai_schema(self) -> dict[str, Any]:
        """Convierte la especificación al formato OpenAI/Groq function tool."""
        return {
            "type": "function",
            "function": {
                "name": self.nombre,
                "description": self.descripcion,
                "parameters": self.parametros_schema,
            },
        }


class CatalogoTools:
    """Registro central de especificaciones y ejecutor unificado con guardas."""

    def __init__(self) -> None:
        self._specs: dict[str, EspecificacionTool] = {}

    def registrar(self, spec: EspecificacionTool) -> EspecificacionTool:
        self._specs[spec.nombre] = spec
        return spec

    def obtener(self, nombre: str) -> Optional[EspecificacionTool]:
        return self._specs.get(nombre)

    def listar_nombres(self) -> list[str]:
        return list(self._specs.keys())

    def definiciones_llm(
        self,
        nombres: Optional[Sequence[str]] = None,
    ) -> list[LLMToolDefinition]:
        if nombres is None:
            return [spec.a_llm_tool_definition() for spec in self._specs.values()]
        return [
            self._specs[n].a_llm_tool_definition()
            for n in nombres
            if n in self._specs
        ]

    def esquemas_openai(
        self,
        nombres: Optional[Sequence[str]] = None,
    ) -> list[dict[str, Any]]:
        if nombres is None:
            return [spec.a_openai_schema() for spec in self._specs.values()]
        return [
            self._specs[n].a_openai_schema()
            for n in nombres
            if n in self._specs
        ]

    async def ejecutar_tool(
        self,
        nombre: str,
        argumentos: dict[str, Any],
        *,
        origen: str = "pc",
        confirmacion_otorgada: bool = False,
        gestor_estado: Any = None,
        resource_manager: Any = None,
        mensaje_usuario: Optional[str] = None,
        verificar_juego: bool = False,
        ejecutor_override: Optional[Callable[..., Any]] = None,
    ) -> Resultado:
        spec = self._specs.get(nombre)
        if spec is None:
            return Resultado(
                ok=False,
                mensaje=f"Error: Herramienta '{nombre}' no encontrada.",
                evidencia={"tool": nombre, "encontrada": False},
                estado=EstadoResultado.FAILURE,
            )

        if not isinstance(argumentos, dict):
            return Resultado(
                ok=False,
                mensaje=f"Error: argumentos inválidos para {nombre}: se esperaba un objeto.",
                evidencia={"tipo_error": "validacion_argumentos", "tool": nombre},
                estado=EstadoResultado.FAILURE,
            )

        claves_reservadas = sorted(set(argumentos) & _CLAVES_INTERNAS_PROHIBIDAS)
        if claves_reservadas:
            return Resultado(
                ok=False,
                mensaje=f"Error: argumentos reservados no permitidos para {nombre}: {', '.join(claves_reservadas)}.",
                evidencia={
                    "tipo_error": "validacion_argumentos",
                    "tool": nombre,
                    "claves_reservadas": claves_reservadas,
                },
                estado=EstadoResultado.FAILURE,
            )

        args_validados: dict[str, Any]
        if spec.modelo_args is not None:
            try:
                modelo = spec.modelo_args.model_validate(argumentos)
                args_validados = modelo.model_dump()
            except ValidationError as exc:
                return Resultado(
                    ok=False,
                    mensaje=f"Error: argumentos inválidos para {nombre}.",
                    evidencia={
                        "tipo_error": "validacion_argumentos",
                        "tool": nombre,
                        "detalle": podar_evidencia(str(exc), max_str=300),
                    },
                    estado=EstadoResultado.FAILURE,
                )
        else:
            args_validados = dict(argumentos)

        if verificar_juego and spec.bloqueada_en_juego:
            bloqueada_juego, motivo_bloqueo = _evaluar_bloqueo_juego(resource_manager)
            if bloqueada_juego:
                return Resultado(
                    ok=False,
                    mensaje=f"Operación pospuesta: modo juego activo ({motivo_bloqueo}).",
                    evidencia={"bloqueada_por": motivo_bloqueo, "tool": nombre},
                    estado=EstadoResultado.FAILURE,
                )

        requiere_conf = spec.nivel_permiso == NivelPermiso.SENSIBLE_F01
        motivo_conf = ""
        if not requiere_conf and spec.requiere_confirmacion_dinamica is not None:
            requiere_din, motivo_din = spec.requiere_confirmacion_dinamica(args_validados)
            if requiere_din:
                requiere_conf = True
                motivo_conf = motivo_din

        if requiere_conf and not confirmacion_otorgada:
            if gestor_estado is not None:
                return solicitar_confirmacion_conversacional(
                    gestor_estado,
                    origen,
                    nombre,
                    args_validados,
                    comando_confirmado=spec.comando_confirmado,
                    motivo=motivo_conf,
                )
            return Resultado(
                ok=False,
                mensaje=mensaje_confirmacion_voz(nombre, args_validados, motivo=motivo_conf),
                evidencia={
                    "requiere_confirmacion": True,
                    "tool": nombre,
                    "motivo": motivo_conf,
                },
                estado=EstadoResultado.NEEDS_CONFIRMATION,
            )

        kwargs_llamada = dict(args_validados)
        if spec.pasa_mensaje_usuario and mensaje_usuario is not None:
            kwargs_llamada["mensaje"] = mensaje_usuario
        if confirmacion_otorgada and spec.acepta_confirmacion_interna:
            kwargs_llamada["_confirmado_f01"] = True

        ejecutor = ejecutor_override or spec.ejecutor
        try:
            res = ejecutor(**kwargs_llamada)
            if inspect.isawaitable(res):
                res = await res
        except TypeError as exc:
            return Resultado(
                ok=False,
                mensaje=f"Error: argumentos inválidos para {nombre}: {exc}",
                evidencia={"tipo_error": "type_error", "tool": nombre},
                estado=EstadoResultado.FAILURE,
            )

        res_norm = normalizar_resultado(res, nombre)
        evidencia_podada = podar_evidencia(
            res_norm.evidencia,
            max_str=spec.max_evidencia_str,
        )
        return Resultado(
            ok=res_norm.ok,
            mensaje=res_norm.mensaje,
            evidencia=evidencia_podada if isinstance(evidencia_podada, dict) else {},
            estado=res_norm.estado,
        )


class ArgsReproducirMusicaAeri(BaseModel):
    """Argumentos tipados para reproducir o encolar música en Aeri."""

    model_config = ConfigDict(extra="forbid")
    consulta: str = ""
    tipo: Literal["cancion", "artista", "genero", "animo", "playlist"] = "cancion"
    encolar: bool = False
    siguiente: bool = False
    url: Optional[str] = None


class ArgsControlAeri(BaseModel):
    """Argumentos tipados para controlar Aeri (remote.rs / MPRIS)."""

    model_config = ConfigDict(extra="forbid")
    comando: Literal[
        "toggle", "next", "prev", "set_volume", "volume_up",
        "volume_down", "like", "dislike", "shuffle", "repeat",
        "seek", "jump", "remove", "move", "get_playlists",
        "add_to_playlist", "enqueue", "snapshot",
    ]
    valor: Optional[Union[int, float]] = None
    video_id: Optional[str] = None
    playlist_id: Optional[str] = None
    destino_index: Optional[int] = None
    next_en_cola: bool = False
    mode: Optional[Literal["off", "all", "one"]] = None

    @field_validator("valor", mode="before")
    @classmethod
    def _rechazar_bool_valor(cls, v: Any) -> Any:
        if isinstance(v, bool):
            raise ValueError("valor no puede ser booleano.")
        return v

    @field_validator("valor", mode="after")
    @classmethod
    def _validar_valor_finito(cls, v: Optional[Union[int, float]]) -> Optional[Union[int, float]]:
        if v is not None and not math.isfinite(float(v)):
            raise ValueError("valor debe ser un número finito.")
        return v


class ArgsActivarEscena(BaseModel):
    """Argumentos tipados para activar una escena determinista."""

    model_config = ConfigDict(extra="forbid")
    escena: Literal["modo estudio", "modo juego", "modo trabajo", "modo descanso"]
    cerrar_distracciones: bool = False


class ArgsDeshacerEscena(BaseModel):
    """Argumentos tipados para deshacer una escena previa vía GestorRecibos."""

    model_config = ConfigDict(extra="forbid")
    recibo_id: Optional[str] = None


class ArgsObtenerPerfilMusical(BaseModel):
    """Argumentos tipados para consultar el perfil musical vivo (solo lectura)."""

    model_config = ConfigDict(extra="forbid")
    limite_recientes: int = Field(default=10, ge=1, le=30)
    limite_rescate: int = Field(default=8, ge=1, le=20)

    @field_validator("limite_recientes", "limite_rescate", mode="before")
    @classmethod
    def _rechazar_bool_limites(cls, v: Any) -> Any:
        if isinstance(v, bool):
            raise ValueError("El límite no puede ser booleano.")
        return v


async def _obtener_perfil_musical_async(**kwargs: Any) -> Resultado:
    """Wrapper asíncrono para no bloquear el event loop durante lectura de caché/Last.fm."""
    return await asyncio.to_thread(_memoria_musica_svc.obtener_perfil_musical, **kwargs)


def registrar_tools_u54(catalogo: CatalogoTools) -> CatalogoTools:
    """Registra en CatalogoTools las herramientas tipadas de Aeri y Escenas (U-5.4)."""
    catalogo.registrar(
        EspecificacionTool(
            nombre="reproducir_musica_aeri",
            descripcion="Busca y reproduce o encola música en Aeri (ytm-rs) sin abrir navegador: tema puntual (cancion), artista en general (prioriza playlist oficial 'Presenting <Artista>', Top songs o radio del artista), género o ánimo (prioriza playlist/radio oficial) o playlist explícita.",
            parametros_schema={
                "type": "object",
                "properties": {
                    "consulta": {
                        "type": "string",
                        "description": "Título puntual de canción, nombre del artista, género/ánimo (ej. 'rock', 'lofi', 'para estudiar') o nombre de playlist.",
                    },
                    "tipo": {
                        "type": "string",
                        "enum": ["cancion", "artista", "genero", "animo", "playlist"],
                        "description": "Intención musical: 'cancion' para un tema puntual, 'artista' para un artista en general (prioriza playlist oficial 'Presenting <Artista>' / Top songs / radio del artista), 'genero' o 'animo' para priorizar playlist o radio oficial del género/mood, y 'playlist' para una lista explícita.",
                    },
                    "encolar": {"type": "boolean", "description": "Si True, agrega a la cola en lugar de reemplazar."},
                    "siguiente": {"type": "boolean", "description": "Si True, encola como siguiente tema."},
                    "url": {"type": "string", "description": "Deep-link HTTPS opcional de YouTube / YouTube Music."},
                },
            },
            nivel_permiso=NivelPermiso.REVERSIBLE,
            ejecutor=_musica_aeri_svc.reproducir_musica_aeri,
            modelo_args=ArgsReproducirMusicaAeri,
        )
    )
    catalogo.registrar(
        EspecificacionTool(
            nombre="control_aeri",
            descripcion="Controla Aeri (ytm-rs) por WebSocket local o MPRIS: toggle, next, prev, volumen, like, shuffle, repeat, cola y playlists.",
            parametros_schema={
                "type": "object",
                "properties": {
                    "comando": {
                        "type": "string",
                        "enum": [
                            "toggle", "next", "prev", "set_volume", "volume_up",
                            "volume_down", "like", "dislike", "shuffle", "repeat",
                            "seek", "jump", "remove", "move", "get_playlists",
                            "add_to_playlist", "enqueue", "snapshot",
                        ],
                    },
                    "valor": {"type": "number", "description": "Valor numérico opcional (volumen, posición o índice)."},
                    "video_id": {"type": "string", "description": "ID de video para enqueue o add_to_playlist."},
                    "playlist_id": {"type": "string", "description": "ID de playlist para add_to_playlist."},
                    "destino_index": {"type": "integer", "description": "Índice destino para move."},
                    "next_en_cola": {"type": "boolean", "description": "Para enqueue, insertar a continuación."},
                    "mode": {
                        "type": "string",
                        "enum": ["off", "all", "one"],
                        "description": "Modo de repetición para repeat.",
                    },
                },
                "required": ["comando"],
            },
            nivel_permiso=NivelPermiso.REVERSIBLE,
            ejecutor=_musica_aeri_svc.ejecutar_comando_aeri,
            modelo_args=ArgsControlAeri,
        )
    )
    catalogo.registrar(
        EspecificacionTool(
            nombre="obtener_perfil_musical",
            descripcion=(
                "Solo lectura. Úsala ante peticiones musicales abiertas ('pon música para estudiar', "
                "'pon la canción que tú quieras', 'sorpréndeme con música'): "
                "devuelve pulso reciente, artistas/temas de rescate histórico y últimos reproducidos "
                "para evitar repetir, permitiendo elegir una opción viva y explicar brevemente por qué."
            ),
            parametros_schema={
                "type": "object",
                "properties": {
                    "limite_recientes": {
                        "type": "integer",
                        "description": "Cantidad máxima de temas recientes para evitar repetir (1 a 30).",
                    },
                    "limite_rescate": {
                        "type": "integer",
                        "description": "Cantidad máxima de artistas o temas de rescate histórico (1 a 20).",
                    },
                },
            },
            nivel_permiso=NivelPermiso.LECTURA,
            ejecutor=_obtener_perfil_musical_async,
            modelo_args=ArgsObtenerPerfilMusical,
        )
    )
    catalogo.registrar(
        EspecificacionTool(
            nombre="activar_escena",
            descripcion="Activa una escena determinista (modo estudio, modo juego, modo trabajo, modo descanso) coordinando perfil, ventanas, audio y Aeri.",
            parametros_schema={
                "type": "object",
                "properties": {
                    "escena": {
                        "type": "string",
                        "enum": ["modo estudio", "modo juego", "modo trabajo", "modo descanso"],
                    },
                    "cerrar_distracciones": {
                        "type": "boolean",
                        "description": "Si True, cierra aplicaciones distractoras (requiere confirmación F-01).",
                    },
                },
                "required": ["escena"],
            },
            nivel_permiso=NivelPermiso.REVERSIBLE,
            ejecutor=_escenas_svc.activar_escena,
            modelo_args=ArgsActivarEscena,
            requiere_confirmacion_dinamica=_escenas_svc.verificar_confirmacion_escena,
            acepta_confirmacion_interna=True,
        )
    )
    catalogo.registrar(
        EspecificacionTool(
            nombre="deshacer_escena",
            descripcion="Revierte la última escena activada restaurando perfil, escritorio y reproducción de Aeri.",
            parametros_schema={
                "type": "object",
                "properties": {
                    "recibo_id": {"type": "string", "description": "ID opcional del recibo de escena a revertir."},
                },
            },
            nivel_permiso=NivelPermiso.REVERSIBLE,
            ejecutor=_escenas_svc.deshacer_escena,
            modelo_args=ArgsDeshacerEscena,
        )
    )
    return catalogo


class ArgsCopiarPortapapeles(BaseModel):
    model_config = ConfigDict(extra="forbid")
    texto: str
    primaria: bool = False


class ArgsListarSalidasAudio(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ArgsCambiarSalidaAudio(BaseModel):
    model_config = ConfigDict(extra="forbid")
    destino: str


class ArgsControlarMicrofono(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accion: Literal["mutear", "desmutear", "estado"] = "estado"


def registrar_tools_u62(catalogo: CatalogoTools) -> CatalogoTools:
    """Registra las herramientas de portapapeles completo y audio PipeWire (Stage 6 — U-6.2)."""
    catalogo.registrar(
        EspecificacionTool(
            nombre="copiar_al_portapapeles",
            descripcion="Copia texto UTF-8 al portapapeles o a la selección primaria usando wl-copy.",
            parametros_schema={
                "type": "object",
                "properties": {
                    "texto": {"type": "string", "description": "Texto a copiar (máx. 8000 caracteres)."},
                    "primaria": {
                        "type": "boolean",
                        "description": "Si True, copia a la selección primaria de Wayland en vez del portapapeles.",
                    },
                },
                "required": ["texto"],
            },
            nivel_permiso=NivelPermiso.REVERSIBLE,
            ejecutor=_ctx_escritorio_svc.copiar_al_portapapeles,
            modelo_args=ArgsCopiarPortapapeles,
        )
    )
    catalogo.registrar(
        EspecificacionTool(
            nombre="listar_salidas_audio",
            descripcion="Lista las salidas de audio disponibles (PipeWire/PulseAudio) indicando cuál está activa.",
            parametros_schema={"type": "object", "properties": {}},
            nivel_permiso=NivelPermiso.LECTURA,
            ejecutor=_audio_svc.listar_salidas_audio,
            modelo_args=ArgsListarSalidasAudio,
        )
    )
    catalogo.registrar(
        EspecificacionTool(
            nombre="cambiar_salida_audio",
            descripcion="Cambia la salida de audio predeterminada (por ejemplo: audífonos, parlantes, HDMI o nombre exacto) verificando el resultado.",
            parametros_schema={
                "type": "object",
                "properties": {
                    "destino": {
                        "type": "string",
                        "description": "Salida deseada (audífonos, parlantes, hdmi, o nombre/descripción).",
                    },
                },
                "required": ["destino"],
            },
            nivel_permiso=NivelPermiso.REVERSIBLE,
            ejecutor=_audio_svc.cambiar_salida_audio,
            modelo_args=ArgsCambiarSalidaAudio,
        )
    )
    catalogo.registrar(
        EspecificacionTool(
            nombre="controlar_microfono",
            descripcion="Consulta el estado del micrófono predeterminado o lo mutea/desmutea vía wpctl verificando el resultado.",
            parametros_schema={
                "type": "object",
                "properties": {
                    "accion": {
                        "type": "string",
                        "enum": ["mutear", "desmutear", "estado"],
                        "description": "Acción sobre el micrófono predeterminado.",
                    },
                },
            },
            nivel_permiso=NivelPermiso.REVERSIBLE,
            ejecutor=_audio_svc.controlar_microfono,
            modelo_args=ArgsControlarMicrofono,
        )
    )
    return catalogo
