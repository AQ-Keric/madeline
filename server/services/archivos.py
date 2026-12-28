"""Operaciones seguras y confinadas sobre archivos y descargas locales (U-5.2)."""

from __future__ import annotations

from datetime import datetime
import errno
import math
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Callable, Optional, Sequence
import unicodedata

try:
    from resultado import EstadoResultado, Resultado
    from tools.recibos import GestorRecibos, ReciboReversible, gestor_recibos
except ModuleNotFoundError as error:
    if error.name not in ("resultado", "tools"):
        raise
    from server.resultado import EstadoResultado, Resultado
    from server.tools.recibos import GestorRecibos, ReciboReversible, gestor_recibos

MAX_PROFUNDIDAD_BUSQUEDA: int = 4
MAX_ENTRADAS_ESCANEO: int = 5000
MAX_RESULTADOS_BUSQUEDA: int = 10
DEFAULT_TIEMPO_MAX_ESCANEO_S: float = 2.5

_SEGMENTOS_PROHIBIDOS: frozenset[str] = frozenset({
    ".ssh",
    ".gnupg",
    ".aws",
    ".git",
    ".kube",
})

_RAICES_SISTEMA_PROHIBIDAS: tuple[Path, ...] = tuple(
    Path(p)
    for p in ("/etc", "/proc", "/sys", "/dev", "/boot", "/root", "/bin", "/sbin", "/usr", "/lib", "/lib64")
)

_NOMBRES_SENSIBLES_EXACTOS: frozenset[str] = frozenset({
    ".env",
    "credentials.json",
    "token.json",
    ".netrc",
    "shadow",
    "passwd",
})

_PREFIJOS_SENSIBLES: tuple[str, ...] = (
    ".env.",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
)

_EXTENSIONES_SENSIBLES: frozenset[str] = frozenset({
    ".pem",
    ".key",
    ".p12",
    ".pfx",
})

_EXTENSIONES_EJECUTABLES: frozenset[str] = frozenset({
    ".sh",
    ".bash",
    ".zsh",
    ".fish",
    ".py",
    ".pl",
    ".rb",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".desktop",
    ".appimage",
    ".run",
    ".bin",
    ".elf",
    ".exe",
    ".msi",
    ".bat",
    ".cmd",
    ".ps1",
    ".jar",
    ".out",
    ".so",
    ".deb",
    ".rpm",
    ".pkg",
    ".flatpakref",
    ".command",
})

_EXTENSIONES_TEMPORALES_DESCARGA: frozenset[str] = frozenset({
    ".part",
    ".crdownload",
    ".tmp",
    ".download",
})

_MAPA_CATEGORIAS: dict[str, frozenset[str]] = {
    "pdfs": frozenset({".pdf"}),
    "documentos": frozenset({".pdf", ".doc", ".docx", ".odt", ".txt", ".md", ".rtf", ".xls", ".xlsx", ".ods", ".csv", ".ppt", ".pptx", ".odp", ".epub", ".log"}),
    "imagenes": frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico", ".tiff", ".tif", ".avif", ".heic", ".jfif"}),
    "videos": frozenset({".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".wmv", ".m4v"}),
    "musica": frozenset({".mp3", ".flac", ".wav", ".ogg", ".opus", ".m4a", ".aac", ".wma"}),
    "audio": frozenset({".mp3", ".flac", ".wav", ".ogg", ".opus", ".m4a", ".aac", ".wma"}),
    "comprimidos": frozenset({".zip", ".tar", ".gz", ".bz2", ".xz", ".zst", ".7z", ".rar", ".tgz"}),
    "instaladores": frozenset({".appimage", ".deb", ".rpm", ".pkg", ".flatpakref", ".msi", ".exe", ".run", ".apk"}),
    "minecraft": frozenset({".jar", ".litematic", ".schem", ".schematic", ".mrpack", ".mcpack", ".mcworld"}),
    "emulacion": frozenset({".cia", ".3dsx", ".cxi", ".cci", ".nds", ".gba", ".gbc", ".gb", ".sfc", ".smc", ".nes", ".n64", ".z64", ".chd", ".cue", ".wbfs", ".xci", ".nsp"}),
    "isos": frozenset({".iso", ".img"}),
    "codigo": frozenset({".py", ".js", ".ts", ".mjs", ".cjs", ".json", ".yaml", ".yml", ".toml", ".html", ".css", ".rs", ".go", ".c", ".cpp", ".h", ".java", ".dart", ".sql", ".sh", ".ino", ".xml", ".r", ".hbs", ".mdj", ".fzz"}),
    "torrents": frozenset({".torrent"}),
    "fuentes": frozenset({".ttf", ".otf", ".woff", ".woff2"}),
    "otros": frozenset(),
}

_NOMBRES_CARPETA_CATEGORIA: dict[str, frozenset[str]] = {
    "pdfs": frozenset({"pdfs", "pdf"}),
    "documentos": frozenset({"documentos", "documento", "docs", "documents", "pdfs", "pdf"}),
    "imagenes": frozenset({"imagenes", "imagen", "images", "fotos", "pictures"}),
    "videos": frozenset({"videos", "video", "peliculas"}),
    "musica": frozenset({"musica", "audio", "audios", "music"}),
    "audio": frozenset({"audio", "audios", "musica", "music"}),
    "comprimidos": frozenset({"comprimidos", "comprimido", "archivos comprimidos", "zips", "archives"}),
    "codigo": frozenset({"codigo", "code", "scripts", "proyectos"}),
    "instaladores": frozenset({"instaladores", "instalador", "installers", "programas", "paquetes"}),
    "minecraft": frozenset({"minecraft", "mc"}),
    "emulacion": frozenset({"emulacion", "roms", "emuladores"}),
    "isos": frozenset({"isos", "iso", "imagenes disco"}),
    "torrents": frozenset({"torrents", "torrent"}),
    "fuentes": frozenset({"fuentes", "fonts", "tipografias"}),
    "otros": frozenset({"otros", "otro", "varios", "misc"}),
}

_TODAS_EXTENSIONES_CATEGORIZADAS: frozenset[str] = frozenset().union(*_MAPA_CATEGORIAS.values())
_CARPETAS_CATEGORIAS_CONOCIDAS_NO_OTROS: frozenset[str] = frozenset().union(
    *(v for k, v in _NOMBRES_CARPETA_CATEGORIA.items() if k != "otros")
)


def _normalizar_texto(texto: str) -> str:
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFD", str(texto))
        if unicodedata.category(c) != "Mn"
    )
    return sin_tildes.lower().strip()


def _contiene_segmento_prohibido(path: Path) -> bool:
    partes = [p.lower() for p in path.parts]
    if any(p in _SEGMENTOS_PROHIBIDOS for p in partes):
        return True
    for i in range(len(partes) - 1):
        if partes[i] == ".config" and partes[i + 1] == "gcloud":
            return True
    return False


def _es_raiz_peligrosa(path: Path) -> bool:
    if path == Path("/") or path == Path("/home"):
        return True
    try:
        home = Path.home().resolve()
        if path == home:
            return True
    except (OSError, RuntimeError):
        return True
    for prohibida in _RAICES_SISTEMA_PROHIBIDAS:
        if path == prohibida or path.is_relative_to(prohibida):
            return True
    if _contiene_segmento_prohibido(path):
        return True
    return False


def obtener_raices_autorizadas(
    raices: Optional[Sequence[Path | str]] = None,
) -> tuple[Path, ...]:
    """Devuelve las raíces absolutas existentes y seguras (fail-closed -> ())."""
    if raices is None:
        crudas: list[str] = []
        for var in ("MADELINE_RUTA_DESCARGAS", "MADELINE_RUTAS_ARCHIVOS"):
            valor = os.environ.get(var, "")
            if valor:
                crudas.extend(valor.split(os.pathsep))
        entradas: Sequence[Path | str] = crudas
    else:
        entradas = raices

    validas: list[Path] = []
    vistas: set[Path] = set()
    for item in entradas:
        if item is None:
            continue
        texto = str(item).strip()
        if not texto or "\x00" in texto or any(ord(c) < 32 for c in texto):
            continue
        candidato = Path(texto)
        if not candidato.is_absolute():
            continue
        if _contiene_segmento_prohibido(candidato):
            continue
        try:
            resuelta = candidato.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if not resuelta.is_dir():
            continue
        if _es_raiz_peligrosa(resuelta):
            continue
        if resuelta not in vistas:
            vistas.add(resuelta)
            validas.append(resuelta)

    return tuple(validas)


def es_ruta_sensible(path: Path) -> bool:
    """True si la ruta apunta a secretos, credenciales o metadatos sensibles."""
    if _contiene_segmento_prohibido(path):
        return True
    nombre = path.name.lower()
    if nombre in _NOMBRES_SENSIBLES_EXACTOS:
        return True
    if any(nombre.startswith(prefijo) for prefijo in _PREFIJOS_SENSIBLES):
        return True
    if path.suffix.lower() in _EXTENSIONES_SENSIBLES:
        return True
    return False


def _esta_dentro_de_raices(path: Path, raices_eff: tuple[Path, ...]) -> bool:
    return any(path.is_relative_to(raiz) for raiz in raices_eff)


def validar_ruta_autorizada(
    ruta: str,
    *,
    debe_existir: bool,
    solo_archivo: bool = False,
    raices: Optional[Sequence[Path | str]] = None,
) -> tuple[Optional[Path], Optional[str]]:
    """Valida confinamiento, ausencia de traversal/symlinks maliciosos y sensibilidad."""
    if not isinstance(ruta, str) or not ruta.strip():
        return None, "Error: debes indicar una ruta válida."
    if "\x00" in ruta or any(ord(c) < 32 for c in ruta):
        return None, "Error: la ruta contiene caracteres de control no permitidos."

    raices_eff = obtener_raices_autorizadas(raices)
    if not raices_eff:
        return (
            None,
            "Error: no hay carpetas de archivos autorizadas. "
            "Configura MADELINE_RUTA_DESCARGAS o MADELINE_RUTAS_ARCHIVOS.",
        )

    p = Path(ruta.strip())
    candidato = p if p.is_absolute() else (raices_eff[0] / p)

    if es_ruta_sensible(candidato):
        return None, "Error: por seguridad no se permite acceder a ese archivo sensible."

    if debe_existir:
        try:
            resuelta = candidato.resolve(strict=True)
        except FileNotFoundError:
            return None, f"Error: no encontré la ruta '{ruta}'."
        except (OSError, RuntimeError) as exc:
            return None, f"Error: no pude resolver la ruta '{ruta}': {exc}"

        if not _esta_dentro_de_raices(resuelta, raices_eff):
            return None, "Error: la ruta está fuera de las carpetas autorizadas."
        if es_ruta_sensible(resuelta):
            return None, "Error: por seguridad no se permite acceder a ese archivo sensible."
        if solo_archivo and not resuelta.is_file():
            return None, f"Error: la ruta '{ruta}' no es un archivo regular."
        return resuelta, None

    # debe_existir=False (destino nuevo)
    if candidato.name in ("", ".", ".."):
        return None, "Error: nombre de archivo destino inválido."
    if es_ruta_sensible(candidato):
        return None, "Error: por seguridad no se permite usar ese nombre de archivo sensible."

    try:
        padre_resuelto = candidato.parent.resolve(strict=True)
    except FileNotFoundError:
        return None, "Error: la carpeta destino no existe."
    except (OSError, RuntimeError) as exc:
        return None, f"Error: no pude validar la carpeta destino: {exc}"

    if not _esta_dentro_de_raices(padre_resuelto, raices_eff):
        return None, "Error: la carpeta destino está fuera de las carpetas autorizadas."

    if candidato.is_symlink():
        try:
            objetivo = candidato.resolve(strict=False)
            if not _esta_dentro_de_raices(objetivo, raices_eff):
                return None, "Error: el destino es un enlace simbólico fuera de las carpetas autorizadas."
            if es_ruta_sensible(objetivo):
                return None, "Error: el destino es un enlace simbólico hacia un archivo sensible."
        except (OSError, RuntimeError):
            return None, "Error: enlace simbólico de destino inválido."

    destino_final = padre_resuelto / candidato.name
    if not _esta_dentro_de_raices(destino_final, raices_eff):
        return None, "Error: la ruta destino está fuera de las carpetas autorizadas."
    if es_ruta_sensible(destino_final):
        return None, "Error: por seguridad no se permite usar ese destino sensible."
    return destino_final, None


def es_archivo_ejecutable_o_script(path: Path) -> tuple[bool, str]:
    """Detecta archivos ejecutables, scripts o binarios por extensión, magic bytes o +x."""
    ext = path.suffix.lower()
    if ext in _EXTENSIONES_EJECUTABLES:
        return True, f"extensión ejecutable/script ({ext})"

    try:
        with open(path, "rb") as fh:
            cabecera = fh.read(4)
        if cabecera.startswith(b"#!"):
            return True, "script con shebang (#!)"
        if cabecera.startswith(b"\x7fELF"):
            return True, "binario ejecutable ELF"
    except OSError:
        pass

    try:
        modo = os.stat(path).st_mode
        if modo & 0o111:
            return True, "permiso ejecutable POSIX (+x)"
    except OSError:
        pass

    return False, ""


def verificar_confirmacion_apertura(
    args: dict[str, Any],
    *,
    raices: Optional[Sequence[Path | str]] = None,
) -> tuple[bool, str]:
    """Predicate para CatalogoTools: solo pide F-01 si la ruta es válida y ejecutable."""
    ruta = args.get("ruta")
    if not isinstance(ruta, str):
        return False, ""
    resuelta, err = validar_ruta_autorizada(ruta, debe_existir=True, solo_archivo=True, raices=raices)
    if err is not None or resuelta is None:
        return False, ""
    return es_archivo_ejecutable_o_script(resuelta)


def _coincide_categoria(
    categoria_norm: str,
    archivo: Path,
    raiz: Path,
) -> bool:
    extensiones = _MAPA_CATEGORIAS.get(categoria_norm)
    nombres_carpeta = _NOMBRES_CARPETA_CATEGORIA.get(categoria_norm, frozenset({categoria_norm}))

    try:
        rel_parent_parts = archivo.relative_to(raiz).parent.parts
    except ValueError:
        rel_parent_parts = ()
    for parte in rel_parent_parts:
        parte_norm = _normalizar_texto(parte)
        if parte_norm == categoria_norm or parte_norm in nombres_carpeta:
            return True

    if categoria_norm == "otros":
        if any(_normalizar_texto(p) in _CARPETAS_CATEGORIAS_CONOCIDAS_NO_OTROS for p in rel_parent_parts):
            return False
        return archivo.suffix.lower() not in _TODAS_EXTENSIONES_CATEGORIZADAS

    if extensiones is not None and archivo.suffix.lower() in extensiones:
        return True
    return False


def _ordenar_dirs_por_mtime(
    actual: Path,
    nombres: list[str],
    *,
    excedio_fn: Optional[Callable[[], bool]] = None,
) -> list[str]:
    def _mtime(nombre: str) -> float:
        if excedio_fn is not None and excedio_fn():
            return 0.0
        try:
            return os.stat(actual / nombre).st_mtime
        except OSError:
            return 0.0

    return sorted(nombres, key=_mtime, reverse=True)


def _resolver_timeout_escaneo(
    tiempo_max_s: Optional[float],
) -> tuple[Optional[float], Optional[str]]:
    if tiempo_max_s is None:
        env_raw = os.getenv("MADELINE_ARCHIVOS_TIMEOUT_ESCANEO_S", "").strip()
        if not env_raw:
            return DEFAULT_TIEMPO_MAX_ESCANEO_S, None
        try:
            val_env = float(env_raw)
        except ValueError:
            return DEFAULT_TIEMPO_MAX_ESCANEO_S, None
        if not math.isfinite(val_env) or val_env <= 0:
            return DEFAULT_TIEMPO_MAX_ESCANEO_S, None
        return val_env, None

    if (
        isinstance(tiempo_max_s, bool)
        or not isinstance(tiempo_max_s, (int, float))
        or not math.isfinite(float(tiempo_max_s))
        or float(tiempo_max_s) <= 0
    ):
        return None, "Error: el parámetro 'tiempo_max_s' debe ser un número finito mayor que 0."
    return float(tiempo_max_s), None


def buscar_archivos_recientes(
    consulta: Optional[str] = None,
    categoria: Optional[str] = None,
    extension: Optional[str] = None,
    dias: Optional[int] = None,
    limite: int = 10,
    *,
    raices: Optional[Sequence[Path | str]] = None,
    tiempo_max_s: Optional[float] = None,
    reloj: Callable[[], float] = time.monotonic,
) -> Resultado:
    """Busca archivos recientes dentro de las raíces autorizadas con cotas estrictas."""
    timeout_eff, err_timeout = _resolver_timeout_escaneo(tiempo_max_s)
    if err_timeout is not None or timeout_eff is None:
        return Resultado(
            ok=False,
            mensaje=err_timeout or "Error: parámetro 'tiempo_max_s' inválido.",
            evidencia={"tipo_error": "validacion_argumentos"},
            estado=EstadoResultado.FAILURE,
        )

    raices_eff = obtener_raices_autorizadas(raices)
    if not raices_eff:
        return Resultado(
            ok=False,
            mensaje=(
                "No pude buscar archivos: no hay carpetas autorizadas. "
                "Configura MADELINE_RUTA_DESCARGAS o MADELINE_RUTAS_ARCHIVOS."
            ),
            evidencia={"tipo_error": "sin_raices_autorizadas"},
            estado=EstadoResultado.FAILURE,
        )

    if isinstance(limite, bool):
        return Resultado(
            ok=False,
            mensaje="Error: el parámetro 'limite' debe ser un entero entre 1 y 10.",
            evidencia={"tipo_error": "validacion_argumentos"},
            estado=EstadoResultado.FAILURE,
        )
    try:
        limite_eff = max(1, min(int(limite), MAX_RESULTADOS_BUSQUEDA))
    except (TypeError, ValueError):
        limite_eff = MAX_RESULTADOS_BUSQUEDA

    ext_norm: Optional[str] = None
    if extension is not None and str(extension).strip():
        e = str(extension).strip().lower()
        ext_norm = e if e.startswith(".") else f".{e}"

    cat_norm: Optional[str] = None
    if categoria is not None and str(categoria).strip():
        cat_norm = _normalizar_texto(categoria)

    consulta_norm: Optional[str] = None
    if consulta is not None and str(consulta).strip():
        consulta_norm = _normalizar_texto(consulta)

    cutoff_mtime: Optional[float] = None
    if dias is not None:
        if (
            isinstance(dias, bool)
            or not isinstance(dias, (int, float))
            or (isinstance(dias, float) and not math.isfinite(dias))
            or dias < 0
        ):
            return Resultado(
                ok=False,
                mensaje="Error: el parámetro 'dias' debe ser un número mayor o igual a 0.",
                evidencia={"tipo_error": "validacion_argumentos"},
                estado=EstadoResultado.FAILURE,
            )
        if dias == 0:
            cutoff_mtime = datetime.now().replace(
                hour=0, minute=0, second=0, microsecond=0
            ).timestamp()
        else:
            cutoff_mtime = time.time() - (float(dias) * 86400.0)

    encontrados: list[tuple[float, dict[str, Any]]] = []
    vistas: set[Path] = set()
    carpetas_visitadas: set[Path] = set()
    escaneados = 0
    truncado_escaneo = False
    tiempo_agotado = False
    inicio = reloj()

    def _excedio_tiempo() -> bool:
        nonlocal truncado_escaneo, tiempo_agotado
        if (reloj() - inicio) >= timeout_eff:
            truncado_escaneo = True
            tiempo_agotado = True
            return True
        return False

    def _procesar_archivo(cand: Path, raiz: Path) -> bool:
        nonlocal escaneados, truncado_escaneo
        if _excedio_tiempo():
            return False
        escaneados += 1
        if escaneados > MAX_ENTRADAS_ESCANEO:
            truncado_escaneo = True
            return False

        if cand.is_symlink() or es_ruta_sensible(cand) or cand.suffix.lower() in _EXTENSIONES_TEMPORALES_DESCARGA:
            return True
        try:
            resuelta = cand.resolve(strict=True)
        except (OSError, RuntimeError):
            return True
        if not _esta_dentro_de_raices(resuelta, raices_eff) or es_ruta_sensible(resuelta):
            return True
        if resuelta in vistas or not resuelta.is_file():
            return True

        if ext_norm is not None and resuelta.suffix.lower() != ext_norm:
            return True
        if consulta_norm is not None and consulta_norm not in _normalizar_texto(resuelta.name):
            return True
        if cat_norm is not None and not _coincide_categoria(cat_norm, resuelta, raiz):
            return True

        try:
            st = os.stat(resuelta)
        except OSError:
            return True

        if cutoff_mtime is not None and st.st_mtime < cutoff_mtime:
            return True

        vistas.add(resuelta)
        try:
            carpeta_rel = str(resuelta.parent.relative_to(raiz))
        except ValueError:
            carpeta_rel = resuelta.parent.name
        if carpeta_rel == ".":
            carpeta_rel = raiz.name

        encontrados.append((
            st.st_mtime,
            {
                "nombre": resuelta.name,
                "ruta": str(resuelta),
                "carpeta": carpeta_rel,
                "tamano_bytes": int(st.st_size),
                "modificado": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
            },
        ))
        return True

    def _escanear_carpeta(carpeta: Path, raiz: Path) -> None:
        nonlocal truncado_escaneo
        if truncado_escaneo or _excedio_tiempo():
            return
        for dirpath, dirnames, filenames in os.walk(carpeta, followlinks=False):
            if truncado_escaneo or _excedio_tiempo():
                return
            actual = Path(dirpath)
            if actual in carpetas_visitadas:
                dirnames[:] = []
                continue
            try:
                rel_dir = actual.relative_to(raiz)
                profundidad = len(rel_dir.parts)
            except ValueError:
                dirnames[:] = []
                continue

            carpetas_visitadas.add(actual)
            if profundidad >= MAX_PROFUNDIDAD_BUSQUEDA:
                dirnames[:] = []
            else:
                filtrados = [
                    d
                    for d in dirnames
                    if d.lower() not in _SEGMENTOS_PROHIBIDOS
                    and not (actual / d).is_symlink()
                    and not _contiene_segmento_prohibido(actual / d)
                    and (actual / d) not in carpetas_visitadas
                ]
                dirnames[:] = _ordenar_dirs_por_mtime(actual, filtrados, excedio_fn=_excedio_tiempo)

            for nombre in filenames:
                if not _procesar_archivo(actual / nombre, raiz):
                    return

    nombres_cat_prioridad = (
        _NOMBRES_CARPETA_CATEGORIA.get(cat_norm, frozenset({cat_norm})) | {cat_norm}
        if cat_norm is not None
        else frozenset()
    )

    for raiz in raices_eff:
        if truncado_escaneo or _excedio_tiempo():
            break
        if cat_norm is not None:
            dirs_prio: list[str] = []
            dirs_resto: list[str] = []
            archivos_raiz: list[Path] = []
            try:
                with os.scandir(raiz) as it:
                    for entry in it:
                        nombre_e = entry.name
                        ruta_e = raiz / nombre_e
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if nombre_e.lower() in _SEGMENTOS_PROHIBIDOS or _contiene_segmento_prohibido(ruta_e):
                                continue
                            if _normalizar_texto(nombre_e) in nombres_cat_prioridad:
                                dirs_prio.append(nombre_e)
                            else:
                                dirs_resto.append(nombre_e)
                        elif entry.is_file(follow_symlinks=False):
                            archivos_raiz.append(ruta_e)
            except OSError:
                continue

            carpetas_visitadas.add(raiz)
            for d in _ordenar_dirs_por_mtime(raiz, dirs_prio, excedio_fn=_excedio_tiempo):
                if truncado_escaneo:
                    break
                _escanear_carpeta(raiz / d, raiz)
            def _mtime_arch(p: Path) -> float:
                if _excedio_tiempo():
                    return 0.0
                try:
                    return os.stat(p).st_mtime
                except OSError:
                    return 0.0

            archivos_raiz_orden = sorted(archivos_raiz, key=_mtime_arch, reverse=True) if not truncado_escaneo else []
            for archivo_r in archivos_raiz_orden:
                if truncado_escaneo or not _procesar_archivo(archivo_r, raiz):
                    break
            for d in _ordenar_dirs_por_mtime(raiz, dirs_resto, excedio_fn=_excedio_tiempo):
                if truncado_escaneo:
                    break
                _escanear_carpeta(raiz / d, raiz)
        else:
            _escanear_carpeta(raiz, raiz)

    encontrados.sort(key=lambda item: item[0], reverse=True)
    total = len(encontrados)
    items = [item[1] for item in encontrados[:limite_eff]]

    if not items:
        return Resultado(
            ok=True,
            mensaje="No encontré archivos que coincidan en tus carpetas autorizadas.",
            evidencia={
                "archivos": [],
                "total_encontrados": 0,
                "truncado_escaneo": truncado_escaneo,
                "tiempo_agotado": tiempo_agotado,
            },
            estado=EstadoResultado.SUCCESS,
        )

    nombres = ", ".join(it["nombre"] for it in items[:5])
    extra = f" (y {total - 5} más)" if total > 5 else ""
    mensaje = (
        f"Encontré {total} archivo{'s' if total != 1 else ''}: {nombres}{extra}."
    )
    return Resultado(
        ok=True,
        mensaje=mensaje,
        evidencia={
            "archivos": items,
            "total_encontrados": total,
            "truncado_escaneo": truncado_escaneo,
            "tiempo_agotado": tiempo_agotado,
        },
        estado=EstadoResultado.SUCCESS,
    )


def abrir_archivo(
    ruta: str,
    *,
    _confirmado_f01: bool = False,
    raices: Optional[Sequence[Path | str]] = None,
    launcher: Optional[Callable[[list[str]], Any]] = None,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> Resultado:
    """Abre un archivo autorizado con xdg-open; ejecutables/scripts exigen F-01."""
    resuelta, err = validar_ruta_autorizada(
        ruta,
        debe_existir=True,
        solo_archivo=True,
        raices=raices,
    )
    if err is not None or resuelta is None:
        return Resultado(
            ok=False,
            mensaje=err or "Error: ruta no autorizada.",
            evidencia={"tipo_error": "ruta_no_autorizada", "ruta": str(ruta)},
            estado=EstadoResultado.FAILURE,
        )

    es_peligroso, motivo = es_archivo_ejecutable_o_script(resuelta)
    if es_peligroso and not _confirmado_f01:
        return Resultado(
            ok=False,
            mensaje=(
                f"El archivo {resuelta.name} es un ejecutable o script ({motivo}) "
                "y requiere confirmación explícita antes de abrirlo."
            ),
            evidencia={
                "requiere_confirmacion": True,
                "motivo": motivo,
                "ruta": str(resuelta),
            },
            estado=EstadoResultado.NEEDS_CONFIRMATION,
        )

    cmd = ["xdg-open", str(resuelta)]
    try:
        if launcher is not None:
            launcher(cmd)
        else:
            resolver_bin = which_fn or shutil.which
            if not resolver_bin("xdg-open"):
                return Resultado(
                    ok=False,
                    mensaje="No pude abrir el archivo: xdg-open no está disponible en el sistema.",
                    evidencia={"tipo_error": "binario_no_disponible", "ruta": str(resuelta)},
                    estado=EstadoResultado.FAILURE,
                )
            subprocess.Popen(
                cmd,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
    except Exception as exc:
        return Resultado(
            ok=False,
            mensaje=f"No pude abrir '{resuelta.name}': {exc}",
            evidencia={"tipo_error": "error_lanzamiento", "ruta": str(resuelta)},
            estado=EstadoResultado.FAILURE,
        )

    return Resultado(
        ok=True,
        mensaje=f"Abrí el archivo {resuelta.name}.",
        evidencia={"ruta": str(resuelta), "nombre": resuelta.name},
        estado=EstadoResultado.SUCCESS,
    )


def _copiar_exclusivo_y_borrar(origen: Path, destino_final: Path, modo: int) -> None:
    creado = False
    fd = -1
    try:
        fd = os.open(
            str(destino_final),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            modo & 0o777,
        )
        creado = True
        with os.fdopen(fd, "wb") as dst:
            fd = -1
            with open(origen, "rb") as src:
                shutil.copyfileobj(src, dst, length=65536)
        shutil.copystat(origen, destino_final)
        os.chmod(destino_final, modo & 0o777)
        os.unlink(origen)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if creado:
            try:
                os.unlink(destino_final)
            except OSError:
                pass
        raise


def _mover_archivo_sin_sobrescribir(origen: Path, destino_final: Path) -> None:
    """Mueve un archivo garantizando no sobrescribir archivos ni symlinks existentes."""
    if destino_final.exists() or destino_final.is_symlink():
        raise FileExistsError(f"El destino ya existe: {destino_final}")

    st_origen = os.stat(origen)
    st_padre = os.stat(destino_final.parent)

    if st_origen.st_dev == st_padre.st_dev:
        try:
            os.link(origen, destino_final)
        except FileExistsError:
            raise
        except OSError as exc:
            if exc.errno in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS):
                _copiar_exclusivo_y_borrar(origen, destino_final, st_origen.st_mode)
                return
            raise
        try:
            os.unlink(origen)
        except Exception:
            try:
                os.unlink(destino_final)
            except OSError:
                pass
            raise
        return

    _copiar_exclusivo_y_borrar(origen, destino_final, st_origen.st_mode)


def mover_archivo(
    origen: str,
    destino: str,
    *,
    raices: Optional[Sequence[Path | str]] = None,
    gestor: Optional[GestorRecibos] = None,
) -> Resultado:
    """Mueve un archivo dentro de raíces autorizadas sin sobrescribir y emite recibo."""
    raices_eff = obtener_raices_autorizadas(raices)
    if raices_eff and isinstance(origen, str) and origen.strip():
        if "\x00" in origen or any(ord(c) < 32 for c in origen):
            return Resultado(
                ok=False,
                mensaje="Error: la ruta de origen contiene caracteres de control no permitidos.",
                evidencia={"tipo_error": "origen_no_autorizado", "origen": str(origen)},
                estado=EstadoResultado.FAILURE,
            )
        orig_raw = Path(origen.strip())
        orig_cand = orig_raw if orig_raw.is_absolute() else (raices_eff[0] / orig_raw)
        if orig_cand.is_symlink():
            return Resultado(
                ok=False,
                mensaje="Error: por seguridad no se permite mover enlaces simbólicos.",
                evidencia={"tipo_error": "origen_symlink", "origen": str(origen)},
                estado=EstadoResultado.FAILURE,
            )

    origen_resuelto, err_origen = validar_ruta_autorizada(
        origen,
        debe_existir=True,
        solo_archivo=True,
        raices=raices,
    )
    if err_origen is not None or origen_resuelto is None:
        return Resultado(
            ok=False,
            mensaje=err_origen or "Error: ruta de origen no autorizada.",
            evidencia={"tipo_error": "origen_no_autorizado", "origen": str(origen)},
            estado=EstadoResultado.FAILURE,
        )

    destino_strip = destino.strip() if isinstance(destino, str) else ""
    destino_termina_en_sep = bool(
        destino_strip and (destino_strip.endswith("/") or destino_strip.endswith(os.sep))
    )

    destino_existente, err_dest_ex = validar_ruta_autorizada(
        destino,
        debe_existir=True,
        solo_archivo=False,
        raices=raices,
    )
    if err_dest_ex is None and destino_existente is not None and destino_existente.is_dir():
        destino_final = destino_existente / origen_resuelto.name
        if es_ruta_sensible(destino_final):
            return Resultado(
                ok=False,
                mensaje="Error: por seguridad no se permite usar ese destino sensible.",
                evidencia={"tipo_error": "destino_sensible"},
                estado=EstadoResultado.FAILURE,
            )
    else:
        if destino_termina_en_sep:
            return Resultado(
                ok=False,
                mensaje=f"Error: la carpeta destino '{destino_strip}' no existe.",
                evidencia={"tipo_error": "destino_directorio_inexistente", "destino": destino_strip},
                estado=EstadoResultado.FAILURE,
            )
        destino_final, err_dest = validar_ruta_autorizada(
            destino,
            debe_existir=False,
            solo_archivo=False,
            raices=raices,
        )
        if err_dest is not None or destino_final is None:
            return Resultado(
                ok=False,
                mensaje=err_dest or "Error: ruta de destino no autorizada.",
                evidencia={"tipo_error": "destino_no_autorizado", "destino": str(destino)},
                estado=EstadoResultado.FAILURE,
            )

    if origen_resuelto == destino_final:
        return Resultado(
            ok=False,
            mensaje="Error: el origen y el destino son exactamente la misma ruta.",
            evidencia={"tipo_error": "misma_ruta", "origen": str(origen_resuelto)},
            estado=EstadoResultado.FAILURE,
        )

    if destino_final.exists() or destino_final.is_symlink():
        return Resultado(
            ok=False,
            mensaje=f"No pude mover '{origen_resuelto.name}': ya existe un archivo en el destino.",
            evidencia={
                "tipo_error": "destino_existente",
                "origen": str(origen_resuelto),
                "destino": str(destino_final),
            },
            estado=EstadoResultado.FAILURE,
        )

    try:
        _mover_archivo_sin_sobrescribir(origen_resuelto, destino_final)
        st_dest = os.stat(destino_final)
    except FileExistsError:
        return Resultado(
            ok=False,
            mensaje=f"No pude mover '{origen_resuelto.name}': ya existe un archivo en el destino.",
            evidencia={"tipo_error": "destino_existente"},
            estado=EstadoResultado.FAILURE,
        )
    except Exception as exc:
        return Resultado(
            ok=False,
            mensaje=f"No pude mover '{origen_resuelto.name}': {exc}",
            evidencia={"tipo_error": "error_movimiento"},
            estado=EstadoResultado.FAILURE,
        )

    gestor_eff = gestor or gestor_recibos
    recibo = gestor_eff.registrar(
        "mover_archivo",
        str(origen_resuelto),
        str(destino_final),
        st_dev=st_dest.st_dev,
        st_ino=st_dest.st_ino,
        tamano_bytes=st_dest.st_size,
    )
    return Resultado(
        ok=True,
        mensaje=(
            f"Moví {origen_resuelto.name} a {destino_final.parent.name}/{destino_final.name}. "
            f"Puedes deshacerlo con el recibo {recibo.recibo_id}."
        ),
        evidencia={
            "recibo_id": recibo.recibo_id,
            "origen": str(origen_resuelto),
            "destino": str(destino_final),
        },
        estado=EstadoResultado.SUCCESS,
    )


def deshacer_movimiento_archivo(
    recibo_id: Optional[str] = None,
    *,
    raices: Optional[Sequence[Path | str]] = None,
    gestor: Optional[GestorRecibos] = None,
) -> Resultado:
    """Revierte un movimiento de archivo previo verificando raíces, ausencia de colisión y postcondición."""
    gestor_eff = gestor or gestor_recibos

    def _revertir(recibo: ReciboReversible) -> Resultado:
        if Path(recibo.destino).is_symlink():
            return Resultado(
                ok=False,
                mensaje="No pude deshacer el movimiento: el destino actual es un enlace simbólico.",
                evidencia={"recibo_id": recibo.recibo_id, "tipo_error": "destino_symlink"},
                estado=EstadoResultado.FAILURE,
            )

        destino_actual, err_dest = validar_ruta_autorizada(
            recibo.destino,
            debe_existir=True,
            solo_archivo=True,
            raices=raices,
        )
        if err_dest is not None or destino_actual is None:
            return Resultado(
                ok=False,
                mensaje="No pude deshacer el movimiento: el archivo actual ya no es válido o no está autorizado.",
                evidencia={"recibo_id": recibo.recibo_id, "tipo_error": "destino_invalido"},
                estado=EstadoResultado.FAILURE,
            )

        if recibo.st_ino is not None or recibo.tamano_bytes is not None:
            try:
                st_dest = os.stat(destino_actual)
            except OSError:
                return Resultado(
                    ok=False,
                    mensaje="No pude deshacer el movimiento: no pude inspeccionar el archivo actual.",
                    evidencia={"recibo_id": recibo.recibo_id, "tipo_error": "destino_invalido"},
                    estado=EstadoResultado.FAILURE,
                )
            mismo_dev = recibo.st_dev is not None and recibo.st_dev == st_dest.st_dev
            ino_distinto = mismo_dev and recibo.st_ino is not None and st_dest.st_ino != recibo.st_ino
            tamano_distinto = recibo.tamano_bytes is not None and st_dest.st_size != recibo.tamano_bytes
            if ino_distinto or tamano_distinto:
                return Resultado(
                    ok=False,
                    mensaje="No pude deshacer el movimiento: el archivo en destino fue modificado o reemplazado.",
                    evidencia={"recibo_id": recibo.recibo_id, "tipo_error": "archivo_modificado"},
                    estado=EstadoResultado.FAILURE,
                )

        origen_restaurar, err_orig = validar_ruta_autorizada(
            recibo.origen,
            debe_existir=False,
            solo_archivo=False,
            raices=raices,
        )
        if err_orig is not None or origen_restaurar is None:
            return Resultado(
                ok=False,
                mensaje="No pude deshacer el movimiento: la ruta original ya no está autorizada.",
                evidencia={"recibo_id": recibo.recibo_id, "tipo_error": "origen_no_autorizado"},
                estado=EstadoResultado.FAILURE,
            )

        if origen_restaurar.exists() or origen_restaurar.is_symlink():
            return Resultado(
                ok=False,
                mensaje=f"No pude deshacer el movimiento: ya existe un archivo en la ubicación original '{origen_restaurar.name}'.",
                evidencia={"recibo_id": recibo.recibo_id, "tipo_error": "colision_origen"},
                estado=EstadoResultado.FAILURE,
            )

        try:
            _mover_archivo_sin_sobrescribir(destino_actual, origen_restaurar)
        except FileExistsError:
            return Resultado(
                ok=False,
                mensaje=f"No pude deshacer el movimiento: ya existe un archivo en '{origen_restaurar.name}'.",
                evidencia={"recibo_id": recibo.recibo_id, "tipo_error": "colision_origen"},
                estado=EstadoResultado.FAILURE,
            )
        except Exception as exc:
            return Resultado(
                ok=False,
                mensaje=f"No pude deshacer el movimiento: {exc}",
                evidencia={"recibo_id": recibo.recibo_id, "tipo_error": "error_reversion"},
                estado=EstadoResultado.FAILURE,
            )

        if not origen_restaurar.is_file() or destino_actual.exists():
            return Resultado(
                ok=False,
                mensaje="No pude verificar la restauración completa del archivo.",
                evidencia={"recibo_id": recibo.recibo_id, "tipo_error": "postcondicion_fallida"},
                estado=EstadoResultado.FAILURE,
            )

        return Resultado(
            ok=True,
            mensaje=f"Deshice el movimiento: {origen_restaurar.name} volvió a su ubicación original.",
            evidencia={
                "recibo_id": recibo.recibo_id,
                "origen": str(origen_restaurar),
                "destino": str(destino_actual),
            },
            estado=EstadoResultado.SUCCESS,
        )

    return gestor_eff.consumir_y_revertir(recibo_id, _revertir)
