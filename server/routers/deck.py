"""Endpoints para el panel de Stream Deck en la app móvil."""

import json
import os
import secrets
import threading
import time
from typing import Any
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from core.models import AccionDeck

router = APIRouter(prefix="/deck", tags=["deck"])

import deck
import teclado_control
from services import hyprland, screen, system
import madeline_server as server

DECK_ACCIONES_DESTRUCTIVAS: frozenset[str] = frozenset({
    "control_energia",
    "cerrar_todo",
    "cerrar_aplicacion",
})
TTL_CONFIRMACION_DECK_S: float = 30.0
MAX_CONFIRMACIONES_DECK_ACTIVAS: int = 64
_LOCK_CONFIRMACIONES_DECK = threading.Lock()
_CONFIRMACIONES_DECK: dict[str, dict[str, Any]] = {}


def limpiar_confirmaciones_deck() -> None:
    """Elimina todas las confirmaciones pendientes del deck."""
    with _LOCK_CONFIRMACIONES_DECK:
        _CONFIRMACIONES_DECK.clear()


def _purgar_confirmaciones_expiradas(ahora: float) -> None:
    """Purga confirmaciones expiradas. Debe invocarse con _LOCK_CONFIRMACIONES_DECK adquirido."""
    expiradas = [
        nonce
        for nonce, entrada in _CONFIRMACIONES_DECK.items()
        if ahora > entrada["expira_en"]
    ]
    for nonce in expiradas:
        _CONFIRMACIONES_DECK.pop(nonce, None)


def _args_canonicos(args: dict[str, Any]) -> str:
    return json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _mensaje_confirmacion(tool: str, args: dict[str, Any]) -> str:
    if tool == "control_energia":
        if args.get("accion") == "apagar":
            return "¿Apago el PC?"
        return "¿Reinicio el PC?"
    if tool == "cerrar_todo":
        return "¿Cierro el navegador y los juegos?"
    if tool == "cerrar_aplicacion":
        return f"¿Cierro {args['app_name']}?"
    return "¿Confirmas esta acción?"


@router.get("/apps")
def deck_apps_endpoint():
    """Las apps de DICCIONARIO_APPS con su nombre para mostrar."""
    return {"apps": deck.catalogo(server.DICCIONARIO_APPS, server.COMANDOS_APERTURA)}


@router.get("/icono/{app_id}")
def deck_icono_endpoint(app_id: str):
    if app_id not in server.APPS_PERMITIDAS:
        raise HTTPException(status_code=404, detail="Esa app no está en la lista.")
    ruta = deck.icono_png(app_id, server.COMANDOS_APERTURA.get(app_id, app_id))
    if not ruta:
        raise HTTPException(status_code=404, detail="Esa app no tiene ícono.")
    return FileResponse(ruta, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


@router.get("/estado")
def deck_estado_endpoint():
    """Escritorios en uso, el activo, dispositivos Bluetooth y avatar."""
    escritorios, activo = hyprland.leer_escritorios()
    bluetooth = list({mac: nombre for nombre, mac in reversed(server.DISPOSITIVOS_BLUETOOTH.items())}.values())[::-1]
    return {
        "escritorios": escritorios,
        "activo": activo,
        "bluetooth": bluetooth,
        "avatar": os.path.exists(server.MARCA_AVATAR_ACTIVO),
    }


@router.post("/accion")
def deck_accion_endpoint(accion: AccionDeck):
    """Ejecuta una acción directa del deck sin llamar al LLM."""
    permitidos = server.DECK_ACCIONES.get(accion.tool)
    if permitidos is None:
        raise HTTPException(status_code=400, detail="Ese botón no existe.")
    if not set(accion.args) <= permitidos or not all(
        isinstance(v, (str, int)) and not isinstance(v, bool)
        for v in accion.args.values()
    ):
        raise HTTPException(status_code=400, detail="Argumentos inválidos para ese botón.")

    if accion.tool == "control_energia" and accion.args.get("accion") not in ("apagar", "reiniciar"):
        raise HTTPException(status_code=400, detail="Argumentos inválidos para ese botón.")
    if accion.tool == "cerrar_aplicacion":
        app_name = accion.args.get("app_name")
        if not isinstance(app_name, str) or not app_name.strip():
            raise HTTPException(status_code=400, detail="Argumentos inválidos para ese botón.")

    if accion.tool in DECK_ACCIONES_DESTRUCTIVAS:
        args_canon = _args_canonicos(accion.args)
        if accion.confirmacion_id is None:
            with _LOCK_CONFIRMACIONES_DECK:
                ahora = time.monotonic()
                _purgar_confirmaciones_expiradas(ahora)
                if len(_CONFIRMACIONES_DECK) >= MAX_CONFIRMACIONES_DECK_ACTIVAS:
                    mas_antiguo = min(
                        _CONFIRMACIONES_DECK,
                        key=lambda nonce: _CONFIRMACIONES_DECK[nonce]["expira_en"],
                    )
                    _CONFIRMACIONES_DECK.pop(mas_antiguo, None)
                nonce = secrets.token_urlsafe(24)
                _CONFIRMACIONES_DECK[nonce] = {
                    "tool": accion.tool,
                    "args_canon": args_canon,
                    "expira_en": ahora + TTL_CONFIRMACION_DECK_S,
                }
            return JSONResponse(
                status_code=409,
                content={
                    "detail": "Esta acción destructiva requiere confirmación en el servidor.",
                    "requiere_confirmacion": True,
                    "confirmacion_id": nonce,
                    "expira_en_s": int(TTL_CONFIRMACION_DECK_S),
                    "mensaje_confirmacion": _mensaje_confirmacion(accion.tool, accion.args),
                },
            )

        with _LOCK_CONFIRMACIONES_DECK:
            ahora = time.monotonic()
            _purgar_confirmaciones_expiradas(ahora)
            entrada = _CONFIRMACIONES_DECK.pop(accion.confirmacion_id, None)
        if (
            not accion.confirmacion_id
            or entrada is None
            or ahora > entrada["expira_en"]
            or entrada["tool"] != accion.tool
            or entrada["args_canon"] != args_canon
        ):
            raise HTTPException(
                status_code=409,
                detail="Confirmación inválida, expirada o ya utilizada.",
            )

    print(f"[🎛️ Deck] {accion.tool} {accion.args}")
    try:
        if accion.tool == "aplicar_tema_teclado":
            ok, msg = teclado_control.aplicar_tema(
                str(accion.args.get("tema", "")),
                brillo=int(accion.args["brillo"]) if "brillo" in accion.args else None,
                modelo_id=str(accion.args["modelo"]) if "modelo" in accion.args else None,
            )
            resultado = msg
        elif accion.tool == "apagar_teclado":
            ok, msg = teclado_control.apagar_luces()
            resultado = msg
        elif accion.tool == "control_energia":
            resultado = system.control_energia(**accion.args)
        else:
            funcion = server.TOOLS_FUNCIONES[accion.tool]
            resultado = funcion(**accion.args)
    except TypeError:
        raise HTTPException(status_code=400, detail="Faltan argumentos para ese botón.")

    image_path = None
    if str(resultado).startswith("CAPTURA_LISTA"):
        captura_id = getattr(resultado, "evidencia", {}).get("captura_id") or str(resultado).split(":", 1)[1]
        if screen.ruta_captura_disponible(captura_id):
            image_path = f"/captura/{captura_id}"
        resultado = "Captura lista."
    return {"response": str(resultado), "image_path": image_path}
