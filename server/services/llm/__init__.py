"""Subsistema agnóstico de servicios LLM para Madeline.

Provee la interfaz común LLMProvider, modelos de dominio LLMMessage, LLMRole,
LLMToolDefinition, LLMToolChoice, LLMRequest, LLMResponse y LLMToolCall,
la jerarquía canónica de excepciones, el coordinador local OllamaCoordinator,
la fábrica crear_proveedor_llm y adaptadores concretos (GroqProvider, OllamaProvider,
GeminiProvider).
"""

from .base import (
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
from .coordinator import (
    EstadoEndpoint,
    EstadoTicket,
    OllamaCoordinator,
    SlotTicket,
)
from .exceptions import (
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
from .factory import crear_proveedor_llm
from .metricas import (
    clasificar_error_metrica,
    registrar_metrica_llm,
    resolver_ruta_metricas,
)
from .providers.gemini import GeminiPerfil, GeminiProvider
from .providers.groq import GroqProvider
from .providers.ollama import OllamaProvider
from .providers.ollama_lifecycle import OllamaServerManager

__all__ = [
    "LLMProvider",
    "LLMRequest",
    "LLMResponse",
    "LLMToolCall",
    "LLMMessage",
    "LLMRole",
    "LLMToolDefinition",
    "LLMToolChoice",
    "LLMToolChoiceMode",
    "LLMUsage",
    "RespuestaVisionTexto",
    "clasificar_error_metrica",
    "registrar_metrica_llm",
    "resolver_ruta_metricas",
    "GroqProvider",
    "GeminiProvider",
    "GeminiPerfil",
    "OllamaProvider",
    "OllamaServerManager",
    "OllamaCoordinator",
    "EstadoTicket",
    "EstadoEndpoint",
    "SlotTicket",
    "crear_proveedor_llm",
    "LLMError",
    "LLMConfigurationError",
    "LLMRateLimitError",
    "LLMTimeoutError",
    "LLMConnectionError",
    "LLMToolCallRejectionError",
    "LLMProviderError",
    "LLMValidationError",
    "LLMMalformedResponseError",
]
