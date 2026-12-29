"""Desambiguación e interpretación estructurada de intenciones (Stage 4.5 — U-4.5).

Módulo puro (sin FastAPI) que reutiliza los snapshots profundamente inmutables
de ``core.conversacion`` para:
- Detectar ambigüedades directas (Bluetooth, objetivo/destino faltante, energía vs BT).
- Detectar comandos contradictorios dentro de una misma frase sin ejecutar ninguno.
- Resolver referentes contextuales pronominales contra ``entidades_activas``.
- Resolver respuestas multiturno a ``DesambiguacionPendiente`` con cota de reintentos.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
import re
import time
from types import MappingProxyType
from typing import Any, Optional
import unicodedata

try:
    from core.conversacion import (
        DesambiguacionPendiente,
        InstantaneaEstadoConversacional,
        OpcionDesambiguacion,
        _congelar_mapping,
        _descongelar_mapping,
        calcular_edad,
    )
except ModuleNotFoundError as error:
    if error.name != "core":
        raise
    from server.core.conversacion import (
        DesambiguacionPendiente,
        InstantaneaEstadoConversacional,
        OpcionDesambiguacion,
        _congelar_mapping,
        _descongelar_mapping,
        calcular_edad,
    )


class TipoIntencion(str, Enum):
    EJECUTABLE = "ejecutable"
    AMBIGUA = "ambigua"
    CONFLICTIVA = "conflictiva"
    CANCELACION = "cancelacion"
    CONVERSACIONAL = "conversacional"
    VACIA = "vacia"


class MotivoAmbiguedad(str, Enum):
    DISPOSITIVO_BT_FALTANTE = "dispositivo_bt_faltante"
    DESTINO_FALTANTE = "destino_faltante"
    OBJETIVO_FALTANTE = "objetivo_faltante"
    ENERGIA_O_BT_AMBIGUO = "energia_o_bt_ambiguo"
    REFERENTE_CONTEXTUAL_FALTANTE = "referente_contextual_faltante"
    COMANDOS_CONFLICTIVOS = "comandos_conflictivos"


@dataclass(frozen=True, slots=True)
class ComandoInterpretado:
    comando: str
    args: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "args", _congelar_mapping(self.args, estricto=True))

    def args_copia(self) -> dict[str, Any]:
        return _descongelar_mapping(self.args)


@dataclass(frozen=True, slots=True)
class InterpretacionIntencion:
    tipo: TipoIntencion
    comandos: tuple[ComandoInterpretado, ...] = ()
    desambiguacion: Optional[DesambiguacionPendiente] = None
    motivo: Optional[MotivoAmbiguedad] = None
    explicacion: str = ""
    origen_referente: str = ""


_PATRON_CORTESIA_INICIO = re.compile(
    r"^(?:madeline|madelain|oye|por\s+favor|porfa)[,\s]+",
    re.IGNORECASE,
)
_PATRON_CORTESIA_FIN = re.compile(
    r"[\s,]+(?:por\s+favor|porfa|ahora|ya|please)[\s.!¡¿?]*$",
    re.IGNORECASE,
)
_PATRON_CANCELACION_PURA = re.compile(
    r"^(?:no(?:\s*,?\s*(?:cancela|cancelar|olv[ií]dalo|nada|gracias|ningun[oa]))?"
    r"|cancela(?:r)?|olv[ií]dalo|negativo|ningun[oa])[\s.!¡¿?]*$",
    re.IGNORECASE,
)
_PATRON_NO_CON_RESTO = re.compile(r"^[¿¡]?\s*no\s*,\s*(.+)$", re.IGNORECASE)
_PATRON_NEGACION = re.compile(r"^(?:no|nunca|jam[aá]s)\b", re.IGNORECASE)
_PATRON_APAGA_TODO = re.compile(
    r"^(?:(?:madeline|madelain)[,\s]+)?apag(?:a|ar)\s+todo(?:\s+(?:por\s+favor|porfa))?[\s.!¡¿?]*$",
    re.IGNORECASE,
)

_PATRON_CERRAR_PRONOMINAL = re.compile(
    r"^(?:ci[eé]rra(?:la|lo)|cierra\s+(?:esa\s+ventana|la\s+ventana|la\s+app|eso))[\s.!¡¿?]*$",
    re.IGNORECASE,
)
_PATRON_ABRIR_PRONOMINAL = re.compile(
    r"^(?:[aá]bre(?:la|lo)|vuelve\s+a\s+abrir(?:la|lo))[\s.!¡¿?]*$",
    re.IGNORECASE,
)
_PATRON_MOVER_PRONOMINAL = re.compile(
    r"^(?:mu[eé]vela|p[aá]sala|ll[eé]vala|m[aá]ndala)\s+al?\s+(?:escritorio\s+)?(?P<dest>\d+|anterior|previo|atr[aá]s|siguiente|pr[oó]ximo|adelante)[\s.!¡¿?]*$",
    re.IGNORECASE,
)

_PATRON_ABRE_SOLO = re.compile(r"^(?:abre|abrir)[\s.!¡¿?]*$", re.IGNORECASE)
_PATRON_CIERRA_SOLO = re.compile(r"^(?:cierra|cerrar)[\s.!¡¿?]*$", re.IGNORECASE)
_PATRON_CAMBIA_ESCRITORIO_SOLO = re.compile(
    r"^(?:cambia(?:r)?|p[aá]same|mueve)\s+de\s+escritorio[\s.!¡¿?]*$",
    re.IGNORECASE,
)
_PATRON_MUEVE_SIN_DESTINO = re.compile(
    r"^(?:mueve|mover|pasa|pasar|manda|mandar)\s+(?P<app>.+?)[\s.!¡¿?]*$",
    re.IGNORECASE,
)
_PATRON_CON_DESTINO = re.compile(
    r"\b(?:a|al|hacia)\s+(?:el\s+)?(?:escritorio\s+)?(?:\d+|anterior|previo|atr[aá]s|siguiente|pr[oó]ximo|adelante)\b",
    re.IGNORECASE,
)
_PATRON_APAGA_AMBIGUO = re.compile(
    r"^(?:apaga(?:r)?|ap[aá]galo|apaga\s+eso)[\s.!¡¿?]*$",
    re.IGNORECASE,
)
_PATRON_DESTINO_ESCRITORIO = re.compile(
    r"^(?:(?:al|a|en\s+el)\s+)?(?:escritorio\s+)?(?P<dest>\d+|anterior|previo|atr[aá]s|siguiente|pr[oó]ximo|adelante)[\s.!¡¿?]*$",
    re.IGNORECASE,
)

_ORDEN_ORDINALES: dict[str, int] = {
    "1": 0,
    "uno": 0,
    "primero": 0,
    "primera": 0,
    "el primero": 0,
    "la primera": 0,
    "opcion 1": 0,
    "la opcion 1": 0,
    "2": 1,
    "dos": 1,
    "segundo": 1,
    "segunda": 1,
    "el segundo": 1,
    "la segunda": 1,
    "opcion 2": 1,
    "la opcion 2": 1,
    "3": 2,
    "tres": 2,
    "tercero": 2,
    "tercera": 2,
    "el tercero": 2,
    "la tercera": 2,
}


def _normalizar_texto(texto: str) -> str:
    nfkd = unicodedata.normalize("NFKD", texto.lower())
    sin_tildes = "".join(c for c in nfkd if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", sin_tildes).strip()


def _quitar_cortesias(texto: str) -> str:
    limpio = texto.strip()
    while True:
        nuevo = _PATRON_CORTESIA_INICIO.sub("", limpio)
        nuevo = _PATRON_CORTESIA_FIN.sub("", nuevo)
        nuevo = nuevo.strip(" \t\r\n.,;!¡¿?")
        if nuevo == limpio:
            return nuevo
        limpio = nuevo


def _normalizar_opcion(texto: str) -> str:
    norm = _normalizar_texto(_quitar_cortesias(texto))
    norm = re.sub(r"^(?:el|la|los|las|al|a|de|del|en)\s+", "", norm)
    return re.sub(r"\s+", " ", norm).strip(" .,;!¡¿?")


def _normalizar_destino(dest_raw: str) -> Any:
    dest_norm = _normalizar_texto(dest_raw)
    if dest_norm.isdigit():
        return int(dest_norm)
    if dest_norm in ("anterior", "previo", "atras"):
        return "anterior"
    if dest_norm in ("siguiente", "proximo", "adelante"):
        return "siguiente"
    return dest_norm


def _es_pregunta_o_negacion(texto: str) -> bool:
    if "?" in texto or "¿" in texto:
        return True
    limpio = _quitar_cortesias(texto)
    return bool(_PATRON_NEGACION.search(limpio))


def _etiqueta_legible_comando(comando: str, args: Mapping[str, Any]) -> str:
    if comando == "abrir_aplicacion":
        return f"abrir {args.get('app_name', 'la aplicación')}"
    if comando == "cerrar_aplicacion":
        return f"cerrar {args.get('app_name', 'la aplicación')}"
    if comando == "bluetooth":
        return "encender bluetooth" if args.get("accion") == "encender" else "apagar bluetooth"
    if comando == "volumen":
        return "subir volumen" if args.get("accion") == "subir" else "bajar volumen"
    if comando == "conectar_bluetooth":
        return f"conectar {args.get('dispositivo', 'dispositivo')}"
    if comando == "desconectar_bluetooth":
        return f"desconectar {args.get('dispositivo', 'dispositivo')}"
    if comando == "mostrar_avatar":
        return "mostrar avatar" if args.get("accion") == "mostrar" else "esconder avatar"
    return comando


def construir_desambiguacion_bluetooth(
    accion: str,
    dispositivos_bt: Mapping[str, str],
    origen: str,
    *,
    pregunta: str = "",
    ahora: Optional[float] = None,
    ttl_s: float = 30.0,
) -> DesambiguacionPendiente:
    """Construye una desambiguación deduplicando dispositivos Bluetooth por MAC."""
    if accion not in ("conectar", "desconectar"):
        raise ValueError(f"Acción Bluetooth inválida: {accion!r}")
    creada = time.monotonic() if ahora is None else float(ahora)
    grupos: dict[str, list[str]] = {}
    for nombre, mac in dispositivos_bt.items():
        clave_mac = str(mac).lower().strip()
        grupos.setdefault(clave_mac, []).append(str(nombre).strip())

    comando = "conectar_bluetooth" if accion == "conectar" else "desconectar_bluetooth"
    opciones: list[OpcionDesambiguacion] = []
    etiquetas: list[str] = []
    for nombres in grupos.values():
        unicos = list(dict.fromkeys(n for n in nombres if n))
        if not unicos:
            continue
        con_tilde = [n for n in unicos if any(ord(c) > 127 for c in n)]
        etiqueta = con_tilde[0] if con_tilde else unicos[0]
        aliases = tuple(n for n in unicos if n != etiqueta)
        opciones.append(
            OpcionDesambiguacion(
                etiqueta=etiqueta,
                comando=comando,
                args={"dispositivo": etiqueta},
                aliases=aliases,
            )
        )
        etiquetas.append(etiqueta)

    if not pregunta:
        verbo = "conectar" if accion == "conectar" else "desconectar"
        if etiquetas:
            lista = " o ".join(etiquetas) if len(etiquetas) == 2 else ", ".join(etiquetas)
            pregunta = f"¿Qué dispositivo Bluetooth quieres {verbo}: {lista}?"
        else:
            pregunta = f"¿Qué dispositivo Bluetooth quieres {verbo}?"

    return DesambiguacionPendiente(
        motivo=MotivoAmbiguedad.DISPOSITIVO_BT_FALTANTE.value,
        pregunta=pregunta,
        opciones=tuple(opciones),
        creada_en=creada,
        ttl_s=ttl_s,
        origen=origen,
        comando_base=comando,
        slot_faltante="dispositivo",
    )


def detectar_conflicto_comandos(
    comandos: Sequence[tuple[str, Mapping[str, Any]]],
    origen: str,
    *,
    ahora: Optional[float] = None,
    ttl_s: float = 30.0,
) -> Optional[DesambiguacionPendiente]:
    """Detecta pares de comandos contradictorios en una misma frase."""
    if len(comandos) < 2:
        return None
    creada = time.monotonic() if ahora is None else float(ahora)
    par_conflicto: Optional[tuple[tuple[str, dict[str, Any]], tuple[str, dict[str, Any]]]] = None

    for i in range(len(comandos)):
        c1, a1_raw = comandos[i]
        a1 = dict(a1_raw) if isinstance(a1_raw, Mapping) else {}
        for j in range(i + 1, len(comandos)):
            c2, a2_raw = comandos[j]
            a2 = dict(a2_raw) if isinstance(a2_raw, Mapping) else {}

            if {c1, c2} == {"abrir_aplicacion", "cerrar_aplicacion"}:
                app1 = str(a1.get("app_name", "")).lower().strip()
                app2 = str(a2.get("app_name", "")).lower().strip()
                if app1 and app1 == app2:
                    par_conflicto = ((c1, a1), (c2, a2))
                    break

            if c1 == "bluetooth" and c2 == "bluetooth":
                acc = {a1.get("accion"), a2.get("accion")}
                if acc == {"encender", "apagar"}:
                    par_conflicto = ((c1, a1), (c2, a2))
                    break

            if c1 == "volumen" and c2 == "volumen":
                acc = {a1.get("accion"), a2.get("accion")}
                if acc == {"subir", "bajar"}:
                    par_conflicto = ((c1, a1), (c2, a2))
                    break

            if {c1, c2} == {"conectar_bluetooth", "desconectar_bluetooth"}:
                d1 = _normalizar_texto(str(a1.get("dispositivo", "")))
                d2 = _normalizar_texto(str(a2.get("dispositivo", "")))
                if d1 and d1 == d2:
                    par_conflicto = ((c1, a1), (c2, a2))
                    break

            if c1 == "mostrar_avatar" and c2 == "mostrar_avatar":
                acc = {a1.get("accion"), a2.get("accion")}
                if acc == {"mostrar", "esconder"}:
                    par_conflicto = ((c1, a1), (c2, a2))
                    break
        if par_conflicto is not None:
            break

    if par_conflicto is None:
        return None

    (c1, a1), (c2, a2) = par_conflicto
    et1 = _etiqueta_legible_comando(c1, a1)
    et2 = _etiqueta_legible_comando(c2, a2)
    opciones = (
        OpcionDesambiguacion(etiqueta=et1, comando=c1, args=a1),
        OpcionDesambiguacion(etiqueta=et2, comando=c2, args=a2),
    )
    return DesambiguacionPendiente(
        motivo=MotivoAmbiguedad.COMANDOS_CONFLICTIVOS.value,
        pregunta=f"Me pediste dos acciones contradictorias: ¿prefieres {et1} o {et2}?",
        opciones=opciones,
        creada_en=creada,
        ttl_s=ttl_s,
        origen=origen,
    )


def _canonicos_bt_por_clave(dispositivos_bt: Mapping[str, str]) -> dict[str, str]:
    grupos: dict[str, list[str]] = {}
    for nombre, mac in dispositivos_bt.items():
        clave_mac = str(mac).lower().strip()
        grupos.setdefault(clave_mac, []).append(str(nombre).strip())
    mapa: dict[str, str] = {}
    for nombres in grupos.values():
        unicos = list(dict.fromkeys(n for n in nombres if n))
        if not unicos:
            continue
        con_tilde = [n for n in unicos if any(ord(c) > 127 for c in n)]
        canonico = con_tilde[0] if con_tilde else unicos[0]
        for n in unicos:
            mapa[_normalizar_texto(n)] = canonico
    return mapa


def detectar_conflicto_en_texto(
    texto: str,
    origen: str,
    *,
    dispositivos_bt: Mapping[str, str],
    ahora: Optional[float] = None,
    ttl_s: float = 30.0,
) -> Optional[DesambiguacionPendiente]:
    """Detecta órdenes contradictorias coordinadas sobre un único objeto compartido."""
    if not texto or _es_pregunta_o_negacion(texto):
        return None
    norm = _normalizar_texto(texto)
    creada = time.monotonic() if ahora is None else float(ahora)

    def _construir(op1: OpcionDesambiguacion, op2: OpcionDesambiguacion) -> DesambiguacionPendiente:
        return DesambiguacionPendiente(
            motivo=MotivoAmbiguedad.COMANDOS_CONFLICTIVOS.value,
            pregunta=f"Me pediste dos órdenes contradictorias: ¿prefieres {op1.etiqueta} o {op2.etiqueta}?",
            opciones=(op1, op2),
            creada_en=creada,
            ttl_s=ttl_s,
            origen=origen,
        )

    # 1. Bluetooth poder
    if (
        re.search(r"\b(prende|enciende|activa|habilita)\b", norm)
        and re.search(r"\b(apaga|desactiva|deshabilita)\b", norm)
        and re.search(r"\bbluetooth\b", norm)
    ):
        return _construir(
            OpcionDesambiguacion("encender bluetooth", "bluetooth", {"accion": "encender"}),
            OpcionDesambiguacion("apagar bluetooth", "bluetooth", {"accion": "apagar"}),
        )

    # 2. Volumen
    if (
        re.search(r"\b(sube|subir|aumenta|aumentar)\b", norm)
        and re.search(r"\b(baja|bajar|reduce|reducir|disminuye|disminuir)\b", norm)
        and re.search(r"\b(volumen|audio|sonido)\b", norm)
    ):
        return _construir(
            OpcionDesambiguacion("subir volumen", "volumen", {"accion": "subir", "porcentaje": 10}),
            OpcionDesambiguacion("bajar volumen", "volumen", {"accion": "bajar", "porcentaje": 10}),
        )

    # 3. Bluetooth dispositivo
    if (
        re.search(r"\b(conecta|conectar|vincula|vincular|empareja|emparejar)\b", norm)
        and re.search(r"\b(desconecta|desconectar|desvincula|desvincular)\b", norm)
        and dispositivos_bt
    ):
        mapa_bt = _canonicos_bt_por_clave(dispositivos_bt)
        for clave_norm, canonico in mapa_bt.items():
            if clave_norm and re.search(rf"\b{re.escape(clave_norm)}\b", norm):
                return _construir(
                    OpcionDesambiguacion(f"conectar {canonico}", "conectar_bluetooth", {"dispositivo": canonico}),
                    OpcionDesambiguacion(f"desconectar {canonico}", "desconectar_bluetooth", {"dispositivo": canonico}),
                )

    # 4. Avatar
    if (
        re.search(r"\b(muestrate|aparece|asomate|sal)\b", norm)
        and re.search(r"\b(escondete|ocultate|guardate)\b", norm)
    ):
        return _construir(
            OpcionDesambiguacion("mostrar avatar", "mostrar_avatar", {"accion": "mostrar"}),
            OpcionDesambiguacion("esconder avatar", "mostrar_avatar", {"accion": "esconder"}),
        )

    return None


def resolver_referente_contextual(
    texto: str,
    snap: InstantaneaEstadoConversacional,
    *,
    ahora: Optional[float] = None,
    ttl_s: float = 30.0,
) -> tuple[str, list[tuple[str, dict[str, Any]]], Optional[DesambiguacionPendiente]]:
    """Resuelve órdenes pronominales contra las entidades activas del snapshot."""
    if _es_pregunta_o_negacion(texto):
        return "NO_APLICA", [], None
    limpio = _quitar_cortesias(texto)
    creada = time.monotonic() if ahora is None else float(ahora)
    entidades = snap.entidades_activas

    if _PATRON_CERRAR_PRONOMINAL.search(limpio):
        es_ventana = "ventana" in limpio.lower()
        orden = ("ventana", "aplicacion") if es_ventana else ("aplicacion", "ventana")
        for tipo in orden:
            ent = entidades.get(tipo)
            if ent is not None:
                return "RESUELTA", [("cerrar_aplicacion", {"app_name": ent.valor})], None
        return (
            "AMBIGUA",
            [],
            DesambiguacionPendiente(
                motivo=MotivoAmbiguedad.REFERENTE_CONTEXTUAL_FALTANTE.value,
                pregunta="¿Qué aplicación o ventana quieres cerrar?",
                opciones=(),
                creada_en=creada,
                ttl_s=ttl_s,
                origen=snap.origen,
                comando_base="cerrar_aplicacion",
                slot_faltante="app_name",
            ),
        )

    if _PATRON_ABRIR_PRONOMINAL.search(limpio):
        archivo_reciente = next(
            (o for o in snap.objetos_sesion if o.tipo == "archivo" and o.ruta),
            None,
        )
        ent = entidades.get("aplicacion")
        if archivo_reciente is not None and (
            ent is None
            or calcular_edad(archivo_reciente.actualizado_en, ahora=snap.evaluada_en)
            <= calcular_edad(ent.actualizada_en, ahora=snap.evaluada_en)
        ):
            return "NO_APLICA", [], None
        if ent is not None:
            return "RESUELTA", [("abrir_aplicacion", {"app_name": ent.valor})], None
        return (
            "AMBIGUA",
            [],
            DesambiguacionPendiente(
                motivo=MotivoAmbiguedad.REFERENTE_CONTEXTUAL_FALTANTE.value,
                pregunta="¿Qué aplicación quieres abrir?",
                opciones=(),
                creada_en=creada,
                ttl_s=ttl_s,
                origen=snap.origen,
                comando_base="abrir_aplicacion",
                slot_faltante="app_name",
            ),
        )

    match_mov = _PATRON_MOVER_PRONOMINAL.search(limpio)
    if match_mov:
        dest = _normalizar_destino(match_mov.group("dest"))
        for tipo in ("aplicacion", "ventana"):
            ent = entidades.get(tipo)
            if ent is not None:
                return "RESUELTA", [("mover_ventana", {"app_name": ent.valor, "escritorio": dest})], None
        return (
            "AMBIGUA",
            [],
            DesambiguacionPendiente(
                motivo=MotivoAmbiguedad.REFERENTE_CONTEXTUAL_FALTANTE.value,
                pregunta=f"¿Qué aplicación o ventana quieres mover al escritorio {dest}?",
                opciones=(),
                creada_en=creada,
                ttl_s=ttl_s,
                origen=snap.origen,
                comando_base="mover_ventana",
                slot_faltante="app_name",
                args_parciales={"escritorio": dest},
            ),
        )

    return "NO_APLICA", [], None


def detectar_ambiguedad_directa(
    texto: str,
    snap: InstantaneaEstadoConversacional,
    *,
    dispositivos_bt: Mapping[str, str],
    resolver_app_fn: Callable[[str], Any],
    ahora: Optional[float] = None,
    ttl_s: float = 30.0,
) -> Optional[DesambiguacionPendiente]:
    """Detecta órdenes directas incompletas o ambiguas sin interceptar preguntas ni 'apaga todo'."""
    if _es_pregunta_o_negacion(texto) or _PATRON_APAGA_TODO.search(texto.strip()):
        return None
    limpio = _quitar_cortesias(texto)
    creada = time.monotonic() if ahora is None else float(ahora)

    if _PATRON_ABRE_SOLO.search(limpio):
        return DesambiguacionPendiente(
            motivo=MotivoAmbiguedad.OBJETIVO_FALTANTE.value,
            pregunta="¿Qué aplicación quieres abrir?",
            opciones=(),
            creada_en=creada,
            ttl_s=ttl_s,
            origen=snap.origen,
            comando_base="abrir_aplicacion",
            slot_faltante="app_name",
        )

    if _PATRON_CIERRA_SOLO.search(limpio):
        return DesambiguacionPendiente(
            motivo=MotivoAmbiguedad.OBJETIVO_FALTANTE.value,
            pregunta="¿Qué aplicación quieres cerrar?",
            opciones=(),
            creada_en=creada,
            ttl_s=ttl_s,
            origen=snap.origen,
            comando_base="cerrar_aplicacion",
            slot_faltante="app_name",
        )

    if _PATRON_CAMBIA_ESCRITORIO_SOLO.search(limpio):
        return DesambiguacionPendiente(
            motivo=MotivoAmbiguedad.DESTINO_FALTANTE.value,
            pregunta="¿A qué escritorio quieres cambiar: anterior, siguiente o un número?",
            opciones=(
                OpcionDesambiguacion(
                    etiqueta="anterior",
                    comando="cambiar_escritorio",
                    args={"escritorio": "anterior"},
                    aliases=("previo", "atras", "atrás"),
                ),
                OpcionDesambiguacion(
                    etiqueta="siguiente",
                    comando="cambiar_escritorio",
                    args={"escritorio": "siguiente"},
                    aliases=("proximo", "próximo", "adelante"),
                ),
            ),
            creada_en=creada,
            ttl_s=ttl_s,
            origen=snap.origen,
            comando_base="cambiar_escritorio",
            slot_faltante="escritorio",
        )

    match_mov = _PATRON_MUEVE_SIN_DESTINO.search(limpio)
    if match_mov and not _PATRON_CON_DESTINO.search(limpio):
        objetivo = match_mov.group("app").strip()
        obj_norm = _normalizar_texto(objetivo)
        if obj_norm not in ("de escritorio", "escritorio"):
            es_ventana_generica = obj_norm in ("esta ventana", "la ventana")
            if es_ventana_generica or resolver_app_fn(objetivo) is not None:
                return DesambiguacionPendiente(
                    motivo=MotivoAmbiguedad.DESTINO_FALTANTE.value,
                    pregunta=f"¿A qué escritorio quieres mover {objetivo}?",
                    opciones=(
                        OpcionDesambiguacion(
                            etiqueta="anterior",
                            comando="mover_ventana",
                            args={"app_name": objetivo, "escritorio": "anterior"},
                            aliases=("previo", "atras", "atrás"),
                        ),
                        OpcionDesambiguacion(
                            etiqueta="siguiente",
                            comando="mover_ventana",
                            args={"app_name": objetivo, "escritorio": "siguiente"},
                            aliases=("proximo", "próximo", "adelante"),
                        ),
                    ),
                    creada_en=creada,
                    ttl_s=ttl_s,
                    origen=snap.origen,
                    comando_base="mover_ventana",
                    slot_faltante="escritorio",
                    args_parciales={"app_name": objetivo},
                )

    if _PATRON_APAGA_AMBIGUO.search(limpio):
        return DesambiguacionPendiente(
            motivo=MotivoAmbiguedad.ENERGIA_O_BT_AMBIGUO.value,
            pregunta="¿Quieres apagar el bluetooth o la computadora?",
            opciones=(
                OpcionDesambiguacion(
                    etiqueta="bluetooth",
                    comando="bluetooth",
                    args={"accion": "apagar"},
                    aliases=("el bluetooth", "bt", "blutu"),
                ),
                OpcionDesambiguacion(
                    etiqueta="computadora",
                    comando="confirmar_accion",
                    args={"accion": "apagar"},
                    aliases=("pc", "la pc", "computador", "la computadora", "equipo", "el equipo", "sistema", "el sistema"),
                ),
            ),
            creada_en=creada,
            ttl_s=ttl_s,
            origen=snap.origen,
        )

    return None


def _coincide_opcion(texto: str, opciones: Sequence[OpcionDesambiguacion]) -> Optional[OpcionDesambiguacion]:
    if not opciones:
        return None
    norm = _normalizar_opcion(texto)
    norm_full = _normalizar_texto(_quitar_cortesias(texto))
    if not norm_full:
        return None

    idx = _ORDEN_ORDINALES.get(norm_full)
    if idx is None:
        idx = _ORDEN_ORDINALES.get(norm)
    if idx is not None and 0 <= idx < len(opciones):
        return opciones[idx]

    for op in opciones:
        candidatos = (op.etiqueta, *op.aliases)
        for cand in candidatos:
            cand_norm = _normalizar_opcion(cand)
            cand_full = _normalizar_texto(cand)
            if norm_full == cand_full or (cand_norm and norm == cand_norm):
                return op
    return None


def resolver_respuesta_desambiguacion(
    pendiente: DesambiguacionPendiente,
    texto: str,
    *,
    resolver_app_fn: Callable[[str], Any],
    es_comando_nuevo_fn: Optional[Callable[[str], bool]] = None,
    max_reintentos: int = 1,
) -> tuple[str, list[tuple[str, dict[str, Any]]], Optional[DesambiguacionPendiente]]:
    """Resuelve la respuesta del usuario frente a una desambiguación pendiente."""
    crudo = texto.strip()
    if not crudo:
        return _repreguntar_o_agotar(pendiente, max_reintentos)

    opcion = _coincide_opcion(crudo, pendiente.opciones)
    if opcion is not None:
        return "RESUELTA", [(opcion.comando, opcion.args_copia())], None

    if _PATRON_CANCELACION_PURA.search(crudo):
        return "CANCELADA", [], None

    if es_comando_nuevo_fn is not None:
        if es_comando_nuevo_fn(crudo):
            return "DESCARTADA_POR_NUEVO_MENSAJE", [], None
        match_no = _PATRON_NO_CON_RESTO.search(crudo)
        if match_no:
            resto = match_no.group(1).strip()
            if resto and not _PATRON_CANCELACION_PURA.search(resto) and es_comando_nuevo_fn(resto):
                return "DESCARTADA_POR_NUEVO_MENSAJE", [], None

    limpio = _quitar_cortesias(crudo)
    if pendiente.slot_faltante == "escritorio" and pendiente.comando_base:
        match_dest = _PATRON_DESTINO_ESCRITORIO.search(limpio)
        if match_dest:
            dest = _normalizar_destino(match_dest.group("dest"))
            args = _descongelar_mapping(pendiente.args_parciales)
            args["escritorio"] = dest
            return "RESUELTA", [(pendiente.comando_base, args)], None

    if pendiente.slot_faltante == "app_name" and pendiente.comando_base and limpio:
        if resolver_app_fn(limpio) is not None:
            args = _descongelar_mapping(pendiente.args_parciales)
            args["app_name"] = limpio
            return "RESUELTA", [(pendiente.comando_base, args)], None

    return _repreguntar_o_agotar(pendiente, max_reintentos)


def _repreguntar_o_agotar(
    pendiente: DesambiguacionPendiente,
    max_reintentos: int,
) -> tuple[str, list[tuple[str, dict[str, Any]]], Optional[DesambiguacionPendiente]]:
    if pendiente.reintentos < max_reintentos:
        nueva = DesambiguacionPendiente(
            motivo=pendiente.motivo,
            pregunta=pendiente.pregunta,
            opciones=pendiente.opciones,
            creada_en=pendiente.creada_en,
            ttl_s=pendiente.ttl_s,
            origen=pendiente.origen,
            comando_base=pendiente.comando_base,
            slot_faltante=pendiente.slot_faltante,
            args_parciales=pendiente.args_parciales,
            reintentos=pendiente.reintentos + 1,
        )
        return "REPREGUNTAR", [], nueva
    return "AGOTADA", [], None


def interpretar_intencion(
    texto: str,
    snap: InstantaneaEstadoConversacional,
    *,
    comandos_router: Sequence[tuple[str, Mapping[str, Any]]] = (),
    dispositivos_bt: Mapping[str, str] = MappingProxyType({}),
    resolver_app_fn: Optional[Callable[[str], Any]] = None,
    ahora: Optional[float] = None,
    ttl_s: float = 30.0,
) -> InterpretacionIntencion:
    """Punto de entrada puro para interpretar una intención sobre el snapshot actual."""
    if not texto or not texto.strip():
        return InterpretacionIntencion(tipo=TipoIntencion.VACIA, explicacion="Mensaje vacío.")

    if len(comandos_router) >= 2:
        conflicto = detectar_conflicto_comandos(comandos_router, snap.origen, ahora=ahora, ttl_s=ttl_s)
        if conflicto is not None:
            return InterpretacionIntencion(
                tipo=TipoIntencion.CONFLICTIVA,
                desambiguacion=conflicto,
                motivo=MotivoAmbiguedad.COMANDOS_CONFLICTIVOS,
                explicacion=conflicto.pregunta,
            )

    if comandos_router:
        cmds = tuple(ComandoInterpretado(c, dict(a)) for c, a in comandos_router)
        return InterpretacionIntencion(tipo=TipoIntencion.EJECUTABLE, comandos=cmds)

    estado_ref, cmds_ref, desamb_ref = resolver_referente_contextual(texto, snap, ahora=ahora, ttl_s=ttl_s)
    if estado_ref == "RESUELTA":
        cmds = tuple(ComandoInterpretado(c, a) for c, a in cmds_ref)
        return InterpretacionIntencion(
            tipo=TipoIntencion.EJECUTABLE,
            comandos=cmds,
            origen_referente="entidad_activa",
        )
    if estado_ref == "AMBIGUA" and desamb_ref is not None:
        return InterpretacionIntencion(
            tipo=TipoIntencion.AMBIGUA,
            desambiguacion=desamb_ref,
            motivo=MotivoAmbiguedad.REFERENTE_CONTEXTUAL_FALTANTE,
            explicacion=desamb_ref.pregunta,
        )

    if resolver_app_fn is not None:
        desamb_dir = detectar_ambiguedad_directa(
            texto,
            snap,
            dispositivos_bt=dispositivos_bt,
            resolver_app_fn=resolver_app_fn,
            ahora=ahora,
            ttl_s=ttl_s,
        )
        if desamb_dir is not None:
            return InterpretacionIntencion(
                tipo=TipoIntencion.AMBIGUA,
                desambiguacion=desamb_dir,
                motivo=MotivoAmbiguedad(desamb_dir.motivo),
                explicacion=desamb_dir.pregunta,
            )

    return InterpretacionIntencion(tipo=TipoIntencion.CONVERSACIONAL)
