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
import unicodedata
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

try:
    from services import memoria_musica as _memoria_musica
except ModuleNotFoundError as error:
    if error.name != "services":
        raise
    from server.services import memoria_musica as _memoria_musica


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
_URL_YTM_SEARCH: str = "https://music.youtube.com/youtubei/v1/search?prettyPrint=false"
_URL_YTM_NEXT: str = "https://music.youtube.com/youtubei/v1/next?prettyPrint=false"
_URL_YTM_BROWSE: str = "https://music.youtube.com/youtubei/v1/browse?prettyPrint=false"
_PATRON_CHANNEL_ID = re.compile(r"^UC[A-Za-z0-9_-]{10,48}$")
_YTM_CLIENT_VERSION: str = "1.20241201.01.00"
_PARAMS_YTM_CANCIONES: str = "EgWKAQIIAWoKEAMQBBAJEAoQBQ=="
_PATRON_DURACION_YTM = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")
_PATRON_CONTEO_YTM = re.compile(
    r"^[\d.,]+\s*(?:k|m|b)?\s*(?:reproducciones|vistas|views|canciones|songs|oyentes|listeners)$",
    re.IGNORECASE,
)
_ETIQUETAS_TIPO_YTM: frozenset[str] = frozenset({
    "cancion", "canción", "song", "video", "album", "álbum",
    "playlist", "lista", "lista de reproduccion", "lista de reproducción",
    "artista", "artist", "ep", "sencillo", "single",
})
_PALABRAS_FAN_LYRICS: tuple[str, ...] = (
    "lyrics", "lyric", "letra", "sub español", "sub. español",
    "sub espanol", "sub. espanol", "traducida", "fan made",
    "karaoke", "nightcore", "slowed", "8d",
)
_PREFIJOS_BROWSE_VALIDOS: tuple[str, ...] = ("VL", "PL", "OLAK", "MPREb_")
_MOD_ANIMO = (
    r"(?:\s+(?:suave|relajante|instrumental|concentrado|tranquilo|tranquila|"
    r"mejor|sin\s+letra|en\s+espanol|en\s+ingles|por\s+favor|chill|lofi|lo-fi|"
    r"focus|ambient)){0,3}"
)
_PATRON_INTENCION_ANIMO_PARA = re.compile(
    rf"^(?:musica\s+)?para\s+(?:estudiar|dormir|entrenar|trabajar|relajarse|"
    rf"concentrarse|correr|leer){_MOD_ANIMO}$"
)
_PATRON_INTENCION_ANIMO_MOOD = re.compile(
    rf"^(?:musica\s+)?(?:chill|lofi|lo-fi|relajante|tranquila|focus|ambient){_MOD_ANIMO}$"
)
_PATRON_INTENCION_GENERO = re.compile(
    r"^(?:musica\s+(?:de\s+)?)?(?:rock|pop|jazz|regueton|reggaeton|rap|trap|metal|indie|"
    r"electronica|cumbia|salsa|clasica|acustica|blues|funk|soul|synthwave)\b"
    r"(?:\s+(?:clasico|pesado|alternativo|latino|espanol|suave|chill))?$"
)
_PATRON_INTENCION_ARTISTA = re.compile(
    r"^(?:canciones|temas|rolas|m[uú]sica|musica|algo)\s+de\s+(.+)$",
    re.IGNORECASE,
)
_PATRON_PREFIJO_ARTISTA = re.compile(
    r"^(?:canciones\s+de|temas\s+de|rolas\s+de|m[uú]sica\s+de|musica\s+de|algo\s+de)\s+",
    re.IGNORECASE,
)
_PATRON_RADIO_DE = re.compile(r"^(?:(?:una|la)\s+)?radio\s+de\s+(.+)$", re.IGNORECASE)
_PREFIJOS_TOP_SONGS_NO_RADIO: tuple[str, ...] = ("PL", "OLAK", "RDAMPL", "RDCLAK")
_STOPWORDS_ARTISTA: frozenset[str] = frozenset({
    "de", "del", "la", "las", "el", "los", "the", "and", "y", "of",
})
_MARCADORES_PRESENTING_TOP: tuple[str, ...] = (
    "presentando a ",
    "presentando ",
    "presenting ",
    "this is ",
    "top songs",
    "canciones populares",
    "canciones principales",
    "exitos",
    "esenciales",
)
_TITULOS_ESTANTE_CANCIONES_ARTISTA: frozenset[str] = frozenset({
    "canciones",
    "canciones populares",
    "canciones principales",
    "songs",
    "top songs",
    "popular songs",
})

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
    if parsed.port not in (None, 443):
        raise ValueError(f"Puerto no permitido en deep-link: {parsed.port!r}.")
    if parsed.params != "":
        raise ValueError("Parámetros de ruta no permitidos en deep-link.")
    if parsed.fragment != "":
        raise ValueError("Fragmento no permitido en deep-link.")

    host = (parsed.hostname or "").lower()
    if host not in _HOSTS_DEEPLINK_PERMITIDOS:
        raise ValueError(f"Host no permitido para deep-link: {host!r}.")

    ruta_raw = parsed.path or ""
    ruta = urllib.parse.unquote(ruta_raw)
    if ".." in ruta or "\\" in ruta or any(ord(c) < 32 or ord(c) == 127 for c in ruta):
        raise ValueError("Ruta inválida en deep-link.")

    if host == "youtu.be":
        if parsed.query != "":
            raise ValueError("Parámetros de consulta no permitidos para youtu.be.")
        if not _PATRON_ID_YOUTU_BE.fullmatch(ruta):
            raise ValueError("Ruta inválida para youtu.be: se esperaba /<id>.")
    else:
        if ruta == "/watch":
            pares = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            params: dict[str, str] = {}
            for k, val in pares:
                if k in params or k not in ("v", "list"):
                    raise ValueError(f"Parámetro de consulta no permitido en /watch: {k!r}.")
                params[k] = val
            vid = params.get("v", "")
            if not vid or not _PATRON_VIDEO_ID.fullmatch(vid):
                raise ValueError("Parámetro 'v' inválido o faltante en /watch.")
            if "list" in params:
                pid = params["list"]
                if not pid or not _PATRON_PLAYLIST_ID.fullmatch(pid):
                    raise ValueError("Parámetro 'list' inválido en /watch.")
        elif ruta == "/playlist":
            pares = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            if len(pares) != 1 or pares[0][0] != "list":
                raise ValueError("Ruta /playlist requiere únicamente el parámetro 'list'.")
            pid = pares[0][1]
            if not pid or not _PATRON_PLAYLIST_ID.fullmatch(pid):
                raise ValueError("Parámetro 'list' inválido en /playlist.")
        elif re.fullmatch(r"/browse/[A-Za-z0-9_-]{2,64}", ruta):
            if parsed.query != "":
                raise ValueError("Parámetros de consulta no permitidos para /browse/.")
        else:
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


def _texto_runs_ytm(obj: Any) -> str:
    """Concatena runs[].text o devuelve simpleText de un nodo InnerTube."""
    if not isinstance(obj, Mapping):
        return ""
    simple = obj.get("simpleText")
    if isinstance(simple, str):
        return simple.strip()
    runs = obj.get("runs")
    if isinstance(runs, list):
        return "".join(str(r.get("text") or "") for r in runs if isinstance(r, Mapping)).strip()
    return ""


def _normalizar_texto_ytm(texto: str) -> str:
    """Normaliza texto a minúsculas y sin tildes para comparaciones seguras."""
    descompuesto = unicodedata.normalize("NFD", (texto or "").strip().lower())
    sin_tildes = "".join(c for c in descompuesto if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", sin_tildes).strip()


def _es_pedido_explicito_radio(texto: str) -> bool:
    """True si el pedido del usuario menciona explícitamente la palabra 'radio'."""
    return bool(re.search(r"\bradio\b", _normalizar_texto_ytm(texto)))


def _normalizar_intencion_musica(consulta: str, tipo: str) -> tuple[str, str]:
    """Distingue intención puntual (cancion) vs artista en general vs género/ánimo."""
    texto = re.sub(r"\s+", " ", (consulta or "").strip())
    tipo_norm = (tipo or "cancion").strip().lower()
    if not texto:
        return "", tipo_norm

    if tipo_norm == "artista":
        m_rad = _PATRON_RADIO_DE.match(texto)
        if m_rad and m_rad.group(1).strip():
            texto = m_rad.group(1).strip()
        limpio = _PATRON_PREFIJO_ARTISTA.sub("", texto).strip()
        return (limpio if limpio else texto), "artista"

    if tipo_norm in ("genero", "animo", "playlist"):
        return texto, tipo_norm

    if tipo_norm == "cancion":
        m_rad = _PATRON_RADIO_DE.match(texto)
        if m_rad:
            grupo = m_rad.group(1).strip()
            grupo_norm = _normalizar_texto_ytm(grupo)
            if grupo:
                if (
                    _PATRON_INTENCION_ANIMO_PARA.search(grupo_norm)
                    or _PATRON_INTENCION_ANIMO_MOOD.search(grupo_norm)
                ):
                    return grupo, "animo"
                if _PATRON_INTENCION_GENERO.search(grupo_norm):
                    return grupo, "genero"
                return grupo, "artista"

        texto_norm = _normalizar_texto_ytm(texto)
        if _PATRON_INTENCION_ANIMO_PARA.search(texto_norm) or _PATRON_INTENCION_ANIMO_MOOD.search(texto_norm):
            return texto, "animo"
        if _PATRON_INTENCION_GENERO.search(texto_norm):
            return texto, "genero"
        m_art = _PATRON_INTENCION_ARTISTA.match(texto)
        if m_art:
            grupo = m_art.group(1).strip()
            grupo_norm = _normalizar_texto_ytm(grupo)
            if grupo:
                if (
                    _PATRON_INTENCION_ANIMO_PARA.search(grupo_norm)
                    or _PATRON_INTENCION_ANIMO_MOOD.search(grupo_norm)
                ):
                    return grupo, "animo"
                if _PATRON_INTENCION_GENERO.search(grupo_norm):
                    return grupo, "genero"
                return grupo, "artista"

    return texto, tipo_norm


def _es_estante_destacada(titulo: str) -> bool:
    low = _normalizar_texto_ytm(titulo)
    return "playlists destacadas" in low or "featured playlists" in low


def _clasificar_estante_ytm(titulo: str, *, es_card: bool = False) -> str:
    low = (titulo or "").strip().lower()
    if any(k in low for k in ("canciones", "songs", "canción", "song")):
        return "song"
    if any(k in low for k in ("playlists", "listas", "playlist", "lista")):
        return "playlist"
    if re.search(r"\b(?:radio|mix|mixes)\b", low):
        return "radio"
    if any(k in low for k in ("álbumes", "albumes", "albums", "álbum", "album")):
        return "album"
    if any(k in low for k in ("artistas", "artists", "artista", "artist")):
        return "artist"
    if "video" in low:
        return "video"
    if es_card or "top result" in low or "resultado principal" in low:
        return "top"
    return "otro"


def _clasificar_por_subtitulo_ytm(subtitulo_texto: str, cat_estante: str) -> str:
    if cat_estante in ("song", "playlist", "album", "video", "radio", "artist"):
        return cat_estante
    low = (subtitulo_texto or "").strip().lower()
    if any(k in low for k in ("canción", "cancion", "song")):
        return "song"
    if any(k in low for k in ("playlist", "lista")):
        return "playlist"
    if re.search(r"\b(?:radio|mix)\b", low):
        return "radio"
    if any(k in low for k in ("álbum", "album")):
        return "album"
    if any(k in low for k in ("artista", "artist")):
        return "artist"
    if "video" in low:
        return "video"
    return cat_estante


def _es_fan_lyrics_item(item: Mapping[str, Any]) -> bool:
    texto_chk = f"{item.get('title') or ''} {item.get('artist') or ''}".lower()
    return any(p in texto_chk for p in _PALABRAS_FAN_LYRICS)


def _extraer_list_id_url(url: str) -> Optional[str]:
    if not url:
        return None
    try:
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        vals = qs.get("list")
        if vals and vals[0]:
            return vals[0].strip()
        if parsed.path.startswith("/browse/"):
            return parsed.path[len("/browse/"):].strip()
    except Exception:
        return None
    return None


def _clasificar_tipo_contenido(
    item: Mapping[str, Any],
    tipo_busqueda: str,
    url_reproduccion: str,
) -> str:
    """Clasifica un resultado como 'tema', 'playlist' o 'radio'."""
    if tipo_busqueda == "cancion" and item.get("video_id"):
        return "tema"
    pid_raw = (
        str(item.get("playlist_id") or "").strip()
        or str(item.get("browse_id") or "").strip()
        or str(_extraer_list_id_url(url_reproduccion) or "").strip()
    )
    pid_limpio = pid_raw[2:] if pid_raw.startswith("VL") else pid_raw
    cat = str(item.get("categoria") or "").strip().lower()
    tit_norm = _normalizar_texto_ytm(str(item.get("title") or ""))
    url_str = str(url_reproduccion or "")

    if pid_limpio.startswith(("RDCLAK", "RDAMPL", "PL")) or pid_raw.startswith("VL"):
        return "playlist"
    if (
        cat == "radio"
        or re.search(r"\bradio\b", tit_norm)
        or pid_limpio.startswith(("RDEM", "RDAM", "RDAT"))
        or pid_limpio.startswith("RD")
    ):
        return "radio"
    if (
        cat == "playlist"
        or "/playlist?list=" in url_str
        or "/browse/VL" in url_str
    ):
        return "playlist"
    return "tema"


def _es_coleccion_playlist_o_radio(item: Mapping[str, Any]) -> bool:
    cat = str(item.get("categoria") or "").lower()
    tc = str(item.get("tipo_contenido") or "").lower()
    if cat in ("album", "song", "video") and tc not in ("playlist", "radio"):
        return False
    if cat in ("playlist", "radio") or tc in ("playlist", "radio"):
        return True
    pid_raw = str(item.get("playlist_id") or item.get("browse_id") or "").strip()
    pid_sin_vl = pid_raw[2:] if pid_raw.startswith("VL") else pid_raw
    url_str = str(item.get("url") or "")
    if pid_sin_vl.startswith(("RDCLAK", "RDEM", "RDAMPL", "RD", "PL")):
        return True
    return "/playlist?list=" in url_str or "/browse/VL" in url_str


def _coincide_playlist_oficial_artista(item: Mapping[str, Any], consulta: str) -> bool:
    cons_norm = _normalizar_texto_ytm(consulta)
    if not cons_norm:
        return True
    haystack = _normalizar_texto_ytm(f"{item.get('title') or ''} {item.get('artist') or ''}")
    if re.search(rf"\b{re.escape(cons_norm)}\b", haystack):
        return True
    tokens = [t for t in re.split(r"[^a-z0-9]+", cons_norm) if t and t not in _STOPWORDS_ARTISTA]
    if not tokens:
        return False
    return all(re.search(rf"\b{re.escape(tok)}\b", haystack) for tok in tokens)


def _es_playlist_o_radio_artista_oficial(item: Mapping[str, Any], consulta: str) -> bool:
    if _es_fan_lyrics_item(item):
        return False
    if not _es_coleccion_playlist_o_radio(item):
        return False
    pid_raw = str(item.get("playlist_id") or item.get("browse_id") or "").strip()
    pid_sin_vl = pid_raw[2:] if pid_raw.startswith("VL") else pid_raw
    es_oficial = (
        bool(item.get("es_oficial"))
        or pid_raw.startswith(("RDCLAK", "VLRDCLAK", "RDEM", "RDAMPL"))
        or pid_sin_vl.startswith(("RDCLAK", "RDEM", "RDAMPL"))
    )
    if not es_oficial:
        return False
    return _coincide_playlist_oficial_artista(item, consulta)


def _extraer_channel_id_endpoint(endpoint: Any) -> Optional[str]:
    """Extrae browseEndpoint.browseId solo si es un channelId UC... válido."""
    if not isinstance(endpoint, Mapping):
        return None
    browse_ep = endpoint.get("browseEndpoint")
    if not isinstance(browse_ep, Mapping):
        return None
    cand = str(browse_ep.get("browseId") or "").strip()
    if cand and _PATRON_CHANNEL_ID.fullmatch(cand):
        return cand
    return None


def _es_radio_item(item: Mapping[str, Any]) -> bool:
    """True si el item corresponde a una radio/mix continuo (RDEM/RDAM/RDAT, excluyendo RDCLAK/RDAMPL)."""
    cat = str(item.get("categoria") or "").strip().lower()
    tc = str(item.get("tipo_contenido") or "").strip().lower()
    if cat == "radio" or tc == "radio":
        return True
    pid_raw = str(item.get("playlist_id") or item.get("browse_id") or "").strip()
    pid_sin_vl = pid_raw[2:] if pid_raw.startswith("VL") else pid_raw
    if pid_sin_vl.startswith(("RDCLAK", "RDAMPL")):
        return False
    return pid_sin_vl.startswith(("RDEM", "RDAM", "RDAT"))


def _es_playlist_oficial_artista_no_radio(item: Mapping[str, Any], consulta: str) -> bool:
    return _es_playlist_o_radio_artista_oficial(item, consulta) and not _es_radio_item(item)


def _es_radio_oficial_artista(item: Mapping[str, Any], consulta: str) -> bool:
    return _es_playlist_o_radio_artista_oficial(item, consulta) and _es_radio_item(item)


def _es_playlist_presenting_o_top(item: Mapping[str, Any], consulta: str) -> bool:
    if not _es_playlist_o_radio_artista_oficial(item, consulta):
        return False
    tit_norm = _normalizar_texto_ytm(str(item.get("title") or ""))
    return any(m in tit_norm for m in _MARCADORES_PRESENTING_TOP)


def _normalizar_playlist_id_reproducible(pid: Optional[str]) -> Optional[str]:
    """Normaliza un playlist_id o browse_id VL* a un ID reproducible (PL/OLAK/RD)."""
    cand = str(pid or "").strip()
    if not cand:
        return None
    if cand.startswith("VL"):
        sin_vl = cand[2:]
        if sin_vl.startswith(("PL", "OLAK", "RD")) and _PATRON_PLAYLIST_ID.fullmatch(sin_vl):
            return sin_vl
        return None
    if cand.startswith(("PL", "OLAK", "RD")) and _PATRON_PLAYLIST_ID.fullmatch(cand):
        return cand
    return None


def _extraer_artista_runs_ytm(obj: Any) -> str:
    """Extrae el artista desde flexColumns[1] o subtitle.runs omitiendo ruido."""
    if not isinstance(obj, Mapping):
        return ""
    runs = obj.get("runs")
    if not isinstance(runs, list):
        return ""
    partes: list[str] = []
    for run in runs:
        if not isinstance(run, Mapping):
            continue
        txt = str(run.get("text") or "").strip()
        if not txt:
            continue
        if txt in ("•", "·", "|", "-", ","):
            if partes:
                break
            continue
        low = txt.lower()
        if low in _ETIQUETAS_TIPO_YTM:
            continue
        if _PATRON_DURACION_YTM.fullmatch(txt):
            continue
        if _PATRON_CONTEO_YTM.fullmatch(low):
            continue
        partes.append(txt)
    artista = " ".join(partes)
    artista = re.sub(r"\s*&\s*", " & ", artista)
    artista = re.sub(r"\s*,\s*", ", ", artista)
    artista = re.sub(r"\s{2,}", " ", artista).strip(" •·|-")
    return artista[:80]


def _extraer_ids_endpoint_ytm(endpoint: Any) -> tuple[Optional[str], Optional[str], Optional[str]]:
    if not isinstance(endpoint, Mapping):
        return None, None, None
    vid: Optional[str] = None
    pid: Optional[str] = None
    bid: Optional[str] = None

    watch_ep = endpoint.get("watchEndpoint")
    if isinstance(watch_ep, Mapping):
        cand_vid = str(watch_ep.get("videoId") or "").strip()
        if cand_vid and _PATRON_VIDEO_ID.fullmatch(cand_vid):
            vid = cand_vid
        cand_pid = str(watch_ep.get("playlistId") or "").strip()
        if cand_pid and _PATRON_PLAYLIST_ID.fullmatch(cand_pid):
            pid = cand_pid

    watch_pl_ep = endpoint.get("watchPlaylistEndpoint")
    if isinstance(watch_pl_ep, Mapping) and pid is None:
        cand_pid = str(watch_pl_ep.get("playlistId") or "").strip()
        if cand_pid and _PATRON_PLAYLIST_ID.fullmatch(cand_pid):
            pid = cand_pid

    browse_ep = endpoint.get("browseEndpoint")
    if isinstance(browse_ep, Mapping):
        cand_bid = str(browse_ep.get("browseId") or "").strip()
        if cand_bid.startswith(_PREFIJOS_BROWSE_VALIDOS) and _PATRON_PLAYLIST_ID.fullmatch(cand_bid):
            bid = cand_bid

    return vid, pid, bid


def _extraer_item_web_remix(
    item: Mapping[str, Any],
    cat_estante: str,
    *,
    es_destacada: bool = False,
) -> Optional[dict[str, Any]]:
    vid: Optional[str] = None
    pid: Optional[str] = None
    bid: Optional[str] = None

    pl_item_data = item.get("playlistItemData")
    if isinstance(pl_item_data, Mapping):
        cand_vid = str(pl_item_data.get("videoId") or "").strip()
        if cand_vid and _PATRON_VIDEO_ID.fullmatch(cand_vid):
            vid = cand_vid

    endpoints: list[Any] = []
    for ov_key in ("overlay", "thumbnailOverlay"):
        ov = item.get(ov_key)
        if isinstance(ov, Mapping):
            play_btn = (
                ov.get("musicItemThumbnailOverlayRenderer", {})
                .get("content", {})
                .get("musicPlayButtonRenderer", {})
            )
            if isinstance(play_btn, Mapping):
                endpoints.append(play_btn.get("playNavigationEndpoint"))

    endpoints.append(item.get("navigationEndpoint"))
    endpoints.append(item.get("onTap"))

    titulo = ""
    subtitulo_obj: Any = None
    flex_cols = item.get("flexColumns")
    if isinstance(flex_cols, list) and flex_cols:
        col0 = flex_cols[0]
        if isinstance(col0, Mapping):
            text0 = col0.get("musicResponsiveListItemFlexColumnRenderer", {}).get("text", {})
            if isinstance(text0, Mapping):
                titulo = _texto_runs_ytm(text0)
                runs0 = text0.get("runs")
                if isinstance(runs0, list) and runs0 and isinstance(runs0[0], Mapping):
                    endpoints.append(runs0[0].get("navigationEndpoint"))
        if len(flex_cols) > 1 and isinstance(flex_cols[1], Mapping):
            subtitulo_obj = flex_cols[1].get("musicResponsiveListItemFlexColumnRenderer", {}).get("text", {})

    if not titulo:
        title_node = item.get("title")
        if isinstance(title_node, Mapping):
            titulo = _texto_runs_ytm(title_node)
            runs_t = title_node.get("runs")
            if isinstance(runs_t, list) and runs_t and isinstance(runs_t[0], Mapping):
                endpoints.append(runs_t[0].get("navigationEndpoint"))

    if subtitulo_obj is None and isinstance(item.get("subtitle"), Mapping):
        subtitulo_obj = item.get("subtitle")

    artist_browse_id: Optional[str] = None
    for ep in endpoints:
        if artist_browse_id is None:
            artist_browse_id = _extraer_channel_id_endpoint(ep)
        ev, ep_id, eb = _extraer_ids_endpoint_ytm(ep)
        if vid is None and ev is not None:
            vid = ev
        if pid is None and ep_id is not None:
            pid = ep_id
        if bid is None and eb is not None:
            bid = eb

    # Inspeccionar botones (ej. tarjeta de artista con Aleatorio / Reproducir / Radio)
    desde_boton_radio = False
    botones = item.get("buttons")
    if isinstance(botones, list):
        cand_shuffle: Optional[tuple[Optional[str], Optional[str], Optional[str]]] = None
        cand_radio: Optional[tuple[Optional[str], Optional[str], Optional[str]]] = None
        cand_otro: Optional[tuple[Optional[str], Optional[str], Optional[str]]] = None
        for btn in botones:
            if not isinstance(btn, Mapping):
                continue
            etiqueta_btn = ""
            ep_btn: Any = None
            if isinstance(btn.get("buttonRenderer"), Mapping):
                br = btn["buttonRenderer"]
                etiqueta_btn = _texto_runs_ytm(br.get("text"))
                if not etiqueta_btn:
                    acc = br.get("accessibilityData", {}).get("accessibilityData", {})
                    if isinstance(acc, Mapping):
                        etiqueta_btn = str(acc.get("label") or "")
                if not etiqueta_btn and isinstance(br.get("accessibility"), Mapping):
                    etiqueta_btn = str(br["accessibility"].get("label") or "")
                ep_btn = br.get("navigationEndpoint") or br.get("command")
            elif isinstance(btn.get("musicPlayButtonRenderer"), Mapping):
                mp = btn["musicPlayButtonRenderer"]
                ep_btn = mp.get("playNavigationEndpoint")
            if ep_btn is None:
                continue
            bv, bp, bb = _extraer_ids_endpoint_ytm(ep_btn)
            if bv is None and bp is None and bb is None:
                continue
            etq_norm = _normalizar_texto_ytm(etiqueta_btn)
            es_btn_radio = "radio" in etq_norm or bool(bp and bp.startswith("RDEM"))
            es_btn_shuffle = any(k in etq_norm for k in ("aleatorio", "shuffle", "reproducir", "play"))
            if es_btn_radio and cand_radio is None:
                cand_radio = (bv, bp, bb)
            elif es_btn_shuffle and not (bp and bp.startswith("RDEM")) and cand_shuffle is None:
                cand_shuffle = (bv, bp, bb)
            elif cand_otro is None:
                cand_otro = (bv, bp, bb)

        if vid is None and pid is None and bid is None:
            if cand_shuffle is not None:
                vid, pid, bid = cand_shuffle
            elif cand_radio is not None:
                vid, pid, bid = cand_radio
                desde_boton_radio = True
            elif cand_otro is not None:
                vid, pid, bid = cand_otro
        elif vid is None and pid is None:
            if cand_shuffle is not None:
                bv, bp, bb = cand_shuffle
                if bv is not None:
                    vid = bv
                if bp is not None:
                    pid = bp
                if bid is None and bb is not None:
                    bid = bb
            elif cand_radio is not None:
                bv, bp, bb = cand_radio
                if bv is not None:
                    vid = bv
                if bp is not None:
                    pid = bp
                    desde_boton_radio = True
                if bid is None and bb is not None:
                    bid = bb

    url: Optional[str] = None
    if vid is not None:
        if (
            pid is not None
            and pid.startswith(("PL", "OLAK", "RD"))
            and _PATRON_PLAYLIST_ID.fullmatch(pid)
        ):
            url = f"https://music.youtube.com/watch?v={vid}&list={pid}"
        else:
            url = f"https://music.youtube.com/watch?v={vid}"
    elif pid is not None and pid.startswith(("PL", "OLAK", "RD")):
        url = f"https://music.youtube.com/playlist?list={pid}"
    elif bid is not None and bid.startswith(("VL", "MPREb_")):
        url = f"https://music.youtube.com/browse/{bid}"
    elif bid is not None and bid.startswith(("PL", "OLAK")):
        url = f"https://music.youtube.com/playlist?list={bid}"
        if pid is None:
            pid = bid
    elif pid is not None and pid.startswith(("PL", "OLAK", "RD")) and _PATRON_PLAYLIST_ID.fullmatch(pid):
        url = f"https://music.youtube.com/playlist?list={pid}"

    if not url:
        return None
    try:
        url_segura = validar_deeplink_youtube(url)
    except ValueError:
        return None

    subtitulo_txt = _texto_runs_ytm(subtitulo_obj)
    artista = _extraer_artista_runs_ytm(subtitulo_obj)
    categoria = _clasificar_por_subtitulo_ytm(subtitulo_txt, cat_estante)
    if desde_boton_radio and categoria not in ("song", "playlist"):
        categoria = "radio"
        if titulo and "radio" not in _normalizar_texto_ytm(titulo):
            titulo = f"{titulo.strip()} Radio"

    playlist_id_out = pid or bid
    pid_norm = str(playlist_id_out or "").strip()
    pid_sin_vl = pid_norm[2:] if pid_norm.startswith("VL") else pid_norm
    sub_norm = _normalizar_texto_ytm(subtitulo_txt)
    art_norm = _normalizar_texto_ytm(artista)
    tokens_sub = [t.strip() for t in re.split(r"[•·|]", sub_norm) if t.strip()]
    es_autor_ytm = art_norm == "youtube music" or "youtube music" in tokens_sub
    es_oficial = bool(
        es_autor_ytm
        or es_destacada
        or pid_sin_vl.startswith(("RDCLAK", "RDEM", "RDAMPL"))
    )

    item_out: dict[str, Any] = {
        "video_id": vid,
        "playlist_id": playlist_id_out,
        "browse_id": bid,
        "artist_browse_id": artist_browse_id,
        "title": titulo.strip()[:120],
        "artist": artista,
        "url": url_segura,
        "categoria": categoria,
        "es_oficial": es_oficial,
        "es_destacada": bool(es_destacada),
    }
    tipo_busqueda_item = "cancion" if (categoria in ("song", "video") and vid is not None) else ""
    item_out["tipo_contenido"] = _clasificar_tipo_contenido(item_out, tipo_busqueda_item, url_segura)
    return item_out


def _recolectar_estantes_web_remix(data: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    estantes: list[tuple[str, Mapping[str, Any]]] = []
    tabs = (
        data.get("contents", {})
        .get("tabbedSearchResultsRenderer", {})
        .get("tabs", [])
    )
    if isinstance(tabs, list):
        for tab in tabs:
            if not isinstance(tab, Mapping):
                continue
            secciones = (
                tab.get("tabRenderer", {})
                .get("content", {})
                .get("sectionListRenderer", {})
                .get("contents", [])
            )
            if not isinstance(secciones, list):
                continue
            for sec in secciones:
                if not isinstance(sec, Mapping):
                    continue
                if isinstance(sec.get("musicCardShelfRenderer"), Mapping):
                    estantes.append(("card", sec["musicCardShelfRenderer"]))
                if isinstance(sec.get("musicShelfRenderer"), Mapping):
                    estantes.append(("shelf", sec["musicShelfRenderer"]))

    if estantes:
        return estantes

    # Búsqueda recursiva acotada si la estructura varía
    pila: list[tuple[Any, int]] = [(data, 0)]
    nodos_vistos = 0
    while pila and nodos_vistos < 4000:
        actual, prof = pila.pop()
        nodos_vistos += 1
        if prof > 12:
            continue
        if isinstance(actual, Mapping):
            if isinstance(actual.get("musicCardShelfRenderer"), Mapping):
                estantes.append(("card", actual["musicCardShelfRenderer"]))
            if isinstance(actual.get("musicShelfRenderer"), Mapping):
                estantes.append(("shelf", actual["musicShelfRenderer"]))
            for v in actual.values():
                if isinstance(v, (Mapping, list)):
                    pila.append((v, prof + 1))
        elif isinstance(actual, list):
            for elem in reversed(actual):
                if isinstance(elem, (Mapping, list)):
                    pila.append((elem, prof + 1))
    return estantes


def _puntaje_item_web_remix(item: Mapping[str, Any], tipo: str, consulta: str = "") -> int:
    cat = str(item.get("categoria") or "otro")
    vid = item.get("video_id")
    pid = str(item.get("playlist_id") or "")
    bid = str(item.get("browse_id") or "")
    pid_raw = pid or bid
    pid_sin_vl = pid_raw[2:] if pid_raw.startswith("VL") else pid_raw
    es_fan = _es_fan_lyrics_item(item)
    penalizacion_fan = 10 if es_fan else 0
    es_pl_o_radio = _es_coleccion_playlist_o_radio(item)
    es_oficial = bool(item.get("es_oficial")) or pid_sin_vl.startswith(
        ("RDCLAK", "RDEM", "RDAMPL")
    )

    if tipo == "artista":
        if (
            item.get("fuente_artista") == "perfil_top_songs"
            or (_es_playlist_presenting_o_top(item, consulta) and not _es_radio_item(item))
            or (
                _es_playlist_oficial_artista_no_radio(item, consulta)
                and (bool(item.get("es_destacada")) or pid_sin_vl.startswith(("RDCLAK", "RDAMPL")))
            )
        ):
            base = 0
        elif _es_playlist_oficial_artista_no_radio(item, consulta):
            base = 1
        elif es_pl_o_radio and not _es_radio_item(item) and not es_fan:
            base = 2
        elif cat == "song" and vid and not es_fan:
            base = 3
        elif _es_radio_oficial_artista(item, consulta) or (es_pl_o_radio and _es_radio_item(item)):
            base = 4
        else:
            base = 5
    elif tipo in ("genero", "animo"):
        es_id_pl = pid_sin_vl.startswith(("RDCLAK", "RD", "PL")) or pid_raw.startswith(("VL", "PL", "RD"))
        if es_oficial and (cat in ("playlist", "radio") or es_id_pl):
            base = 0
        elif es_pl_o_radio and not es_fan:
            base = 1
        elif cat == "album" or bid.startswith("MPREb_") or pid.startswith("MPREb_"):
            base = 2
        elif cat == "song" and vid and not es_fan:
            base = 3
        elif vid:
            base = 4
        else:
            base = 5
    elif tipo == "playlist":
        if es_oficial and es_pl_o_radio:
            base = 0
        elif cat in ("playlist", "radio") or pid.startswith(("VL", "PL", "OLAK")) or bid.startswith(("VL", "PL", "OLAK")):
            base = 1
        elif cat == "album" or pid.startswith("MPREb_") or bid.startswith("MPREb_"):
            base = 2
        elif cat == "song":
            base = 3
        else:
            base = 4
    else:
        if cat == "song" and vid:
            base = 0
        elif cat == "top" and vid:
            base = 1
        elif vid:
            base = 2
        else:
            base = 4
    return base + penalizacion_fan


def _extraer_artist_browse_id_web_remix(data: Mapping[str, Any], consulta: str) -> Optional[str]:
    """Busca un channelId UC... del artista priorizando coincidencia exacta sobre parcial."""
    if not isinstance(data, Mapping) or not (consulta or "").strip():
        return None
    cons_norm = _normalizar_texto_ytm(consulta)
    if not cons_norm:
        return None
    estantes = _recolectar_estantes_web_remix(data)

    def _candidato_de_nodo(nodo_item: Mapping[str, Any]) -> tuple[Optional[str], bool]:
        titulo = ""
        eps: list[Any] = [nodo_item.get("navigationEndpoint"), nodo_item.get("onTap")]
        flex_cols = nodo_item.get("flexColumns")
        if isinstance(flex_cols, list) and flex_cols and isinstance(flex_cols[0], Mapping):
            text0 = flex_cols[0].get("musicResponsiveListItemFlexColumnRenderer", {}).get("text", {})
            if isinstance(text0, Mapping):
                titulo = _texto_runs_ytm(text0)
                runs0 = text0.get("runs")
                if isinstance(runs0, list) and runs0 and isinstance(runs0[0], Mapping):
                    eps.append(runs0[0].get("navigationEndpoint"))
        if not titulo and isinstance(nodo_item.get("title"), Mapping):
            title_node = nodo_item["title"]
            titulo = _texto_runs_ytm(title_node)
            runs_t = title_node.get("runs")
            if isinstance(runs_t, list) and runs_t and isinstance(runs_t[0], Mapping):
                eps.append(runs_t[0].get("navigationEndpoint"))
        if not titulo:
            return None, False
        es_exacta = _normalizar_texto_ytm(titulo) == cons_norm
        if not es_exacta and not _coincide_playlist_oficial_artista({"title": titulo, "artist": ""}, consulta):
            return None, False
        for ep in eps:
            cid = _extraer_channel_id_endpoint(ep)
            if cid is not None:
                return cid, es_exacta
        return None, False

    primer_parcial: Optional[str] = None
    for clase, nodo in estantes:
        if clase == "card":
            header = nodo.get("header", {}).get("musicCardShelfHeaderBasicRenderer", {})
            titulo_est = _texto_runs_ytm(header.get("title", {})) if isinstance(header, Mapping) else ""
            if _clasificar_estante_ytm(titulo_est, es_card=True) in ("artist", "top"):
                cid, es_exacta = _candidato_de_nodo(nodo)
                if cid is not None:
                    if es_exacta:
                        return cid
                    if primer_parcial is None:
                        primer_parcial = cid
        else:
            titulo_est = _texto_runs_ytm(nodo.get("title", {}))
            if _clasificar_estante_ytm(titulo_est, es_card=False) in ("artist", "top"):
                items = nodo.get("contents")
                if isinstance(items, list):
                    for entry in items:
                        if not isinstance(entry, Mapping):
                            continue
                        resp_item = entry.get("musicResponsiveListItemRenderer")
                        if isinstance(resp_item, Mapping):
                            cid, es_exacta = _candidato_de_nodo(resp_item)
                            if cid is not None:
                                if es_exacta:
                                    return cid
                                if primer_parcial is None:
                                    primer_parcial = cid
    return primer_parcial


def _extraer_resultados_web_remix(
    data: Mapping[str, Any],
    limite: int,
    *,
    tipo: str = "cancion",
    consulta: str = "",
) -> list[dict[str, Any]]:
    """Extrae y prioriza resultados oficiales desde la respuesta JSON WEB_REMIX."""
    if not isinstance(data, Mapping):
        return []
    estantes = _recolectar_estantes_web_remix(data)
    if not estantes:
        return []

    candidatos: list[tuple[int, int, str, dict[str, Any]]] = []
    idx = 0

    for clase, nodo in estantes:
        if clase == "card":
            header = nodo.get("header", {}).get("musicCardShelfHeaderBasicRenderer", {})
            titulo_est = _texto_runs_ytm(header.get("title", {})) if isinstance(header, Mapping) else ""
            cat_est = _clasificar_estante_ytm(titulo_est, es_card=True)
            es_dest = _es_estante_destacada(titulo_est)
            item_card = _extraer_item_web_remix(nodo, cat_est, es_destacada=es_dest)
            if item_card is not None:
                clave = (
                    f"v:{item_card['video_id']}"
                    if item_card["video_id"]
                    else f"p:{item_card['playlist_id']}"
                    if item_card["playlist_id"]
                    else f"u:{item_card['url']}"
                )
                candidatos.append((_puntaje_item_web_remix(item_card, tipo, consulta), idx, clave, item_card))
                idx += 1
            sub_items = nodo.get("contents")
            if isinstance(sub_items, list):
                for sub in sub_items:
                    if not isinstance(sub, Mapping):
                        continue
                    resp_item = sub.get("musicResponsiveListItemRenderer")
                    if not isinstance(resp_item, Mapping):
                        continue
                    ext = _extraer_item_web_remix(resp_item, cat_est, es_destacada=es_dest)
                    if ext is None:
                        continue
                    clave = (
                        f"v:{ext['video_id']}"
                        if ext["video_id"]
                        else f"p:{ext['playlist_id']}"
                        if ext["playlist_id"]
                        else f"u:{ext['url']}"
                    )
                    candidatos.append((_puntaje_item_web_remix(ext, tipo, consulta), idx, clave, ext))
                    idx += 1
        else:
            titulo_est = _texto_runs_ytm(nodo.get("title", {}))
            cat_est = _clasificar_estante_ytm(titulo_est, es_card=False)
            es_dest = _es_estante_destacada(titulo_est)
            items = nodo.get("contents")
            if not isinstance(items, list):
                continue
            for entry in items:
                if not isinstance(entry, Mapping):
                    continue
                resp_item = entry.get("musicResponsiveListItemRenderer")
                if not isinstance(resp_item, Mapping):
                    continue
                ext = _extraer_item_web_remix(resp_item, cat_est, es_destacada=es_dest)
                if ext is None:
                    continue
                clave = (
                    f"v:{ext['video_id']}"
                    if ext["video_id"]
                    else f"p:{ext['playlist_id']}"
                    if ext["playlist_id"]
                    else f"u:{ext['url']}"
                )
                candidatos.append((_puntaje_item_web_remix(ext, tipo, consulta), idx, clave, ext))
                idx += 1

    mejores: dict[str, tuple[int, int, dict[str, Any]]] = {}
    for score, orden, clave, item in candidatos:
        prev = mejores.get(clave)
        if prev is None or (score, orden) < (prev[0], prev[1]):
            mejores[clave] = (score, orden, item)

    ordenados = sorted(mejores.values(), key=lambda x: (x[0], x[1]))
    salida: list[dict[str, Any]] = []
    for _, _, item in ordenados[:limite]:
        tipo_cont = _clasificar_tipo_contenido(item, tipo, item["url"])
        cid_item = item.get("artist_browse_id")
        cid_verif = bool(
            cid_item
            and str(item.get("categoria") or "") in ("artist", "top", "radio")
            and _coincide_playlist_oficial_artista(item, consulta)
        )
        salida.append({
            "video_id": item["video_id"],
            "playlist_id": item["playlist_id"],
            "artist_browse_id": cid_item,
            "artist_browse_id_verificado": cid_verif,
            "title": item["title"],
            "artist": item["artist"],
            "url": item["url"],
            "categoria": item["categoria"],
            "es_oficial": bool(item.get("es_oficial")),
            "tipo_contenido": tipo_cont,
        })
    if (
        tipo == "artista"
        and salida
        and not any(r.get("artist_browse_id") and r.get("artist_browse_id_verificado") for r in salida)
    ):
        cid_extra = _extraer_artist_browse_id_web_remix(data, consulta)
        if cid_extra is not None:
            salida[0]["artist_browse_id"] = cid_extra
            salida[0]["artist_browse_id_verificado"] = True
    return salida


def _obtener_playlist_top_songs_artista_ytm(
    artist_browse_id: Optional[str],
    *,
    nombre_artista: str = "",
    timeout_s: Optional[float] = None,
    client_factory: Optional[Callable[..., Any]] = None,
) -> Optional[dict[str, Any]]:
    """Obtiene la playlist oficial de Canciones populares/Top songs desde el perfil UC... vía /browse."""
    cid = str(artist_browse_id or "").strip()
    if not cid or not _PATRON_CHANNEL_ID.fullmatch(cid):
        return None

    if client_factory is None:
        if httpx is None:
            return None
        factory: Callable[..., Any] = httpx.Client
    else:
        factory = client_factory

    timeout = float(timeout_s) if timeout_s is not None else min(obtener_timeout_aeri(), 5.0)
    user_agent = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    headers_web_remix = {
        "Origin": "https://music.youtube.com",
        "Referer": "https://music.youtube.com/",
        "Content-Type": "application/json",
        "User-Agent": user_agent,
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
    }
    payload_browse: dict[str, Any] = {
        "context": {
            "client": {
                "clientName": "WEB_REMIX",
                "clientVersion": _YTM_CLIENT_VERSION,
                "hl": "es",
                "gl": "CL",
            }
        },
        "browseId": cid,
    }

    try:
        data: Any = None
        with factory(timeout=timeout, follow_redirects=False) as client:
            if callable(getattr(client, "stream", None)):
                with client.stream(
                    "POST",
                    _URL_YTM_BROWSE,
                    headers=headers_web_remix,
                    json=payload_browse,
                ) as resp:
                    if getattr(resp, "status_code", 200) >= 300:
                        return None
                    chunks = bytearray()
                    for chunk in resp.iter_bytes():
                        chunks.extend(chunk)
                        if len(chunks) > _MAX_BYTES_RESPUESTA_YTM:
                            return None
                    raw = chunks.decode("utf-8", errors="replace")
                    if raw.lstrip().startswith("{"):
                        data = json.loads(raw)
            else:
                resp = client.post(
                    _URL_YTM_BROWSE,
                    headers=headers_web_remix,
                    json=payload_browse,
                )
                if getattr(resp, "status_code", 200) >= 300:
                    return None
                raw_bytes = getattr(resp, "content", None)
                raw_text = getattr(resp, "text", None)
                if isinstance(raw_bytes, (bytes, bytearray)):
                    if len(raw_bytes) > _MAX_BYTES_RESPUESTA_YTM:
                        return None
                    data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                elif isinstance(raw_text, str):
                    if len(raw_text.encode("utf-8", errors="replace")) > _MAX_BYTES_RESPUESTA_YTM:
                        return None
                    data = json.loads(raw_text)
                else:
                    data = resp.json()
    except Exception:
        return None

    if not isinstance(data, Mapping):
        return None

    estantes_canciones: list[Mapping[str, Any]] = []
    botones_header: list[tuple[str, Any]] = []

    pila: list[tuple[Any, int]] = [(data, 0)]
    nodos_vistos = 0
    while pila and nodos_vistos < 5000:
        actual, prof = pila.pop()
        nodos_vistos += 1
        if prof > 18:
            continue
        if isinstance(actual, Mapping):
            shelf = actual.get("musicShelfRenderer")
            if isinstance(shelf, Mapping):
                tit_norm = _normalizar_texto_ytm(_texto_runs_ytm(shelf.get("title", {})))
                if tit_norm in _TITULOS_ESTANTE_CANCIONES_ARTISTA:
                    estantes_canciones.append(shelf)
            for hdr_key in ("musicImmersiveHeaderRenderer", "musicVisualHeaderRenderer"):
                hdr = actual.get(hdr_key)
                if not isinstance(hdr, Mapping):
                    continue
                for btn_key in ("playButton", "shuffleButton"):
                    b_node = hdr.get(btn_key)
                    if isinstance(b_node, Mapping):
                        br = b_node.get("buttonRenderer")
                        if isinstance(br, Mapping):
                            botones_header.append((btn_key, br.get("navigationEndpoint") or br.get("command")))
                        elif isinstance(b_node.get("musicPlayButtonRenderer"), Mapping):
                            botones_header.append((btn_key, b_node["musicPlayButtonRenderer"].get("playNavigationEndpoint")))
                hdr_btns = hdr.get("buttons")
                if isinstance(hdr_btns, list):
                    for btn in hdr_btns:
                        if not isinstance(btn, Mapping):
                            continue
                        br = btn.get("buttonRenderer")
                        if isinstance(br, Mapping):
                            etq = _normalizar_texto_ytm(_texto_runs_ytm(br.get("text")))
                            if any(k in etq for k in ("aleatorio", "shuffle", "reproducir", "play")):
                                botones_header.append((etq, br.get("navigationEndpoint") or br.get("command")))
            valores = list(actual.values())
            for v in reversed(valores):
                if isinstance(v, (Mapping, list)):
                    pila.append((v, prof + 1))
        elif isinstance(actual, list):
            for elem in reversed(actual):
                if isinstance(elem, (Mapping, list)):
                    pila.append((elem, prof + 1))

    def _primer_vid_estante(shelf_nodo: Mapping[str, Any]) -> Optional[str]:
        contents = shelf_nodo.get("contents")
        if not isinstance(contents, list):
            return None
        for entry in contents:
            if not isinstance(entry, Mapping):
                continue
            ri = entry.get("musicResponsiveListItemRenderer")
            if not isinstance(ri, Mapping):
                continue
            pl_data = ri.get("playlistItemData")
            if isinstance(pl_data, Mapping):
                cv = str(pl_data.get("videoId") or "").strip()
                if cv and _PATRON_VIDEO_ID.fullmatch(cv):
                    return cv
            for ep in (
                ri.get("navigationEndpoint"),
                ri.get("onTap"),
                (
                    ri.get("overlay", {})
                    .get("musicItemThumbnailOverlayRenderer", {})
                    .get("content", {})
                    .get("musicPlayButtonRenderer", {})
                    .get("playNavigationEndpoint")
                ),
            ):
                ev, _, _ = _extraer_ids_endpoint_ytm(ep)
                if ev is not None:
                    return ev
        return None

    pid_elegido: Optional[str] = None
    vid_elegido: Optional[str] = None

    # 1. Estante de canciones populares del artista (bottomEndpoint / title.runs)
    for shelf_nodo in estantes_canciones:
        eps_shelf: list[Any] = [shelf_nodo.get("bottomEndpoint")]
        title_node = shelf_nodo.get("title")
        if isinstance(title_node, Mapping):
            runs_t = title_node.get("runs")
            if isinstance(runs_t, list) and runs_t and isinstance(runs_t[0], Mapping):
                eps_shelf.append(runs_t[0].get("navigationEndpoint"))
        for ep in eps_shelf:
            _, ep_pid, ep_bid = _extraer_ids_endpoint_ytm(ep)
            cand_pid = _normalizar_playlist_id_reproducible(ep_pid or ep_bid)
            if (
                cand_pid is not None
                and cand_pid.startswith(_PREFIJOS_TOP_SONGS_NO_RADIO)
                and not cand_pid.startswith(("RDEM", "RDAMVM", "RDAT"))
            ):
                pid_elegido = cand_pid
                vid_elegido = _primer_vid_estante(shelf_nodo)
                break
        if pid_elegido is not None:
            break

    # 2. Botón Aleatorio / Shuffle / Reproducir del header (no radio)
    if pid_elegido is None:
        for _, ep_btn in botones_header:
            ev, ep_pid, _ = _extraer_ids_endpoint_ytm(ep_btn)
            cand_pid = _normalizar_playlist_id_reproducible(ep_pid)
            if (
                cand_pid is not None
                and cand_pid.startswith(_PREFIJOS_TOP_SONGS_NO_RADIO)
                and not cand_pid.startswith(("RDEM", "RDAMVM", "RDAT"))
            ):
                pid_elegido = cand_pid
                vid_elegido = ev
                break
        if pid_elegido is not None and vid_elegido is None and estantes_canciones:
            vid_elegido = _primer_vid_estante(estantes_canciones[0])

    # 3. Primer musicResponsiveListItemRenderer del estante con watchEndpoint.playlistId no radio
    if pid_elegido is None:
        for shelf_nodo in estantes_canciones:
            contents = shelf_nodo.get("contents")
            if not isinstance(contents, list):
                continue
            for entry in contents:
                if not isinstance(entry, Mapping):
                    continue
                ri = entry.get("musicResponsiveListItemRenderer")
                if not isinstance(ri, Mapping):
                    continue
                for ep in (
                    ri.get("navigationEndpoint"),
                    ri.get("onTap"),
                    (
                        ri.get("overlay", {})
                        .get("musicItemThumbnailOverlayRenderer", {})
                        .get("content", {})
                        .get("musicPlayButtonRenderer", {})
                        .get("playNavigationEndpoint")
                    ),
                ):
                    ev, ep_pid, _ = _extraer_ids_endpoint_ytm(ep)
                    cand_pid = _normalizar_playlist_id_reproducible(ep_pid)
                    if (
                        cand_pid is not None
                        and cand_pid.startswith(_PREFIJOS_TOP_SONGS_NO_RADIO)
                        and not cand_pid.startswith(("RDEM", "RDAMVM", "RDAT"))
                    ):
                        pid_elegido = cand_pid
                        vid_elegido = ev or _primer_vid_estante(shelf_nodo)
                        break
                if pid_elegido is not None:
                    break
            if pid_elegido is not None:
                break

    if pid_elegido is None:
        return None

    url_cand = (
        f"https://music.youtube.com/watch?v={vid_elegido}&list={pid_elegido}"
        if vid_elegido is not None
        else f"https://music.youtube.com/playlist?list={pid_elegido}"
    )
    try:
        url_segura = validar_deeplink_youtube(url_cand)
    except ValueError:
        return None

    nom = (nombre_artista or "").strip()[:80]
    titulo_out = f"Canciones populares de {nom}" if nom else "Canciones populares"
    return {
        "video_id": vid_elegido,
        "playlist_id": pid_elegido,
        "title": titulo_out[:120],
        "artist": nom,
        "url": url_segura,
        "categoria": "playlist",
        "es_oficial": True,
        "tipo_contenido": "playlist",
        "fuente_artista": "perfil_top_songs",
    }


def _resolver_primer_video_playlist_ytm(
    playlist_id: Optional[str],
    *,
    timeout_s: Optional[float] = None,
    client_factory: Optional[Callable[..., Any]] = None,
) -> Optional[str]:
    """Resuelve el primer videoId reproducible de una playlist/radio vía /next de WEB_REMIX."""
    pid_limpio = _normalizar_playlist_id_reproducible(playlist_id)
    if pid_limpio is None:
        return None

    if client_factory is None:
        if httpx is None:
            return None
        factory: Callable[..., Any] = httpx.Client
    else:
        factory = client_factory

    timeout = float(timeout_s) if timeout_s is not None else min(obtener_timeout_aeri(), 3.0)
    user_agent = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    headers_web_remix = {
        "Origin": "https://music.youtube.com",
        "Referer": "https://music.youtube.com/",
        "Content-Type": "application/json",
        "User-Agent": user_agent,
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
    }
    payload_next: dict[str, Any] = {
        "context": {
            "client": {
                "clientName": "WEB_REMIX",
                "clientVersion": _YTM_CLIENT_VERSION,
                "hl": "es",
                "gl": "CL",
            }
        },
        "playlistId": pid_limpio,
    }

    try:
        data: Any = None
        with factory(timeout=timeout, follow_redirects=False) as client:
            if callable(getattr(client, "stream", None)):
                with client.stream(
                    "POST",
                    _URL_YTM_NEXT,
                    headers=headers_web_remix,
                    json=payload_next,
                ) as resp:
                    if getattr(resp, "status_code", 200) >= 300:
                        return None
                    chunks = bytearray()
                    for chunk in resp.iter_bytes():
                        chunks.extend(chunk)
                        if len(chunks) > _MAX_BYTES_RESPUESTA_YTM:
                            return None
                    raw = chunks.decode("utf-8", errors="replace")
                    if raw.lstrip().startswith("{"):
                        data = json.loads(raw)
            else:
                resp = client.post(
                    _URL_YTM_NEXT,
                    headers=headers_web_remix,
                    json=payload_next,
                )
                if getattr(resp, "status_code", 200) >= 300:
                    return None
                raw_bytes = getattr(resp, "content", None)
                raw_text = getattr(resp, "text", None)
                if isinstance(raw_bytes, (bytes, bytearray)):
                    if len(raw_bytes) > _MAX_BYTES_RESPUESTA_YTM:
                        return None
                    data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                elif isinstance(raw_text, str):
                    if len(raw_text.encode("utf-8", errors="replace")) > _MAX_BYTES_RESPUESTA_YTM:
                        return None
                    data = json.loads(raw_text)
                else:
                    data = resp.json()
    except Exception:
        return None

    if not isinstance(data, Mapping):
        return None

    primer_watch_vid: Optional[str] = None
    pila: list[tuple[Any, int]] = [(data, 0)]
    nodos_vistos = 0
    while pila and nodos_vistos < 4000:
        actual, prof = pila.pop()
        nodos_vistos += 1
        if prof > 16:
            continue
        if isinstance(actual, Mapping):
            panel_vid = actual.get("playlistPanelVideoRenderer")
            if isinstance(panel_vid, Mapping):
                cand = str(panel_vid.get("videoId") or "").strip()
                if cand and _PATRON_VIDEO_ID.fullmatch(cand):
                    return cand
            if primer_watch_vid is None:
                watch_ep = actual.get("watchEndpoint")
                if isinstance(watch_ep, Mapping):
                    cand = str(watch_ep.get("videoId") or "").strip()
                    if cand and _PATRON_VIDEO_ID.fullmatch(cand):
                        primer_watch_vid = cand
            valores = list(actual.values())
            for v in reversed(valores):
                if isinstance(v, (Mapping, list)):
                    pila.append((v, prof + 1))
        elif isinstance(actual, list):
            for elem in reversed(actual):
                if isinstance(elem, (Mapping, list)):
                    pila.append((elem, prof + 1))

    return primer_watch_vid


def _resolver_url_coleccion(
    item: Mapping[str, Any],
    *,
    timeout_s: Optional[float] = None,
    client_factory: Optional[Callable[..., Any]] = None,
) -> tuple[str, Optional[str], bool]:
    """Resuelve la URL reproducible (con auto-play vía /next si aplica) para playlist o radio."""
    cand_vid = str(item.get("video_id") or "").strip()
    vid_item = cand_vid if cand_vid and _PATRON_VIDEO_ID.fullmatch(cand_vid) else None
    pid_limpio = _normalizar_playlist_id_reproducible(
        item.get("playlist_id") or item.get("browse_id")
    )
    if vid_item is None and pid_limpio is not None:
        vid_item = _resolver_primer_video_playlist_ytm(
            pid_limpio,
            timeout_s=timeout_s,
            client_factory=client_factory,
        )
    if vid_item is not None and pid_limpio is not None:
        url_cand = f"https://music.youtube.com/watch?v={vid_item}&list={pid_limpio}"
        try:
            return validar_deeplink_youtube(url_cand), vid_item, True
        except ValueError:
            pass
    if vid_item is None and pid_limpio is not None:
        url_cand = f"https://music.youtube.com/playlist?list={pid_limpio}"
        try:
            return validar_deeplink_youtube(url_cand), None, False
        except ValueError:
            pass
    url_segura = validar_deeplink_youtube(str(item.get("url") or ""))
    return url_segura, vid_item, bool(vid_item)


def buscar_musica_ytm(
    consulta: str,
    *,
    tipo: str = "cancion",
    limite: int = _MAX_RESULTADOS_BUSQUEDA,
    timeout_s: Optional[float] = None,
    client_factory: Optional[Callable[..., Any]] = None,
) -> list[dict[str, Any]]:
    """Busca música en YouTube Music (WEB_REMIX) con fallback defensivo a youtube.com/results."""
    texto = (consulta or "").strip()
    if not texto:
        return []

    max_items = max(1, min(int(limite), 10))
    timeout = float(timeout_s) if timeout_s is not None else min(obtener_timeout_aeri(), 5.0)

    if client_factory is None:
        if httpx is None:
            return []
        factory: Callable[..., Any] = httpx.Client
    else:
        factory = client_factory

    user_agent = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    headers_web_remix = {
        "Origin": "https://music.youtube.com",
        "Referer": "https://music.youtube.com/",
        "Content-Type": "application/json",
        "User-Agent": user_agent,
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
    }
    payload_web_remix: dict[str, Any] = {
        "context": {
            "client": {
                "clientName": "WEB_REMIX",
                "clientVersion": _YTM_CLIENT_VERSION,
                "hl": "es",
                "gl": "CL",
            }
        },
        "query": texto,
    }
    if tipo == "cancion":
        payload_web_remix["params"] = _PARAMS_YTM_CANCIONES

    # 1. Intento principal: endpoint público JSON WEB_REMIX de YouTube Music
    try:
        with factory(timeout=timeout, follow_redirects=False) as client:
            data_wr: Any = None
            if callable(getattr(client, "stream", None)):
                with client.stream(
                    "POST",
                    _URL_YTM_SEARCH,
                    headers=headers_web_remix,
                    json=payload_web_remix,
                ) as resp:
                    if getattr(resp, "status_code", 200) < 300:
                        chunks = bytearray()
                        for chunk in resp.iter_bytes():
                            chunks.extend(chunk)
                            if len(chunks) >= _MAX_BYTES_RESPUESTA_YTM:
                                del chunks[_MAX_BYTES_RESPUESTA_YTM:]
                                break
                        raw_wr = chunks.decode("utf-8", errors="replace")
                        if raw_wr.lstrip().startswith("{"):
                            data_wr = json.loads(raw_wr)
            else:
                resp = client.post(
                    _URL_YTM_SEARCH,
                    headers=headers_web_remix,
                    json=payload_web_remix,
                )
                if getattr(resp, "status_code", 200) < 300:
                    data_wr = resp.json()
            if isinstance(data_wr, Mapping):
                res_wr = _extraer_resultados_web_remix(data_wr, max_items, tipo=tipo, consulta=texto)
                if res_wr:
                    return res_wr
    except Exception:
        pass

    # 2. Fallback defensivo: GET https://www.youtube.com/results?search_query=...
    prefijos_tipo = {
        "cancion": "",
        "artista": "artist ",
        "genero": "genre ",
        "animo": "mood ",
        "playlist": "playlist ",
    }
    query_efectiva = f"{prefijos_tipo.get(tipo, '')}{texto}".strip()
    url_busqueda = f"https://www.youtube.com/results?search_query={urllib.parse.quote(query_efectiva)}"

    headers = {
        "User-Agent": user_agent,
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
    registrar_historial: bool = True,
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

    texto_busqueda, tipo_efectivo = _normalizar_intencion_musica(texto, tipo)

    # Si pide una playlist (o dice "mi playlist"), cruzar primero con get_playlists de Aeri
    if tipo_efectivo == "playlist" or "mi playlist" in texto.lower() or "playlist" in texto.lower():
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
                item_pl = {
                    "playlist_id": pid,
                    "browse_id": pid if pid.startswith("VL") else None,
                    "video_id": None,
                    "title": titulo_pl,
                    "url": url_pl,
                    "categoria": "playlist",
                }
                url_pl_resuelta, _, auto_play_pl = _resolver_url_coleccion(
                    item_pl,
                    timeout_s=timeout_s,
                    client_factory=client_factory,
                )
                res_pl = iniciar_aeri(url_pl_resuelta, _subprocess=_subprocess)
                if res_pl.ok:
                    if registrar_historial:
                        try:
                            _memoria_musica.registrar_reproduccion(
                                titulo=titulo_pl,
                                artista="",
                                tipo="playlist",
                                consulta=texto,
                            )
                        except Exception:
                            pass
                    ev_pl: dict[str, Any] = {
                        "playlist_propia": True,
                        "playlist_id": pid,
                        "titulo": titulo_pl,
                        "url": url_pl_resuelta,
                        "tipo_contenido": "playlist",
                        "intencion": tipo_efectivo,
                    }
                    if auto_play_pl:
                        msg_pl = f"Reproduciendo tu playlist '{titulo_pl}' en Aeri."
                    else:
                        ev_pl["auto_play_confirmado"] = False
                        msg_pl = (
                            f"Abrí tu playlist '{titulo_pl}' en Aeri. "
                            "Dale a reproducir si no inicia sola."
                        )
                    return Resultado(
                        ok=True,
                        mensaje=msg_pl,
                        evidencia=ev_pl,
                        estado=EstadoResultado.SUCCESS,
                    )
                return res_pl

    resultados = buscar_musica_ytm(
        texto_busqueda,
        tipo=tipo_efectivo,
        limite=_MAX_RESULTADOS_BUSQUEDA,
        timeout_s=timeout_s,
        client_factory=client_factory,
    )
    if not resultados:
        return Resultado(
            ok=False,
            mensaje=f"No encontré resultados musicales para '{texto}'.",
            evidencia={"consulta": texto, "tipo": tipo_efectivo, "encontrados": 0},
            estado=EstadoResultado.FAILURE,
        )

    elegido = dict(resultados[0])
    video_id = elegido.get("video_id")
    titulo = elegido.get("title") or texto
    url_reproduccion = elegido["url"]
    es_busqueda_playlist = tipo_efectivo == "playlist" or "playlist" in texto.lower()
    tipo_contenido = "tema"
    auto_play_ok = True

    def _vid_valido(item: Mapping[str, Any]) -> Optional[str]:
        cand = str(item.get("video_id") or "").strip()
        return cand if cand and _PATRON_VIDEO_ID.fullmatch(cand) else None

    def _es_fan_lyrics(item: Mapping[str, Any]) -> bool:
        return _es_fan_lyrics_item(item)

    def _elegir_con_video(
        lista: Sequence[Mapping[str, Any]],
        *,
        solo_oficial: bool = False,
    ) -> Optional[dict[str, Any]]:
        con_vid = [r for r in lista if _vid_valido(r) is not None]
        if not con_vid:
            return None
        oficial = next((r for r in con_vid if not _es_fan_lyrics(r)), None)
        if oficial is not None:
            return dict(oficial)
        if solo_oficial:
            return None
        return dict(con_vid[0])

    def _resolver_tema_oficial() -> tuple[dict[str, Any], Optional[str], str, str]:
        cand_vid = _elegir_con_video(resultados, solo_oficial=True)
        if cand_vid is None:
            resultados_fallback = buscar_musica_ytm(
                texto_busqueda,
                tipo="cancion",
                limite=3,
                timeout_s=timeout_s,
                client_factory=client_factory,
            )
            cand_vid = _elegir_con_video(resultados_fallback)
            if cand_vid is None:
                cand_vid = _elegir_con_video(resultados)
        if cand_vid is None:
            prim = dict(resultados[0])
            return prim, None, str(prim.get("title") or texto), str(prim["url"])

        v_id = _vid_valido(cand_vid)
        tit = cand_vid.get("title") or texto
        pid_propio = str(cand_vid.get("playlist_id") or "").strip()
        if (
            pid_propio
            and pid_propio.startswith(("PL", "OLAK", "RD"))
            and _PATRON_PLAYLIST_ID.fullmatch(pid_propio)
        ):
            url_cand = f"https://music.youtube.com/watch?v={v_id}&list={pid_propio}"
            try:
                url_out = validar_deeplink_youtube(url_cand)
            except ValueError:
                url_out = validar_deeplink_youtube(f"https://music.youtube.com/watch?v={v_id}")
        else:
            url_elegida = str(cand_vid.get("url") or "")
            if f"watch?v={v_id}" in url_elegida:
                try:
                    url_out = validar_deeplink_youtube(url_elegida)
                except ValueError:
                    url_out = validar_deeplink_youtube(f"https://music.youtube.com/watch?v={v_id}")
            else:
                url_out = validar_deeplink_youtube(f"https://music.youtube.com/watch?v={v_id}")
        return dict(cand_vid), v_id, tit, url_out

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
                mensaje=f"Encolado el tema '{titulo}' en Aeri.",
                evidencia={
                    "elegido": elegido,
                    "encolar": True,
                    "next": bool(siguiente),
                    "tipo_contenido": "tema",
                },
                estado=EstadoResultado.SUCCESS,
            )
        return res_enq

    if encolar:
        return Resultado(
            ok=False,
            mensaje=f"No encontré un tema encolable para '{texto}'.",
            evidencia={"consulta": texto, "tipo": tipo_efectivo, "encolar": True},
            estado=EstadoResultado.FAILURE,
        )

    if es_busqueda_playlist:
        if _es_coleccion_playlist_o_radio(elegido):
            url_reproduccion, video_id, auto_play_ok = _resolver_url_coleccion(
                elegido,
                timeout_s=timeout_s,
                client_factory=client_factory,
            )
        else:
            auto_play_ok = bool(video_id)
        tipo_contenido = _clasificar_tipo_contenido(elegido, "playlist", url_reproduccion)
    elif tipo_efectivo == "artista":
        pide_radio = _es_pedido_explicito_radio(texto)

        def _buscar_presentando_o_presenting() -> Optional[dict[str, Any]]:
            encontrado = next(
                (r for r in resultados if _es_playlist_oficial_artista_no_radio(r, texto_busqueda)),
                None,
            )
            if encontrado is not None:
                return dict(encontrado)
            for consulta_pres in (f"Presentando a {texto_busqueda}", f"Presenting {texto_busqueda}"):
                res_pres = buscar_musica_ytm(
                    consulta_pres,
                    tipo="playlist",
                    limite=3,
                    timeout_s=timeout_s,
                    client_factory=client_factory,
                )
                cand_pres = next(
                    (r for r in res_pres if _es_playlist_oficial_artista_no_radio(r, texto_busqueda)),
                    None,
                )
                if cand_pres is not None:
                    return dict(cand_pres)
            return None

        def _buscar_top_songs_perfil() -> Optional[dict[str, Any]]:
            cid_artista = next(
                (
                    str(r.get("artist_browse_id") or "").strip()
                    for r in resultados
                    if _PATRON_CHANNEL_ID.fullmatch(str(r.get("artist_browse_id") or "").strip())
                    and (
                        bool(r.get("artist_browse_id_verificado"))
                        or (
                            str(r.get("categoria") or "") in ("artist", "top", "radio")
                            and _coincide_playlist_oficial_artista(r, texto_busqueda)
                        )
                    )
                ),
                None,
            )
            if not cid_artista:
                return None
            return _obtener_playlist_top_songs_artista_ytm(
                cid_artista,
                nombre_artista=texto_busqueda,
                timeout_s=timeout_s,
                client_factory=client_factory,
            )

        radio_artista = next(
            (dict(r) for r in resultados if _es_radio_oficial_artista(r, texto_busqueda)),
            None,
        )

        if pide_radio:
            elegido_col = radio_artista
            if elegido_col is None:
                elegido_col = _buscar_top_songs_perfil()
            if elegido_col is None:
                elegido_col = _buscar_presentando_o_presenting()
        else:
            elegido_col = _buscar_top_songs_perfil()
            if elegido_col is None:
                elegido_col = _buscar_presentando_o_presenting()
            if elegido_col is None:
                elegido_col = radio_artista

        if elegido_col is not None:
            elegido = dict(elegido_col)
            titulo = elegido.get("title") or texto
            url_reproduccion, video_id, auto_play_ok = _resolver_url_coleccion(
                elegido,
                timeout_s=timeout_s,
                client_factory=client_factory,
            )
            tipo_contenido = _clasificar_tipo_contenido(elegido, tipo_efectivo, url_reproduccion)
            if tipo_contenido not in ("playlist", "radio"):
                tipo_contenido = "radio" if _es_radio_item(elegido) else "playlist"
        else:
            elegido, video_id, titulo, url_reproduccion = _resolver_tema_oficial()
            tipo_contenido = "tema"
            auto_play_ok = bool(video_id)
    elif tipo_efectivo in ("genero", "animo"):
        elegido_col: Optional[Mapping[str, Any]] = None
        if _es_pedido_explicito_radio(texto):
            elegido_col = next(
                (r for r in resultados if _es_radio_item(r) and not _es_fan_lyrics(r)),
                None,
            )
        if elegido_col is None:
            elegido_col = next(
                (
                    r for r in resultados
                    if not _es_fan_lyrics(r)
                    and (
                        str(r.get("categoria") or "") in ("playlist", "radio")
                        or str(r.get("tipo_contenido") or "") in ("playlist", "radio")
                        or (
                            _normalizar_playlist_id_reproducible(r.get("playlist_id")) is not None
                            and _vid_valido(r) is None
                        )
                        or "/playlist?list=" in str(r.get("url") or "")
                        or "/browse/VL" in str(r.get("url") or "")
                    )
                ),
                None,
            )
        if elegido_col is not None:
            elegido = dict(elegido_col)
            titulo = elegido.get("title") or texto
            url_reproduccion, video_id, auto_play_ok = _resolver_url_coleccion(
                elegido,
                timeout_s=timeout_s,
                client_factory=client_factory,
            )
            tipo_contenido = _clasificar_tipo_contenido(elegido, tipo_efectivo, url_reproduccion)
            if tipo_contenido not in ("playlist", "radio"):
                tipo_contenido = "playlist"
        else:
            elegido, video_id, titulo, url_reproduccion = _resolver_tema_oficial()
            tipo_contenido = "tema"
            auto_play_ok = bool(video_id)
    else:
        elegido, video_id, titulo, url_reproduccion = _resolver_tema_oficial()
        tipo_contenido = "tema"
        auto_play_ok = bool(video_id)

    url_final_str = str(url_reproduccion or "")
    if not video_id and ("/playlist?list=" in url_final_str or "/browse/" in url_final_str):
        auto_play_ok = False
        tipo_contenido = _clasificar_tipo_contenido(elegido, tipo_efectivo, url_reproduccion)
        if tipo_contenido == "tema":
            tipo_contenido = "playlist"
    elif not video_id:
        auto_play_ok = False

    res_open = iniciar_aeri(url_reproduccion, _subprocess=_subprocess)
    if not res_open.ok:
        return res_open
    if registrar_historial:
        try:
            _memoria_musica.registrar_reproduccion(
                titulo=titulo,
                artista=str(elegido.get("artist") or ""),
                tipo=tipo_contenido if tipo_contenido in ("tema", "playlist", "radio") else "tema",
                consulta=texto,
            )
        except Exception:
            pass
    evidencia_out: dict[str, Any] = {
        "elegido": elegido,
        "resultados": resultados,
        "url_reproduccion": url_reproduccion,
        "tipo_contenido": tipo_contenido,
        "intencion": tipo_efectivo,
    }
    if elegido.get("fuente_artista"):
        evidencia_out["fuente_artista"] = elegido["fuente_artista"]
    if tipo_contenido == "playlist":
        if auto_play_ok:
            mensaje_out = f"Reproduciendo la playlist '{titulo}' en Aeri."
        else:
            evidencia_out["auto_play_confirmado"] = False
            mensaje_out = f"Abrí la playlist '{titulo}' en Aeri. Dale a reproducir si no inicia sola."
    elif tipo_contenido == "radio":
        if auto_play_ok:
            mensaje_out = f"Reproduciendo la radio '{titulo}' en Aeri."
        else:
            evidencia_out["auto_play_confirmado"] = False
            mensaje_out = f"Abrí la radio '{titulo}' en Aeri. Dale a reproducir si no inicia sola."
    else:
        if auto_play_ok:
            mensaje_out = f"Reproduciendo el tema '{titulo}' en Aeri."
        else:
            evidencia_out["auto_play_confirmado"] = False
            mensaje_out = f"Abrí el tema '{titulo}' en Aeri. Dale a reproducir si no inicia solo."
    return Resultado(
        ok=True,
        mensaje=mensaje_out,
        evidencia=evidencia_out,
        estado=EstadoResultado.SUCCESS,
    )
