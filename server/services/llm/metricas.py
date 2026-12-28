"""Telemetría local fail-safe y thread-safe de uso LLM en formato JSONL (U-5.3)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import threading
from typing import Optional

from .base import LLMUsage
from .exceptions import (
    LLMConfigurationError,
    LLMConnectionError,
    LLMMalformedResponseError,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMToolCallRejectionError,
    LLMValidationError,
)

DEFAULT_METRICS_PATH: Path = Path(__file__).resolve().parents[3] / "data" / "llm_metrics.jsonl"
_CLAVES_DESACTIVADAS: frozenset[str] = frozenset({"off", "disabled", "none", "false", "0"})
_LOCK = threading.Lock()
_RE_CLASE_ASCII = re.compile(r"[^A-Za-z0-9_]")
_MAX_STR_METRICA = 128


def resolver_ruta_metricas(ruta_override: Optional[str | Path] = None) -> Optional[Path]:
    """Resuelve la ruta JSONL de métricas; None si está desactivada o es inválida."""
    try:
        if ruta_override is None:
            raw = os.getenv("MADELINE_LLM_METRICS_PATH")
            if raw is None or not raw.strip():
                return DEFAULT_METRICS_PATH
            texto = raw.strip()
        else:
            texto = str(ruta_override).strip()
            if not texto:
                return DEFAULT_METRICS_PATH

        if texto.lower() in _CLAVES_DESACTIVADAS:
            return None
        if "\x00" in texto or any(ord(c) < 32 for c in texto):
            return None
        return Path(texto)
    except Exception:
        return None


def _sanitizar_valor_str(valor: Optional[str], max_len: int = _MAX_STR_METRICA) -> Optional[str]:
    if valor is None:
        return None
    if not isinstance(valor, str):
        valor = str(valor)
    limpio = "".join(c for c in valor if ord(c) >= 32 and ord(c) != 127).strip()
    if not limpio:
        return None
    return limpio[:max_len]


def _int_no_neg(valor: Optional[int]) -> Optional[int]:
    if type(valor) is int and valor >= 0:
        return valor
    return None


def clasificar_error_metrica(exc: Optional[BaseException]) -> Optional[str]:
    """Mapea excepciones a códigos fijos sin serializar nunca mensajes crudos."""
    if exc is None:
        return None
    if isinstance(exc, LLMRateLimitError):
        return "rate_limit"
    if isinstance(exc, LLMTimeoutError):
        return "timeout"
    if isinstance(exc, LLMConfigurationError):
        return "config_error"
    if isinstance(exc, LLMConnectionError):
        return "connection_error"
    if isinstance(exc, LLMToolCallRejectionError):
        return "tool_call_rejection"
    if isinstance(exc, LLMMalformedResponseError):
        return "malformed_response"
    if isinstance(exc, LLMValidationError):
        return "validation_error"
    if isinstance(exc, LLMProviderError):
        return "provider_error"
    if isinstance(exc, asyncio.CancelledError):
        return "cancelled"
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "agent_timeout"

    nombre = _RE_CLASE_ASCII.sub("", type(exc).__name__)[:64]
    return nombre or "error"


def registrar_metrica_llm(
    *,
    proveedor: str,
    perfil: str,
    modelo: str,
    latencia_ms: float,
    usage: Optional[LLMUsage] = None,
    finish_reason: Optional[str] = None,
    num_tool_calls: int = 0,
    pasos_agente: int = 1,
    ok: bool = True,
    error_code: Optional[str] = None,
    ruta: Optional[str | Path] = None,
) -> bool:
    """Registra una línea JSONL con lista blanca estricta de campos (fail-safe)."""
    try:
        destino = resolver_ruta_metricas(ruta)
        if destino is None:
            return False

        lat_val = 0.0
        if (
            not isinstance(latencia_ms, bool)
            and isinstance(latencia_ms, (int, float))
            and math.isfinite(float(latencia_ms))
        ):
            lat_val = round(max(0.0, float(latencia_ms)), 2)

        num_tc = num_tool_calls if type(num_tool_calls) is int and num_tool_calls >= 0 else 0
        pasos = pasos_agente if type(pasos_agente) is int and pasos_agente >= 0 else 1

        registro = {
            "ts_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "proveedor": _sanitizar_valor_str(proveedor) or "desconocido",
            "perfil": _sanitizar_valor_str(perfil) or "default",
            "modelo": _sanitizar_valor_str(modelo) or "desconocido",
            "latencia_ms": lat_val,
            "prompt_tokens": _int_no_neg(usage.prompt_tokens) if usage is not None else None,
            "output_tokens": _int_no_neg(usage.output_tokens) if usage is not None else None,
            "cached_tokens": _int_no_neg(usage.cached_tokens) if usage is not None else None,
            "thought_tokens": _int_no_neg(usage.thought_tokens) if usage is not None else None,
            "finish_reason": _sanitizar_valor_str(finish_reason),
            "num_tool_calls": num_tc,
            "pasos_agente": pasos,
            "ok": bool(ok),
            "error_code": _sanitizar_valor_str(error_code),
        }
        linea = json.dumps(registro, ensure_ascii=False, separators=(",", ":")) + "\n"

        with _LOCK:
            destino.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(
                str(destino),
                os.O_APPEND | os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            try:
                os.write(fd, linea.encode("utf-8"))
            finally:
                os.close(fd)
        return True
    except Exception:
        return False
