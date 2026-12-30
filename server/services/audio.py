"""Servicio de control de audio del sistema (pamixer/PipeWire) y reproducción multimedia (playerctl)."""

import json
import os
import re
import shutil
import subprocess
import time
from typing import Any, Callable, Optional
import unicodedata

try:
    from resultado import EstadoResultado, Resultado
except ModuleNotFoundError as error:
    if error.name != "resultado":
        raise
    from server.resultado import EstadoResultado, Resultado

TIMEOUT_AUDIO_S: float = 2.0
TIMEOUT_AUDIO_LISTAR_S: float = 2.5

_PATRON_SINK_NAME = re.compile(r"^[A-Za-z0-9._:@/-]{1,160}$")
_PATRON_ID_NUM = re.compile(r"^[0-9]{1,8}$")
_PATRON_WPCTL_VOL = re.compile(r"Volume:\s*([0-9]+(?:\.[0-9]+)?)")
_PATRON_WPCTL_SINK_LINE = re.compile(r"^\s*([*])?\s*([0-9]{1,8})\.\s+(.+?)(?:\s+\[vol:.*\])?\s*$")

_ALIASES_AUDIFONOS: frozenset[str] = frozenset({
    "audifono", "audifonos", "auricular", "auriculares", "cascos", "headset", "headphones", "buds",
})
_ALIASES_PARLANTES: frozenset[str] = frozenset({
    "parlante", "parlantes", "altavoz", "altavoces", "bocina", "bocinas", "speaker", "speakers",
})
_ALIASES_HDMI: frozenset[str] = frozenset({
    "hdmi", "monitor", "pantalla", "tv", "displayport",
})

_RE_AUDIFONOS = re.compile(r"headphone|headset|audifon|auricular|bluez|buds|earbud")
_RE_PARLANTES = re.compile(r"speaker|lineout|line-out|analog-stereo|parlante|altavoz")
_RE_EXCLUIR_PARLANTES = re.compile(r"headphone|headset|hdmi|bluez")
_RE_HDMI = re.compile(r"hdmi|displayport|dp-")


def _normalizar_audio(texto: str) -> str:
    nfkd = unicodedata.normalize("NFD", str(texto or "").lower())
    return "".join(c for c in nfkd if unicodedata.category(c) != "Mn").strip()


def _sink_name_valido(nombre: Any) -> bool:
    return (
        isinstance(nombre, str)
        and not nombre.startswith("-")
        and bool(_PATRON_SINK_NAME.fullmatch(nombre))
    )


def _id_num_valido(valor: Any) -> bool:
    texto = str(valor) if valor is not None else ""
    return isinstance(valor, (str, int)) and not isinstance(valor, bool) and bool(_PATRON_ID_NUM.fullmatch(texto))


def obtener_volumen() -> Optional[int]:
    """Obtiene el volumen actual del sistema (0..100) vía pamixer, o None si falla."""
    try:
        res = subprocess.run(
            ["pamixer", "--get-volume"],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if res.returncode != 0:
            return None
        valor = int((res.stdout or "").strip())
        return max(0, min(100, valor))
    except Exception:
        return None


def ajustar_volumen(accion: str, porcentaje: int = 10, aplicacion: str = None) -> str:
    """Ajusta el volumen del sistema o de Aeri (ytm-rs)."""
    if aplicacion:
        app_norm = str(aplicacion).strip().lower()
        if app_norm in ("aeri", "ytm-rs", "ytm_rs"):
            try:
                from services import musica_aeri
            except ModuleNotFoundError as error:
                if error.name not in ("services", "services.musica_aeri", "musica_aeri"):
                    raise
                from server.services import musica_aeri

            if accion == "setear":
                res = musica_aeri.ejecutar_comando_aeri(
                    "set_volume", valor=max(0, min(100, int(porcentaje)))
                )
            elif accion == "subir":
                res = musica_aeri.ejecutar_comando_aeri("volume_up")
            elif accion == "bajar":
                res = musica_aeri.ejecutar_comando_aeri("volume_down")
            elif accion == "mutear":
                res = musica_aeri.ejecutar_comando_aeri("set_volume", valor=0)
            else:
                return "Acción no reconocida."
            return res

        return (
            f"No puedo ajustar el volumen individual de '{aplicacion}' con pamixer; "
            "solo puedo ajustar el volumen general del sistema o el de Aeri."
        )

    try:
        if accion == "mutear":
            subprocess.run(["pamixer", "-t"], check=True)
            return "Volumen general muteado o desmuteado."

        elif accion == "setear":
            subprocess.run(
                ["pamixer", "--set-volume", str(porcentaje)],
                check=True,
            )
            return f"Volumen general fijado exactamente al {porcentaje}%."

        elif accion == "subir":
            subprocess.run(["pamixer", "-i", str(porcentaje)], check=True)
            return f"Volumen general subido un {porcentaje}%."

        elif accion == "bajar":
            subprocess.run(["pamixer", "-d", str(porcentaje)], check=True)
            return f"Volumen general bajado un {porcentaje}%."

        return "Acción no reconocida."

    except Exception as e:
        return f"Error ejecutando pamixer: {e}"


def hay_reproductor() -> bool:
    """Si hay algún reproductor (Spotify, YouTube en el navegador...)
    que playerctl pueda controlar."""
    resultado = subprocess.run(
        ["playerctl", "status"], capture_output=True, text=True
    )
    return resultado.returncode == 0


def info_cancion() -> str:
    """Obtiene el nombre de la canción y artista actual."""
    try:
        resultado = subprocess.check_output(
            [
                "playerctl",
                "metadata",
                "--format",
                "{{ artist }} - {{ title }}",
            ]
        ).decode("utf-8").strip()

        if resultado and resultado != "-":
            return f"Actualmente está sonando: {resultado}"

        return "Al parecer no hay ninguna canción reproduciéndose."

    except Exception as e:
        return f"Pucha, no pude leer la canción: {e}"


def control_multimedia(
    accion: str,
    hay_reproductor_fn: Optional[Callable[[], bool]] = None,
    abrir_radio_fn: Optional[Callable[[], str]] = None,
) -> str:
    """Controla la reproducción de música con soporte de callbacks opcionales."""
    acciones_validas = {
        "pausar": ["pause"],
        "reproducir": ["play"],
        "siguiente": ["next"],
        "anterior": ["previous"],
        "reiniciar": ["position", "0"],
    }

    comando = acciones_validas.get(accion.lower())

    if not comando:
        return f"Error: La acción '{accion}' no es válida. No se ejecutó nada."

    _hay = hay_reproductor_fn if hay_reproductor_fn is not None else hay_reproductor

    try:
        if accion.lower() == "anterior":
            subprocess.run(["playerctl", "previous"], check=True)
            time.sleep(0.1)
            subprocess.run(["playerctl", "previous"], check=True)
            return "Se saltó a la canción anterior con doble toque."

        if accion.lower() == "reproducir" and not _hay():
            if abrir_radio_fn is not None:
                return abrir_radio_fn()
            return "No hay ningún reproductor activo para reanudar."

        subprocess.run(["playerctl", *comando], check=True)
        return f"Se ejecutó la acción: {accion}."

    except Exception as e:
        return f"Pucha, no pude controlar la música: {e}"


# ------------------------------------------------------------
# PipeWire / PulseAudio (U-6.2): salidas de audio y micrófono
# ------------------------------------------------------------


def _parsear_salida_wpctl_sinks(salida: str) -> tuple[list[dict[str, Any]], Optional[str]]:
    salidas: list[dict[str, Any]] = []
    sink_defecto: Optional[str] = None
    en_audio = False
    en_sinks = False

    for linea_raw in (salida or "").splitlines():
        linea = linea_raw.replace("│", " ").replace("├", " ").replace("└", " ").replace("─", " ")
        stripped = linea.strip()
        if not stripped:
            if en_sinks:
                en_sinks = False
            continue
        if stripped in ("Audio", "Video", "Settings"):
            en_audio = (stripped == "Audio")
            en_sinks = False
            continue
        if en_audio and stripped.startswith("Sinks:"):
            en_sinks = True
            continue
        if en_sinks and (
            stripped.startswith("Sources:")
            or stripped.startswith("Sink endpoints:")
            or stripped.startswith("Source endpoints:")
            or stripped.startswith("Streams:")
            or stripped.startswith("Devices:")
            or stripped.startswith("Filters:")
        ):
            en_sinks = False
            continue
        if en_sinks:
            m = _PATRON_WPCTL_SINK_LINE.match(linea)
            if not m:
                continue
            es_def = m.group(1) == "*"
            sink_id = m.group(2).strip()
            desc = m.group(3).strip()
            if not _id_num_valido(sink_id):
                continue
            if es_def:
                sink_defecto = sink_id
            salidas.append({
                "name": "",
                "descripcion": desc[:160],
                "id": sink_id,
                "fuente_id": "pipewire",
                "por_defecto": es_def,
                "form_factor": "",
                "bus": "",
                "puerto_activo": "",
                "estado": "",
            })
    return salidas, sink_defecto


def _obtener_default_sink_pactl(run_fn: Callable[..., Any]) -> str:
    try:
        res = run_fn(
            ["pactl", "get-default-sink"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_AUDIO_S,
        )
        if getattr(res, "returncode", 1) == 0:
            cand = str(res.stdout or "").strip()
            if _sink_name_valido(cand):
                return cand
    except Exception:
        pass
    return ""


def _binario_disponible(
    nombre: str,
    *,
    runner: Optional[Callable[..., Any]],
    which_fn: Optional[Callable[[str], Optional[str]]],
) -> bool:
    if which_fn is not None:
        return bool(which_fn(nombre))
    if runner is not None:
        return True
    return bool(shutil.which(nombre))


def listar_salidas_audio(
    *,
    runner: Optional[Callable[..., Any]] = None,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> Resultado:
    """Lista salidas de audio activas (pactl JSON -> pactl short -> wpctl status)."""
    run_fn = runner or subprocess.run
    tiene_pactl = _binario_disponible("pactl", runner=runner, which_fn=which_fn)
    tiene_wpctl = _binario_disponible("wpctl", runner=runner, which_fn=which_fn)

    if not tiene_pactl and not tiene_wpctl:
        return Resultado(
            ok=False,
            mensaje="No encontré pactl ni wpctl disponibles para consultar salidas de audio.",
            evidencia={"salidas": [], "salida_actual": None, "error": "binarios_no_disponibles"},
            estado=EstadoResultado.FAILURE,
        )

    # 1) pactl -f json list sinks
    if tiene_pactl:
        try:
            res_json = run_fn(
                ["pactl", "-f", "json", "list", "sinks"],
                shell=False,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_AUDIO_LISTAR_S,
            )
            if getattr(res_json, "returncode", 1) == 0 and (res_json.stdout or "").strip():
                datos = json.loads(res_json.stdout)
                if isinstance(datos, list) and datos:
                    default_name = _obtener_default_sink_pactl(run_fn)
                    salidas: list[dict[str, Any]] = []
                    for item in datos:
                        if not isinstance(item, dict):
                            continue
                        name = str(item.get("name") or "").strip()
                        if not _sink_name_valido(name):
                            continue
                        props = item.get("properties") if isinstance(item.get("properties"), dict) else {}
                        obj_id = props.get("object.id")
                        sink_id = str(obj_id) if _id_num_valido(obj_id) else None
                        desc = str(
                            item.get("description")
                            or props.get("device.description")
                            or name
                        ).strip()
                        salidas.append({
                            "name": name,
                            "descripcion": desc[:160],
                            "id": sink_id,
                            "fuente_id": "pipewire" if sink_id is not None else "",
                            "por_defecto": (name == default_name) if default_name else False,
                            "form_factor": str(props.get("device.form_factor") or "").strip().lower(),
                            "bus": str(props.get("device.bus") or "").strip().lower(),
                            "puerto_activo": str(item.get("active_port") or "").strip().lower(),
                            "estado": str(item.get("state") or "").strip().upper(),
                        })
                    if salidas:
                        actual = default_name or next((s["name"] for s in salidas if s["por_defecto"]), None)
                        resumen = ", ".join(
                            f"{s['descripcion']}{' (activa)' if s['por_defecto'] else ''}"
                            for s in salidas[:6]
                        )
                        return Resultado(
                            ok=True,
                            mensaje=f"Salidas de audio disponibles: {resumen}.",
                            evidencia={"salidas": salidas, "salida_actual": actual, "fuente": "pactl_json"},
                            estado=EstadoResultado.SUCCESS,
                        )
        except Exception:
            pass

        # 2) Fallback: pactl list short sinks
        try:
            res_short = run_fn(
                ["pactl", "list", "short", "sinks"],
                shell=False,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_AUDIO_LISTAR_S,
            )
            if getattr(res_short, "returncode", 1) == 0 and (res_short.stdout or "").strip():
                default_name = _obtener_default_sink_pactl(run_fn)
                salidas_short: list[dict[str, Any]] = []
                for linea in (res_short.stdout or "").splitlines():
                    partes = linea.strip().split("\t")
                    if len(partes) < 2:
                        partes = linea.strip().split()
                    if len(partes) < 2:
                        continue
                    id_raw, name = partes[0].strip(), partes[1].strip()
                    if not _sink_name_valido(name):
                        continue
                    sink_id = id_raw if _id_num_valido(id_raw) else None
                    estado = partes[-1].strip().upper() if len(partes) >= 5 else ""
                    salidas_short.append({
                        "name": name,
                        "descripcion": name[:160],
                        "id": sink_id,
                        "fuente_id": "pulse_index" if sink_id is not None else "",
                        "por_defecto": (name == default_name) if default_name else False,
                        "form_factor": "",
                        "bus": "",
                        "puerto_activo": "",
                        "estado": estado,
                    })
                if salidas_short:
                    actual = default_name or next((s["name"] for s in salidas_short if s["por_defecto"]), None)
                    resumen = ", ".join(
                        f"{s['descripcion']}{' (activa)' if s['por_defecto'] else ''}"
                        for s in salidas_short[:6]
                    )
                    return Resultado(
                        ok=True,
                        mensaje=f"Salidas de audio disponibles: {resumen}.",
                        evidencia={"salidas": salidas_short, "salida_actual": actual, "fuente": "pactl_short"},
                        estado=EstadoResultado.SUCCESS,
                    )
        except Exception:
            pass

    # 3) Fallback: wpctl status
    if tiene_wpctl:
        try:
            res_wp = run_fn(
                ["wpctl", "status"],
                shell=False,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_AUDIO_LISTAR_S,
            )
            if getattr(res_wp, "returncode", 1) == 0 and (res_wp.stdout or "").strip():
                salidas_wp, default_id = _parsear_salida_wpctl_sinks(res_wp.stdout)
                if salidas_wp:
                    resumen = ", ".join(
                        f"{s['descripcion']}{' (activa)' if s['por_defecto'] else ''}"
                        for s in salidas_wp[:6]
                    )
                    return Resultado(
                        ok=True,
                        mensaje=f"Salidas de audio disponibles: {resumen}.",
                        evidencia={"salidas": salidas_wp, "salida_actual": default_id, "fuente": "wpctl_status"},
                        estado=EstadoResultado.SUCCESS,
                    )
        except Exception:
            pass

    return Resultado(
        ok=False,
        mensaje="No pude obtener ninguna salida de audio disponible.",
        evidencia={"salidas": [], "salida_actual": None, "error": "sin_salidas"},
        estado=EstadoResultado.FAILURE,
    )


def _texto_busqueda_sink(sink: dict[str, Any]) -> str:
    return _normalizar_audio(
        f"{sink.get('name') or ''} {sink.get('descripcion') or ''} {sink.get('puerto_activo') or ''}"
    )


def _coincide_env_override(salidas: list[dict[str, Any]], valor_env: str) -> list[dict[str, Any]]:
    obj = valor_env.strip()
    if not obj or obj.startswith("-"):
        return []
    obj_norm = _normalizar_audio(obj)
    exactos = [
        s for s in salidas
        if _normalizar_audio(s.get("name") or "") == obj_norm
        or _normalizar_audio(s.get("descripcion") or "") == obj_norm
        or (s.get("id") and str(s["id"]) == obj)
    ]
    if exactos:
        return exactos
    return [s for s in salidas if obj_norm in _texto_busqueda_sink(s)]


def _seleccionar_sinks_destino(
    destino_norm: str,
    salidas: list[dict[str, Any]],
    get_env: Callable[[str], Optional[str]],
) -> list[dict[str, Any]]:
    if destino_norm in _ALIASES_AUDIFONOS:
        override = (get_env("MADELINE_AUDIO_SINK_AUDIFONOS") or "").strip()
        if override:
            return _coincide_env_override(salidas, override)
        return [
            s for s in salidas
            if s.get("form_factor") in ("headphone", "headset")
            or _RE_AUDIFONOS.search(_texto_busqueda_sink(s))
        ]

    if destino_norm in _ALIASES_PARLANTES:
        override = (get_env("MADELINE_AUDIO_SINK_PARLANTES") or "").strip()
        if override:
            return _coincide_env_override(salidas, override)
        return [
            s for s in salidas
            if not _RE_EXCLUIR_PARLANTES.search(_texto_busqueda_sink(s))
            and (
                s.get("form_factor") == "speaker"
                or _RE_PARLANTES.search(_texto_busqueda_sink(s))
            )
        ]

    if destino_norm in _ALIASES_HDMI:
        override = (get_env("MADELINE_AUDIO_SINK_HDMI") or "").strip()
        if override:
            return _coincide_env_override(salidas, override)
        return [s for s in salidas if _RE_HDMI.search(_texto_busqueda_sink(s))]

    exactos = [
        s for s in salidas
        if _normalizar_audio(s.get("name") or "") == destino_norm
        or _normalizar_audio(s.get("descripcion") or "") == destino_norm
    ]
    if exactos:
        return exactos
    return [s for s in salidas if destino_norm in _texto_busqueda_sink(s)]


def _consultar_sink_activo(
    *,
    usar_pactl: bool,
    runner: Optional[Callable[..., Any]],
    which_fn: Optional[Callable[[str], Optional[str]]],
) -> tuple[Optional[str], Optional[str]]:
    """Devuelve (name_activo, id_activo) consultando el estado real actual."""
    run_fn = runner or subprocess.run
    if usar_pactl:
        nombre = _obtener_default_sink_pactl(run_fn)
        if nombre:
            return nombre, None
    res = listar_salidas_audio(runner=runner, which_fn=which_fn)
    if res.ok:
        salidas = res.evidencia.get("salidas") or []
        activo = next((s for s in salidas if s.get("por_defecto")), None)
        if activo is not None:
            return (activo.get("name") or None), (str(activo["id"]) if activo.get("id") else None)
    return None, None


def cambiar_salida_audio(
    destino: str,
    *,
    runner: Optional[Callable[..., Any]] = None,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
    env_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> Resultado:
    """Cambia la salida de audio predeterminada (PipeWire/PulseAudio) verificando postcondición."""
    raw = str(destino or "").strip() if isinstance(destino, str) else ""
    if not raw or raw.startswith("-"):
        return Resultado(
            ok=False,
            mensaje="Indica una salida de audio válida (por ejemplo: audífonos, parlantes o HDMI).",
            evidencia={"destino": raw, "error": "destino_invalido"},
            estado=EstadoResultado.FAILURE,
        )

    res_lista = listar_salidas_audio(runner=runner, which_fn=which_fn)
    if not res_lista.ok:
        return res_lista

    salidas: list[dict[str, Any]] = list(res_lista.evidencia.get("salidas") or [])
    destino_norm = _normalizar_audio(raw)
    get_env = env_fn or os.getenv
    candidatos = _seleccionar_sinks_destino(destino_norm, salidas, get_env)

    if len(candidatos) > 1:
        opciones = [s.get("descripcion") or s.get("name") or str(s.get("id")) for s in candidatos]
        return Resultado(
            ok=False,
            mensaje=(
                f"Encontré varias salidas para '{raw}': {', '.join(opciones[:5])}. "
                "Dime cuál prefieres."
            ),
            evidencia={"ambiguo": True, "opciones": opciones, "salidas": salidas},
            estado=EstadoResultado.FAILURE,
        )

    if not candidatos:
        disponibles = [s.get("descripcion") or s.get("name") or str(s.get("id")) for s in salidas]
        return Resultado(
            ok=False,
            mensaje=(
                f"No encontré una salida de audio para '{raw}'. "
                f"Disponibles: {', '.join(disponibles[:5])}."
            ),
            evidencia={"destino": raw, "salidas": salidas, "error": "no_encontrado"},
            estado=EstadoResultado.FAILURE,
        )

    sink = candidatos[0]
    sink_id = str(sink.get("id") or "").strip()
    sink_name = str(sink.get("name") or "").strip()
    sink_desc = sink.get("descripcion") or sink_name or sink_id

    run_fn = runner or subprocess.run
    tiene_wpctl = _binario_disponible("wpctl", runner=runner, which_fn=which_fn)
    tiene_pactl = _binario_disponible("pactl", runner=runner, which_fn=which_fn)

    if sink_id and sink.get("fuente_id") == "pipewire" and _id_num_valido(sink_id) and tiene_wpctl:
        cmd = ["wpctl", "set-default", sink_id]
        metodo = "wpctl"
    elif sink_name and _sink_name_valido(sink_name) and tiene_pactl:
        cmd = ["pactl", "set-default-sink", sink_name]
        metodo = "pactl"
    else:
        return Resultado(
            ok=False,
            mensaje=f"No tengo una herramienta compatible para activar '{sink_desc}'.",
            evidencia={"sink": sink, "error": "sin_comando_valido"},
            estado=EstadoResultado.FAILURE,
        )

    try:
        proc = run_fn(
            cmd,
            shell=False,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_AUDIO_S,
        )
    except subprocess.TimeoutExpired:
        return Resultado(
            ok=False,
            mensaje=f"Se agotó el tiempo cambiando la salida de audio a '{sink_desc}'.",
            evidencia={"sink": sink, "metodo": metodo, "error": "timeout"},
            estado=EstadoResultado.FAILURE,
        )
    except (OSError, ValueError) as exc:
        return Resultado(
            ok=False,
            mensaje=f"No pude cambiar la salida de audio a '{sink_desc}': {type(exc).__name__}.",
            evidencia={"sink": sink, "metodo": metodo, "error": "error_ejecucion"},
            estado=EstadoResultado.FAILURE,
        )

    if getattr(proc, "returncode", 1) != 0:
        return Resultado(
            ok=False,
            mensaje=f"Error cambiando la salida de audio a '{sink_desc}'.",
            evidencia={"sink": sink, "metodo": metodo, "returncode": getattr(proc, "returncode", 1)},
            estado=EstadoResultado.FAILURE,
        )

    activo_name, activo_id = _consultar_sink_activo(
        usar_pactl=(bool(sink_name) and tiene_pactl),
        runner=runner,
        which_fn=which_fn,
    )
    coincide = (
        (sink_name and activo_name == sink_name)
        or (sink.get("fuente_id") == "pipewire" and sink_id and activo_id == sink_id)
    )
    if not coincide and tiene_wpctl:
        try:
            res_wp_chk = run_fn(
                ["wpctl", "status"],
                shell=False,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_AUDIO_LISTAR_S,
            )
            if getattr(res_wp_chk, "returncode", 1) == 0 and (res_wp_chk.stdout or "").strip():
                salidas_wp_chk, default_id_chk = _parsear_salida_wpctl_sinks(res_wp_chk.stdout)
                activo_wp = next((s for s in salidas_wp_chk if s.get("por_defecto")), None)
                if activo_wp is not None:
                    desc_wp_norm = _normalizar_audio(activo_wp.get("descripcion") or "")
                    if (
                        (sink.get("fuente_id") == "pipewire" and sink_id and default_id_chk == sink_id)
                        or (desc_wp_norm and desc_wp_norm == _normalizar_audio(sink_desc))
                        or (sink_name and desc_wp_norm and desc_wp_norm == _normalizar_audio(sink_name))
                    ):
                        coincide = True
                        activo_id = default_id_chk or activo_id
                        activo_name = activo_name or activo_wp.get("descripcion") or None
        except Exception:
            pass
    if not coincide:
        return Resultado(
            ok=False,
            mensaje=f"No pude confirmar que el audio cambiara a '{sink_desc}'.",
            evidencia={
                "verificado": False,
                "esperado": sink_name or sink_id,
                "activo_actual": activo_name or activo_id,
                "sink": sink,
            },
            estado=EstadoResultado.FAILURE,
        )

    return Resultado(
        ok=True,
        mensaje=f"Audio cambiado a {sink_desc}.",
        evidencia={
            "verificado": True,
            "sink": sink,
            "activo_actual": activo_name or activo_id,
            "metodo": metodo,
        },
        estado=EstadoResultado.SUCCESS,
    )


def _leer_estado_microfono(run_fn: Callable[..., Any]) -> tuple[Optional[bool], Optional[int], Optional[str]]:
    try:
        res = run_fn(
            ["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_AUDIO_S,
        )
    except subprocess.TimeoutExpired:
        return None, None, "timeout"
    except FileNotFoundError:
        return None, None, "wpctl_no_disponible"
    except (OSError, ValueError):
        return None, None, "error_ejecucion"

    if getattr(res, "returncode", 1) != 0:
        return None, None, "error_lectura"

    salida = str(res.stdout or "").strip()
    m = _PATRON_WPCTL_VOL.search(salida)
    if not m:
        return None, None, "salida_no_reconocida"
    volumen_pct = max(0, min(150, int(round(float(m.group(1)) * 100))))
    muteado = "[MUTED]" in salida.upper()
    return muteado, volumen_pct, None


def controlar_microfono(
    accion: str = "estado",
    *,
    runner: Optional[Callable[..., Any]] = None,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> Resultado:
    """Consulta, mutea o desmutea el micrófono predeterminado vía wpctl con postcondición."""
    acc = _normalizar_audio(accion or "estado")
    if acc not in ("mutear", "desmutear", "estado"):
        return Resultado(
            ok=False,
            mensaje=f"Acción de micrófono no reconocida: '{accion}'. Usa mutear, desmutear o estado.",
            evidencia={"accion": acc, "error": "accion_invalida"},
            estado=EstadoResultado.FAILURE,
        )

    if not _binario_disponible("wpctl", runner=runner, which_fn=which_fn):
        return Resultado(
            ok=False,
            mensaje="No encontré wpctl instalado para controlar el micrófono.",
            evidencia={"accion": acc, "error": "wpctl_no_disponible"},
            estado=EstadoResultado.FAILURE,
        )
    run_fn = runner or subprocess.run

    if acc == "estado":
        muteado, vol_pct, err = _leer_estado_microfono(run_fn)
        if err is not None or muteado is None:
            return Resultado(
                ok=False,
                mensaje="No pude consultar el estado del micrófono.",
                evidencia={"accion": acc, "error": err or "error_lectura"},
                estado=EstadoResultado.FAILURE,
            )
        estado_txt = "muteado" if muteado else "activo"
        return Resultado(
            ok=True,
            mensaje=f"El micrófono está {estado_txt} (volumen al {vol_pct}%).",
            evidencia={"muteado": muteado, "volumen_pct": vol_pct, "verificado": True},
            estado=EstadoResultado.SUCCESS,
        )

    objetivo_mute = acc == "mutear"
    valor_wp = "1" if objetivo_mute else "0"
    try:
        proc = run_fn(
            ["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", valor_wp],
            shell=False,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_AUDIO_S,
        )
    except subprocess.TimeoutExpired:
        return Resultado(
            ok=False,
            mensaje="Se agotó el tiempo cambiando el estado del micrófono.",
            evidencia={"accion": acc, "error": "timeout"},
            estado=EstadoResultado.FAILURE,
        )
    except (OSError, ValueError) as exc:
        return Resultado(
            ok=False,
            mensaje=f"No pude cambiar el estado del micrófono: {type(exc).__name__}.",
            evidencia={"accion": acc, "error": "error_ejecucion"},
            estado=EstadoResultado.FAILURE,
        )

    if getattr(proc, "returncode", 1) != 0:
        return Resultado(
            ok=False,
            mensaje="Error ejecutando wpctl sobre el micrófono.",
            evidencia={"accion": acc, "returncode": getattr(proc, "returncode", 1)},
            estado=EstadoResultado.FAILURE,
        )

    muteado_real, vol_pct, err = _leer_estado_microfono(run_fn)
    if err is not None or muteado_real != objetivo_mute:
        return Resultado(
            ok=False,
            mensaje="No pude confirmar el nuevo estado del micrófono.",
            evidencia={
                "accion": acc,
                "esperado_muteado": objetivo_mute,
                "muteado": muteado_real,
                "volumen_pct": vol_pct,
                "verificado": False,
            },
            estado=EstadoResultado.FAILURE,
        )

    msg = (
        f"Micrófono muteado (volumen al {vol_pct}%)."
        if objetivo_mute
        else f"Micrófono desmuteado (volumen al {vol_pct}%)."
    )
    return Resultado(
        ok=True,
        mensaje=msg,
        evidencia={"muteado": muteado_real, "volumen_pct": vol_pct, "verificado": True},
        estado=EstadoResultado.SUCCESS,
    )
