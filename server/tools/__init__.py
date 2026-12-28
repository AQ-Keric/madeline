"""Subsistema formal de herramientas, permisos F-01 y recibos reversibles (U-5.2)."""

try:
    from tools.catalogo import (
        CatalogoTools,
        EspecificacionTool,
        NivelPermiso,
        podar_evidencia,
    )
    from tools.permisos_f01 import (
        GestorConfirmacionesF01,
        MAX_CONFIRMACIONES_F01_ACTIVAS,
        TTL_CONFIRMACION_F01_S,
        args_canonicos,
        gestor_f01_http,
        mensaje_confirmacion_http,
        mensaje_confirmacion_voz,
        solicitar_confirmacion_conversacional,
    )
    from tools.recibos import (
        GestorRecibos,
        ReciboReversible,
        gestor_recibos,
    )
except ModuleNotFoundError as error:
    if error.name != "tools":
        raise
    from server.tools.catalogo import (
        CatalogoTools,
        EspecificacionTool,
        NivelPermiso,
        podar_evidencia,
    )
    from server.tools.permisos_f01 import (
        GestorConfirmacionesF01,
        MAX_CONFIRMACIONES_F01_ACTIVAS,
        TTL_CONFIRMACION_F01_S,
        args_canonicos,
        gestor_f01_http,
        mensaje_confirmacion_http,
        mensaje_confirmacion_voz,
        solicitar_confirmacion_conversacional,
    )
    from server.tools.recibos import (
        GestorRecibos,
        ReciboReversible,
        gestor_recibos,
    )

__all__ = [
    "CatalogoTools",
    "EspecificacionTool",
    "NivelPermiso",
    "podar_evidencia",
    "GestorConfirmacionesF01",
    "MAX_CONFIRMACIONES_F01_ACTIVAS",
    "TTL_CONFIRMACION_F01_S",
    "args_canonicos",
    "gestor_f01_http",
    "mensaje_confirmacion_http",
    "mensaje_confirmacion_voz",
    "solicitar_confirmacion_conversacional",
    "GestorRecibos",
    "ReciboReversible",
    "gestor_recibos",
]
