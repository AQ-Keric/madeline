"""Lectura bajo demanda del contexto de escritorio: ventana activa y portapapeles (U-5.2)."""

from __future__ import annotations

import shutil
import subprocess
from typing import Any, Callable, Optional

try:
    from resultado import EstadoResultado, Resultado
    from services import hyprland
except ModuleNotFoundError as error:
    if error.name not in ("resultado", "services"):
        raise
    from server.resultado import EstadoResultado, Resultado
    from server.services import hyprland

MAX_CHARS_PORTAPAPELES: int = 2000
TIMEOUT_WL_PASTE_S: float = 1.5
MAX_CHARS_TITULO: int = 200


def _elegir_mime_textual(tipos: list[str]) -> Optional[str]:
    limpios = [
        t.strip()
        for t in tipos
        if t.strip() and "\x00" not in t and not any(ord(c) < 32 for c in t)
    ]
    if "text/plain;charset=utf-8" in limpios:
        return "text/plain;charset=utf-8"
    if "text/plain" in limpios:
        return "text/plain"
    for mime in limpios:
        if mime.lower().startswith("text/"):
            return mime
    return None


def leer_portapapeles(
    max_chars: int = MAX_CHARS_PORTAPAPELES,
    *,
    runner: Optional[Callable[..., Any]] = None,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> dict[str, Any]:
    """Lee texto del portapapeles vía wl-paste con timeout estricto y solo MIME textual."""
    try:
        tope = min(max(1, int(max_chars)), MAX_CHARS_PORTAPAPELES)
    except (TypeError, ValueError):
        tope = MAX_CHARS_PORTAPAPELES

    if runner is None:
        resolver = which_fn or shutil.which
        if not resolver("wl-paste"):
            return {
                "disponible": False,
                "motivo": "wl_paste_no_disponible",
                "mime": None,
                "texto": "",
                "truncado": False,
                "largo_original": 0,
            }
        run_fn = subprocess.run
    else:
        run_fn = runner

    try:
        proc_tipos = run_fn(
            ["wl-paste", "--list-types"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_WL_PASTE_S,
        )
    except subprocess.TimeoutExpired:
        return {
            "disponible": False,
            "motivo": "timeout",
            "mime": None,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }
    except (OSError, ValueError):
        return {
            "disponible": False,
            "motivo": "error_ejecucion",
            "mime": None,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }

    if getattr(proc_tipos, "returncode", 1) != 0:
        return {
            "disponible": False,
            "motivo": "portapapeles_vacio_o_error",
            "mime": None,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }

    salida_tipos = proc_tipos.stdout or ""
    if isinstance(salida_tipos, bytes):
        salida_tipos = salida_tipos.decode("utf-8", errors="replace")
    mime = _elegir_mime_textual(salida_tipos.splitlines())
    if mime is None:
        return {
            "disponible": False,
            "motivo": "contenido_no_textual",
            "mime": None,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }

    try:
        proc_texto = run_fn(
            ["wl-paste", "--no-newline", "--type", mime],
            shell=False,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_WL_PASTE_S,
        )
    except subprocess.TimeoutExpired:
        return {
            "disponible": False,
            "motivo": "timeout",
            "mime": mime,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }
    except (OSError, ValueError):
        return {
            "disponible": False,
            "motivo": "error_ejecucion",
            "mime": mime,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }

    if getattr(proc_texto, "returncode", 1) != 0:
        return {
            "disponible": False,
            "motivo": "error_lectura",
            "mime": mime,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }

    bruto = proc_texto.stdout or ""
    if isinstance(bruto, bytes):
        bruto = bruto.decode("utf-8", errors="replace")
    limpio = bruto.replace("\x00", "")
    largo_original = len(limpio)
    truncado = largo_original > tope
    texto = limpio[:tope]
    return {
        "disponible": True,
        "mime": mime,
        "texto": texto,
        "truncado": truncado,
        "largo_original": largo_original,
    }


def leer_contexto_escritorio(
    incluir_portapapeles: bool = True,
    max_chars_portapapeles: int = MAX_CHARS_PORTAPAPELES,
    *,
    ventana_fn: Optional[Callable[[], Optional[dict[str, Any]]]] = None,
    runner: Optional[Callable[..., Any]] = None,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> Resultado:
    """Obtiene bajo demanda la ventana activa de Hyprland y opcionalmente el portapapeles."""
    try:
        raw_ventana = (ventana_fn or hyprland.obtener_ventana_activa)()
    except Exception:
        raw_ventana = None

    ventana: Optional[dict[str, Any]] = None
    if isinstance(raw_ventana, dict) and raw_ventana.get("class"):
        titulo_raw = str(raw_ventana.get("title") or "").replace("\x00", "")
        titulo = titulo_raw[:MAX_CHARS_TITULO]
        ws = raw_ventana.get("workspace")
        escritorio = ws.get("id") if isinstance(ws, dict) else None
        ventana = {
            "clase": str(raw_ventana.get("class", "")),
            "titulo": titulo,
            "escritorio": escritorio,
        }

    portapapeles: Optional[dict[str, Any]] = None
    if incluir_portapapeles:
        portapapeles = leer_portapapeles(
            max_chars=max_chars_portapapeles,
            runner=runner,
            which_fn=which_fn,
        )

    partes: list[str] = []
    if ventana is not None:
        desc_v = f"Ventana activa: {ventana['clase']}"
        if ventana["titulo"]:
            desc_v += f" ({ventana['titulo']})"
        if ventana["escritorio"] is not None:
            desc_v += f" en el escritorio {ventana['escritorio']}"
        partes.append(desc_v + ".")
    else:
        partes.append("No hay información de ventana activa disponible.")

    if incluir_portapapeles and portapapeles is not None:
        if portapapeles["disponible"] and portapapeles["texto"]:
            aviso_trunc = " (recortado)" if portapapeles["truncado"] else ""
            partes.append(f"Portapapeles{aviso_trunc}: {portapapeles['texto']}")
        elif portapapeles["motivo"] == "contenido_no_textual":
            partes.append("El portapapeles no contiene texto.")
        elif portapapeles["motivo"] == "wl_paste_no_disponible":
            partes.append("El portapapeles no está disponible (falta wl-paste).")
        else:
            partes.append("No pude leer texto del portapapeles.")

    return Resultado(
        ok=True,
        mensaje=" ".join(partes),
        evidencia={
            "ventana": ventana,
            "portapapeles": portapapeles,
        },
        estado=EstadoResultado.SUCCESS,
    )
