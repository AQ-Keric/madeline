"""Orquestación determinista de escenas de escritorio con reversibilidad (U-5.4)."""

from __future__ import annotations

import json
import subprocess
import time
from typing import Any, Callable, Mapping, Optional

try:
    from resultado import EstadoResultado, Resultado
    from services import audio as _audio_mod
    from services import hyprland as _hyprland_mod
    from services import musica_aeri as _aeri_mod
    from services.resource_manager import obtener_resource_manager
    from tools.recibos import GestorRecibos, ReciboReversible, gestor_recibos
except ModuleNotFoundError as error:
    if error.name not in ("resultado", "services", "tools"):
        raise
    from server.resultado import EstadoResultado, Resultado
    from server.services import audio as _audio_mod
    from server.services import hyprland as _hyprland_mod
    from server.services import musica_aeri as _aeri_mod
    from server.services.resource_manager import obtener_resource_manager
    from server.tools.recibos import GestorRecibos, ReciboReversible, gestor_recibos


ESCENAS_CONFIG: dict[str, dict[str, Any]] = {
    "modo estudio": {
        "perfil": "ESTUDIO",
        "workspace": 2,
        "volumen": 35,
        "apps": (("code", 2), ("zen", 2), ("ytm-rs", 3)),
        "aeri": {"accion": "musica", "consulta": "lofi study", "tipo": "animo"},
        "apps_cerrar": ("steam", "vesktop"),
    },
    "modo juego": {
        "perfil": "JUEGO",
        "workspace": 4,
        "volumen": 60,
        "apps": (("steam", 4),),
        "aeri": {"accion": "pausar_si_suena"},
        "apps_cerrar": ("code", "zen"),
    },
    "modo trabajo": {
        "perfil": "TRABAJO",
        "workspace": 1,
        "volumen": 40,
        "apps": (("code", 1), ("zen", 1), ("vesktop", 2)),
        "aeri": {"accion": "ninguna"},
        "apps_cerrar": ("steam",),
    },
    "modo descanso": {
        "perfil": "DESCANSO",
        "workspace": 3,
        "volumen": 30,
        "apps": (("ytm-rs", 3),),
        "aeri": {"accion": "musica", "consulta": "chill ambient", "tipo": "animo"},
        "apps_cerrar": ("code",),
    },
}

_ALIASES_ESCENAS: dict[str, str] = {
    "estudio": "modo estudio",
    "modo estudio": "modo estudio",
    "modo_estudio": "modo estudio",
    "juego": "modo juego",
    "modo juego": "modo juego",
    "modo_juego": "modo juego",
    "trabajo": "modo trabajo",
    "modo trabajo": "modo trabajo",
    "modo_trabajo": "modo trabajo",
    "descanso": "modo descanso",
    "modo descanso": "modo descanso",
    "modo_descanso": "modo descanso",
}


def normalizar_nombre_escena(escena: str) -> Optional[str]:
    """Normaliza el nombre o alias de una escena soportada."""
    clave = (escena or "").strip().lower().replace("-", " ")
    return _ALIASES_ESCENAS.get(clave)


def verificar_confirmacion_escena(args: Mapping[str, Any]) -> tuple[bool, str]:
    """Exige confirmación F-01 cuando la variante de escena requiere cerrar aplicaciones."""
    if bool(args.get("cerrar_distracciones", False)):
        escena = normalizar_nombre_escena(str(args.get("escena", ""))) or str(args.get("escena", "la escena"))
        return True, f"Activar '{escena}' cerrando aplicaciones abiertas requiere confirmación F-01."
    return False, ""


def _leer_estado_aeri(aeri_mod: Any) -> dict[str, Any]:
    """Lee el estado de reproducción actual de Aeri de forma defensiva."""
    try:
        res = aeri_mod.ejecutar_comando_aeri("snapshot")
        if getattr(res, "ok", False) and isinstance(getattr(res, "evidencia", None), Mapping):
            snap = res.evidencia.get("snapshot")
            if isinstance(snap, Mapping):
                return {"playing": bool(snap.get("playing", False)), "disponible": True}
            status_txt = str(res.evidencia.get("status", "")).strip().lower()
            if status_txt:
                return {"playing": status_txt == "playing", "disponible": True}
    except Exception:
        pass
    return {"playing": False, "disponible": False}


def _leer_volumen_actual(aud_mod: Any) -> Optional[int]:
    """Lee el volumen actual del sistema de forma defensiva (0..100 o None)."""
    fn = getattr(aud_mod, "obtener_volumen", None)
    if not callable(fn):
        return None
    try:
        val = fn()
    except Exception:
        return None
    if isinstance(val, bool) or not isinstance(val, int):
        return None
    return max(0, min(100, val))


def _respuesta_audio_ok(res_audio: Any) -> bool:
    """Determina si la respuesta de ajustar_volumen refleja éxito real."""
    if getattr(res_audio, "ok", True) is False:
        return False
    txt = str(res_audio).strip().lower()
    if txt.startswith(("error", "pucha", "no pude", "acción no reconocida", "accion no reconocida")):
        return False
    return True


_PROCESOS_PROTEGIDOS: frozenset[str] = frozenset({
    "systemd", "hyprland", "waybar", "pipewire", "wireplumber", "dbus",
    "madeline", "python", "python3", "bash", "sh", "sshd", "login", "init",
    "systemd-journald", "systemd-udevd", "polkitd", "dunst", "mako",
})

_PROCESOS_CIERRE_ESCENA: dict[str, tuple[str, ...]] = {
    "zen": ("zen", "zen-browser", "zen-bin"),
    "zen-browser": ("zen", "zen-browser", "zen-bin"),
    "code": ("code",),
    "steam": ("steam",),
    "vesktop": ("vesktop",),
    "ytm-rs": ("ytm-rs",),
}

_COMANDOS_LANZAMIENTO_APP: dict[str, str] = {
    "zen": "zen-browser",
}


def _cerrar_app_por_clase(clase: str) -> bool:
    """Cierra procesos asociados a una clase de aplicación sin usar shell=True."""
    clave = (clase or "").strip().lower()
    if not clave:
        return False
    procesos = _PROCESOS_CIERRE_ESCENA.get(clave, (clave,))
    cerrado = False
    for proc in procesos:
        if proc.lower() in _PROCESOS_PROTEGIDOS:
            continue
        try:
            res = subprocess.run(["pkill", "-i", "-x", proc], stderr=subprocess.DEVNULL)
            if res.returncode == 0:
                cerrado = True
        except Exception:
            continue
    return cerrado


def activar_escena(
    escena: str,
    *,
    cerrar_distracciones: bool = False,
    _confirmado_f01: bool = False,
    resource_manager: Any = None,
    recibos: Optional[GestorRecibos] = None,
    _hyprland: Any = None,
    _audio: Any = None,
    _aeri: Any = None,
    _cerrar_app_fn: Optional[Callable[[str], Any]] = None,
    _espera_ventana_s: float = 0.2,
    _intentos_ventana: int = 4,
    _sleep_fn: Optional[Callable[[float], None]] = None,
) -> Resultado:
    """Activa una escena determinista (sin LLM) y registra un recibo reversible."""
    escena_norm = normalizar_nombre_escena(escena)
    if escena_norm is None:
        return Resultado(
            ok=False,
            mensaje=f"No reconozco la escena '{escena}'. Opciones: modo estudio, modo juego, modo trabajo, modo descanso.",
            evidencia={"escena": escena, "valida": False},
            estado=EstadoResultado.FAILURE,
        )

    if cerrar_distracciones and not _confirmado_f01:
        return Resultado(
            ok=False,
            mensaje=f"Para activar '{escena_norm}' cerrando aplicaciones abiertas necesito tu confirmación.",
            evidencia={"escena": escena_norm, "requiere_confirmacion": True, "nivel": "sensible_f01"},
            estado=EstadoResultado.NEEDS_CONFIRMATION,
        )

    cfg = ESCENAS_CONFIG[escena_norm]
    rm = resource_manager if resource_manager is not None else obtener_resource_manager()
    gestor = recibos if recibos is not None else gestor_recibos
    hp = _hyprland if _hyprland is not None else _hyprland_mod
    aud = _audio if _audio is not None else _audio_mod
    aeri = _aeri if _aeri is not None else _aeri_mod

    # 1. Capturar instantánea previa para reversibilidad
    perfil_previo = rm.obtener_perfil()
    workspace_previo = hp.obtener_escritorio_activo()
    aeri_previo = _leer_estado_aeri(aeri)
    aeri_cfg = cfg.get("aeri", {})
    aeri_accion = aeri_cfg.get("accion", "ninguna")
    snapshot_previo = {
        "perfil": perfil_previo,
        "workspace": workspace_previo,
        "volumen": _leer_volumen_actual(aud),
        "aeri": aeri_previo,
        "aeri_accion": aeri_accion,
    }

    # 2. Fijar perfil de ResourceManager (invalida TTLs internos)
    rm.fijar_perfil(cfg["perfil"])

    # 3. Cierre opcional de distracciones (solo bajo confirmación F-01)
    apps_cerradas: list[str] = []
    if cerrar_distracciones:
        cerrar_fn = _cerrar_app_fn if _cerrar_app_fn is not None else _cerrar_app_por_clase
        for clase_cierre in cfg.get("apps_cerrar", ()):
            if cerrar_fn(clase_cierre):
                apps_cerradas.append(clase_cierre)

    # 4. Cambiar al escritorio objetivo antes de lanzar apps nuevas
    ws_objetivo = cfg["workspace"]
    hp.cambiar_escritorio(ws_objetivo)

    # 5. Reutilizar ventanas abiertas sin duplicar apps
    ventanas_gestionadas: list[dict[str, Any]] = []
    for clase_app, ws_destino in cfg.get("apps", ()):
        abiertas = hp.buscar_ventanas_por_clase(clase_app)
        if abiertas:
            for win in abiertas:
                addr = win.get("address") if isinstance(win, Mapping) else None
                movida = hp.mover_ventana_por_address(addr, ws_destino) if addr else False
                ventanas_gestionadas.append({
                    "clase": clase_app,
                    "reutilizada": True,
                    "address": addr,
                    "workspace": ws_destino,
                    "movida": bool(movida),
                })
        else:
            lanzada_ahora = False
            if clase_app == "ytm-rs":
                # Evitar doble arranque cuando Aeri iniciará reproducción en el paso 7.
                if aeri_accion != "musica" or aeri_previo.get("playing"):
                    res_ini_aeri = aeri.iniciar_aeri()
                    lanzada_ahora = getattr(res_ini_aeri, "ok", True) is not False
            else:
                cmd_lanzar = _COMANDOS_LANZAMIENTO_APP.get(clase_app, clase_app)
                hp.lanzar_app(cmd_lanzar)
                lanzada_ahora = True

            addr_nueva = None
            movida_nueva = False
            if lanzada_ahora:
                sleep_fn = _sleep_fn if _sleep_fn is not None else time.sleep
                intentos = max(1, int(_intentos_ventana))
                for intento in range(intentos):
                    recien = hp.buscar_ventanas_por_clase(clase_app)
                    if recien:
                        primera = recien[0]
                        addr_nueva = primera.get("address") if isinstance(primera, Mapping) else None
                        if addr_nueva:
                            movida_nueva = bool(hp.mover_ventana_por_address(addr_nueva, ws_destino))
                        break
                    if intento < intentos - 1:
                        sleep_fn(_espera_ventana_s)

            ventanas_gestionadas.append({
                "clase": clase_app,
                "reutilizada": False,
                "address": addr_nueva,
                "workspace": ws_destino,
                "movida": movida_nueva,
            })

    # Verificar escritorio objetivo tras gestionar ventanas
    fallos: list[str] = []
    hp.cambiar_escritorio(ws_objetivo)
    ws_verificado, ws_actual = hp.verificar_escritorio_activo(ws_objetivo)
    if not ws_verificado:
        fallos.append("escritorio")

    # 6. Ajustar volumen
    volumen_msg = ""
    if cfg.get("volumen") is not None:
        res_vol = aud.ajustar_volumen("setear", porcentaje=int(cfg["volumen"]))
        volumen_msg = str(res_vol)
        if not _respuesta_audio_ok(res_vol):
            fallos.append("volumen")

    # 7. Coordinar Aeri según escena
    aeri_resultado: Optional[str] = None
    if aeri_accion == "pausar_si_suena" and aeri_previo.get("playing"):
        res_aeri = aeri.ejecutar_comando_aeri("toggle")
        aeri_resultado = str(res_aeri)
        if getattr(res_aeri, "ok", True) is False:
            fallos.append("aeri")
    elif aeri_accion == "musica" and not aeri_previo.get("playing"):
        res_aeri = aeri.reproducir_musica_aeri(
            consulta=aeri_cfg.get("consulta", ""),
            tipo=aeri_cfg.get("tipo", "animo"),
        )
        aeri_resultado = str(res_aeri)
        if getattr(res_aeri, "ok", True) is False:
            fallos.append("aeri")

    recibo = gestor.registrar(
        accion=f"escena:{escena_norm}",
        origen=json.dumps(snapshot_previo, ensure_ascii=False),
        destino=escena_norm,
    )

    evidencia = {
        "escena": escena_norm,
        "perfil": cfg["perfil"],
        "workspace": ws_objetivo,
        "workspace_verificado": bool(ws_verificado),
        "workspace_actual": ws_actual,
        "ventanas": ventanas_gestionadas,
        "apps_cerradas": apps_cerradas,
        "volumen": volumen_msg,
        "aeri": aeri_resultado,
        "recibo_id": recibo.recibo_id,
        "parcial": bool(fallos),
        "fallos": fallos,
    }
    if fallos:
        return Resultado(
            ok=False,
            mensaje=f"Error: la escena '{escena_norm}' se aplicó de forma parcial con fallos en: {', '.join(fallos)}.",
            evidencia=evidencia,
            estado=EstadoResultado.FAILURE,
        )

    return Resultado(
        ok=True,
        mensaje=f"Escena '{escena_norm}' activada (perfil {cfg['perfil']}, escritorio {ws_objetivo}).",
        evidencia=evidencia,
        estado=EstadoResultado.SUCCESS,
    )


def deshacer_escena(
    recibo_id: Optional[str] = None,
    *,
    resource_manager: Any = None,
    recibos: Optional[GestorRecibos] = None,
    _hyprland: Any = None,
    _audio: Any = None,
    _aeri: Any = None,
) -> Resultado:
    """Revierte la última escena activada usando GestorRecibos."""
    rm = resource_manager if resource_manager is not None else obtener_resource_manager()
    gestor = recibos if recibos is not None else gestor_recibos
    hp = _hyprland if _hyprland is not None else _hyprland_mod
    aud = _audio if _audio is not None else _audio_mod
    aeri = _aeri if _aeri is not None else _aeri_mod

    if recibo_id is None:
        candidato = gestor.obtener(prefijo_accion="escena:")
        if candidato is None:
            return Resultado(
                ok=False,
                mensaje="No hay ninguna escena reciente para deshacer.",
                evidencia={"tipo_error": "recibo_no_encontrado"},
                estado=EstadoResultado.FAILURE,
            )
        recibo_id = candidato.recibo_id

    def _revertir(recibo: ReciboReversible) -> Resultado:
        if not recibo.accion.startswith("escena:"):
            return Resultado(
                ok=False,
                mensaje=f"El recibo '{recibo.recibo_id}' no corresponde a una escena.",
                evidencia={"recibo_id": recibo.recibo_id, "accion": recibo.accion},
                estado=EstadoResultado.FAILURE,
            )

        try:
            previo = json.loads(recibo.origen)
        except Exception as exc:
            return Resultado(
                ok=False,
                mensaje=f"No pude leer la instantánea previa de la escena: {exc}",
                evidencia={"recibo_id": recibo.recibo_id, "error": str(exc)},
                estado=EstadoResultado.FAILURE,
            )

        perfil_previo = previo.get("perfil") or "DEFAULT"
        rm.fijar_perfil(perfil_previo)

        ws_previo = previo.get("workspace")
        ws_ok = True
        if ws_previo is not None:
            hp.cambiar_escritorio(ws_previo)
            ws_ok, _ = hp.verificar_escritorio_activo(ws_previo)

        vol_raw = previo.get("volumen")
        vol_previo: Optional[int] = None
        vol_ok = True
        if not isinstance(vol_raw, bool) and isinstance(vol_raw, int) and 0 <= vol_raw <= 100:
            vol_previo = vol_raw
            res_vol_undo = aud.ajustar_volumen("setear", porcentaje=vol_previo)
            vol_ok = _respuesta_audio_ok(res_vol_undo)

        aeri_previo = previo.get("aeri") or {}
        aeri_restaurado = "sin_cambios"
        if aeri_previo.get("disponible"):
            actual_aeri = _leer_estado_aeri(aeri)
            if actual_aeri.get("disponible"):
                if bool(actual_aeri.get("playing")) != bool(aeri_previo.get("playing")):
                    res_toggle = aeri.ejecutar_comando_aeri("toggle")
                    aeri_restaurado = "error" if getattr(res_toggle, "ok", True) is False else "toggle_enviado"
            else:
                aeri_restaurado = "omitido_no_disponible"
        elif previo.get("aeri_accion") == "musica":
            actual_aeri = _leer_estado_aeri(aeri)
            if actual_aeri.get("disponible") and actual_aeri.get("playing"):
                res_toggle = aeri.ejecutar_comando_aeri("toggle")
                aeri_restaurado = "error" if getattr(res_toggle, "ok", True) is False else "toggle_enviado"
            elif not actual_aeri.get("disponible"):
                aeri_restaurado = "omitido_no_disponible"

        fallos_undo: list[str] = []
        if not ws_ok:
            fallos_undo.append("escritorio")
        if not vol_ok:
            fallos_undo.append("volumen")
        if aeri_restaurado == "error":
            fallos_undo.append("aeri")

        evidencia_undo = {
            "recibo_id": recibo.recibo_id,
            "escena_revertida": recibo.destino,
            "perfil_restaurado": perfil_previo,
            "workspace_restaurado": ws_previo,
            "workspace_verificado": bool(ws_ok),
            "volumen_restaurado": vol_previo,
            "volumen_ok": bool(vol_ok),
            "aeri_restaurado": aeri_restaurado,
            "parcial": bool(fallos_undo),
            "fallos": fallos_undo,
        }
        if fallos_undo:
            return Resultado(
                ok=False,
                mensaje=(
                    f"Error: la escena '{recibo.destino}' se revirtió de forma parcial "
                    f"con fallos en: {', '.join(fallos_undo)}."
                ),
                evidencia=evidencia_undo,
                estado=EstadoResultado.FAILURE,
            )

        return Resultado(
            ok=True,
            mensaje=f"Escena '{recibo.destino}' revertida (perfil {perfil_previo}).",
            evidencia=evidencia_undo,
            estado=EstadoResultado.SUCCESS,
        )

    return gestor.consumir_y_revertir(recibo_id, _revertir)
