"""Recibos reversibles en memoria para deshacer acciones locales de forma segura."""

from __future__ import annotations

from dataclasses import dataclass, replace
import secrets
import threading
import time
from typing import Callable, Optional

try:
    from resultado import EstadoResultado, Resultado
except ModuleNotFoundError as error:
    if error.name != "resultado":
        raise
    from server.resultado import EstadoResultado, Resultado

MAX_RECIBOS_DEFAULT: int = 64
TTL_RECIBO_DEFAULT_S: float = 1800.0


@dataclass(frozen=True)
class ReciboReversible:
    """Registro inmutable de una operación reversible (p. ej. mover un archivo)."""

    recibo_id: str
    accion: str
    origen: str
    destino: str
    timestamp: float
    ttl_s: float = TTL_RECIBO_DEFAULT_S
    consumido: bool = False
    st_dev: Optional[int] = None
    st_ino: Optional[int] = None
    tamano_bytes: Optional[int] = None


class GestorRecibos:
    """Almacén thread-safe con expiración TTL y protección TOCTOU en reversión."""

    def __init__(
        self,
        *,
        max_recibos: int = MAX_RECIBOS_DEFAULT,
        ttl_default_s: float = TTL_RECIBO_DEFAULT_S,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_recibos = int(max_recibos)
        self._ttl_default_s = float(ttl_default_s)
        self._reloj = reloj
        self._lock = threading.Lock()
        self._recibos: dict[str, ReciboReversible] = {}
        self._en_reversion: set[str] = set()

    def _purgar_expirados(self, ahora: float) -> None:
        """Elimina recibos expirados que no estén en reversión activa. Requiere lock."""
        expirados = [
            rid
            for rid, rec in self._recibos.items()
            if rid not in self._en_reversion and (ahora - rec.timestamp) > rec.ttl_s
        ]
        for rid in expirados:
            self._recibos.pop(rid, None)

    def registrar(
        self,
        accion: str,
        origen: str,
        destino: str,
        *,
        ttl_s: Optional[float] = None,
        st_dev: Optional[int] = None,
        st_ino: Optional[int] = None,
        tamano_bytes: Optional[int] = None,
    ) -> ReciboReversible:
        """Registra un nuevo recibo reversible y evicta el más antiguo si se supera la cota."""
        ttl = self._ttl_default_s if ttl_s is None else float(ttl_s)
        with self._lock:
            ahora = self._reloj()
            self._purgar_expirados(ahora)
            if len(self._recibos) >= self._max_recibos:
                candidatos = [rid for rid in self._recibos if rid not in self._en_reversion]
                if candidatos:
                    mas_antiguo = min(candidatos, key=lambda rid: self._recibos[rid].timestamp)
                    self._recibos.pop(mas_antiguo, None)
            recibo_id = f"rec_{secrets.token_hex(6)}"
            recibo = ReciboReversible(
                recibo_id=recibo_id,
                accion=str(accion),
                origen=str(origen),
                destino=str(destino),
                timestamp=ahora,
                ttl_s=ttl,
                consumido=False,
                st_dev=st_dev,
                st_ino=st_ino,
                tamano_bytes=tamano_bytes,
            )
            self._recibos[recibo_id] = recibo
            return recibo

    def obtener(
        self,
        recibo_id: Optional[str] = None,
        prefijo_accion: Optional[str] = None,
    ) -> Optional[ReciboReversible]:
        """Devuelve el recibo indicado o el último vigente no consumido."""
        with self._lock:
            ahora = self._reloj()
            self._purgar_expirados(ahora)
            if recibo_id is not None:
                rec = self._recibos.get(recibo_id)
                if rec is None or (ahora - rec.timestamp) > rec.ttl_s:
                    return None
                if prefijo_accion is not None and not rec.accion.startswith(prefijo_accion):
                    return None
                return rec
            vigentes = [
                (idx, rec)
                for idx, rec in enumerate(self._recibos.values())
                if not rec.consumido
                and rec.recibo_id not in self._en_reversion
                and (ahora - rec.timestamp) <= rec.ttl_s
                and (prefijo_accion is None or rec.accion.startswith(prefijo_accion))
            ]
            if not vigentes:
                return None
            return max(vigentes, key=lambda par: (par[1].timestamp, par[0]))[1]

    def consumir_y_revertir(
        self,
        recibo_id: Optional[str],
        fn_revertir: Callable[[ReciboReversible], Resultado],
    ) -> Resultado:
        """Ejecuta fn_revertir de forma exclusiva contra doble ejecución concurrente."""
        with self._lock:
            ahora = self._reloj()
            self._purgar_expirados(ahora)
            if recibo_id is None:
                vigentes = [
                    (idx, rec)
                    for idx, rec in enumerate(self._recibos.values())
                    if not rec.consumido
                    and rec.recibo_id not in self._en_reversion
                    and (ahora - rec.timestamp) <= rec.ttl_s
                ]
                recibo = max(vigentes, key=lambda par: (par[1].timestamp, par[0]))[1] if vigentes else None
                if recibo is None:
                    return Resultado(
                        ok=False,
                        mensaje="No hay ningún movimiento de archivo reciente para deshacer.",
                        evidencia={"tipo_error": "recibo_no_encontrado"},
                        estado=EstadoResultado.FAILURE,
                    )
            else:
                recibo = self._recibos.get(recibo_id)
                if recibo is None:
                    return Resultado(
                        ok=False,
                        mensaje=f"No encontré el recibo '{recibo_id}' o ya expiró.",
                        evidencia={"recibo_id": recibo_id, "tipo_error": "recibo_no_encontrado"},
                        estado=EstadoResultado.FAILURE,
                    )
                if (ahora - recibo.timestamp) > recibo.ttl_s:
                    self._recibos.pop(recibo_id, None)
                    return Resultado(
                        ok=False,
                        mensaje=f"El recibo '{recibo_id}' ya expiró y no se puede deshacer.",
                        evidencia={"recibo_id": recibo_id, "tipo_error": "recibo_expirado"},
                        estado=EstadoResultado.FAILURE,
                    )
                if recibo.consumido:
                    return Resultado(
                        ok=False,
                        mensaje=f"El recibo '{recibo_id}' ya fue revertido anteriormente.",
                        evidencia={"recibo_id": recibo_id, "tipo_error": "recibo_consumido"},
                        estado=EstadoResultado.FAILURE,
                    )
                if recibo.recibo_id in self._en_reversion:
                    return Resultado(
                        ok=False,
                        mensaje=f"El recibo '{recibo_id}' ya se está revirtiendo en este momento.",
                        evidencia={"recibo_id": recibo_id, "tipo_error": "recibo_en_reversion"},
                        estado=EstadoResultado.FAILURE,
                    )

            rid = recibo.recibo_id
            self._en_reversion.add(rid)

        res: Optional[Resultado] = None
        try:
            res = fn_revertir(recibo)
            return res
        finally:
            with self._lock:
                self._en_reversion.discard(rid)
                if res is not None and res.ok and rid in self._recibos:
                    self._recibos[rid] = replace(self._recibos[rid], consumido=True)

    def limpiar(self) -> None:
        """Elimina todos los recibos y marcas de reversión en curso."""
        with self._lock:
            self._recibos.clear()
            self._en_reversion.clear()


gestor_recibos = GestorRecibos()
