"""Cliente local para Aeri (ytm-rs): WebSocket, deep-links, MPRIS y búsqueda musical."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import html as _html
import inspect
import json
import math
import os
import re
import subprocess
from typing import Any, Callable, Mapping, Optional, Sequence
import urllib.parse

try:
    import httpx
except ImportError:  # pragma: no cover - fallback defensivo
    httpx = None  # type: ignore[assignment]

try:
    import websockets
except ImportError:  # pragma: no cover - fallback limpio si falta
    websockets = None  # type: ignore[assignment]

try:
    from resultado import EstadoResultado, Resultado
except ModuleNotFoundError as error:
    if error.name != "resultado":
        raise
    from server.resultado import EstadoResultado, Resultado


DEFAULT_AERI_WS_URL: str = "ws://127.0.0.1:26540"
DEFAULT_AERI_BIN: str = "ytm-rs"
DEFAULT_AERI_TIMEOUT_S: float = 2.5

_HOSTS_WS_PERMITIDOS: frozenset[str] = frozenset({"127.0.0.1", "localhost"})
_HOSTS_DEEPLINK_PERMITIDOS: frozenset[str] = frozenset({
    "music.youtube.com",
    "www.youtube.com",
    "youtube.com",
    "youtu.be",
})
_RUTAS_DEEPLINK_PREFIJOS: tuple[str, ...] = ("/watch", "/playlist", "/browse")
_PATRON_ID_YOUTU_BE = re.compile(r"^/[A-Za-z0-9_-]{6,32}$")
_PATRON_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{6,32}$")
_PATRON_PLAYLIST_ID = re.compile(
    r"^(?:(?:VL|PL|OLAK|RD)[A-Za-z0-9_-]{10,64}|[A-Za-z0-9_-]{2,64})$"
)
_MAX_BYTES_RESPUESTA_YTM: int = 2 * 1024 * 1024

COMANDOS_AERI_SOPORTADOS: frozenset[str] = frozenset({
    "toggle",
    "next",
    "prev",
    "set_volume",
    "volume_up",
    "volume_down",
    "like",
    "dislike",
    "shuffle",
    "repeat",
    "seek",
    "jump",
    "remove",
    "move",
    "get_playlists",
    "add_to_playlist",
    "enqueue",
})

_MPRIS_PLAYER: str = "ytm_rs"
_MAX_RESULTADOS_BUSQUEDA: int = 5
_COMANDOS_EFECTO_OBSERVABLE: frozenset[str] = frozenset({"enqueue", "remove", "move", "jump"})


def _extraer_snapshot_dict(data: Any) -> dict[str, Any]:
    """Extrae el diccionario de campos de snapshot (directo o envuelto en 'snapshot'/'data')."""
    if not isinstance(data, Mapping):
        return {}
    if isinstance(data.get("snapshot"), Mapping):
        return dict(data["snapshot"])
    if isinstance(data.get("data"), Mapping) and (
        "playing" in data["data"] or "title" in data["data"] or "up_next" in data["data"]
    ):
        return dict(data["data"])
    return dict(data)


def _es_mensaje_snapshot(data: Any) -> bool:
    """Determina si un payload recibido por WS corresponde a un snapshot de estado."""
    return (
        isinstance(data, Mapping)
        and "event" not in data
        and "ok" not in data
        and (
            "playing" in data
            or "title" in data
            or "position" in data
            or "up_next" in data
        )
    )


def _cambio_observable_en_snapshot(
    cmd: str,
    snap_antes: Mapping[str, Any],
    snap_despues: Mapping[str, Any],
    params: Mapping[str, Any],
) -> bool:
    """Comprueba si un segundo snapshot refleja el efecto de un comando observable."""
    antes = _extraer_snapshot_dict(snap_antes)
    despues = _extraer_snapshot_dict(snap_despues)
    if cmd == "enqueue":
        vid = str(params.get("video_id") or "").strip()
        up_antes = antes.get("up_next")
        up_despues = despues.get("up_next")
        if vid and isinstance(up_despues, list):
            for item in up_despues:
                if isinstance(item, Mapping):
                    item_id = str(item.get("id") or item.get("video_id") or "").strip()
                    if item_id == vid:
                        return True
        return up_despues != up_antes
    if cmd in ("remove", "move"):
        return despues.get("up_next") != antes.get("up_next")
    if cmd == "jump":
        return (despues.get("index") != antes.get("index")) or (despues.get("id") != antes.get("id"))
    return False


def obtener_ws_url_aeri() -> str:
    """Devuelve la URL WebSocket configurada para Aeri."""
    return (os.getenv("MADELINE_AERI_WS_URL") or DEFAULT_AERI_WS_URL).strip()


def obtener_binario_aeri() -> str:
    """Devuelve el binario configurado para Aeri (por defecto ytm-rs)."""
    binario = (os.getenv("MADELINE_AERI_BIN") or DEFAULT_AERI_BIN).strip()
    if not binario or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in binario):
        return DEFAULT_AERI_BIN
    return binario


def obtener_timeout_aeri() -> float:
    """Devuelve el timeout corto configurado para Aeri en segundos."""
    raw = os.getenv("MADELINE_AERI_TIMEOUT_S", str(DEFAULT_AERI_TIMEOUT_S)).strip()
    try:
        val = float(raw)
        return max(0.2, min(val, 15.0))
    except (TypeError, ValueError):
        return DEFAULT_AERI_TIMEOUT_S


def validar_url_ws_loopback(url: str) -> str:
    """Valida estrictamente que la URL WebSocket sea ws:// en loopback."""
    if not isinstance(url, str):
        raise ValueError("La URL WebSocket debe ser texto.")
    limpia = url.strip()
    if not limpia or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in limpia):
        raise ValueError("URL WebSocket inválida: contiene espacios o caracteres de control.")
    parsed = urllib.parse.urlparse(limpia)
    if parsed.scheme.lower() != "ws":
        raise ValueError(f"Esquema WebSocket no permitido: {parsed.scheme!r}. Solo se permite 'ws://'.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL WebSocket inválida: no se permiten credenciales.")
    host = (parsed.hostname or "").lower()
    if host not in _HOSTS_WS_PERMITIDOS:
        raise ValueError(f"Host WebSocket no permitido ({host!r}): solo se permite loopback (127.0.0.1 o localhost).")
    if parsed.port is not None and not (1 <= parsed.port <= 65535):
        raise ValueError("Puerto WebSocket fuera de rango.")
    if parsed.query or parsed.fragment:
        raise ValueError("URL WebSocket inválida: no se permiten query ni fragment.")
    if parsed.path not in ("", "/"):
        raise ValueError(f"Ruta WebSocket no permitida: {parsed.path!r}.")
    return limpia


def validar_deeplink_youtube(url: str) -> str:
    """Valida estrictamente un deep-link HTTPS de YouTube / YouTube Music para ytm-rs."""
    if not isinstance(url, str):
        raise ValueError("La URL debe ser texto.")
    limpia = url.strip()
    if not limpia:
        raise ValueError("URL vacía.")
    if limpia.startswith("-"):
        raise ValueError("URL bloqueada: no puede comenzar con '-' (posible flag).")
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in limpia):
        raise ValueError("URL bloqueada: contiene espacios o caracteres de control.")

    parsed = urllib.parse.urlparse(limpia)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Esquema no permitido ({parsed.scheme!r}): solo se permite 'https://'.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL bloqueada: no se permiten credenciales.")

    host = (parsed.hostname or "").lower()
    if host not in _HOSTS_DEEPLINK_PERMITIDOS:
        raise ValueError(f"Host no permitido para deep-link: {host!r}.")

    ruta_raw = parsed.path or ""
    ruta = urllib.parse.unquote(ruta_raw)
    if ".." in ruta or "\\" in ruta or any(ord(c) < 32 or ord(c) == 127 for c in ruta):
        raise ValueError("Ruta inválida en deep-link.")

    if host == "youtu.be":
        if not _PATRON_ID_YOUTU_BE.fullmatch(ruta):
            raise ValueError("Ruta inválida para youtu.be: se esperaba /<id>.")
    else:
        if ruta not in ("/watch", "/playlist") and not re.fullmatch(
            r"/browse/[A-Za-z0-9_-]{2,64}", ruta
        ):
            raise ValueError(f"Ruta no permitida para {host}: {ruta!r}.")

    return limpia


@dataclass(frozen=True)
class SnapshotAeri:
    """Estado en vivo reportado por Aeri (remote.rs)."""

    id: Optional[str] = None
    index: Optional[int] = None
    title: str = ""
    artist: str = ""
    album: str = ""
    playing: bool = False
    position: float = 0.0
    duration: float = 0.0
    volume: Optional[int] = None
    repeat: Optional[str] = None
    shuffle: Optional[bool] = None
    up_next: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    @classmethod
    def desde_dict(cls, data: Mapping[str, Any]) -> "SnapshotAeri":
        """Construye un SnapshotAeri desde el JSON recibido por WebSocket."""
        crudo = data
        if isinstance(data.get("snapshot"), Mapping):
            crudo = data["snapshot"]
        elif isinstance(data.get("data"), Mapping) and "title" in data["data"]:
            crudo = data["data"]

        up_next_raw = crudo.get("up_next") or ()
        up_next_clean = tuple(
            dict(item) for item in up_next_raw if isinstance(item, Mapping)
        )

        def _num_float(val: Any, default: float = 0.0) -> float:
            try:
                return float(val) if val is not None else default
            except (TypeError, ValueError):
                return default

        def _num_int(val: Any) -> Optional[int]:
            try:
                return int(val) if val is not None else None
            except (TypeError, ValueError):
                return None

        return cls(
            id=str(crudo["id"]) if crudo.get("id") is not None else None,
            index=_num_int(crudo.get("index")),
            title=str(crudo.get("title") or ""),
            artist=str(crudo.get("artist") or ""),
            album=str(crudo.get("album") or ""),
            playing=bool(crudo.get("playing", False)),
            position=_num_float(crudo.get("position"), 0.0),
            duration=_num_float(crudo.get("duration"), 0.0),
            volume=_num_int(crudo.get("volume")),
            repeat=str(crudo["repeat"]) if crudo.get("repeat") is not None else None,
            shuffle=bool(crudo["shuffle"]) if crudo.get("shuffle") is not None else None,
            up_next=up_next_clean,
        )

    def a_dict(self) -> dict[str, Any]:
        """Serializa el snapshot a diccionario simple."""
        return {
            "id": self.id,
            "index": self.index,
            "title": self.title,
            "artist": self.artist,
            "album": self.album,
            "playing": self.playing,
            "position": self.position,
            "duration": self.duration,
            "volume": self.volume,
            "repeat": self.repeat,
            "shuffle": self.shuffle,
            "up_next": [dict(x) for x in self.up_next],
        }


def _construir_payload_comando(comando: str, **params: Any) -> dict[str, Any]:
    """Valida y construye el payload JSON para remote.rs."""
    cmd = (comando or "").strip()
    if cmd not in COMANDOS_AERI_SOPORTADOS:
        raise ValueError(f"Comando Aeri no soportado: {cmd!r}.")

    payload: dict[str, Any] = {"cmd": cmd}
    if cmd == "set_volume":
        raw_vol = params.get("volume", params.get("valor"))
        if raw_vol is None or isinstance(raw_vol, bool):
            raise ValueError("set_volume requiere un volumen explícito.")
        try:
            vol_f = float(raw_vol)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Volumen inválido para set_volume: {raw_vol!r}") from exc
        if not math.isfinite(vol_f):
            raise ValueError("El volumen para set_volume debe ser finito.")
        if isinstance(raw_vol, float) and 0.0 <= vol_f <= 1.0:
            vol_int = int(round(vol_f * 100))
        elif 0.0 <= vol_f <= 100.0:
            vol_int = int(round(vol_f))
        else:
            raise ValueError(f"Volumen fuera de rango (0..100 o 0.0..1.0): {raw_vol!r}")
        payload["volume"] = max(0, min(100, vol_int))
    elif cmd == "seek":
        raw_pos = params.get("position", params.get("valor"))
        if raw_pos is None or isinstance(raw_pos, bool):
            raise ValueError("seek requiere una posición explícita.")
        try:
            pos = float(raw_pos)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Posición inválida para seek: {raw_pos!r}") from exc
        if not math.isfinite(pos) or pos < 0.0:
            raise ValueError(f"Posición inválida para seek: {raw_pos!r}")
        payload["position"] = pos
    elif cmd in ("jump", "remove"):
        raw_idx = params.get("index", params.get("valor"))
        if raw_idx is None or isinstance(raw_idx, bool):
            raise ValueError(f"{cmd} requiere un índice explícito.")
        if isinstance(raw_idx, float) and not math.isfinite(raw_idx):
            raise ValueError(f"Índice inválido para {cmd}: {raw_idx!r}")
        try:
            idx = int(raw_idx)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Índice inválido para {cmd}: {raw_idx!r}") from exc
        if idx < 0:
            raise ValueError(f"Índice inválido para {cmd}: {idx}")
        payload["index"] = idx
    elif cmd == "move":
        raw_origen = params.get("from_index", params.get("valor"))
        raw_destino = params.get("to_index", params.get("destino_index"))
        if (
            raw_origen is None
            or isinstance(raw_origen, bool)
            or raw_destino is None
            or isinstance(raw_destino, bool)
        ):
            raise ValueError("move requiere from_index y to_index explícitos.")
        if (isinstance(raw_origen, float) and not math.isfinite(raw_origen)) or (
            isinstance(raw_destino, float) and not math.isfinite(raw_destino)
        ):
            raise ValueError("Los índices para move deben ser finitos.")
        try:
            origen = int(raw_origen)
            destino = int(raw_destino)
        except (TypeError, ValueError) as exc:
            raise ValueError("Índices inválidos para move.") from exc
        if origen < 0 or destino < 0:
            raise ValueError("Los índices para move deben ser >= 0.")
        payload["from_index"] = origen
        payload["to_index"] = destino
    elif cmd == "add_to_playlist":
        playlist_id = str(params.get("playlist_id") or "").strip()
        video_id = str(params.get("video_id") or "").strip()
        if not playlist_id or not video_id:
            raise ValueError("add_to_playlist requiere playlist_id y video_id.")
        if not _PATRON_PLAYLIST_ID.fullmatch(playlist_id):
            raise ValueError(f"playlist_id inválido: {playlist_id!r}")
        if not _PATRON_VIDEO_ID.fullmatch(video_id):
            raise ValueError(f"video_id inválido: {video_id!r}")
        payload["playlist_id"] = playlist_id
        payload["video_id"] = video_id
    elif cmd == "enqueue":
        video_id = str(params.get("video_id") or "").strip()
        if not video_id:
            raise ValueError("enqueue requiere video_id.")
        if not _PATRON_VIDEO_ID.fullmatch(video_id):
            raise ValueError(f"video_id inválido: {video_id!r}")
        payload["video_id"] = video_id
        payload["next"] = bool(params.get("next", False))
    elif cmd == "repeat" and params.get("mode") is not None:
        mode = str(params["mode"]).strip().lower()
        if mode not in ("off", "all", "one"):
            raise ValueError(f"Modo repeat inválido: {mode!r}.")
        payload["mode"] = mode
    return payload


class ClienteAeriWS:
    """Cliente WebSocket local (loopback, sin Origin, timeout corto) para Aeri."""

    def __init__(
        self,
        ws_url: Optional[str] = None,
        timeout_s: Optional[float] = None,
        *,
        connect_fn: Optional[Callable[..., Any]] = None,
    ) -> None:
        url_efectiva = ws_url if ws_url is not None else obtener_ws_url_aeri()
        self.ws_url: str = validar_url_ws_loopback(url_efectiva)
        self.timeout_s: float = float(timeout_s) if timeout_s is not None else obtener_timeout_aeri()
        self._connect_fn = connect_fn

    def _resolver_connect(self) -> Callable[..., Any]:
        if self._connect_fn is not None:
            return self._connect_fn
        if websockets is None:
            raise RuntimeError("El paquete 'websockets' no está disponible.")
        return websockets.connect

    async def _abrir_ws(self):
        connect = self._resolver_connect()
        # Nunca enviar header Origin: omitimos origin / additional_headers con Origin.
        kwargs: dict[str, Any] = {}
        try:
            sig = inspect.signature(connect)
            if "open_timeout" in sig.parameters:
                kwargs["open_timeout"] = self.timeout_s
            if "close_timeout" in sig.parameters:
                kwargs["close_timeout"] = self.timeout_s
        except (TypeError, ValueError):
            pass
        return connect(self.ws_url, **kwargs)

    async def leer_snapshot(self) -> SnapshotAeri:
        """Conecta al WebSocket local y lee el Snapshot inicial en vivo."""
        async with await self._abrir_ws() as ws:
            raw = await asyncio.wait_for(ws.recv(), timeout=self.timeout_s)
        datos = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
        if not isinstance(datos, Mapping):
            raise ValueError("Respuesta inesperada al leer Snapshot de Aeri.")
        return SnapshotAeri.desde_dict(datos)

    async def enviar_comando(self, comando: str, **params: Any) -> dict[str, Any]:
        """Envía un comando soportado de remote.rs y devuelve la respuesta parseada."""
        payload = _construir_payload_comando(comando, **params)
        cmd = payload["cmd"]
        async with await self._abrir_ws() as ws:
            await asyncio.wait_for(ws.send(json.dumps(payload)), timeout=self.timeout_s)

            if cmd in ("get_playlists", "add_to_playlist"):
                evento_esperado = "playlists" if cmd == "get_playlists" else "playlist_result"
                for _ in range(16):
                    raw = await asyncio.wait_for(ws.recv(), timeout=self.timeout_s)
                    datos = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
                    if isinstance(datos, Mapping) and datos.get("event") == evento_esperado:
                        return dict(datos)
                raise ValueError(f"No se recibió evento '{evento_esperado}' de Aeri.")

            raw = await asyncio.wait_for(ws.recv(), timeout=self.timeout_s)
            datos = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
            es_snapshot_inicial = _es_mensaje_snapshot(datos)
            if es_snapshot_inicial:
                snapshot_inicial = datos
                try:
                    raw2 = await asyncio.wait_for(ws.recv(), timeout=min(self.timeout_s, 0.25))
                    datos2 = json.loads(raw2) if isinstance(raw2, (str, bytes)) else raw2
                except asyncio.TimeoutError:
                    if cmd in _COMANDOS_EFECTO_OBSERVABLE:
                        return {
                            "ok": False,
                            "confirmado": False,
                            "cmd": cmd,
                            "snapshot_inicial_drenado": True,
                            "error": f"Aeri no confirmó '{cmd}' ni reflejó cambios en el snapshot.",
                        }
                    return {"ok": True, "confirmado": False, "cmd": cmd, "snapshot_inicial_drenado": True}

                if _es_mensaje_snapshot(datos2) and cmd in _COMANDOS_EFECTO_OBSERVABLE:
                    if not _cambio_observable_en_snapshot(cmd, snapshot_inicial, datos2, params):
                        return {
                            "ok": False,
                            "confirmado": False,
                            "cmd": cmd,
                            "cambio_detectado": False,
                            "error": f"Aeri no reflejó cambios en el snapshot tras '{cmd}'.",
                        }
                    return {
                        "ok": True,
                        "confirmado": True,
                        "cmd": cmd,
                        "cambio_detectado": True,
                        "snapshot": dict(datos2),
                    }
                datos = datos2

        if isinstance(datos, list):
            return {"playlists": datos}
        if isinstance(datos, Mapping):
            return dict(datos)
        return {"raw": datos}

    async def obtener_playlists(self) -> list[dict[str, Any]]:
        """Solicita las playlists del usuario en Aeri mediante get_playlists."""
        timeout_corto = min(self.timeout_s, 1.5)
        try:
            resp = await asyncio.wait_for(
                self.enviar_comando("get_playlists"),
                timeout=timeout_corto,
            )
        except (TimeoutError, asyncio.TimeoutError, OSError, ValueError, RuntimeError):
            return []
        except Exception:
            # Cubre errores de protocolo WebSocket (ej. websockets.WebSocketException)
            return []
        playlists = resp.get("playlists")
        if playlists is None and isinstance(resp.get("data"), list):
            playlists = resp["data"]
        if not isinstance(playlists, list):
            return []
        return [dict(p) for p in playlists if isinstance(p, Mapping)]


def _ejecutar_async(coro: Any) -> Any:
    """Ejecuta una corrutina desde contexto síncrono o con loop activo."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop and loop.is_running():
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()
    return asyncio.run(coro)


def aeri_activo(
    *,
    ws_url: Optional[str] = None,
    timeout_s: Optional[float] = None,
    connect_fn: Optional[Callable[..., Any]] = None,
    _subprocess: Any = subprocess,
) -> bool:
    """Verifica si Aeri responde por WebSocket o por MPRIS (playerctl -p ytm_rs)."""
    try:
        cliente = ClienteAeriWS(ws_url=ws_url, timeout_s=timeout_s, connect_fn=connect_fn)
        _ejecutar_async(cliente.leer_snapshot())
        return True
    except Exception:
        pass

    try:
        res = _subprocess.run(
            ["playerctl", "-p", _MPRIS_PLAYER, "status"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        return res.returncode == 0
    except Exception:
        return False


def iniciar_aeri(
    url: Optional[str] = None,
    *,
    _subprocess: Any = subprocess,
) -> Resultado:
    """Arranca ytm-rs (opcionalmente con un deep-link validado) usando shell=False."""
    binario = obtener_binario_aeri()
    cmd = [binario]
    if url is not None:
        try:
            url_segura = validar_deeplink_youtube(url)
        except ValueError as exc:
            return Resultado(
                ok=False,
                mensaje=f"Error: deep-link rechazado por seguridad: {exc}",
                evidencia={"url": url, "error": str(exc)},
                estado=EstadoResultado.FAILURE,
            )
        cmd.append(url_segura)

    try:
        _subprocess.Popen(
            cmd,
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return Resultado(
            ok=True,
            mensaje="Iniciando Aeri (ytm-rs)." if url is None else "Abriendo música en Aeri (ytm-rs).",
            evidencia={"binario": binario, "url": url, "shell": False},
            estado=EstadoResultado.SUCCESS,
        )
    except FileNotFoundError:
        return Resultado(
            ok=False,
            mensaje=f"No encontré el binario de Aeri ({binario}).",
            evidencia={"binario": binario, "error": "FileNotFoundError"},
            estado=EstadoResultado.FAILURE,
        )
    except Exception as exc:
        return Resultado(
            ok=False,
            mensaje=f"No pude iniciar Aeri: {exc}",
            evidencia={"binario": binario, "error": str(exc)},
            estado=EstadoResultado.FAILURE,
        )


def _fallback_mpris(
    comando: str,
    *,
    valor: Any = None,
    _subprocess: Any = subprocess,
) -> Resultado:
    """Respaldo MPRIS con playerctl -p ytm_rs cuando el WebSocket no está disponible."""
    mapa = {
        "toggle": ["play-pause"],
        "next": ["next"],
        "prev": ["previous"],
        "shuffle": ["shuffle", "Toggle"],
        "repeat": ["loop", "Playlist"],
        "volume_up": ["volume", "0.05+"],
        "volume_down": ["volume", "0.05-"],
    }
    try:
        if comando == "snapshot":
            meta = _subprocess.run(
                ["playerctl", "-p", _MPRIS_PLAYER, "metadata", "--format", "{{ artist }} - {{ title }}"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            st = _subprocess.run(
                ["playerctl", "-p", _MPRIS_PLAYER, "status"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            if meta.returncode != 0 and st.returncode != 0:
                return Resultado(
                    ok=False,
                    mensaje="Aeri no está activo ni responde por MPRIS.",
                    evidencia={"mpris": False, "player": _MPRIS_PLAYER},
                    estado=EstadoResultado.FAILURE,
                )
            cancion = (meta.stdout or "").strip()
            if cancion == "-":
                cancion = ""
            estado_txt = (st.stdout or "").strip()
            return Resultado(
                ok=True,
                mensaje=f"En Aeri ({estado_txt or 'activo'}): {cancion}" if cancion else f"Aeri está {estado_txt or 'activo'}.",
                evidencia={"mpris": True, "cancion": cancion, "status": estado_txt},
                estado=EstadoResultado.SUCCESS,
            )

        if comando == "set_volume":
            vol = max(0, min(100, int(valor if valor is not None else 50)))
            args_pctl = ["volume", f"{vol / 100:.2f}"]
        elif comando in mapa:
            args_pctl = mapa[comando]
        else:
            return Resultado(
                ok=False,
                mensaje=f"El comando '{comando}' requiere conexión WebSocket con Aeri.",
                evidencia={"comando": comando, "mpris_soportado": False},
                estado=EstadoResultado.FAILURE,
            )

        res = _subprocess.run(
            ["playerctl", "-p", _MPRIS_PLAYER, *args_pctl],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if res.returncode == 0:
            return Resultado(
                ok=True,
                mensaje=f"Comando '{comando}' ejecutado en Aeri vía MPRIS.",
                evidencia={"comando": comando, "mpris": True, "player": _MPRIS_PLAYER},
                estado=EstadoResultado.SUCCESS,
            )
        return Resultado(
            ok=False,
            mensaje=f"No pude ejecutar '{comando}' en Aeri vía MPRIS.",
            evidencia={"comando": comando, "mpris": True, "returncode": res.returncode},
            estado=EstadoResultado.FAILURE,
        )
    except Exception as exc:
        return Resultado(
            ok=False,
            mensaje=f"Error de respaldo MPRIS en Aeri: {exc}",
            evidencia={"comando": comando, "error": str(exc)},
            estado=EstadoResultado.FAILURE,
        )


def ejecutar_comando_aeri(
    comando: str,
    *,
    valor: Any = None,
    video_id: Optional[str] = None,
    playlist_id: Optional[str] = None,
    destino_index: Optional[int] = None,
    next_en_cola: bool = False,
    mode: Optional[str] = None,
    ws_url: Optional[str] = None,
    timeout_s: Optional[float] = None,
    connect_fn: Optional[Callable[..., Any]] = None,
    _subprocess: Any = subprocess,
) -> Resultado:
    """Ejecuta un comando o lectura de snapshot en Aeri vía WS, con fallback a MPRIS."""
    cmd = (comando or "").strip()
    try:
        cliente = ClienteAeriWS(ws_url=ws_url, timeout_s=timeout_s, connect_fn=connect_fn)
    except ValueError as exc:
        return Resultado(
            ok=False,
            mensaje=f"Error de configuración WebSocket de Aeri: {exc}",
            evidencia={"ws_url": ws_url, "error": str(exc)},
            estado=EstadoResultado.FAILURE,
        )

    try:
        if cmd == "snapshot":
            snap = _ejecutar_async(cliente.leer_snapshot())
            desc = f"{snap.artist} - {snap.title}".strip(" -")
            msg = f"En Aeri: {desc}" if desc else "Snapshot de Aeri leído."
            return Resultado(
                ok=True,
                mensaje=msg,
                evidencia={"via": "ws", "snapshot": snap.a_dict()},
                estado=EstadoResultado.SUCCESS,
            )

        params: dict[str, Any] = {}
        if valor is not None:
            params["valor"] = valor
        if video_id is not None:
            params["video_id"] = video_id
        if playlist_id is not None:
            params["playlist_id"] = playlist_id
        if destino_index is not None:
            params["destino_index"] = destino_index
        if cmd == "enqueue":
            params["next"] = bool(next_en_cola)
        if mode is not None:
            params["mode"] = mode

        resp = _ejecutar_async(cliente.enviar_comando(cmd, **params))
        if isinstance(resp, Mapping) and resp.get("ok") is False:
            return Resultado(
                ok=False,
                mensaje=f"No se pudo confirmar '{cmd}' en Aeri: {resp.get('error') or 'sin confirmación del servidor'}",
                evidencia={"via": "ws", "comando": cmd, "confirmado": False, "respuesta": resp},
                estado=EstadoResultado.FAILURE,
            )
        return Resultado(
            ok=True,
            mensaje=f"Comando '{cmd}' ejecutado en Aeri.",
            evidencia={"via": "ws", "comando": cmd, "respuesta": resp},
            estado=EstadoResultado.SUCCESS,
        )
    except ValueError as exc:
        return Resultado(
            ok=False,
            mensaje=f"Error en comando Aeri '{cmd}': {exc}",
            evidencia={"comando": cmd, "error": str(exc)},
            estado=EstadoResultado.FAILURE,
        )
    except Exception:
        return _fallback_mpris(cmd, valor=valor, _subprocess=_subprocess)


def _decodificar_titulo_yt(titulo_raw: str) -> str:
    """Decodifica escapes JSON/HTML de títulos embebidos en ytInitialData."""
    texto = titulo_raw
    if "\\" in texto:
        try:
            texto = json.loads(f'"{texto}"')
        except Exception:
            pass
    return _html.unescape(texto).strip()[:120]


def _extraer_resultados_html_ytm(
    html_texto: str,
    limite: int,
    *,
    tipo: str = "cancion",
) -> list[dict[str, Any]]:
    """Extrae video_ids/playlists y títulos desde respuesta HTML de YouTube/YTM sin navegador."""
    resultados: list[dict[str, Any]] = []
    vistos: set[str] = set()

    patron_vid = re.compile(r'"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"')
    patron_pl = re.compile(r'"playlistId"\s*:\s*"([A-Za-z0-9_-]{10,64})"')
    patron_titulo_obj = re.compile(
        r'"title"\s*:\s*\{[^}]{0,200}?"(?:text|simpleText)"\s*:\s*"((?:[^"\\]|\\.){1,160})"',
        re.DOTALL,
    )
    patron_titulo_texto = re.compile(
        r'"(?:text|simpleText)"\s*:\s*"((?:[^"\\]|\\.){1,160})"'
    )

    def _buscar_titulo_en_ventana(inicio: int, marcador_siguiente: str) -> Optional[str]:
        ventana = html_texto[inicio : inicio + 2500]
        sig = ventana.find(marcador_siguiente)
        if sig != -1:
            ventana = ventana[:sig]
        match = patron_titulo_obj.search(ventana) or patron_titulo_texto.search(ventana)
        if not match:
            return None
        titulo = _decodificar_titulo_yt(match.group(1))
        return titulo or None

    def _extraer_videos() -> None:
        for match in patron_vid.finditer(html_texto):
            if len(resultados) >= limite:
                break
            vid = match.group(1)
            if vid in vistos:
                continue
            titulo = _buscar_titulo_en_ventana(match.end(), '"videoId"')
            if not titulo:
                continue
            url = f"https://music.youtube.com/watch?v={vid}"
            try:
                url_segura = validar_deeplink_youtube(url)
            except ValueError:
                continue
            vistos.add(vid)
            resultados.append({
                "video_id": vid,
                "playlist_id": None,
                "title": titulo,
                "artist": "",
                "url": url_segura,
            })

    def _extraer_playlists() -> None:
        for match in patron_pl.finditer(html_texto):
            if len(resultados) >= limite:
                break
            pid = match.group(1)
            if pid in vistos:
                continue
            titulo = _buscar_titulo_en_ventana(match.end(), '"playlistId"')
            if not titulo:
                continue
            url = f"https://music.youtube.com/playlist?list={pid}"
            try:
                url_segura = validar_deeplink_youtube(url)
            except ValueError:
                continue
            vistos.add(pid)
            resultados.append({
                "video_id": None,
                "playlist_id": pid,
                "title": titulo,
                "artist": "",
                "url": url_segura,
            })

    if tipo == "playlist":
        _extraer_playlists()
        if len(resultados) < limite:
            _extraer_videos()
    else:
        _extraer_videos()
        if len(resultados) < limite:
            _extraer_playlists()

    return resultados


def _podar_resultados_json_ytm(data: Any, max_items: int) -> list[dict[str, Any]]:
    items = data.get("results") or data.get("items") or []
    podados: list[dict[str, Any]] = []
    for item in items[:max_items]:
        if not isinstance(item, Mapping):
            continue
        vid = item.get("video_id") or item.get("videoId")
        pid = item.get("playlist_id") or item.get("playlistId")
        url_item = item.get("url")
        if not url_item:
            if vid and _PATRON_VIDEO_ID.fullmatch(str(vid)):
                url_item = f"https://music.youtube.com/watch?v={vid}"
            elif pid and _PATRON_PLAYLIST_ID.fullmatch(str(pid)):
                url_item = f"https://music.youtube.com/playlist?list={pid}"
        if not url_item:
            continue
        try:
            url_segura = validar_deeplink_youtube(str(url_item))
        except ValueError:
            continue
        podados.append({
            "video_id": str(vid) if vid else None,
            "playlist_id": str(pid) if pid else None,
            "title": str(item.get("title") or "").strip()[:120],
            "artist": str(item.get("artist") or "").strip()[:80],
            "url": url_segura,
        })
    return podados


def buscar_musica_ytm(
    consulta: str,
    *,
    tipo: str = "cancion",
    limite: int = _MAX_RESULTADOS_BUSQUEDA,
    timeout_s: Optional[float] = None,
    client_factory: Optional[Callable[..., Any]] = None,
) -> list[dict[str, Any]]:
    """Busca música en Python con httpx (sin navegador) y poda resultados."""
    texto = (consulta or "").strip()
    if not texto:
        return []

    max_items = max(1, min(int(limite), 10))
    timeout = float(timeout_s) if timeout_s is not None else min(obtener_timeout_aeri(), 5.0)

    prefijos_tipo = {
        "cancion": "",
        "artista": "artist ",
        "genero": "genre ",
        "animo": "mood ",
        "playlist": "playlist ",
    }
    query_efectiva = f"{prefijos_tipo.get(tipo, '')}{texto}".strip()
    url_busqueda = f"https://www.youtube.com/results?search_query={urllib.parse.quote(query_efectiva)}"

    if client_factory is None:
        if httpx is None:
            return []
        factory: Callable[..., Any] = httpx.Client
    else:
        factory = client_factory

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
    }
    try:
        with factory(timeout=timeout, follow_redirects=False) as client:
            if callable(getattr(client, "stream", None)):
                with client.stream("GET", url_busqueda, headers=headers) as resp:
                    if getattr(resp, "status_code", 200) >= 300:
                        return []
                    content_type = ""
                    if hasattr(resp, "headers") and isinstance(resp.headers, Mapping):
                        content_type = str(resp.headers.get("content-type", "")).lower()
                    chunks = bytearray()
                    for chunk in resp.iter_bytes():
                        chunks.extend(chunk)
                        if len(chunks) >= _MAX_BYTES_RESPUESTA_YTM:
                            del chunks[_MAX_BYTES_RESPUESTA_YTM:]
                            break
                    raw_text = chunks.decode("utf-8", errors="replace")
            else:
                resp = client.get(url_busqueda, headers=headers)
                if getattr(resp, "status_code", 200) >= 300:
                    return []
                content_type = ""
                if hasattr(resp, "headers") and isinstance(resp.headers, Mapping):
                    content_type = str(resp.headers.get("content-type", "")).lower()
                if "application/json" in content_type or getattr(resp, "text", "").lstrip().startswith("{"):
                    try:
                        return _podar_resultados_json_ytm(resp.json(), max_items)
                    except Exception:
                        pass
                raw_text = (getattr(resp, "text", "") or "")[:_MAX_BYTES_RESPUESTA_YTM]
    except Exception:
        return []

    if "application/json" in content_type or raw_text.lstrip().startswith("{"):
        try:
            return _podar_resultados_json_ytm(json.loads(raw_text), max_items)
        except Exception:
            pass

    return _extraer_resultados_html_ytm(raw_text, max_items, tipo=tipo)


def _buscar_playlist_propia(
    consulta: str,
    *,
    ws_url: Optional[str] = None,
    timeout_s: Optional[float] = None,
    connect_fn: Optional[Callable[..., Any]] = None,
) -> Optional[dict[str, Any]]:
    """Cruza la consulta con get_playlists de Aeri para encontrar una playlist del usuario."""
    try:
        cliente = ClienteAeriWS(ws_url=ws_url, timeout_s=timeout_s, connect_fn=connect_fn)
        playlists = _ejecutar_async(cliente.obtener_playlists())
    except Exception:
        return None

    objetivo = (consulta or "").strip().lower()
    if not objetivo or not playlists:
        return None

    for pl in playlists:
        titulo = str(pl.get("title") or pl.get("name") or "").strip()
        if titulo and (objetivo == titulo.lower() or objetivo in titulo.lower()):
            return dict(pl)
    return None


def reproducir_musica_aeri(
    consulta: str = "",
    *,
    tipo: str = "cancion",
    encolar: bool = False,
    siguiente: bool = False,
    url: Optional[str] = None,
    ws_url: Optional[str] = None,
    timeout_s: Optional[float] = None,
    connect_fn: Optional[Callable[..., Any]] = None,
    client_factory: Optional[Callable[..., Any]] = None,
    _subprocess: Any = subprocess,
) -> Resultado:
    """Reproduce o encola música en Aeri (ytm-rs) sin abrir navegador."""
    if url is not None:
        return iniciar_aeri(url, _subprocess=_subprocess)

    texto = (consulta or "").strip()
    if not texto:
        if not aeri_activo(
            ws_url=ws_url,
            timeout_s=timeout_s,
            connect_fn=connect_fn,
            _subprocess=_subprocess,
        ):
            res_ini = iniciar_aeri(_subprocess=_subprocess)
            if not res_ini.ok:
                return res_ini
        return ejecutar_comando_aeri(
            "toggle",
            ws_url=ws_url,
            timeout_s=timeout_s,
            connect_fn=connect_fn,
            _subprocess=_subprocess,
        )

    # Si pide una playlist (o dice "mi playlist"), cruzar primero con get_playlists de Aeri
    if tipo == "playlist" or "mi playlist" in texto.lower() or "playlist" in texto.lower():
        consulta_pl = re.sub(r"\bmi\s+playlist\b", "", texto, flags=re.IGNORECASE).strip() or texto
        pl_propia = _buscar_playlist_propia(
            consulta_pl,
            ws_url=ws_url,
            timeout_s=timeout_s,
            connect_fn=connect_fn,
        )
        if pl_propia is not None:
            pid = str(pl_propia.get("playlist_id") or pl_propia.get("id") or pl_propia.get("browseId") or "").strip()
            titulo_pl = str(pl_propia.get("title") or pl_propia.get("name") or "tu playlist").strip()
            if pid:
                url_pl = (
                    f"https://music.youtube.com/browse/{pid}"
                    if pid.startswith("VL")
                    else f"https://music.youtube.com/playlist?list={pid}"
                )
                res_pl = iniciar_aeri(url_pl, _subprocess=_subprocess)
                if res_pl.ok:
                    return Resultado(
                        ok=True,
                        mensaje=f"Reproduciendo tu playlist '{titulo_pl}' en Aeri.",
                        evidencia={"playlist_propia": True, "playlist_id": pid, "titulo": titulo_pl, "url": url_pl},
                        estado=EstadoResultado.SUCCESS,
                    )
                return res_pl

    resultados = buscar_musica_ytm(
        texto,
        tipo=tipo,
        limite=_MAX_RESULTADOS_BUSQUEDA,
        timeout_s=timeout_s,
        client_factory=client_factory,
    )
    if not resultados:
        return Resultado(
            ok=False,
            mensaje=f"No encontré resultados musicales para '{texto}'.",
            evidencia={"consulta": texto, "tipo": tipo, "encontrados": 0},
            estado=EstadoResultado.FAILURE,
        )

    elegido = resultados[0]
    video_id = elegido.get("video_id")
    titulo = elegido.get("title") or texto

    if encolar and video_id:
        res_enq = ejecutar_comando_aeri(
            "enqueue",
            video_id=video_id,
            next_en_cola=siguiente,
            ws_url=ws_url,
            timeout_s=timeout_s,
            connect_fn=connect_fn,
            _subprocess=_subprocess,
        )
        if res_enq.ok:
            return Resultado(
                ok=True,
                mensaje=f"Encolado en Aeri: {titulo}.",
                evidencia={"elegido": elegido, "encolar": True, "next": bool(siguiente)},
                estado=EstadoResultado.SUCCESS,
            )
        return res_enq

    res_open = iniciar_aeri(elegido["url"], _subprocess=_subprocess)
    if not res_open.ok:
        return res_open
    return Resultado(
        ok=True,
        mensaje=f"Reproduciendo '{titulo}' en Aeri.",
        evidencia={"elegido": elegido, "resultados": resultados},
        estado=EstadoResultado.SUCCESS,
    )
