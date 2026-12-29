"""Adaptador para el proveedor de inferencia Google Gemini API (REST).

Implementa LLMProvider directamente sobre `httpx.AsyncClient` usando el
endpoint REST oficial `POST {base_url}/models/{model}:generateContent`, sin
dependencias del SDK de Groq ni lectura de credenciales al importar.
Soporta texto, visión nativa y base para tool calling estructurado con
perfiles explícitos `FAST`, `AGENT` y `VISION`.
"""

from __future__ import annotations

import base64
import copy
from enum import Enum
import itertools
import json
import math
import os
import re
import threading
from typing import Any, Mapping, Optional, Union
from urllib.parse import quote, quote_plus, urlparse

import httpx

from ..base import (
    LLMMessage,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMRole,
    LLMToolCall,
    LLMToolChoice,
    LLMToolChoiceMode,
    LLMToolDefinition,
    LLMUsage,
    RespuestaVisionTexto,
)
from ..exceptions import (
    LLMConfigurationError,
    LLMConnectionError,
    LLMError,
    LLMMalformedResponseError,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMToolCallRejectionError,
    LLMValidationError,
)

DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_GEMINI_MODEL_FAST = "gemini-3.5-flash-lite"
DEFAULT_GEMINI_MODEL_AGENT = "gemini-helium"
DEFAULT_GEMINI_MODEL_VISION = "gemini-3.5-flash-lite"
DEFAULT_GEMINI_MAX_OUTPUT_TOKENS = 350
DEFAULT_GEMINI_TIMEOUT = 25.0
GEMINI_MAX_OUTPUT_TOKENS_LIMIT = 65536
GEMINI_THINKING_LEVELS_VALIDOS = ("none", "minimal", "low", "medium", "high")

_PATRON_NOMBRE_MODELO = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_PATRON_CLAVE_AIZA = re.compile(r"AIza[0-9A-Za-z_\-]{10,}")
_PATRON_USERINFO_URL = re.compile(r"(?i)(https?://)[^/@\s]+@")
_PATRON_QUERY_KEY = re.compile(r"(?i)((?:[?&]|%3[fF]|%26)key(?:=|%3[dD]))[^\s&'\"}\],;]+")
_PATRON_CLAVE_CONTEXTO = re.compile(
    r"""(?i)(["']?(?:x-goog-api-key|api[_-]?key)["']?\s*[:=]\s*)(?:(["'])(?:\\.|(?!\2).)*\2|[^\s&'"}\],;]+)"""
)
_MAX_ERROR_MSG_LEN = 500
_FINISH_REASONS_VISION_BLOQUEADOS = frozenset({
    "SAFETY",
    "RECITATION",
    "PROHIBITED_CONTENT",
    "BLOCKLIST",
    "SPII",
    "MALFORMED_FUNCTION_CALL",
})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

EXTENSIONES_VISION_PERMITIDAS: dict[str, str] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
}

PROMPT_VISION_INSTRUCCION = (
    "Respondé SIEMPRE en español, en una o dos frases breves, "
    "en texto plano sin markdown (sin asteriscos ni negritas) "
    "porque tu respuesta se va a leer en voz alta. Pregunta: "
)


class GeminiPerfil(str, Enum):
    """Perfiles de selección de modelo para GeminiProvider."""

    FAST = "fast"
    AGENT = "agent"
    VISION = "vision"


def _extraer_usage_metadata(data: Mapping[str, Any]) -> Optional[LLMUsage]:
    """Extrae contadores de tokens desde usageMetadata de Gemini API."""
    usage_meta = data.get("usageMetadata")
    if not isinstance(usage_meta, Mapping):
        return None

    def _leer_tok(clave: str) -> Optional[int]:
        val = usage_meta.get(clave)
        return val if type(val) is int and val >= 0 else None

    p_tok = _leer_tok("promptTokenCount")
    o_tok = _leer_tok("candidatesTokenCount")
    c_tok = _leer_tok("cachedContentTokenCount")
    th_tok = _leer_tok("thoughtsTokenCount")
    t_tok = _leer_tok("totalTokenCount")
    if any(v is not None for v in (p_tok, o_tok, c_tok, th_tok, t_tok)):
        return LLMUsage(
            prompt_tokens=p_tok,
            output_tokens=o_tok,
            cached_tokens=c_tok,
            thought_tokens=th_tok,
            total_tokens=t_tok,
        )
    return None


def _limpiar_texto_para_voz(texto: str) -> str:
    """Limpia markdown de una respuesta antes de hablarla."""
    if not texto:
        return ""

    lineas = texto.split("\n")
    lineas_limpias = []

    for linea in lineas:
        if "|" in linea and re.match(r"^\s*\|?[\s:|-]+\|?\s*$", linea):
            continue

        if linea.count("|") >= 2:
            celdas = [c.strip() for c in linea.split("|") if c.strip()]
            if celdas:
                linea = ", ".join(celdas) + "."

        lineas_limpias.append(linea)

    texto = "\n".join(lineas_limpias)
    texto = re.sub(r"^#{1,6}\s*", "", texto, flags=re.MULTILINE)
    texto = re.sub(r"\*\*(.+?)\*\*", r"\1", texto)
    texto = re.sub(r"\*(.+?)\*", r"\1", texto)
    texto = re.sub(r"__(.+?)__", r"\1", texto)
    texto = re.sub(r"^\s*[-*]\s+", "", texto, flags=re.MULTILINE)
    texto = re.sub(r"\n{2,}", ". ", texto)
    texto = re.sub(r"\n", " ", texto)
    texto = re.sub(r"\s{2,}", " ", texto)

    return texto.strip()


def _limpiar_respuesta_vision(texto: str) -> str:
    """Limpia bloques de razonamiento (<think>...</think>) y formato de visión."""
    if not texto:
        return ""

    texto = re.sub(r"<think>.*?</think>", "", texto, flags=re.DOTALL | re.IGNORECASE)

    if re.search(r"<think>", texto, flags=re.IGNORECASE):
        return ""

    return _limpiar_texto_para_voz(texto)


def _sanitizar_texto(texto: str, api_key: Optional[str] = None) -> str:
    """Oculta cualquier API key o credencial potencial en mensajes de error o logs."""
    if not isinstance(texto, str):
        texto = str(texto)
    sanitizado = texto
    if isinstance(api_key, str) and len(api_key) >= 4:
        variantes = {
            api_key,
            quote(api_key, safe=""),
            quote_plus(api_key),
            json.dumps(api_key)[1:-1],
        }
        for variante in sorted(variantes, key=len, reverse=True):
            if variante:
                sanitizado = sanitizado.replace(variante, "[REDACTED]")
    sanitizado = _PATRON_USERINFO_URL.sub(r"\1[REDACTED]@", sanitizado)
    sanitizado = _PATRON_QUERY_KEY.sub(r"\1[REDACTED]", sanitizado)
    sanitizado = _PATRON_CLAVE_AIZA.sub("[REDACTED]", sanitizado)
    sanitizado = _PATRON_CLAVE_CONTEXTO.sub(
        lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]{m.group(2)}" if m.group(2) else f"{m.group(1)}[REDACTED]",
        sanitizado,
    )
    return sanitizado


def _validar_nombre_modelo(model: Any, *, como_config: bool = False) -> str:
    """Valida estrictamente el identificador de modelo Gemini sin prefijo 'models/'."""
    error_cls = LLMConfigurationError if como_config else LLMValidationError
    if not isinstance(model, str) or not model.strip():
        raise error_cls(
            "El nombre de modelo Gemini debe ser una cadena no vacía.",
            provider="gemini",
        )
    if model != model.strip():
        raise error_cls(
            f"El nombre de modelo Gemini ('{_sanitizar_texto(model)}') no debe contener espacios al inicio o al final.",
            provider="gemini",
        )
    limpio = model[len("models/"):] if model.startswith("models/") else model
    if not limpio or ".." in limpio or not _PATRON_NOMBRE_MODELO.fullmatch(limpio):
        raise error_cls(
            f"El nombre de modelo Gemini '{_sanitizar_texto(model)}' no es válido.",
            provider="gemini",
        )
    return limpio


def _validar_base_url(base_url: Any) -> str:
    """Valida que la URL base de Gemini use HTTPS (o HTTP solo en loopback) sin query, fragment, params ni credenciales."""
    if not isinstance(base_url, str) or not base_url.strip():
        raise LLMConfigurationError(
            "base_url de Gemini debe ser una cadena no vacía.",
            provider="gemini",
        )
    limpia = base_url.strip()
    if (
        "?" in limpia
        or "#" in limpia
        or "\\" in limpia
        or any(ord(c) <= 32 or ord(c) == 127 for c in limpia)
    ):
        raise LLMConfigurationError(
            f"base_url inválida para Gemini: '{_sanitizar_texto(limpia)}'. "
            "No se permiten query, fragment, barras invertidas ni caracteres de control/espacio.",
            provider="gemini",
        )
    parsed = urlparse(limpia)
    es_loopback = parsed.hostname in _LOOPBACK_HOSTS
    esquema_valido = parsed.scheme == "https" or (parsed.scheme == "http" and es_loopback)
    if (
        not esquema_valido
        or not parsed.hostname
        or parsed.params != ""
        or parsed.query != ""
        or parsed.fragment != ""
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise LLMConfigurationError(
            f"base_url inválida para Gemini: '{_sanitizar_texto(limpia)}'. "
            "Debe usar https (o http solo en loopback) con host válido y sin params, query, fragment ni credenciales.",
            provider="gemini",
        )
    return limpia.rstrip("/")


def _validar_max_output_tokens(valor: Any) -> int:
    """Valida que max_output_tokens sea un entero entre 1 y 65536."""
    if isinstance(valor, bool):
        raise LLMConfigurationError(
            f"GEMINI_MAX_OUTPUT_TOKENS no puede ser booleano: {valor!r}.",
            provider="gemini",
        )
    if isinstance(valor, str):
        texto = valor.strip()
        if not texto:
            raise LLMConfigurationError(
                "GEMINI_MAX_OUTPUT_TOKENS no puede estar vacío.",
                provider="gemini",
            )
        try:
            valor = int(texto)
        except ValueError as exc:
            raise LLMConfigurationError(
                f"GEMINI_MAX_OUTPUT_TOKENS inválido: {valor!r}.",
                provider="gemini",
            ) from exc
    if not isinstance(valor, int) or valor <= 0 or valor > GEMINI_MAX_OUTPUT_TOKENS_LIMIT:
        raise LLMConfigurationError(
            f"max_output_tokens para Gemini debe ser un entero entre 1 y {GEMINI_MAX_OUTPUT_TOKENS_LIMIT}, "
            f"recibido: {valor!r}.",
            provider="gemini",
        )
    return valor


def _validar_timeout(valor: Any) -> float:
    """Valida que timeout sea un número finito positivo."""
    if isinstance(valor, bool):
        raise LLMConfigurationError(
            f"GEMINI_TIMEOUT no puede ser booleano: {valor!r}.",
            provider="gemini",
        )
    if isinstance(valor, str):
        texto = valor.strip()
        if not texto:
            raise LLMConfigurationError(
                "GEMINI_TIMEOUT no puede estar vacío.",
                provider="gemini",
            )
        try:
            valor = float(texto)
        except ValueError as exc:
            raise LLMConfigurationError(
                f"GEMINI_TIMEOUT inválido: {valor!r}.",
                provider="gemini",
            ) from exc
    if (
        not isinstance(valor, (int, float))
        or (isinstance(valor, float) and not math.isfinite(valor))
        or valor <= 0
    ):
        raise LLMConfigurationError(
            f"timeout para Gemini debe ser un número finito positivo, recibido: {valor!r}.",
            provider="gemini",
        )
    return float(valor)


def _validar_thinking_level(valor: Any) -> str:
    """Valida que thinking_level pertenezca a los niveles soportados por Gemini."""
    if not isinstance(valor, str) or not valor.strip():
        raise LLMConfigurationError(
            f"thinking_level para Gemini inválido: {valor!r}. "
            f"Valores válidos: {GEMINI_THINKING_LEVELS_VALIDOS}.",
            provider="gemini",
        )
    normalizado = valor.strip().lower()
    if normalizado not in GEMINI_THINKING_LEVELS_VALIDOS:
        raise LLMConfigurationError(
            f"thinking_level '{valor}' no soportado por Gemini. "
            f"Valores válidos: {GEMINI_THINKING_LEVELS_VALIDOS}.",
            provider="gemini",
        )
    return normalizado


def _normalizar_perfil(
    perfil: Union[GeminiPerfil, str],
    *,
    permitir_vision: bool = False,
    como_config: bool = True,
) -> GeminiPerfil:
    """Normaliza y valida un perfil Gemini."""
    error_cls = LLMConfigurationError if como_config else LLMValidationError
    if isinstance(perfil, GeminiPerfil):
        norm = perfil
    elif isinstance(perfil, str) and perfil.strip():
        try:
            norm = GeminiPerfil(perfil.strip().lower())
        except ValueError as exc:
            raise error_cls(
                f"Perfil Gemini '{perfil}' no reconocido. Valores válidos: 'fast', 'agent', 'vision'.",
                provider="gemini",
            ) from exc
    else:
        raise error_cls(
            f"Perfil Gemini inválido: {perfil!r}.",
            provider="gemini",
        )

    if not permitir_vision and norm == GeminiPerfil.VISION:
        raise error_cls(
            "El perfil 'vision' no es válido como perfil conversacional por defecto en GeminiProvider.",
            provider="gemini",
        )
    return norm


def _sanitizar_schema_gemini(schema: Any) -> Any:
    """Sanitiza recursivamente un JSON Schema al subconjunto aceptado por Gemini REST."""
    if isinstance(schema, list):
        return [_sanitizar_schema_gemini(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    claves_omitidas = {
        "$schema",
        "$id",
        "additionalProperties",
        "default",
        "title",
        "examples",
    }
    resultado: dict[str, Any] = {}
    for clave, valor in schema.items():
        if clave in claves_omitidas:
            continue
        if clave == "type":
            if isinstance(valor, list):
                tiene_null = any(isinstance(t, str) and t.strip().lower() == "null" for t in valor)
                tipos_sin_null = [
                    t.strip().lower()
                    for t in valor
                    if isinstance(t, str) and t.strip().lower() != "null"
                ]
                if tiene_null:
                    resultado["nullable"] = True
                if len(tipos_sin_null) == 1:
                    resultado["type"] = tipos_sin_null[0]
                elif len(tipos_sin_null) > 1:
                    resultado["anyOf"] = [{"type": t} for t in tipos_sin_null]
            elif isinstance(valor, str):
                tipo_norm = valor.strip().lower()
                if tipo_norm == "null":
                    resultado["nullable"] = True
                else:
                    resultado["type"] = tipo_norm
            else:
                resultado["type"] = valor
        elif clave == "properties" and isinstance(valor, dict):
            resultado["properties"] = {
                prop_name: _sanitizar_schema_gemini(prop_schema)
                for prop_name, prop_schema in valor.items()
            }
        elif clave == "items":
            resultado["items"] = _sanitizar_schema_gemini(valor)
        elif clave in ("anyOf", "oneOf", "allOf") and isinstance(valor, list):
            resultado[clave] = [_sanitizar_schema_gemini(item) for item in valor]
        else:
            resultado[clave] = _sanitizar_schema_gemini(valor)
    return resultado


def _extraer_detalle_error_http(response: httpx.Response, api_key: Optional[str]) -> tuple[str, str, list[str]]:
    """Extrae (mensaje, status_str, razones) sanitizados desde un cuerpo de error HTTP Gemini."""
    raw_text = ""
    try:
        raw_text = response.text or ""
    except Exception:
        raw_text = ""

    err_msg = raw_text.strip()
    err_status = ""
    razones: list[str] = []

    try:
        body = response.json()
    except Exception:
        body = None

    if isinstance(body, dict):
        error_obj = body.get("error")
        if isinstance(error_obj, dict):
            msg = error_obj.get("message")
            if isinstance(msg, str) and msg.strip():
                err_msg = msg.strip()
            status_val = error_obj.get("status")
            if isinstance(status_val, str) and status_val.strip():
                err_status = status_val.strip()
            details = error_obj.get("details")
            if isinstance(details, list):
                for item in details:
                    if isinstance(item, dict):
                        reason = item.get("reason")
                        if isinstance(reason, str) and reason.strip():
                            razones.append(reason.strip())

    err_msg = _sanitizar_texto(err_msg, api_key)
    if len(err_msg) > _MAX_ERROR_MSG_LEN:
        err_msg = err_msg[:_MAX_ERROR_MSG_LEN] + "..."
    err_status = _sanitizar_texto(err_status, api_key)
    razones = [_sanitizar_texto(r, api_key) for r in razones]
    return err_msg, err_status, razones


def _mapear_error_respuesta_http(response: httpx.Response, api_key: Optional[str]) -> LLMError:
    """Mapea un status HTTP >= 400 de Gemini a la excepción canónica LLMError."""
    status = response.status_code
    err_msg, err_status, razones = _extraer_detalle_error_http(response, api_key)
    detalle = _sanitizar_texto(err_msg or f"HTTP {status}", api_key)

    if status in (401, 403):
        return LLMConfigurationError(
            f"Error de autenticación/autorización con Gemini (HTTP {status}): {detalle}",
            provider="gemini",
        )

    if status == 400:
        combinado = " ".join([err_msg, err_status, *razones])
        combinado_lower = combinado.lower()
        if "api_key_invalid" in combinado_lower or "api key not valid" in combinado_lower:
            return LLMConfigurationError(
                f"API key inválida para Gemini (HTTP 400): {detalle}",
                provider="gemini",
            )
        indicadores_tool = (
            "malformed_function_call",
            "function_call",
            "function calling",
            "function_declaration",
            "function declaration",
            "functioncalling",
            "tool_config",
            "tool_choice",
            "tool choice",
            "tool_use_failed",
            "allowedfunctionnames",
        )
        if any(ind in combinado_lower for ind in indicadores_tool):
            return LLMToolCallRejectionError(
                f"Gemini rechazó la configuración o llamada de herramientas (HTTP 400): {detalle}",
                provider="gemini",
            )
        return LLMProviderError(
            f"Solicitud rechazada por Gemini (HTTP 400): {detalle}",
            provider="gemini",
        )

    if status == 429:
        return LLMRateLimitError(
            f"Límite de cuota/velocidad alcanzado en Gemini (HTTP 429): {detalle}",
            provider="gemini",
        )

    if status in (408, 504):
        return LLMTimeoutError(
            f"Tiempo de espera agotado en Gemini (HTTP {status}): {detalle}",
            provider="gemini",
        )

    return LLMProviderError(
        f"Error HTTP {status} de Gemini: {detalle}",
        provider="gemini",
    )


def _mapear_error_transporte(exc: Exception, api_key: Optional[str]) -> LLMError:
    """Mapea excepciones de httpx/transporte a excepciones canónicas del dominio LLM."""
    if isinstance(exc, LLMError):
        return exc
    detalle = _sanitizar_texto(str(exc), api_key)
    if isinstance(exc, httpx.TimeoutException):
        return LLMTimeoutError(f"Tiempo de espera agotado al contactar Gemini: {detalle}", provider="gemini")
    if isinstance(exc, (httpx.ConnectError, httpx.NetworkError, httpx.RemoteProtocolError)):
        return LLMConnectionError(f"Error de conexión con Gemini: {detalle}", provider="gemini")
    if isinstance(exc, httpx.HTTPError):
        return LLMProviderError(f"Error de transporte HTTP con Gemini: {detalle}", provider="gemini")
    return LLMProviderError(f"Error inesperado del proveedor Gemini: {detalle}", provider="gemini")


class GeminiProvider(LLMProvider):
    """Adaptador que implementa LLMProvider comunicándose con la API REST de Gemini."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        default_model: Optional[str] = None,
        model_fast: Optional[str] = None,
        model_agent: Optional[str] = None,
        default_vision_model: Optional[str] = None,
        perfil: Union[GeminiPerfil, str] = GeminiPerfil.FAST,
        max_output_tokens: Optional[int] = None,
        thinking_level: Optional[str] = None,
        timeout: Optional[float] = None,
        base_url: Optional[str] = None,
        usar_entorno: bool = True,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._api_key = api_key
        self._usar_entorno = usar_entorno
        self._external_client = http_client
        self._owned_client: Optional[httpx.AsyncClient] = None
        self._call_seq = itertools.count(1)
        self._call_seq_lock = threading.Lock()

        perfil_norm = _normalizar_perfil(perfil, permitir_vision=False, como_config=True)
        self._perfil = perfil_norm

        if model_fast is not None:
            self._model_fast = _validar_nombre_modelo(model_fast, como_config=True)
        elif usar_entorno and os.getenv("GEMINI_MODEL_FAST"):
            self._model_fast = _validar_nombre_modelo(os.getenv("GEMINI_MODEL_FAST"), como_config=True)
        else:
            self._model_fast = DEFAULT_GEMINI_MODEL_FAST

        if model_agent is not None:
            self._model_agent = _validar_nombre_modelo(model_agent, como_config=True)
        elif usar_entorno and os.getenv("GEMINI_MODEL_AGENT"):
            self._model_agent = _validar_nombre_modelo(os.getenv("GEMINI_MODEL_AGENT"), como_config=True)
        else:
            self._model_agent = DEFAULT_GEMINI_MODEL_AGENT

        if default_vision_model is not None:
            self._default_vision_model = _validar_nombre_modelo(default_vision_model, como_config=True)
        elif usar_entorno and os.getenv("GEMINI_MODEL_VISION"):
            self._default_vision_model = _validar_nombre_modelo(os.getenv("GEMINI_MODEL_VISION"), como_config=True)
        else:
            self._default_vision_model = DEFAULT_GEMINI_MODEL_VISION

        if default_model is not None:
            self._default_model = _validar_nombre_modelo(default_model, como_config=True)
        elif perfil_norm == GeminiPerfil.AGENT:
            self._default_model = self._model_agent
        else:
            self._default_model = self._model_fast

        if max_output_tokens is not None:
            self._max_output_tokens = _validar_max_output_tokens(max_output_tokens)
        elif usar_entorno and os.getenv("GEMINI_MAX_OUTPUT_TOKENS") is not None:
            env_max = os.getenv("GEMINI_MAX_OUTPUT_TOKENS", "")
            self._max_output_tokens = (
                _validar_max_output_tokens(env_max) if env_max.strip() else DEFAULT_GEMINI_MAX_OUTPUT_TOKENS
            )
        else:
            self._max_output_tokens = DEFAULT_GEMINI_MAX_OUTPUT_TOKENS

        if thinking_level is not None:
            self._thinking_level: Optional[str] = _validar_thinking_level(thinking_level)
        elif usar_entorno:
            env_think = os.getenv("GEMINI_THINKING_LEVEL")
            if env_think is not None and env_think.strip():
                self._thinking_level = _validar_thinking_level(env_think)
            else:
                self._thinking_level = None
        else:
            self._thinking_level = None

        if timeout is not None:
            self._timeout = _validar_timeout(timeout)
        elif usar_entorno and os.getenv("GEMINI_TIMEOUT") is not None:
            env_timeout = os.getenv("GEMINI_TIMEOUT", "")
            self._timeout = _validar_timeout(env_timeout) if env_timeout.strip() else DEFAULT_GEMINI_TIMEOUT
        else:
            self._timeout = DEFAULT_GEMINI_TIMEOUT

        if base_url is not None:
            self._base_url = _validar_base_url(base_url)
        elif usar_entorno and os.getenv("GEMINI_BASE_URL"):
            self._base_url = _validar_base_url(os.getenv("GEMINI_BASE_URL"))
        else:
            self._base_url = DEFAULT_GEMINI_BASE_URL

    def __repr__(self) -> str:
        return (
            f"GeminiProvider(perfil={self._perfil.value!r}, "
            f"default_model={self._default_model!r}, "
            f"model_fast={self._model_fast!r}, "
            f"model_agent={self._model_agent!r}, "
            f"default_vision_model={self._default_vision_model!r}, "
            f"base_url={self._base_url!r})"
        )

    @property
    def nombre(self) -> str:
        return "gemini"

    @property
    def default_model(self) -> str:
        return self._default_model

    @property
    def model_fast(self) -> str:
        return self._model_fast

    @property
    def model_agent(self) -> str:
        return self._model_agent

    @property
    def default_vision_model(self) -> str:
        return self._default_vision_model

    @property
    def perfil(self) -> GeminiPerfil:
        return self._perfil

    @property
    def max_output_tokens(self) -> int:
        return self._max_output_tokens

    @property
    def thinking_level(self) -> Optional[str]:
        return self._thinking_level

    @property
    def timeout(self) -> float:
        return self._timeout

    @property
    def base_url(self) -> str:
        return self._base_url

    def _resolver_api_key(self) -> str:
        """Resuelve la clave de Gemini de forma diferida al ejecutar una llamada."""
        if self._api_key is not None:
            if not isinstance(self._api_key, str):
                raise LLMConfigurationError(
                    "api_key para GeminiProvider debe ser una cadena (str) o None.",
                    provider="gemini",
                )
            clave = self._api_key.strip()
        elif self._usar_entorno:
            clave = os.getenv("GEMINI_API_KEY", "").strip()
        else:
            clave = ""

        if not clave:
            raise LLMConfigurationError(
                "GEMINI_API_KEY no está configurada ni provista para GeminiProvider.",
                provider="gemini",
            )
        return clave

    def _generar_call_id(self, ids_usados: set[str]) -> str:
        """Genera un identificador sintético único monotónico para un functionCall sin id."""
        with self._call_seq_lock:
            while True:
                candidato = f"gemini_call_{next(self._call_seq)}"
                if candidato not in ids_usados:
                    ids_usados.add(candidato)
                    return candidato

    def _get_client(self) -> httpx.AsyncClient:
        """Obtiene el cliente inyectado o inicializa de forma perezosa uno propio."""
        if self._external_client is not None:
            return self._external_client
        if self._owned_client is None or self._owned_client.is_closed:
            self._owned_client = httpx.AsyncClient(timeout=self._timeout)
        return self._owned_client

    async def aclose(self) -> None:
        """Cierra únicamente el cliente HTTP propio (nunca uno inyectado externamente)."""
        if self._owned_client is not None and not self._owned_client.is_closed:
            await self._owned_client.aclose()
        self._owned_client = None

    def resolver_modelo(
        self,
        *,
        model: Optional[str] = None,
        perfil: Optional[Union[GeminiPerfil, str]] = None,
    ) -> str:
        """Resuelve el modelo efectivo validado según override explícito o perfil."""
        if model is not None:
            return _validar_nombre_modelo(model, como_config=False)
        if perfil is not None:
            perfil_norm = _normalizar_perfil(perfil, permitir_vision=True, como_config=False)
            if perfil_norm == GeminiPerfil.AGENT:
                return self._model_agent
            if perfil_norm == GeminiPerfil.VISION:
                return self._default_vision_model
            return self._model_fast
        return self._default_model

    async def generar_con_perfil(
        self,
        solicitud: LLMRequest,
        perfil: Union[GeminiPerfil, str],
    ) -> LLMResponse:
        """Ejecuta una solicitud seleccionando el modelo del perfil indicado sin mutarla."""
        if not isinstance(solicitud, LLMRequest):
            raise LLMValidationError(
                f"solicitud debe ser una instancia de LLMRequest, recibido: {type(solicitud).__name__}.",
                provider="gemini",
            )
        modelo_perfil = self.resolver_modelo(perfil=perfil)
        if solicitud.model is None:
            solicitud_efectiva = LLMRequest(
                mensajes=solicitud.mensajes,
                tools=solicitud.tools,
                tool_choice=solicitud.tool_choice,
                temperature=solicitud.temperature,
                max_tokens=solicitud.max_tokens,
                reasoning_effort=solicitud.reasoning_effort,
                timeout=solicitud.timeout,
                model=modelo_perfil,
                contexto_dinamico=solicitud.contexto_dinamico,
            )
        else:
            solicitud_efectiva = solicitud
        return await self.generar_respuesta(solicitud_efectiva)

    def _construir_payload(self, solicitud: LLMRequest) -> dict[str, Any]:
        """Convierte LLMRequest al payload REST `generateContent` de Gemini."""
        system_parts: list[dict[str, str]] = []
        bloques_dinamicos: list[str] = []
        contents: list[dict[str, Any]] = []
        mapa_ids: dict[str, str] = {}
        ids_nativos_fc: set[str] = set()

        if solicitud.contexto_dinamico is not None and solicitud.contexto_dinamico.strip():
            bloques_dinamicos.append(solicitud.contexto_dinamico.strip())

        ultimo_user_idx: Optional[int] = None
        for idx, msg in enumerate(solicitud.mensajes):
            rol_tmp = msg.rol.value if isinstance(msg.rol, LLMRole) else str(msg.rol)
            if rol_tmp == LLMRole.USER.value:
                ultimo_user_idx = idx
            elif rol_tmp == LLMRole.SYSTEM.value and msg.es_contexto_dinamico:
                if msg.contenido and msg.contenido.strip():
                    bloques_dinamicos.append(msg.contenido.strip())

        part_dinamico: Optional[dict[str, Any]] = None
        if bloques_dinamicos:
            part_dinamico = {"text": "[Contexto del turno]\n" + "\n\n".join(bloques_dinamicos)}

        def _agregar_turno(role: str, parts: list[dict[str, Any]]) -> None:
            if not parts:
                return
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].extend(parts)
            else:
                contents.append({"role": role, "parts": list(parts)})

        if part_dinamico is not None and ultimo_user_idx is None:
            _agregar_turno("user", [part_dinamico])

        for idx, msg in enumerate(solicitud.mensajes):
            rol = msg.rol.value if isinstance(msg.rol, LLMRole) else str(msg.rol)
            if rol == LLMRole.SYSTEM.value:
                if not msg.es_contexto_dinamico:
                    system_parts.append({"text": msg.contenido or ""})
            elif rol == LLMRole.USER.value:
                partes_user: list[dict[str, Any]] = []
                if part_dinamico is not None and idx == ultimo_user_idx:
                    partes_user.append(part_dinamico)
                partes_user.append({"text": msg.contenido or ""})
                _agregar_turno("user", partes_user)
            elif rol == LLMRole.ASSISTANT.value:
                for tc in msg.tool_calls:
                    mapa_ids[tc.id] = tc.nombre
                if msg.partes_raw is not None:
                    for p in msg.partes_raw:
                        if not isinstance(p, dict) or p.get("thought") is True:
                            continue
                        fc_raw = p.get("functionCall")
                        if isinstance(fc_raw, dict):
                            fc_name = fc_raw.get("name")
                            fc_id = fc_raw.get("id")
                            if (
                                isinstance(fc_name, str)
                                and fc_name.strip()
                                and isinstance(fc_id, str)
                                and fc_id.strip()
                            ):
                                mapa_ids[fc_id] = fc_name
                                ids_nativos_fc.add(fc_id)
                    _agregar_turno("model", copy.deepcopy(msg.partes_raw))
                else:
                    parts: list[dict[str, Any]] = []
                    if msg.contenido is not None and msg.contenido != "":
                        parts.append({"text": msg.contenido})
                    elif not msg.tool_calls and msg.contenido == "":
                        parts.append({"text": ""})
                    for tc in msg.tool_calls:
                        part_fc: dict[str, Any] = {
                            "functionCall": {
                                "name": tc.nombre,
                                "args": tc.argumentos,
                            }
                        }
                        if tc.thought_signature is not None:
                            part_fc["thoughtSignature"] = tc.thought_signature
                        parts.append(part_fc)
                    _agregar_turno("model", parts)
            elif rol == LLMRole.TOOL.value:
                fn_name = msg.nombre or (mapa_ids.get(msg.tool_call_id) if msg.tool_call_id else None)
                if not fn_name:
                    raise LLMValidationError(
                        f"No se pudo resolver el nombre de función para tool_call_id='{msg.tool_call_id}'.",
                        provider="gemini",
                    )
                contenido_raw = msg.contenido or ""
                try:
                    parsed = json.loads(contenido_raw)
                except Exception:
                    parsed = None
                resp_dict = parsed if isinstance(parsed, dict) else {"result": contenido_raw}
                fr: dict[str, Any] = {"name": fn_name, "response": resp_dict}
                if msg.tool_call_id and msg.tool_call_id in ids_nativos_fc:
                    fr["id"] = msg.tool_call_id
                _agregar_turno("user", [{"functionResponse": fr}])

        if not contents:
            raise LLMValidationError(
                "La solicitud a Gemini debe incluir al menos un mensaje conversacional (no solo SYSTEM).",
                provider="gemini",
            )

        payload: dict[str, Any] = {"contents": contents}

        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}

        hay_tools = bool(solicitud.tools)
        if hay_tools and solicitud.tools is not None:
            declaraciones: list[dict[str, Any]] = []
            for tool in solicitud.tools:
                decl: dict[str, Any] = {
                    "name": tool.nombre,
                    "description": tool.descripcion,
                }
                params_sanitizados = _sanitizar_schema_gemini(tool.parametros)
                if isinstance(params_sanitizados, dict) and params_sanitizados:
                    decl["parameters"] = params_sanitizados
                declaraciones.append(decl)
            payload["tools"] = [{"functionDeclarations": declaraciones}]

        if solicitud.tool_choice is not None:
            choice = (
                LLMToolChoice(modo=solicitud.tool_choice)
                if isinstance(solicitud.tool_choice, str)
                else solicitud.tool_choice
            )
            fc_config: Optional[dict[str, Any]] = None
            if choice.modo == LLMToolChoiceMode.AUTO and hay_tools:
                fc_config = {"mode": "AUTO"}
            elif choice.modo == LLMToolChoiceMode.NONE:
                fc_config = {"mode": "NONE"}
            elif choice.modo == LLMToolChoiceMode.REQUIRED and hay_tools:
                fc_config = {"mode": "ANY"}
            elif choice.modo == LLMToolChoiceMode.SPECIFIC and hay_tools:
                fc_config = {
                    "mode": "ANY",
                    "allowedFunctionNames": [choice.nombre_herramienta],
                }
            if fc_config is not None:
                payload["toolConfig"] = {"functionCallingConfig": fc_config}

        gen_config: dict[str, Any] = {
            "maxOutputTokens": solicitud.max_tokens if solicitud.max_tokens is not None else self._max_output_tokens,
        }
        if solicitud.temperature is not None:
            gen_config["temperature"] = solicitud.temperature

        if self._thinking_level is not None:
            if self._thinking_level != "none":
                gen_config["thinkingConfig"] = {"thinkingLevel": self._thinking_level.upper()}
        elif solicitud.reasoning_effort is not None:
            effort = solicitud.reasoning_effort.strip().lower()
            if effort in ("minimal", "low", "medium", "high"):
                gen_config["thinkingConfig"] = {"thinkingLevel": effort.upper()}

        payload["generationConfig"] = gen_config
        return payload

    def _procesar_respuesta(
        self,
        data: Any,
        target_model: str,
        api_key: Optional[str],
    ) -> LLMResponse:
        """Convierte el JSON REST de Gemini en un LLMResponse normalizado."""
        if not isinstance(data, dict):
            raise LLMMalformedResponseError(
                f"La respuesta de Gemini debe ser un objeto JSON (dict), recibido: {type(data).__name__}.",
                provider="gemini",
            )

        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            feedback = data.get("promptFeedback")
            if isinstance(feedback, dict):
                block_reason = feedback.get("blockReason")
                if block_reason:
                    raise LLMProviderError(
                        f"Solicitud bloqueada por Gemini (blockReason={_sanitizar_texto(str(block_reason), api_key)}).",
                        provider="gemini",
                    )
            raise LLMMalformedResponseError(
                "La respuesta de Gemini no contiene candidatos ('candidates') válidos.",
                provider="gemini",
            )

        candidate = candidates[0]
        if not isinstance(candidate, dict):
            raise LLMMalformedResponseError(
                f"El primer candidato de Gemini debe ser dict, recibido: {type(candidate).__name__}.",
                provider="gemini",
            )

        finish_reason_raw = candidate.get("finishReason")
        if not isinstance(finish_reason_raw, str) or not finish_reason_raw.strip():
            raise LLMMalformedResponseError(
                f"El motivo de finalización ('finishReason') de Gemini es inválido: {_sanitizar_texto(repr(finish_reason_raw), api_key)}.",
                provider="gemini",
            )
        finish_upper = finish_reason_raw.strip().upper()
        if finish_upper == "STOP":
            finish_reason = "stop"
        elif finish_upper == "MAX_TOKENS":
            finish_reason = "length"
        else:
            finish_reason = finish_reason_raw.strip().lower()

        content = candidate.get("content")
        if content is None:
            parts: list[Any] = []
        elif isinstance(content, dict):
            raw_parts = content.get("parts")
            if raw_parts is None:
                parts = []
            elif isinstance(raw_parts, list):
                parts = raw_parts
            else:
                raise LLMMalformedResponseError(
                    f"content.parts de Gemini debe ser lista, recibido: {type(raw_parts).__name__}.",
                    provider="gemini",
                )
        else:
            raise LLMMalformedResponseError(
                f"content de Gemini debe ser dict o None, recibido: {type(content).__name__}.",
                provider="gemini",
            )

        textos: list[str] = []
        tool_calls: list[LLMToolCall] = []
        ids_usados: set[str] = set()
        for part in parts:
            if isinstance(part, dict) and part.get("thought") is not True:
                fc_pre = part.get("functionCall")
                if isinstance(fc_pre, dict):
                    tc_id_pre = fc_pre.get("id")
                    if isinstance(tc_id_pre, str) and tc_id_pre.strip() and tc_id_pre == tc_id_pre.strip():
                        ids_usados.add(tc_id_pre)

        for part in parts:
            if not isinstance(part, dict):
                raise LLMMalformedResponseError(
                    f"Cada elemento de content.parts en Gemini debe ser dict, recibido: {type(part).__name__}.",
                    provider="gemini",
                )
            if part.get("thought") is True:
                continue

            if "text" in part and part["text"] is not None:
                txt = part["text"]
                if not isinstance(txt, str):
                    raise LLMMalformedResponseError(
                        f"El campo 'text' de Gemini debe ser str, recibido: {type(txt).__name__}.",
                        provider="gemini",
                    )
                textos.append(txt)

            if "functionCall" in part and part["functionCall"] is not None:
                fc = part["functionCall"]
                if not isinstance(fc, dict):
                    raise LLMMalformedResponseError(
                        f"El campo 'functionCall' de Gemini debe ser dict, recibido: {type(fc).__name__}.",
                        provider="gemini",
                    )
                fn_name = fc.get("name")
                if not isinstance(fn_name, str) or not fn_name.strip() or fn_name != fn_name.strip():
                    raise LLMMalformedResponseError(
                        "functionCall de Gemini recibido sin 'name' válido.",
                        provider="gemini",
                    )
                fn_name_safe = _sanitizar_texto(fn_name, api_key)
                fn_args_raw = fc.get("args")
                if fn_args_raw is None:
                    fn_args: dict[str, Any] = {}
                elif isinstance(fn_args_raw, dict):
                    fn_args = fn_args_raw
                else:
                    raise LLMMalformedResponseError(
                        f"Los argumentos ('args') de functionCall '{fn_name_safe}' deben ser dict, "
                        f"recibido: {type(fn_args_raw).__name__}.",
                        provider="gemini",
                    )

                tc_id_raw = fc.get("id")
                if tc_id_raw is None:
                    tc_id = self._generar_call_id(ids_usados)
                elif isinstance(tc_id_raw, str) and tc_id_raw.strip() and tc_id_raw == tc_id_raw.strip():
                    tc_id = tc_id_raw
                else:
                    raise LLMMalformedResponseError(
                        f"El identificador ('id') de functionCall '{fn_name_safe}' es inválido.",
                        provider="gemini",
                    )

                sig_raw = part.get("thoughtSignature")
                sig = sig_raw if isinstance(sig_raw, str) and sig_raw.strip() else None
                tool_calls.append(
                    LLMToolCall(
                        id=tc_id,
                        nombre=fn_name,
                        argumentos=fn_args,
                        thought_signature=sig,
                    )
                )

        if finish_upper == "MALFORMED_FUNCTION_CALL" and not tool_calls:
            raise LLMToolCallRejectionError(
                "Gemini rechazó la llamada a herramienta por formato inválido (MALFORMED_FUNCTION_CALL).",
                provider="gemini",
            )

        if not textos:
            texto: Optional[str] = None
        elif len(textos) == 1:
            texto = textos[0]
        else:
            texto = "\n".join(textos)

        if texto is None and not tool_calls:
            raise LLMMalformedResponseError(
                "La respuesta de Gemini no contiene texto ni llamadas a herramientas válidas.",
                provider="gemini",
            )

        modelo_raw = data.get("modelVersion")
        modelo_resp = (
            modelo_raw.strip()
            if isinstance(modelo_raw, str) and modelo_raw.strip()
            else target_model
        )

        partes_raw_resp: Optional[list[dict[str, Any]]] = None
        if parts and any(
            isinstance(p, dict)
            and ("functionCall" in p or "thoughtSignature" in p or p.get("thought") is True)
            for p in parts
        ):
            partes_raw_resp = copy.deepcopy(parts)

        usage_obj = _extraer_usage_metadata(data)

        return LLMResponse(
            texto=texto,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            modelo=modelo_resp,
            proveedor="gemini",
            usage=usage_obj,
            partes_raw=partes_raw_resp,
        )

    async def _post_generate_content(
        self,
        *,
        target_model: str,
        payload: dict[str, Any],
        api_key: str,
        req_timeout: Optional[float] = None,
    ) -> Any:
        """Envía una petición POST a generateContent usando header exclusivo x-goog-api-key."""
        url = f"{self._base_url}/models/{target_model}:generateContent"
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }
        client = self._get_client()
        kwargs: dict[str, Any] = {
            "headers": headers,
            "json": payload,
            "follow_redirects": False,
        }
        if req_timeout is not None:
            kwargs["timeout"] = req_timeout

        try:
            response = await client.post(url, **kwargs)
        except Exception as exc:
            mapped = _mapear_error_transporte(exc, api_key)
            if mapped is exc:
                raise
            raise mapped from None

        if response.status_code >= 400:
            raise _mapear_error_respuesta_http(response, api_key)

        try:
            return response.json()
        except Exception as exc:
            raise LLMMalformedResponseError(
                f"La respuesta de Gemini no contiene JSON válido: {_sanitizar_texto(str(exc), api_key)}",
                provider="gemini",
            ) from None

    async def generar_respuesta(
        self,
        solicitud: LLMRequest,
    ) -> LLMResponse:
        """Genera una respuesta de texto o tool calls vía Gemini REST API."""
        if not isinstance(solicitud, LLMRequest):
            raise LLMValidationError(
                f"solicitud debe ser una instancia de LLMRequest, recibido: {type(solicitud).__name__}.",
                provider="gemini",
            )

        target_model = self.resolver_modelo(model=solicitud.model)
        payload = self._construir_payload(solicitud)
        api_key = self._resolver_api_key()
        data = await self._post_generate_content(
            target_model=target_model,
            payload=payload,
            api_key=api_key,
            req_timeout=solicitud.timeout,
        )
        return self._procesar_respuesta(data, target_model=target_model, api_key=api_key)

    async def analizar_vision(
        self,
        imagen_bytes: bytes,
        extension: str,
        pregunta: str,
        model: Optional[str] = None,
    ) -> str:
        """Analiza una imagen estática en base64 con Gemini API (inlineData)."""
        if not isinstance(extension, str) or not extension.strip():
            raise LLMValidationError(
                "La extensión de imagen debe ser una cadena no vacía.",
                provider="gemini",
            )
        ext_limpia = extension.strip().lstrip(".").lower()
        if ext_limpia not in EXTENSIONES_VISION_PERMITIDAS:
            raise LLMValidationError(
                f"Extensión de imagen '{extension}' no admitida. Formatos permitidos: PNG, JPG, JPEG.",
                provider="gemini",
            )
        mime_type = EXTENSIONES_VISION_PERMITIDAS[ext_limpia]

        if not isinstance(imagen_bytes, bytes) or len(imagen_bytes) == 0:
            raise LLMValidationError(
                "imagen_bytes debe ser un objeto bytes no vacío.",
                provider="gemini",
            )
        if not isinstance(pregunta, str) or not pregunta.strip():
            raise LLMValidationError(
                "pregunta debe ser una cadena de texto no vacía.",
                provider="gemini",
            )

        target_model = self.resolver_modelo(model=model, perfil=GeminiPerfil.VISION)
        api_key = self._resolver_api_key()

        imagen_b64 = base64.b64encode(imagen_bytes).decode("utf-8")
        payload: dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": PROMPT_VISION_INSTRUCCION + pregunta.strip()},
                        {
                            "inlineData": {
                                "mimeType": mime_type,
                                "data": imagen_b64,
                            }
                        },
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.3,
                "maxOutputTokens": min(self._max_output_tokens, 300),
            },
        }

        data = await self._post_generate_content(
            target_model=target_model,
            payload=payload,
            api_key=api_key,
        )

        if not isinstance(data, dict):
            raise LLMMalformedResponseError(
                f"La respuesta de visión de Gemini debe ser dict, recibido: {type(data).__name__}.",
                provider="gemini",
            )
        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            feedback = data.get("promptFeedback")
            if isinstance(feedback, dict) and feedback.get("blockReason"):
                raise LLMProviderError(
                    f"Análisis de visión bloqueado por Gemini "
                    f"(blockReason={_sanitizar_texto(str(feedback['blockReason']), api_key)}).",
                    provider="gemini",
                )
            raise LLMMalformedResponseError(
                "La respuesta de visión de Gemini no contiene candidatos ('candidates') válidos.",
                provider="gemini",
            )
        candidate = candidates[0]
        if not isinstance(candidate, dict):
            raise LLMMalformedResponseError(
                "El primer candidato de visión de Gemini debe ser dict.",
                provider="gemini",
            )
        fr_raw = candidate.get("finishReason")
        if isinstance(fr_raw, str) and fr_raw.strip().upper() in _FINISH_REASONS_VISION_BLOQUEADOS:
            fr_safe = _sanitizar_texto(fr_raw.strip().upper(), api_key)
            raise LLMProviderError(
                f"Gemini no completó el análisis de visión (finishReason={fr_safe}).",
                provider="gemini",
            )
        content = candidate.get("content")
        raw_parts = content.get("parts") if isinstance(content, dict) else None
        if raw_parts is None:
            parts: list[Any] = []
        elif isinstance(raw_parts, list):
            parts = raw_parts
        else:
            raise LLMMalformedResponseError(
                "content.parts en respuesta de visión de Gemini debe ser lista.",
                provider="gemini",
            )

        textos: list[str] = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get("thought") is True:
                continue
            txt = part.get("text")
            if isinstance(txt, str):
                textos.append(txt)

        usage_obj = _extraer_usage_metadata(data)
        return RespuestaVisionTexto(_limpiar_respuesta_vision("\n".join(textos)), usage=usage_obj)
