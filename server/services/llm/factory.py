"""Fábrica desacoplada para selección explícita del proveedor LLM de Madeline.

Mantiene Groq como proveedor predeterminado e inmutable ante ausencia de
configuración, permitiendo seleccionar explícitamente Ollama (capacidad
local complementaria CPU-only) o Gemini mediante `MADELINE_LLM_PROVIDER`.
No implementa fallback automático ni conmutación ante pérdida de red.
"""

from __future__ import annotations

import os
from typing import Any, Optional, Union

import httpx

from .base import LLMProvider
from .coordinator import OllamaCoordinator
from .exceptions import LLMConfigurationError
from .providers.gemini import GeminiPerfil, GeminiProvider
from .providers.groq import GroqProvider
from .providers.ollama import OllamaProvider

DEFAULT_LLM_PROVIDER = "groq"


def _obtener_resource_manager_si_existe() -> Optional[Any]:
    """Obtiene el ResourceManager global respetando compatibilidad de rutas de import."""
    try:
        from ..resource_manager import obtener_resource_manager

        return obtener_resource_manager()
    except ImportError:
        try:
            from server.services.resource_manager import obtener_resource_manager

            return obtener_resource_manager()
        except ImportError:
            return None


def resolver_nombre_proveedor(provider_name: Optional[str] = None) -> str:
    """Resuelve la selección antes de inicializar credenciales o recursos."""
    nombre_raw = (
        provider_name
        if provider_name is not None
        else os.getenv("MADELINE_LLM_PROVIDER", DEFAULT_LLM_PROVIDER)
    )
    if not isinstance(nombre_raw, str) or not nombre_raw.strip():
        raise LLMConfigurationError(
            "El identificador del proveedor LLM no puede estar vacío.",
        )

    nombre = nombre_raw.strip().lower()

    if nombre not in ("groq", "ollama", "gemini"):
        raise LLMConfigurationError(
            f"Proveedor LLM '{nombre_raw}' no soportado. Valores válidos: 'groq', 'ollama', 'gemini'.",
            provider=nombre,
        )
    return nombre


def crear_proveedor_llm(
    provider_name: Optional[str] = None,
    *,
    groq_api_key: Optional[str] = None,
    groq_client: Optional[Any] = None,
    groq_usar_entorno: bool = True,
    ollama_base_url: Optional[str] = None,
    ollama_modo_gestionado: bool = True,
    ollama_coordinator: Optional[OllamaCoordinator] = None,
    gemini_api_key: Optional[str] = None,
    gemini_perfil: Optional[Union[GeminiPerfil, str]] = None,
    gemini_model_fast: Optional[str] = None,
    gemini_model_agent: Optional[str] = None,
    gemini_model_vision: Optional[str] = None,
    gemini_max_output_tokens: Optional[int] = None,
    gemini_thinking_level: Optional[str] = None,
    gemini_base_url: Optional[str] = None,
    gemini_http_client: Optional[httpx.AsyncClient] = None,
    gemini_usar_entorno: bool = True,
    resource_manager: Optional[Any] = None,
    default_model: Optional[str] = None,
    timeout: Optional[float] = None,
    register_atexit: bool = True,
) -> LLMProvider:
    """Instancia el proveedor LLM configurado explícitamente sin fallback automático.

    Args:
        provider_name: Nombre explícito ('groq', 'ollama' o 'gemini'). Si es None, lee la
            variable de entorno `MADELINE_LLM_PROVIDER` (predeterminado: 'groq').
        groq_api_key: API key opcional para GroqProvider.
        groq_client: Cliente groq.Groq opcional inyectable para pruebas.
        ollama_base_url: URL explícita opcional para OllamaProvider.
        ollama_modo_gestionado: True para ciclo aislado vía systemd --user; False para
            endpoint externo explícito.
        ollama_coordinator: Coordinador compartido opcional para OllamaProvider.
        gemini_api_key: API key opcional para GeminiProvider (validación diferida).
        gemini_perfil: Perfil inicial opcional ('fast' o 'agent') para GeminiProvider.
        gemini_model_fast: Sobreescritura opcional del modelo FAST de Gemini.
        gemini_model_agent: Sobreescritura opcional del modelo AGENT de Gemini.
        gemini_model_vision: Sobreescritura opcional del modelo VISION de Gemini.
        gemini_max_output_tokens: Límite máximo de tokens de salida para Gemini.
        gemini_thinking_level: Nivel de razonamiento ('none', 'minimal', 'low', 'medium', 'high').
        gemini_base_url: URL base REST opcional para GeminiProvider.
        gemini_http_client: Cliente httpx.AsyncClient inyectable para pruebas.
        gemini_usar_entorno: Si False, ignora variables de entorno GEMINI_* en GeminiProvider.
        resource_manager: ResourceManager inyectable para gobernanza local en Ollama.
        default_model: Sobreescritura opcional del modelo por defecto.
        timeout: Sobreescritura opcional del timeout en segundos.
    """
    nombre = resolver_nombre_proveedor(provider_name)

    if nombre == "groq":
        kwargs: dict[str, Any] = {"usar_entorno": groq_usar_entorno}
        if groq_api_key is not None:
            kwargs["api_key"] = groq_api_key
        if groq_client is not None:
            kwargs["client"] = groq_client
        if default_model is not None:
            kwargs["default_model"] = default_model
        if timeout is not None:
            kwargs["timeout"] = timeout
        return GroqProvider(**kwargs)

    if nombre == "gemini":
        kwargs_gemini: dict[str, Any] = {"usar_entorno": gemini_usar_entorno}
        if gemini_api_key is not None:
            kwargs_gemini["api_key"] = gemini_api_key
        if gemini_perfil is not None:
            kwargs_gemini["perfil"] = gemini_perfil
        if gemini_model_fast is not None:
            kwargs_gemini["model_fast"] = gemini_model_fast
        if gemini_model_agent is not None:
            kwargs_gemini["model_agent"] = gemini_model_agent
        if gemini_model_vision is not None:
            kwargs_gemini["default_vision_model"] = gemini_model_vision
        if gemini_max_output_tokens is not None:
            kwargs_gemini["max_output_tokens"] = gemini_max_output_tokens
        if gemini_thinking_level is not None:
            kwargs_gemini["thinking_level"] = gemini_thinking_level
        if gemini_base_url is not None:
            kwargs_gemini["base_url"] = gemini_base_url
        if gemini_http_client is not None:
            kwargs_gemini["http_client"] = gemini_http_client
        if default_model is not None:
            kwargs_gemini["default_model"] = default_model
        if timeout is not None:
            kwargs_gemini["timeout"] = timeout
        return GeminiProvider(**kwargs_gemini)

    rm = resource_manager if resource_manager is not None else _obtener_resource_manager_si_existe()
    if rm is None:
        raise LLMConfigurationError("No se pudo comprobar ResourceManager para Ollama.", provider="ollama")
    kwargs_ollama: dict[str, Any] = {
        "modo_gestionado": ollama_modo_gestionado,
        "resource_manager": rm,
        "seleccion_explicita": True,
        "register_atexit": register_atexit,
    }
    if ollama_base_url is not None:
        kwargs_ollama["base_url"] = ollama_base_url
    if ollama_coordinator is not None:
        kwargs_ollama["coordinator"] = ollama_coordinator
    if default_model is not None:
        kwargs_ollama["default_model"] = default_model
    if timeout is not None:
        kwargs_ollama["timeout"] = timeout
    return OllamaProvider(**kwargs_ollama)
