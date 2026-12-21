"""Memoria a largo plazo de Madeline, 100% local: 0 tokens de Groq.

Los recuerdos van a un SQLite con un embedding calculado exclusivamente
a través de la unidad Ollama gestionada y coordinada cuando el runtime
activo dispone de ella (embeddinggemma, en CPU). Buscar es comparar
vectores con numpy.

Si Ollama gestionado no está activo, disponible o cede el slot, el
recuerdo se guarda igual sin embedding y la búsqueda cae a palabras
clave: la memoria nunca rompe una respuesta.

Hay dos tipos de recuerdo:
- "dato": algo que Keric pidió recordar o que contó de sí mismo.
- "conversacion": una pregunta que fue a Groq con su respuesta.
"""
from collections import deque
import logging
import os
import re
import sqlite3
import threading
from functools import wraps
from contextlib import contextmanager
from typing import NamedTuple
from core.runtime import hilo_reserva_recurso
from services.llm.providers.ollama import OllamaProvider
import time
import unicodedata
from datetime import datetime

import numpy as np

log = logging.getLogger(__name__)

RUTA_DB = os.getenv(
    "MADELINE_MEMORIA_DB",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "memoria.db"),
)
MODELO_EMBED = os.getenv("MADELINE_MODELO_EMBED", "embeddinggemma")
TIMEOUT_EMBED = 5.0
TIMEOUT_SLOT_EMBED = 0.2

# embeddinggemma rinde mejor con estos prefijos. Calibrado con frases
# reales: lo relacionado da 0.30-0.60 y lo que no tiene nada que ver
# ~0.10, así que 0.25 deja pasar solo lo que viene al caso.
PREFIJO_CONSULTA = "task: search result | query: "
PREFIJO_DOCUMENTO = "title: none | text: "
UMBRAL_RELEVANCIA = 0.25
UMBRAL_OLVIDAR = 0.35
UMBRAL_DUPLICADO = 0.90

# Las conversaciones de los últimos minutos ya van en historial_chat:
# repetirlas como "recuerdo" gastaría tokens dos veces.
SEGUNDOS_HISTORIAL_RECIENTE = 600

MAX_CARACTERES_RECUERDO = 160

_lock = threading.Lock()
_conexion = None
# Copia en RAM de los recuerdos con embedding, para no leer el SQLite
# entero en cada pregunta. Se invalida al guardar o borrar.
_cache = None


class _PropiedadMemoria(NamedTuple):
    runtime: object
    ticket_previo: int | None = None


_sin_propietario = _PropiedadMemoria(None)
_propiedad = _sin_propietario
_trabajo_local = threading.local()
_lock_admision = threading.Lock()
_permitir_admision_previa = True
_activas_previas = 0


def runtime_actual():
    return _propiedad.runtime


def __getattr__(nombre):
    if nombre == "_runtime":
        return runtime_actual()
    raise AttributeError(nombre)


def _vincular_runtime(runtime):
    global _propiedad
    anterior = _propiedad
    if anterior.runtime is runtime:
        return
    if runtime is None:
        nueva = _sin_propietario
    else:
        ticket = runtime.nuevo_ticket() if _activas_previas else None
        nueva = _PropiedadMemoria(runtime, ticket)

    try:
        if nueva.ticket_previo is not None:
            runtime.admitir("SQLite", "operaciones anteriores al lifespan", ticket=nueva.ticket_previo)
        _propiedad = nueva
    except BaseException as error:
        if _propiedad is not nueva and nueva.ticket_previo is not None:
            try:
                runtime.finalizar(nueva.ticket_previo)
            except BaseException as secundario:
                error.add_note(f"Error al revertir el ticket SQLite: {secundario!r}")
                if runtime.tiene_ticket(nueva.ticket_previo):
                    # Sigue representando a los consumidores previos. El
                    # lifespan recuperará este propietario mediante drenaje.
                    _propiedad = nueva
        raise
    finally:
        if _propiedad is nueva and anterior.ticket_previo is not None:
            anterior.runtime.finalizar(anterior.ticket_previo)


def vincular_runtime(runtime):
    """Confirma en un único estado el propietario y el ticket de la admisión previa."""
    with _lock_admision:
        _vincular_runtime(runtime)


def retirar_runtime(runtime):
    global _permitir_admision_previa
    with _lock_admision:
        if _propiedad.runtime is runtime:
            _permitir_admision_previa = False
            _vincular_runtime(None)


def _reservar_operacion(nombre):
    global _activas_previas
    with _lock_admision:
        runtime = _propiedad.runtime
        if runtime is None:
            if not _permitir_admision_previa:
                raise RuntimeError("La memoria de Madeline está cerrada hasta el próximo lifespan.")
            _activas_previas += 1
        else:
            ticket = runtime.admitir("SQLite", nombre)
            return lambda: runtime.finalizar(ticket)

    def terminar_previa():
        global _activas_previas, _propiedad
        with _lock_admision:
            _activas_previas -= 1
            propietario = _propiedad
            if not _activas_previas and propietario.ticket_previo is not None:
                propietario.runtime.finalizar(propietario.ticket_previo)
                _propiedad = _PropiedadMemoria(propietario.runtime)

    return terminar_previa


@contextmanager
def _operacion_memoria(nombre):
    if getattr(_trabajo_local, "admitido", False):
        yield
        return
    # El executor ya reservó el recurso antes de despachar este hilo.
    terminar = None if hilo_reserva_recurso(runtime_actual(), "SQLite") else _reservar_operacion(nombre)
    _trabajo_local.admitido = True
    try:
        yield
    finally:
        _trabajo_local.admitido = False
        if terminar is not None:
            terminar()


def _proteger_operacion(funcion):
    @wraps(funcion)
    def ejecutar(*args, **kwargs):
        with _operacion_memoria(funcion.__name__):
            return funcion(*args, **kwargs)
    return ejecutar


MAX_TAREAS_SEGUNDO_PLANO = 64
_lock_cola_segundo_plano = threading.Lock()
_cola_segundo_plano = deque()  # tuplas (funcion, args, terminar, es_relleno)
_hilo_segundo_plano = None
_tarea_segundo_plano_en_curso = False
_relleno_pendiente_o_activo = False


def tiene_worker_segundo_plano_activo() -> bool:
    with _lock_cola_segundo_plano:
        return bool(_hilo_segundo_plano is not None and _hilo_segundo_plano.is_alive())


def cerrar():
    global _conexion, _cache
    with _lock:
        if _conexion is not None:
            _conexion.close()
            _conexion = None
            _cache = None
    with _lock_cola_segundo_plano:
        hilo = _hilo_segundo_plano
        puede_esperar = (
            hilo is not None
            and not _cola_segundo_plano
            and not _tarea_segundo_plano_en_curso
            and hilo is not threading.current_thread()
        )
    if puede_esperar:
        hilo.join(timeout=0.5)


def _liberar_ticket_bg_seguro(liberar, nombre: str) -> None:
    try:
        liberar()
    except Exception:
        log.warning("Error al liberar ticket de memoria en segundo plano (%s).", nombre, exc_info=True)


def _drenar_cola_segundo_plano():
    global _hilo_segundo_plano, _tarea_segundo_plano_en_curso, _relleno_pendiente_o_activo
    hilo_actual = threading.current_thread()
    pendientes = []
    try:
        while True:
            with _lock_cola_segundo_plano:
                if not _cola_segundo_plano:
                    if _hilo_segundo_plano is hilo_actual:
                        _hilo_segundo_plano = None
                    return
                funcion, args, terminar, es_relleno = _cola_segundo_plano.popleft()
                _tarea_segundo_plano_en_curso = True
            _trabajo_local.admitido = True
            try:
                funcion(*args)
            except Exception:
                log.warning("Error en tarea de memoria en segundo plano (%s).", funcion.__name__, exc_info=True)
            finally:
                _trabajo_local.admitido = False
                with _lock_cola_segundo_plano:
                    _tarea_segundo_plano_en_curso = False
                    if es_relleno:
                        _relleno_pendiente_o_activo = False
                _liberar_ticket_bg_seguro(terminar, funcion.__name__)
    finally:
        with _lock_cola_segundo_plano:
            _tarea_segundo_plano_en_curso = False
            while _cola_segundo_plano:
                pendientes.append(_cola_segundo_plano.popleft())
            if any(item[3] for item in pendientes):
                _relleno_pendiente_o_activo = False
            if _hilo_segundo_plano is hilo_actual:
                _hilo_segundo_plano = None
        for func_pend, _, liberar, _ in pendientes:
            _liberar_ticket_bg_seguro(liberar, func_pend.__name__)


def _en_segundo_plano(funcion, *args, es_relleno: bool = False) -> bool:
    global _hilo_segundo_plano, _relleno_pendiente_o_activo
    with _lock_cola_segundo_plano:
        if es_relleno and _relleno_pendiente_o_activo:
            return False
        if len(_cola_segundo_plano) >= MAX_TAREAS_SEGUNDO_PLANO:
            return False
        if es_relleno:
            _relleno_pendiente_o_activo = True

    try:
        terminar = _reservar_operacion(funcion.__name__)
    except BaseException:
        if es_relleno:
            with _lock_cola_segundo_plano:
                _relleno_pendiente_o_activo = False
        raise

    rechazada = False
    debe_iniciar = False
    hilo = None
    with _lock_cola_segundo_plano:
        if len(_cola_segundo_plano) >= MAX_TAREAS_SEGUNDO_PLANO:
            if es_relleno:
                _relleno_pendiente_o_activo = False
            rechazada = True
        else:
            _cola_segundo_plano.append((funcion, args, terminar, es_relleno))
            if _hilo_segundo_plano is None:
                hilo = threading.Thread(
                    target=_drenar_cola_segundo_plano,
                    name="madeline-memoria-bg",
                    daemon=True,
                )
                _hilo_segundo_plano = hilo
                debe_iniciar = True
    if rechazada:
        terminar()
        return False
    if debe_iniciar:
        try:
            hilo.start()
        except BaseException:
            pendientes = []
            with _lock_cola_segundo_plano:
                if _hilo_segundo_plano is hilo:
                    _hilo_segundo_plano = None
                while _cola_segundo_plano:
                    pendientes.append(_cola_segundo_plano.popleft())
                if any(item[3] for item in pendientes):
                    _relleno_pendiente_o_activo = False
            for func_pend, _, liberar, _ in pendientes:
                _liberar_ticket_bg_seguro(liberar, func_pend.__name__)
            raise
    return True


def iniciar_relleno_existente():
    return _en_segundo_plano(rellenar_embeddings, es_relleno=True)


def _db() -> sqlite3.Connection:
    global _conexion
    if not getattr(_trabajo_local, "admitido", False):
        raise RuntimeError("SQLite requiere una operación de memoria admitida.")
    if _conexion is None:
        carpeta = os.path.dirname(RUTA_DB)
        if carpeta:
            os.makedirs(carpeta, exist_ok=True)
        conexion = sqlite3.connect(RUTA_DB, timeout=5.0, check_same_thread=False)
        try:
            conexion.execute("PRAGMA busy_timeout = 5000")
            try:
                conexion.execute("PRAGMA journal_mode = WAL")
            except sqlite3.OperationalError:
                pass
            conexion.execute(
                "CREATE TABLE IF NOT EXISTS recuerdos ("
                " id INTEGER PRIMARY KEY,"
                " tipo TEXT NOT NULL,"
                " texto TEXT NOT NULL,"
                " embedding BLOB,"
                " creado REAL NOT NULL)"
            )
            conexion.commit()
        except BaseException:
            conexion.close()
            raise
        _conexion = conexion
    return _conexion


def _resolver_proveedor_embeddings(runtime):
    """Retorna el OllamaProvider gestionado del runtime activo, o None."""
    if runtime is None:
        return None
    proveedores = getattr(runtime, "proveedores", None)
    conversacion = getattr(proveedores, "conversacion", None)
    if isinstance(conversacion, OllamaProvider):
        return conversacion
    return None


def _calcular_embedding_coordinado(texto: str, consulta: bool = False):
    """Vector normalizado del texto vía unidad Ollama gestionada, o None."""
    runtime = runtime_actual()
    proveedor = _resolver_proveedor_embeddings(runtime)
    if proveedor is None:
        return None
    try:
        ticket_ollama = runtime.admitir("ollama", "embedding")
    except RuntimeError:
        return None
    prefijo = PREFIJO_CONSULTA if consulta else PREFIJO_DOCUMENTO
    try:
        crudo = proveedor.generar_embedding_sync(
            prefijo + texto,
            model=MODELO_EMBED,
            timeout=TIMEOUT_EMBED,
            coordinator_timeout_s=TIMEOUT_SLOT_EMBED,
        )
    except Exception as e:
        print(f"[!] Memoria sin embeddings (Ollama gestionado no disponible): {e}")
        return None
    finally:
        runtime.finalizar(ticket_ollama)

    if crudo is None:
        return None
    vector = np.array(crudo, dtype=np.float32)
    if vector.ndim != 1 or vector.size == 0 or not np.all(np.isfinite(vector)):
        return None
    norma = float(np.linalg.norm(vector))
    return vector / norma if norma > 0.0 else None


def _embedding(texto: str, consulta: bool = False):
    """Vector normalizado del texto, o None si Ollama gestionado no está disponible."""
    return _calcular_embedding_coordinado(texto, consulta=consulta)


def _cargar_cache():
    global _cache
    if _cache is None:
        filas = _db().execute(
            "SELECT id, tipo, texto, embedding, creado FROM recuerdos WHERE embedding IS NOT NULL"
        ).fetchall()
        if filas:
            matriz = np.vstack([np.frombuffer(f[3], dtype=np.float32) for f in filas])
        else:
            matriz = np.zeros((0, 0), dtype=np.float32)
        _cache = ([f[0] for f in filas], [f[1] for f in filas],
                  [f[2] for f in filas], [f[4] for f in filas], matriz)
    return _cache


def _similares(vector, tipos=None):
    """[(similitud, id, tipo, texto, creado)] de mayor a menor."""
    ids, tipos_fila, textos, creados, matriz = _cargar_cache()
    if not ids or matriz.shape[1] != vector.shape[0]:
        return []
    similitudes = matriz @ vector
    orden = np.argsort(-similitudes)
    return [
        (float(similitudes[i]), ids[i], tipos_fila[i], textos[i], creados[i])
        for i in orden
        if tipos is None or tipos_fila[i] in tipos
    ]


STOPWORDS_MEMORIA = {
    "madeline", "keric", "favor", "gracias", "hola", "puedes", "quiero",
    "hacer", "decir", "dije", "como", "cuando", "donde", "porque", "este",
    "esta", "esto", "estos", "estas", "todo", "toda", "todos", "todas",
    "algo", "nada", "bueno", "bien", "para", "pero", "tiene", "tengo",
}


def _sin_tildes(texto: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", texto.lower())
        if unicodedata.category(c) != "Mn"
    )


def _palabras_clave(texto: str) -> set:
    return {
        p for p in re.findall(r"\w+", _sin_tildes(texto))
        if len(p) >= 4 and p not in STOPWORDS_MEMORIA
    }


def _por_palabras_clave(consulta: str, tipos=None):
    """Respaldo sin Ollama con scoring BM25/F1 normalizado y umbral mínimo."""
    claves = _palabras_clave(consulta)
    if not claves:
        return []

    # MEM-03: Regla absoluta de término único. Si la consulta tiene un solo término
    # informativo, se restringe a priori de forma absoluta a recuerdos de tipo 'dato'.
    if len(claves) == 1:
        if tipos is not None:
            tipos = set(tipos) & {"dato"}
        else:
            tipos = {"dato"}
        if not tipos:
            return []

    filas = _db().execute("SELECT id, tipo, texto, creado FROM recuerdos").fetchall()
    puntajes = []
    len_q = len(claves)

    for id_, tipo, texto, creado in filas:
        if tipos and tipo not in tipos:
            continue
        claves_rec = _palabras_clave(texto)
        interseccion = claves & claves_rec
        if not interseccion:
            continue

        c_q = len(interseccion) / len_q
        c_r = len(interseccion) / len(claves_rec) if claves_rec else 0.0
        f1 = (2.0 * c_q * c_r) / (c_q + c_r + 1e-6)

        multiplicador = 1.25 if tipo == "dato" else 1.0
        score = f1 * multiplicador

        # Umbral mínimo de relevancia: descartar coincidencias débiles
        if score < 0.40:
            continue

        puntajes.append((score, id_, tipo, texto, creado))

    # Desempate determinista: 1º mayor score, 2º prioridad 'dato', 3º más reciente
    return sorted(puntajes, key=lambda p: (-p[0], 0 if p[2] == "dato" else 1, -p[4]))


@_proteger_operacion
def guardar(texto: str, tipo: str = "dato") -> str:
    """Guarda un recuerdo. Un dato casi igual a otro lo reemplaza
    (ej: "mi hermana se llama Ana" dos veces no queda repetido)."""
    global _cache
    texto = texto.strip()
    vector = _embedding(texto)

    with _lock:
        db = _db()
        try:
            if vector is not None and tipo == "dato":
                parecidos = _similares(vector, tipos={"dato"})
                if parecidos and parecidos[0][0] >= UMBRAL_DUPLICADO:
                    db.execute("DELETE FROM recuerdos WHERE id = ?", (parecidos[0][1],))

            db.execute(
                "INSERT INTO recuerdos (tipo, texto, embedding, creado) VALUES (?, ?, ?, ?)",
                (tipo, texto, vector.tobytes() if vector is not None else None, time.time()),
            )
            db.commit()
            _cache = None
        except BaseException:
            try:
                db.rollback()
            finally:
                _cache = None
            raise
    return texto


def guardar_en_segundo_plano(texto: str, tipo: str = "dato"):
    """Para no atrasar la respuesta hablada esperando a Ollama."""
    _en_segundo_plano(guardar, texto, tipo)


def guardar_conversacion(pregunta: str, respuesta: str):
    pregunta = pregunta.strip()[:150]
    respuesta = respuesta.strip()[:250]
    guardar_en_segundo_plano(f"Keric preguntó: {pregunta} — Madeline respondió: {respuesta}", "conversacion")


@_proteger_operacion
def buscar(consulta: str, k: int = 3) -> list:
    """Los k recuerdos más relevantes para la consulta (puede ser
    ninguno). Cada uno con su fecha, recortado para gastar poco."""
    claves = _palabras_clave(consulta)
    if not claves:
        return []

    tipos_filtro = {"dato"} if len(claves) == 1 else None
    limite_reciente = time.time() - SEGUNDOS_HISTORIAL_RECIENTE
    vector = _embedding(consulta, consulta=True)

    with _lock:
        if vector is not None:
            candidatos = [c for c in _similares(vector, tipos=tipos_filtro) if c[0] >= UMBRAL_RELEVANCIA]
        else:
            candidatos = _por_palabras_clave(consulta, tipos=tipos_filtro)

    elegidos = [
        c for c in candidatos
        if not (c[2] == "conversacion" and c[4] > limite_reciente)
    ][:k]
    return [_formatear(c[3], c[4]) for c in elegidos]


def _formatear(texto: str, creado: float) -> str:
    fecha = datetime.fromtimestamp(creado).strftime("%d/%m/%Y")
    if len(texto) > MAX_CARACTERES_RECUERDO:
        texto = texto[:MAX_CARACTERES_RECUERDO].rsplit(" ", 1)[0] + "…"
    return f"({fecha}) {texto}"


def contexto_recuerdos(consulta: str) -> str:
    """Mensaje de sistema con los recuerdos relevantes, o "" si no
    hay ninguno (y entonces no se gasta ni un token)."""
    recuerdos = buscar(consulta)
    if not recuerdos:
        return ""
    lineas = "\n".join(f"- {r}" for r in recuerdos)
    return f"Recuerdos de Keric (úsalos solo si vienen al caso):\n{lineas}"


@_proteger_operacion
def recuerdos_sobre(tema: str, k: int = 5) -> list:
    """Para "¿qué recuerdas de X?". Sin tema (o "de mí"), los últimos datos."""
    if not tema or _sin_tildes(tema).strip(" ?¿.") in ("mi", "mi mismo", "mi misma"):
        with _lock:
            filas = _db().execute(
                "SELECT texto FROM recuerdos WHERE tipo = 'dato' ORDER BY creado DESC LIMIT ?", (k,)
            ).fetchall()
        return [f[0] for f in filas]

    vector = _embedding(tema, consulta=True)
    with _lock:
        if vector is not None:
            candidatos = [c for c in _similares(vector) if c[0] >= UMBRAL_RELEVANCIA]
        else:
            candidatos = _por_palabras_clave(tema)
    return [c[3] for c in candidatos[:k]]


@_proteger_operacion
def olvidar(tema: str):
    """Borra el recuerdo que mejor coincide con el tema. Devuelve su
    texto, o None si no había nada suficientemente parecido."""
    global _cache
    vector = _embedding(tema, consulta=True)

    with _lock:
        if vector is not None:
            candidatos = [c for c in _similares(vector) if c[0] >= UMBRAL_OLVIDAR]
        else:
            candidatos = _por_palabras_clave(tema)
        if not candidatos:
            return None

        _, id_, _, texto, _ = candidatos[0]
        borrar = [id_]

        # Las charlas que repiten ese dato ("¿qué fondo me recomiendas?"
        # -> "uno morado") también se van: si no, volvería a aparecer.
        claves = _palabras_clave(texto)
        minimo = min(2, len(claves))
        if minimo:
            for otro_id, otro_texto in _db().execute(
                "SELECT id, texto FROM recuerdos WHERE tipo = 'conversacion'"
            ):
                if len(claves & _palabras_clave(otro_texto)) >= minimo:
                    borrar.append(otro_id)

        db = _db()
        try:
            db.executemany("DELETE FROM recuerdos WHERE id = ?", [(i,) for i in set(borrar)])
            db.commit()
            _cache = None
        except BaseException:
            try:
                db.rollback()
            finally:
                _cache = None
            raise
    return texto


@_proteger_operacion
def rellenar_embeddings():
    """Calcula el embedding de los recuerdos que se guardaron con
    Ollama apagado. Se llama al arrancar el servidor."""
    global _cache
    with _lock:
        pendientes = _db().execute(
            "SELECT id, texto FROM recuerdos WHERE embedding IS NULL"
        ).fetchall()

    for id_, texto in pendientes:
        vector = _embedding(texto)
        if vector is None:
            return
        with _lock:
            db = _db()
            try:
                db.execute("UPDATE recuerdos SET embedding = ? WHERE id = ?", (vector.tobytes(), id_))
                db.commit()
                _cache = None
            except BaseException:
                try:
                    db.rollback()
                finally:
                    _cache = None
                raise


# ------------------------------------------------------------
# DATOS PERSONALES DICHOS AL PASAR (sin "recuerda que")
# ------------------------------------------------------------
# Solo frases en primera persona que casi siempre son un dato estable
# sobre Keric. Se guardan además de procesar el mensaje normalmente.
PATRONES_DATO_PERSONAL = [
    r"\bme\s+llamo\s+\w+",
    r"\bmi\s+(?:[\wáéíóúñ]+\s+){1,3}se\s+llama\s+\w+",
    r"\b(?:no\s+)?me\s+(?:gusta|gustan|encanta|encantan)\s+(?:el|la|los|las|mucho|ver|jugar|escuchar|comer|programar)\b.+",
    r"\b(?:odio|detesto|prefiero)\s+(?:el|la|los|las)\s+.+",
    r"\b(?:trabajo|estudio)\s+(?:en|como|de)\s+.+",
    r"\bestoy\s+(?:aprendiendo|estudiando|trabajando\s+en|haciendo\s+un|haciendo\s+una)\s+.+",
    r"\bvivo\s+en\s+.+",
    r"\bmi\s+cumpleaños\s+es\s+.+",
    r"\bnac[ií]\s+(?:el|en)\s+.+",
    r"\bsoy\s+al[eé]rgic[oa]\s+a\s+.+",
    r"\btengo\s+(?:un|una|dos|tres)\s+(?:perr[oa]|gat[oa]|herman[oa]|hij[oa]|novi[oa]|mascota)s?\b.*",
]
_PATRON_DATO_PERSONAL = re.compile("|".join(PATRONES_DATO_PERSONAL), re.IGNORECASE)


def dato_personal(texto: str):
    """La frase del mensaje que cuenta algo de Keric, o None."""
    # Se corta en oraciones, antes de cada "¿" y antes de ", mi/me/..."
    # para separar "estoy aprendiendo Flutter, ¿qué opinas?".
    separadores = (
        r"(?<=[.!;?])\s+|\s*,?\s*¿"
        r"|\s*,\s*(?:y\s+)?(?=(?:me|mi|trabajo|estudio|vivo|tengo|soy|estoy)\b)"
    )
    for frase in re.split(separadores, texto):
        frase = frase.strip(" .!;,")
        if not frase or "?" in frase or frase.startswith("¿"):
            continue
        if _PATRON_DATO_PERSONAL.search(frase):
            return frase
    return None
