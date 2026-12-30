"""Lectura bajo demanda del contexto de escritorio: ventana activa y portapapeles (U-5.2)."""

from __future__ import annotations

import shutil
import subprocess
from typing import Any, Callable, Optional
import unicodedata

try:
    from resultado import EstadoResultado, Resultado
    from services import hyprland
except ModuleNotFoundError as error:
    if error.name not in ("resultado", "services"):
        raise
    from server.resultado import EstadoResultado, Resultado
    from server.services import hyprland

MAX_CHARS_PORTAPAPELES: int = 2000
MAX_CHARS_COPIAR_PORTAPAPELES: int = 8000
MAX_BYTES_COPIAR_PORTAPAPELES: int = 16384
TIMEOUT_WL_PASTE_S: float = 1.5
TIMEOUT_WL_COPY_S: float = 2.0
MAX_CHARS_TITULO: int = 200

_FUENTES_PRIMARIA: frozenset[str] = frozenset({"primaria", "seleccion_primaria"})
_FUENTES_VALIDAS: frozenset[str] = frozenset({"portapapeles", "primaria", "seleccion_primaria"})


def _elegir_mime_textual(tipos: list[str]) -> Optional[str]:
    limpios = [
        t.strip()
        for t in tipos
        if t.strip() and "\x00" not in t and not any(ord(c) < 32 or ord(c) == 127 for c in t)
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
    fuente: str = "portapapeles",
    max_chars_cap: int = MAX_CHARS_PORTAPAPELES,
    no_newline: bool = True,
    runner: Optional[Callable[..., Any]] = None,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> dict[str, Any]:
    """Lee texto del portapapeles o selección primaria vía wl-paste con solo MIME textual."""
    fuente_norm = str(fuente or "").strip().lower() if isinstance(fuente, str) else ""
    if fuente_norm not in _FUENTES_VALIDAS:
        return {
            "disponible": False,
            "fuente": str(fuente),
            "motivo": "fuente_invalida",
            "mime": None,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }
    es_primaria = fuente_norm in _FUENTES_PRIMARIA
    fuente_out = "seleccion_primaria" if es_primaria else "portapapeles"
    base_cmd = ["wl-paste", "--primary"] if es_primaria else ["wl-paste"]

    try:
        cap = (
            MAX_CHARS_PORTAPAPELES
            if isinstance(max_chars_cap, bool)
            else max(1, int(max_chars_cap))
        )
    except (TypeError, ValueError):
        cap = MAX_CHARS_PORTAPAPELES

    if isinstance(max_chars, bool):
        tope = min(MAX_CHARS_PORTAPAPELES, cap)
    else:
        try:
            tope = min(max(1, int(max_chars)), cap)
        except (TypeError, ValueError):
            tope = min(MAX_CHARS_PORTAPAPELES, cap)

    if runner is None:
        resolver = which_fn or shutil.which
        if not resolver("wl-paste"):
            return {
                "disponible": False,
                "fuente": fuente_out,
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
            [*base_cmd, "--list-types"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_WL_PASTE_S,
        )
    except subprocess.TimeoutExpired:
        return {
            "disponible": False,
            "fuente": fuente_out,
            "motivo": "timeout",
            "mime": None,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }
    except (OSError, ValueError):
        return {
            "disponible": False,
            "fuente": fuente_out,
            "motivo": "error_ejecucion",
            "mime": None,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }

    if getattr(proc_tipos, "returncode", 1) != 0:
        return {
            "disponible": False,
            "fuente": fuente_out,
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
            "fuente": fuente_out,
            "motivo": "contenido_no_textual",
            "mime": None,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }

    cmd_texto = [*base_cmd, "--no-newline", "--type", mime] if no_newline else [*base_cmd, "--type", mime]
    try:
        proc_texto = run_fn(
            cmd_texto,
            shell=False,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_WL_PASTE_S,
        )
    except subprocess.TimeoutExpired:
        return {
            "disponible": False,
            "fuente": fuente_out,
            "motivo": "timeout",
            "mime": mime,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }
    except (OSError, ValueError):
        return {
            "disponible": False,
            "fuente": fuente_out,
            "motivo": "error_ejecucion",
            "mime": mime,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }

    if getattr(proc_texto, "returncode", 1) != 0:
        return {
            "disponible": False,
            "fuente": fuente_out,
            "motivo": "error_lectura",
            "mime": mime,
            "texto": "",
            "truncado": False,
            "largo_original": 0,
        }

    bruto = proc_texto.stdout or ""
    if isinstance(bruto, bytes):
        bruto = bruto.decode("utf-8", errors="replace")
    limpio = "".join(
        c
        for c in bruto
        if c in ("\n", "\r", "\t") or unicodedata.category(c) not in ("Cc", "Cf")
    )
    largo_original = len(limpio)
    truncado = largo_original > tope
    texto = limpio[:tope]
    return {
        "disponible": True,
        "fuente": fuente_out,
        "mime": mime,
        "texto": texto,
        "truncado": truncado,
        "largo_original": largo_original,
    }


def copiar_al_portapapeles(
    texto: str,
    *,
    primaria: bool = False,
    verificar: bool = True,
    runner: Optional[Callable[..., Any]] = None,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
    verificador_fn: Optional[Callable[..., dict[str, Any]]] = None,
) -> Resultado:
    """Copia texto UTF-8 al portapapeles o selección primaria vía wl-copy usando stdin."""
    destino = "selección primaria" if primaria else "portapapeles"
    fuente_out = "seleccion_primaria" if primaria else "portapapeles"

    if not isinstance(texto, str):
        return Resultado(
            ok=False,
            mensaje="El texto a copiar debe ser una cadena válida.",
            evidencia={"fuente": fuente_out, "error": "tipo_invalido"},
            estado=EstadoResultado.FAILURE,
        )
    if "\x00" in texto:
        return Resultado(
            ok=False,
            mensaje="No puedo copiar texto que contiene bytes nulos.",
            evidencia={"fuente": fuente_out, "error": "bytes_nulos"},
            estado=EstadoResultado.FAILURE,
        )
    if not texto.strip():
        return Resultado(
            ok=False,
            mensaje="No hay texto para copiar.",
            evidencia={"fuente": fuente_out, "error": "texto_vacio"},
            estado=EstadoResultado.FAILURE,
        )
    if len(texto) > MAX_CHARS_COPIAR_PORTAPAPELES:
        return Resultado(
            ok=False,
            mensaje=(
                f"El texto supera el límite permitido de {MAX_CHARS_COPIAR_PORTAPAPELES} caracteres."
            ),
            evidencia={
                "fuente": fuente_out,
                "error": "excede_max_chars",
                "caracteres": len(texto),
            },
            estado=EstadoResultado.FAILURE,
        )

    datos_bytes = texto.encode("utf-8")
    if len(datos_bytes) > MAX_BYTES_COPIAR_PORTAPAPELES:
        return Resultado(
            ok=False,
            mensaje=(
                f"El texto supera el límite permitido de {MAX_BYTES_COPIAR_PORTAPAPELES} bytes."
            ),
            evidencia={
                "fuente": fuente_out,
                "error": "excede_max_bytes",
                "bytes": len(datos_bytes),
            },
            estado=EstadoResultado.FAILURE,
        )

    resolver = which_fn or shutil.which
    if runner is None:
        if not resolver("wl-copy"):
            return Resultado(
                ok=False,
                mensaje=f"No pude copiar al {destino} porque falta wl-copy.",
                evidencia={"fuente": fuente_out, "error": "wl_copy_no_disponible"},
                estado=EstadoResultado.FAILURE,
            )
        run_fn = subprocess.run
    else:
        run_fn = runner

    cmd = ["wl-copy", "--type", "text/plain;charset=utf-8"]
    if primaria:
        cmd.append("--primary")

    try:
        proc = run_fn(
            cmd,
            input=datos_bytes,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            timeout=TIMEOUT_WL_COPY_S,
        )
    except FileNotFoundError:
        return Resultado(
            ok=False,
            mensaje=f"No pude copiar al {destino} porque falta wl-copy.",
            evidencia={"fuente": fuente_out, "error": "wl_copy_no_disponible"},
            estado=EstadoResultado.FAILURE,
        )
    except subprocess.TimeoutExpired:
        return Resultado(
            ok=False,
            mensaje=f"Se agotó el tiempo copiando al {destino}.",
            evidencia={"fuente": fuente_out, "error": "timeout"},
            estado=EstadoResultado.FAILURE,
        )
    except (OSError, ValueError) as exc:
        return Resultado(
            ok=False,
            mensaje=f"No pude copiar al {destino}: {type(exc).__name__}.",
            evidencia={"fuente": fuente_out, "error": "error_ejecucion"},
            estado=EstadoResultado.FAILURE,
        )

    rc = getattr(proc, "returncode", 1)
    if rc != 0:
        return Resultado(
            ok=False,
            mensaje=f"No pude copiar al {destino} (código {rc}).",
            evidencia={"fuente": fuente_out, "error": "returncode_no_cero", "returncode": rc},
            estado=EstadoResultado.FAILURE,
        )

    verificado = False
    if verificar:
        leido: Optional[dict[str, Any]] = None
        if verificador_fn is not None:
            try:
                leido = verificador_fn(
                    max_chars=min(len(texto), MAX_CHARS_COPIAR_PORTAPAPELES),
                    fuente="primaria" if primaria else "portapapeles",
                )
            except Exception:
                leido = None
        elif runner is not None or resolver("wl-paste"):
            # En wl-clipboard, --no-newline evita añadir un \n espurio y preserva
            # los bytes exactos tanto con \n final como sin \n final.
            leido = leer_portapapeles(
                max_chars=len(texto),
                fuente="primaria" if primaria else "portapapeles",
                max_chars_cap=MAX_CHARS_COPIAR_PORTAPAPELES,
                no_newline=True,
                runner=runner,
                which_fn=which_fn,
            )

        if isinstance(leido, dict) and leido.get("disponible"):
            leido_txt = leido.get("texto")
            if leido_txt == texto:
                verificado = True
            else:
                return Resultado(
                    ok=False,
                    mensaje="No pude confirmar el texto copiado porque el contenido actual no coincide.",
                    evidencia={
                        "fuente": fuente_out,
                        "caracteres": len(texto),
                        "bytes": len(datos_bytes),
                        "verificado": False,
                    },
                    estado=EstadoResultado.FAILURE,
                )

    mensaje_ok = (
        f"Texto copiado al {destino} ({len(texto)} caracteres). Listo para pegar."
        if verificado
        else f"Texto copiado al {destino} ({len(texto)} caracteres), sin verificación posterior. Listo para pegar."
    )
    return Resultado(
        ok=True,
        mensaje=mensaje_ok,
        evidencia={
            "fuente": fuente_out,
            "caracteres": len(texto),
            "bytes": len(datos_bytes),
            "verificado": verificado,
        },
        estado=EstadoResultado.SUCCESS,
    )


_REGLA_FUENTES_ESCRITORIO = (
    "Prioridad de fuentes: si el usuario dice 'lo que tengo seleccionado', "
    "'seleccionado' o 'subrayado', usa Selección primaria (aunque exista texto "
    "previo en Portapapeles); si dice 'copiado' o 'portapapeles', usa Portapapeles."
)


def leer_contexto_escritorio(
    incluir_portapapeles: bool = True,
    max_chars_portapapeles: int = MAX_CHARS_PORTAPAPELES,
    incluir_seleccion_primaria: bool = True,
    *,
    ventana_fn: Optional[Callable[[], Optional[dict[str, Any]]]] = None,
    runner: Optional[Callable[..., Any]] = None,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> Resultado:
    """Obtiene ventana activa de Hyprland y opcionalmente portapapeles y/o selección primaria."""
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
            fuente="portapapeles",
            runner=runner,
            which_fn=which_fn,
        )

    seleccion_primaria: Optional[dict[str, Any]] = None
    if incluir_seleccion_primaria:
        seleccion_primaria = leer_portapapeles(
            max_chars=max_chars_portapapeles,
            fuente="primaria",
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

    if incluir_seleccion_primaria and seleccion_primaria is not None:
        if seleccion_primaria["disponible"] and seleccion_primaria["texto"]:
            aviso_trunc = " (recortado)" if seleccion_primaria["truncado"] else ""
            partes.append(f"Selección primaria{aviso_trunc}: {seleccion_primaria['texto']}")
        elif seleccion_primaria["motivo"] == "contenido_no_textual":
            partes.append("La selección primaria no contiene texto.")
        elif seleccion_primaria["motivo"] == "wl_paste_no_disponible":
            partes.append("La selección primaria no está disponible (falta wl-paste).")
        elif seleccion_primaria["motivo"] == "portapapeles_vacio_o_error":
            partes.append("No hay texto seleccionado en la selección primaria.")
        else:
            partes.append("No pude leer texto de la selección primaria.")

    regla_fuentes = _REGLA_FUENTES_ESCRITORIO if (incluir_portapapeles and incluir_seleccion_primaria) else None
    if regla_fuentes is not None:
        partes.append(regla_fuentes)

    seleccion_primaria_activa = bool(
        seleccion_primaria
        and seleccion_primaria.get("disponible")
        and seleccion_primaria.get("texto")
    )

    return Resultado(
        ok=True,
        mensaje=" ".join(partes),
        evidencia={
            "ventana": ventana,
            "portapapeles": portapapeles,
            "seleccion_primaria": seleccion_primaria,
            "regla_fuentes": regla_fuentes,
            "seleccion_primaria_activa": seleccion_primaria_activa,
        },
        estado=EstadoResultado.SUCCESS,
    )
