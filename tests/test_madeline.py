"""Tests del router local y de las protecciones de seguridad.

Correr desde la raíz del proyecto:
    bash tests/ejecutar_aisladas.sh

No llaman a Groq ni ejecutan nada en el sistema: subprocess y el
cliente de Groq se reemplazan por mocks.
"""

import aislamiento_escritorio  # noqa: F401
import json
import os
import shlex
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import entorno  # noqa: E402,F401  (memoria temporal, sin Ollama)
import madeline_server as j  # noqa: E402


def reiniciar_estado():
    entorno.vaciar_memoria()
    j.historial_chat.clear()
    for clave in j.memoria_contexto:
        j.memoria_contexto[clave] = None


class TestRouterLocal(unittest.TestCase):
    def setUp(self):
        reiniciar_estado()

    def test_volumen(self):
        self.assertEqual(
            j.router_local("sube el volumen 20"),
            [("volumen", {"accion": "subir", "porcentaje": 20})],
        )
        self.assertEqual(
            j.router_local("pon el volumen en 50"),
            [("volumen", {"accion": "setear", "porcentaje": 50})],
        )

    def test_varias_apps_en_una_frase(self):
        self.assertEqual(
            j.router_local("abre discord y steam"),
            [
                ("abrir_aplicacion", {"app_name": "discord"}),
                ("abrir_aplicacion", {"app_name": "steam"}),
            ],
        )

    def test_apodos_de_apps(self):
        self.assertEqual(
            j.router_local("abre la calculadora y el excel"),
            [
                ("abrir_aplicacion", {"app_name": "calculadora"}),
                ("abrir_aplicacion", {"app_name": "excel"}),
            ],
        )

    def test_palabras_comunes_no_se_corrigen_a_apps_nuevas(self):
        for palabra in ["sube", "sobre", "haces", "hace", "estudio", "controla"]:
            self.assertEqual(j.normalizar_terminos(palabra), palabra)

    def test_termina_no_se_corrige_a_terminal(self):
        self.assertEqual(
            j.router_local("termina discord"),
            [("confirmar_accion", {"comando": "cerrar_aplicacion", "app_name": "discord"})],
        )
        self.assertEqual(
            j.router_local("sí"),
            [("cerrar_aplicacion", {"app_name": "discord"})],
        )
        self.assertIsNone(j.memoria_contexto["confirmacion_pendiente"])

    def test_mover_ventana(self):
        self.assertEqual(
            j.router_local("mueve discord al escritorio 3"),
            [("mover_ventana", {"app_name": "discord", "escritorio": 3})],
        )

    def test_apagar_pide_confirmacion_y_si_confirma(self):
        self.assertEqual(
            j.router_local("apaga el pc"),
            [("confirmar_accion", {"accion": "apagar"})],
        )
        self.assertEqual(
            j.router_local("sí"),
            [("energia", {"accion": "apagar"})],
        )
        self.assertIsNone(j.memoria_contexto["confirmacion_pendiente"])

    def test_apagar_cancelado(self):
        j.router_local("reinicia el computador")
        self.assertEqual(
            j.router_local("no, cancela"),
            [("confirmacion_cancelada", {})],
        )
        self.assertIsNone(j.memoria_contexto["confirmacion_pendiente"])

    def test_avatar_mostrar_y_esconder(self):
        self.assertEqual(
            j.router_local("Madeline, sal"),
            [("mostrar_avatar", {"accion": "mostrar"})],
        )
        self.assertEqual(
            j.router_local("Madeline, sal."),
            [("mostrar_avatar", {"accion": "mostrar"})],
        )
        self.assertEqual(
            j.router_local("MADELINE, SAL."),
            [("mostrar_avatar", {"accion": "mostrar"})],
        )
        self.assertEqual(
            j.router_local("MADELINE SALT"),
            [("mostrar_avatar", {"accion": "mostrar"})],
        )
        self.assertEqual(
            j.router_local("muéstrate"),
            [("mostrar_avatar", {"accion": "mostrar"})],
        )
        self.assertEqual(
            j.router_local("sal a pasear"),
            [("mostrar_avatar", {"accion": "mostrar"})],
        )
        self.assertEqual(
            j.router_local("Madeline, escóndete"),
            [("mostrar_avatar", {"accion": "esconder"})],
        )
        self.assertEqual(
            j.router_local("Madeline, escóndete."),
            [("mostrar_avatar", {"accion": "esconder"})],
        )
        self.assertEqual(
            j.router_local("escóndete"),
            [("mostrar_avatar", {"accion": "esconder"})],
        )


@mock.patch.object(j.subprocess, "run")
@mock.patch.object(j.subprocess, "Popen")
class TestListaBlancaApps(unittest.TestCase):
    def setUp(self):
        self.socket = self.enterContext(
            mock.patch.object(j.hyprland, "enviar_comando_socket", return_value=None)
        )

    def test_abrir_app_conocida_usa_nombre_tecnico(self, popen, run):
        self.socket.return_value = "ok"
        j.abrir_aplicacion("discord")
        self.socket.assert_called_once_with(j.hyprland.payload_dispatch_exec("vesktop"))
        popen.assert_not_called()

    def test_abrir_juego_de_steam_usa_su_appid(self, popen, run):
        j.abrir_aplicacion("hades")
        popen.assert_called_once_with(
            j.comando_hypr_exec("steam steam://rungameid/1145360")
        )

    def test_alias_en_espanol_resuelve_el_comando(self, popen, run):
        j.abrir_aplicacion("excel")
        popen.assert_called_once_with(
            j.comando_hypr_exec("libreoffice --calc")
        )

    def test_cerrar_libreoffice_mata_soffice(self, popen, run):
        j.cerrar_aplicacion("word")
        run.assert_called_once_with(
            ["pkill", "-i", "-f", "soffice"], stderr=j.subprocess.DEVNULL
        )

    def test_abrir_app_desconocida_no_ejecuta_nada(self, popen, run):
        resultado = j.abrir_aplicacion("kitty; rm -rf ~")
        popen.assert_not_called()
        self.assertTrue(resultado.startswith("No pude"))

    def test_abrir_con_escritorio_no_usa_shell(self, popen, run):
        with mock.patch.object(j.threading, "Timer") as timer:
            j.abrir_aplicacion("discord", escritorio=2)

        popen.assert_called_once_with(j.comando_hypr_exec("vesktop"))
        _, kwargs = timer.call_args
        self.assertEqual(
            kwargs["args"][0],
            j.comando_hypr_movetoworkspacesilent("vesktop", 2),
        )

    def test_escritorio_invalido_no_ejecuta_nada(self, popen, run):
        resultado = j.abrir_aplicacion("discord", escritorio="2; rm -rf ~")
        popen.assert_not_called()
        self.assertTrue(resultado.startswith("Error"))

    def test_cerrar_app_desconocida_no_llama_pkill(self, popen, run):
        resultado = j.cerrar_aplicacion(".")
        run.assert_not_called()
        self.assertTrue(resultado.startswith("No pude"))

    def test_mover_app_desconocida_no_ejecuta_nada(self, popen, run):
        resultado = j.mover_ventana("lo que sea", 2)
        run.assert_not_called()
        self.assertTrue(resultado.startswith("No pude"))

    def test_cambiar_escritorio_usa_hyprctl_workspace(self, popen, run):
        run.return_value = mock.Mock(returncode=0, stdout="ok")
        resultado = j.cambiar_escritorio(3)
        self.assertEqual(
            run.call_args.args[0], j.comando_hypr_workspace(3)
        )
        self.assertEqual(resultado, "Cambiado al escritorio 3.")

    def test_cambiar_escritorio_invalido_no_ejecuta_nada(self, popen, run):
        resultado = j.cambiar_escritorio("1; rm -rf ~")
        run.assert_not_called()
        self.assertTrue(resultado.startswith("No entendí"))


@mock.patch.object(j.subprocess, "Popen")
class TestUrlsNavegador(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            mock.patch.object(j.hyprland, "enviar_comando_socket", return_value=None)
        )

    def test_url_con_comillas_queda_escapada(self, popen):
        url = 'https://ejemplo.com/"; rm -rf ~ #$(whoami)'
        self.assertTrue(j.abrir_url_en_navegador(url))

        llamada = popen.call_args[0][0]
        if j.usa_hyprland_lua():
            import json
            arg = llamada[2]
            self.assertTrue(arg.startswith("hl.dsp.exec_cmd("))
            cmd_json = arg[len("hl.dsp.exec_cmd("):-1]
            comando = json.loads(cmd_json)
        else:
            comando = llamada[3]

        # La shell que usa hyprctl tiene que ver exactamente 3 palabras:
        # navegador, -new-tab y la URL intacta.
        self.assertEqual(
            shlex.split(comando), ["zen-browser", "-new-tab", url]
        )

    def test_solo_http_https(self, popen):
        self.assertFalse(j.abrir_url_en_navegador("file:///etc/passwd"))
        self.assertFalse(j.abrir_url_en_navegador("javascript:alert(1)"))
        popen.assert_not_called()


class TestCompatibilidadHyprland(unittest.TestCase):
    def test_comandos_lua(self):
        with mock.patch.object(j, "usa_hyprland_lua", return_value=True):
            self.assertEqual(
                j.comando_hypr_exec("vesktop"),
                ["hyprctl", "dispatch", 'hl.dsp.exec_cmd("vesktop")'],
            )
            self.assertEqual(
                j.comando_hypr_workspace(2),
                ["hyprctl", "dispatch", "hl.dsp.focus({ workspace = '2' })"],
            )
            self.assertEqual(
                j.comando_hypr_movetoworkspacesilent("vesktop", 3),
                ["hyprctl", "dispatch", "hl.dsp.window.move({ window = 'class:.*vesktop.*', workspace = 3, follow = false })"],
            )

    def test_comandos_legacy(self):
        with mock.patch.object(j, "usa_hyprland_lua", return_value=False):
            self.assertEqual(
                j.comando_hypr_exec("vesktop"),
                ["hyprctl", "dispatch", "exec", "vesktop"],
            )
            self.assertEqual(
                j.comando_hypr_workspace(2),
                ["hyprctl", "dispatch", "workspace", "2"],
            )
            self.assertEqual(
                j.comando_hypr_movetoworkspacesilent("vesktop", 3),
                ["hyprctl", "dispatch", "movetoworkspacesilent", "3,class:.*vesktop.*"],
            )


def respuesta_groq_con_tool(nombre: str, argumentos: str):
    tool_call = SimpleNamespace(
        id="call_mock_1",
        function=SimpleNamespace(name=nombre, arguments=argumentos)
    )
    mensaje = SimpleNamespace(tool_calls=[tool_call], content=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=mensaje, finish_reason="tool_calls")]
    )


class TestEnergiaPorGroq(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reiniciar_estado()
        parches = [
            mock.patch.object(j, "control_energia", return_value="Apagando."),
            mock.patch.object(
                j, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)
            ),
            mock.patch.object(
                j.client.chat.completions, "create",
                return_value=respuesta_groq_con_tool(
                    "control_energia", '{"accion": "apagar"}'
                ),
            ),
        ]
        self.control_energia = parches[0].start()
        parches[1].start()
        parches[2].start()
        for parche in parches:
            self.addCleanup(parche.stop)

    async def test_tool_de_groq_no_apaga_sin_confirmar(self):
        # Esta frase no la agarra el router local, así que va a Groq.
        self.assertEqual(j.router_local("apaga todo por favor"), [])

        respuesta = await j.procesar_mensaje(
            j.ChatRequest(message="apaga todo por favor"), origen="pc"
        )

        self.control_energia.assert_not_called()
        self.assertIn("Confirma", respuesta.response)
        self.assertEqual(
            j.memoria_contexto["confirmacion_pendiente"], {"accion": "apagar"}
        )

        await j.procesar_mensaje(j.ChatRequest(message="sí"), origen="pc")
        self.control_energia.assert_called_once_with(accion="apagar")


class TestOrdenesCortas(unittest.TestCase):
    """Órdenes que el router debe resolver local (0 tokens) y
    preguntas que antes secuestraba y ahora tienen que ir a Groq."""

    ORDENES = {
        "Madeline, pausa la música.": [("multimedia", {"accion": "pausar"})],
        "para la música": [("multimedia", {"accion": "pausar"})],
        "¿Puedes pausar la música?": [("multimedia", {"accion": "pausar"})],
        "continúa": [("multimedia", {"accion": "reproducir"})],
        "siguiente canción": [("multimedia", {"accion": "siguiente"})],
        "canción anterior": [("multimedia", {"accion": "anterior"})],
        "súbele": [("volumen", {"accion": "subir", "porcentaje": 10})],
        "bájale un poco": [("volumen", {"accion": "bajar", "porcentaje": 10})],
        "sube el volumen un 20%": [("volumen", {"accion": "subir", "porcentaje": 20})],
        "baja el volumen al 30%": [("volumen", {"accion": "setear", "porcentaje": 30})],
        "volumen al 40": [("volumen", {"accion": "setear", "porcentaje": 40})],
        "mutea el audio": [("volumen", {"accion": "mutear"})],
        "toma una captura": [("captura", {})],
        "captura de pantalla": [("captura", {})],
        "¿qué clima hace?": [("clima", {"dia": "ahora"})],
        "¿cómo está el clima mañana?": [("clima", {"dia": "mañana"})],
        "¿va a llover hoy?": [("clima", {"dia": "hoy"})],
        "pronóstico para pasado mañana": [("clima", {"dia": "pasado mañana"})],
        "gracias madeline": [("charla", {"tipo": "gracias"})],
        "Madeline. Gracias.": [("charla", {"tipo": "gracias"})],
        "Hola.": [("charla", {"tipo": "saludo"})],
        "Madeline": [("charla", {"tipo": "saludo"})],
        "Oye Madeline.": [("charla", {"tipo": "saludo"})],
        "abre discord y pausa la música": [
            ("multimedia", {"accion": "pausar"}),
            ("abrir_aplicacion", {"app_name": "discord"}),
        ],
    }

    PREGUNTAS = [
        "¿cuál es el siguiente feriado en Chile?",
        "no tengo tiempo para eso",
        "¿qué es una captura de movimiento?",
        "sube el brillo",
        "reduce el texto a un resumen",
        "explícame qué es una pausa activa",
        "¿cuál es el volumen de una esfera de radio 3?",
        "para qué sirve una api",
        "continúa la explicación",
        "¿qué clima hará el lunes?",
        "gracias por la explicación de antes, ¿y lo otro?",
    ]

    def setUp(self):
        reiniciar_estado()

    def test_ordenes(self):
        for frase, esperado in self.ORDENES.items():
            with self.subTest(frase=frase):
                self.assertEqual(j.router_local(frase), esperado)

    def test_preguntas_van_a_groq(self):
        for frase in self.PREGUNTAS:
            with self.subTest(frase=frase):
                self.assertEqual(j.router_local(frase), [])

    def test_sin_doble_punto(self):
        texto = j.resumir_resultados_locales(
            [("clima", {"dia": "ahora"}, "Ahora mismo: despejado, con 20 grados.")]
        )
        self.assertNotIn("..", texto)


WTTR_FALSO = {
    "current_condition": [{"temp_C": "10", "lang_es": [{"value": "Lluvia ligera"}]}],
    "weather": [
        {
            "mintempC": "6", "maxtempC": "15",
            "hourly": [
                {"chanceofrain": str(p), "lang_es": [{"value": "Nublado"}]}
                for p in (0, 10, 74, 30, 5, 0, 0, 0)
            ],
        },
        {
            "mintempC": "8", "maxtempC": "20",
            "hourly": [
                {"chanceofrain": "0", "lang_es": [{"value": "Soleado"}]}
                for _ in range(8)
            ],
        },
    ],
}


class TestClima(unittest.TestCase):
    def setUp(self):
        parche = mock.patch.object(
            j.requests, "get",
            return_value=mock.Mock(status_code=200, json=lambda: WTTR_FALSO),
        )
        parche.start()
        self.addCleanup(parche.stop)

    def test_actual(self):
        self.assertEqual(
            j.reporte_clima(),
            "Ahora mismo en Villa Alegre: lluvia ligera, con 10 grados.",
        )

    def test_pronostico_con_lluvia(self):
        texto = j.reporte_clima("hoy")
        self.assertIn("mínima de 6 y máxima de 15", texto)
        self.assertIn("74%", texto)

    def test_pronostico_sin_lluvia(self):
        self.assertIn("No se espera lluvia", j.reporte_clima("mañana"))


def respuesta_groq_texto(texto: str):
    mensaje = SimpleNamespace(tool_calls=None, content=texto)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=mensaje, finish_reason="stop")]
    )


def error_sin_cuota():
    import httpx
    return j.RateLimitError(
        "rate limit",
        response=httpx.Response(429, request=httpx.Request("POST", "https://x")),
        body=None,
    )


class TestGroq(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reiniciar_estado()
        parche = mock.patch.object(
            j, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)
        )
        parche.start()
        self.addCleanup(parche.stop)

    async def test_busqueda_web_se_resume(self):
        snippets = "Resultados web para 'x':\n1. Argentina ganó en 2022.\n"
        llamadas = [
            respuesta_groq_con_tool("buscar_en_web", '{"consulta": "mundial 2022"}'),
            respuesta_groq_texto("Lo ganó Argentina, Keric."),
        ]

        buscar = mock.Mock(return_value=snippets)
        with mock.patch.dict(j.TOOLS_FUNCIONES, {"buscar_en_web": buscar}), \
             mock.patch.object(j.client.chat.completions, "create",
                               side_effect=llamadas) as create:
            respuesta = await j.procesar_mensaje(
                j.ChatRequest(message="¿quién ganó el mundial 2022?"), origen="pc"
            )

        buscar.assert_called_once_with(consulta="mundial 2022")
        self.assertEqual(respuesta.response, "Lo ganó Argentina, Keric.")
        # Los snippets llegan a la segunda llamada.
        self.assertIn("Argentina ganó en 2022", str(create.call_args_list[1]))
        # La segunda llamada es la mínima: sin tools ni historial.
        segunda = create.call_args_list[1].kwargs
        self.assertNotIn("tools", segunda)
        self.assertEqual(len(segunda["messages"]), 2)

    async def test_busqueda_sin_cuota_lee_primer_resultado(self):
        snippets = "Resultados web para 'x':\n1. Argentina ganó en 2022.\n"
        llamadas = [
            respuesta_groq_con_tool("buscar_en_web", '{"consulta": "x"}'),
            error_sin_cuota(),
        ]

        buscar = mock.Mock(return_value=snippets)
        with mock.patch.dict(j.TOOLS_FUNCIONES, {"buscar_en_web": buscar}), \
             mock.patch.object(j.client.chat.completions, "create",
                               side_effect=llamadas):
            respuesta = await j.procesar_mensaje(
                j.ChatRequest(message="¿quién ganó el mundial?"), origen="pc"
            )

        self.assertIn("Argentina ganó en 2022", respuesta.response)
        self.assertNotIn("Resultados web", respuesta.response)

    async def test_sin_cuota_responde_en_vez_de_error_500(self):
        with mock.patch.object(j.client.chat.completions, "create",
                               side_effect=error_sin_cuota()):
            respuesta = await j.procesar_mensaje(
                j.ChatRequest(message="¿qué es un agujero negro?"), origen="pc"
            )

        self.assertIn("cuota", respuesta.response)
        # La pregunta sin responder no queda colgada en el historial.
        self.assertEqual(j.historial_chat, [])

    async def test_tool_de_groq_responde_natural(self):
        multimedia = mock.Mock(return_value="Se ejecutó la acción: reiniciar.")
        with mock.patch.dict(j.TOOLS_FUNCIONES, {"control_multimedia": multimedia}), \
             mock.patch.object(j.client.chat.completions, "create",
                               return_value=respuesta_groq_con_tool(
                                   "control_multimedia", '{"accion": "reiniciar"}')):
            respuesta = await j.procesar_mensaje(
                j.ChatRequest(message="vuelve a tocar lo que sonaba"), origen="pc"
            )

        self.assertNotIn("Se ejecutó", respuesta.response)
        self.assertTrue(any(
            n in respuesta.response for n in j.NUCLEOS[("multimedia", "reiniciar")]
        ), respuesta.response)

    async def test_conversaciones_quedan_registradas(self):
        if os.path.exists(j.LOG_CONVERSACIONES):
            os.remove(j.LOG_CONVERSACIONES)
        with mock.patch.object(j.client.chat.completions, "create",
                               return_value=respuesta_groq_texto("Es una estrella.")):
            await j.procesar_mensaje(j.ChatRequest(message="¿qué es el sol?"), origen="telefono")
        with mock.patch.object(j, "control_multimedia", return_value="ok"):
            await j.procesar_mensaje(j.ChatRequest(message="pausa la música"), origen="pc")

        with open(j.LOG_CONVERSACIONES, encoding="utf-8") as f:
            groq, router = [json.loads(linea) for linea in f]

        self.assertEqual(groq["ruta"], "groq")
        self.assertEqual(groq["origen"], "telefono")
        self.assertEqual(groq["mensaje"], "¿qué es el sol?")
        self.assertEqual(groq["respuesta"], "Es una estrella.")
        self.assertEqual(groq["tools_enviadas"], [])
        self.assertEqual(router["ruta"], "router")
        self.assertEqual(router["acciones"], [["multimedia", {"accion": "pausar"}]])

    async def test_charla_no_llama_a_groq(self):
        with mock.patch.object(j.client.chat.completions, "create") as create:
            await j.procesar_mensaje(j.ChatRequest(message="gracias madeline"), origen="pc")
        create.assert_not_called()

    async def test_historial_guarda_pregunta_anterior(self):
        with mock.patch.object(j.client.chat.completions, "create",
                               return_value=respuesta_groq_texto("Respuesta.")) as create:
            await j.procesar_mensaje(j.ChatRequest(message="¿quién es Tesla?"), origen="pc")
            await j.procesar_mensaje(j.ChatRequest(message="¿y cuándo nació?"), origen="pc")

        mensajes = create.call_args.kwargs["messages"]
        contenidos = [m["content"] for m in mensajes if m["role"] != "system"]
        self.assertEqual(contenidos, ["¿quién es Tesla?", "Respuesta.", "¿y cuándo nació?"])


class TestToken(unittest.TestCase):
    """TestClient se conecta como host "testclient", o sea, como si
    viniera de la red (no del mismo PC)."""

    def setUp(self):
        from fastapi.testclient import TestClient
        parche = mock.patch.object(j, "MADELINE_TOKEN", "secreto")
        parche.start()
        self.addCleanup(parche.stop)
        self.cliente = TestClient(j.app)

    def test_sin_token_rechaza(self):
        self.assertEqual(self.cliente.get("/").status_code, 401)
        self.assertEqual(self.cliente.post("/callar").status_code, 401)

    def test_token_incorrecto_rechaza(self):
        r = self.cliente.get("/", headers={"X-Madeline-Token": "otro"})
        self.assertEqual(r.status_code, 401)

    def test_token_correcto_pasa(self):
        r = self.cliente.get("/", headers={"X-Madeline-Token": "secreto"})
        self.assertEqual(r.status_code, 200)

    def test_captura_y_audios_requieren_token_y_validan_nombre(self):
        import tempfile

        nombre_valido = "respuesta_madeline_0123456789ab.mp3"
        contenido_mp3 = b"ID3dummy_mp3_data"
        with tempfile.TemporaryDirectory() as carpeta_audios, \
             mock.patch.object(j, "CARPETA_AUDIOS", carpeta_audios):
            ruta_mp3 = os.path.join(carpeta_audios, nombre_valido)
            with open(ruta_mp3, "wb") as f:
                f.write(contenido_mp3)

            self.assertEqual(self.cliente.get("/captura/0123456789ab").status_code, 401)
            self.assertEqual(self.cliente.get(f"/audios/{nombre_valido}").status_code, 401)

            cabeceras = {"X-Madeline-Token": "secreto"}
            self.assertEqual(
                self.cliente.get("/captura/0123456789ab", headers=cabeceras).status_code,
                404,
            )
            r_audio = self.cliente.get(f"/audios/{nombre_valido}", headers=cabeceras)
            self.assertEqual(r_audio.status_code, 200)
            self.assertEqual(r_audio.headers.get("content-type"), "audio/mpeg")
            self.assertEqual(r_audio.content, contenido_mp3)

            self.assertEqual(
                self.cliente.get("/audios/otro.mp3", headers=cabeceras).status_code,
                404,
            )
            self.assertEqual(
                self.cliente.get("/audios/..%2F..%2Fetc%2Fpasswd", headers=cabeceras).status_code,
                404,
            )

    def test_fail_closed_sin_token_rechaza_remoto_y_permite_loopback(self):
        import tempfile
        from fastapi.testclient import TestClient

        nombre_valido = "respuesta_madeline_0123456789ab.mp3"
        nombre_ausente = "respuesta_madeline_abcdef012345.mp3"
        with tempfile.TemporaryDirectory() as carpeta_audios, \
             mock.patch.object(j, "CARPETA_AUDIOS", carpeta_audios), \
             mock.patch.object(j, "MADELINE_TOKEN", ""):
            with open(os.path.join(carpeta_audios, nombre_valido), "wb") as f:
                f.write(b"ID3loopback")

            remoto = TestClient(j.app)
            self.assertEqual(remoto.get("/").status_code, 403)
            self.assertEqual(remoto.post("/deck/accion", json={"tool": "tomar_captura", "args": {}}).status_code, 403)
            self.assertEqual(remoto.get("/captura/0123456789ab").status_code, 403)
            self.assertEqual(remoto.get("/bandeja").status_code, 403)
            self.assertEqual(remoto.get(f"/audios/{nombre_valido}").status_code, 403)

            local_v4 = TestClient(j.app, client=("127.0.0.1", 50000))
            self.assertEqual(local_v4.get("/").status_code, 200)
            self.assertEqual(local_v4.get("/captura/0123456789ab").status_code, 404)
            self.assertEqual(local_v4.get(f"/audios/{nombre_ausente}").status_code, 404)
            self.assertEqual(local_v4.get(f"/audios/{nombre_valido}").status_code, 200)

            local_v6 = TestClient(j.app, client=("::1", 50000))
            self.assertEqual(local_v6.get("/").status_code, 200)
            self.assertEqual(local_v6.get("/captura/0123456789ab").status_code, 404)
            self.assertEqual(local_v6.get(f"/audios/{nombre_ausente}").status_code, 404)
            self.assertEqual(local_v6.get(f"/audios/{nombre_valido}").status_code, 200)

    def test_resolver_host_servidor(self):
        with mock.patch.dict(os.environ, {"MADELINE_HOST": "0.0.0.0"}):
            self.assertEqual(j.resolver_host_servidor(token="", host_config="0.0.0.0"), "127.0.0.1")
            self.assertEqual(j.resolver_host_servidor(token="", host_config=None), "127.0.0.1")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MADELINE_HOST", None)
            self.assertEqual(j.resolver_host_servidor(token="secreto"), "0.0.0.0")
        with mock.patch.dict(os.environ, {"MADELINE_HOST": "192.168.1.10"}):
            self.assertEqual(j.resolver_host_servidor(token="secreto"), "192.168.1.10")
        self.assertEqual(j.resolver_host_servidor(token="secreto", host_config="192.168.1.10"), "192.168.1.10")

    def test_desde_el_mismo_pc_no_pide_token(self):
        from fastapi.testclient import TestClient
        local = TestClient(j.app, client=("127.0.0.1", 50000))
        self.assertEqual(local.get("/").status_code, 200)


class TestCapturaSegunOrigen(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reiniciar_estado()
        parches = [
            mock.patch.object(j, "tomar_captura", return_value="CAPTURA_LISTA:abc"),
            mock.patch.object(j, "ruta_captura_disponible", return_value="/tmp/x.jpg"),
            mock.patch.object(j, "enviar_captura_al_telefono"),
            mock.patch.object(j, "procesar_salida_de_voz", mock.AsyncMock(return_value=None)),
        ]
        for parche in parches:
            parche.start()
            self.addCleanup(parche.stop)

    async def test_desde_telefono_va_en_la_respuesta(self):
        r = await j.procesar_mensaje(j.ChatRequest(message="toma una captura"), origen="telefono")
        self.assertEqual(r.image_path, "/captura/abc")
        j.enviar_captura_al_telefono.assert_not_called()

    async def test_desde_pc_va_a_la_bandeja(self):
        await j.procesar_mensaje(j.ChatRequest(message="toma una captura"), origen="pc")
        j.enviar_captura_al_telefono.assert_called_once_with("abc")


class TestEfectoVoz(unittest.IsolatedAsyncioTestCase):
    async def test_si_ffmpeg_falla_queda_la_voz_limpia(self):
        import tempfile

        class VozFalsa:
            def __init__(self, *a, **k):
                pass

            async def save(self, ruta):
                with open(ruta, "wb") as f:
                    f.write(b"voz")

        proceso = mock.Mock(returncode=1)
        proceso.communicate = mock.AsyncMock(return_value=(b"", b"filtro invalido"))
        with tempfile.TemporaryDirectory() as carpeta, \
             mock.patch.object(j.edge_tts, "Communicate", VozFalsa), \
             mock.patch.object(j, "EFECTO_VOZ", "sutil"), \
             mock.patch.dict(j.FILTROS_VOZ, {"sutil": "filtro_que_no_existe"}), \
             mock.patch.object(j.shutil, "which", return_value="/falso/ffmpeg"), \
             mock.patch.object(j.asyncio, "create_subprocess_exec",
                               return_value=proceso) as ffmpeg:
            salida = os.path.join(carpeta, "r.mp3")
            await j.generar_voz("hola", salida)
            ffmpeg.assert_awaited_once()

            with open(salida, "rb") as f:
                self.assertEqual(f.read(), b"voz")
            self.assertEqual(os.listdir(carpeta), ["r.mp3"])


@mock.patch.object(j.subprocess, "run")
class TestCerrarTodo(unittest.TestCase):
    def test_informa_que_cerro(self, run):
        run.return_value = mock.Mock(returncode=0)
        self.assertIn("navegador", j.cerrar_todo())

    def test_nada_abierto(self, run):
        run.return_value = mock.Mock(returncode=1)
        self.assertEqual(j.cerrar_todo(), "No había nada que cerrar.")


if __name__ == "__main__":
    unittest.main()


class TestBandeja(unittest.TestCase):
    def setUp(self):
        import tempfile
        from fastapi.testclient import TestClient
        self.carpeta = tempfile.mkdtemp()
        for parche in (mock.patch.object(j, "CARPETA_BANDEJA", self.carpeta),
                       mock.patch.object(j, "MADELINE_TOKEN", "")):
            parche.start()
            self.addCleanup(parche.stop)
        self.cliente = TestClient(j.app, client=("127.0.0.1", 50000))

    def test_captura_del_pc_llega_una_vez_al_celular(self):
        captura = "/tmp/captura_madeline_0123456789ab.jpg"
        with open(captura, "wb") as f:
            f.write(b"jpg")
        j.enviar_captura_al_telefono("0123456789ab")

        self.assertFalse(os.path.exists(captura))
        lista = self.cliente.get("/bandeja").json()["capturas"]
        self.assertEqual([c["id"] for c in lista], ["0123456789ab"])
        self.assertEqual(self.cliente.get("/bandeja/0123456789ab").content, b"jpg")
        self.assertEqual(self.cliente.get("/bandeja").json()["capturas"], [])
        self.assertEqual(self.cliente.get("/bandeja/0123456789ab").status_code, 404)

    def test_no_sirve_archivos_fuera_de_la_bandeja(self):
        self.assertEqual(self.cliente.get("/bandeja/..%2F..%2Fetc%2Fpasswd").status_code, 404)


class TestDeck(unittest.TestCase):
    """Los botones del celular llaman tools directo, sin Groq."""

    def setUp(self):
        from routers import deck as router_deck

        self.router_deck = router_deck
        router_deck.limpiar_confirmaciones_deck()
        self.addCleanup(router_deck.limpiar_confirmaciones_deck)

        self.acciones = {
            nombre: mock.Mock(return_value="ok")
            for nombre in j.DECK_ACCIONES
        }
        self.enterContext(mock.patch.dict(j.TOOLS_FUNCIONES, self.acciones))
        self.enterContext(mock.patch.object(router_deck.system, "control_energia",
                                            self.acciones["control_energia"]))
        teclado = mock.Mock(spec_set=router_deck.teclado_control)
        teclado.aplicar_tema.return_value = (True, "ok")
        teclado.apagar_luces.return_value = (True, "ok")
        self.teclado = self.enterContext(mock.patch.object(router_deck, "teclado_control", teclado))
        from fastapi.testclient import TestClient
        parche = mock.patch.object(j, "MADELINE_TOKEN", "")
        parche.start()
        self.addCleanup(parche.stop)
        self.cliente = TestClient(j.app, client=("127.0.0.1", 50000))

    def accion(self, tool, confirmacion_id=None, **args):
        payload = {"tool": tool, "args": args}
        if confirmacion_id is not None:
            payload["confirmacion_id"] = confirmacion_id
        return self.cliente.post("/deck/accion", json=payload)

    def test_boton_ejecuta_la_tool_sin_groq(self):
        casos = (
            ("control_multimedia", {"accion": "siguiente"}),
            ("abrir_aplicacion", {"app_name": "discord"}),
        )
        with mock.patch.object(j, "llamar_groq") as groq:
            for nombre, argumentos in casos:
                with self.subTest(tool=nombre):
                    respuesta = self.accion(nombre, **argumentos)
                    self.assertEqual(respuesta.status_code, 200)
                    self.assertEqual(respuesta.json()["response"], "ok")
                    self.acciones[nombre].assert_called_once_with(**argumentos)
        groq.assert_not_called()

    def test_acciones_destructivas_exigen_challenge_confirm_2_fases(self):
        casos = (
            ("control_energia", {"accion": "apagar"}),
            ("control_energia", {"accion": "reiniciar"}),
            ("cerrar_todo", {}),
            ("cerrar_aplicacion", {"app_name": "discord"}),
        )
        for nombre, argumentos in casos:
            with self.subTest(tool=nombre, args=argumentos):
                self.acciones[nombre].reset_mock()
                r1 = self.accion(nombre, **argumentos)
                self.assertEqual(r1.status_code, 409)
                datos1 = r1.json()
                self.assertIs(datos1.get("requiere_confirmacion"), True)
                nonce = datos1.get("confirmacion_id")
                self.assertIsInstance(nonce, str)
                self.assertTrue(len(nonce) > 0)
                self.acciones[nombre].assert_not_called()

                r2 = self.accion(nombre, confirmacion_id=nonce, **argumentos)
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(r2.json()["response"], "ok")
                self.acciones[nombre].assert_called_once_with(**argumentos)

                r3 = self.accion(nombre, confirmacion_id=nonce, **argumentos)
                self.assertEqual(r3.status_code, 409)
                self.acciones[nombre].assert_called_once_with(**argumentos)

    def test_rechaza_confirmado_booleano_y_args_bool(self):
        r_extra = self.cliente.post(
            "/deck/accion",
            json={"tool": "control_energia", "args": {"accion": "apagar"}, "confirmado": True},
        )
        self.assertEqual(r_extra.status_code, 422)
        self.acciones["control_energia"].assert_not_called()

        r_bool = self.cliente.post(
            "/deck/accion",
            json={"tool": "control_energia", "args": {"accion": True}},
        )
        self.assertEqual(r_bool.status_code, 400)
        self.acciones["control_energia"].assert_not_called()

    def test_challenge_expirado_alterado_o_invalido(self):
        # 1. TTL expirado (+31s)
        with mock.patch.object(self.router_deck.time, "monotonic", return_value=1000.0):
            r1 = self.accion("control_energia", accion="apagar")
            self.assertEqual(r1.status_code, 409)
            nonce_exp = r1.json()["confirmacion_id"]
        with mock.patch.object(self.router_deck.time, "monotonic", return_value=1031.0):
            r_exp = self.accion("control_energia", confirmacion_id=nonce_exp, accion="apagar")
            self.assertEqual(r_exp.status_code, 409)
        self.acciones["control_energia"].assert_not_called()

        # 2. Alteración de args consume el nonce (reintentar con args originales también da 409)
        r_orig = self.accion("control_energia", accion="apagar")
        nonce_alt = r_orig.json()["confirmacion_id"]
        r_alt = self.accion("control_energia", confirmacion_id=nonce_alt, accion="reiniciar")
        self.assertEqual(r_alt.status_code, 409)
        r_reintento = self.accion("control_energia", confirmacion_id=nonce_alt, accion="apagar")
        self.assertEqual(r_reintento.status_code, 409)
        self.acciones["control_energia"].assert_not_called()

        # 3. Alteración de tool también consume el nonce
        r_orig_tool = self.accion("cerrar_todo")
        nonce_tool = r_orig_tool.json()["confirmacion_id"]
        r_alt_tool = self.accion("cerrar_aplicacion", confirmacion_id=nonce_tool, app_name="discord")
        self.assertEqual(r_alt_tool.status_code, 409)
        r_reintento_tool = self.accion("cerrar_todo", confirmacion_id=nonce_tool)
        self.assertEqual(r_reintento_tool.status_code, 409)
        self.acciones["cerrar_todo"].assert_not_called()
        self.acciones["cerrar_aplicacion"].assert_not_called()

        # 4. Nonce inexistente o vacío
        self.assertEqual(
            self.accion("cerrar_todo", confirmacion_id="no-existe").status_code,
            409,
        )
        self.assertEqual(
            self.accion("cerrar_todo", confirmacion_id="").status_code,
            409,
        )
        self.acciones["cerrar_todo"].assert_not_called()

        # 5. control_energia con acción inválida -> 400 sin emitir challenge
        r_inv = self.accion("control_energia", accion="suspender")
        self.assertEqual(r_inv.status_code, 400)
        self.assertNotIn("confirmacion_id", r_inv.json())
        self.acciones["control_energia"].assert_not_called()

    def test_teclado_respeta_el_contrato_del_servicio(self):
        teclado = self.teclado
        respuesta = self.accion("aplicar_tema_teclado", tema="aurora", brillo=30, modelo="kai_65")
        self.assertEqual(respuesta.json()["response"], "ok")
        teclado.aplicar_tema.assert_called_once_with("aurora", brillo=30, modelo_id="kai_65")
        self.assertEqual(self.accion("apagar_teclado").json()["response"], "ok")
        teclado.apagar_luces.assert_called_once_with()

    def test_tool_fuera_de_la_lista_se_rechaza(self):
        self.assertEqual(self.accion("buscar_en_web", consulta="x").status_code, 400)
        self.assertEqual(self.accion("__import__").status_code, 400)

    def test_argumentos_extra_o_raros_se_rechazan(self):
        self.assertEqual(self.accion("abrir_aplicacion", app_name="kitty", shell="rm").status_code, 400)
        r = self.cliente.post("/deck/accion", json={"tool": "cerrar_aplicacion", "args": {"app_name": ["kitty"]}})
        self.assertEqual(r.status_code, 400)

    def test_icono_solo_de_apps_conocidas(self):
        self.assertEqual(self.cliente.get("/deck/icono/..%2F..%2Fetc%2Fpasswd").status_code, 404)
        self.assertEqual(self.cliente.get("/deck/icono/no-existe").status_code, 404)

    def test_catalogo_una_entrada_por_app(self):
        with mock.patch.object(j.deck, "nombre_visible", lambda t, c, a: a.title()):
            ids = [a["id"] for a in self.cliente.get("/deck/apps").json()["apps"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(set(ids), j.APPS_PERMITIDAS)


class TestAvatarAislado(unittest.TestCase):
    def test_esconder_solo_elimina_la_marca_interna(self):
        from pathlib import Path

        marca = Path(j.MARCA_AVATAR_ACTIVO)
        externa = Path("/sondas/avatar_activo")
        self.assertEqual(marca.resolve(), Path("/madeline/data/avatar_activo"))
        self.assertTrue(os.path.ismount(marca.parent))
        exterior = externa.read_bytes()
        with mock.patch.object(j.threading, "Timer") as temporizador, \
             mock.patch.object(j, "ESTADO_AVATAR", j.ESTADO_AVATAR):
            marca.write_text("avatar ficticio")
            try:
                j.mostrar_avatar("esconder")
                self.assertFalse(marca.exists())
                self.assertEqual(j.ESTADO_AVATAR, "despedida")
                temporizador.return_value.start.assert_called_once_with()
                self.assertEqual(externa.read_bytes(), exterior)
            finally:
                marca.unlink(missing_ok=True)


class TestRecordatoriosYPestanas(unittest.TestCase):
    """Frases como las escribe Whisper: con tildes y números en palabras."""

    def test_recordatorio_con_numero(self):
        self.assertEqual(
            j.extraer_recordatorio("recuérdame en 10 minutos que saque la ropa"),
            (10, "minutos", "saque la ropa"),
        )

    def test_recordatorio_con_numero_en_palabras(self):
        self.assertEqual(
            j.extraer_recordatorio("recuérdame en cinco minutos que saque la ropa"),
            (5, "minutos", "saque la ropa"),
        )
        self.assertEqual(j.extraer_recordatorio("avísame en una hora")[:2], (1, "hora"))
        self.assertEqual(
            j.extraer_recordatorio("recuérdame en cuarenta y cinco minutos")[:2],
            (45, "minutos"),
        )

    def test_avisame_con_y_sin_tilde(self):
        self.assertEqual(j.extraer_recordatorio("avísame en 2 horas")[:2], (2, "horas"))
        self.assertEqual(j.extraer_recordatorio("avisame en 2 horas")[:2], (2, "horas"))

    def test_buscame_con_tilde(self):
        self.assertEqual(
            j.extraer_pedido_pestanas("búscame papers sobre redes neuronales"),
            ("redes neuronales", "papers"),
        )
        self.assertEqual(
            j.extraer_pedido_pestanas("ábreme imágenes de gatos"),
            ("gatos", "imagenes"),
        )
