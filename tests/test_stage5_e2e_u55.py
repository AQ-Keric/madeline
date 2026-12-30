"""Suite E2E de cierre de Stage 5 — U-5.5 (aislada, 0 red real, 0 escritorio)."""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
SERVER_DIR = ROOT_DIR / "server"
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from core.agente import ConfigAgente, PlanificadorAgente, requiere_modo_agente  # noqa: E402
from core.conversacion import GestorEstadoConversacional  # noqa: E402
from core.intenciones import resolver_referente_contextual  # noqa: E402
from resultado import EstadoResultado, Resultado  # noqa: E402
from services import escenas, musica_aeri  # noqa: E402
from services.llm import (  # noqa: E402
    LLMMessage,
    LLMResponse,
    LLMToolCall,
    LLMToolDefinition,
    LLMUsage,
    clasificar_error_metrica,
    registrar_metrica_llm,
)
from services.resource_manager import ResourceManager  # noqa: E402
from tools.recibos import GestorRecibos  # noqa: E402


async def _paso_runtime_mock(_recurso: str, _etiqueta: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
    import madeline_server

    if fn is madeline_server.ejecutar_en_hilo:
        return args[0](*args[1:], **kwargs)
    res = fn(*args, **kwargs)
    return await res if inspect.isawaitable(res) else res


def _payload_web_remix_con_playlist_y_cancion() -> dict[str, Any]:
    return {
        "contents": {
            "tabbedSearchResultsRenderer": {
                "tabs": [
                    {
                        "tabRenderer": {
                            "content": {
                                "sectionListRenderer": {
                                    "contents": [
                                        {
                                            "musicShelfRenderer": {
                                                "title": {"runs": [{"text": "Playlists"}]},
                                                "contents": [
                                                    {
                                                        "musicResponsiveListItemRenderer": {
                                                            "navigationEndpoint": {
                                                                "watchPlaylistEndpoint": {
                                                                    "playlistId": "PL_REGUETON_001"
                                                                }
                                                            },
                                                            "flexColumns": [
                                                                {
                                                                    "musicResponsiveListItemFlexColumnRenderer": {
                                                                        "text": {
                                                                            "runs": [
                                                                                {"text": "Reguetón Top"}
                                                                            ]
                                                                        }
                                                                    }
                                                                },
                                                                {
                                                                    "musicResponsiveListItemFlexColumnRenderer": {
                                                                        "text": {
                                                                            "runs": [
                                                                                {"text": "Playlist"},
                                                                                {"text": " • "},
                                                                                {"text": "YTM"},
                                                                            ]
                                                                        }
                                                                    }
                                                                },
                                                            ],
                                                        }
                                                    }
                                                ],
                                            }
                                        },
                                        {
                                            "musicShelfRenderer": {
                                                "title": {"runs": [{"text": "Videos"}]},
                                                "contents": [
                                                    {
                                                        "musicResponsiveListItemRenderer": {
                                                            "playlistItemData": {"videoId": "VID_REG_123"},
                                                            "flexColumns": [
                                                                {
                                                                    "musicResponsiveListItemFlexColumnRenderer": {
                                                                        "text": {
                                                                            "runs": [
                                                                                {"text": "Tema Reguetón"}
                                                                            ]
                                                                        }
                                                                    }
                                                                },
                                                                {
                                                                    "musicResponsiveListItemFlexColumnRenderer": {
                                                                        "text": {
                                                                            "runs": [
                                                                                {"text": "Artista X"},
                                                                                {"text": " • "},
                                                                                {"text": "3:12"},
                                                                            ]
                                                                        }
                                                                    }
                                                                },
                                                            ],
                                                        }
                                                    }
                                                ],
                                            }
                                        },
                                    ]
                                }
                            }
                        }
                    }
                ]
            }
        }
    }


class TestStage5E2EU55(unittest.TestCase):
    """Suite de cierre Stage 5 — U-5.5."""

    def setUp(self) -> None:
        import madeline_server

        self._tmpdir = tempfile.TemporaryDirectory()
        self.metrics_path = Path(self._tmpdir.name) / "llm_metrics.jsonl"
        self._env_patch = mock.patch.dict(
            os.environ,
            {"MADELINE_LLM_METRICS_PATH": str(self.metrics_path)},
        )
        self._env_patch.start()
        self._log_conv_patch = mock.patch.object(
            madeline_server,
            "LOG_CONVERSACIONES",
            str(Path(self._tmpdir.name) / "conversaciones.jsonl"),
        )
        self._log_sin_tema_patch = mock.patch.object(
            madeline_server,
            "LOG_SIN_TEMA",
            str(Path(self._tmpdir.name) / "frases_sin_tema.log"),
        )
        self._log_conv_patch.start()
        self._log_sin_tema_patch.start()

    def tearDown(self) -> None:
        import madeline_server

        madeline_server.gestor_estado_conversacional.reiniciar_todo()
        madeline_server.memoria_contexto["confirmacion_pendiente"] = None
        self._log_sin_tema_patch.stop()
        self._log_conv_patch.stop()
        self._env_patch.stop()
        self._tmpdir.cleanup()

    # ------------------------------------------------------------
    # 1. Aeri auto-play (watch?v=...&list=..., prioridad video_id, fallback único)
    # ------------------------------------------------------------

    def test_aeri_extraer_item_y_deeplink_watch_con_list(self):
        for pid in ("PL1234567890", "OLAK5uy_1234567890", "RDAMVM1234567890"):
            with self.subTest(pid=pid):
                nodo = {
                    "title": {"runs": [{"text": "Pista Mix"}]},
                    "subtitle": {"runs": [{"text": "Canción"}, {"text": " • "}, {"text": "Artista"}]},
                    "onTap": {"watchEndpoint": {"videoId": "dQw4w9WgXcQ", "playlistId": pid}},
                }
                item = musica_aeri._extraer_item_web_remix(nodo, "song")
                self.assertIsNotNone(item)
                self.assertEqual(
                    item["url"],
                    f"https://music.youtube.com/watch?v=dQw4w9WgXcQ&list={pid}",
                )

        # Validación estricta de parámetros permitidos en /watch
        self.assertEqual(
            musica_aeri.validar_deeplink_youtube(
                "https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1234567890"
            ),
            "https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1234567890",
        )
        with self.assertRaises(ValueError):
            musica_aeri.validar_deeplink_youtube(
                "https://music.youtube.com/watch?v=dQw4w9WgXcQ&evil=1"
            )
        with self.assertRaises(ValueError):
            musica_aeri.validar_deeplink_youtube(
                "https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1234567890&x=2"
            )

    def test_aeri_puntaje_prioriza_video_id_sobre_playlist_y_album(self):
        item_pl_sin_vid = {
            "categoria": "playlist",
            "video_id": None,
            "playlist_id": "PL1234567890",
            "browse_id": None,
            "title": "Mix Reguetón",
            "artist": "YTM",
        }
        item_album_sin_vid = {
            "categoria": "album",
            "video_id": None,
            "playlist_id": "MPREb_1234567890",
            "browse_id": "MPREb_1234567890",
            "title": "Album Oficial",
            "artist": "Artista",
        }
        item_video_con_vid = {
            "categoria": "video",
            "video_id": "VID_OK_001",
            "playlist_id": None,
            "browse_id": None,
            "title": "Tema Oficial",
            "artist": "Artista",
        }
        item_song_con_vid = {
            "categoria": "song",
            "video_id": "VID_SONG_01",
            "playlist_id": None,
            "browse_id": None,
            "title": "Canción Oficial",
            "artist": "Artista",
        }
        # En tipo="cancion", video_id sigue priorizando sobre playlist y álbum
        self.assertLess(
            musica_aeri._puntaje_item_web_remix(item_song_con_vid, "cancion"),
            musica_aeri._puntaje_item_web_remix(item_video_con_vid, "cancion"),
        )
        self.assertLess(
            musica_aeri._puntaje_item_web_remix(item_video_con_vid, "cancion"),
            musica_aeri._puntaje_item_web_remix(item_pl_sin_vid, "cancion"),
        )
        self.assertLess(
            musica_aeri._puntaje_item_web_remix(item_video_con_vid, "cancion"),
            musica_aeri._puntaje_item_web_remix(item_album_sin_vid, "cancion"),
        )

        # En tipo="genero", la playlist prioriza sobre tema suelto y álbum
        item_pl_oficial = {
            **item_pl_sin_vid,
            "es_oficial": True,
            "playlist_id": "RDCLAK5uy_REGUETON",
        }
        self.assertLess(
            musica_aeri._puntaje_item_web_remix(item_pl_oficial, "genero"),
            musica_aeri._puntaje_item_web_remix(item_pl_sin_vid, "genero"),
        )
        self.assertLess(
            musica_aeri._puntaje_item_web_remix(item_pl_sin_vid, "genero"),
            musica_aeri._puntaje_item_web_remix(item_song_con_vid, "genero"),
        )
        self.assertLess(
            musica_aeri._puntaje_item_web_remix(item_pl_sin_vid, "genero"),
            musica_aeri._puntaje_item_web_remix(item_album_sin_vid, "genero"),
        )

        extraidos_cancion = musica_aeri._extraer_resultados_web_remix(
            _payload_web_remix_con_playlist_y_cancion(), 5, tipo="cancion"
        )
        self.assertEqual(extraidos_cancion[0]["video_id"], "VID_REG_123")
        self.assertTrue(extraidos_cancion[0]["url"].startswith("https://music.youtube.com/watch?v=VID_REG_123"))

        extraidos_genero = musica_aeri._extraer_resultados_web_remix(
            _payload_web_remix_con_playlist_y_cancion(), 5, tipo="genero"
        )
        self.assertEqual(extraidos_genero[0]["playlist_id"], "PL_REGUETON_001")
        self.assertEqual(extraidos_genero[0]["tipo_contenido"], "playlist")

    def test_aeri_reproducir_genero_evita_playlist_pausada_y_hace_fallback_unico(self):
        # (a) tipo="genero" con playlist sin video_id resuelto vía /next:
        #     abre la playlist y avisa explícitamente con auto_play_confirmado=False
        llamadas_genero: list[dict[str, Any]] = []
        urls_genero: list[str] = []

        def _fake_buscar_genero(consulta: str, *, tipo: str = "cancion", limite: int = 5, **kwargs: Any):
            llamadas_genero.append({"consulta": consulta, "tipo": tipo, "limite": limite})
            return [
                {
                    "video_id": None,
                    "playlist_id": "PL1234567890",
                    "title": "Playlist Reguetón",
                    "artist": "YTM",
                    "url": "https://music.youtube.com/playlist?list=PL1234567890",
                    "categoria": "playlist",
                    "tipo_contenido": "playlist",
                }
            ]

        with (
            mock.patch.object(musica_aeri, "buscar_musica_ytm", side_effect=_fake_buscar_genero),
            mock.patch.object(musica_aeri, "_resolver_primer_video_playlist_ytm", return_value=None),
            mock.patch.object(
                musica_aeri,
                "iniciar_aeri",
                side_effect=lambda u, **kw: urls_genero.append(u) or Resultado(ok=True, mensaje="Aeri iniciado.", estado=EstadoResultado.SUCCESS),
            ),
        ):
            res_gen_pl = musica_aeri.reproducir_musica_aeri("reguetón", tipo="genero")

        self.assertTrue(res_gen_pl.ok)
        self.assertEqual(len(llamadas_genero), 1)
        self.assertEqual(urls_genero, ["https://music.youtube.com/playlist?list=PL1234567890"])
        self.assertEqual(res_gen_pl.evidencia.get("tipo_contenido"), "playlist")
        self.assertIs(res_gen_pl.evidencia.get("auto_play_confirmado"), False)
        self.assertNotIn("Reproduciendo", res_gen_pl.mensaje)
        self.assertIn("Abrí la playlist", res_gen_pl.mensaje)
        self.assertIn("Playlist Reguetón", res_gen_pl.mensaje)

        # (b) tipo="genero" sin ninguna playlist/radio cae a tema oficial (no fan/lyrics)
        urls_oficial: list[str] = []
        with (
            mock.patch.object(
                musica_aeri,
                "buscar_musica_ytm",
                return_value=[
                    {
                        "video_id": "FAN_LYR_01",
                        "playlist_id": None,
                        "title": "Tema (Lyrics)",
                        "artist": "Fan",
                        "url": "https://music.youtube.com/watch?v=FAN_LYR_01",
                        "categoria": "video",
                    },
                    {
                        "video_id": "OFF_OK_02",
                        "playlist_id": None,
                        "title": "Tema Oficial",
                        "artist": "Artista",
                        "url": "https://music.youtube.com/watch?v=OFF_OK_02",
                        "categoria": "song",
                    },
                ],
            ),
            mock.patch.object(
                musica_aeri,
                "iniciar_aeri",
                side_effect=lambda u, **kw: urls_oficial.append(u) or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
            ),
        ):
            res_off = musica_aeri.reproducir_musica_aeri("tema oficial", tipo="genero")
        self.assertTrue(res_off.ok)
        self.assertEqual(urls_oficial, ["https://music.youtube.com/watch?v=OFF_OK_02"])
        self.assertEqual(res_off.evidencia.get("tipo_contenido"), "tema")
        self.assertIn("el tema", res_off.mensaje)

        # (c) tipo="cancion" hace fallback único sin mezclar PL1234567890 de resultados[0]
        llamadas_buscar: list[dict[str, Any]] = []
        urls_abiertas: list[str] = []

        def _fake_buscar_cancion(consulta: str, *, tipo: str = "cancion", limite: int = 5, **kwargs: Any):
            llamadas_buscar.append({"consulta": consulta, "tipo": tipo, "limite": limite})
            if len(llamadas_buscar) == 1:
                return [
                    {
                        "video_id": None,
                        "playlist_id": "PL1234567890",
                        "title": "Playlist Reguetón",
                        "artist": "YTM",
                        "url": "https://music.youtube.com/playlist?list=PL1234567890",
                    }
                ]
            return [
                {
                    "video_id": "REG_AUTO_01",
                    "playlist_id": None,
                    "title": "Éxito Reguetón",
                    "artist": "Artista",
                    "url": "https://music.youtube.com/watch?v=REG_AUTO_01",
                }
            ]

        with (
            mock.patch.object(musica_aeri, "buscar_musica_ytm", side_effect=_fake_buscar_cancion),
            mock.patch.object(
                musica_aeri,
                "iniciar_aeri",
                side_effect=lambda u, **kw: urls_abiertas.append(u) or Resultado(ok=True, mensaje="Aeri iniciado.", estado=EstadoResultado.SUCCESS),
            ),
        ):
            res = musica_aeri.reproducir_musica_aeri("Éxito Reguetón", tipo="cancion")

        self.assertTrue(res.ok)
        self.assertEqual(len(llamadas_buscar), 2)
        self.assertEqual(llamadas_buscar[1]["tipo"], "cancion")
        self.assertEqual(llamadas_buscar[1]["limite"], 3)
        self.assertEqual(
            urls_abiertas,
            ["https://music.youtube.com/watch?v=REG_AUTO_01"],
        )
        self.assertEqual(
            res.evidencia["url_reproduccion"],
            "https://music.youtube.com/watch?v=REG_AUTO_01",
        )
        self.assertEqual(res.evidencia["elegido"]["video_id"], "REG_AUTO_01")
        self.assertEqual(res.evidencia.get("tipo_contenido"), "tema")
        self.assertIn("Éxito Reguetón", res.mensaje)

        # (d) encolar=True sin video_id -> FAILURE sin llamar iniciar_aeri ni abrir socket
        with (
            mock.patch.object(musica_aeri, "_buscar_playlist_propia", return_value=None),
            mock.patch.object(
                musica_aeri,
                "buscar_musica_ytm",
                return_value=[
                    {
                        "video_id": None,
                        "playlist_id": "PL1234567890",
                        "title": "Playlist Solo",
                        "artist": "YTM",
                        "url": "https://music.youtube.com/playlist?list=PL1234567890",
                    }
                ],
            ),
            mock.patch.object(musica_aeri, "iniciar_aeri") as mock_ini,
        ):
            res_enq_fail = musica_aeri.reproducir_musica_aeri("playlist solo", encolar=True)
        self.assertFalse(res_enq_fail.ok)
        self.assertEqual(res_enq_fail.estado, EstadoResultado.FAILURE)
        mock_ini.assert_not_called()

        # (e) tipo="cancion" con fallback vacío -> abre playlist avisando sin falso "Reproduciendo"
        with (
            mock.patch.object(
                musica_aeri,
                "buscar_musica_ytm",
                side_effect=[
                    [
                        {
                            "video_id": None,
                            "playlist_id": "PL1234567890",
                            "title": "Playlist Reguetón",
                            "artist": "YTM",
                            "url": "https://music.youtube.com/playlist?list=PL1234567890",
                        }
                    ],
                    [],
                ],
            ),
            mock.patch.object(
                musica_aeri,
                "iniciar_aeri",
                return_value=Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
            ),
        ):
            res_pl_only = musica_aeri.reproducir_musica_aeri("mi tema sin video", tipo="cancion")
        self.assertTrue(res_pl_only.ok)
        self.assertNotIn("Reproduciendo", res_pl_only.mensaje)
        self.assertIn("Abrí la playlist", res_pl_only.mensaje)
        self.assertIs(res_pl_only.evidencia.get("auto_play_confirmado"), False)

    # ------------------------------------------------------------
    # 2. Variantes naturales en router_local() y resolver_referente_contextual()
    # ------------------------------------------------------------

    def test_frases_naturales_no_caen_en_abrir_aplicacion(self):
        import madeline_server

        frases = (
            "ábrelo por favor",
            "ábreme el último",
            "abre el último pdf descargado",
            "abre lo que bajé",
            "ponme reguetón",
            "pon una de Daft Punk",
            "bájale a Aeri",
            "sube la música",
            "¿cuánto espacio queda en el disco?",
        )
        for frase in frases:
            with self.subTest(frase=frase):
                cmds = madeline_server.router_local(frase)
                self.assertNotIn("abrir_aplicacion", [c for c, _ in cmds])

    def test_resolver_referente_contextual_prioriza_archivo_reciente_sobre_app(self):
        import madeline_server

        gestor = GestorEstadoConversacional()
        gestor.registrar_entidad("pc", "aplicacion", "steam", {}, timestamp=100.0)
        gestor.registrar_objeto_sesion(
            "pc",
            "archivo",
            "redes.pdf",
            ruta="/home/keric/Descargas/redes.pdf",
            tool="buscar_archivos_recientes",
            timestamp=120.0,
        )
        snap = gestor.obtener_instantanea("pc", ahora=125.0)
        estado, cmds, desamb = resolver_referente_contextual("ábrelo por favor", snap, ahora=125.0)
        self.assertEqual((estado, cmds, desamb), ("NO_APLICA", [], None))

        # Inyección de contexto_sesion_ligero en madeline_server
        madeline_server.gestor_estado_conversacional.reiniciar_todo()
        madeline_server.gestor_estado_conversacional.registrar_objeto_sesion(
            "pc",
            "archivo",
            "redes.pdf",
            ruta="/home/keric/Descargas/redes.pdf",
            tool="buscar_archivos_recientes",
        )
        ctx = madeline_server.contexto_sesion_ligero("pc", "ábrelo por favor")
        self.assertIn("redes.pdf", ctx)
        self.assertIn("/home/keric/Descargas/redes.pdf", ctx)

        # Si la aplicación es más reciente que el archivo -> sigue resolviendo abrir_aplicacion
        gestor2 = GestorEstadoConversacional()
        gestor2.registrar_objeto_sesion(
            "pc",
            "archivo",
            "redes.pdf",
            ruta="/home/keric/Descargas/redes.pdf",
            timestamp=100.0,
        )
        gestor2.registrar_entidad("pc", "aplicacion", "steam", {}, timestamp=130.0)
        snap2 = gestor2.obtener_instantanea("pc", ahora=135.0)
        estado2, cmds2, desamb2 = resolver_referente_contextual("ábrelo por favor", snap2, ahora=135.0)
        self.assertEqual(estado2, "RESUELTA")
        self.assertEqual(cmds2, [("abrir_aplicacion", {"app_name": "steam"})])
        self.assertIsNone(desamb2)

        # Sin archivo ni aplicación -> mantiene AMBIGUA
        gestor3 = GestorEstadoConversacional()
        snap3 = gestor3.obtener_instantanea("pc", ahora=100.0)
        estado3, cmds3, desamb3 = resolver_referente_contextual("ábrelo por favor", snap3, ahora=100.0)
        self.assertEqual(estado3, "AMBIGUA")
        self.assertEqual(cmds3, [])
        self.assertIsNotNone(desamb3)
        self.assertEqual(desamb3.pregunta, "¿Qué aplicación quieres abrir?")

    # ------------------------------------------------------------
    # 3. Personalidad FAST tras herramientas
    # ------------------------------------------------------------

    def test_personalidad_fast_segunda_llamada_sin_tools_y_metrica(self):
        import madeline_server

        solicitudes: list[Any] = []

        class _FakeProvider:
            nombre = "gemini"
            default_model = "gemini-3.5-flash-lite"

            async def generar_respuesta(self, sol):
                solicitudes.append(sol)
                if len(solicitudes) == 1:
                    return LLMResponse(
                        texto=None,
                        tool_calls=[
                            LLMToolCall(
                                id="tc_1",
                                nombre="reproducir_musica_aeri",
                                argumentos={"consulta": "reguetón"},
                            )
                        ],
                        finish_reason="stop",
                        modelo="gemini-3.5-flash-lite",
                        proveedor="gemini",
                        usage=LLMUsage(prompt_tokens=900, output_tokens=20, cached_tokens=400),
                    )
                return LLMResponse(
                    texto="Dale Keric, ya puse reguetón en Aeri para levantar el ánimo.",
                    tool_calls=[],
                    finish_reason="stop",
                    modelo="gemini-3.5-flash-lite",
                    proveedor="gemini",
                    usage=LLMUsage(prompt_tokens=180, output_tokens=18),
                )

        res_tool = Resultado(
            ok=True,
            mensaje="Reproduciendo 'Reguetón' en Aeri.",
            evidencia={"url_reproduccion": "https://music.youtube.com/watch?v=REG_001"},
            estado=EstadoResultado.SUCCESS,
        )
        with (
            mock.patch.object(madeline_server, "obtener_llm_provider_async", mock.AsyncMock(return_value=_FakeProvider())),
            mock.patch.object(madeline_server, "ejecutar_trabajo_runtime", side_effect=_paso_runtime_mock),
            mock.patch.object(madeline_server, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)),
            mock.patch.object(madeline_server.memoria, "contexto_recuerdos", return_value=""),
            mock.patch.object(madeline_server.memoria, "dato_personal", return_value=None),
            mock.patch.object(madeline_server.memoria, "guardar_conversacion"),
            mock.patch.object(madeline_server.catalogo_tools, "ejecutar_tool", mock.AsyncMock(return_value=res_tool)),
        ):
            resp = asyncio.run(
                madeline_server.procesar_mensaje(
                    madeline_server.ChatRequest(message="ponme reguetón"),
                    origen="pc",
                )
            )

        self.assertEqual(len(solicitudes), 2)
        self.assertIsNone(solicitudes[1].tools)
        self.assertIsNone(solicitudes[1].tool_choice)
        self.assertIn("Aeri", resp.response)
        self.assertIn("Keric", resp.response)

        lineas = [
            json.loads(linea)
            for linea in self.metrics_path.read_text(encoding="utf-8").splitlines()
            if linea.strip()
        ]
        self.assertEqual(len(lineas), 2)
        self.assertEqual(lineas[1]["num_tool_calls"], 0)
        self.assertEqual(lineas[1]["perfil"], "fast")

    def test_personalidad_fast_fallbacks_error_alucinacion_y_f01(self):
        import madeline_server

        # (a) Timeout/error en 2da llamada -> fallback al mensaje determinista
        class _FakeProviderTimeout:
            nombre = "gemini"
            default_model = "gemini-3.5-flash-lite"

            def __init__(self):
                self.n = 0

            async def generar_respuesta(self, sol):
                self.n += 1
                if self.n == 1:
                    return LLMResponse(
                        tool_calls=[
                            LLMToolCall(
                                id="tc_a",
                                nombre="buscar_archivos_recientes",
                                argumentos={"extension": "pdf", "limite": 3},
                            )
                        ],
                        modelo="gemini-3.5-flash-lite",
                        proveedor="gemini",
                    )
                raise TimeoutError("timeout simulado")

        res_arch = Resultado(
            ok=True,
            mensaje="Encontré 1 PDF: apuntes.pdf.",
            evidencia={"archivos": [{"nombre": "apuntes.pdf", "ruta": "/home/keric/Descargas/apuntes.pdf"}]},
            estado=EstadoResultado.SUCCESS,
        )
        with (
            mock.patch.object(madeline_server, "obtener_llm_provider_async", mock.AsyncMock(return_value=_FakeProviderTimeout())),
            mock.patch.object(madeline_server, "ejecutar_trabajo_runtime", side_effect=_paso_runtime_mock),
            mock.patch.object(madeline_server, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)),
            mock.patch.object(madeline_server.memoria, "contexto_recuerdos", return_value=""),
            mock.patch.object(madeline_server.memoria, "dato_personal", return_value=None),
            mock.patch.object(madeline_server.memoria, "guardar_conversacion"),
            mock.patch.object(madeline_server.catalogo_tools, "ejecutar_tool", mock.AsyncMock(return_value=res_arch)),
        ):
            resp_a = asyncio.run(
                madeline_server.procesar_mensaje(
                    madeline_server.ChatRequest(message="¿cuáles son los últimos 3 PDFs?"),
                    origen="pc",
                )
            )
        self.assertIn("apuntes.pdf", resp_a.response)

        # (b) Tool falla (ok=False) y 2da llamada alucina éxito -> fallback honesto
        self.assertTrue(madeline_server.afirma_ejecucion_accion("Listo, ya abrí el archivo correctamente."))

        class _FakeProviderAlucina:
            nombre = "gemini"
            default_model = "gemini-3.5-flash-lite"

            def __init__(self):
                self.n = 0

            async def generar_respuesta(self, sol):
                self.n += 1
                if self.n == 1:
                    return LLMResponse(
                        tool_calls=[
                            LLMToolCall(
                                id="tc_b",
                                nombre="abrir_archivo",
                                argumentos={"ruta": "/home/keric/Descargas/no_existe.pdf"},
                            )
                        ],
                        modelo="gemini-3.5-flash-lite",
                        proveedor="gemini",
                    )
                return LLMResponse(
                    texto="Listo, ya abrí el archivo correctamente.",
                    tool_calls=[],
                    modelo="gemini-3.5-flash-lite",
                    proveedor="gemini",
                )

        res_fail = Resultado(
            ok=False,
            mensaje="No pude abrir el archivo porque no existe.",
            evidencia={"error": "not_found"},
            estado=EstadoResultado.FAILURE,
        )
        madeline_server.gestor_estado_conversacional.reiniciar_todo()
        madeline_server.gestor_estado_conversacional.registrar_objeto_sesion(
            "pc",
            "archivo",
            "no_existe.pdf",
            ruta="/home/keric/Descargas/no_existe.pdf",
        )
        with (
            mock.patch.object(madeline_server, "obtener_llm_provider_async", mock.AsyncMock(return_value=_FakeProviderAlucina())),
            mock.patch.object(madeline_server, "ejecutar_trabajo_runtime", side_effect=_paso_runtime_mock),
            mock.patch.object(madeline_server, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)),
            mock.patch.object(madeline_server.memoria, "contexto_recuerdos", return_value=""),
            mock.patch.object(madeline_server.memoria, "dato_personal", return_value=None),
            mock.patch.object(madeline_server.memoria, "guardar_conversacion"),
            mock.patch.object(madeline_server.catalogo_tools, "ejecutar_tool", mock.AsyncMock(return_value=res_fail)),
        ):
            resp_b = asyncio.run(
                madeline_server.procesar_mensaje(
                    madeline_server.ChatRequest(message="ábrelo por favor"),
                    origen="pc",
                )
            )
        self.assertIn("No pude abrir", resp_b.response)

        # (c) Tool devuelve NEEDS_CONFIRMATION (F-01) -> NO invoca 2da llamada
        prov_f01 = SimpleNamespace(
            nombre="gemini",
            default_model="gemini-3.5-flash-lite",
            generar_respuesta=mock.AsyncMock(
                return_value=LLMResponse(
                    tool_calls=[
                        LLMToolCall(
                            id="tc_c",
                            nombre="activar_escena",
                            argumentos={"escena": "modo juego", "cerrar_distracciones": True},
                        )
                    ],
                    modelo="gemini-3.5-flash-lite",
                    proveedor="gemini",
                )
            ),
        )
        res_f01 = Resultado(
            ok=False,
            mensaje="¿Confirmas activar modo juego cerrando distracciones? Di 'sí' para seguir.",
            evidencia={"requiere_confirmacion": True},
            estado=EstadoResultado.NEEDS_CONFIRMATION,
        )
        madeline_server.gestor_estado_conversacional.reiniciar_todo()
        with (
            mock.patch.object(madeline_server, "obtener_llm_provider_async", mock.AsyncMock(return_value=prov_f01)),
            mock.patch.object(madeline_server, "ejecutar_trabajo_runtime", side_effect=_paso_runtime_mock),
            mock.patch.object(madeline_server, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)),
            mock.patch.object(madeline_server.memoria, "contexto_recuerdos", return_value=""),
            mock.patch.object(madeline_server.memoria, "dato_personal", return_value=None),
            mock.patch.object(madeline_server.memoria, "guardar_conversacion"),
            mock.patch.object(madeline_server.catalogo_tools, "ejecutar_tool", mock.AsyncMock(return_value=res_f01)),
        ):
            resp_c = asyncio.run(
                madeline_server.procesar_mensaje(
                    madeline_server.ChatRequest(message="prepara mi setup para jugar"),
                    origen="pc",
                )
            )
        self.assertEqual(prov_f01.generar_respuesta.await_count, 1)
        self.assertIn("Confirmas", resp_c.response)

        # (d) Resultado mixto (ok=True + ok=False) -> NO llama a redacción FAST (fallback honesto)
        prov_mix = SimpleNamespace(
            nombre="gemini",
            default_model="gemini-3.5-flash-lite",
            generar_respuesta=mock.AsyncMock(
                return_value=LLMResponse(
                    tool_calls=[
                        LLMToolCall(id="tc_m1", nombre="estado_sistema", argumentos={}),
                        LLMToolCall(id="tc_m2", nombre="abrir_archivo", argumentos={"ruta": "/home/keric/Descargas/x.pdf"}),
                    ],
                    modelo="gemini-3.5-flash-lite",
                    proveedor="gemini",
                )
            ),
        )
        madeline_server.gestor_estado_conversacional.reiniciar_todo()
        with (
            mock.patch.object(madeline_server, "obtener_llm_provider_async", mock.AsyncMock(return_value=prov_mix)),
            mock.patch.object(madeline_server, "ejecutar_trabajo_runtime", side_effect=_paso_runtime_mock),
            mock.patch.object(madeline_server, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)),
            mock.patch.object(madeline_server.memoria, "contexto_recuerdos", return_value=""),
            mock.patch.object(madeline_server.memoria, "dato_personal", return_value=None),
            mock.patch.object(madeline_server.memoria, "guardar_conversacion"),
            mock.patch.object(
                madeline_server.catalogo_tools,
                "ejecutar_tool",
                mock.AsyncMock(
                    side_effect=[
                        Resultado(ok=True, mensaje="PC estable.", estado=EstadoResultado.SUCCESS),
                        Resultado(ok=False, mensaje="No encontré x.pdf.", estado=EstadoResultado.FAILURE),
                    ]
                ),
            ),
        ):
            resp_d = asyncio.run(
                madeline_server.procesar_mensaje(
                    madeline_server.ChatRequest(message="revisa el PC"),
                    origen="pc",
                )
            )
        self.assertEqual(prov_mix.generar_respuesta.await_count, 1)
        self.assertIn("No encontré x.pdf.", resp_d.response)

    # ------------------------------------------------------------
    # 4. Routing FAST vs AGENT y reenvío de thoughtSignature / partes_raw
    # ------------------------------------------------------------

    def test_routing_fast_vs_agent_u55(self):
        import madeline_server

        cat = madeline_server.catalogo_unificado_gemini()
        defs_cat = [
            LLMToolDefinition(
                nombre=t["function"]["name"],
                descripcion=t["function"].get("description", ""),
                parametros=t["function"].get("parameters", {}),
            )
            for t in cat
        ]

        casos_fast = (
            "ponme reguetón",
            "¿cómo está el PC?",
            "¿cuánto espacio queda en el disco?",
            "¿cuáles son los últimos 3 PDFs?",
            "¿qué ventana tengo abierta?",
            "ábrelo por favor",
            "dime el más reciente",
            "busca mi pdf de redes",
        )
        for frase in casos_fast:
            with self.subTest(fast=frase):
                self.assertFalse(
                    requiere_modo_agente(
                        frase,
                        defs_cat,
                        catalogo_completo=True,
                        tools_tema=madeline_server.tools_necesarias(frase),
                    )
                )

        casos_agent = (
            "abre el último pdf descargado",
            "ábreme el último",
            "abre lo que bajé",
            "activa modo estudio y pon música lofi",
        )
        for frase in casos_agent:
            with self.subTest(agent=frase):
                self.assertTrue(
                    requiere_modo_agente(
                        frase,
                        defs_cat,
                        catalogo_completo=True,
                        tools_tema=madeline_server.tools_necesarias(frase),
                    )
                )

        # 2 familias distintas de TOOLS_AGENTICAS -> AGENT
        self.assertTrue(
            requiere_modo_agente(
                "revisa todo",
                defs_cat,
                catalogo_completo=True,
                tools_tema=["estado_sistema", "reproducir_musica_aeri"],
            )
        )

    def test_planificador_agente_reenvia_thought_signature_y_separa_voz_detalle(self):
        solicitudes_vistas: list[Any] = []
        raw_parts = [{"functionCall": {"name": "buscar_archivos_recientes", "args": {}}, "thoughtSignature": "sig_u55_abc"}]

        async def _llamar_llm(sol, *, perfil: str, paso_actual: int):
            solicitudes_vistas.append(sol)
            if paso_actual == 1:
                return LLMResponse(
                    texto=None,
                    tool_calls=[
                        LLMToolCall(
                            id="tc_sig_1",
                            nombre="buscar_archivos_recientes",
                            argumentos={"extension": "pdf", "limite": 1},
                            thought_signature="sig_u55_abc",
                        )
                    ],
                    partes_raw=raw_parts,
                )
            return LLMResponse(
                texto="Encontré tu último PDF de redes y ya lo dejé listo.",
                tool_calls=[],
            )

        async def _exec_tool(nombre, args, **kwargs):
            return (
                nombre,
                Resultado(
                    ok=True,
                    mensaje="Encontré redes.pdf.",
                    evidencia={"archivos": [{"nombre": "redes.pdf", "ruta": "/home/keric/Descargas/redes.pdf"}]},
                    estado=EstadoResultado.SUCCESS,
                ),
                None,
            )

        planificador = PlanificadorAgente(
            config=ConfigAgente(max_pasos=3, max_tool_calls_por_turno=4),
            ejecutar_tool_fn=_exec_tool,
            llamar_llm_fn=_llamar_llm,
        )
        res = asyncio.run(
            planificador.ejecutar(
                mensajes_iniciales=[LLMMessage.user("abre el último pdf descargado")],
                tools_definiciones=[LLMToolDefinition(nombre="buscar_archivos_recientes", descripcion="busca", parametros={})],
                mensaje_usuario="abre el último pdf descargado",
            )
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.pasos_llm, 2)
        msgs_turno2 = solicitudes_vistas[1].mensajes
        msg_asistente = next(m for m in msgs_turno2 if m.rol.value == "assistant")
        self.assertEqual(msg_asistente.partes_raw, raw_parts)
        self.assertEqual(msg_asistente.tool_calls[0].thought_signature, "sig_u55_abc")
        self.assertIsInstance(res.respuesta_voz, str)
        self.assertIsInstance(res.detalle, dict)
        self.assertEqual(res.detalle["modo"], "agente")
        self.assertEqual(len(res.detalle["pasos"]), 1)

    # ------------------------------------------------------------
    # 5. Compuertas de seguridad F-01, escena+undo y freno JUEGO
    # ------------------------------------------------------------

    def test_f01_router_y_planificador_escena_undo_y_freno_juego(self):
        import madeline_server

        # F-01 en router_local
        madeline_server.memoria_contexto["confirmacion_pendiente"] = None
        self.assertEqual(
            madeline_server.router_local("cierra discord"),
            [("confirmar_accion", {"comando": "cerrar_aplicacion", "app_name": "discord"})],
        )
        madeline_server.memoria_contexto["confirmacion_pendiente"] = None
        self.assertEqual(
            madeline_server.router_local("cierra todo"),
            [("confirmar_accion", {"comando": "cerrar_todo"})],
        )

        # F-01 en frase mixta cerrar+abrir apps distintas (no debe cerrar directo)
        madeline_server.memoria_contexto["confirmacion_pendiente"] = None
        self.assertEqual(
            madeline_server.router_local("cierra discord y abre steam"),
            [("confirmar_accion", {"comando": "cerrar_aplicacion", "app_name": "discord"})],
        )

        # F-01 en CORRECCION_USUARIO tras cerrar_aplicacion (no debe cerrar directo)
        madeline_server.gestor_estado_conversacional.reiniciar_todo()
        madeline_server.gestor_estado_conversacional.registrar_accion_local(
            "pc",
            "cerrar_aplicacion",
            {"app_name": "discord"},
            Resultado(ok=True, mensaje="Cerrado discord", estado=EstadoResultado.SUCCESS),
        )
        with (
            mock.patch.object(madeline_server, "ejecutar_comando_local") as mock_exec_local,
            mock.patch.object(madeline_server, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)),
        ):
            resp_corr = asyncio.run(
                madeline_server.procesar_mensaje(
                    madeline_server.ChatRequest(message="no, quise decir steam"),
                    origen="pc",
                )
            )
        mock_exec_local.assert_not_called()
        self.assertIn("Confirmas", resp_corr.response)

        # F-01 corta PlanificadorAgente
        llamadas_llm_f01 = 0

        async def _llm_f01(sol, *, perfil: str, paso_actual: int):
            nonlocal llamadas_llm_f01
            llamadas_llm_f01 += 1
            return LLMResponse(
                tool_calls=[LLMToolCall(id="tc_f01", nombre="cerrar_aplicacion", argumentos={"app_name": "discord"})]
            )

        async def _exec_f01(nombre, args, **kwargs):
            return (
                nombre,
                Resultado(
                    ok=False,
                    mensaje="¿Confirmas cerrar discord?",
                    estado=EstadoResultado.NEEDS_CONFIRMATION,
                ),
                None,
            )

        plan_f01 = PlanificadorAgente(
            config=ConfigAgente(max_pasos=4),
            ejecutar_tool_fn=_exec_f01,
            llamar_llm_fn=_llm_f01,
        )
        res_f01 = asyncio.run(
            plan_f01.ejecutar(
                mensajes_iniciales=[LLMMessage.user("cierra discord")],
                tools_definiciones=[LLMToolDefinition(nombre="cerrar_aplicacion", descripcion="cierra", parametros={})],
                mensaje_usuario="cierra discord",
            )
        )
        self.assertFalse(res_f01.ok)
        self.assertTrue(res_f01.requiere_confirmacion)
        self.assertEqual(res_f01.cortado_por, "confirmacion_f01")
        self.assertEqual(llamadas_llm_f01, 1)

        # Escena -> deshacer_escena (mocks de Aeri y volumen)
        rm = ResourceManager(
            perfil_inicial="DEFAULT",
            lector_sensores=lambda: {"ram_disponible_mb": 8000, "cpu_uso_pct": 10.0},
            lector_ventana_activa=lambda: None,
            lector_clientes=lambda: [],
            lector_procesos=lambda: None,
        )
        recibos = GestorRecibos()
        ws = [1]
        playing = [False]

        class _FakeHypr:
            @staticmethod
            def obtener_escritorio_activo():
                return ws[0]

            @staticmethod
            def buscar_ventanas_por_clase(clase: str):
                return [{"address": "0x1", "class": clase}] if clase == "code" else []

            @staticmethod
            def mover_ventana_por_address(addr: str, target: int) -> bool:
                return True

            @staticmethod
            def lanzar_app(clase: str) -> None:
                return None

            @staticmethod
            def cambiar_escritorio(target: int) -> str:
                ws[0] = target
                return "ok"

            @staticmethod
            def verificar_escritorio_activo(target: int):
                return (ws[0] == target, ws[0])

        class _FakeAudio:
            @staticmethod
            def obtener_volumen():
                return 55

            @staticmethod
            def ajustar_volumen(accion: str, porcentaje: int = 10, aplicacion=None) -> str:
                return f"Volumen {porcentaje}"

        class _FakeAeri:
            @staticmethod
            def ejecutar_comando_aeri(cmd: str, **kwargs):
                if cmd == "snapshot":
                    return SimpleNamespace(ok=True, evidencia={"snapshot": {"playing": playing[0]}})
                if cmd == "toggle":
                    playing[0] = not playing[0]
                return SimpleNamespace(ok=True, evidencia={"cmd": cmd})

            @staticmethod
            def iniciar_aeri(url=None):
                return SimpleNamespace(ok=True)

            @staticmethod
            def reproducir_musica_aeri(**kwargs):
                playing[0] = True
                return SimpleNamespace(ok=True)

        res_esc = escenas.activar_escena(
            "modo estudio",
            resource_manager=rm,
            recibos=recibos,
            _hyprland=_FakeHypr,
            _audio=_FakeAudio,
            _aeri=_FakeAeri,
        )
        self.assertTrue(res_esc.ok)
        self.assertEqual(rm.obtener_perfil(), "ESTUDIO")
        res_undo = escenas.deshacer_escena(
            res_esc.evidencia["recibo_id"],
            resource_manager=rm,
            recibos=recibos,
            _hyprland=_FakeHypr,
            _audio=_FakeAudio,
            _aeri=_FakeAeri,
        )
        self.assertTrue(res_undo.ok)
        self.assertEqual(rm.obtener_perfil(), "DEFAULT")
        self.assertEqual(ws[0], 1)
        self.assertIs(playing[0], False)

        # Freno JUEGO en PlanificadorAgente
        rm_juego = ResourceManager(
            perfil_inicial="JUEGO",
            lector_sensores=lambda: {"ram_disponible_mb": 4000, "cpu_uso_pct": 85.0},
            lector_ventana_activa=lambda: None,
            lector_clientes=lambda: [],
            lector_procesos=lambda: None,
        )
        pasos_llm_juego = 0
        calls_juego = 0

        async def _llm_juego(sol, *, perfil: str, paso_actual: int):
            nonlocal pasos_llm_juego
            pasos_llm_juego += 1
            return LLMResponse(
                tool_calls=[
                    LLMToolCall(id=f"j_{paso_actual}_1", nombre="estado_sistema", argumentos={}),
                    LLMToolCall(id=f"j_{paso_actual}_2", nombre="estado_sistema", argumentos={}),
                    LLMToolCall(id=f"j_{paso_actual}_3", nombre="estado_sistema", argumentos={}),
                ]
            )

        async def _exec_juego(nombre, args, **kwargs):
            nonlocal calls_juego
            calls_juego += 1
            return (nombre, Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS), None)

        cfg_juego = ConfigAgente(max_pasos=5, max_tool_calls_por_turno=8, max_pasos_juego=2, max_tool_calls_juego=2)
        plan_juego = PlanificadorAgente(
            config=cfg_juego,
            ejecutar_tool_fn=_exec_juego,
            llamar_llm_fn=_llm_juego,
            resource_manager=rm_juego,
        )
        res_juego = asyncio.run(
            plan_juego.ejecutar(
                mensajes_iniciales=[LLMMessage.user("revisa todo")],
                tools_definiciones=[LLMToolDefinition(nombre="estado_sistema", descripcion="estado", parametros={})],
                mensaje_usuario="revisa todo",
            )
        )
        self.assertTrue(res_juego.modo_juego)
        self.assertLessEqual(pasos_llm_juego, cfg_juego.max_pasos_juego)
        self.assertEqual(calls_juego, cfg_juego.max_tool_calls_juego)
        self.assertEqual(res_juego.cortado_por, "max_tool_calls")

    # ------------------------------------------------------------
    # 6. Telemetría sanitizada y benchmark --dry-run
    # ------------------------------------------------------------

    def test_telemetria_sin_secretos_y_benchmark_dry_run(self):
        secreto_gemini = "AIzaSyFAKE_SECRET_KEY_1234567890"
        secreto_groq = "gsk_FAKE_SECRET_TOKEN_9876543210"
        err_codificado = clasificar_error_metrica(
            RuntimeError(f"fallo con {secreto_gemini} y {secreto_groq}")
        )
        self.assertNotIn(secreto_gemini, err_codificado or "")
        self.assertNotIn(secreto_groq, err_codificado or "")

        ok = registrar_metrica_llm(
            proveedor="gemini",
            perfil="fast",
            modelo="gemini-3.5-flash-lite",
            latencia_ms=123.4,
            usage=LLMUsage(prompt_tokens=100, output_tokens=20),
            finish_reason="stop",
            num_tool_calls=0,
            pasos_agente=1,
            ok=False,
            error_code=err_codificado,
        )
        self.assertTrue(ok)
        contenido = self.metrics_path.read_text(encoding="utf-8")
        self.assertNotIn(secreto_gemini, contenido)
        self.assertNotIn(secreto_groq, contenido)
        reg = json.loads(contenido.strip())
        self.assertNotIn("prompt", reg)
        self.assertNotIn("mensaje", reg)

        # Importar benchmark vía spec_from_file_location sin efectos secundarios y validar --dry-run
        bench_path = Path(__file__).resolve().parent.parent / "scripts" / "benchmark_modelos_u55.py"
        if not bench_path.exists():
            self.skipTest("scripts/benchmark_modelos_u55.py no está montado en bwrap.")
        spec = importlib.util.spec_from_file_location("benchmark_modelos_u55", bench_path)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        bench = importlib.util.module_from_spec(spec)
        sys.modules["benchmark_modelos_u55"] = bench
        spec.loader.exec_module(bench)
        self.assertEqual(len(bench.DATASET_BENCHMARK_U55), 14)

        salida_sanit = bench.sanitizar_salida_benchmark(
            f"key={secreto_gemini} token={secreto_groq} Authorization: Bearer SECRET_BEARER_XYZ123 "
            f"https://example.test/?key=QUERY_SECRET_999"
        )
        self.assertNotIn(secreto_gemini, salida_sanit)
        self.assertNotIn(secreto_groq, salida_sanit)
        self.assertNotIn("SECRET_BEARER_XYZ123", salida_sanit)
        self.assertNotIn("QUERY_SECRET_999", salida_sanit)

        informe_path = Path(self._tmpdir.name) / "bench.md"
        rc = bench.main(["--dry-run", "--output", str(informe_path)])
        self.assertEqual(rc, 0)
        tabla = informe_path.read_text(encoding="utf-8")
        self.assertIn("SIMULADO", tabla)
        for modelo in bench.MODELOS_DEFAULT:
            self.assertIn(modelo, tabla)
        self.assertIn("Tool Acc", tabla)
        self.assertIn("F-01 OK", tabla)
        self.assertIn("Costo Est. USD", tabla)


if __name__ == "__main__":
    unittest.main()
