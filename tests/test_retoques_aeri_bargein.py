"""Suite aislada de pruebas para los retoques UX: intención musical de Aeri y barge-in de voz.

Compatible con bwrap (tests/ejecutar_aisladas.sh): sin red real, sin subprocesos
reales, sin tocar el escritorio ni leer/ejecutar archivos .sh.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any, Optional
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(TESTS_DIR)
SERVER_DIR = os.path.join(ROOT_DIR, "server")
SCRIPTS_DIR = os.path.join(ROOT_DIR, "scripts")
for _p in (TESTS_DIR, SERVER_DIR, SCRIPTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import aislamiento_escritorio  # noqa: F401,E402

from fastapi.testclient import TestClient  # noqa: E402
import madeline_escucha as escucha  # noqa: E402
import madeline_server as ms  # noqa: E402
from core.models import ChatResponse, ComandoTexto  # noqa: E402
from routers import audio as router_audio  # noqa: E402
from resultado import EstadoResultado, Resultado  # noqa: E402
from services import musica_aeri, tts  # noqa: E402
from services.stt import STTProvider, STTTimeoutError  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers y mocks deterministas
# ---------------------------------------------------------------------------


def _item_cancion(video_id: str, titulo: str, artista: str, *, duracion: str = "3:20") -> dict[str, Any]:
    return {
        "musicResponsiveListItemRenderer": {
            "playlistItemData": {"videoId": video_id},
            "flexColumns": [
                {
                    "musicResponsiveListItemFlexColumnRenderer": {
                        "text": {"runs": [{"text": titulo}]}
                    }
                },
                {
                    "musicResponsiveListItemFlexColumnRenderer": {
                        "text": {
                            "runs": [
                                {"text": artista},
                                {"text": " • "},
                                {"text": duracion},
                            ]
                        }
                    }
                },
            ],
        }
    }


def _item_playlist(
    playlist_id: str,
    titulo: str,
    subtitulo: str = "Playlist • YouTube Music",
    *,
    usar_browse: bool = False,
) -> dict[str, Any]:
    nav_ep: dict[str, Any] = (
        {"browseEndpoint": {"browseId": playlist_id}}
        if usar_browse
        else {"watchPlaylistEndpoint": {"playlistId": playlist_id}}
    )
    return {
        "musicResponsiveListItemRenderer": {
            "navigationEndpoint": nav_ep,
            "flexColumns": [
                {
                    "musicResponsiveListItemFlexColumnRenderer": {
                        "text": {"runs": [{"text": titulo}]}
                    }
                },
                {
                    "musicResponsiveListItemFlexColumnRenderer": {
                        "text": {"runs": [{"text": subtitulo}]}
                    }
                },
            ],
        }
    }


def _payload_search_web_remix(estantes: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "contents": {
            "tabbedSearchResultsRenderer": {
                "tabs": [
                    {
                        "tabRenderer": {
                            "content": {
                                "sectionListRenderer": {
                                    "contents": estantes,
                                }
                            }
                        }
                    }
                ]
            }
        }
    }


def _shelf(titulo: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "musicShelfRenderer": {
            "title": {"runs": [{"text": titulo}]},
            "contents": items,
        }
    }


def _card_artista_con_radio(nombre_artista: str, browse_uc: str, radio_pid: str) -> dict[str, Any]:
    return {
        "musicCardShelfRenderer": {
            "header": {
                "musicCardShelfHeaderBasicRenderer": {
                    "title": {"runs": [{"text": "Resultado principal"}]}
                }
            },
            "title": {"runs": [{"text": nombre_artista}]},
            "subtitle": {"runs": [{"text": "Artista"}]},
            "navigationEndpoint": {"browseEndpoint": {"browseId": browse_uc}},
            "buttons": [
                {
                    "buttonRenderer": {
                        "text": {"runs": [{"text": "Radio"}]},
                        "navigationEndpoint": {
                            "watchPlaylistEndpoint": {"playlistId": radio_pid}
                        },
                    }
                }
            ],
        }
    }


def _payload_next_con_video(video_id: str) -> dict[str, Any]:
    return {
        "contents": {
            "singleColumnMusicWatchNextResultsRenderer": {
                "tabbedRenderer": {
                    "watchNextTabbedResultsRenderer": {
                        "tabs": [
                            {
                                "tabRenderer": {
                                    "content": {
                                        "musicQueueRenderer": {
                                            "content": {
                                                "playlistPanelRenderer": {
                                                    "contents": [
                                                        {
                                                            "playlistPanelVideoRenderer": {
                                                                "videoId": video_id
                                                            }
                                                        }
                                                    ]
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        ]
                    }
                }
            }
        }
    }


class _FakeHTTPResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeYTMClientFactory:
    """Fábrica httpx.Client falsa que atiende /search y /next sin red real."""

    def __init__(self, handler) -> None:
        self._handler = handler
        self.llamadas: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, *args: Any, **kwargs: Any) -> "_FakeYTMClientFactory":
        return self

    def __enter__(self) -> "_FakeYTMClientFactory":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False

    def post(self, url: str, headers: Optional[dict[str, str]] = None, json: Optional[dict[str, Any]] = None):
        payload_in = dict(json or {})
        self.llamadas.append((url, payload_in))
        resp = self._handler(url, payload_in)
        if isinstance(resp, _FakeHTTPResponse):
            return resp
        return _FakeHTTPResponse(resp)


class _MockPopen:
    """Simulador determinista de subprocess.Popen para pruebas de barge-in TTS."""

    def __init__(self, pid: int = 5000, alive: bool = True, morir_en_terminate: bool = True) -> None:
        self.pid = pid
        self._alive = alive
        self.morir_en_terminate = morir_en_terminate
        self.morir_en_kill = True
        self.terminate_called = 0
        self.kill_called = 0
        self.returncode: Optional[int] = None if alive else 0

    def poll(self) -> Optional[int]:
        if self._alive:
            return None
        return self.returncode if self.returncode is not None else 0

    def terminate(self) -> None:
        self.terminate_called += 1
        if self.morir_en_terminate:
            self._alive = False
            self.returncode = -15

    def kill(self) -> None:
        self.kill_called += 1
        if self.morir_en_kill:
            self._alive = False
            self.returncode = -9


class _FakeAsyncSubprocess:
    """Simulador de asyncio.subprocess.Process con wait() y escalamiento configurable."""

    def __init__(
        self,
        iniciado: asyncio.Event,
        liberar: asyncio.Event,
        *,
        morir_en_terminate: bool = False,
        morir_en_kill: bool = True,
    ) -> None:
        self._iniciado = iniciado
        self._liberar = liberar
        self._salido = asyncio.Event()
        self.morir_en_terminate = morir_en_terminate
        self.morir_en_kill = morir_en_kill
        self.returncode: Optional[int] = None
        self.terminate_called = 0
        self.kill_called = 0
        self.wait_called = 0

    async def communicate(self, input: Optional[bytes] = None) -> tuple[bytes, bytes]:
        self._iniciado.set()
        await self._liberar.wait()
        self.returncode = 0
        self._salido.set()
        return b"", b""

    def terminate(self) -> None:
        self.terminate_called += 1
        if self.morir_en_terminate:
            self.returncode = -15
            self._salido.set()

    def kill(self) -> None:
        self.kill_called += 1
        if self.morir_en_kill:
            self.returncode = -9
            self._salido.set()

    async def wait(self) -> int:
        self.wait_called += 1
        await self._salido.wait()
        return self.returncode if self.returncode is not None else 0


class _FakeStreamResponse:
    """Respuesta streaming falsa que emite chunks grandes para probar el tope de lectura."""

    def __init__(self, chunks: list[bytes], status_code: int = 200) -> None:
        self._chunks = chunks
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}

    def __enter__(self) -> "_FakeStreamResponse":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False

    def iter_bytes(self):
        for chunk in self._chunks:
            yield chunk


class _FakeStreamClientFactory:
    """Fábrica httpx.Client falsa con .stream() que registra follow_redirects y bytes leídos."""

    def __init__(self, chunks_por_url: dict[str, list[bytes]]) -> None:
        self._chunks_por_url = chunks_por_url
        self.follow_redirects_vistos: list[Any] = []
        self.urls_stream: list[str] = []
        self.metodo_stream_usado: list[str] = []

    def __call__(self, *args: Any, **kwargs: Any) -> "_FakeStreamClientFactory":
        self.follow_redirects_vistos.append(kwargs.get("follow_redirects"))
        return self

    def __enter__(self) -> "_FakeStreamClientFactory":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False

    def stream(self, method: str, url: str, headers: Optional[dict[str, str]] = None, json: Optional[dict[str, Any]] = None):
        self.metodo_stream_usado.append(method)
        self.urls_stream.append(url)
        chunks = self._chunks_por_url.get(url, [b"{}"])
        return _FakeStreamResponse(chunks, status_code=200)


class _FailingSTTProvider(STTProvider):
    """Proveedor STT falso que siempre lanza el error indicado."""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    @property
    def nombre(self) -> str:
        return "failing_stt"

    async def transcribir(
        self,
        audio_bytes: bytes,
        filename: str,
        language: str = "es",
        prompt: Optional[str] = None,
        model: Optional[str] = None,
    ) -> str:
        raise self._exc


# ---------------------------------------------------------------------------
# 1. Intención musical natural de Aeri y enrutamiento
# ---------------------------------------------------------------------------


class TestAeriIntencionMusical(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._patch_env = mock.patch.dict(
            os.environ,
            {
                "MADELINE_HISTORIAL_MUSICA_PATH": str(Path(self._tmpdir.name) / "historial_musica.json"),
                "MADELINE_CACHE_LASTFM_PATH": str(Path(self._tmpdir.name) / "cache_lastfm.json"),
            },
        )
        self._patch_env.start()
        self._patch_log = mock.patch.object(
            ms,
            "LOG_SIN_TEMA",
            str(Path(self._tmpdir.name) / "frases_sin_tema.log"),
        )
        self._patch_log.start()

    def tearDown(self) -> None:
        self._patch_log.stop()
        self._patch_env.stop()
        self._tmpdir.cleanup()

    def test_normalizar_intencion_cancion_vs_artista_vs_genero_mood(self) -> None:
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("Adán y Eva de Paulo Londra", "cancion"),
            ("Adán y Eva de Paulo Londra", "cancion"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("Bohemian Rhapsody", "cancion"),
            ("Bohemian Rhapsody", "cancion"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("canciones de Paulo Londra", "cancion"),
            ("Paulo Londra", "artista"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("algo de Linkin Park", "cancion"),
            ("Linkin Park", "artista"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("música de Daft Punk", "cancion"),
            ("Daft Punk", "artista"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("rock", "cancion"),
            ("rock", "genero"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("música rock clásico", "cancion"),
            ("música rock clásico", "genero"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("música chill", "cancion"),
            ("música chill", "animo"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("música para estudiar", "cancion"),
            ("música para estudiar", "animo"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("lofi", "cancion"),
            ("lofi", "animo"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("algo de rock", "cancion"),
            ("rock", "genero"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("canciones de jazz", "cancion"),
            ("jazz", "genero"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("algo de lofi", "cancion"),
            ("lofi", "animo"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("Focus de Ariana Grande", "cancion"),
            ("Focus de Ariana Grande", "cancion"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("Chill Pill", "cancion"),
            ("Chill Pill", "cancion"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("A Perfect Circle", "artista"),
            ("A Perfect Circle", "artista"),
        )
        self.assertEqual(
            musica_aeri._normalizar_intencion_musica("", "cancion"),
            ("", "cancion"),
        )

    def test_cancion_puntual_abre_watch_y_explicita_tema(self) -> None:
        casos = (
            ("Adán y Eva de Paulo Londra", "VID_ADAN_EVA", "Adán y Eva", "Paulo Londra"),
            ("Bohemian Rhapsody", "VID_BOHEM_01", "Bohemian Rhapsody", "Queen"),
        )
        for consulta, vid, titulo, artista in casos:
            with self.subTest(consulta=consulta):
                urls_abiertas: list[str] = []
                payload = _payload_search_web_remix([
                    _shelf("Playlists", [_item_playlist("RDCLAK5uy_OTRA_PLAYLIST", f"Mix {artista}")]),
                    _shelf(
                        "Canciones",
                        [
                            _item_cancion(f"{vid}_FAN", f"{titulo} (Lyrics)", "Canal Fan"),
                            _item_cancion(vid, titulo, artista),
                        ],
                    ),
                ])
                factory = _FakeYTMClientFactory(lambda url, body, p=payload: p)

                with mock.patch.object(
                    musica_aeri,
                    "iniciar_aeri",
                    side_effect=lambda u, **kw: urls_abiertas.append(u)
                    or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
                ):
                    res = musica_aeri.reproducir_musica_aeri(consulta, client_factory=factory)

                self.assertTrue(res.ok)
                self.assertEqual(urls_abiertas, [f"https://music.youtube.com/watch?v={vid}"])
                self.assertEqual(res.evidencia["tipo_contenido"], "tema")
                self.assertIn("tema", res.mensaje.lower())
                self.assertIn(titulo, res.mensaje)

    def test_artista_prioriza_playlist_oficial_presenting_y_resuelve_autoplay(self) -> None:
        urls_abiertas: list[str] = []
        pid_vl = "VLRDCLAK5uy_PAULO_LONDRA"
        pid_limpio = "RDCLAK5uy_PAULO_LONDRA"
        first_vid = "VID_PAULO_TOP1"

        def _handler(url: str, body: dict[str, Any]) -> dict[str, Any]:
            if url == musica_aeri._URL_YTM_NEXT:
                self.assertEqual(body.get("playlistId"), pid_limpio)
                return _payload_next_con_video(first_vid)
            return _payload_search_web_remix([
                _shelf("Canciones", [_item_cancion("VID_PAULO_SOLO", "Nena Maldición", "Paulo Londra")]),
                _shelf(
                    "Playlists destacadas",
                    [_item_playlist(pid_vl, "Presenting Paulo Londra", usar_browse=True)],
                ),
            ])

        factory = _FakeYTMClientFactory(_handler)
        with mock.patch.object(
            musica_aeri,
            "iniciar_aeri",
            side_effect=lambda u, **kw: urls_abiertas.append(u)
            or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
        ):
            res = musica_aeri.reproducir_musica_aeri("canciones de Paulo Londra", client_factory=factory)

        self.assertTrue(res.ok)
        self.assertEqual(
            urls_abiertas,
            [f"https://music.youtube.com/watch?v={first_vid}&list={pid_limpio}"],
        )
        self.assertEqual(res.evidencia["tipo_contenido"], "playlist")
        self.assertIn("playlist", res.mensaje.lower())
        self.assertIn("Presenting Paulo Londra", res.mensaje)

    def test_artista_radio_desde_boton_tarjeta_artista(self) -> None:
        radio_pid = "RDEM_LINKIN_PARK_001"
        first_vid = "VID_LP_FIRST01"
        card = _card_artista_con_radio("Linkin Park", "UC_LINKIN_PARK_123456", radio_pid)

        extraido = musica_aeri._extraer_item_web_remix(card["musicCardShelfRenderer"], "top")
        self.assertIsNotNone(extraido)
        assert extraido is not None
        self.assertEqual(extraido["playlist_id"], radio_pid)
        self.assertEqual(extraido["categoria"], "radio")
        self.assertTrue(extraido["es_oficial"])

        urls_abiertas: list[str] = []

        def _handler(url: str, body: dict[str, Any]) -> dict[str, Any]:
            if url == musica_aeri._URL_YTM_NEXT:
                self.assertEqual(body.get("playlistId"), radio_pid)
                return _payload_next_con_video(first_vid)
            return _payload_search_web_remix([
                card,
                _shelf("Canciones", [_item_cancion("VID_LP_SOLO01", "Numb", "Linkin Park")]),
            ])

        factory = _FakeYTMClientFactory(_handler)
        with mock.patch.object(
            musica_aeri,
            "iniciar_aeri",
            side_effect=lambda u, **kw: urls_abiertas.append(u)
            or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
        ):
            res = musica_aeri.reproducir_musica_aeri("algo de Linkin Park", client_factory=factory)

        self.assertTrue(res.ok)
        self.assertEqual(
            urls_abiertas,
            [f"https://music.youtube.com/watch?v={first_vid}&list={radio_pid}"],
        )
        self.assertEqual(res.evidencia["tipo_contenido"], "radio")
        self.assertIn("radio", res.mensaje.lower())

    def test_artista_pequeno_sin_playlist_oficial_cae_a_tema_oficial(self) -> None:
        casos = (
            ("presenting_vacio", []),
            (
                "presenting_otro_artista",
                [_shelf("Playlists", [_item_playlist("RDCLAK5uy_OTRO_ARTISTA", "Presenting Otro Artista")])],
            ),
        )
        for etiqueta, estantes_sec in casos:
            with self.subTest(caso=etiqueta):
                urls_abiertas: list[str] = []

                def _handler(url: str, body: dict[str, Any], sec=estantes_sec) -> dict[str, Any]:
                    q = str(body.get("query") or "")
                    if q.lower().startswith("presenting "):
                        return _payload_search_web_remix(sec)
                    return _payload_search_web_remix([
                        _shelf("Canciones", [_item_cancion("VID_INDIE_001", "Brisa Austral", "Banda Pequeña")]),
                    ])

                factory = _FakeYTMClientFactory(_handler)
                with mock.patch.object(
                    musica_aeri,
                    "iniciar_aeri",
                    side_effect=lambda u, **kw: urls_abiertas.append(u)
                    or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
                ):
                    res = musica_aeri.reproducir_musica_aeri(
                        "canciones de Banda Pequeña",
                        client_factory=factory,
                    )

                self.assertTrue(res.ok)
                self.assertEqual(urls_abiertas, ["https://music.youtube.com/watch?v=VID_INDIE_001"])
                self.assertEqual(res.evidencia["tipo_contenido"], "tema")
                self.assertIn("tema", res.mensaje.lower())
                self.assertNotIn("OTRO_ARTISTA", urls_abiertas[0])

    def test_genero_y_mood_priorizan_playlist_o_radio_con_y_sin_autoplay(self) -> None:
        # (a) "rock" con playlist oficial y /next devolviendo first_vid
        urls_rock: list[str] = []
        pid_rock = "RDCLAK5uy_ROCK_OFFICIAL"
        vid_rock = "VID_ROCK_001"

        def _handler_rock(url: str, body: dict[str, Any]) -> dict[str, Any]:
            if url == musica_aeri._URL_YTM_NEXT:
                return _payload_next_con_video(vid_rock)
            return _payload_search_web_remix([
                _shelf("Canciones", [_item_cancion("VID_SOLO_R1", "Rock Tema", "Banda")]),
                _shelf("Playlists", [_item_playlist(pid_rock, "Rock Clásico Esencial")]),
            ])

        with mock.patch.object(
            musica_aeri,
            "iniciar_aeri",
            side_effect=lambda u, **kw: urls_rock.append(u)
            or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
        ):
            res_rock = musica_aeri.reproducir_musica_aeri(
                "rock",
                client_factory=_FakeYTMClientFactory(_handler_rock),
            )
        self.assertTrue(res_rock.ok)
        self.assertEqual(
            urls_rock,
            [f"https://music.youtube.com/watch?v={vid_rock}&list={pid_rock}"],
        )
        self.assertEqual(res_rock.evidencia["tipo_contenido"], "playlist")
        self.assertIn("playlist", res_rock.mensaje.lower())
        self.assertNotIn("Abrí", res_rock.mensaje)

        # (b) "música chill" con radio oficial y /next vacío
        urls_chill: list[str] = []
        pid_chill = "RDEM_CHILL_RADIO_01"

        def _handler_chill(url: str, body: dict[str, Any]) -> dict[str, Any]:
            if url == musica_aeri._URL_YTM_NEXT:
                return {}
            return _payload_search_web_remix([
                _shelf("Radios", [_item_playlist(pid_chill, "Chill Radio", "Radio • YouTube Music")]),
            ])

        with mock.patch.object(
            musica_aeri,
            "iniciar_aeri",
            side_effect=lambda u, **kw: urls_chill.append(u)
            or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
        ):
            res_chill = musica_aeri.reproducir_musica_aeri(
                "música chill",
                client_factory=_FakeYTMClientFactory(_handler_chill),
            )
        self.assertTrue(res_chill.ok)
        self.assertEqual(
            urls_chill,
            [f"https://music.youtube.com/playlist?list={pid_chill}"],
        )
        self.assertIs(res_chill.evidencia.get("auto_play_confirmado"), False)
        self.assertEqual(res_chill.evidencia["tipo_contenido"], "radio")
        self.assertIn("Abrí la radio", res_chill.mensaje)
        self.assertNotIn("Reproduciendo", res_chill.mensaje)

        # (c) "música para estudiar" con playlist oficial y /next devolviendo None
        urls_study: list[str] = []
        pid_study = "RDCLAK5uy_STUDY_LOFI"

        def _handler_study(url: str, body: dict[str, Any]) -> dict[str, Any]:
            return _payload_search_web_remix([
                _shelf("Playlists", [_item_playlist(pid_study, "Lo-Fi para estudiar")]),
            ])

        with (
            mock.patch.object(musica_aeri, "_resolver_primer_video_playlist_ytm", return_value=None),
            mock.patch.object(
                musica_aeri,
                "iniciar_aeri",
                side_effect=lambda u, **kw: urls_study.append(u)
                or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
            ),
        ):
            res_study = musica_aeri.reproducir_musica_aeri(
                "música para estudiar",
                client_factory=_FakeYTMClientFactory(_handler_study),
            )
        self.assertTrue(res_study.ok)
        self.assertEqual(
            urls_study,
            [f"https://music.youtube.com/playlist?list={pid_study}"],
        )
        self.assertIs(res_study.evidencia.get("auto_play_confirmado"), False)
        self.assertEqual(res_study.evidencia["tipo_contenido"], "playlist")
        self.assertIn("Abrí la playlist", res_study.mensaje)

    def test_clasificacion_radiohead_rdampl_y_cancion_con_list_rd(self) -> None:
        pl_radiohead = musica_aeri._extraer_item_web_remix(
            _item_playlist("RDCLAK5uy_radiohead1", "Presenting Radiohead")["musicResponsiveListItemRenderer"],
            "playlist",
        )
        self.assertIsNotNone(pl_radiohead)
        assert pl_radiohead is not None
        self.assertEqual(pl_radiohead["tipo_contenido"], "playlist")

        pl_rdampl = musica_aeri._extraer_item_web_remix(
            _item_playlist("RDAMPL5uy_mix123456", "Mix Oficial")["musicResponsiveListItemRenderer"],
            "playlist",
        )
        self.assertIsNotNone(pl_rdampl)
        assert pl_rdampl is not None
        self.assertEqual(pl_rdampl["tipo_contenido"], "playlist")

        cancion_con_rd = {
            "playlistItemData": {"videoId": "VID_SONG_RD1"},
            "navigationEndpoint": {
                "watchEndpoint": {
                    "videoId": "VID_SONG_RD1",
                    "playlistId": "RDEM_LIST_0012345",
                }
            },
            "flexColumns": [
                {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Tema Suelto"}]}}},
                {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Artista"}, {"text": " • "}, {"text": "3:10"}]}}},
            ],
        }
        ext_cancion = musica_aeri._extraer_item_web_remix(cancion_con_rd, "song")
        self.assertIsNotNone(ext_cancion)
        assert ext_cancion is not None
        self.assertEqual(ext_cancion["tipo_contenido"], "tema")

    def test_oficialidad_y_coincidencia_estricta_artista(self) -> None:
        self.assertFalse(
            musica_aeri._coincide_playlist_oficial_artista({"title": "Presenting Asia", "artist": "YouTube Music"}, "Sia")
        )
        self.assertFalse(
            musica_aeri._coincide_playlist_oficial_artista({"title": "Presenting Help", "artist": "YouTube Music"}, "LP")
        )
        self.assertFalse(
            musica_aeri._coincide_playlist_oficial_artista({"title": "Presenting Otro Artista", "artist": "YouTube Music"}, "The The")
        )

        # Playlist de terceros PL... titulada "Presenting Mi Artista" o autor "YouTube Music Fan"
        pl_fan = _item_playlist(
            "PL_THIRD_PARTY_0001",
            "Presenting Mi Artista",
            "Playlist • YouTube Music Fan",
        )
        ext_fan = musica_aeri._extraer_item_web_remix(pl_fan["musicResponsiveListItemRenderer"], "playlist")
        self.assertIsNotNone(ext_fan)
        assert ext_fan is not None
        self.assertFalse(ext_fan["es_oficial"])

        urls_abiertas: list[str] = []

        def _handler(url: str, body: dict[str, Any]) -> dict[str, Any]:
            if str(body.get("query") or "").lower().startswith("presenting "):
                return _payload_search_web_remix([_shelf("Playlists", [pl_fan])])
            return _payload_search_web_remix([
                _shelf("Playlists", [pl_fan]),
                _shelf("Canciones", [_item_cancion("VID_MI_ART_01", "Canción Propia", "Mi Artista")]),
            ])

        with mock.patch.object(
            musica_aeri,
            "iniciar_aeri",
            side_effect=lambda u, **kw: urls_abiertas.append(u)
            or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
        ):
            res = musica_aeri.reproducir_musica_aeri(
                "canciones de Mi Artista",
                client_factory=_FakeYTMClientFactory(_handler),
            )
        self.assertTrue(res.ok)
        self.assertEqual(urls_abiertas, ["https://music.youtube.com/watch?v=VID_MI_ART_01"])
        self.assertEqual(res.evidencia["tipo_contenido"], "tema")

    def test_stream_follow_redirects_false_y_tope_bytes(self) -> None:
        chunk_grande = b"x" * (musica_aeri._MAX_BYTES_RESPUESTA_YTM // 2 + 1024)
        chunks_gigantes = [chunk_grande, chunk_grande, chunk_grande]
        factory = _FakeStreamClientFactory({
            musica_aeri._URL_YTM_SEARCH: chunks_gigantes,
            musica_aeri._URL_YTM_NEXT: chunks_gigantes,
            "https://www.youtube.com/results?search_query=rock": [b"<html></html>"],
        })

        res_search = musica_aeri.buscar_musica_ytm("rock", tipo="genero", client_factory=factory)
        self.assertEqual(res_search, [])
        res_next = musica_aeri._resolver_primer_video_playlist_ytm("PL123456789012", client_factory=factory)
        self.assertIsNone(res_next)
        self.assertIn(musica_aeri._URL_YTM_SEARCH, factory.urls_stream)
        self.assertIn(musica_aeri._URL_YTM_NEXT, factory.urls_stream)
        self.assertTrue(factory.follow_redirects_vistos)
        self.assertTrue(all(fr is False for fr in factory.follow_redirects_vistos))

    def test_playlist_propia_sin_next_avisa_sin_falso_reproduciendo(self) -> None:
        urls_abiertas: list[str] = []
        factory = _FakeYTMClientFactory(lambda url, body: {})
        with (
            mock.patch.object(
                musica_aeri,
                "_buscar_playlist_propia",
                return_value={"playlist_id": "PL_FOCUS_123456", "title": "Focus Estudio"},
            ),
            mock.patch.object(
                musica_aeri,
                "iniciar_aeri",
                side_effect=lambda u, **kw: urls_abiertas.append(u)
                or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
            ),
        ):
            res = musica_aeri.reproducir_musica_aeri(
                "mi playlist focus estudio",
                tipo="playlist",
                client_factory=factory,
            )
        self.assertTrue(res.ok)
        self.assertEqual(urls_abiertas, ["https://music.youtube.com/playlist?list=PL_FOCUS_123456"])
        self.assertIs(res.evidencia.get("auto_play_confirmado"), False)
        self.assertIn("Abrí tu playlist", res.mensaje)
        self.assertNotIn("Reproduciendo", res.mensaje)

    def test_redaccion_fast_proyeccion_compacta_evidencia_aeri(self) -> None:
        evidencia_grande = {
            "elegido": {"title": "Rock Clásico", "video_id": None, "playlist_id": "RDCLAK5uy_ROCK_BIG"},
            "resultados": [{"title": f"Item {i}", "url": f"https://music.youtube.com/watch?v=VID_{i:06d}"} for i in range(40)],
            "url_reproduccion": "https://music.youtube.com/playlist?list=RDCLAK5uy_ROCK_BIG",
            "tipo_contenido": "playlist",
            "intencion": "genero",
            "auto_play_confirmado": False,
        }
        res_aeri = Resultado(
            ok=True,
            mensaje="Abrí la playlist 'Rock Clásico' en Aeri. Dale a reproducir si no inicia sola.",
            evidencia=evidencia_grande,
            estado=EstadoResultado.SUCCESS,
        )
        capturas_sol: list[Any] = []

        async def _fake_generar(prov: Any, solicitud: Any, **kwargs: Any):
            capturas_sol.append(solicitud)
            return SimpleNamespace(
                texto="Abrí la playlist Rock Clásico en Aeri, dale play si no arranca.",
                finish_reason="stop",
            )

        with mock.patch.object(ms, "_generar_con_proveedor", side_effect=_fake_generar):
            texto = asyncio.run(
                ms._redactar_respuesta_personalidad_fast(
                    SimpleNamespace(nombre="groq"),
                    "pon rock",
                    [("reproducir_musica_aeri", {"consulta": "rock"}, res_aeri)],
                    ctx_fecha="hoy",
                )
            )
        self.assertIsNotNone(texto)
        self.assertEqual(len(capturas_sol), 1)
        contenido_user = capturas_sol[0].mensajes[-1].contenido
        self.assertIn('"tipo_contenido": "playlist"', contenido_user)
        self.assertIn('"auto_play_confirmado": false', contenido_user)
        self.assertIn('"titulo": "Rock Clásico"', contenido_user)
        self.assertNotIn("Item 39", contenido_user)

    def test_enrutamiento_tools_necesarias_natural_sin_falsos_positivos(self) -> None:
        positivos = (
            "pon Adán y Eva de Paulo Londra",
            "pon Bohemian Rhapsody",
            "ponme a Paulo Londra",
            "pon algo de Linkin Park",
            "pon rock",
            "pon canciones de Paulo Londra",
            "pon música chill",
            "pon música para estudiar",
            "pon Luz de Día",
        )
        for frase in positivos:
            with self.subTest(positivo=frase):
                nombres = {t["function"]["name"] for t in ms.tools_necesarias(frase)}
                self.assertIn("reproducir_musica_aeri", nombres)

        negativos = (
            "ponme un recordatorio",
            "pon los parlantes",
            "pon modo juego",
            "hoy tuve mucho trabajo",
            "pon el tema oscuro",
            "ponme algo en el portapapeles",
            "ponme a prueba",
            "pon atención",
            "pon el despertador",
            "pon la mesa",
            "ponme al día",
            "pon un cronómetro",
        )
        for frase in negativos:
            with self.subTest(negativo=frase):
                nombres = {t["function"]["name"] for t in ms.tools_necesarias(frase)}
                self.assertNotIn("reproducir_musica_aeri", nombres)


# ---------------------------------------------------------------------------
# 2. Barge-in de voz en TTS y router de audio
# ---------------------------------------------------------------------------


class TestBargeInTTS(unittest.IsolatedAsyncioTestCase):
    def _reset_tts(self) -> None:
        with tts._MUTEX_ESTADO:
            tts._PROCESO_VOZ_PC = None
            if tts._RUTA_VOZ_ACTUAL and os.path.exists(tts._RUTA_VOZ_ACTUAL):
                tts._eliminar_archivo_seguro(tts._RUTA_VOZ_ACTUAL)
            tts._RUTA_VOZ_ACTUAL = None
            tts._TOKEN_ACTUAL = None
            tts._EPOCH_INTERRUPCION = 0
            tts._SHUTDOWN_INICIADO = False
            tts._SESIONES_ACTIVAS.clear()
            tts._TAREAS_TERMINACION.clear()
            tts._COLA_VOZ_PC.clear()
            tts._TAREAS_SINTESIS_ACTIVAS.clear()

    def setUp(self) -> None:
        self._archivos_limpiar: list[str] = []
        self._reset_tts()

    def tearDown(self) -> None:
        self._reset_tts()
        for ruta in self._archivos_limpiar:
            tts._eliminar_archivo_seguro(ruta)

    async def test_reproduccion_normal_fifo_sin_interrupcion(self) -> None:
        orden_reproduccion: list[str] = []
        ruta_a_texto: dict[str, str] = {}
        primero_en_play = asyncio.Event()

        async def _fake_generar(texto: str, ruta_salida: str, **kwargs: Any) -> None:
            ruta_a_texto[ruta_salida] = texto
            await asyncio.sleep(0.01)

        def _fake_popen(cmd: list[str], **kwargs: Any) -> _MockPopen:
            ruta = cmd[-1]
            texto = ruta_a_texto[ruta]
            orden_reproduccion.append(texto)
            if texto == "primero":
                primero_en_play.set()
            return _MockPopen(pid=6000 + len(orden_reproduccion), alive=False)

        with (
            mock.patch.object(tts, "generar_voz", side_effect=_fake_generar),
            mock.patch("subprocess.Popen", side_effect=_fake_popen),
        ):
            t1 = asyncio.create_task(tts.hablar_por_parlantes("primero"))
            await primero_en_play.wait()
            t2 = asyncio.create_task(tts.hablar_por_parlantes("segundo"))
            await asyncio.wait_for(asyncio.gather(t1, t2), timeout=2.0)

        self.assertEqual(orden_reproduccion, ["primero", "segundo"])
        self.assertEqual(tts.cantidad_pendientes_cola_tts(), 0)
        with tts._MUTEX_ESTADO:
            self.assertEqual(len(tts._SESIONES_ACTIVAS), 0)
            self.assertEqual(len(tts._COLA_VOZ_PC), 0)

    async def test_bargein_corta_reproduccion_y_vacia_cola_pendiente(self) -> None:
        sintetizados: list[str] = []
        spawneados: list[str] = []
        rutas_creadas: dict[str, str] = {}
        msg1_en_play = asyncio.Event()
        proc1 = _MockPopen(pid=7001, alive=True, morir_en_terminate=True)

        async def _fake_generar(texto: str, ruta_salida: str, **kwargs: Any) -> None:
            sintetizados.append(texto)
            rutas_creadas[texto] = ruta_salida

        def _fake_popen(cmd: list[str], **kwargs: Any) -> _MockPopen:
            spawneados.append(cmd[-1])
            msg1_en_play.set()
            return proc1

        with (
            mock.patch.object(tts, "generar_voz", side_effect=_fake_generar),
            mock.patch("subprocess.Popen", side_effect=_fake_popen),
        ):
            t1 = asyncio.create_task(tts.hablar_por_parlantes("msg1"))
            await asyncio.wait_for(msg1_en_play.wait(), timeout=1.0)
            t2 = asyncio.create_task(tts.hablar_por_parlantes("msg2"))
            t3 = asyncio.create_task(tts.hablar_por_parlantes("msg3"))

            for _ in range(50):
                if tts.cantidad_pendientes_cola_tts() == 2:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(tts.cantidad_pendientes_cola_tts(), 2)

            tts.interrumpir_voz_pc()
            await asyncio.wait_for(asyncio.gather(t1, t2, t3), timeout=1.5)

        self.assertEqual(proc1.terminate_called, 1)
        self.assertEqual(tts.cantidad_pendientes_cola_tts(), 0)
        self.assertEqual(sintetizados, ["msg1"])
        self.assertEqual(len(spawneados), 1)
        self.assertFalse(os.path.exists(rutas_creadas["msg1"]))
        with tts._MUTEX_ESTADO:
            self.assertIsNone(tts._PROCESO_VOZ_PC)
            self.assertEqual(len(tts._SESIONES_ACTIVAS), 0)
            self.assertEqual(len(tts._COLA_VOZ_PC), 0)
            self.assertEqual(len(tts._TAREAS_SINTESIS_ACTIVAS), 0)

    async def test_bargein_durante_sintesis_cancela_sin_bloquear(self) -> None:
        bloqueo = asyncio.Event()
        en_sintesis = asyncio.Event()
        reproducidos: list[str] = []
        rutas_larga: list[str] = []

        async def _fake_generar(texto: str, ruta_salida: str, **kwargs: Any) -> None:
            if texto == "larga":
                rutas_larga.append(ruta_salida)
                en_sintesis.set()
                await bloqueo.wait()
            return None

        def _fake_popen(cmd: list[str], **kwargs: Any) -> _MockPopen:
            reproducidos.append(cmd[-1])
            return _MockPopen(pid=7100, alive=False)

        with (
            mock.patch.object(tts, "generar_voz", side_effect=_fake_generar),
            mock.patch("subprocess.Popen", side_effect=_fake_popen),
        ):
            t_larga = asyncio.create_task(tts.hablar_por_parlantes("larga"))
            await asyncio.wait_for(en_sintesis.wait(), timeout=1.0)
            self.assertTrue(tts.hay_voz_pc_activa())
            self.assertEqual(len(rutas_larga), 1)
            self.assertTrue(os.path.exists(rutas_larga[0]))

            tts.interrumpir_voz_pc()
            await asyncio.wait_for(t_larga, timeout=1.0)

            self.assertFalse(os.path.exists(rutas_larga[0]))
            with tts._MUTEX_ESTADO:
                self.assertEqual(len(tts._TAREAS_SINTESIS_ACTIVAS), 0)

            await asyncio.wait_for(tts.hablar_por_parlantes("nueva"), timeout=1.0)

        self.assertEqual(len(reproducidos), 1)

    async def test_cancelacion_subprocesos_sintesis_local_y_edge(self) -> None:
        for etiqueta, morir_en_term, kill_esperado in (
            ("sigterm_limpio", True, 0),
            ("escala_sigkill", False, 1),
        ):
            with self.subTest(local=etiqueta):
                ruta_local = os.path.join(
                    tempfile.gettempdir(), f"madeline_test_cancel_local_{etiqueta}.mp3"
                )
                self._archivos_limpiar.append(ruta_local)
                self._archivos_limpiar.append(f"{ruta_local}.local.wav")
                iniciado_local = asyncio.Event()
                liberar_local = asyncio.Event()
                proc_local = _FakeAsyncSubprocess(
                    iniciado_local, liberar_local, morir_en_terminate=morir_en_term
                )

                with (
                    mock.patch.object(
                        tts.shutil,
                        "which",
                        side_effect=lambda b: "/usr/bin/espeak-ng" if b == "espeak-ng" else None,
                    ),
                    mock.patch("asyncio.create_subprocess_exec", return_value=proc_local),
                ):
                    t_local = asyncio.create_task(
                        tts.generar_voz_local("hola", ruta_local, piper_modelo="")
                    )
                    await asyncio.wait_for(iniciado_local.wait(), timeout=1.0)
                    t_local.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(t_local, timeout=1.0)

                self.assertEqual(proc_local.terminate_called, 1)
                self.assertEqual(proc_local.kill_called, kill_esperado)
                self.assertGreaterEqual(proc_local.wait_called, 1)
                self.assertFalse(os.path.exists(f"{ruta_local}.local.wav"))

            with self.subTest(edge=etiqueta):
                ruta_edge = os.path.join(
                    tempfile.gettempdir(), f"madeline_test_cancel_edge_{etiqueta}.mp3"
                )
                self._archivos_limpiar.append(ruta_edge)
                self._archivos_limpiar.append(f"{ruta_edge}.crudo.mp3")
                iniciado_edge = asyncio.Event()
                liberar_edge = asyncio.Event()
                proc_edge = _FakeAsyncSubprocess(
                    iniciado_edge, liberar_edge, morir_en_terminate=morir_en_term
                )

                class _FakeCommunicate:
                    def __init__(self, texto: str, voice: str = "") -> None:
                        pass

                    async def save(self, ruta: str) -> None:
                        with open(ruta, "wb") as f:
                            f.write(b"ID3crudo")

                with (
                    mock.patch.object(tts.edge_tts, "Communicate", _FakeCommunicate),
                    mock.patch.object(
                        tts.shutil,
                        "which",
                        side_effect=lambda b: "/usr/bin/ffmpeg" if b == "ffmpeg" else None,
                    ),
                    mock.patch("asyncio.create_subprocess_exec", return_value=proc_edge),
                ):
                    t_edge = asyncio.create_task(
                        tts.generar_voz_edge("hola", ruta_edge, efecto="sutil")
                    )
                    await asyncio.wait_for(iniciado_edge.wait(), timeout=1.0)
                    t_edge.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(t_edge, timeout=1.0)

                self.assertEqual(proc_edge.terminate_called, 1)
                self.assertEqual(proc_edge.kill_called, kill_esperado)
                self.assertGreaterEqual(proc_edge.wait_called, 1)
                self.assertFalse(os.path.exists(f"{ruta_edge}.crudo.mp3"))

    async def test_cerrar_servicio_tts_escala_a_sigkill(self) -> None:
        proc = _MockPopen(pid=7400, alive=True, morir_en_terminate=False)
        proc.morir_en_kill = True
        with tts._MUTEX_ESTADO:
            tts._PROCESO_VOZ_PC = proc

        res = await tts.cerrar_servicio_tts(timeout_drain=0.5)
        self.assertTrue(res)
        self.assertEqual(proc.terminate_called, 1)
        self.assertEqual(proc.kill_called, 1)
        with tts._MUTEX_ESTADO:
            self.assertIsNone(tts._PROCESO_VOZ_PC)

    async def test_descartar_cola_voz_pc_solo_pendientes(self) -> None:
        sintetizados: list[str] = []
        msg1_en_play = asyncio.Event()
        proc1 = _MockPopen(pid=7450, alive=True, morir_en_terminate=True)

        async def _fake_generar(texto: str, ruta_salida: str, **kwargs: Any) -> None:
            sintetizados.append(texto)

        def _fake_popen(cmd: list[str], **kwargs: Any) -> _MockPopen:
            msg1_en_play.set()
            return proc1

        with (
            mock.patch.object(tts, "generar_voz", side_effect=_fake_generar),
            mock.patch("subprocess.Popen", side_effect=_fake_popen),
        ):
            t1 = asyncio.create_task(tts.hablar_por_parlantes("msg1"))
            await asyncio.wait_for(msg1_en_play.wait(), timeout=1.0)
            t2 = asyncio.create_task(tts.hablar_por_parlantes("msg2"))
            t3 = asyncio.create_task(tts.hablar_por_parlantes("msg3"))

            for _ in range(50):
                if tts.cantidad_pendientes_cola_tts() == 2:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(tts.cantidad_pendientes_cola_tts(), 2)

            descartadas = tts.descartar_cola_voz_pc()
            self.assertEqual(descartadas, 2)
            self.assertEqual(tts.cantidad_pendientes_cola_tts(), 0)
            self.assertEqual(proc1.terminate_called, 0)

            await asyncio.wait_for(asyncio.gather(t2, t3), timeout=1.0)
            proc1._alive = False
            proc1.returncode = 0
            await asyncio.wait_for(t1, timeout=1.0)

        self.assertEqual(sintetizados, ["msg1"])

    async def test_generar_audio_para_telefono_limpia_temporal_en_cancelacion(self) -> None:
        with tempfile.TemporaryDirectory() as carpeta:
            async def _fake_gen_cancel(texto: str, ruta_salida: str, **kwargs: Any) -> None:
                with open(ruta_salida, "wb") as f:
                    f.write(b"parcial")
                raise asyncio.CancelledError()

            with mock.patch.object(tts, "generar_voz", side_effect=_fake_gen_cancel):
                with self.assertRaises(asyncio.CancelledError):
                    await tts.generar_audio_para_telefono("hola", carpeta=carpeta)

            self.assertEqual(os.listdir(carpeta), [])

    async def test_carrera_dos_ordenes_pc_epoch_impide_respuesta_obsoleta(self) -> None:
        a_en_curso = asyncio.Event()
        liberar_a = asyncio.Event()
        sintetizados: list[str] = []
        reproducidos: list[str] = []

        async def _fake_generar(texto: str, ruta_salida: str, **kwargs: Any) -> None:
            sintetizados.append(texto)

        def _fake_popen(cmd: list[str], **kwargs: Any) -> _MockPopen:
            reproducidos.append(cmd[-1])
            return _MockPopen(pid=7500 + len(reproducidos), alive=False)

        async def _fake_procesar(req: Any, origen: str = "pc"):
            if req.message == "orden A":
                a_en_curso.set()
                await liberar_a.wait()
                await tts.hablar_por_parlantes("respuesta vieja A")
                return ChatResponse(response="respuesta vieja A")
            await tts.hablar_por_parlantes("respuesta nueva B")
            return ChatResponse(response="respuesta nueva B")

        with (
            mock.patch.object(tts, "generar_voz", side_effect=_fake_generar),
            mock.patch("subprocess.Popen", side_effect=_fake_popen),
            mock.patch.object(ms, "procesar_mensaje", side_effect=_fake_procesar),
        ):
            t_a = asyncio.create_task(
                router_audio.recibir_texto(ComandoTexto(texto="orden A"), origen="pc")
            )
            await asyncio.wait_for(a_en_curso.wait(), timeout=1.0)
            t_b = asyncio.create_task(
                router_audio.recibir_texto(ComandoTexto(texto="orden B"), origen="pc")
            )
            await asyncio.sleep(0.01)
            liberar_a.set()
            await asyncio.wait_for(asyncio.gather(t_a, t_b), timeout=2.0)

        self.assertEqual(sintetizados, ["respuesta nueva B"])
        self.assertEqual(len(reproducidos), 1)

    async def test_interrumpir_voz_pc_error_stt_deja_avatar_quieta(self) -> None:
        estados: list[str] = []
        avatar_orig = ms.ESTADO_AVATAR
        stt_orig = ms.obtener_stt_provider()

        def _restaurar() -> None:
            ms.ESTADO_AVATAR = avatar_orig
            ms.fijar_stt_provider(stt_orig)

        self.addCleanup(_restaurar)

        def _fake_avatar(estado: str) -> None:
            ms.ESTADO_AVATAR = estado
            estados.append(estado)

        ms.ESTADO_AVATAR = "hablando"
        with mock.patch.object(ms, "poner_estado_avatar", side_effect=_fake_avatar):
            ms.interrumpir_voz_pc()
            self.assertEqual(ms.ESTADO_AVATAR, "quieta")
            self.assertEqual(estados[-1], "quieta")

            ms.ESTADO_AVATAR = "hablando"
            ms.fijar_stt_provider(_FailingSTTProvider(STTTimeoutError("timeout", provider="groq")))
            with mock.patch.object(ms, "MADELINE_TOKEN", None):
                cliente = TestClient(ms.app, client=("127.0.0.1", 50000))
                r = cliente.post(
                    "/comando_audio?origen=pc",
                    files={"audio": ("orden.wav", b"\x00\x01\x02", "audio/wav")},
                )

        self.assertEqual(r.status_code, 504)
        self.assertEqual(ms.ESTADO_AVATAR, "quieta")

    async def test_multiples_interrupciones_rapidas_sin_deadlock_ni_fugas(self) -> None:
        final_reproducida: list[str] = []

        async def _fake_generar(texto: str, ruta_salida: str, **kwargs: Any) -> None:
            if texto != "final":
                await asyncio.sleep(0.05)

        def _fake_popen(cmd: list[str], **kwargs: Any) -> _MockPopen:
            final_reproducida.append(cmd[-1])
            return _MockPopen(pid=7200 + len(final_reproducida), alive=False)

        with (
            mock.patch.object(tts, "generar_voz", side_effect=_fake_generar),
            mock.patch("subprocess.Popen", side_effect=_fake_popen),
        ):
            tareas = [asyncio.create_task(tts.hablar_por_parlantes(f"msg{i}")) for i in range(5)]

            def _interrumpir_en_hilo() -> None:
                for _ in range(5):
                    tts.interrumpir_voz_pc()
                    time.sleep(0.005)

            hilo = threading.Thread(target=_interrumpir_en_hilo, daemon=True)
            hilo.start()
            for _ in range(3):
                tts.interrumpir_voz_pc()
                await asyncio.sleep(0.005)
            hilo.join(timeout=2.0)
            self.assertFalse(hilo.is_alive())

            await asyncio.wait_for(asyncio.gather(*tareas), timeout=2.0)

            with tts._MUTEX_ESTADO:
                self.assertEqual(len(tts._SESIONES_ACTIVAS), 0)
                self.assertEqual(len(tts._COLA_VOZ_PC), 0)
                self.assertEqual(len(tts._TAREAS_SINTESIS_ACTIVAS), 0)
                self.assertEqual(len(tts._TAREAS_TERMINACION), 0)

            antes = len(final_reproducida)
            await asyncio.wait_for(tts.hablar_por_parlantes("final"), timeout=1.0)
            self.assertEqual(len(final_reproducida), antes + 1)

    async def test_router_comando_texto_y_callar_bargein(self) -> None:
        cliente = TestClient(ms.app, client=("127.0.0.1", 50000))

        with (
            mock.patch.object(ms, "MADELINE_TOKEN", None),
            mock.patch.object(ms, "interrumpir_voz_pc") as mock_int,
            mock.patch.object(
                ms,
                "procesar_mensaje",
                mock.AsyncMock(return_value=ChatResponse(response="Listo.")),
            ),
        ):
            r_pc = cliente.post("/comando_texto?origen=pc", json={"texto": "hola"})
            self.assertEqual(r_pc.status_code, 200)
            mock_int.assert_called_once()

            mock_int.reset_mock()
            r_tel = cliente.post("/comando_texto?origen=telefono", json={"texto": "hola"})
            self.assertEqual(r_tel.status_code, 200)
            mock_int.assert_not_called()

        # POST /callar interrumpe voz real (SIGTERM al mock Popen + vacía cola pendiente)
        proc = _MockPopen(pid=7300, alive=True, morir_en_terminate=True)
        loop = asyncio.get_running_loop()
        entrada_pendiente = tts._EntradaColaTTS(
            epoch=tts._EPOCH_INTERRUPCION,
            evento=asyncio.Event(),
            loop=loop,
            en_curso=False,
            texto="pendiente",
        )
        with tts._MUTEX_ESTADO:
            tts._PROCESO_VOZ_PC = proc
            tts._COLA_VOZ_PC.append(entrada_pendiente)
        self.assertEqual(tts.cantidad_pendientes_cola_tts(), 1)

        with (
            mock.patch.object(ms, "MADELINE_TOKEN", None),
            mock.patch.object(ms, "poner_estado_avatar"),
        ):
            r_callar = cliente.post("/callar")
            await asyncio.sleep(0.02)

        self.assertEqual(r_callar.status_code, 200)
        self.assertEqual(proc.terminate_called, 1)
        self.assertEqual(tts.cantidad_pendientes_cola_tts(), 0)
        self.assertTrue(entrada_pendiente.cancelada)
        self.assertTrue(entrada_pendiente.evento.is_set())


# ---------------------------------------------------------------------------
# 3. Despachador de órdenes en scripts/madeline_escucha.py
# ---------------------------------------------------------------------------


class TestDespachadorOrdenesEscucha(unittest.TestCase):
    def test_envio_no_bloqueante_y_reemplazo_de_pendiente(self) -> None:
        enviadas: list[bytes] = []
        primera_en_curso = threading.Event()
        liberar_primera = threading.Event()

        def _fake_enviar(pcm: bytes, *, es_vigente=None) -> None:
            enviadas.append(pcm)
            if pcm == b"orden1":
                primera_en_curso.set()
                liberar_primera.wait(timeout=2.0)

        d = escucha.DespachadorOrdenes(callar_fn=lambda: None, enviar_fn=_fake_enviar)
        self.addCleanup(d.detener, 1.5)
        d.iniciar()

        gen1 = d.enviar(b"orden1")
        self.assertTrue(primera_en_curso.wait(timeout=1.5))

        d.enviar(b"orden2")
        gen3 = d.enviar(b"orden3")

        self.assertEqual(d.cantidad_pendientes(), 1)
        self.assertFalse(d.es_generacion_vigente(gen1))
        self.assertTrue(d.es_generacion_vigente(gen3))

        liberar_primera.set()
        for _ in range(100):
            if len(enviadas) == 2 and d.cantidad_pendientes() == 0:
                break
            time.sleep(0.01)

        self.assertEqual(enviadas, [b"orden1", b"orden3"])
        self.assertEqual(d.cantidad_pendientes(), 0)

    def test_interrumpir_descarta_pendiente_y_llama_callar(self) -> None:
        enviadas: list[bytes] = []
        callar_llamadas: list[int] = []
        primera_en_curso = threading.Event()
        liberar_primera = threading.Event()

        def _fake_enviar(pcm: bytes, *, es_vigente=None) -> None:
            enviadas.append(pcm)
            if pcm == b"orden1":
                primera_en_curso.set()
                liberar_primera.wait(timeout=2.0)

        d = escucha.DespachadorOrdenes(
            callar_fn=lambda: callar_llamadas.append(1),
            enviar_fn=_fake_enviar,
        )
        self.addCleanup(d.detener, 1.5)
        d.iniciar()

        d.enviar(b"orden1")
        self.assertTrue(primera_en_curso.wait(timeout=1.5))

        gen2 = d.enviar(b"orden2")
        self.assertEqual(d.cantidad_pendientes(), 1)

        with (
            mock.patch.object(escucha.subprocess, "Popen"),
            mock.patch.object(escucha.os.path, "exists", return_value=False),
            mock.patch.object(escucha, "avisar"),
        ):
            escucha.al_activarse(despachador=d)

        self.assertTrue(d.esperar_callar(timeout=1.0))
        self.assertEqual(len(callar_llamadas), 1)
        self.assertEqual(d.cantidad_pendientes(), 0)
        self.assertFalse(d.es_generacion_vigente(gen2))

        liberar_primera.set()
        time.sleep(0.05)
        self.assertEqual(enviadas, [b"orden1"])

    def test_interrumpir_no_bloquea_hilo_captura_si_callar_es_lento(self) -> None:
        liberar_callar = threading.Event()
        callar_iniciado = threading.Event()

        def _callar_lento() -> None:
            callar_iniciado.set()
            liberar_callar.wait(timeout=2.0)

        d = escucha.DespachadorOrdenes(
            callar_fn=_callar_lento,
            enviar_fn=lambda pcm, *, es_vigente=None: None,
        )
        self.addCleanup(d.detener, 1.5)
        self.addCleanup(liberar_callar.set)

        d.enviar(b"pendiente")
        self.assertEqual(d.cantidad_pendientes(), 1)

        t0 = time.monotonic()
        descartados = d.interrumpir()
        duracion = time.monotonic() - t0

        self.assertLess(duracion, 0.2)
        self.assertEqual(descartados, 1)
        self.assertEqual(d.cantidad_pendientes(), 0)
        self.assertTrue(callar_iniciado.wait(timeout=1.0))

        liberar_callar.set()
        self.assertTrue(d.esperar_callar(timeout=1.0))

    def test_enviar_orden_suprime_notificacion_obsoleta(self) -> None:
        avisos: list[str] = []
        vigencia = {"activa": True}

        class _RespFake:
            def json(self) -> dict[str, Any]:
                vigencia["activa"] = False
                return {"response": "Vieja"}

        with (
            mock.patch.object(escucha.requests, "post", return_value=_RespFake()),
            mock.patch.object(escucha, "avisar", side_effect=lambda txt, *a, **kw: avisos.append(txt)),
        ):
            escucha.enviar_orden(b"\x00\x00", es_vigente=lambda: vigencia["activa"])

        self.assertNotIn("Vieja", avisos)
        self.assertEqual(avisos, ["Procesando orden..."])

    def test_multiples_interrupciones_y_detener_limpio(self) -> None:
        d = escucha.DespachadorOrdenes(
            callar_fn=lambda: None,
            enviar_fn=lambda pcm, *, es_vigente=None: time.sleep(0.01),
        )
        d.iniciar()
        for i in range(10):
            d.enviar(f"ord{i}".encode())
            d.interrumpir()
        d.detener(timeout=1.5)
        self.assertEqual(d.cantidad_pendientes(), 0)
        if d._hilo is not None:
            self.assertFalse(d._hilo.is_alive())


if __name__ == "__main__":
    unittest.main()
