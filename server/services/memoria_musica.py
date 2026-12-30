"""Memoria musical híbrida: historial local atómico + semilla opcional de Last.fm (solo lectura)."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import math
import os
import re
import stat
import threading
import time
from typing import Any, Callable, Mapping, Optional
import unicodedata
import uuid

try:
    import httpx
except ImportError:  # pragma: no cover - fallback defensivo
    httpx = None  # type: ignore[assignment]

try:
    from resultado import EstadoResultado, Resultado
except ModuleNotFoundError as error:
    if error.name != "resultado":
        raise
    from server.resultado import EstadoResultado, Resultado


MAX_REGISTROS_HISTORIAL: int = 300
TTL_CACHE_LASTFM_MIN_S: int = 12 * 3600
TTL_CACHE_LASTFM_MAX_S: int = 24 * 3600
TTL_CACHE_LASTFM_DEFAULT_S: int = 18 * 3600
TIMEOUT_LASTFM_S: float = 3.0
MAX_BYTES_RESPUESTA_LASTFM: int = 512 * 1024
MAX_BYTES_ARCHIVO_LOCAL: int = 2 * 1024 * 1024
URL_LASTFM_API: str = "https://ws.audioscrobbler.com/2.0/"

_PATRON_LASTFM_USER = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_TIPOS_VALIDOS: frozenset[str] = frozenset({
    "tema",
    "playlist",
    "radio",
    "artista",
    "genero",
    "animo",
})
_PERIODOS_LASTFM: tuple[str, ...] = ("overall", "12month", "7day")

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_RUTA_HISTORIAL_DEFAULT = os.path.join(_REPO_ROOT, "data", "historial_musica.json")
_RUTA_CACHE_LASTFM_DEFAULT = os.path.join(_REPO_ROOT, "data", "cache_lastfm.json")

_LOCK_HISTORIAL = threading.Lock()


def _resolver_ruta_historial(ruta_historial: Optional[str] = None) -> str:
    if ruta_historial:
        return str(ruta_historial).strip()
    return (os.getenv("MADELINE_HISTORIAL_MUSICA_PATH") or "").strip() or _RUTA_HISTORIAL_DEFAULT


def _resolver_ruta_cache(ruta_cache: Optional[str] = None) -> str:
    if ruta_cache:
        return str(ruta_cache).strip()
    return (os.getenv("MADELINE_CACHE_LASTFM_PATH") or "").strip() or _RUTA_CACHE_LASTFM_DEFAULT


def _limpiar_texto(valor: Any, max_len: int) -> str:
    """Elimina caracteres de control (Cc) y formato/bidi (Cf), colapsa espacios y trunca."""
    raw = str(valor or "")
    sin_ctrl = "".join(" " if unicodedata.category(c) in ("Cc", "Cf") else c for c in raw)
    return re.sub(r"\s+", " ", sin_ctrl).strip()[:max_len]


def _normalizar_clave(valor: str) -> str:
    """Normaliza a minúsculas sin tildes ni espacios redundantes."""
    descompuesto = unicodedata.normalize("NFD", (valor or "").strip().lower())
    sin_tildes = "".join(c for c in descompuesto if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", sin_tildes).strip()


def _obtener_ttl_cache(
    ttl_cache_s: Optional[int] = None,
    env_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> int:
    if ttl_cache_s is not None:
        if isinstance(ttl_cache_s, bool):
            raise ValueError("ttl_cache_s no puede ser booleano.")
        return max(0, int(ttl_cache_s))

    leer_env = env_fn or os.getenv
    raw = (leer_env("MADELINE_LASTFM_CACHE_TTL_S") or "").strip()
    if not raw:
        return TTL_CACHE_LASTFM_DEFAULT_S
    try:
        valor = int(raw)
    except ValueError:
        return TTL_CACHE_LASTFM_DEFAULT_S
    return max(TTL_CACHE_LASTFM_MIN_S, min(valor, TTL_CACHE_LASTFM_MAX_S))


def _ruta_segura_sin_symlink(ruta: str) -> bool:
    if not ruta:
        return False
    if os.path.islink(ruta):
        return False
    padre = os.path.dirname(os.path.abspath(ruta))
    if not padre or os.path.islink(padre):
        return False
    return True


def _escribir_json_atomico_sin_lock(ruta: str, datos: Any) -> bool:
    if not _ruta_segura_sin_symlink(ruta):
        return False
    ruta_abs = os.path.abspath(ruta)
    padre = os.path.dirname(ruta_abs)
    tmp_path = os.path.join(
        padre,
        f".{os.path.basename(ruta_abs)}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp",
    )
    fd: Optional[int] = None
    creado = False
    try:
        os.makedirs(padre, mode=0o700, exist_ok=True)
        if os.path.islink(padre) or os.path.islink(ruta_abs):
            return False
        payload = json.dumps(datos, ensure_ascii=False, indent=2).encode("utf-8")
        fd = os.open(tmp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        creado = True
        with os.fdopen(fd, "wb") as f:
            fd = None
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, ruta_abs)
        creado = False
        return True
    except Exception:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if creado:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        return False


def _leer_json_seguro_sin_lock(ruta: str) -> Any:
    if not _ruta_segura_sin_symlink(ruta):
        return None
    ruta_abs = os.path.abspath(ruta)
    fd: Optional[int] = None
    try:
        fd = os.open(ruta_abs, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BYTES_ARCHIVO_LOCAL:
            return None
        chunks = bytearray()
        while len(chunks) <= MAX_BYTES_ARCHIVO_LOCAL:
            bloque = os.read(fd, min(65536, (MAX_BYTES_ARCHIVO_LOCAL + 1) - len(chunks)))
            if not bloque:
                break
            chunks.extend(bloque)
        if len(chunks) > MAX_BYTES_ARCHIVO_LOCAL:
            return None
        return json.loads(chunks.decode("utf-8"))
    except (OSError, ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _cargar_historial_sin_lock(ruta: str) -> list[dict[str, Any]]:
    datos = _leer_json_seguro_sin_lock(ruta)
    if not isinstance(datos, list):
        return []
    salida: list[dict[str, Any]] = []
    for elem in datos:
        if not isinstance(elem, Mapping):
            continue
        titulo = _limpiar_texto(elem.get("titulo"), 160)
        if not titulo:
            continue
        artista = _limpiar_texto(elem.get("artista"), 100)
        tipo_raw = str(elem.get("tipo") or "tema").strip().lower()
        tipo = tipo_raw if tipo_raw in _TIPOS_VALIDOS else "tema"
        ts_raw = elem.get("timestamp")
        if isinstance(ts_raw, (int, float)) and not isinstance(ts_raw, bool) and math.isfinite(ts_raw):
            ts = float(ts_raw)
        else:
            ts = 0.0
        fecha_iso = _limpiar_texto(elem.get("fecha_iso"), 40)
        salida.append({
            "titulo": titulo,
            "artista": artista,
            "tipo": tipo,
            "timestamp": ts,
            "fecha_iso": fecha_iso,
        })
    return salida


def registrar_reproduccion(
    titulo: str,
    artista: str = "",
    tipo: str = "tema",
    *,
    consulta: str = "",
    url: str = "",
    ruta_historial: Optional[str] = None,
    max_registros: int = MAX_REGISTROS_HISTORIAL,
    ahora: Optional[float] = None,
) -> bool:
    """Registra de forma atómica una reproducción musical en el historial local (0600)."""
    titulo_limpio = _limpiar_texto(titulo, 160)
    if not titulo_limpio:
        return False
    artista_limpio = _limpiar_texto(artista, 100)
    _ = _limpiar_texto(consulta, 160)
    _ = url
    tipo_raw = str(tipo or "tema").strip().lower()
    tipo_limpio = tipo_raw if tipo_raw in _TIPOS_VALIDOS else "tema"
    ts_ahora = float(ahora) if ahora is not None else time.time()
    fecha_iso = datetime.fromtimestamp(ts_ahora, tz=timezone.utc).isoformat(timespec="seconds")

    registro = {
        "titulo": titulo_limpio,
        "artista": artista_limpio,
        "tipo": tipo_limpio,
        "timestamp": ts_ahora,
        "fecha_iso": fecha_iso,
    }
    if isinstance(max_registros, bool):
        return False
    ruta = _resolver_ruta_historial(ruta_historial)
    try:
        tope = max(1, min(int(max_registros), 1000))
    except (TypeError, ValueError):
        return False

    try:
        with _LOCK_HISTORIAL:
            registros = _cargar_historial_sin_lock(ruta)
            registros.append(registro)
            registros = registros[-tope:]
            return _escribir_json_atomico_sin_lock(ruta, registros)
    except Exception:
        return False


def cargar_historial_local(*, ruta_historial: Optional[str] = None) -> list[dict[str, Any]]:
    """Carga y sanitiza el historial musical local desde disco."""
    ruta = _resolver_ruta_historial(ruta_historial)
    with _LOCK_HISTORIAL:
        return _cargar_historial_sin_lock(ruta)


def _int_seguro(valor: Any) -> int:
    if isinstance(valor, bool):
        return 0
    try:
        return max(0, int(valor))
    except (TypeError, ValueError):
        return 0


def _parsear_top_artists(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, Mapping) or "error" in data:
        return []
    bloque = data.get("topartists")
    lista = bloque.get("artist") if isinstance(bloque, Mapping) else None
    if isinstance(lista, Mapping):
        lista = [lista]
    if not isinstance(lista, list):
        return []
    salida: list[dict[str, Any]] = []
    for item in lista:
        if not isinstance(item, Mapping):
            continue
        nombre = _limpiar_texto(item.get("name"), 100)
        if not nombre:
            continue
        salida.append({"nombre": nombre, "playcount": _int_seguro(item.get("playcount"))})
    return salida


def _extraer_nombre_artista_lastfm(item: Mapping[str, Any]) -> str:
    art = item.get("artist")
    if isinstance(art, Mapping):
        return _limpiar_texto(art.get("name") or art.get("#text"), 100)
    if isinstance(art, str):
        return _limpiar_texto(art, 100)
    return ""


def _parsear_top_tracks(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, Mapping) or "error" in data:
        return []
    bloque = data.get("toptracks")
    lista = bloque.get("track") if isinstance(bloque, Mapping) else None
    if isinstance(lista, Mapping):
        lista = [lista]
    if not isinstance(lista, list):
        return []
    salida: list[dict[str, Any]] = []
    for item in lista:
        if not isinstance(item, Mapping):
            continue
        titulo = _limpiar_texto(item.get("name"), 160)
        if not titulo:
            continue
        salida.append({
            "titulo": titulo,
            "artista": _extraer_nombre_artista_lastfm(item),
            "playcount": _int_seguro(item.get("playcount")),
        })
    return salida


def _parsear_recent_tracks(data: Any, ts_ahora: float) -> list[dict[str, Any]]:
    if not isinstance(data, Mapping) or "error" in data:
        return []
    bloque = data.get("recenttracks")
    lista = bloque.get("track") if isinstance(bloque, Mapping) else None
    if isinstance(lista, Mapping):
        lista = [lista]
    if not isinstance(lista, list):
        return []
    salida: list[dict[str, Any]] = []
    for item in lista:
        if not isinstance(item, Mapping):
            continue
        titulo = _limpiar_texto(item.get("name"), 160)
        if not titulo:
            continue
        attr = item.get("@attr")
        es_now = isinstance(attr, Mapping) and str(attr.get("nowplaying") or "").lower() == "true"
        fecha_obj = item.get("date")
        if es_now:
            ts = int(ts_ahora)
        elif isinstance(fecha_obj, Mapping):
            ts = _int_seguro(fecha_obj.get("uts"))
        else:
            ts = 0
        salida.append({
            "titulo": titulo,
            "artista": _extraer_nombre_artista_lastfm(item),
            "timestamp": ts,
        })
    return salida


def _get_json_lastfm(client: Any, params: dict[str, Any]) -> Optional[dict[str, Any]]:
    """GET solo lectura a Last.fm con tope de bytes. Jamás expone api_key ni errores crudos."""
    try:
        if callable(getattr(client, "stream", None)):
            with client.stream("GET", URL_LASTFM_API, params=params) as resp:
                if getattr(resp, "status_code", 200) >= 300:
                    return None
                chunks = bytearray()
                for chunk in resp.iter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > MAX_BYTES_RESPUESTA_LASTFM:
                        return None
                raw = chunks.decode("utf-8", errors="replace")
                if not raw.lstrip().startswith("{"):
                    return None
                data = json.loads(raw)
        else:
            resp = client.get(URL_LASTFM_API, params=params)
            if getattr(resp, "status_code", 200) >= 300:
                return None
            raw_bytes = getattr(resp, "content", None)
            raw_text = getattr(resp, "text", None)
            if isinstance(raw_bytes, (bytes, bytearray)):
                if len(raw_bytes) > MAX_BYTES_RESPUESTA_LASTFM:
                    return None
                data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
            elif isinstance(raw_text, str):
                if len(raw_text.encode("utf-8", errors="replace")) > MAX_BYTES_RESPUESTA_LASTFM:
                    return None
                data = json.loads(raw_text)
            else:
                data = resp.json()
    except Exception:
        return None
    if not isinstance(data, dict) or "error" in data:
        return None
    return data


def obtener_datos_lastfm(
    *,
    ruta_cache: Optional[str] = None,
    ttl_cache_s: Optional[int] = None,
    timeout_s: float = TIMEOUT_LASTFM_S,
    client_factory: Optional[Callable[..., Any]] = None,
    env_fn: Optional[Callable[[str], Optional[str]]] = None,
    ahora: Optional[float] = None,
) -> dict[str, Any]:
    """Obtiene semilla histórica opcional de Last.fm con caché local TTL 0600 y degradación limpia."""
    vacio: dict[str, Any] = {
        "disponible": False,
        "desde_cache": False,
        "motivo": "no_configurado",
        "top_artists": {},
        "top_tracks": {},
        "recent_tracks": [],
    }
    leer_env = env_fn or os.getenv
    api_key = (leer_env("LASTFM_API_KEY") or "").strip()
    usuario = (leer_env("LASTFM_USER") or "").strip()
    if not api_key or not usuario or not _PATRON_LASTFM_USER.fullmatch(usuario):
        return vacio

    ts_ahora = float(ahora) if ahora is not None else time.time()
    ttl_s = _obtener_ttl_cache(ttl_cache_s=ttl_cache_s, env_fn=leer_env)
    ruta_c = _resolver_ruta_cache(ruta_cache)

    with _LOCK_HISTORIAL:
        cache = _leer_json_seguro_sin_lock(ruta_c)
    if isinstance(cache, Mapping):
        user_cache = str(cache.get("user") or "").strip()
        fetched_at = cache.get("fetched_at")
        es_ts_valido = (
            isinstance(fetched_at, (int, float))
            and not isinstance(fetched_at, bool)
            and math.isfinite(fetched_at)
        )
        if (
            cache.get("version") == 1
            and user_cache.lower() == usuario.lower()
            and es_ts_valido
            and 0 <= (ts_ahora - float(fetched_at)) < ttl_s
            and isinstance(cache.get("top_artists"), Mapping)
            and isinstance(cache.get("top_tracks"), Mapping)
            and all(isinstance(v, list) for v in cache["top_artists"].values())
            and all(isinstance(v, list) for v in cache["top_tracks"].values())
            and isinstance(cache.get("recent_tracks"), list)
        ):
            return {
                "disponible": True,
                "desde_cache": True,
                "motivo": "ok_cache",
                "top_artists": dict(cache["top_artists"]),
                "top_tracks": dict(cache["top_tracks"]),
                "recent_tracks": list(cache["recent_tracks"]),
            }

    if client_factory is None:
        if httpx is None:
            return {**vacio, "motivo": "httpx_no_disponible"}
        factory: Callable[..., Any] = httpx.Client
    else:
        factory = client_factory

    timeout_efectivo = max(0.2, min(float(timeout_s), 10.0))
    top_artists: dict[str, list[dict[str, Any]]] = {}
    top_tracks: dict[str, list[dict[str, Any]]] = {}
    recent_tracks: list[dict[str, Any]] = []
    total_consultas = (len(_PERIODOS_LASTFM) * 2) + 1
    exitosas = 0

    try:
        with factory(timeout=timeout_efectivo, follow_redirects=False) as client:
            for periodo in _PERIODOS_LASTFM:
                d_art = _get_json_lastfm(
                    client,
                    {
                        "method": "user.getTopArtists",
                        "user": usuario,
                        "api_key": api_key,
                        "format": "json",
                        "period": periodo,
                        "limit": "25",
                    },
                )
                if d_art is not None:
                    exitosas += 1
                    top_artists[periodo] = _parsear_top_artists(d_art)

                d_trk = _get_json_lastfm(
                    client,
                    {
                        "method": "user.getTopTracks",
                        "user": usuario,
                        "api_key": api_key,
                        "format": "json",
                        "period": periodo,
                        "limit": "25",
                    },
                )
                if d_trk is not None:
                    exitosas += 1
                    top_tracks[periodo] = _parsear_top_tracks(d_trk)

            d_rec = _get_json_lastfm(
                client,
                {
                    "method": "user.getRecentTracks",
                    "user": usuario,
                    "api_key": api_key,
                    "format": "json",
                    "limit": "20",
                },
            )
            if d_rec is not None:
                exitosas += 1
                recent_tracks = _parsear_recent_tracks(d_rec, ts_ahora)
    except Exception:
        return {**vacio, "motivo": "error_red"}

    if exitosas == 0:
        return {**vacio, "motivo": "error_red"}

    if exitosas < total_consultas:
        return {
            "disponible": True,
            "desde_cache": False,
            "parcial": True,
            "motivo": "ok_parcial",
            "top_artists": top_artists,
            "top_tracks": top_tracks,
            "recent_tracks": recent_tracks,
        }

    payload_cache = {
        "version": 1,
        "user": usuario,
        "fetched_at": ts_ahora,
        "top_artists": top_artists,
        "top_tracks": top_tracks,
        "recent_tracks": recent_tracks,
    }
    with _LOCK_HISTORIAL:
        _escribir_json_atomico_sin_lock(ruta_c, payload_cache)

    return {
        "disponible": True,
        "desde_cache": False,
        "motivo": "ok_red",
        "top_artists": top_artists,
        "top_tracks": top_tracks,
        "recent_tracks": recent_tracks,
    }


def _validar_limite(valor: Any, default: int, maximo: int) -> int:
    if isinstance(valor, bool):
        raise ValueError("El límite no puede ser booleano.")
    try:
        n = int(valor)
    except (TypeError, ValueError):
        return default
    return max(1, min(n, maximo))


def obtener_perfil_musical(
    limite_recientes: int = 10,
    limite_rescate: int = 8,
    *,
    dias_ventana_reciente: int = 14,
    ruta_historial: Optional[str] = None,
    ruta_cache: Optional[str] = None,
    ttl_cache_s: Optional[int] = None,
    client_factory: Optional[Callable[..., Any]] = None,
    env_fn: Optional[Callable[[str], Optional[str]]] = None,
    ahora: Optional[float] = None,
) -> Resultado:
    """Construye el perfil musical vivo (pulso reciente, rescate histórico y evitar repetir)."""
    lim_rec = _validar_limite(limite_recientes, 10, 30)
    lim_res = _validar_limite(limite_rescate, 8, 20)
    ts_ahora = float(ahora) if ahora is not None else time.time()
    cutoff = ts_ahora - max(1, int(dias_ventana_reciente)) * 86400.0

    historial = cargar_historial_local(ruta_historial=ruta_historial)
    lastfm = obtener_datos_lastfm(
        ruta_cache=ruta_cache,
        ttl_cache_s=ttl_cache_s,
        client_factory=client_factory,
        env_fn=env_fn,
        ahora=ts_ahora,
    )

    fuentes: list[str] = []
    if historial:
        fuentes.append("historial_local")
    if lastfm.get("disponible"):
        fuentes.append("lastfm_cache" if lastfm.get("desde_cache") else "lastfm")

    # 1. Evitar repetir (más reciente primero, deduplicado)
    evitar_repetir: list[dict[str, str]] = []
    vistos_evitar: set[tuple[str, str]] = set()
    for reg in reversed(historial):
        clave = (_normalizar_clave(reg["titulo"]), _normalizar_clave(reg["artista"]))
        if not clave[0] or clave in vistos_evitar:
            continue
        vistos_evitar.add(clave)
        evitar_repetir.append({
            "titulo": reg["titulo"],
            "artista": reg["artista"],
            "tipo": reg["tipo"],
        })
        if len(evitar_repetir) >= lim_rec:
            break

    if len(evitar_repetir) < lim_rec:
        for trk in lastfm.get("recent_tracks", []):
            if not isinstance(trk, Mapping):
                continue
            tit = _limpiar_texto(trk.get("titulo"), 160)
            art = _limpiar_texto(trk.get("artista"), 100)
            clave = (_normalizar_clave(tit), _normalizar_clave(art))
            if not clave[0] or clave in vistos_evitar:
                continue
            vistos_evitar.add(clave)
            evitar_repetir.append({"titulo": tit, "artista": art, "tipo": "tema"})
            if len(evitar_repetir) >= lim_rec:
                break

    # 2. Ventana reciente para pulso y filtrado de rescate histórico
    artistas_recientes_set: set[str] = set()
    temas_recientes_set: set[tuple[str, str]] = set()
    contador_artistas_rec: Counter[str] = Counter()
    nombre_artista_canon: dict[str, str] = {}

    for reg in historial:
        if reg["timestamp"] >= cutoff:
            art_norm = _normalizar_clave(reg["artista"])
            tit_norm = _normalizar_clave(reg["titulo"])
            if art_norm:
                artistas_recientes_set.add(art_norm)
                contador_artistas_rec[art_norm] += 1
                nombre_artista_canon.setdefault(art_norm, reg["artista"])
            if tit_norm:
                temas_recientes_set.add((tit_norm, art_norm))

    top_art_7d = lastfm.get("top_artists", {}).get("7day", []) if isinstance(lastfm.get("top_artists"), Mapping) else []
    top_trk_7d = lastfm.get("top_tracks", {}).get("7day", []) if isinstance(lastfm.get("top_tracks"), Mapping) else []
    if not isinstance(top_art_7d, list):
        top_art_7d = []
    if not isinstance(top_trk_7d, list):
        top_trk_7d = []

    for item in top_art_7d:
        if not isinstance(item, Mapping):
            continue
        nom = _limpiar_texto(item.get("nombre"), 100)
        norm = _normalizar_clave(nom)
        if norm:
            artistas_recientes_set.add(norm)
            contador_artistas_rec[norm] += max(1, _int_seguro(item.get("playcount")))
            nombre_artista_canon.setdefault(norm, nom)

    for item in top_trk_7d:
        if not isinstance(item, Mapping):
            continue
        tit = _limpiar_texto(item.get("titulo"), 160)
        art = _limpiar_texto(item.get("artista"), 100)
        art_norm = _normalizar_clave(art)
        tit_norm = _normalizar_clave(tit)
        if art_norm:
            artistas_recientes_set.add(art_norm)
            nombre_artista_canon.setdefault(art_norm, art)
        if tit_norm:
            temas_recientes_set.add((tit_norm, art_norm))

    for trk in lastfm.get("recent_tracks", []):
        if not isinstance(trk, Mapping):
            continue
        ts_trk = trk.get("timestamp")
        if (
            isinstance(ts_trk, (int, float))
            and not isinstance(ts_trk, bool)
            and math.isfinite(ts_trk)
            and 0 < float(ts_trk) < cutoff
        ):
            continue
        tit = _limpiar_texto(trk.get("titulo"), 160)
        art = _limpiar_texto(trk.get("artista"), 100)
        art_norm = _normalizar_clave(art)
        tit_norm = _normalizar_clave(tit)
        if art_norm:
            artistas_recientes_set.add(art_norm)
            contador_artistas_rec[art_norm] += 1
            nombre_artista_canon.setdefault(art_norm, art)
        if tit_norm:
            temas_recientes_set.add((tit_norm, art_norm))

    pulso_reciente: list[dict[str, str]] = []
    for art_norm, _ in contador_artistas_rec.most_common(6):
        pulso_reciente.append({"nombre": nombre_artista_canon[art_norm], "tipo": "artista"})
    if not pulso_reciente and top_trk_7d:
        for item in top_trk_7d[:4]:
            if isinstance(item, Mapping) and item.get("titulo"):
                pulso_reciente.append({
                    "nombre": _limpiar_texto(item["titulo"], 160),
                    "tipo": "tema",
                    "artista": _limpiar_texto(item.get("artista"), 100),
                })

    # 3. Rescate histórico (fuertes en overall/12month o historial antiguo, ausentes en ventana reciente)
    rescate_historico: list[dict[str, str]] = []
    vistos_rescate: set[tuple[str, str, str]] = set()

    def _agregar_rescate(nombre: str, tipo_item: str, artista_item: str, origen: str) -> None:
        if len(rescate_historico) >= lim_res:
            return
        nom_norm = _normalizar_clave(nombre)
        art_norm = _normalizar_clave(artista_item)
        if not nom_norm:
            return
        clave_r = (tipo_item, nom_norm, art_norm)
        if clave_r in vistos_rescate:
            return
        vistos_rescate.add(clave_r)
        rescate_historico.append({
            "nombre": nombre,
            "tipo": tipo_item,
            "artista": artista_item,
            "origen": origen,
        })

    top_artists_map = lastfm.get("top_artists") if isinstance(lastfm.get("top_artists"), Mapping) else {}
    top_tracks_map = lastfm.get("top_tracks") if isinstance(lastfm.get("top_tracks"), Mapping) else {}

    for periodo in ("12month", "overall"):
        for item in top_artists_map.get(periodo, []) if isinstance(top_artists_map.get(periodo), list) else []:
            if not isinstance(item, Mapping):
                continue
            nom = _limpiar_texto(item.get("nombre"), 100)
            norm = _normalizar_clave(nom)
            if norm and norm not in artistas_recientes_set:
                _agregar_rescate(nom, "artista", "", "lastfm")

    for periodo in ("12month", "overall"):
        for item in top_tracks_map.get(periodo, []) if isinstance(top_tracks_map.get(periodo), list) else []:
            if not isinstance(item, Mapping):
                continue
            tit = _limpiar_texto(item.get("titulo"), 160)
            art = _limpiar_texto(item.get("artista"), 100)
            clave_t = (_normalizar_clave(tit), _normalizar_clave(art))
            if clave_t[0] and clave_t not in temas_recientes_set:
                _agregar_rescate(tit, "tema", art, "lastfm")

    antiguos_hist: Counter[tuple[str, str, str]] = Counter()
    canon_hist: dict[tuple[str, str, str], tuple[str, str, str]] = {}
    for reg in historial:
        if 0 < reg["timestamp"] < cutoff:
            art_norm = _normalizar_clave(reg["artista"])
            tit_norm = _normalizar_clave(reg["titulo"])
            if art_norm and art_norm not in artistas_recientes_set:
                k = ("artista", art_norm, "")
                antiguos_hist[k] += 1
                canon_hist.setdefault(k, (reg["artista"], "artista", ""))
            elif tit_norm and (tit_norm, art_norm) not in temas_recientes_set:
                k = ("tema", tit_norm, art_norm)
                antiguos_hist[k] += 1
                canon_hist.setdefault(k, (reg["titulo"], "tema", reg["artista"]))

    for k, _ in antiguos_hist.most_common(lim_res):
        nom_c, tipo_c, art_c = canon_hist[k]
        _agregar_rescate(nom_c, tipo_c, art_c, "historial")

    if not fuentes:
        mensaje = (
            "Aún no tengo historial musical suficiente ni Last.fm configurado. "
            "Puedes elegir una opción fresca o preguntarme qué me apetece poner."
        )
    else:
        partes_msg: list[str] = []
        if pulso_reciente:
            resumen_pulso = ", ".join(p["nombre"] for p in pulso_reciente[:4])
            partes_msg.append(f"Pulso reciente: {resumen_pulso}.")
        if rescate_historico:
            resumen_rescate = ", ".join(
                f"{r['nombre']} ({r['artista']})" if r["artista"] else r["nombre"]
                for r in rescate_historico[:4]
            )
            partes_msg.append(f"Rescate histórico: {resumen_rescate}.")
        if evitar_repetir:
            resumen_evitar = ", ".join(e["titulo"] for e in evitar_repetir[:5])
            partes_msg.append(f"Evitar repetir: {resumen_evitar}.")
        mensaje = " ".join(partes_msg) or "Perfil musical consultado sin novedades."

    return Resultado(
        ok=True,
        mensaje=mensaje,
        evidencia={
            "fuentes": fuentes,
            "pulso_reciente": pulso_reciente,
            "rescate_historico": rescate_historico,
            "evitar_repetir": evitar_repetir,
            "total_historial_local": len(historial),
            "lastfm_desde_cache": bool(lastfm.get("desde_cache")),
        },
        estado=EstadoResultado.SUCCESS,
    )
