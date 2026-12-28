"""Catálogo formal de herramientas, niveles de permiso y ejecución segura (U-5.2)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import inspect
from typing import Any, Callable, Optional, Sequence

from pydantic import BaseModel, ValidationError

try:
    from resultado import EstadoResultado, Resultado, normalizar_resultado
    from services.llm import LLMToolDefinition
    from tools.permisos_f01 import (
        mensaje_confirmacion_voz,
        solicitar_confirmacion_conversacional,
    )
except ModuleNotFoundError as error:
    if error.name not in ("resultado", "services", "tools"):
        raise
    from server.resultado import EstadoResultado, Resultado, normalizar_resultado
    from server.services.llm import LLMToolDefinition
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


def _es_perfil_juego_activo(resource_manager: Any) -> bool:
    """Evalúa de forma defensiva si ResourceManager indica perfil JUEGO o juego activo."""
    if resource_manager is None:
        return False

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
        if callable(es_juego_fn) and isinstance(perfil, str):
            try:
                if bool(es_juego_fn(perfil)):
                    return True
            except Exception:
                pass
        else:
            raw = getattr(perfil, "value", getattr(perfil, "name", perfil))
            norm = str(raw).strip().lower()
            if norm in _PERFILES_JUEGO_NORM or "juego" in norm or "gaming" in norm:
                return True

        detectar_fn = getattr(resource_manager, "detectar_juego_activo", None)
        if callable(detectar_fn):
            try:
                resultado_det = detectar_fn()
                juego_det = resultado_det[0] if isinstance(resultado_det, tuple) else resultado_det
                if juego_det:
                    return True
            except Exception:
                pass
        return False

    evaluar_fn = getattr(resource_manager, "evaluar_admision", None)
    if callable(evaluar_fn):
        try:
            decision = evaluar_fn()
            motivo = getattr(decision, "motivo", None)
            motivo_raw = getattr(motivo, "value", motivo)
            if str(motivo_raw).strip().upper() in ("PERFIL_JUEGO", "JUEGO_EN_EJECUCION"):
                return True
        except Exception:
            return False

    return False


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

        if verificar_juego and spec.bloqueada_en_juego and _es_perfil_juego_activo(resource_manager):
            return Resultado(
                ok=False,
                mensaje="Operación pospuesta: perfil de juego activo ('JUEGO').",
                evidencia={"bloqueada_por": "PERFIL_JUEGO", "tool": nombre},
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
