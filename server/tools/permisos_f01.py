"""Gestión unificada de confirmaciones destructivas F-01 (HTTP y voz/chat)."""

from __future__ import annotations

import json
import secrets
import threading
import time
from typing import Any, Callable, Optional

try:
    from resultado import EstadoResultado, Resultado
except ModuleNotFoundError as error:
    if error.name != "resultado":
        raise
    from server.resultado import EstadoResultado, Resultado

TTL_CONFIRMACION_F01_S: float = 30.0
MAX_CONFIRMACIONES_F01_ACTIVAS: int = 64


def args_canonicos(args: dict[str, Any]) -> str:
    """Serialización JSON canónica y determinista de argumentos de una tool."""
    return json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def mensaje_confirmacion_http(tool: str, args: dict[str, Any]) -> str:
    """Mensaje breve para respuestas HTTP 409 de confirmación F-01."""
    if tool == "control_energia":
        if args.get("accion") == "apagar":
            return "¿Apago el PC?"
        return "¿Reinicio el PC?"
    if tool == "cerrar_todo":
        return "¿Cierro el navegador y los juegos?"
    if tool == "cerrar_aplicacion":
        return f"¿Cierro {args.get('app_name', 'la aplicación')}?"
    if tool == "abrir_archivo":
        return f"¿Confirmas que quieres abrir el ejecutable/script {args.get('ruta', '')}?"
    return "¿Confirmas esta acción?"


def mensaje_confirmacion_voz(tool: str, args: dict[str, Any], motivo: str = "") -> str:
    """Mensaje natural hablado para confirmación F-01 en chat/voz."""
    if tool == "control_energia":
        verbo = "apagar" if args.get("accion") == "apagar" else "reiniciar"
        return f"¿Confirmas que quieres {verbo} el sistema, Keric? Di 'sí' para seguir."
    if tool == "cerrar_todo":
        return "¿Confirmas que quieres cerrar el navegador y los juegos, Keric? Di 'sí' para seguir."
    if tool == "cerrar_aplicacion":
        app = args.get("app_name", "la aplicación")
        return f"¿Confirmas que quieres cerrar {app}, Keric? Di 'sí' para seguir."
    if tool == "abrir_archivo":
        ruta = args.get("ruta", "")
        detalle = f" ({motivo})" if motivo else ""
        return (
            f"El archivo {ruta} es un ejecutable o script{detalle}. "
            "¿Confirmas que quieres abrirlo, Keric? Di 'sí' para seguir."
        )
    detalle = f" ({motivo})" if motivo else ""
    return f"¿Confirmas que quieres ejecutar {tool}{detalle}, Keric? Di 'sí' para seguir."


class GestorConfirmacionesF01:
    """Almacén en memoria thread-safe de challenges F-01 con nonce de un solo uso."""

    def __init__(
        self,
        *,
        ttl_s: float = TTL_CONFIRMACION_F01_S,
        max_activas: int = MAX_CONFIRMACIONES_F01_ACTIVAS,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_s = float(ttl_s)
        self._max_activas = int(max_activas)
        self._reloj = reloj
        self._lock = threading.Lock()
        self._confirmaciones: dict[str, dict[str, Any]] = {}

    def _purgar_expiradas(self, ahora: float) -> None:
        """Purga confirmaciones expiradas. Requiere self._lock adquirido."""
        expiradas = [
            nonce
            for nonce, entrada in self._confirmaciones.items()
            if ahora > entrada["expira_en"]
        ]
        for nonce in expiradas:
            self._confirmaciones.pop(nonce, None)

    def emitir_challenge(
        self,
        tool: str,
        args: dict[str, Any],
        *,
        ahora: Optional[float] = None,
    ) -> dict[str, Any]:
        """Emite un nonce F-01 vinculado a tool y argumentos canónicos."""
        args_canon = args_canonicos(args)
        with self._lock:
            ahora_eff = self._reloj() if ahora is None else float(ahora)
            self._purgar_expiradas(ahora_eff)
            if len(self._confirmaciones) >= self._max_activas:
                mas_antiguo = min(
                    self._confirmaciones,
                    key=lambda n: self._confirmaciones[n]["expira_en"],
                )
                self._confirmaciones.pop(mas_antiguo, None)
            nonce = secrets.token_urlsafe(24)
            self._confirmaciones[nonce] = {
                "tool": tool,
                "args_canon": args_canon,
                "expira_en": ahora_eff + self._ttl_s,
            }
        return {
            "detail": "Esta acción destructiva requiere confirmación en el servidor.",
            "requiere_confirmacion": True,
            "confirmacion_id": nonce,
            "expira_en_s": int(self._ttl_s),
            "mensaje_confirmacion": mensaje_confirmacion_http(tool, args),
        }

    def consumir_challenge(
        self,
        confirmacion_id: Optional[str],
        tool: str,
        args: dict[str, Any],
        *,
        ahora: Optional[float] = None,
    ) -> bool:
        """Consume atómicamente un nonce; cualquier uso (válido o inválido) lo quema."""
        args_canon = args_canonicos(args)
        with self._lock:
            ahora_eff = self._reloj() if ahora is None else float(ahora)
            self._purgar_expiradas(ahora_eff)
            entrada = self._confirmaciones.pop(confirmacion_id, None) if confirmacion_id else None
        return bool(
            confirmacion_id
            and entrada is not None
            and ahora_eff <= entrada["expira_en"]
            and entrada["tool"] == tool
            and entrada["args_canon"] == args_canon
        )

    def limpiar(self) -> None:
        """Elimina todas las confirmaciones pendientes."""
        with self._lock:
            self._confirmaciones.clear()


gestor_f01_http = GestorConfirmacionesF01()


def solicitar_confirmacion_conversacional(
    gestor_estado: Any,
    origen: str,
    tool: str,
    args: dict[str, Any],
    *,
    comando_confirmado: Optional[str] = None,
    motivo: str = "",
) -> Resultado:
    """Registra una confirmación pendiente conversacional y devuelve NEEDS_CONFIRMATION."""
    cmd = comando_confirmado if comando_confirmado is not None else ("energia" if tool == "control_energia" else tool)
    gestor_estado.fijar_confirmacion(
        origen,
        comando=cmd,
        args=args,
        motivo=motivo,
    )
    return Resultado(
        ok=False,
        mensaje=mensaje_confirmacion_voz(tool, args, motivo=motivo),
        evidencia={"requiere_confirmacion": True, "tool": tool, "motivo": motivo},
        estado=EstadoResultado.NEEDS_CONFIRMATION,
    )
