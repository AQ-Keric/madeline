"""Tests unitarios y de integración aislados para Stage 6 — U-6.2 (portapapeles y audio PipeWire)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
SERVER_DIR = ROOT_DIR / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from core.agente import TOOLS_AGENTICAS  # noqa: E402
from core.conversacion import (  # noqa: E402
    COMANDOS_CONTROL_CONFIRMACION,
    COMANDOS_INFORMATIVOS,
    COMANDOS_OPERATIVOS,
)
from resultado import EstadoResultado, Resultado  # noqa: E402
from services import audio, contexto_escritorio, musica_aeri  # noqa: E402
from tools.catalogo import NivelPermiso  # noqa: E402


_PACTL_JSON_SAMPLE = json.dumps([
    {
        "name": "alsa_output.pci-0000_00_1f.3.analog-stereo",
        "description": "Built-in Audio Analog Stereo Speaker",
        "state": "RUNNING",
        "active_port": "analog-output-speaker",
        "properties": {
            "object.id": 47,
            "device.form_factor": "speaker",
            "device.bus": "pci",
        },
    },
    {
        "name": "bluez_output.7C_7B_BF_B3_3E_7D.1",
        "description": "Galaxy Buds Headphones",
        "state": "IDLE",
        "active_port": "headphone-output",
        "properties": {
            "object.id": 62,
            "device.form_factor": "headset",
            "device.bus": "bluetooth",
        },
    },
    {
        "name": "alsa_output.pci-0000_01_00.1.hdmi-stereo",
        "description": "NVIDIA HDMI Output",
        "state": "SUSPENDED",
        "active_port": "hdmi-output-0",
        "properties": {
            "object.id": 55,
            "device.form_factor": "",
            "device.bus": "pci",
        },
    },
])


class TestU62EntornoAudioPortapapeles(unittest.TestCase):
    """Suite aislada de portapapeles Wayland y audio PipeWire (0 subprocesos reales, 0 red)."""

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
        self._log_sin_tema_patch.stop()
        self._log_conv_patch.stop()
        self._env_patch.stop()
        self._tmpdir.cleanup()

    # ------------------------------------------------------------
    # 1. Lectura de selección primaria (wl-paste --primary)
    # ------------------------------------------------------------

    def test_seleccion_primaria_mime_timeout_y_etiquetado(self):
        cmds: list[list[str]] = []

        def _runner_ok(cmd, **kwargs):
            cmds.append(list(cmd))
            if "--list-types" in cmd:
                return SimpleNamespace(returncode=0, stdout="image/png\ntext/plain;charset=utf-8\n")
            if "--primary" in cmd:
                return SimpleNamespace(returncode=0, stdout="texto subrayado")
            return SimpleNamespace(returncode=0, stdout="texto portapapeles")

        res_prim = contexto_escritorio.leer_portapapeles(
            max_chars=50, fuente="primaria", runner=_runner_ok
        )
        self.assertTrue(res_prim["disponible"])
        self.assertEqual(res_prim["fuente"], "seleccion_primaria")
        self.assertEqual(res_prim["texto"], "texto subrayado")
        self.assertIn(["wl-paste", "--primary", "--list-types"], cmds)
        self.assertIn(
            ["wl-paste", "--primary", "--no-newline", "--type", "text/plain;charset=utf-8"],
            cmds,
        )

        # MIME no textual
        def _runner_bin(cmd, **kwargs):
            return SimpleNamespace(returncode=0, stdout="image/png\napplication/octet-stream\n")

        res_bin = contexto_escritorio.leer_portapapeles(fuente="seleccion_primaria", runner=_runner_bin)
        self.assertFalse(res_bin["disponible"])
        self.assertEqual(res_bin["fuente"], "seleccion_primaria")
        self.assertEqual(res_bin["motivo"], "contenido_no_textual")

        # Timeout
        def _runner_to(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=1.5)

        res_to = contexto_escritorio.leer_portapapeles(fuente="primaria", runner=_runner_to)
        self.assertFalse(res_to["disponible"])
        self.assertEqual(res_to["fuente"], "seleccion_primaria")
        self.assertEqual(res_to["motivo"], "timeout")

        # Etiquetado separado en leer_contexto_escritorio
        res_ctx = contexto_escritorio.leer_contexto_escritorio(
            incluir_portapapeles=True,
            incluir_seleccion_primaria=True,
            ventana_fn=lambda: {"class": "code", "title": "main.py", "workspace": {"id": 2}},
            runner=_runner_ok,
        )
        self.assertTrue(res_ctx.ok)
        self.assertIn("Portapapeles: texto portapapeles", res_ctx.mensaje)
        self.assertIn("Selección primaria: texto subrayado", res_ctx.mensaje)
        self.assertEqual(res_ctx.evidencia["portapapeles"]["fuente"], "portapapeles")
        self.assertEqual(res_ctx.evidencia["seleccion_primaria"]["fuente"], "seleccion_primaria")

    # ------------------------------------------------------------
    # 2. Escritura segura copiar_al_portapapeles (wl-copy vía stdin)
    # ------------------------------------------------------------

    def test_copiar_al_portapapeles_seguridad_stdin_limites_y_postcondicion(self):
        import madeline_server

        llamadas: list[tuple[list[str], dict[str, Any]]] = []

        def _runner_copy(cmd, **kwargs):
            llamadas.append((list(cmd), dict(kwargs)))
            return SimpleNamespace(returncode=0)

        texto_flag = "--clear -p hola"
        res_ok = contexto_escritorio.copiar_al_portapapeles(
            texto_flag,
            primaria=True,
            verificar=True,
            runner=_runner_copy,
            verificador_fn=lambda **kw: {"disponible": True, "texto": texto_flag},
        )
        self.assertTrue(res_ok.ok)
        self.assertIs(res_ok.evidencia["verificado"], True)
        self.assertEqual(res_ok.evidencia["fuente"], "seleccion_primaria")
        self.assertNotIn(texto_flag, res_ok.mensaje)
        self.assertIn("selección primaria", res_ok.mensaje)
        self.assertEqual(len(llamadas), 1)
        cmd_ejec, kw_ejec = llamadas[0]
        self.assertEqual(cmd_ejec, ["wl-copy", "--type", "text/plain;charset=utf-8", "--primary"])
        self.assertNotIn(texto_flag, cmd_ejec)
        self.assertEqual(kw_ejec["input"], texto_flag.encode("utf-8"))
        self.assertEqual(kw_ejec["stdout"], subprocess.DEVNULL)
        self.assertEqual(kw_ejec["stderr"], subprocess.DEVNULL)
        self.assertIs(kw_ejec["shell"], False)
        self.assertNotIn("capture_output", kw_ejec)
        self.assertNotIn("wtype", cmd_ejec)
        self.assertNotIn("ydotool", cmd_ejec)

        # Postcondición fallida (contenido distinto)
        res_mismatch = contexto_escritorio.copiar_al_portapapeles(
            "secreto",
            verificar=True,
            runner=_runner_copy,
            verificador_fn=lambda **kw: {"disponible": True, "texto": "otro"},
        )
        self.assertFalse(res_mismatch.ok)
        self.assertIs(res_mismatch.evidencia["verificado"], False)

        # Rechazos: vacío, byte nulo, excede chars/bytes, timeout
        self.assertFalse(contexto_escritorio.copiar_al_portapapeles("   ", runner=_runner_copy).ok)
        self.assertFalse(contexto_escritorio.copiar_al_portapapeles("a\x00b", runner=_runner_copy).ok)
        self.assertFalse(
            contexto_escritorio.copiar_al_portapapeles(
                "x" * (contexto_escritorio.MAX_CHARS_COPIAR_PORTAPAPELES + 1),
                runner=_runner_copy,
            ).ok
        )
        res_max_bytes = contexto_escritorio.copiar_al_portapapeles(
            "🚀" * 4500,
            runner=_runner_copy,
        )
        self.assertFalse(res_max_bytes.ok)
        self.assertEqual(res_max_bytes.evidencia.get("error"), "excede_max_bytes")

        # Verificación real vía runner (sin verificador_fn): sin \n, con \n final, 2500 chars (>2000) y wl-paste ausente
        almacen: list[str] = []

        def _runner_copy_y_paste(cmd, **kwargs):
            if cmd[0] == "wl-copy":
                almacen[:] = [kwargs["input"].decode("utf-8")]
                return SimpleNamespace(returncode=0)
            if cmd[0] == "wl-paste":
                if "--list-types" in cmd:
                    return SimpleNamespace(returncode=0, stdout="text/plain;charset=utf-8\n")
                self.assertIn("--no-newline", cmd)
                return SimpleNamespace(returncode=0, stdout=almacen[0])
            return SimpleNamespace(returncode=1, stdout="")

        res_sin_nl = contexto_escritorio.copiar_al_portapapeles(
            "hola mundo",
            verificar=True,
            runner=_runner_copy_y_paste,
        )
        self.assertTrue(res_sin_nl.ok)
        self.assertIs(res_sin_nl.evidencia["verificado"], True)

        res_nl = contexto_escritorio.copiar_al_portapapeles(
            "linea 1\nlinea 2\n",
            verificar=True,
            runner=_runner_copy_y_paste,
        )
        self.assertTrue(res_nl.ok)
        self.assertIs(res_nl.evidencia["verificado"], True)

        texto_2500 = "a" * 2500
        res_2500 = contexto_escritorio.copiar_al_portapapeles(
            texto_2500,
            verificar=True,
            runner=_runner_copy_y_paste,
        )
        self.assertTrue(res_2500.ok)
        self.assertIs(res_2500.evidencia["verificado"], True)

        def _runner_sin_paste(cmd, **kwargs):
            if cmd[0] == "wl-copy":
                return SimpleNamespace(returncode=0)
            return SimpleNamespace(returncode=1, stdout="")

        res_sin_ver = contexto_escritorio.copiar_al_portapapeles(
            "hola",
            verificar=True,
            runner=_runner_sin_paste,
        )
        self.assertTrue(res_sin_ver.ok)
        self.assertIs(res_sin_ver.evidencia["verificado"], False)
        self.assertIn("sin verificación", res_sin_ver.mensaje)

        # Fuente inválida en leer_portapapeles
        res_f_inv = contexto_escritorio.leer_portapapeles(fuente="primary", runner=_runner_copy_y_paste)
        self.assertFalse(res_f_inv["disponible"])
        self.assertEqual(res_f_inv["motivo"], "fuente_invalida")

        def _runner_to(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=2.0)

        res_to = contexto_escritorio.copiar_al_portapapeles("hola", runner=_runner_to)
        self.assertFalse(res_to.ok)
        self.assertEqual(res_to.evidencia["error"], "timeout")

        # Permiso REVERSIBLE en CatalogoTools
        spec = madeline_server.catalogo_tools.obtener("copiar_al_portapapeles")
        self.assertEqual(spec.nivel_permiso, NivelPermiso.REVERSIBLE)

    # ------------------------------------------------------------
    # 3. Descubrimiento dinámico de sinks (JSON -> short -> wpctl)
    # ------------------------------------------------------------

    def test_listar_salidas_audio_json_short_y_wpctl(self):
        # 1) pactl JSON
        def _runner_json(cmd, **kwargs):
            if cmd[:4] == ["pactl", "-f", "json", "list"]:
                return SimpleNamespace(returncode=0, stdout=_PACTL_JSON_SAMPLE)
            if cmd == ["pactl", "get-default-sink"]:
                return SimpleNamespace(returncode=0, stdout="alsa_output.pci-0000_00_1f.3.analog-stereo\n")
            return SimpleNamespace(returncode=1, stdout="")

        res_j = audio.listar_salidas_audio(runner=_runner_json)
        self.assertTrue(res_j.ok)
        self.assertEqual(res_j.evidencia["fuente"], "pactl_json")
        self.assertEqual(len(res_j.evidencia["salidas"]), 3)
        self.assertEqual(res_j.evidencia["salidas"][1]["id"], "62")
        self.assertIs(res_j.evidencia["salidas"][0]["por_defecto"], True)

        # 2) Fallback pactl list short sinks
        def _runner_short(cmd, **kwargs):
            if cmd[:4] == ["pactl", "-f", "json", "list"]:
                return SimpleNamespace(returncode=1, stdout="")
            if cmd == ["pactl", "list", "short", "sinks"]:
                return SimpleNamespace(
                    returncode=0,
                    stdout="47\talsa_output.speaker\tPipeWire\ts32le\tRUNNING\n",
                )
            if cmd == ["pactl", "get-default-sink"]:
                return SimpleNamespace(returncode=0, stdout="alsa_output.speaker\n")
            return SimpleNamespace(returncode=1, stdout="")

        res_s = audio.listar_salidas_audio(runner=_runner_short)
        self.assertTrue(res_s.ok)
        self.assertEqual(res_s.evidencia["fuente"], "pactl_short")
        self.assertEqual(res_s.evidencia["salidas"][0]["id"], "47")

        # 3) Fallback wpctl status
        wpctl_txt = (
            "Audio\n"
            " ├─ Sinks:\n"
            " │  * 47. Built-in Audio Analog Stereo [vol: 0.65]\n"
            " │    62. Galaxy Buds Headphones [vol: 0.40]\n"
            " ├─ Sources:\n"
            " │  * 50. Built-in Mic [vol: 0.80]\n"
        )

        def _runner_wpctl(cmd, **kwargs):
            if cmd[0] == "pactl":
                return SimpleNamespace(returncode=1, stdout="")
            return SimpleNamespace(returncode=0, stdout=wpctl_txt)

        res_w = audio.listar_salidas_audio(runner=_runner_wpctl)
        self.assertTrue(res_w.ok)
        self.assertEqual(res_w.evidencia["fuente"], "wpctl_status")
        self.assertEqual(len(res_w.evidencia["salidas"]), 2)
        self.assertEqual(res_w.evidencia["salida_actual"], "47")

    # ------------------------------------------------------------
    # 4. cambiar_salida_audio (aliases, env, ambigüedad, wpctl/pactl, postcondición)
    # ------------------------------------------------------------

    def test_cambiar_salida_audio_aliases_env_ambiguedad_y_postcondicion(self):
        activo = ["alsa_output.pci-0000_00_1f.3.analog-stereo"]
        ejecutados: list[list[str]] = []

        def _runner_ok(cmd, **kwargs):
            ejecutados.append(list(cmd))
            if cmd[:4] == ["pactl", "-f", "json", "list"]:
                return SimpleNamespace(returncode=0, stdout=_PACTL_JSON_SAMPLE)
            if cmd == ["pactl", "get-default-sink"]:
                return SimpleNamespace(returncode=0, stdout=activo[0] + "\n")
            if cmd == ["wpctl", "set-default", "62"]:
                activo[0] = "bluez_output.7C_7B_BF_B3_3E_7D.1"
                return SimpleNamespace(returncode=0, stdout="")
            if cmd == ["pactl", "set-default-sink", "alsa_output.pci-0000_01_00.1.hdmi-stereo"]:
                activo[0] = "alsa_output.pci-0000_01_00.1.hdmi-stereo"
                return SimpleNamespace(returncode=0, stdout="")
            return SimpleNamespace(returncode=1, stdout="")

        res_aud = audio.cambiar_salida_audio("audífonos", runner=_runner_ok, env_fn=lambda _: "")
        self.assertTrue(res_aud.ok)
        self.assertIs(res_aud.evidencia["verificado"], True)
        self.assertEqual(res_aud.evidencia["metodo"], "wpctl")
        self.assertIn(["wpctl", "set-default", "62"], ejecutados)

        # Fallback pactl set-default-sink cuando wpctl no está disponible
        def _which_sin_wpctl(binario: str):
            return "/usr/bin/pactl" if binario == "pactl" else None

        res_hdmi = audio.cambiar_salida_audio(
            "hdmi",
            runner=_runner_ok,
            which_fn=_which_sin_wpctl,
            env_fn=lambda k: "alsa_output.pci-0000_01_00.1.hdmi-stereo" if k == "MADELINE_AUDIO_SINK_HDMI" else None,
        )
        self.assertTrue(res_hdmi.ok)
        self.assertEqual(res_hdmi.evidencia["metodo"], "pactl")

        # pactl_short marca fuente_id=pulse_index y usa pactl set-default-sink (no wpctl set-default)
        cmds_short: list[list[str]] = []
        activo_short = ["alsa_output.old"]

        def _runner_short_set(cmd, **kwargs):
            cmds_short.append(list(cmd))
            if cmd[:4] == ["pactl", "-f", "json", "list"]:
                return SimpleNamespace(returncode=1, stdout="")
            if cmd == ["pactl", "list", "short", "sinks"]:
                return SimpleNamespace(
                    returncode=0,
                    stdout="99\tbluez_output.buds\tPipeWire\ts32le\tIDLE\n",
                )
            if cmd == ["pactl", "get-default-sink"]:
                return SimpleNamespace(returncode=0, stdout=activo_short[0] + "\n")
            if cmd == ["pactl", "set-default-sink", "bluez_output.buds"]:
                activo_short[0] = "bluez_output.buds"
                return SimpleNamespace(returncode=0, stdout="")
            return SimpleNamespace(returncode=1, stdout="")

        res_ps = audio.cambiar_salida_audio("audífonos", runner=_runner_short_set, env_fn=lambda _: "")
        self.assertTrue(res_ps.ok)
        self.assertEqual(res_ps.evidencia["metodo"], "pactl")
        self.assertNotIn(["wpctl", "set-default", "99"], cmds_short)
        self.assertIn(["pactl", "set-default-sink", "bluez_output.buds"], cmds_short)

        # Postcondición con pactl get-default-sink desfasado pero wpctl status ya actualizado
        def _runner_wp_post(cmd, **kwargs):
            if cmd[:4] == ["pactl", "-f", "json", "list"]:
                return SimpleNamespace(returncode=0, stdout=_PACTL_JSON_SAMPLE)
            if cmd == ["pactl", "get-default-sink"]:
                return SimpleNamespace(returncode=0, stdout="alsa_output.pci-0000_00_1f.3.analog-stereo\n")
            if cmd == ["wpctl", "set-default", "62"]:
                return SimpleNamespace(returncode=0, stdout="")
            if cmd == ["wpctl", "status"]:
                return SimpleNamespace(
                    returncode=0,
                    stdout=(
                        "Audio\n"
                        " ├─ Sinks:\n"
                        " │    47. Built-in Audio Analog Stereo Speaker [vol: 0.65]\n"
                        " │  * 62. Galaxy Buds Headphones [vol: 1.00 MUTED]\n"
                        " └─ Sink endpoints:\n"
                    ),
                )
            return SimpleNamespace(returncode=1, stdout="")

        res_wp_post = audio.cambiar_salida_audio("audífonos", runner=_runner_wp_post, env_fn=lambda _: "")
        self.assertTrue(res_wp_post.ok)
        self.assertIs(res_wp_post.evidencia["verificado"], True)

        # wpctl status con [vol: 1.00 MUTED] y └─ Sink endpoints:
        salidas_wp_edge, def_wp_edge = audio._parsear_salida_wpctl_sinks(
            "Audio\n"
            " ├─ Sinks:\n"
            " │  * 62. Galaxy Buds Headphones [vol: 1.00 MUTED]\n"
            " └─ Sink endpoints:\n"
            "      99. Ignorado\n"
        )
        self.assertEqual(len(salidas_wp_edge), 1)
        self.assertEqual(def_wp_edge, "62")
        self.assertEqual(salidas_wp_edge[0]["fuente_id"], "pipewire")

        # Rechazo de destino inválido que inicia con '-'
        self.assertFalse(audio.cambiar_salida_audio("--evil", runner=_runner_ok, env_fn=lambda _: "").ok)

        # Ambigüedad (>1 salida para mismo alias)
        sinks_amb = json.dumps([
            {"name": "bluez.a", "description": "Headset A", "properties": {"object.id": 10, "device.form_factor": "headset"}},
            {"name": "bluez.b", "description": "Headset B", "properties": {"object.id": 11, "device.form_factor": "headset"}},
        ])

        def _runner_amb(cmd, **kwargs):
            if cmd[:4] == ["pactl", "-f", "json", "list"]:
                return SimpleNamespace(returncode=0, stdout=sinks_amb)
            return SimpleNamespace(returncode=0, stdout="bluez.a\n")

        res_amb = audio.cambiar_salida_audio("audífonos", runner=_runner_amb, env_fn=lambda _: "")
        self.assertFalse(res_amb.ok)
        self.assertIs(res_amb.evidencia.get("ambiguo"), True)
        self.assertEqual(len(res_amb.evidencia["opciones"]), 2)

        # Postcondición fallida (el sink activo no cambia)
        def _runner_no_cambia(cmd, **kwargs):
            if cmd[:4] == ["pactl", "-f", "json", "list"]:
                return SimpleNamespace(returncode=0, stdout=_PACTL_JSON_SAMPLE)
            if cmd == ["pactl", "get-default-sink"]:
                return SimpleNamespace(returncode=0, stdout="alsa_output.pci-0000_00_1f.3.analog-stereo\n")
            return SimpleNamespace(returncode=0, stdout="")

        res_no = audio.cambiar_salida_audio("audífonos", runner=_runner_no_cambia, env_fn=lambda _: "")
        self.assertFalse(res_no.ok)
        self.assertIs(res_no.evidencia["verificado"], False)

    # ------------------------------------------------------------
    # 5. controlar_microfono (estado, mutear, desmutear, postcondición)
    # ------------------------------------------------------------

    def test_controlar_microfono_estado_mute_unmute_y_fallos(self):
        muteado = [False]

        def _runner_mic(cmd, **kwargs):
            if cmd == ["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"]:
                suf = " [MUTED]" if muteado[0] else ""
                return SimpleNamespace(returncode=0, stdout=f"Volume: 0.75{suf}\n")
            if cmd == ["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "1"]:
                muteado[0] = True
                return SimpleNamespace(returncode=0, stdout="")
            if cmd == ["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "0"]:
                muteado[0] = False
                return SimpleNamespace(returncode=0, stdout="")
            return SimpleNamespace(returncode=1, stdout="")

        res_est = audio.controlar_microfono("estado", runner=_runner_mic)
        self.assertTrue(res_est.ok)
        self.assertIs(res_est.evidencia["muteado"], False)
        self.assertEqual(res_est.evidencia["volumen_pct"], 75)

        res_m = audio.controlar_microfono("mutear", runner=_runner_mic)
        self.assertTrue(res_m.ok)
        self.assertIs(res_m.evidencia["muteado"], True)

        res_d = audio.controlar_microfono("desmutear", runner=_runner_mic)
        self.assertTrue(res_d.ok)
        self.assertIs(res_d.evidencia["muteado"], False)

        # Postcondición fallida
        def _runner_mic_fail(cmd, **kwargs):
            if cmd == ["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"]:
                return SimpleNamespace(returncode=0, stdout="Volume: 0.75\n")
            return SimpleNamespace(returncode=0, stdout="")

        res_mf = audio.controlar_microfono("mutear", runner=_runner_mic_fail)
        self.assertFalse(res_mf.ok)
        self.assertIs(res_mf.evidencia["verificado"], False)

        # Acción inválida
        self.assertFalse(audio.controlar_microfono("explotar", runner=_runner_mic).ok)

        # Casos borde de salida wpctl: 0.00 [MUTED], 1.25 y salida inesperada
        res_m0 = audio.controlar_microfono(
            "estado",
            runner=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="Volume: 0.00 [MUTED]\n"),
        )
        self.assertTrue(res_m0.ok)
        self.assertIs(res_m0.evidencia["muteado"], True)
        self.assertEqual(res_m0.evidencia["volumen_pct"], 0)

        res_m125 = audio.controlar_microfono(
            "estado",
            runner=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="Volume: 1.25\n"),
        )
        self.assertTrue(res_m125.ok)
        self.assertIs(res_m125.evidencia["muteado"], False)
        self.assertEqual(res_m125.evidencia["volumen_pct"], 125)

        res_minv = audio.controlar_microfono(
            "estado",
            runner=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="salida inesperada\n"),
        )
        self.assertFalse(res_minv.ok)

    # ------------------------------------------------------------
    # 6. No-regresión de Aeri en audio.py
    # ------------------------------------------------------------

    def test_no_regresion_aeri_en_audio(self):
        with (
            mock.patch.object(audio.subprocess, "run") as mock_run,
            mock.patch.object(
                musica_aeri,
                "ejecutar_comando_aeri",
                return_value=Resultado(ok=True, mensaje="OK", estado=EstadoResultado.SUCCESS),
            ) as mock_aeri,
        ):
            res = audio.ajustar_volumen("setear", porcentaje=42, aplicacion="aeri")
        self.assertTrue(res.ok)
        mock_aeri.assert_called_once_with("set_volume", valor=42)
        mock_run.assert_not_called()

    # ------------------------------------------------------------
    # 7. Catálogo, conteos (37 / 55), TOOLS_AGENTICAS y enrutamiento natural
    # ------------------------------------------------------------

    def test_catalogo_conteos_y_enrutamiento_natural_u62(self):
        import madeline_server

        cat = madeline_server.catalogo_unificado_gemini()
        nombres_cat = {t["function"]["name"] for t in cat}
        self.assertEqual(len(cat), 37)
        self.assertEqual(len(madeline_server.tools), 26)
        self.assertEqual(
            len(COMANDOS_CONTROL_CONFIRMACION | COMANDOS_INFORMATIVOS | COMANDOS_OPERATIVOS),
            55,
        )
        for tool in ("copiar_al_portapapeles", "listar_salidas_audio", "cambiar_salida_audio", "controlar_microfono"):
            self.assertIn(tool, nombres_cat)
            self.assertIn(tool, TOOLS_AGENTICAS)

        def nombres(frase: str) -> set[str]:
            return {t["function"]["name"] for t in madeline_server.tools_necesarias(frase)}

        self.assertIn("copiar_al_portapapeles", nombres("copia esto al portapapeles"))
        self.assertIn("leer_contexto_escritorio", nombres("lee lo que subrayé"))

        t_aud = nombres("pasa el audio a los audífonos")
        self.assertIn("cambiar_salida_audio", t_aud)
        self.assertNotIn("conectar_bluetooth", t_aud)
        self.assertNotIn("buscar_archivos_recientes", t_aud)
        self.assertNotIn("abrir_archivo", t_aud)

        t_mis_aud = nombres("pon el audio a mis audífonos")
        self.assertIn("cambiar_salida_audio", t_mis_aud)
        self.assertNotIn("conectar_bluetooth", t_mis_aud)

        t_par = nombres("pon los parlantes")
        self.assertIn("cambiar_salida_audio", t_par)
        self.assertNotIn("conectar_bluetooth", t_par)

        t_mic = nombres("mutea el micrófono")
        self.assertIn("controlar_microfono", t_mic)
        self.assertNotIn("ajustar_volumen", t_mic)

        t_mic_est = nombres("¿está muteado el micrófono?")
        self.assertIn("controlar_microfono", t_mic_est)
        self.assertNotIn("ajustar_volumen", t_mic_est)

        # Falsos positivos cotidianos y órdenes negadas
        self.assertNotIn("copiar_al_portapapeles", nombres("haz una copia de seguridad"))
        self.assertNotIn("leer_contexto_escritorio", nombres("haz una copia de seguridad"))
        self.assertEqual(
            madeline_server.router_local("mutea el volumen"),
            [("volumen", {"accion": "mutear"})],
        )
        t_arch_audio = nombres("¿qué archivos de audio bajé?")
        self.assertIn("buscar_archivos_recientes", t_arch_audio)
        self.assertNotIn("cambiar_salida_audio", t_arch_audio)

        t_los_aud = nombres("pon el audio a los audífonos")
        self.assertIn("cambiar_salida_audio", t_los_aud)
        self.assertNotIn("conectar_bluetooth", t_los_aud)
        self.assertNotIn("controlar_bluetooth", t_los_aud)
        self.assertNotIn("desconectar_bluetooth", t_los_aud)

        for frase_neg in (
            "no copies esto al portapapeles",
            "no desmutees el micrófono",
            "no leas el portapapeles",
            "no pases el audio a los audífonos",
        ):
            with self.subTest(negada=frase_neg):
                self.assertEqual(nombres(frase_neg), set())

        # No falsos positivos cotidianos
        self.assertEqual(nombres("cuéntame un chiste"), set())
        self.assertEqual(nombres("¿qué tiempo hará mañana?"), {"reporte_clima"})


if __name__ == "__main__":
    unittest.main()
