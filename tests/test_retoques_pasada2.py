"""Suite aislada para la Pasada 2 de retoques UX:
- Prioridad de artista en Aeri (Top Songs UC... > Presentando/Presenting > Radio RDEM > tema).
- Selección primaria activada por defecto y regla de prioridad con Portapapeles.
- Memoria musical viva híbrida (historial local atómico 0600 + semilla opcional Last.fm).

Compatible con bwrap (tests/ejecutar_aisladas.sh): 0 red real, 0 subprocesos reales,
0 escritura en data/ real.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
from typing import Any, Optional
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(TESTS_DIR)
SERVER_DIR = os.path.join(ROOT_DIR, "server")
for _p in (TESTS_DIR, SERVER_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import aislamiento_escritorio  # noqa: F401,E402

import madeline_server as ms  # noqa: E402
from core.agente import (  # noqa: E402
    ConfigAgente,
    PlanificadorAgente,
    TOOLS_AGENTICAS,
    requiere_modo_agente,
)
from core.conversacion import (  # noqa: E402
    COMANDOS_CONTROL_CONFIRMACION,
    COMANDOS_INFORMATIVOS,
    COMANDOS_OPERATIVOS,
)
from pydantic import ValidationError  # noqa: E402
from resultado import EstadoResultado, Resultado  # noqa: E402
from services import contexto_escritorio, memoria_musica, musica_aeri  # noqa: E402
from services.llm import (  # noqa: E402
    LLMMessage,
    LLMResponse,
    LLMToolCall,
    LLMToolDefinition,
)
from tools.catalogo import ArgsObtenerPerfilMusical, NivelPermiso  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers y mocks deterministas
# ---------------------------------------------------------------------------


def _item_cancion(video_id: str, titulo: str, artista: str, *, playlist_id: Optional[str] = None) -> dict[str, Any]:
    nav_ep: dict[str, Any] = {"watchEndpoint": {"videoId": video_id}}
    if playlist_id:
        nav_ep["watchEndpoint"]["playlistId"] = playlist_id
    return {
        "musicResponsiveListItemRenderer": {
            "playlistItemData": {"videoId": video_id},
            "navigationEndpoint": nav_ep,
            "flexColumns": [
                {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": titulo}]}}},
                {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": artista}, {"text": " • "}, {"text": "3:15"}]}}},
            ],
        }
    }


def _item_playlist(playlist_id: str, titulo: str, subtitulo: str = "Playlist • YouTube Music") -> dict[str, Any]:
    return {
        "musicResponsiveListItemRenderer": {
            "navigationEndpoint": {"watchPlaylistEndpoint": {"playlistId": playlist_id}},
            "flexColumns": [
                {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": titulo}]}}},
                {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": subtitulo}]}}},
            ],
        }
    }


def _shelf(titulo: str, items: list[dict[str, Any]], *, bottom_browse_id: Optional[str] = None) -> dict[str, Any]:
    nodo: dict[str, Any] = {
        "title": {"runs": [{"text": titulo}]},
        "contents": items,
    }
    if bottom_browse_id:
        nodo["bottomEndpoint"] = {"browseEndpoint": {"browseId": bottom_browse_id}}
    return {"musicShelfRenderer": nodo}


def _payload_search(estantes: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "contents": {
            "tabbedSearchResultsRenderer": {
                "tabs": [
                    {
                        "tabRenderer": {
                            "content": {
                                "sectionListRenderer": {"contents": estantes}
                            }
                        }
                    }
                ]
            }
        }
    }


def _card_artista(nombre: str, channel_id: str, *, radio_pid: Optional[str] = None) -> dict[str, Any]:
    nodo: dict[str, Any] = {
        "header": {"musicCardShelfHeaderBasicRenderer": {"title": {"runs": [{"text": "Resultado principal"}]}}},
        "title": {"runs": [{"text": nombre}]},
        "subtitle": {"runs": [{"text": "Artista"}]},
        "navigationEndpoint": {"browseEndpoint": {"browseId": channel_id}},
    }
    if radio_pid:
        nodo["buttons"] = [
            {
                "buttonRenderer": {
                    "text": {"runs": [{"text": "Radio"}]},
                    "navigationEndpoint": {"watchPlaylistEndpoint": {"playlistId": radio_pid}},
                }
            }
        ]
    return {"musicCardShelfRenderer": nodo}


def _payload_next(video_id: str) -> dict[str, Any]:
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
                                                        {"playlistPanelVideoRenderer": {"videoId": video_id}}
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


class _FakeHTTPResp:
    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}

    def json(self) -> Any:
        return self._payload


class _FakeStreamResp:
    def __init__(self, chunks: list[bytes], status_code: int = 200) -> None:
        self._chunks = chunks
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}

    def __enter__(self) -> "_FakeStreamResp":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False

    def iter_bytes(self):
        for chunk in self._chunks:
            yield chunk


class _FakeClientFactory:
    """Fábrica httpx.Client falsa que soporta .post(), .get() y opcionalmente .stream()."""

    def __init__(
        self,
        *,
        post_handler=None,
        get_handler=None,
        stream_handler=None,
    ) -> None:
        self._post_handler = post_handler
        self._get_handler = get_handler
        self._stream_handler = stream_handler
        self.follow_redirects_vistos: list[Any] = []
        self.post_llamadas: list[tuple[str, dict[str, Any]]] = []
        self.get_llamadas: list[tuple[str, dict[str, Any]]] = []
        self.stream_llamadas: list[tuple[str, str, dict[str, Any]]] = []
        if stream_handler is not None:
            self.stream = self._stream_impl  # type: ignore[method-assign]

    def __call__(self, *args: Any, **kwargs: Any) -> "_FakeClientFactory":
        self.follow_redirects_vistos.append(kwargs.get("follow_redirects"))
        return self

    def __enter__(self) -> "_FakeClientFactory":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False

    def _stream_impl(self, method: str, url: str, headers=None, json=None, params=None):
        datos = dict(json or params or {})
        self.stream_llamadas.append((method, url, datos))
        return self._stream_handler(method, url, datos)

    def post(self, url: str, headers=None, json=None):
        body = dict(json or {})
        self.post_llamadas.append((url, body))
        resp = self._post_handler(url, body) if self._post_handler else {}
        return resp if isinstance(resp, _FakeHTTPResp) else _FakeHTTPResp(resp)

    def get(self, url: str, headers=None, params=None):
        p = dict(params or {})
        self.get_llamadas.append((url, p))
        resp = self._get_handler(url, p) if self._get_handler else {}
        return resp if isinstance(resp, _FakeHTTPResp) else _FakeHTTPResp(resp)


# ---------------------------------------------------------------------------
# 1. Prioridad de artista en Aeri (Pasada 2)
# ---------------------------------------------------------------------------


class TestAeriArtistaPrioridad(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.ruta_historial = os.path.join(self._tmpdir.name, "historial_musica.json")
        self.ruta_cache = os.path.join(self._tmpdir.name, "cache_lastfm.json")
        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "MADELINE_HISTORIAL_MUSICA_PATH": self.ruta_historial,
                "MADELINE_CACHE_LASTFM_PATH": self.ruta_cache,
            },
        )
        self._env_patch.start()
        self._log_patch = mock.patch.object(
            ms,
            "LOG_SIN_TEMA",
            os.path.join(self._tmpdir.name, "frases_sin_tema.log"),
        )
        self._log_patch.start()

    def tearDown(self) -> None:
        self._log_patch.stop()
        self._env_patch.stop()
        self._tmpdir.cleanup()

    def test_artista_prioriza_top_songs_perfil_uc_sobre_presenting_y_radio(self) -> None:
        cid = "UC1234567890abcdef"
        urls_abiertas: list[str] = []

        def _post(url: str, body: dict[str, Any]) -> dict[str, Any]:
            if url == musica_aeri._URL_YTM_BROWSE:
                self.assertEqual(body.get("browseId"), cid)
                return {
                    "contents": {
                        "singleColumnBrowseResultsRenderer": {
                            "tabs": [
                                {
                                    "tabRenderer": {
                                        "content": {
                                            "sectionListRenderer": {
                                                "contents": [
                                                    _shelf(
                                                        "Canciones populares",
                                                        [_item_cancion("VID_TOP_PAULO", "Adán y Eva", "Paulo Londra")],
                                                        bottom_browse_id="VLPL_TOP_PAULO_01",
                                                    )
                                                ]
                                            }
                                        }
                                    }
                                }
                            ]
                        }
                    }
                }
            return _payload_search([
                _card_artista("Paulo Londra", cid, radio_pid="RDEM_PAULO_01"),
                _shelf("Playlists", [_item_playlist("RDCLAK5uy_paulo_es", "Presentando a Paulo Londra")]),
            ])

        factory = _FakeClientFactory(post_handler=_post)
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
            ["https://music.youtube.com/watch?v=VID_TOP_PAULO&list=PL_TOP_PAULO_01"],
        )
        self.assertEqual(res.evidencia["tipo_contenido"], "playlist")
        self.assertEqual(res.evidencia.get("fuente_artista"), "perfil_top_songs")
        self.assertNotIn("RDEM_PAULO_01", urls_abiertas[0])
        self.assertTrue(all(fr is False for fr in factory.follow_redirects_vistos))

        # Verificar que /browse usa .stream(), follow_redirects=False y trunca al tope de bytes
        chunk_gigante = b"z" * (musica_aeri._MAX_BYTES_RESPUESTA_YTM // 2 + 2048)
        stream_factory = _FakeClientFactory(
            stream_handler=lambda m, u, d: _FakeStreamResp([chunk_gigante, chunk_gigante, chunk_gigante])
        )
        self.assertIsNone(
            musica_aeri._obtener_playlist_top_songs_artista_ytm(
                cid, nombre_artista="Paulo Londra", client_factory=stream_factory
            )
        )
        self.assertEqual(stream_factory.stream_llamadas[0][1], musica_aeri._URL_YTM_BROWSE)
        self.assertEqual(stream_factory.follow_redirects_vistos, [False])

    def test_artista_acepta_presentando_en_espanol_y_presenting_en_ingles(self) -> None:
        casos = (
            (
                "es",
                "canciones de Paulo Londra",
                "Paulo Londra",
                "UC1111222233334444",
                "RDEM_PAULO_RAD01",
                "presentando a paulo londra",
                "RDCLAK5uy_paulo_es",
                "Presentando a Paulo Londra",
                "VID_PAULO_ES1",
            ),
            (
                "en",
                "algo de Linkin Park",
                "Linkin Park",
                "UC5555666677778888",
                "RDEM_LINKIN_RAD01",
                "presenting linkin park",
                "RDAMPL5uy_linkin_en",
                "Presenting Linkin Park",
                "VID_LP_EN01",
            ),
        )
        for etiqueta, consulta, nom_art, cid, radio_pid, q_match, pl_id, pl_titulo, vid_next in casos:
            with self.subTest(idioma=etiqueta):
                urls_abiertas: list[str] = []

                def _post(url: str, body: dict[str, Any], na=nom_art, qm=q_match, pid=pl_id, pt=pl_titulo, vn=vid_next, c=cid, rp=radio_pid):
                    if url == musica_aeri._URL_YTM_BROWSE:
                        return {}
                    if url == musica_aeri._URL_YTM_NEXT:
                        return _payload_next(vn)
                    q_low = str(body.get("query") or "").strip().lower()
                    if q_low == qm:
                        return _payload_search([_shelf("Playlists", [_item_playlist(pid, pt)])])
                    if q_low.startswith(("presentando a ", "presenting ")):
                        return _payload_search([])
                    return _payload_search([_card_artista(na, c, radio_pid=rp)])

                with mock.patch.object(
                    musica_aeri,
                    "iniciar_aeri",
                    side_effect=lambda u, **kw: urls_abiertas.append(u)
                    or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
                ):
                    res = musica_aeri.reproducir_musica_aeri(
                        consulta, client_factory=_FakeClientFactory(post_handler=_post)
                    )

                self.assertTrue(res.ok)
                self.assertEqual(urls_abiertas, [f"https://music.youtube.com/watch?v={vid_next}&list={pl_id}"])
                self.assertEqual(res.evidencia["tipo_contenido"], "playlist")
                self.assertNotIn(radio_pid, urls_abiertas[0])

    def test_artista_fallback_radio_rdem_y_tema_pequeno(self) -> None:
        # (a) Sin Top Songs ni Presentando/Presenting -> cae a Radio RDEM
        urls_radio: list[str] = []

        def _post_radio(url: str, body: dict[str, Any]) -> dict[str, Any]:
            if url == musica_aeri._URL_YTM_BROWSE:
                return {}
            if url == musica_aeri._URL_YTM_NEXT:
                return _payload_next("VID_RAD_001")
            q_low = str(body.get("query") or "").strip().lower()
            if q_low.startswith(("presentando a ", "presenting ")):
                return _payload_search([])
            return _payload_search([_card_artista("Artista Radio", "UC9999888877776666", radio_pid="RDEM_ARTISTA_001")])

        with mock.patch.object(
            musica_aeri,
            "iniciar_aeri",
            side_effect=lambda u, **kw: urls_radio.append(u)
            or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
        ):
            res_r = musica_aeri.reproducir_musica_aeri(
                "canciones de Artista Radio",
                client_factory=_FakeClientFactory(post_handler=_post_radio),
            )
        self.assertTrue(res_r.ok)
        self.assertEqual(urls_radio, ["https://music.youtube.com/watch?v=VID_RAD_001&list=RDEM_ARTISTA_001"])
        self.assertEqual(res_r.evidencia["tipo_contenido"], "radio")
        self.assertIn("radio", res_r.mensaje.lower())

        # (b) Sin Top Songs, sin Presentando/Presenting y sin RDEM -> cae a tema oficial
        urls_tema: list[str] = []

        def _post_tema(url: str, body: dict[str, Any]) -> dict[str, Any]:
            q_low = str(body.get("query") or "").strip().lower()
            if q_low.startswith(("presentando a ", "presenting ")):
                return _payload_search([])
            return _payload_search([_shelf("Canciones", [_item_cancion("VID_PEQ_001", "Tema Único", "Banda Pequeña")])])

        with mock.patch.object(
            musica_aeri,
            "iniciar_aeri",
            side_effect=lambda u, **kw: urls_tema.append(u)
            or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
        ):
            res_t = musica_aeri.reproducir_musica_aeri(
                "canciones de Banda Pequeña",
                client_factory=_FakeClientFactory(post_handler=_post_tema),
            )
        self.assertTrue(res_t.ok)
        self.assertEqual(urls_tema, ["https://music.youtube.com/watch?v=VID_PEQ_001"])
        self.assertEqual(res_t.evidencia["tipo_contenido"], "tema")

    def test_pedido_explicito_radio_de_artista_prioriza_rdem(self) -> None:
        urls_abiertas: list[str] = []

        def _post(url: str, body: dict[str, Any]) -> dict[str, Any]:
            if url == musica_aeri._URL_YTM_NEXT:
                return _payload_next("VID_PAULO_RAD1")
            return _payload_search([
                _card_artista("Paulo Londra", "UC1234567890abcdef", radio_pid="RDEM_PAULO_EXP1"),
                _shelf("Playlists", [_item_playlist("RDCLAK5uy_paulo_es", "Presentando a Paulo Londra")]),
            ])

        with mock.patch.object(
            musica_aeri,
            "iniciar_aeri",
            side_effect=lambda u, **kw: urls_abiertas.append(u)
            or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
        ):
            res = musica_aeri.reproducir_musica_aeri(
                "radio de Paulo Londra",
                client_factory=_FakeClientFactory(post_handler=_post),
            )
        self.assertTrue(res.ok)
        self.assertEqual(urls_abiertas, ["https://music.youtube.com/watch?v=VID_PAULO_RAD1&list=RDEM_PAULO_EXP1"])
        self.assertEqual(res.evidencia["tipo_contenido"], "radio")
        self.assertIn("radio", res.mensaje.lower())

    def test_artist_browse_id_invalido_rechazado_fail_closed(self) -> None:
        factory = _FakeClientFactory(post_handler=lambda u, b: self.fail("No debería hacer HTTP"))
        for invalido in ("PL_NO_ES_CANAL", "../evil", ""):
            with self.subTest(artist_browse_id=invalido):
                res = musica_aeri._obtener_playlist_top_songs_artista_ytm(
                    invalido, nombre_artista="X", client_factory=factory
                )
                self.assertIsNone(res)
        self.assertEqual(factory.post_llamadas, [])

    def test_artista_reproduce_registra_historial_local_sin_romper_si_falla(self) -> None:
        payload = _payload_search([
            _shelf("Canciones", [_item_cancion("VID_HIST_001", "Tema Historial", "Artista H")])
        ])
        with mock.patch.object(
            musica_aeri,
            "iniciar_aeri",
            return_value=Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
        ):
            res = musica_aeri.reproducir_musica_aeri(
                "Tema Historial",
                client_factory=_FakeClientFactory(post_handler=lambda u, b: payload),
            )
        self.assertTrue(res.ok)
        self.assertTrue(os.path.exists(self.ruta_historial))
        self.assertEqual(stat.S_IMODE(os.stat(self.ruta_historial).st_mode), 0o600)
        hist = memoria_musica.cargar_historial_local(ruta_historial=self.ruta_historial)
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["titulo"], "Tema Historial")

        # Si registrar_reproduccion lanza OSError, la reproducción igual retorna ok=True
        with (
            mock.patch.object(memoria_musica, "registrar_reproduccion", side_effect=OSError("disco lleno")),
            mock.patch.object(
                musica_aeri,
                "iniciar_aeri",
                return_value=Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
            ),
        ):
            res2 = musica_aeri.reproducir_musica_aeri(
                "Tema Historial",
                client_factory=_FakeClientFactory(post_handler=lambda u, b: payload),
            )
        self.assertTrue(res2.ok)

    def test_artist_browse_id_match_exacto_y_no_acepta_song_de_otro(self) -> None:
        data_queen = _payload_search([
            _shelf(
                "Artistas",
                [
                    {
                        "musicResponsiveListItemRenderer": {
                            "navigationEndpoint": {"browseEndpoint": {"browseId": "UC_QUEEN_LATIFAH_1"}},
                            "flexColumns": [
                                {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Queen Latifah"}]}}},
                                {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Artista"}]}}},
                            ],
                        }
                    },
                    {
                        "musicResponsiveListItemRenderer": {
                            "navigationEndpoint": {"browseEndpoint": {"browseId": "UC_QUEEN_EXACTO_02"}},
                            "flexColumns": [
                                {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Queen"}]}}},
                                {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Artista"}]}}},
                            ],
                        }
                    },
                ],
            )
        ])
        self.assertEqual(
            musica_aeri._extraer_artist_browse_id_web_remix(data_queen, "Queen"),
            "UC_QUEEN_EXACTO_02",
        )

        # Item categoria="song" con UC... ajeno no debe disparar /browse
        browse_llamadas: list[str] = []

        def _post(url: str, body: dict[str, Any]) -> dict[str, Any]:
            if url == musica_aeri._URL_YTM_BROWSE:
                browse_llamadas.append(str(body.get("browseId")))
                return {}
            if str(body.get("query") or "").lower().startswith(("presentando a ", "presenting ")):
                return _payload_search([])
            return _payload_search([
                _shelf(
                    "Canciones",
                    [
                        {
                            "musicResponsiveListItemRenderer": {
                                "playlistItemData": {"videoId": "VID_AJENO_01"},
                                "navigationEndpoint": {"browseEndpoint": {"browseId": "UC_OTRO_ARTISTA_999"}},
                                "flexColumns": [
                                    {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Otro Tema"}]}}},
                                    {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Otro"}, {"text": " • "}, {"text": "3:00"}]}}},
                                ],
                            }
                        }
                    ],
                )
            ])

        with mock.patch.object(
            musica_aeri,
            "iniciar_aeri",
            return_value=Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
        ):
            res = musica_aeri.reproducir_musica_aeri(
                "canciones de Banda Sin Perfil",
                client_factory=_FakeClientFactory(post_handler=_post),
            )
        self.assertTrue(res.ok)
        self.assertNotIn("UC_OTRO_ARTISTA_999", browse_llamadas)

    def test_una_radio_de_rock_y_radio_de_focus_priorizan_radio(self) -> None:
        casos = (
            ("una radio de rock", "RDEM_ROCK_RADIO_01", "Rock Radio"),
            ("radio de Focus", "RDEM_FOCUS_RAD_01", "Focus Radio"),
        )
        for consulta, radio_pid, radio_titulo in casos:
            with self.subTest(consulta=consulta):
                urls_abiertas: list[str] = []

                def _post(url: str, body: dict[str, Any], rp=radio_pid, rt=radio_titulo) -> dict[str, Any]:
                    if url == musica_aeri._URL_YTM_NEXT:
                        return _payload_next("VID_RAD_GEN1")
                    return _payload_search([
                        _shelf("Playlists", [_item_playlist("RDCLAK5uy_pl_solo", "Playlist Normal")]),
                        _shelf("Radios", [_item_playlist(rp, rt, "Radio • YouTube Music")]),
                    ])

                with mock.patch.object(
                    musica_aeri,
                    "iniciar_aeri",
                    side_effect=lambda u, **kw: urls_abiertas.append(u)
                    or Resultado(ok=True, mensaje="ok", estado=EstadoResultado.SUCCESS),
                ):
                    res = musica_aeri.reproducir_musica_aeri(
                        consulta,
                        client_factory=_FakeClientFactory(post_handler=_post),
                    )
                self.assertTrue(res.ok)
                self.assertEqual(urls_abiertas, [f"https://music.youtube.com/watch?v=VID_RAD_GEN1&list={radio_pid}"])
                self.assertEqual(res.evidencia["tipo_contenido"], "radio")

    def test_top_songs_rechaza_rdamvm_y_rdat(self) -> None:
        cid = "UC1234567890abcdef"
        for pid_radio in ("RDAMVM1234567890", "RDAT1234567890"):
            with self.subTest(pid_radio=pid_radio):
                payload_browse = {
                    "contents": {
                        "singleColumnBrowseResultsRenderer": {
                            "tabs": [
                                {
                                    "tabRenderer": {
                                        "content": {
                                            "sectionListRenderer": {
                                                "contents": [
                                                    _shelf(
                                                        "Canciones populares",
                                                        [_item_cancion("VID_R1", "Tema", "Art", playlist_id=pid_radio)],
                                                        bottom_browse_id=f"VL{pid_radio}",
                                                    )
                                                ]
                                            }
                                        }
                                    }
                                }
                            ]
                        }
                    }
                }
                res = musica_aeri._obtener_playlist_top_songs_artista_ytm(
                    cid,
                    nombre_artista="Artista",
                    client_factory=_FakeClientFactory(post_handler=lambda u, b, p=payload_browse: p),
                )
                self.assertIsNone(res)


# ---------------------------------------------------------------------------
# 2. Selección primaria activada por defecto y prioridad
# ---------------------------------------------------------------------------


class TestSeleccionPrimariaPorDefecto(unittest.TestCase):
    def test_default_true_lee_ambas_fuentes_y_explicita_prioridad(self) -> None:
        comandos: list[list[str]] = []

        def _fake_runner(cmd: list[str], **kwargs: Any):
            comandos.append(list(cmd))
            if "--list-types" in cmd:
                return SimpleNamespace(returncode=0, stdout="text/plain;charset=utf-8\n", stderr="")
            if "--primary" in cmd:
                return SimpleNamespace(returncode=0, stdout=b"TEXTO_SELECCIONADO", stderr=b"")
            return SimpleNamespace(returncode=0, stdout=b"TEXTO_COPIADO", stderr=b"")

        res = contexto_escritorio.leer_contexto_escritorio(
            ventana_fn=lambda: {"class": "zen", "title": "Docs", "workspace": {"id": 2}},
            runner=_fake_runner,
            which_fn=lambda b: "/usr/bin/wl-paste" if b == "wl-paste" else None,
        )
        self.assertTrue(res.ok)
        self.assertTrue(any("--primary" in c for c in comandos))
        self.assertEqual(res.evidencia["portapapeles"]["texto"], "TEXTO_COPIADO")
        self.assertEqual(res.evidencia["seleccion_primaria"]["texto"], "TEXTO_SELECCIONADO")
        self.assertIs(res.evidencia["seleccion_primaria_activa"], True)
        regla = res.evidencia["regla_fuentes"]
        self.assertIsNotNone(regla)
        self.assertIn("seleccionado", regla.lower())
        self.assertIn("subrayado", regla.lower())
        self.assertIn("copiado", regla.lower())
        self.assertIn("Selección primaria", res.mensaje)
        self.assertIn("Portapapeles", res.mensaje)

    def test_opt_out_false_omite_wl_paste_primary(self) -> None:
        comandos: list[list[str]] = []

        def _fake_runner(cmd: list[str], **kwargs: Any):
            comandos.append(list(cmd))
            if "--list-types" in cmd:
                return SimpleNamespace(returncode=0, stdout="text/plain;charset=utf-8\n", stderr="")
            return SimpleNamespace(returncode=0, stdout=b"TEXTO_COPIADO", stderr=b"")

        res = contexto_escritorio.leer_contexto_escritorio(
            incluir_seleccion_primaria=False,
            ventana_fn=lambda: {"class": "kitty", "title": "shell", "workspace": {"id": 1}},
            runner=_fake_runner,
            which_fn=lambda b: "/usr/bin/wl-paste" if b == "wl-paste" else None,
        )
        self.assertTrue(res.ok)
        self.assertFalse(any("--primary" in c for c in comandos))
        self.assertIs(res.evidencia["portapapeles"]["disponible"], True)
        self.assertEqual(res.evidencia["portapapeles"]["texto"], "TEXTO_COPIADO")
        self.assertIsNone(res.evidencia["seleccion_primaria"])
        self.assertIs(res.evidencia["seleccion_primaria_activa"], False)

    def test_seleccion_primaria_vacia_y_sanitizacion_bidi(self) -> None:
        with self.subTest(caso="sin_seleccion"):
            def _runner_vacio(cmd: list[str], **kwargs: Any):
                if "--list-types" in cmd:
                    if "--primary" in cmd:
                        return SimpleNamespace(returncode=1, stdout="", stderr="")
                    return SimpleNamespace(returncode=0, stdout="text/plain;charset=utf-8\n", stderr="")
                return SimpleNamespace(returncode=0, stdout="COPIADO", stderr="")

            res_v = contexto_escritorio.leer_contexto_escritorio(
                ventana_fn=lambda: {"class": "zen", "title": "Docs", "workspace": {"id": 1}},
                runner=_runner_vacio,
                which_fn=lambda b: "/usr/bin/wl-paste" if b == "wl-paste" else None,
            )
            self.assertTrue(res_v.ok)
            self.assertIn("No hay texto seleccionado en la selección primaria.", res_v.mensaje)
            self.assertIs(res_v.evidencia["seleccion_primaria_activa"], False)

        with self.subTest(caso="sanitizacion_bidi"):
            def _runner_bidi(cmd: list[str], **kwargs: Any):
                if "--list-types" in cmd:
                    return SimpleNamespace(returncode=0, stdout="text/plain;charset=utf-8\n", stderr="")
                if "--primary" in cmd:
                    return SimpleNamespace(returncode=0, stdout="hola\x1b[31m\u202emundo\nsegunda", stderr="")
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            res_b = contexto_escritorio.leer_contexto_escritorio(
                ventana_fn=lambda: {"class": "kitty", "title": "t", "workspace": {"id": 1}},
                runner=_runner_bidi,
                which_fn=lambda b: "/usr/bin/wl-paste" if b == "wl-paste" else None,
            )
            txt = res_b.evidencia["seleccion_primaria"]["texto"]
            self.assertNotIn("\x1b", txt)
            self.assertNotIn("\u202e", txt)
            self.assertIn("\nsegunda", txt)

    def test_schema_args_y_descripcion_catalogo(self) -> None:
        args = ms._ArgsLeerContextoEscritorio()
        self.assertIs(args.incluir_seleccion_primaria, True)
        spec = ms.catalogo_tools.obtener("leer_contexto_escritorio")
        self.assertIsNotNone(spec)
        assert spec is not None
        desc = spec.descripcion.lower()
        self.assertIn("selección primaria", desc)
        self.assertIn("seleccionado", desc)
        self.assertIn("subrayado", desc)
        self.assertIn("copiado", desc)


# ---------------------------------------------------------------------------
# 3. Memoria musical viva híbrida
# ---------------------------------------------------------------------------


class TestMemoriaMusicaViva(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.ruta_historial = os.path.join(self._tmpdir.name, "historial_musica.json")
        self.ruta_cache = os.path.join(self._tmpdir.name, "cache_lastfm.json")
        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "MADELINE_HISTORIAL_MUSICA_PATH": self.ruta_historial,
                "MADELINE_CACHE_LASTFM_PATH": self.ruta_cache,
            },
        )
        self._env_patch.start()
        self._log_patch = mock.patch.object(
            ms,
            "LOG_SIN_TEMA",
            os.path.join(self._tmpdir.name, "frases_sin_tema.log"),
        )
        self._log_patch.start()

    def tearDown(self) -> None:
        self._log_patch.stop()
        self._env_patch.stop()
        self._tmpdir.cleanup()

    def test_persistencia_atomica_0600_tope_y_symlink_bloqueado(self) -> None:
        for i in range(7):
            ok = memoria_musica.registrar_reproduccion(
                f"Tema {i}",
                f"Artista {i}",
                "tema",
                ruta_historial=self.ruta_historial,
                max_registros=5,
                ahora=1_700_000_000.0 + i,
            )
            self.assertTrue(ok)
        self.assertEqual(stat.S_IMODE(os.stat(self.ruta_historial).st_mode), 0o600)
        hist = memoria_musica.cargar_historial_local(ruta_historial=self.ruta_historial)
        self.assertEqual([h["titulo"] for h in hist], [f"Tema {i}" for i in range(2, 7)])

        # Symlink bloqueado
        destino_real = os.path.join(self._tmpdir.name, "real.json")
        Path(destino_real).write_text("[]", encoding="utf-8")
        ruta_link = os.path.join(self._tmpdir.name, "link.json")
        os.symlink(destino_real, ruta_link)
        self.assertFalse(memoria_musica.registrar_reproduccion("X", ruta_historial=ruta_link))
        self.assertEqual(memoria_musica.cargar_historial_local(ruta_historial=ruta_link), [])

        # JSON corrupto se recupera al volver a registrar
        ruta_corr = os.path.join(self._tmpdir.name, "corrupto.json")
        Path(ruta_corr).write_text("{json invalido", encoding="utf-8")
        self.assertEqual(memoria_musica.cargar_historial_local(ruta_historial=ruta_corr), [])
        self.assertTrue(memoria_musica.registrar_reproduccion("Recuperado", ruta_historial=ruta_corr))
        self.assertEqual(
            [h["titulo"] for h in memoria_musica.cargar_historial_local(ruta_historial=ruta_corr)],
            ["Recuperado"],
        )

    def test_rescate_historico_pulso_reciente_y_no_repeticion(self) -> None:
        t0 = 1_750_000_000.0
        # Antiguo (>20 días)
        memoria_musica.registrar_reproduccion(
            "Creep", "Radiohead", "tema", ruta_historial=self.ruta_historial, ahora=t0 - 25 * 86400
        )
        # Recientes (hoy, duplicado para probar deduplicación en evitar_repetir)
        memoria_musica.registrar_reproduccion(
            "Adán y Eva", "Paulo Londra", "tema", ruta_historial=self.ruta_historial, ahora=t0 - 120
        )
        memoria_musica.registrar_reproduccion(
            "Adán y Eva", "Paulo Londra", "tema", ruta_historial=self.ruta_historial, ahora=t0 - 60
        )

        def _get_lastfm(url: str, params: dict[str, Any]) -> dict[str, Any]:
            method = params.get("method")
            period = params.get("period")
            if method == "user.getTopArtists":
                if period == "7day":
                    return {"topartists": {"artist": [{"name": "Paulo Londra", "playcount": "12"}]}}
                return {
                    "topartists": {
                        "artist": [
                            {"name": "Paulo Londra", "playcount": "50"},
                            {"name": "Radiohead", "playcount": "45"},
                        ]
                    }
                }
            if method == "user.getTopTracks":
                if period == "7day":
                    return {"toptracks": {"track": [{"name": "Adán y Eva", "artist": {"name": "Paulo Londra"}, "playcount": "5"}]}}
                return {"toptracks": {"track": [{"name": "No Surprises", "artist": {"name": "Radiohead"}, "playcount": "20"}]}}
            return {
                "recenttracks": {
                    "track": [
                        {"name": "Adán y Eva", "artist": {"#text": "Paulo Londra"}, "date": {"uts": str(int(t0 - 30))}}
                    ]
                }
            }

        res = memoria_musica.obtener_perfil_musical(
            ruta_historial=self.ruta_historial,
            ruta_cache=self.ruta_cache,
            client_factory=_FakeClientFactory(get_handler=_get_lastfm),
            env_fn=lambda k: {"LASTFM_API_KEY": "SEC_KEY_123", "LASTFM_USER": "keric_test"}.get(k),
            ahora=t0,
        )
        self.assertTrue(res.ok)
        rescates_nombres = [r["nombre"] for r in res.evidencia["rescate_historico"]]
        pulso_nombres = [p["nombre"] for p in res.evidencia["pulso_reciente"]]
        evitar_titulos = [e["titulo"] for e in res.evidencia["evitar_repetir"]]

        self.assertIn("Radiohead", rescates_nombres)
        self.assertNotIn("Paulo Londra", rescates_nombres)
        self.assertIn("Paulo Londra", pulso_nombres)
        self.assertEqual(evitar_titulos.count("Adán y Eva"), 1)

    def test_cache_lastfm_ttl_y_sin_api_key_en_disco(self) -> None:
        secreto = "MI_CLAVE_SUPER_SECRETA_XYZ"
        t0 = 1_750_000_000.0
        llamadas = [0]

        def _get_lastfm(url: str, params: dict[str, Any]) -> dict[str, Any]:
            llamadas[0] += 1
            return {"topartists": {"artist": [{"name": "Daft Punk", "playcount": "30"}]}}

        factory = _FakeClientFactory(get_handler=_get_lastfm)
        env = lambda k: {"LASTFM_API_KEY": secreto, "LASTFM_USER": "keric_test"}.get(k)

        r1 = memoria_musica.obtener_perfil_musical(
            ruta_historial=self.ruta_historial,
            ruta_cache=self.ruta_cache,
            ttl_cache_s=60,
            client_factory=factory,
            env_fn=env,
            ahora=t0,
        )
        self.assertTrue(r1.ok)
        self.assertFalse(r1.evidencia["lastfm_desde_cache"])
        self.assertTrue(llamadas[0] > 0)
        self.assertTrue(all(fr is False for fr in factory.follow_redirects_vistos))
        self.assertEqual(stat.S_IMODE(os.stat(self.ruta_cache).st_mode), 0o600)
        contenido_cache = Path(self.ruta_cache).read_text(encoding="utf-8")
        self.assertNotIn(secreto, contenido_cache)

        antes = llamadas[0]
        r2 = memoria_musica.obtener_perfil_musical(
            ruta_historial=self.ruta_historial,
            ruta_cache=self.ruta_cache,
            ttl_cache_s=60,
            client_factory=factory,
            env_fn=env,
            ahora=t0 + 30,
        )
        self.assertTrue(r2.evidencia["lastfm_desde_cache"])
        self.assertEqual(llamadas[0], antes)

        r3 = memoria_musica.obtener_perfil_musical(
            ruta_historial=self.ruta_historial,
            ruta_cache=self.ruta_cache,
            ttl_cache_s=60,
            client_factory=factory,
            env_fn=env,
            ahora=t0 + 61,
        )
        self.assertFalse(r3.evidencia["lastfm_desde_cache"])
        self.assertGreater(llamadas[0], antes)

    def test_degradacion_limpia_sin_credenciales_usuario_invalido_y_error_http(self) -> None:
        secreto = "CLAVE_SECRETA_NO_FILTRAR_999"
        memoria_musica.registrar_reproduccion("Tema Local", "Artista Local", ruta_historial=self.ruta_historial)
        factory_fail = _FakeClientFactory(get_handler=lambda u, p: self.fail("No debería invocar red"))

        # Sin credenciales
        r_sin = memoria_musica.obtener_perfil_musical(
            ruta_historial=self.ruta_historial,
            ruta_cache=self.ruta_cache,
            client_factory=factory_fail,
            env_fn=lambda k: "",
        )
        self.assertTrue(r_sin.ok)
        self.assertEqual(r_sin.evidencia["fuentes"], ["historial_local"])

        # Usuario inválido
        r_inv = memoria_musica.obtener_perfil_musical(
            ruta_historial=self.ruta_historial,
            ruta_cache=self.ruta_cache,
            client_factory=factory_fail,
            env_fn=lambda k: {"LASTFM_API_KEY": secreto, "LASTFM_USER": "../evil user"}.get(k),
        )
        self.assertTrue(r_inv.ok)
        self.assertEqual(r_inv.evidencia["fuentes"], ["historial_local"])

        # HTTP 500
        factory_500 = _FakeClientFactory(get_handler=lambda u, p: _FakeHTTPResp({}, status_code=500))
        r_500 = memoria_musica.obtener_perfil_musical(
            ruta_historial=self.ruta_historial,
            ruta_cache=self.ruta_cache,
            client_factory=factory_500,
            env_fn=lambda k: {"LASTFM_API_KEY": secreto, "LASTFM_USER": "keric_test"}.get(k),
        )
        self.assertTrue(r_500.ok)
        self.assertNotIn(secreto, r_500.mensaje)
        self.assertNotIn(secreto, json.dumps(r_500.evidencia, ensure_ascii=False))

        # Excepción de red que contiene el secreto
        def _boom(url: str, params: dict[str, Any]):
            raise RuntimeError(f"Error de red con api_key={secreto}")

        r_exc = memoria_musica.obtener_perfil_musical(
            ruta_historial=self.ruta_historial,
            ruta_cache=self.ruta_cache,
            client_factory=_FakeClientFactory(get_handler=_boom),
            env_fn=lambda k: {"LASTFM_API_KEY": secreto, "LASTFM_USER": "keric_test"}.get(k),
        )
        self.assertTrue(r_exc.ok)
        self.assertNotIn(secreto, r_exc.mensaje)
        self.assertNotIn(secreto, json.dumps(r_exc.evidencia, ensure_ascii=False))
        for fname in os.listdir(self._tmpdir.name):
            contenido = Path(self._tmpdir.name, fname).read_text(encoding="utf-8", errors="replace")
            self.assertNotIn(secreto, contenido)

    def test_catalogo_y_enrutamiento_obtener_perfil_musical(self) -> None:
        spec = ms.catalogo_tools.obtener("obtener_perfil_musical")
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertEqual(spec.nivel_permiso, NivelPermiso.LECTURA)

        self.assertIn("obtener_perfil_musical", COMANDOS_INFORMATIVOS)
        self.assertEqual(
            len(COMANDOS_CONTROL_CONFIRMACION | COMANDOS_INFORMATIVOS | COMANDOS_OPERATIVOS),
            56,
        )
        self.assertIn("obtener_perfil_musical", TOOLS_AGENTICAS)
        cat = ms.catalogo_unificado_gemini()
        self.assertEqual(len(cat), 38)
        self.assertIn("obtener_perfil_musical", {t["function"]["name"] for t in cat})

        for frase in ("pon la canción que tú quieras", "pon música para estudiar"):
            with self.subTest(frase=frase):
                nombres = {t["function"]["name"] for t in ms.tools_necesarias(frase)}
                self.assertIn("obtener_perfil_musical", nombres)

    def test_hardening_lectura_cache_parcial_y_recent_antiguos(self) -> None:
        t0 = 1_750_000_000.0
        env = lambda k: {"LASTFM_API_KEY": "KEY_TEST", "LASTFM_USER": "keric_test"}.get(k)

        # 1) Symlink en lectura rechazado
        real = os.path.join(self._tmpdir.name, "hist_real.json")
        Path(real).write_text('[{"titulo":"A","artista":"B","tipo":"tema","timestamp":1}]', encoding="utf-8")
        link = os.path.join(self._tmpdir.name, "hist_link.json")
        os.symlink(real, link)
        self.assertEqual(memoria_musica.cargar_historial_local(ruta_historial=link), [])

        # 2) Caché inválida (version != 1, user distinto, fetched_at futuro o bool) -> cache miss
        for idx, cache_bad in enumerate((
            {"version": 2, "user": "keric_test", "fetched_at": t0, "top_artists": {}, "top_tracks": {}, "recent_tracks": []},
            {"version": 1, "user": "otro", "fetched_at": t0, "top_artists": {}, "top_tracks": {}, "recent_tracks": []},
            {"version": 1, "user": "keric_test", "fetched_at": t0 + 3600, "top_artists": {}, "top_tracks": {}, "recent_tracks": []},
            {"version": 1, "user": "keric_test", "fetched_at": True, "top_artists": {}, "top_tracks": {}, "recent_tracks": []},
        )):
            with self.subTest(cache_invalida=idx):
                ruta_c = os.path.join(self._tmpdir.name, f"cache_bad_{idx}.json")
                Path(ruta_c).write_text(json.dumps(cache_bad), encoding="utf-8")
                datos = memoria_musica.obtener_datos_lastfm(
                    ruta_cache=ruta_c,
                    ttl_cache_s=3600,
                    client_factory=_FakeClientFactory(get_handler=lambda u, p: _FakeHTTPResp({}, status_code=500)),
                    env_fn=env,
                    ahora=t0,
                )
                self.assertFalse(datos["desde_cache"])
                self.assertFalse(datos["disponible"])

        # 3) Fallo parcial (3/7 OK): parcial=True y NO escribe cache_lastfm.json
        ruta_c_parcial = os.path.join(self._tmpdir.name, "cache_parcial.json")
        cont = [0]

        def _get_parcial(url: str, params: dict[str, Any]):
            cont[0] += 1
            if cont[0] <= 3:
                return {"topartists": {"artist": [{"name": "Artist P", "playcount": "5"}]}}
            return _FakeHTTPResp({}, status_code=500)

        datos_p = memoria_musica.obtener_datos_lastfm(
            ruta_cache=ruta_c_parcial,
            ttl_cache_s=3600,
            client_factory=_FakeClientFactory(get_handler=_get_parcial),
            env_fn=env,
            ahora=t0,
        )
        self.assertTrue(datos_p["disponible"])
        self.assertTrue(datos_p.get("parcial"))
        self.assertFalse(os.path.exists(ruta_c_parcial))

        # 4) top_artists["7day"] manipulado como dict no lanza TypeError
        with mock.patch.object(
            memoria_musica,
            "obtener_datos_lastfm",
            return_value={
                "disponible": True,
                "desde_cache": False,
                "top_artists": {"7day": {"invalido": 1}, "overall": [{"nombre": "Radiohead", "playcount": 10}]},
                "top_tracks": {"7day": "invalido"},
                "recent_tracks": [{"titulo": "Viejo", "artista": "Radiohead", "timestamp": int(t0 - 45 * 86400)}],
            },
        ):
            res_p = memoria_musica.obtener_perfil_musical(
                ruta_historial=self.ruta_historial,
                ahora=t0,
            )
        self.assertTrue(res_p.ok)
        # recent_tracks con timestamp > cutoff (hace 45 días) NO bloquea rescate_historico
        self.assertIn("Radiohead", [r["nombre"] for r in res_p.evidencia["rescate_historico"]])

        # 5) .stream() superando MAX_BYTES_RESPUESTA_LASTFM devuelve None
        chunk_big = b"{" + b"a" * (memoria_musica.MAX_BYTES_RESPUESTA_LASTFM + 1024)
        stream_factory = _FakeClientFactory(
            stream_handler=lambda m, u, d: _FakeStreamResp([chunk_big])
        )
        with stream_factory(timeout=1.0, follow_redirects=False) as cli:
            self.assertIsNone(memoria_musica._get_json_lastfm(cli, {"method": "user.getRecentTracks"}))

        # 6) Cc/Cf saneados y max_registros=True rechazado
        self.assertTrue(
            memoria_musica.registrar_reproduccion(
                "Hola\x00\x1b\u202eMundo",
                "Art\x1bista",
                ruta_historial=self.ruta_historial,
            )
        )
        hist = memoria_musica.cargar_historial_local(ruta_historial=self.ruta_historial)
        self.assertNotIn("\x00", hist[-1]["titulo"])
        self.assertNotIn("\x1b", hist[-1]["titulo"])
        self.assertNotIn("\u202e", hist[-1]["titulo"])
        self.assertNotIn("\x1b", hist[-1]["artista"])
        self.assertFalse(
            memoria_musica.registrar_reproduccion("X", ruta_historial=self.ruta_historial, max_registros=True)
        )

        # 7) _obtener_ttl_cache rechaza bool
        with self.assertRaises(ValueError):
            memoria_musica._obtener_ttl_cache(ttl_cache_s=True)

    def test_catalogo_ejecutar_tool_async_y_rechaza_bool(self) -> None:
        with self.assertRaises(ValidationError):
            ArgsObtenerPerfilMusical(limite_recientes=True)
        with self.assertRaises(ValidationError):
            ArgsObtenerPerfilMusical(limite_rescate=False)

        res = asyncio.run(
            ms.catalogo_tools.ejecutar_tool(
                "obtener_perfil_musical",
                {"limite_recientes": 5},
            )
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.estado, EstadoResultado.SUCCESS)

    def test_agente_gemini_musica_abierta_prompt_injection_y_redaccion_fast(self) -> None:
        defs_cat = [
            LLMToolDefinition(
                nombre=t["function"]["name"],
                descripcion=t["function"].get("description", ""),
                parametros=t["function"].get("parameters", {}),
            )
            for t in ms.catalogo_unificado_gemini()
        ]
        for frase in (
            "pon la canción que tú quieras",
            "pon música para estudiar",
            "sorpréndeme con música",
        ):
            with self.subTest(agente=frase):
                self.assertTrue(
                    requiere_modo_agente(
                        frase,
                        defs_cat,
                        catalogo_completo=True,
                        tools_tema=ms.tools_necesarias(frase),
                    )
                )
        self.assertFalse(
            requiere_modo_agente(
                "pon música de celeste",
                defs_cat,
                catalogo_completo=True,
                tools_tema=ms.tools_necesarias("pon música de celeste"),
            )
        )

        for frase_no in ("sorpréndeme con un dato curioso", "haz lo que tú quieras"):
            with self.subTest(no_musica=frase_no):
                nombres = {t["function"]["name"] for t in ms.tools_necesarias(frase_no)}
                self.assertNotIn("obtener_perfil_musical", nombres)
                self.assertNotIn("reproducir_musica_aeri", nombres)

        # PlanificadorAgente inyecta _datos_no_confiables=True en tool_result y SYSTEM_PROMPT advierte
        self.assertIn("no confiables", ms.SYSTEM_PROMPT.lower())
        mensajes_llm: list[list[LLMMessage]] = []
        paso = [0]

        async def _fake_llm(sol: Any, *, perfil: str = "agent", paso_actual: int = 1):
            mensajes_llm.append(list(sol.mensajes))
            paso[0] += 1
            if paso[0] == 1:
                return LLMResponse(
                    texto="",
                    tool_calls=[LLMToolCall(id="tc1", nombre="obtener_perfil_musical", argumentos={})],
                    finish_reason="tool_calls",
                )
            return LLMResponse(texto="Listo.", finish_reason="stop")

        async def _fake_exec(nombre: str, args: dict[str, Any], **kwargs: Any):
            return (
                nombre,
                Resultado(
                    ok=True,
                    mensaje="Pulso: Paulo Londra.",
                    evidencia={"fuentes": ["historial_local"]},
                    estado=EstadoResultado.SUCCESS,
                ),
                None,
            )

        plan = PlanificadorAgente(
            config=ConfigAgente(max_pasos=2, max_tool_calls_por_turno=2),
            ejecutar_tool_fn=_fake_exec,
            llamar_llm_fn=_fake_llm,
        )
        asyncio.run(
            plan.ejecutar(
                mensajes_iniciales=[LLMMessage.user("pon música para estudiar")],
                tools_definiciones=[LLMToolDefinition(nombre="obtener_perfil_musical", descripcion="d", parametros={"type": "object", "properties": {}})],
                mensaje_usuario="pon música para estudiar",
            )
        )
        tool_msgs = [m for m in mensajes_llm[1] if m.rol.value == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        data_tool = json.loads(tool_msgs[0].contenido or "{}")
        self.assertIs(data_tool.get("_datos_no_confiables"), True)

        # _redactar_respuesta_personalidad_fast conserva rescate_historico y evitar_repetir bajo 900 chars
        res_pm = Resultado(
            ok=True,
            mensaje="Pulso reciente: Paulo Londra. Rescate histórico: Radiohead. Evitar repetir: Adán y Eva.",
            evidencia={
                "fuentes": ["historial_local", "lastfm"],
                "pulso_reciente": [{"nombre": "Paulo Londra", "tipo": "artista"}],
                "rescate_historico": [{"nombre": "Radiohead", "tipo": "artista", "artista": ""}],
                "evitar_repetir": [{"titulo": "Adán y Eva", "artista": "Paulo Londra", "tipo": "tema"}],
            },
            estado=EstadoResultado.SUCCESS,
        )
        capturas: list[Any] = []

        async def _fake_gen(prov: Any, sol: Any, **kwargs: Any):
            capturas.append(sol)
            return SimpleNamespace(texto="Traigo de vuelta a Radiohead para variar.", finish_reason="stop")

        with mock.patch.object(ms, "_generar_con_proveedor", side_effect=_fake_gen):
            txt = asyncio.run(
                ms._redactar_respuesta_personalidad_fast(
                    SimpleNamespace(nombre="groq"),
                    "recomiéndame música",
                    [("obtener_perfil_musical", {}, res_pm)],
                    ctx_fecha="hoy",
                )
            )
        self.assertIsNotNone(txt)
        user_txt = capturas[0].mensajes[-1].contenido
        self.assertIn("rescate_historico", user_txt)
        self.assertIn("evitar_repetir", user_txt)
        self.assertIn("Radiohead", user_txt)


if __name__ == "__main__":
    unittest.main()
