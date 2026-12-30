"""Tests unitarios de Stage 5 — U-5.4 (Aeri / ytm-rs y Escenas deterministas)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any
import unittest
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
SERVER_DIR = ROOT_DIR / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from core.conversacion import (  # noqa: E402
    COMANDOS_OPERATIVOS,
    NaturalezaComando,
    clasificar_naturaleza_comando,
)
from resultado import EstadoResultado  # noqa: E402
from services import escenas, musica_aeri  # noqa: E402
from services.resource_manager import ResourceManager  # noqa: E402
from tools.catalogo import NivelPermiso  # noqa: E402
from tools.recibos import GestorRecibos  # noqa: E402


class _FakeWS:
    """WebSocket local simulado para probar ClienteAeriWS sin red."""

    def __init__(
        self,
        respuestas: list[Any],
        enviados: list[dict[str, Any]],
        *,
        snapshot_inicial: Any = None,
    ) -> None:
        cola = list(respuestas)
        if snapshot_inicial is not None:
            cola.insert(0, snapshot_inicial)
        self._respuestas = cola
        self._enviados = enviados

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def send(self, data: str) -> None:
        self._enviados.append(json.loads(data))

    async def recv(self) -> str:
        item = self._respuestas.pop(0) if self._respuestas else {"ok": True}
        return item if isinstance(item, str) else json.dumps(item)


def _hacer_connect_mock(
    respuestas: list[Any],
    enviados: list[dict[str, Any]],
    llamadas: list[dict[str, Any]],
    *,
    snapshot_inicial: Any = None,
):
    def _connect(url: str, **kwargs: Any):
        llamadas.append({"url": url, "kwargs": dict(kwargs)})
        return _FakeWS(respuestas, enviados, snapshot_inicial=snapshot_inicial)

    return _connect


class TestU54AeriEscenas(unittest.TestCase):
    """Pruebas unitarias de Aeri / ytm-rs y Escenas deterministas usando unittest."""

    # ------------------------------------------------------------
    # 1. Cliente WebSocket local, Snapshot, comandos y bloqueo loopback
    # ------------------------------------------------------------

    def test_ws_snapshot_y_sin_header_origin(self):
        enviados: list[dict[str, Any]] = []
        llamadas: list[dict[str, Any]] = []
        snapshot_crudo = {
            "id": "dQw4w9WgXcQ",
            "index": 2,
            "title": "Never Gonna Give You Up",
            "artist": "Rick Astley",
            "album": "Whenever You Need Somebody",
            "playing": True,
            "position": 42.5,
            "duration": 213.0,
            "volume": 75,
            "repeat": "all",
            "shuffle": False,
            "up_next": [{"id": "abc12345", "title": "Next Track"}],
        }
        connect_fn = _hacer_connect_mock([snapshot_crudo], enviados, llamadas)
        cliente = musica_aeri.ClienteAeriWS(
            ws_url="ws://127.0.0.1:26540",
            timeout_s=1.5,
            connect_fn=connect_fn,
        )

        snap = asyncio.run(cliente.leer_snapshot())
        self.assertEqual(snap.id, "dQw4w9WgXcQ")
        self.assertEqual(snap.index, 2)
        self.assertEqual(snap.title, "Never Gonna Give You Up")
        self.assertEqual(snap.artist, "Rick Astley")
        self.assertEqual(snap.album, "Whenever You Need Somebody")
        self.assertIs(snap.playing, True)
        self.assertEqual(snap.position, 42.5)
        self.assertEqual(snap.duration, 213.0)
        self.assertEqual(snap.volume, 75)
        self.assertEqual(snap.repeat, "all")
        self.assertIs(snap.shuffle, False)
        self.assertEqual(len(snap.up_next), 1)

        self.assertEqual(len(llamadas), 1)
        self.assertNotIn("origin", {k.lower() for k in llamadas[0]["kwargs"]})

    def test_ws_todos_los_comandos_remote_rs(self):
        casos = [
            ("toggle", {}, {"cmd": "toggle"}),
            ("next", {}, {"cmd": "next"}),
            ("prev", {}, {"cmd": "prev"}),
            ("set_volume", {"volume": 65}, {"cmd": "set_volume", "volume": 65}),
            ("volume_up", {}, {"cmd": "volume_up"}),
            ("volume_down", {}, {"cmd": "volume_down"}),
            ("like", {}, {"cmd": "like"}),
            ("dislike", {}, {"cmd": "dislike"}),
            ("shuffle", {}, {"cmd": "shuffle"}),
            ("repeat", {}, {"cmd": "repeat"}),
            ("seek", {"position": 30.5}, {"cmd": "seek", "position": 30.5}),
            ("jump", {"index": 3}, {"cmd": "jump", "index": 3}),
            ("remove", {"index": 1}, {"cmd": "remove", "index": 1}),
            ("move", {"from_index": 0, "to_index": 2}, {"cmd": "move", "from_index": 0, "to_index": 2}),
            ("get_playlists", {}, {"cmd": "get_playlists"}),
            (
                "add_to_playlist",
                {"playlist_id": "PL_01", "video_id": "vid_12345"},
                {"cmd": "add_to_playlist", "playlist_id": "PL_01", "video_id": "vid_12345"},
            ),
            ("enqueue", {"video_id": "vid_12345", "next": True}, {"cmd": "enqueue", "video_id": "vid_12345", "next": True}),
            ("enqueue", {"video_id": "vid_12345", "next": False}, {"cmd": "enqueue", "video_id": "vid_12345", "next": False}),
        ]
        snapshot_init = {"id": "init0", "title": "Idle", "playing": False, "position": 0.0}
        for comando, params, esperado in casos:
            with self.subTest(comando=comando, params=params):
                enviados: list[dict[str, Any]] = []
                llamadas: list[dict[str, Any]] = []
                if comando == "get_playlists":
                    respuestas = [{"event": "playlists", "playlists": []}]
                elif comando == "add_to_playlist":
                    respuestas = [{"event": "playlist_result", "ok": True}]
                else:
                    respuestas = [{"ok": True}]
                connect_fn = _hacer_connect_mock(
                    respuestas,
                    enviados,
                    llamadas,
                    snapshot_inicial=snapshot_init,
                )
                cliente = musica_aeri.ClienteAeriWS(
                    ws_url="ws://localhost:26540",
                    timeout_s=1.0,
                    connect_fn=connect_fn,
                )

                asyncio.run(cliente.enviar_comando(comando, **params))
                self.assertEqual(enviados, [esperado])

    def test_ws_bloquea_urls_no_loopback(self):
        urls_invalidas = [
            "ws://192.168.1.25:26540",
            "ws://0.0.0.0:26540",
            "ws://evil.com:26540",
            "wss://127.0.0.1:26540",
            "http://127.0.0.1:26540",
            "ws://user@127.0.0.1:26540",
            "ws://127.0.0.1:26540/ws con espacio",
        ]
        for url_invalida in urls_invalidas:
            with self.subTest(url=url_invalida):
                with self.assertRaises(ValueError):
                    musica_aeri.validar_url_ws_loopback(url_invalida)

                res = musica_aeri.ejecutar_comando_aeri("toggle", ws_url=url_invalida)
                self.assertFalse(res.ok)
                self.assertEqual(res.estado, EstadoResultado.FAILURE)

    # ------------------------------------------------------------
    # 2. Validación estricta de deep-links y shell=False
    # ------------------------------------------------------------

    def test_deeplink_acepta_urls_youtube_validas(self):
        urls_validas = [
            "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://www.youtube.com/playlist?list=PL1234567890",
            "https://youtube.com/watch?v=dQw4w9WgXcQ",
            "https://music.youtube.com/browse/VL12345",
            "https://youtu.be/dQw4w9WgXcQ",
        ]
        for url_valida in urls_validas:
            with self.subTest(url=url_valida):
                self.assertEqual(musica_aeri.validar_deeplink_youtube(url_valida), url_valida)

    def test_deeplink_bloquea_inyeccion_y_flags(self):
        urls_peligrosas = [
            "--help",
            "--remote-allow-origins=*",
            "http://music.youtube.com/watch?v=dQw4w9WgXcQ",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "https://evil.com/watch?v=dQw4w9WgXcQ",
            "https://music.youtube.com/watch?v=abc def",
            "https://music.youtube.com/watch?v=abc\n--flag",
            "https://music.youtube.com/../admin",
            "https://user:pass@music.youtube.com/watch?v=abc",
            "https://youtu.be/invalid/path",
        ]
        for url_peligrosa in urls_peligrosas:
            with self.subTest(url=url_peligrosa):
                with self.assertRaises(ValueError):
                    musica_aeri.validar_deeplink_youtube(url_peligrosa)

    def test_iniciar_aeri_usa_shell_false(self):
        llamadas_popen: list[dict[str, Any]] = []

        class _FakeSubproc:
            DEVNULL = -1

            @staticmethod
            def Popen(cmd, **kwargs):
                llamadas_popen.append({"cmd": cmd, "kwargs": kwargs})
                return SimpleNamespace(pid=1234)

        url = "https://music.youtube.com/watch?v=dQw4w9WgXcQ"
        with mock.patch.dict(os.environ, {"MADELINE_AERI_BIN": "ytm-rs"}):
            res = musica_aeri.iniciar_aeri(url, _subprocess=_FakeSubproc)
            self.assertTrue(res.ok)
            self.assertEqual(len(llamadas_popen), 1)
            self.assertEqual(llamadas_popen[0]["cmd"], ["ytm-rs", url])
            self.assertIs(llamadas_popen[0]["kwargs"]["shell"], False)

            res_bad = musica_aeri.iniciar_aeri("--evil-flag", _subprocess=_FakeSubproc)
            self.assertFalse(res_bad.ok)
            self.assertEqual(len(llamadas_popen), 1)

    # ------------------------------------------------------------
    # 3. Respaldo MPRIS y arranque automático si está cerrado
    # ------------------------------------------------------------

    def test_fallback_mpris_cuando_ws_no_disponible(self):
        def _connect_fallido(url: str, **kwargs: Any):
            raise ConnectionRefusedError("WS cerrado")

        cmds_run: list[list[str]] = []

        class _FakeSubproc:
            @staticmethod
            def run(cmd, **kwargs):
                cmds_run.append(list(cmd))
                return SimpleNamespace(returncode=0, stdout="Playing", stderr="")

        res = musica_aeri.ejecutar_comando_aeri(
            "next",
            ws_url="ws://127.0.0.1:26540",
            connect_fn=_connect_fallido,
            _subprocess=_FakeSubproc,
        )
        self.assertTrue(res.ok)
        self.assertIs(res.evidencia.get("mpris"), True)
        self.assertEqual(cmds_run, [["playerctl", "-p", "ytm_rs", "next"]])

    def test_arranque_automatico_ytm_rs_si_cerrado(self):
        def _connect_fallido(url: str, **kwargs: Any):
            raise ConnectionRefusedError("WS cerrado")

        eventos: list[tuple[str, Any]] = []

        class _FakeSubproc:
            DEVNULL = -1

            @staticmethod
            def run(cmd, **kwargs):
                eventos.append(("run", cmd))
                # 1ra llamada: aeri_activo -> cerrado; 2da: fallback MPRIS tras arranque -> ok
                rc = 1 if len([e for e in eventos if e[0] == "run"]) == 1 else 0
                return SimpleNamespace(returncode=rc, stdout="", stderr="")

            @staticmethod
            def Popen(cmd, **kwargs):
                eventos.append(("popen", cmd, kwargs.get("shell")))
                return SimpleNamespace(pid=4321)

        res = musica_aeri.reproducir_musica_aeri(
            "",
            ws_url="ws://127.0.0.1:26540",
            connect_fn=_connect_fallido,
            _subprocess=_FakeSubproc,
        )
        self.assertTrue(res.ok)
        self.assertTrue(any(e[0] == "popen" and e[1] == ["ytm-rs"] and e[2] is False for e in eventos))

    # ------------------------------------------------------------
    # 4. Búsqueda musical en Python (httpx mock) + cruce get_playlists
    # ------------------------------------------------------------

    def test_busqueda_musical_httpx_podada_y_cruce_playlists_propias(self):
        urls_pedidas: list[str] = []

        class _FakeResp:
            status_code = 200
            headers = {"content-type": "application/json"}
            text = "{}"

            @staticmethod
            def json():
                return {
                    "results": [
                        {
                            "video_id": f"vid_{i:07d}",
                            "title": f"Tema {i} " + ("x" * 200),
                            "artist": "Artista Test",
                        }
                        for i in range(8)
                    ]
                }

        class _FakeHttpxClient:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def get(self, url: str, **kwargs):
                urls_pedidas.append(url)
                return _FakeResp()

        encontrados = musica_aeri.buscar_musica_ytm(
            "celeste ost",
            tipo="genero",
            limite=3,
            client_factory=_FakeHttpxClient,
        )
        self.assertEqual(len(encontrados), 3)
        self.assertLessEqual(len(encontrados[0]["title"]), 120)
        self.assertTrue(urls_pedidas[0].startswith("https://www.youtube.com/results?search_query="))
        self.assertIn("genre", urls_pedidas[0])

        # Cruce previo con get_playlists de Aeri cuando pide una playlist propia
        enviados: list[dict[str, Any]] = []
        llamadas: list[dict[str, Any]] = []
        connect_fn = _hacer_connect_mock(
            [{"event": "playlists", "playlists": [{"id": "PL_ESTUDIO_99", "title": "Focus Estudio"}]}],
            enviados,
            llamadas,
            snapshot_inicial={"id": "init0", "title": "Idle", "playing": False},
        )
        popen_cmds: list[list[str]] = []

        class _FakeSubproc:
            DEVNULL = -1

            @staticmethod
            def Popen(cmd, **kwargs):
                popen_cmds.append(list(cmd))
                return SimpleNamespace(pid=999)

        res_pl = musica_aeri.reproducir_musica_aeri(
            "mi playlist focus estudio",
            tipo="playlist",
            ws_url="ws://127.0.0.1:26540",
            connect_fn=connect_fn,
            client_factory=_FakeHttpxClient,
            _subprocess=_FakeSubproc,
        )
        self.assertTrue(res_pl.ok)
        self.assertIs(res_pl.evidencia["playlist_propia"], True)
        self.assertEqual(enviados, [{"cmd": "get_playlists"}])
        self.assertEqual(popen_cmds, [["ytm-rs", "https://music.youtube.com/playlist?list=PL_ESTUDIO_99"]])

    # ------------------------------------------------------------
    # 5. Escenas deterministas + ResourceManager + GestorRecibos + F-01
    # ------------------------------------------------------------

    def test_escenas_deterministas_reutiliza_ventanas_y_deshace_con_recibo(self):
        rm = ResourceManager(
            perfil_inicial="DEFAULT",
            lector_sensores=lambda: {"ram_disponible_mb": 8000, "cpu_uso_pct": 10.0},
            lector_ventana_activa=lambda: None,
            lector_clientes=lambda: [],
            lector_procesos=lambda: None,
        )
        gestor = GestorRecibos()
        lanzadas: list[str] = []
        movidas: list[tuple[str, int]] = []
        ws_actual = [1]
        aeri_playing = [False]
        vol_calls: list[tuple[str, int]] = []

        class _FakeHypr:
            @staticmethod
            def obtener_escritorio_activo():
                return ws_actual[0]

            @staticmethod
            def buscar_ventanas_por_clase(clase: str):
                if clase == "code":
                    return [{"address": "0xabc123", "class": "code"}]
                return []

            @staticmethod
            def mover_ventana_por_address(addr: str, ws: int) -> bool:
                movidas.append((addr, ws))
                return True

            @staticmethod
            def lanzar_app(clase: str) -> None:
                lanzadas.append(clase)

            @staticmethod
            def cambiar_escritorio(ws: int) -> str:
                ws_actual[0] = ws
                return f"Cambiado al escritorio {ws}."

            @staticmethod
            def verificar_escritorio_activo(ws: int):
                return (ws_actual[0] == ws, ws_actual[0])

        class _FakeAudio:
            @staticmethod
            def ajustar_volumen(accion: str, porcentaje: int = 10, aplicacion=None) -> str:
                vol_calls.append((accion, porcentaje))
                return f"Volumen al {porcentaje}%."

        class _FakeAeri:
            @staticmethod
            def ejecutar_comando_aeri(cmd: str, **kwargs):
                if cmd == "snapshot":
                    return SimpleNamespace(
                        ok=True,
                        evidencia={"snapshot": {"playing": aeri_playing[0]}},
                    )
                if cmd == "toggle":
                    aeri_playing[0] = not aeri_playing[0]
                return SimpleNamespace(ok=True, evidencia={"comando": cmd})

            @staticmethod
            def iniciar_aeri(url=None):
                lanzadas.append("ytm-rs")
                return SimpleNamespace(ok=True)

            @staticmethod
            def reproducir_musica_aeri(**kwargs):
                aeri_playing[0] = True
                return SimpleNamespace(ok=True)

        res = escenas.activar_escena(
            "modo estudio",
            resource_manager=rm,
            recibos=gestor,
            _hyprland=_FakeHypr,
            _audio=_FakeAudio,
            _aeri=_FakeAeri,
        )
        self.assertTrue(res.ok)
        self.assertEqual(rm.obtener_perfil(), "ESTUDIO")
        self.assertIn(("0xabc123", 2), movidas)
        self.assertNotIn("code", lanzadas)  # Reutilizada sin duplicar
        self.assertIn("zen-browser", lanzadas)
        self.assertEqual(ws_actual[0], 2)
        self.assertEqual(vol_calls, [("setear", 35)])
        self.assertIs(aeri_playing[0], True)

        recibo_id = res.evidencia["recibo_id"]
        res_undo = escenas.deshacer_escena(
            recibo_id,
            resource_manager=rm,
            recibos=gestor,
            _hyprland=_FakeHypr,
            _aeri=_FakeAeri,
        )
        self.assertTrue(res_undo.ok)
        self.assertEqual(rm.obtener_perfil(), "DEFAULT")
        self.assertEqual(ws_actual[0], 1)
        self.assertIs(aeri_playing[0], False)  # Restaurado estado previo de Aeri

    def test_escena_con_cierre_apps_exige_confirmacion_f01(self):
        import madeline_server

        # Sin confirmación F-01 -> NEEDS_CONFIRMATION
        res_pend = asyncio.run(
            madeline_server.catalogo_tools.ejecutar_tool(
                "activar_escena",
                {"escena": "modo juego", "cerrar_distracciones": True},
                confirmacion_otorgada=False,
            )
        )
        self.assertFalse(res_pend.ok)
        self.assertEqual(res_pend.estado, EstadoResultado.NEEDS_CONFIRMATION)

        # Llamada directa sin _confirmado_f01 -> también fail-closed
        res_directo = escenas.activar_escena("modo juego", cerrar_distracciones=True)
        self.assertFalse(res_directo.ok)
        self.assertEqual(res_directo.estado, EstadoResultado.NEEDS_CONFIRMATION)

        # Con confirmación otorgada en CatalogoTools -> ejecuta
        cerradas: list[str] = []
        rm = ResourceManager(perfil_inicial="DEFAULT")

        with (
            mock.patch.object(escenas, "_cerrar_app_por_clase", side_effect=lambda c: cerradas.append(c) or True),
            mock.patch.object(escenas._hyprland_mod, "obtener_escritorio_activo", return_value=1),
            mock.patch.object(escenas._hyprland_mod, "buscar_ventanas_por_clase", return_value=[{"address": "0x1"}]),
            mock.patch.object(escenas._hyprland_mod, "mover_ventana_por_address", return_value=True),
            mock.patch.object(escenas._hyprland_mod, "cambiar_escritorio", return_value="ok"),
            mock.patch.object(escenas._hyprland_mod, "verificar_escritorio_activo", side_effect=lambda w: (True, w)),
            mock.patch.object(escenas._audio_mod, "obtener_volumen", return_value=50),
            mock.patch.object(escenas._audio_mod, "ajustar_volumen", return_value="ok"),
            mock.patch.object(escenas._aeri_mod, "ejecutar_comando_aeri", return_value=SimpleNamespace(ok=False, evidencia={})),
            mock.patch.object(escenas, "obtener_resource_manager", return_value=rm),
        ):
            res_ok = asyncio.run(
                madeline_server.catalogo_tools.ejecutar_tool(
                    "activar_escena",
                    {"escena": "modo juego", "cerrar_distracciones": True},
                    confirmacion_otorgada=True,
                    resource_manager=rm,
                )
            )
        self.assertTrue(res_ok.ok)
        self.assertEqual(set(cerradas), {"code", "zen"})
        self.assertEqual(rm.obtener_perfil(), "JUEGO")

    # ------------------------------------------------------------
    # 6. Integración en madeline_server, CatalogoTools y conversacion.py
    # ------------------------------------------------------------

    def test_integracion_apps_catalogo_y_conversacion(self):
        import madeline_server

        self.assertEqual(madeline_server.DICCIONARIO_APPS["aeri"], "ytm-rs")
        self.assertEqual(madeline_server.DICCIONARIO_APPS["ytm-rs"], "ytm-rs")
        self.assertEqual(madeline_server.COMANDOS_APERTURA["ytm-rs"], "ytm-rs")
        self.assertEqual(madeline_server.CLASES_VENTANA["ytm-rs"], "ytm-rs")

        for nombre_tool in ("reproducir_musica_aeri", "control_aeri", "activar_escena", "deshacer_escena"):
            self.assertIsNotNone(madeline_server.catalogo_tools.obtener(nombre_tool))
            self.assertIn(nombre_tool, COMANDOS_OPERATIVOS)
            self.assertEqual(clasificar_naturaleza_comando(nombre_tool), NaturalezaComando.OPERATIVO)

        self.assertEqual(madeline_server.catalogo_tools.obtener("activar_escena").nivel_permiso, NivelPermiso.REVERSIBLE)
        self.assertEqual(madeline_server.catalogo_tools.obtener("deshacer_escena").nivel_permiso, NivelPermiso.REVERSIBLE)

        # Retrocompatibilidad preservada
        self.assertTrue(callable(madeline_server.control_multimedia))
        self.assertTrue(callable(madeline_server.info_cancion))
        self.assertTrue(callable(madeline_server.abrir_radio_musica))

    # ------------------------------------------------------------
    # 7. Regresiones de auditoría (U-5.4)
    # ------------------------------------------------------------

    def test_buscar_musica_ytm_error_red_httpx_devuelve_vacio(self):
        import httpx

        class _FailingClient:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def stream(self, method: str, url: str, **kwargs):
                raise httpx.ConnectError("Fallo de red simulado")

            def get(self, url: str, **kwargs):
                raise httpx.ConnectError("Fallo de red simulado")

        res = musica_aeri.buscar_musica_ytm(
            "celeste ost",
            client_factory=_FailingClient,
        )
        self.assertEqual(res, [])

    def test_reproducir_encolar_fallando_no_reemplaza_reproduccion(self):
        class _FakeResp:
            status_code = 200
            headers = {"content-type": "application/json"}
            text = "{}"

            @staticmethod
            def json():
                return {
                    "results": [
                        {
                            "video_id": "dQw4w9WgXcQ",
                            "title": "Tema Encolar",
                            "artist": "Artista",
                        }
                    ]
                }

        class _FakeHttpxClient:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def get(self, url: str, **kwargs):
                return _FakeResp()

        def _connect_fallido(url: str, **kwargs: Any):
            raise ConnectionRefusedError("WS cerrado")

        popen_llamadas: list[Any] = []

        class _FakeSubproc:
            DEVNULL = -1

            @staticmethod
            def run(cmd, **kwargs):
                return SimpleNamespace(returncode=1, stdout="", stderr="no mpris")

            @staticmethod
            def Popen(cmd, **kwargs):
                popen_llamadas.append(cmd)
                return SimpleNamespace(pid=1)

        res = musica_aeri.reproducir_musica_aeri(
            "tema encolar",
            encolar=True,
            ws_url="ws://127.0.0.1:26540",
            connect_fn=_connect_fallido,
            client_factory=_FakeHttpxClient,
            _subprocess=_FakeSubproc,
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.estado, EstadoResultado.FAILURE)
        self.assertEqual(popen_llamadas, [])

    def test_extraer_resultados_html_ytm_prioriza_playlists_en_tipo_playlist(self):
        html_simulado = (
            '{"videoId":"vid00000001","title":{"runs":[{"text":"Cancion 1"}]}}'
            '{"videoId":"vid00000002","title":{"runs":[{"text":"Cancion 2"}]}}'
            '{"playlistId":"PL_1234567890","title":{"runs":[{"text":"Mi Playlist Focus"}]}}'
        )
        res = musica_aeri._extraer_resultados_html_ytm(html_simulado, limite=2, tipo="playlist")
        self.assertTrue(len(res) >= 1)
        self.assertEqual(res[0]["playlist_id"], "PL_1234567890")
        self.assertEqual(res[0]["url"], "https://music.youtube.com/playlist?list=PL_1234567890")

    def test_deshacer_escena_con_recibo_intermedio_mover_archivo(self):
        rm = ResourceManager(
            perfil_inicial="DEFAULT",
            lector_sensores=lambda: {"ram_disponible_mb": 8000, "cpu_uso_pct": 10.0},
            lector_ventana_activa=lambda: None,
            lector_clientes=lambda: [],
            lector_procesos=lambda: None,
        )
        gestor = GestorRecibos()
        ws_actual = [1]

        class _FakeHypr:
            @staticmethod
            def obtener_escritorio_activo():
                return ws_actual[0]

            @staticmethod
            def buscar_ventanas_por_clase(clase: str):
                return []

            @staticmethod
            def mover_ventana_por_address(addr: str, ws: int) -> bool:
                return True

            @staticmethod
            def lanzar_app(clase: str) -> None:
                pass

            @staticmethod
            def cambiar_escritorio(ws: int) -> str:
                ws_actual[0] = ws
                return "ok"

            @staticmethod
            def verificar_escritorio_activo(ws: int):
                return (ws_actual[0] == ws, ws_actual[0])

        class _FakeAudio:
            @staticmethod
            def ajustar_volumen(accion: str, porcentaje: int = 10, aplicacion=None) -> str:
                return "ok"

        class _FakeAeri:
            @staticmethod
            def ejecutar_comando_aeri(cmd: str, **kwargs):
                return SimpleNamespace(ok=False, evidencia={})

            @staticmethod
            def iniciar_aeri(url=None):
                return SimpleNamespace(ok=True)

            @staticmethod
            def reproducir_musica_aeri(**kwargs):
                return SimpleNamespace(ok=True)

        res_esc = escenas.activar_escena(
            "modo trabajo",
            resource_manager=rm,
            recibos=gestor,
            _hyprland=_FakeHypr,
            _audio=_FakeAudio,
            _aeri=_FakeAeri,
        )
        self.assertTrue(res_esc.ok)

        # Recibo intermedio de otro subsistema (mover_archivo)
        rec_mov = gestor.registrar("mover_archivo", "/tmp/a.pdf", "/tmp/b.pdf")

        # deshacer_escena() sin recibo_id debe encontrar el recibo de escena aunque haya uno intermedio
        res_undo = escenas.deshacer_escena(
            resource_manager=rm,
            recibos=gestor,
            _hyprland=_FakeHypr,
            _aeri=_FakeAeri,
        )
        self.assertTrue(res_undo.ok)
        self.assertEqual(rm.obtener_perfil(), "DEFAULT")
        self.assertEqual(ws_actual[0], 1)
        # El recibo de mover_archivo sigue vigente
        self.assertIsNotNone(gestor.obtener(rec_mov.recibo_id))

    def test_modo_juego_en_router_local_no_hace_bypass_f01(self):
        import madeline_server

        for escena in ("modo juego", "modo trabajo", "modo estudio", "modo descanso"):
            with self.subTest(escena=escena):
                self.assertEqual(
                    madeline_server.router_local(escena),
                    [("activar_escena", {"escena": escena, "cerrar_distracciones": False})],
                )
        self.assertEqual(madeline_server.router_local("modo juego cerrando distracciones"), [])
        self.assertEqual(madeline_server.router_local("deshacer modo juego"), [])
        self.assertEqual(madeline_server.router_local("no pongas modo juego"), [])
        nombres_tools = [t["function"]["name"] for t in madeline_server.tools_necesarias("modo juego")]
        self.assertIn("activar_escena", nombres_tools)

    def test_buscar_musica_ytm_endpoint_youtube_results_y_html_embebido(self):
        llamadas_http: list[dict[str, Any]] = []
        html_youtube = (
            "<html><script>var ytInitialData = {"
            '"contents":{"twoColumnSearchResultsRenderer":{"primaryContents":{"sectionListRenderer":{"contents":[{'
            '"itemSectionRenderer":{"contents":[{'
            '"videoRenderer":{"videoId":"dQw4w9WgXcQ",'
            '"thumbnail":{"thumbnails":[{"url":"https://i.ytimg.com/vi/dQw4w9WgXcQ/hq720.jpg","width":720,"height":404}]},'
            '"title":{"runs":[{"text":"Lena Raine \\u0026 Celeste - Resurrections"}]}}'
            '},{'
            '"playlistRenderer":{"playlistId":"PL_CELESTE_OST_01",'
            '"thumbnail":{"thumbnails":[{"url":"https://i.ytimg.com/vi/abc/hqdefault.jpg"}]},'
            '"title":{"simpleText":"Celeste Complete OST"}}'
            '}]}}}]}}}};</script></html>'
        )

        class _FakeStreamResp:
            def __init__(self, status_code: int, content_type: str, body: str) -> None:
                self.status_code = status_code
                self.headers = {"content-type": content_type}
                self._body = body

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def iter_bytes(self):
                yield self._body.encode("utf-8")

        class _FakeHttpxClient:
            def __init__(self, **kwargs):
                llamadas_http.append({"init": dict(kwargs)})

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def stream(self, method: str, url: str, **kwargs):
                llamadas_http.append({"method": method, "url": url, "kwargs": dict(kwargs)})
                if method == "POST":
                    return _FakeStreamResp(200, "application/json; charset=utf-8", "{}")
                return _FakeStreamResp(200, "text/html; charset=utf-8", html_youtube)

        res = musica_aeri.buscar_musica_ytm(
            "celeste resurrections",
            limite=3,
            client_factory=_FakeHttpxClient,
        )
        self.assertEqual(len(res), 2)
        self.assertEqual(res[0]["video_id"], "dQw4w9WgXcQ")
        self.assertEqual(res[0]["title"], "Lena Raine & Celeste - Resurrections")
        self.assertEqual(res[0]["url"], "https://music.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(
            musica_aeri.validar_deeplink_youtube(res[0]["url"]),
            res[0]["url"],
        )
        self.assertEqual(res[1]["playlist_id"], "PL_CELESTE_OST_01")
        self.assertEqual(res[1]["title"], "Celeste Complete OST")
        self.assertEqual(res[1]["url"], "https://music.youtube.com/playlist?list=PL_CELESTE_OST_01")

        # Primero intenta WEB_REMIX (POST music.youtube.com/youtubei/v1/search)
        self.assertIs(llamadas_http[0]["init"]["follow_redirects"], False)
        self.assertEqual(llamadas_http[1]["method"], "POST")
        self.assertEqual(
            llamadas_http[1]["url"],
            "https://music.youtube.com/youtubei/v1/search?prettyPrint=false",
        )
        self.assertEqual(llamadas_http[1]["kwargs"]["headers"]["Origin"], "https://music.youtube.com")
        self.assertEqual(
            llamadas_http[1]["kwargs"]["json"]["context"]["client"]["clientName"],
            "WEB_REMIX",
        )

        # Fallback defensivo a GET youtube.com/results cuando WEB_REMIX no entrega resultados
        self.assertIs(llamadas_http[2]["init"]["follow_redirects"], False)
        self.assertEqual(llamadas_http[3]["method"], "GET")
        self.assertEqual(
            llamadas_http[3]["url"],
            "https://www.youtube.com/results?search_query=celeste%20resurrections",
        )
        headers = llamadas_http[3]["kwargs"]["headers"]
        self.assertIn("Accept-Language", headers)
        self.assertIn("Mozilla/5.0", headers["User-Agent"])

    def test_obtener_playlists_timeout_degrada_limpio_sin_romper_reproduccion(self):
        class _SlowWS:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def send(self, data: str) -> None:
                return None

            async def recv(self) -> str:
                raise TimeoutError("get_playlists no soportado en ytm-rs v0.5.1")

        cliente = musica_aeri.ClienteAeriWS(
            ws_url="ws://127.0.0.1:26540",
            timeout_s=2.5,
            connect_fn=lambda url, **kwargs: _SlowWS(),
        )
        playlists = asyncio.run(cliente.obtener_playlists())
        self.assertEqual(playlists, [])

        class _FakeResp:
            status_code = 200
            headers = {"content-type": "application/json"}
            text = "{}"

            @staticmethod
            def json():
                return {
                    "results": [
                        {
                            "playlist_id": "PL_FALLBACK_01",
                            "title": "Focus Estudio Mix",
                        }
                    ]
                }

        class _FakeHttpxClient:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def get(self, url: str, **kwargs):
                return _FakeResp()

        popen_cmds: list[list[str]] = []

        class _FakeSubproc:
            DEVNULL = -1

            @staticmethod
            def Popen(cmd, **kwargs):
                popen_cmds.append(list(cmd))
                return SimpleNamespace(pid=777)

        res = musica_aeri.reproducir_musica_aeri(
            "mi playlist focus estudio",
            tipo="playlist",
            ws_url="ws://127.0.0.1:26540",
            connect_fn=lambda url, **kwargs: _SlowWS(),
            client_factory=_FakeHttpxClient,
            _subprocess=_FakeSubproc,
        )
        self.assertTrue(res.ok)
        self.assertEqual(popen_cmds, [["ytm-rs", "https://music.youtube.com/playlist?list=PL_FALLBACK_01"]])

    # ------------------------------------------------------------
    # 8. Regresiones D1–D5 (U-5.4)
    # ------------------------------------------------------------

    def test_d1_control_aeri_schema_valor_numerico_y_rechazo_bool(self):
        from pydantic import ValidationError
        import madeline_server
        from services.llm.providers.gemini import _sanitizar_schema_gemini
        from tools.catalogo import ArgsControlAeri

        spec = madeline_server.catalogo_tools.obtener("control_aeri")
        self.assertIsNotNone(spec)
        schema_gem = _sanitizar_schema_gemini(spec.parametros_schema)
        self.assertEqual(schema_gem["properties"]["valor"]["type"], "number")

        for val_ok in (0, 50, 0.5, None):
            with self.subTest(val_ok=val_ok):
                modelo = ArgsControlAeri.model_validate({"comando": "set_volume", "valor": val_ok})
                self.assertEqual(modelo.valor, val_ok)

        for val_bad in (True, False, float("nan"), float("inf"), "texto"):
            with self.subTest(val_bad=val_bad):
                with self.assertRaises(ValidationError):
                    ArgsControlAeri.model_validate({"comando": "set_volume", "valor": val_bad})

    def test_d2_triggers_catalogo_evitan_falsos_positivos_cotidianos(self):
        import madeline_server

        tools_u54 = {"activar_escena", "deshacer_escena", "control_aeri", "reproducir_musica_aeri"}
        frases_cotidianas = (
            "hoy tuve mucho trabajo",
            "necesito un descanso",
            "me gusta programar",
            "ponme un recordatorio",
            "repite eso",
        )
        for frase in frases_cotidianas:
            with self.subTest(frase=frase):
                nombres = {t["function"]["name"] for t in madeline_server.tools_necesarias(frase)}
                self.assertEqual(nombres & tools_u54, set())

        casos_positivos = (
            ("modo estudio", {"activar_escena"}),
            ("deshacer escena", {"deshacer_escena"}),
            ("pon musica rock", {"reproducir_musica_aeri", "control_aeri"}),
            ("encola esta cancion", {"reproducir_musica_aeri", "control_aeri"}),
        )
        for frase, esperadas in casos_positivos:
            with self.subTest(frase_positiva=frase):
                nombres = {t["function"]["name"] for t in madeline_server.tools_necesarias(frase)}
                self.assertTrue(esperadas.issubset(nombres))

    def test_d3_enqueue_sin_confirmacion_o_sin_cambio_snapshot_falla(self):
        class _FakeResp:
            status_code = 200
            headers = {"content-type": "application/json"}
            text = "{}"

            @staticmethod
            def json():
                return {
                    "results": [
                        {
                            "video_id": "dQw4w9WgXcQ",
                            "title": "Tema Encolar",
                            "artist": "Artista",
                        }
                    ]
                }

        class _FakeHttpxClient:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def get(self, url: str, **kwargs):
                return _FakeResp()

        popen_llamadas: list[Any] = []

        class _FakeSubproc:
            DEVNULL = -1

            @staticmethod
            def run(cmd, **kwargs):
                return SimpleNamespace(returncode=1, stdout="", stderr="no mpris")

            @staticmethod
            def Popen(cmd, **kwargs):
                popen_llamadas.append(cmd)
                return SimpleNamespace(pid=1)

        class _SnapshotTimeoutWS:
            def __init__(self):
                self._enviados: list[Any] = []
                self._paso = 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def send(self, data: str) -> None:
                self._enviados.append(json.loads(data))

            async def recv(self) -> str:
                self._paso += 1
                if self._paso == 1:
                    return json.dumps({"id": "init0", "title": "Idle", "playing": False, "up_next": []})
                raise asyncio.TimeoutError("sin respuesta tras snapshot inicial")

        res_timeout = musica_aeri.ejecutar_comando_aeri(
            "enqueue",
            video_id="dQw4w9WgXcQ",
            ws_url="ws://127.0.0.1:26540",
            connect_fn=lambda url, **kwargs: _SnapshotTimeoutWS(),
            _subprocess=_FakeSubproc,
        )
        self.assertFalse(res_timeout.ok)
        self.assertEqual(res_timeout.estado, EstadoResultado.FAILURE)

        res_enq_timeout = musica_aeri.reproducir_musica_aeri(
            "tema encolar",
            encolar=True,
            ws_url="ws://127.0.0.1:26540",
            connect_fn=lambda url, **kwargs: _SnapshotTimeoutWS(),
            client_factory=_FakeHttpxClient,
            _subprocess=_FakeSubproc,
        )
        self.assertFalse(res_enq_timeout.ok)
        self.assertEqual(res_enq_timeout.estado, EstadoResultado.FAILURE)
        self.assertEqual(popen_llamadas, [])

        # Segundo snapshot sin cambios en up_next -> FAILURE
        snap_base = {"id": "init0", "title": "Idle", "playing": False, "up_next": []}
        res_sin_cambio = musica_aeri.ejecutar_comando_aeri(
            "enqueue",
            video_id="dQw4w9WgXcQ",
            ws_url="ws://127.0.0.1:26540",
            connect_fn=_hacer_connect_mock([dict(snap_base)], [], [], snapshot_inicial=snap_base),
            _subprocess=_FakeSubproc,
        )
        self.assertFalse(res_sin_cambio.ok)
        self.assertEqual(res_sin_cambio.estado, EstadoResultado.FAILURE)

        # Segundo snapshot con el video_id en up_next -> SUCCESS
        snap_con_item = {
            "id": "init0",
            "title": "Idle",
            "playing": False,
            "up_next": [{"id": "dQw4w9WgXcQ", "title": "Tema Encolar"}],
        }
        res_con_cambio = musica_aeri.ejecutar_comando_aeri(
            "enqueue",
            video_id="dQw4w9WgXcQ",
            ws_url="ws://127.0.0.1:26540",
            connect_fn=_hacer_connect_mock([snap_con_item], [], [], snapshot_inicial=snap_base),
            _subprocess=_FakeSubproc,
        )
        self.assertTrue(res_con_cambio.ok)
        self.assertEqual(res_con_cambio.estado, EstadoResultado.SUCCESS)

        # Confirmación explícita {"ok": True} -> SUCCESS
        res_ok_explicito = musica_aeri.ejecutar_comando_aeri(
            "enqueue",
            video_id="dQw4w9WgXcQ",
            ws_url="ws://127.0.0.1:26540",
            connect_fn=_hacer_connect_mock([{"ok": True}], [], [], snapshot_inicial=snap_base),
            _subprocess=_FakeSubproc,
        )
        self.assertTrue(res_ok_explicito.ok)
        self.assertEqual(res_ok_explicito.estado, EstadoResultado.SUCCESS)

    def test_d4_deshacer_escena_sin_toggle_ciego_y_restaura_volumen(self):
        rm = ResourceManager(
            perfil_inicial="DEFAULT",
            lector_sensores=lambda: {"ram_disponible_mb": 8000, "cpu_uso_pct": 10.0},
            lector_ventana_activa=lambda: None,
            lector_clientes=lambda: [],
            lector_procesos=lambda: None,
        )
        gestor = GestorRecibos()
        ws_actual = [1]
        vol_calls: list[tuple[str, int]] = []
        toggles: list[str] = []

        class _FakeHypr:
            @staticmethod
            def obtener_escritorio_activo():
                return ws_actual[0]

            @staticmethod
            def buscar_ventanas_por_clase(clase: str):
                return []

            @staticmethod
            def mover_ventana_por_address(addr: str, ws: int) -> bool:
                return True

            @staticmethod
            def lanzar_app(clase: str) -> None:
                pass

            @staticmethod
            def cambiar_escritorio(ws: int) -> str:
                ws_actual[0] = ws
                return "ok"

            @staticmethod
            def verificar_escritorio_activo(ws: int):
                return (ws_actual[0] == ws, ws_actual[0])

        class _FakeAudio:
            @staticmethod
            def obtener_volumen():
                return 55

            @staticmethod
            def ajustar_volumen(accion: str, porcentaje: int = 10, aplicacion=None) -> str:
                vol_calls.append((accion, porcentaje))
                return f"Volumen al {porcentaje}%."

        class _FakeAeriNoDisponible:
            @staticmethod
            def ejecutar_comando_aeri(cmd: str, **kwargs):
                if cmd == "toggle":
                    toggles.append(cmd)
                return SimpleNamespace(ok=False, evidencia={})

            @staticmethod
            def iniciar_aeri(url=None):
                return SimpleNamespace(ok=True)

            @staticmethod
            def reproducir_musica_aeri(**kwargs):
                return SimpleNamespace(ok=True)

        res = escenas.activar_escena(
            "modo estudio",
            resource_manager=rm,
            recibos=gestor,
            _hyprland=_FakeHypr,
            _audio=_FakeAudio,
            _aeri=_FakeAeriNoDisponible,
            _sleep_fn=lambda _: None,
        )
        self.assertTrue(res.ok)
        self.assertEqual(vol_calls, [("setear", 35)])

        res_undo = escenas.deshacer_escena(
            res.evidencia["recibo_id"],
            resource_manager=rm,
            recibos=gestor,
            _hyprland=_FakeHypr,
            _audio=_FakeAudio,
            _aeri=_FakeAeriNoDisponible,
        )
        self.assertTrue(res_undo.ok)
        self.assertEqual(toggles, [])
        self.assertEqual(res_undo.evidencia["aeri_restaurado"], "omitido_no_disponible")
        self.assertEqual(res_undo.evidencia["volumen_restaurado"], 55)
        self.assertIs(res_undo.evidencia["volumen_ok"], True)
        self.assertEqual(vol_calls, [("setear", 35), ("setear", 55)])

    def test_d5_activar_escena_reintenta_ventana_y_reporta_parcial(self):
        rm = ResourceManager(
            perfil_inicial="DEFAULT",
            lector_sensores=lambda: {"ram_disponible_mb": 8000, "cpu_uso_pct": 10.0},
            lector_ventana_activa=lambda: None,
            lector_clientes=lambda: [],
            lector_procesos=lambda: None,
        )
        gestor = GestorRecibos()
        ws_actual = [1]
        busquedas: dict[str, int] = {}
        movidas: list[tuple[str, int]] = []
        sleeps: list[float] = []

        class _FakeHyprRetry:
            @staticmethod
            def obtener_escritorio_activo():
                return ws_actual[0]

            @staticmethod
            def buscar_ventanas_por_clase(clase: str):
                n = busquedas.get(clase, 0) + 1
                busquedas[clase] = n
                # code aparece recién en el 2.º intento tras lanzarse (1.ª llamada es pre-lanzamiento)
                if clase == "code" and n >= 3:
                    return [{"address": "0xcode2", "class": "code"}]
                return []

            @staticmethod
            def mover_ventana_por_address(addr: str, ws: int) -> bool:
                movidas.append((addr, ws))
                return True

            @staticmethod
            def lanzar_app(clase: str) -> None:
                pass

            @staticmethod
            def cambiar_escritorio(ws: int) -> str:
                ws_actual[0] = ws
                return "ok"

            @staticmethod
            def verificar_escritorio_activo(ws: int):
                return (True, ws_actual[0])

        class _FakeAudioOk:
            @staticmethod
            def obtener_volumen():
                return 50

            @staticmethod
            def ajustar_volumen(accion: str, porcentaje: int = 10, aplicacion=None) -> str:
                return f"Volumen al {porcentaje}%."

        class _FakeAeriOk:
            @staticmethod
            def ejecutar_comando_aeri(cmd: str, **kwargs):
                return SimpleNamespace(ok=True, evidencia={"snapshot": {"playing": False}})

            @staticmethod
            def iniciar_aeri(url=None):
                return SimpleNamespace(ok=True)

            @staticmethod
            def reproducir_musica_aeri(**kwargs):
                return SimpleNamespace(ok=True)

        res_retry = escenas.activar_escena(
            "modo estudio",
            resource_manager=rm,
            recibos=gestor,
            _hyprland=_FakeHyprRetry,
            _audio=_FakeAudioOk,
            _aeri=_FakeAeriOk,
            _espera_ventana_s=0.05,
            _intentos_ventana=3,
            _sleep_fn=sleeps.append,
        )
        self.assertTrue(res_retry.ok)
        self.assertIn(("0xcode2", 2), movidas)
        self.assertTrue(sleeps)

        # Caso de fallo parcial en escritorio, volumen y Aeri -> conserva recibo_id para deshacer
        class _FakeHyprFailWS(_FakeHyprRetry):
            @staticmethod
            def verificar_escritorio_activo(ws: int):
                return (False, 9)

        class _FakeAudioFail:
            @staticmethod
            def obtener_volumen():
                return 40

            @staticmethod
            def ajustar_volumen(accion: str, porcentaje: int = 10, aplicacion=None) -> str:
                return "Error ejecutando pamixer: fallo simulado"

        class _FakeAeriFail(_FakeAeriOk):
            @staticmethod
            def reproducir_musica_aeri(**kwargs):
                return SimpleNamespace(ok=False, estado=EstadoResultado.FAILURE, mensaje="sin aeri")

        res_parcial = escenas.activar_escena(
            "modo estudio",
            resource_manager=rm,
            recibos=gestor,
            _hyprland=_FakeHyprFailWS,
            _audio=_FakeAudioFail,
            _aeri=_FakeAeriFail,
            _sleep_fn=lambda _: None,
        )
        self.assertFalse(res_parcial.ok)
        self.assertEqual(res_parcial.estado, EstadoResultado.FAILURE)
        self.assertIs(res_parcial.evidencia["parcial"], True)
        self.assertEqual(set(res_parcial.evidencia["fallos"]), {"escritorio", "volumen", "aeri"})
        recibo_parcial = res_parcial.evidencia["recibo_id"]
        self.assertTrue(recibo_parcial)

        res_undo_parcial = escenas.deshacer_escena(
            recibo_parcial,
            resource_manager=rm,
            recibos=gestor,
            _hyprland=_FakeHyprRetry,
            _audio=_FakeAudioOk,
            _aeri=_FakeAeriOk,
        )
        self.assertTrue(res_undo_parcial.ok)
        self.assertEqual(res_undo_parcial.evidencia["volumen_restaurado"], 40)

    # ------------------------------------------------------------
    # 9. Regresiones de limpieza unificada de colisiones y solapamientos
    # ------------------------------------------------------------

    def test_limpieza_musica_aeri_sin_colision_radio(self):
        import madeline_server

        for frase in (
            "pon música de Celeste",
            "ponme música lofi",
            "reproduce música para estudiar",
        ):
            with self.subTest(router_especifico=frase):
                self.assertEqual(madeline_server.router_local(frase), [])

        esperadas = {"reproducir_musica_aeri", "control_aeri", "info_cancion"}
        for frase in (
            "pon música de Celeste",
            "ponme música lofi",
            "quiero escuchar Daft Punk",
        ):
            with self.subTest(tools_musica=frase):
                nombres = {t["function"]["name"] for t in madeline_server.tools_necesarias(frase)}
                self.assertTrue(esperadas <= nombres, nombres)
                self.assertNotIn("abrir_radio_musica", nombres)
                self.assertNotIn("control_multimedia", nombres)

        for frase_generica in (
            "pon música",
            "¿puedes poner música?",
            "¿quieres poner algo de música?",
            "Madeline, con algo de música",
            "pon música por favor",
        ):
            with self.subTest(router_generico=frase_generica):
                self.assertEqual(
                    madeline_server.router_local(frase_generica),
                    [("radio_musica", {})],
                )

        with (
            mock.patch.object(
                madeline_server.musica_aeri,
                "reproducir_musica_aeri",
                return_value="ok_aeri",
            ) as mock_aeri,
            mock.patch.object(madeline_server, "abrir_radio_musica") as mock_radio,
        ):
            res = madeline_server.ejecutar_comando_local("radio_musica", {})
        self.assertEqual(res, "ok_aeri")
        mock_aeri.assert_called_once_with("")
        mock_radio.assert_not_called()

    def test_limpieza_escenas_compuesto_y_deshacer_generico(self):
        import madeline_server
        from core.agente import requiere_modo_agente

        self.assertEqual(
            madeline_server.router_local("abre steam en modo juego"),
            [("activar_escena", {"escena": "modo juego", "cerrar_distracciones": False})],
        )
        self.assertEqual(
            madeline_server.router_local("Madeline, modo trabajo"),
            [("activar_escena", {"escena": "modo trabajo", "cerrar_distracciones": False})],
        )
        self.assertEqual(
            madeline_server.router_local("activa modo estudio y pon música lofi"),
            [],
        )

        nombres_compuesto = [
            t["function"]["name"]
            for t in madeline_server.tools_necesarias("activa modo estudio y pon música lofi")
        ]
        self.assertIn("activar_escena", nombres_compuesto)
        self.assertIn("reproducir_musica_aeri", nombres_compuesto)
        defs_compuesto = madeline_server.catalogo_tools.definiciones_llm(nombres_compuesto)
        self.assertTrue(
            requiere_modo_agente("activa modo estudio y pon música lofi", defs_compuesto)
        )

        nombres_cierre = {
            t["function"]["name"]
            for t in madeline_server.tools_necesarias("activa modo juego cerrando distracciones")
        }
        self.assertIn("activar_escena", nombres_cierre)
        self.assertNotIn("cerrar_aplicacion", nombres_cierre)
        self.assertNotIn("abrir_aplicacion", nombres_cierre)

        nombres_deshaz = {
            t["function"]["name"]
            for t in madeline_server.tools_necesarias("deshaz eso")
        }
        self.assertIn("deshacer_movimiento_archivo", nombres_deshaz)
        self.assertIn("deshacer_escena", nombres_deshaz)

        nombres_undo_escena = {
            t["function"]["name"]
            for t in madeline_server.tools_necesarias("deshacer escena")
        }
        self.assertIn("deshacer_escena", nombres_undo_escena)
        self.assertNotIn("buscar_archivos_recientes", nombres_undo_escena)
        self.assertNotIn("abrir_archivo", nombres_undo_escena)
        self.assertNotIn("mover_archivo", nombres_undo_escena)

        nombres_undo_archivo = {
            t["function"]["name"]
            for t in madeline_server.tools_necesarias("deshacer el movimiento del archivo")
        }
        self.assertIn("deshacer_movimiento_archivo", nombres_undo_archivo)
        self.assertNotIn("deshacer_escena", nombres_undo_archivo)

    def test_limpieza_archivos_contexto_y_sistema(self):
        import madeline_server

        self.assertEqual(
            madeline_server.router_local("búscame imágenes de mis descargas"),
            [],
        )
        self.assertEqual(
            madeline_server.router_local("búscame imágenes de gatos"),
            [("abrir_pestanas_busqueda", {"consulta": "gatos", "tipo": "imagenes"})],
        )

        nombres_desc = {
            t["function"]["name"]
            for t in madeline_server.tools_necesarias("busca mis imágenes descargadas")
        }
        self.assertIn("buscar_archivos_recientes", nombres_desc)
        self.assertNotIn("buscar_en_web", nombres_desc)
        self.assertNotIn("abrir_pestanas_busqueda", nombres_desc)

        nombres_mover_pdf = {
            t["function"]["name"]
            for t in madeline_server.tools_necesarias("mueve el archivo pdf")
        }
        self.assertNotIn("mover_ventana", nombres_mover_pdf)
        self.assertNotIn("cambiar_escritorio", nombres_mover_pdf)

        nombres_abrir_pdf = {
            t["function"]["name"]
            for t in madeline_server.tools_necesarias("abre el último pdf")
        }
        self.assertNotIn("abrir_aplicacion", nombres_abrir_pdf)

        nombres_ventana = {
            t["function"]["name"]
            for t in madeline_server.tools_necesarias("¿qué ventana tengo abierta?")
        }
        self.assertIn("leer_contexto_escritorio", nombres_ventana)
        self.assertNotIn("analizar_pantalla", nombres_ventana)
        self.assertNotIn("tomar_captura", nombres_ventana)
        self.assertNotIn("mover_ventana", nombres_ventana)
        self.assertNotIn("cambiar_escritorio", nombres_ventana)

        nombres_disco = {
            t["function"]["name"]
            for t in madeline_server.tools_necesarias("¿cuánto espacio queda en el disco?")
        }
        self.assertIn("estado_sistema", nombres_disco)

    def test_web_remix_prioriza_canciones_y_playlists_sobre_lyrics(self):
        payload_wr = {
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
                                                    "title": {"runs": [{"text": "Videos"}]},
                                                    "contents": [
                                                        {
                                                            "musicResponsiveListItemRenderer": {
                                                                "playlistItemData": {"videoId": "FAN_LYRIC11"},
                                                                "flexColumns": [
                                                                    {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Resurrections (Lyrics Sub Español)"}]}}},
                                                                    {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Fan Channel"}, {"text": " • "}, {"text": "9:39"}]}}},
                                                                ],
                                                            }
                                                        }
                                                    ],
                                                }
                                            },
                                            {
                                                "musicCardShelfRenderer": {
                                                    "header": {"musicCardShelfHeaderBasicRenderer": {"title": {"runs": [{"text": "Top result"}]}}},
                                                    "title": {"runs": [{"text": "Resurrections"}]},
                                                    "subtitle": {"runs": [{"text": "Canción"}, {"text": " • "}, {"text": "Lena Raine"}, {"text": " • "}, {"text": "9:39"}]},
                                                    "onTap": {"watchEndpoint": {"videoId": "OFF_SONG_01"}},
                                                }
                                            },
                                            {
                                                "musicShelfRenderer": {
                                                    "title": {"runs": [{"text": "Playlists"}]},
                                                    "contents": [
                                                        {
                                                            "musicResponsiveListItemRenderer": {
                                                                "navigationEndpoint": {"browseEndpoint": {"browseId": "VLPL_CELESTE_MIX01"}},
                                                                "flexColumns": [
                                                                    {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Celeste OST Mix"}]}}},
                                                                    {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Playlist"}, {"text": " • "}, {"text": "YouTube Music"}]}}},
                                                                ],
                                                            }
                                                        }
                                                    ],
                                                }
                                            },
                                            {
                                                "musicShelfRenderer": {
                                                    "title": {"runs": [{"text": "Canciones"}]},
                                                    "contents": [
                                                        {
                                                            "musicResponsiveListItemRenderer": {
                                                                "playlistItemData": {"videoId": "OFF_SONG_01"},
                                                                "flexColumns": [
                                                                    {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Resurrections"}]}}},
                                                                    {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Lena Raine"}, {"text": " • "}, {"text": "9:39"}]}}},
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

        res_cancion = musica_aeri._extraer_resultados_web_remix(payload_wr, 5, tipo="cancion")
        self.assertEqual(res_cancion[0]["video_id"], "OFF_SONG_01")
        self.assertEqual(res_cancion[0]["artist"], "Lena Raine")
        self.assertEqual(res_cancion[0]["url"], "https://music.youtube.com/watch?v=OFF_SONG_01")
        # Deduplicado y fan/lyrics queda último
        self.assertEqual([r["video_id"] for r in res_cancion].count("OFF_SONG_01"), 1)
        self.assertEqual(res_cancion[-1]["video_id"], "FAN_LYRIC11")

        res_playlist = musica_aeri._extraer_resultados_web_remix(payload_wr, 5, tipo="playlist")
        self.assertEqual(res_playlist[0]["playlist_id"], "VLPL_CELESTE_MIX01")
        self.assertEqual(res_playlist[0]["url"], "https://music.youtube.com/browse/VLPL_CELESTE_MIX01")

    def test_volumen_aeri_sin_pamixer_stream_y_guarda_router(self):
        import madeline_server
        from services import audio

        # El router local NO debe capturar órdenes de volumen que mencionen apps
        self.assertEqual(madeline_server.router_local("baja el volumen de aeri"), [])
        self.assertEqual(madeline_server.router_local("sube el volumen de spotify"), [])
        self.assertEqual(madeline_server.router_local("mutea aeri"), [])
        self.assertEqual(madeline_server.router_local("silencia discord"), [])
        # Volumen global sigue funcionando
        self.assertEqual(
            madeline_server.router_local("baja el volumen al 30"),
            [("volumen", {"accion": "setear", "porcentaje": 30})],
        )

        # tools_necesarias (Groq) descarta ajustar_volumen cuando hay Aeri/musica_aeri + volumen
        nombres_aeri_vol = {
            t["function"]["name"]
            for t in madeline_server.tools_necesarias("baja el volumen de aeri")
        }
        self.assertIn("control_aeri", nombres_aeri_vol)
        self.assertNotIn("ajustar_volumen", nombres_aeri_vol)

        # services.audio nunca llama pamixer --stream
        with mock.patch("services.audio.subprocess.run") as mock_run:
            with mock.patch.object(musica_aeri, "ejecutar_comando_aeri") as mock_aeri:
                mock_aeri.return_value = musica_aeri.Resultado(
                    ok=True, mensaje="OK", estado=EstadoResultado.SUCCESS
                )
                audio.ajustar_volumen("setear", porcentaje=40, aplicacion="aeri")
                mock_aeri.assert_called_once_with("set_volume", valor=40)
            mock_run.assert_not_called()

            res_vlc = audio.ajustar_volumen("bajar", porcentaje=10, aplicacion="vlc")
            self.assertIn("vlc", res_vlc)
            mock_run.assert_not_called()

    def test_estado_sistema_incluye_raiz_y_discos_en_agente(self):
        import madeline_server
        from core.agente import TOOLS_AGENTICAS
        from services import system

        self.assertIn("estado_sistema", TOOLS_AGENTICAS)
        self.assertEqual(
            madeline_server.router_local("¿cuánto espacio libre queda en el disco?"),
            [],
        )
        self.assertEqual(
            madeline_server.router_local("estado del sistema y perfil de juego"),
            [],
        )

        uso_fake = SimpleNamespace(total=120 * 1024 ** 3, used=77 * 1024 ** 3, free=43 * 1024 ** 3)
        with mock.patch("services.archivos.obtener_raices_autorizadas", return_value=()):
            det = system.estado_sistema_detallado(
                sensores_fn=lambda: {
                    "ram_usada": 4096, "ram_total": 16384,
                    "cpu_uso": 12.0, "cpu_temp": 55, "gpu_uso": None, "gpu_temp": None,
                },
                disk_usage_fn=lambda _: uso_fake,
            )
        self.assertTrue(any(d["ruta"] == "/" for d in det["discos"]))

        with mock.patch.object(
            madeline_server,
            "leer_sensores",
            return_value={
                "ram_usada": 4096, "ram_total": 16384,
                "cpu_uso": 10.0, "cpu_temp": 50, "gpu_uso": None, "gpu_temp": None,
            },
        ), mock.patch.object(
            madeline_server,
            "estado_sistema_detallado",
            return_value={
                "sensores": {},
                "discos": [{"ruta": "/", "libre_gb": 42.5, "total_gb": 120.0, "usado_pct": 64.6}],
                "recursos": {"perfil_activo": "NORMAL", "en_juego": False},
            },
        ):
            res_est = madeline_server.estado_sistema()
        self.assertTrue(res_est.ok)
        self.assertIn("Discos: / con 42,5 gigas libres de 120,0.", res_est.mensaje)

    def test_router_local_cierra_bypass_f01_y_protege_archivos(self):
        import madeline_server

        madeline_server.memoria_contexto["confirmacion_pendiente"] = None
        self.assertEqual(
            madeline_server.router_local("cierra todo"),
            [("confirmar_accion", {"comando": "cerrar_todo"})],
        )
        self.assertEqual(madeline_server.router_local("sí"), [("cerrar_todo", {})])

        madeline_server.memoria_contexto["confirmacion_pendiente"] = None
        self.assertEqual(
            madeline_server.router_local("cierra steam y discord"),
            [("confirmar_accion", {"comando": "cerrar_aplicacion", "apps": ["steam", "discord"]})],
        )
        self.assertEqual(
            madeline_server.router_local("sí"),
            [("cerrar_aplicacion", {"apps": ["steam", "discord"]})],
        )

        # Ejecutar confirmar_accion y cerrar_aplicacion multi-app
        msg_conf = madeline_server.ejecutar_comando_local(
            "confirmar_accion",
            {"comando": "cerrar_aplicacion", "apps": ["steam", "discord"]},
        )
        self.assertIn("steam, discord", msg_conf)
        with mock.patch.object(
            madeline_server,
            "cerrar_aplicacion",
            side_effect=lambda app_name: f"Cerrada {app_name}",
        ) as mock_cerrar:
            res_multi = madeline_server.ejecutar_comando_local(
                "cerrar_aplicacion",
                {"apps": ["steam", "discord"]},
            )
        self.assertTrue(res_multi.ok)
        self.assertEqual(res_multi.evidencia["cerradas"], ["steam", "discord"])
        self.assertEqual(mock_cerrar.call_count, 2)

        # Frases de archivos no disparan abrir_aplicacion / mover_ventana / cambiar_escritorio
        self.assertEqual(madeline_server.router_local("abre el último pdf"), [])
        self.assertEqual(madeline_server.router_local("mueve el archivo pdf"), [])
        self.assertEqual(madeline_server.router_local("abre archivos recientes"), [])
        # Pero abrir el explorador o mover ventana explícita sí funcionan
        self.assertEqual(
            madeline_server.router_local("abre el explorador de archivos"),
            [("abrir_aplicacion", {"app_name": "explorador de archivos"})],
        )
        # Palabras protegidas no se corrompen
        for palabra in ("archivo", "archivos", "minecraft", "disco", "discos", "escena", "aeri"):
            self.assertEqual(madeline_server.normalizar_terminos(palabra), palabra)

        # Conflicto "abre steam y cierra steam" no deja confirmacion_pendiente colgada
        from core.conversacion import FaseConversacional

        madeline_server.gestor_estado_conversacional.reiniciar_todo()
        with mock.patch.object(madeline_server, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)):
            asyncio.run(
                madeline_server.procesar_mensaje(
                    madeline_server.ChatRequest(message="abre steam y cierra steam"),
                    origen="pc",
                )
            )
        self.assertIsNone(madeline_server.memoria_contexto["confirmacion_pendiente"])
        self.assertEqual(
            madeline_server.gestor_estado_conversacional.obtener_instantanea("pc").fase,
            FaseConversacional.ESPERANDO_DESAMBIGUACION,
        )
        madeline_server.gestor_estado_conversacional.reiniciar_todo()

    def test_catalogo_estable_gemini_35_tools_y_routing_fast_vs_agent(self):
        import madeline_server
        from core.agente import requiere_modo_agente
        from services.llm import LLMToolDefinition

        cat = madeline_server.catalogo_unificado_gemini()
        nombres = [t["function"]["name"] for t in cat]
        self.assertEqual(len(cat), 38)
        self.assertEqual(nombres, sorted(nombres))
        self.assertNotIn("abrir_radio_musica", nombres)
        self.assertNotIn("control_multimedia", nombres)
        self.assertNotIn("actualizar_sistema", nombres)
        self.assertNotIn("buscar_en_web", nombres)

        # Schema acotado en CatalogoTools sin mutar ms.tools (26 tools)
        self.assertEqual(len(madeline_server.tools), 26)
        spec_vol = next(t for t in cat if t["function"]["name"] == "ajustar_volumen")
        self.assertNotIn("aplicacion", spec_vol["function"]["parameters"]["properties"])
        orig_vol = next(t for t in madeline_server.tools if t["function"]["name"] == "ajustar_volumen")
        self.assertIn("aplicacion", orig_vol["function"]["parameters"]["properties"])

        # resolver_tools_para_proveedor
        prov_gemini = SimpleNamespace(nombre="gemini")
        prov_groq = SimpleNamespace(nombre="groq")
        self.assertEqual(
            len(madeline_server.resolver_tools_para_proveedor(prov_gemini, "pon música de celeste")),
            38,
        )
        self.assertEqual(
            madeline_server.resolver_tools_para_proveedor(prov_gemini, "¿qué es flutter?"),
            [],
        )
        self.assertEqual(
            madeline_server.resolver_tools_para_proveedor(prov_gemini, "no abras steam"),
            [],
        )
        self.assertLess(
            len(madeline_server.resolver_tools_para_proveedor(prov_groq, "pon música de celeste")),
            38,
        )

        # FAST vs AGENT con catálogo completo
        defs_cat = [
            LLMToolDefinition(
                nombre=t["function"]["name"],
                descripcion=t["function"].get("description", ""),
                parametros=t["function"].get("parameters", {}),
            )
            for t in cat
        ]
        # Turno simple (solo clima / charla) con catálogo completo -> FAST
        self.assertFalse(
            requiere_modo_agente(
                "¿qué tiempo hará mañana en santiago?",
                defs_cat,
                catalogo_completo=True,
                tools_tema=madeline_server.tools_necesarias("¿qué tiempo hará mañana en santiago?"),
            )
        )
        # Turno simple de búsqueda de archivo con catálogo completo -> FAST
        self.assertFalse(
            requiere_modo_agente(
                "busca mi pdf de redes",
                defs_cat,
                catalogo_completo=True,
                tools_tema=madeline_server.tools_necesarias("busca mi pdf de redes"),
            )
        )
        # Consulta simple con palabra "más reciente" -> FAST
        self.assertFalse(
            requiere_modo_agente(
                "dime el más reciente",
                defs_cat,
                catalogo_completo=True,
                tools_tema=[],
            )
        )
        # Acción sobre búsqueda aún no resuelta -> AGENT
        self.assertTrue(
            requiere_modo_agente(
                "abre el último pdf descargado",
                defs_cat,
                catalogo_completo=True,
                tools_tema=madeline_server.tools_necesarias("abre el último pdf descargado"),
            )
        )
        # 2 familias distintas en tools_tema -> AGENT
        self.assertTrue(
            requiere_modo_agente(
                "revisa mi PC y musica",
                defs_cat,
                catalogo_completo=True,
                tools_tema=["estado_sistema", "reproducir_musica_aeri"],
            )
        )
        # Turno compuesto -> AGENT
        self.assertTrue(
            requiere_modo_agente(
                "consulta el clima y luego dime qué hago",
                defs_cat,
                catalogo_completo=True,
                tools_tema=[],
            )
        )


if __name__ == "__main__":
    unittest.main()
