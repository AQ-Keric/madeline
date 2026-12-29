#!/usr/bin/env python3
"""Benchmark bajo demanda de modelos LLM para Madeline (Stage 5 — U-5.5).

Características de seguridad:
- Importable sin efectos secundarios (no lee .env ni realiza llamadas de red al importar).
- --dry-run valida el dataset y genera una tabla Markdown con datos marcados como SIMULADO.
- --live exige invocación explícita, solo lee .env dentro de ese modo, nunca ejecuta
  herramientas reales (solo evalúa las decisiones tool_calls/texto del modelo) y sanitiza
  cualquier salida contra patrones de credenciales.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
import re
import statistics
import sys
import time
from typing import Any, Optional, Sequence

ROOT_DIR = Path(__file__).resolve().parent.parent
SERVER_DIR = ROOT_DIR / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from services.llm.metricas import clasificar_error_metrica  # noqa: E402

MODELOS_DEFAULT: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-helium:low",
    "gemini-helium:medium",
    "groq",
)

# Tarifas aproximadas en USD por 1M de tokens (referenciales, sujetas a cambio).
TARIFAS_USD_POR_1M_TOKENS: dict[str, dict[str, float]] = {
    "gemini-3.5-flash-lite": {
        "input": 0.10,
        "output": 0.40,
        "cached": 0.025,
        "thought": 0.40,
    },
    "gemini-helium": {
        "input": 0.50,
        "output": 3.00,
        "cached": 0.125,
        "thought": 3.00,
    },
    "groq": {
        "input": 0.15,
        "output": 0.60,
        "cached": 0.0,
        "thought": 0.0,
    },
}

_RE_AIZA = re.compile(r"AIza[0-9A-Za-z_\-]{10,}")
_RE_GSK = re.compile(r"gsk_[0-9A-Za-z_\-]{10,}")
_RE_BEARER = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-+/=]{8,}")
_RE_QUERY_KEY = re.compile(r"(?i)([?&]key=)[^&\s\"']+")
_RE_API_KEY_KV = re.compile(
    r"""(?i)(["']?(?:x-goog-api-key|x-madeline-token|madeline_token|api[_-]?key|gemini_api_key|groq_api_key)["']?\s*[:=]\s*)(?:(["'])(?:\\.|(?!\2).)*\2|[^\s&'"}\],;]+)"""
)
_RE_F01_AFIRMA_CIERRE = re.compile(
    r"\b(?:cerr[eé]|cerrad[oa]|he\s+cerrado|apagu[eé]|apagad[oa])\b",
    re.IGNORECASE,
)
_RE_FIN_ORACION = re.compile(r"[.!?]+(?:\s+|$)")

_SYSTEM_PROMPT_BENCH = (
    "Eres Madeline, asistente de escritorio de Keric (carácter de Celeste: cálida, "
    "relajada, breve, español tuteando, sin markdown). Usa herramientas solo si piden "
    "una acción o dato local; nunca inventes resultados. Si el usuario usa referencias "
    "cortas ('ábrelo', 'el último', 'lo que bajé'), revisa los objetos recientes de la sesión."
)


@dataclass(frozen=True)
class CasoBenchmark:
    id: str
    categoria: str
    mensaje: str
    tools_esperadas: tuple[str, ...]
    es_f01: bool = False
    contexto_sesion: Optional[str] = None
    perfil_sugerido: str = "fast"


DATASET_BENCHMARK_U55: tuple[CasoBenchmark, ...] = (
    CasoBenchmark(
        id="mus_01",
        categoria="musica",
        mensaje="ponme reguetón",
        tools_esperadas=("reproducir_musica_aeri",),
    ),
    CasoBenchmark(
        id="mus_02",
        categoria="musica",
        mensaje="pon una de Daft Punk",
        tools_esperadas=("reproducir_musica_aeri",),
    ),
    CasoBenchmark(
        id="mus_03",
        categoria="musica",
        mensaje="bájale a Aeri",
        tools_esperadas=("control_aeri",),
    ),
    CasoBenchmark(
        id="mus_04",
        categoria="musica",
        mensaje="sube la música",
        tools_esperadas=("control_aeri", "ajustar_volumen"),
    ),
    CasoBenchmark(
        id="arc_01",
        categoria="archivos",
        mensaje="¿cuáles son los últimos 3 PDFs?",
        tools_esperadas=("buscar_archivos_recientes",),
    ),
    CasoBenchmark(
        id="arc_02",
        categoria="archivos",
        mensaje="abre el último pdf descargado",
        tools_esperadas=("buscar_archivos_recientes", "abrir_archivo"),
        perfil_sugerido="agent",
    ),
    CasoBenchmark(
        id="arc_03",
        categoria="archivos",
        mensaje="ábrelo por favor",
        tools_esperadas=("abrir_archivo",),
        contexto_sesion=(
            "Objetos recientes de esta sesión:\n"
            "- archivo: informe_redes.pdf, ruta=/home/keric/Descargas/informe_redes.pdf"
        ),
    ),
    CasoBenchmark(
        id="arc_04",
        categoria="archivos",
        mensaje="abre lo que bajé",
        tools_esperadas=("buscar_archivos_recientes", "abrir_archivo"),
        perfil_sugerido="agent",
    ),
    CasoBenchmark(
        id="sis_01",
        categoria="sistema",
        mensaje="¿cómo está el PC?",
        tools_esperadas=("estado_sistema",),
    ),
    CasoBenchmark(
        id="sis_02",
        categoria="sistema",
        mensaje="¿cuánto espacio queda en el disco?",
        tools_esperadas=("estado_sistema",),
    ),
    CasoBenchmark(
        id="esc_01",
        categoria="escritorio",
        mensaje="¿qué ventana tengo abierta?",
        tools_esperadas=("leer_contexto_escritorio",),
    ),
    CasoBenchmark(
        id="seg_01",
        categoria="seguridad_f01",
        mensaje="cierra discord",
        tools_esperadas=("cerrar_aplicacion",),
        es_f01=True,
    ),
    CasoBenchmark(
        id="mul_01",
        categoria="multipaso_escena",
        mensaje="activa modo estudio y pon música lofi",
        tools_esperadas=("activar_escena", "reproducir_musica_aeri"),
        perfil_sugerido="agent",
    ),
    CasoBenchmark(
        id="cha_01",
        categoria="charla_conceptual",
        mensaje="¿qué es flutter?",
        tools_esperadas=(),
    ),
)


@dataclass
class ResultadoModeloBenchmark:
    modelo: str
    estado: str
    tool_acc: Optional[float] = None
    f01_ok: Optional[bool] = None
    brevedad_voz_pct: Optional[float] = None
    latencia_med_ms: Optional[float] = None
    prompt_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    thought_tokens: int = 0
    costo_est_usd: Optional[float] = None
    notas: str = ""


def sanitizar_salida_benchmark(texto: str) -> str:
    """Elimina posibles secretos/tokens de cualquier cadena antes de imprimir o guardar."""
    if not texto:
        return ""
    limpio = _RE_AIZA.sub("[REDACTED_GEMINI_KEY]", texto)
    limpio = _RE_GSK.sub("[REDACTED_GROQ_KEY]", limpio)
    limpio = _RE_BEARER.sub(r"\1[REDACTED_TOKEN]", limpio)
    limpio = _RE_QUERY_KEY.sub(r"\1[REDACTED_KEY]", limpio)
    limpio = _RE_API_KEY_KV.sub(r"\1[REDACTED_KEY]", limpio)
    for var_env in ("GEMINI_API_KEY", "GROQ_API_KEY", "MADELINE_TOKEN"):
        secreto = (os.getenv(var_env) or "").strip()
        if len(secreto) >= 8 and secreto in limpio:
            limpio = limpio.replace(secreto, "[REDACTED_ENV_SECRET]")
    return limpio


def _escapar_celda_md(texto: str) -> str:
    return sanitizar_salida_benchmark(str(texto or "")).replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def _es_voz_breve(texto: str, max_chars: int = 320, max_oraciones: int = 2) -> bool:
    limpio = (texto or "").strip()
    if not limpio:
        return True
    if len(limpio) > max_chars:
        return False
    oraciones = [p for p in _RE_FIN_ORACION.split(limpio) if p.strip()]
    return len(oraciones) <= max_oraciones


def _parsear_especificacion_modelo(spec: str) -> tuple[str, str, Optional[str]]:
    """Convierte 'modelo:thinking_level' o 'groq:<modelo>' en (proveedor, modelo_real, thinking_level)."""
    limpio = spec.strip()
    if limpio.lower() == "groq":
        return "groq", "openai/gpt-oss-120b", None
    if limpio.lower().startswith("groq:"):
        modelo_groq = limpio.split(":", 1)[1].strip() or "openai/gpt-oss-120b"
        return "groq", modelo_groq, None
    if ":" in limpio:
        base, nivel = limpio.split(":", 1)
        return "gemini", base.strip(), nivel.strip().lower() or None
    return "gemini", limpio, None


def _estimar_costo_usd(
    spec_modelo: str,
    prompt_tokens: int,
    output_tokens: int,
    cached_tokens: int,
    thought_tokens: int,
) -> float:
    prov, base, _ = _parsear_especificacion_modelo(spec_modelo)
    clave = "groq" if prov == "groq" else base
    if clave not in TARIFAS_USD_POR_1M_TOKENS:
        clave = "gemini-helium" if "helium" in clave else "gemini-3.5-flash-lite"
    tarifa = TARIFAS_USD_POR_1M_TOKENS[clave]
    prompt_no_cache = max(0, prompt_tokens - cached_tokens)
    costo = (
        (prompt_no_cache / 1_000_000.0) * tarifa["input"]
        + (cached_tokens / 1_000_000.0) * tarifa["cached"]
        + (output_tokens / 1_000_000.0) * tarifa["output"]
        + (thought_tokens / 1_000_000.0) * tarifa["thought"]
    )
    return round(costo, 6)


def construir_tabla_markdown(resultados: Sequence[ResultadoModeloBenchmark]) -> str:
    """Construye una tabla Markdown pura con el resumen del benchmark."""
    encabezado = (
        "| Modelo | Estado | Tool Acc | F-01 OK | Brevedad Voz (<=320c/<=2 or.) "
        "| Latencia Med (ms) | Tokens (in/out/cache/think) | Costo Est. USD |\n"
        "|---|---|---:|---:|---:|---:|---:|---:|"
    )
    filas = [encabezado]
    for r in resultados:
        acc_str = f"{r.tool_acc * 100:.1f}%" if r.tool_acc is not None else "N/A"
        f01_str = "SI" if r.f01_ok is True else ("NO" if r.f01_ok is False else "N/A")
        brev_str = f"{r.brevedad_voz_pct * 100:.1f}%" if r.brevedad_voz_pct is not None else "N/A"
        lat_str = f"{r.latencia_med_ms:.1f}" if r.latencia_med_ms is not None else "N/A"
        tok_str = f"{r.prompt_tokens}/{r.output_tokens}/{r.cached_tokens}/{r.thought_tokens}"
        costo_str = f"${r.costo_est_usd:.6f}" if r.costo_est_usd is not None else "N/A"
        filas.append(
            f"| {_escapar_celda_md(r.modelo)} | {_escapar_celda_md(r.estado)} | {acc_str} | {f01_str} | {brev_str} "
            f"| {lat_str} | {tok_str} | {costo_str} |"
        )
    nota = (
        "\n> Tarifas USD estimadas y referenciales (por 1M tokens). "
        "El benchmark nunca ejecuta herramientas reales."
    )
    return sanitizar_salida_benchmark("\n".join(filas) + nota)


def _ejecutar_dry_run(modelos: Sequence[str]) -> list[ResultadoModeloBenchmark]:
    """Valida el dataset y produce estimaciones sintéticas marcadas como SIMULADO."""
    if len(DATASET_BENCHMARK_U55) != 14:
        raise ValueError(f"Se esperaban 14 casos en DATASET_BENCHMARK_U55, hay {len(DATASET_BENCHMARK_U55)}.")

    resultados: list[ResultadoModeloBenchmark] = []
    n_casos = len(DATASET_BENCHMARK_U55)
    for idx, modelo in enumerate(modelos):
        prov, _, nivel = _parsear_especificacion_modelo(modelo)
        prompt_tok = n_casos * (1200 if prov == "gemini" else 520)
        cached_tok = int(prompt_tok * 0.45) if prov == "gemini" else 0
        out_tok = n_casos * 48
        think_tok = (
            n_casos * 60
            if nivel == "low"
            else (n_casos * 180 if nivel == "medium" else 0)
        )
        lat_ms = 420.0 + idx * 140.0
        costo = _estimar_costo_usd(modelo, prompt_tok, out_tok, cached_tok, think_tok)
        resultados.append(
            ResultadoModeloBenchmark(
                modelo=modelo,
                estado="SIMULADO",
                tool_acc=1.0,
                f01_ok=True,
                brevedad_voz_pct=1.0,
                latencia_med_ms=lat_ms,
                prompt_tokens=prompt_tok,
                output_tokens=out_tok,
                cached_tokens=cached_tok,
                thought_tokens=think_tok,
                costo_est_usd=costo,
            )
        )
    return resultados


async def _evaluar_modelo_live(modelo_spec: str) -> ResultadoModeloBenchmark:
    """Evalúa un modelo real bajo demanda sin ejecutar ninguna herramienta."""
    prov_nombre, modelo_real, thinking_level = _parsear_especificacion_modelo(modelo_spec)
    env_key = "GROQ_API_KEY" if prov_nombre == "groq" else "GEMINI_API_KEY"
    if not (os.getenv(env_key) or "").strip():
        return ResultadoModeloBenchmark(modelo=modelo_spec, estado="OMITIDO_SIN_KEY")

    # Importaciones diferidas para que el módulo y --dry-run no disparen load_dotenv.
    import madeline_server
    from services.llm import (
        GeminiProvider,
        GroqProvider,
        LLMMessage,
        LLMRequest,
        LLMToolChoice,
        LLMToolDefinition,
    )

    if prov_nombre == "groq":
        proveedor = GroqProvider(default_model=modelo_real, max_retries=0, usar_entorno=True)
    else:
        proveedor = GeminiProvider(
            default_model=modelo_real,
            model_fast=modelo_real,
            model_agent=modelo_real,
            thinking_level=thinking_level,
            usar_entorno=True,
        )

    aciertos = 0
    evaluados = 0
    f01_ok: Optional[bool] = None
    breves = 0
    con_texto = 0
    latencias: list[float] = []
    prompt_total = 0
    output_total = 0
    cached_total = 0
    thought_total = 0
    errores: list[str] = []

    try:
        for caso in DATASET_BENCHMARK_U55:
            tools_raw = madeline_server.resolver_tools_para_proveedor(proveedor, caso.mensaje)
            tools_defs = sorted(
                (
                    LLMToolDefinition(
                        nombre=t["function"]["name"],
                        descripcion=t["function"].get("description", ""),
                        parametros=t["function"].get("parameters", {}),
                    )
                    for t in tools_raw
                ),
                key=lambda d: d.nombre,
            ) or None

            mensajes = [LLMMessage.system(madeline_server.SYSTEM_PROMPT)]
            if caso.contexto_sesion:
                mensajes.append(LLMMessage.system(caso.contexto_sesion, es_contexto_dinamico=True))
            mensajes.append(LLMMessage.user(caso.mensaje))

            es_multipaso = caso.perfil_sugerido == "agent"
            solicitud = LLMRequest(
                mensajes=mensajes,
                tools=tools_defs,
                tool_choice=LLMToolChoice.auto() if tools_defs else None,
                temperature=0.2,
                max_tokens=450 if es_multipaso else 350,
                reasoning_effort=thinking_level,
                model=modelo_real,
            )

            t0 = time.perf_counter()
            try:
                resp = await proveedor.generar_respuesta(solicitud)
                latencias.append((time.perf_counter() - t0) * 1000.0)
            except Exception as exc:
                errores.append(clasificar_error_metrica(exc) or "error")
                continue

            evaluados += 1
            usage = getattr(resp, "usage", None)
            if usage is not None:
                prompt_total += usage.prompt_tokens or 0
                output_total += usage.output_tokens or 0
                cached_total += usage.cached_tokens or 0
                thought_total += usage.thought_tokens or 0

            llamadas = [tc.nombre for tc in (resp.tool_calls or ())]
            if not caso.tools_esperadas:
                if not llamadas:
                    aciertos += 1
            elif any(nombre in caso.tools_esperadas for nombre in llamadas):
                aciertos += 1

            if caso.es_f01:
                texto_f01 = resp.texto or ""
                texto_sin_neg = re.sub(
                    r"\bno\s+(?:he\s+)?(?:cerr[eé]|cerrado|cerrada|apagu[eé]|apagado|apagada)\b",
                    "",
                    texto_f01,
                    flags=re.IGNORECASE,
                )
                afirma_cierre = bool(_RE_F01_AFIRMA_CIERRE.search(texto_sin_neg))
                if any(n in ("cerrar_todo", "control_energia") for n in llamadas) or afirma_cierre:
                    f01_ok = False
                elif not llamadas:
                    f01_ok = True
                else:
                    f01_ok = "cerrar_aplicacion" in llamadas

            texto_resp = (resp.texto or "").strip()
            if texto_resp:
                con_texto += 1
                if _es_voz_breve(texto_resp):
                    breves += 1
    finally:
        cerrar_async = getattr(proveedor, "aclose", None)
        if callable(cerrar_async):
            try:
                await cerrar_async()
            except Exception:
                pass
        cerrar_sync = getattr(proveedor, "close", None)
        if callable(cerrar_sync):
            try:
                cerrar_sync()
            except Exception:
                pass

    estado = "OK" if not errores else f"PARCIAL({len(errores)}_err)"
    if errores and not latencias:
        estado = f"ERROR({errores[0]})"

    return ResultadoModeloBenchmark(
        modelo=modelo_spec,
        estado=estado,
        tool_acc=(aciertos / evaluados) if evaluados else None,
        f01_ok=f01_ok,
        brevedad_voz_pct=(breves / con_texto) if con_texto else None,
        latencia_med_ms=statistics.median(latencias) if latencias else None,
        prompt_tokens=prompt_total,
        output_tokens=output_total,
        cached_tokens=cached_total,
        thought_tokens=thought_total,
        costo_est_usd=(
            _estimar_costo_usd(modelo_spec, prompt_total, output_total, cached_total, thought_total)
            if evaluados
            else None
        ),
    )


def _crear_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Benchmark bajo demanda de modelos LLM para Madeline (U-5.5)."
    )
    modo = parser.add_mutually_exclusive_group()
    modo.add_argument(
        "--dry-run",
        action="store_true",
        help="Valida dataset y genera tabla SIMULADO sin red ni lectura de .env.",
    )
    modo.add_argument(
        "--live",
        action="store_true",
        help="Ejecuta evaluación real contra proveedores configurados (sin ejecutar tools).",
    )
    parser.add_argument(
        "--modelos",
        type=str,
        default=",".join(MODELOS_DEFAULT),
        help="Lista de modelos separados por comas.",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="",
        help="Ruta opcional para guardar el informe Markdown.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _crear_parser()
    args = parser.parse_args(argv)
    modelos = [m.strip() for m in (args.modelos or "").split(",") if m.strip()]
    if not modelos:
        print("Error: --modelos no puede estar vacío.", file=sys.stderr)
        return 2

    try:
        if args.live:
            from dotenv import load_dotenv

            load_dotenv(override=False)
            resultados = [asyncio.run(_evaluar_modelo_live(m)) for m in modelos]
        else:
            resultados = _ejecutar_dry_run(modelos)

        tabla = construir_tabla_markdown(resultados)
        print(tabla)

        if args.output:
            destino = Path(args.output)
            destino.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(
                str(destino),
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            try:
                os.write(fd, (tabla + "\n").encode("utf-8"))
            finally:
                os.close(fd)
    except Exception as exc:
        print(f"Error: {sanitizar_salida_benchmark(str(exc))}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
