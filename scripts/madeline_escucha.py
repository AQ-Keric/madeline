"""Palabra de activación: di "Madeline, …" y te escucha, como Alexa.

Escucha el micrófono todo el tiempo con Vosk (reconocimiento de voz
offline, ~8% de un núcleo): nada sale del PC hasta que oye "Madeline".
Entonces graba la orden hasta que te callas y la manda al mismo
/comando_audio que usa Super+J, así que la transcripción sigue siendo
la de Whisper.

Uso:  .venv/bin/python scripts/madeline_escucha.py
Pausar/reanudar: scripts/madeline_escucha_toggle.sh (Super+Shift+J).
"""
import io
import json
import os
import subprocess
import sys
import threading
from typing import Callable, Optional
import wave
from collections import deque

import requests
from vosk import KaldiRecognizer, Model, SetLogLevel

RAIZ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
MODELO = os.getenv(
    "MADELINE_VOSK_MODELO", os.path.join(RAIZ, "data", "modelos", "vosk-model-small-es-0.42")
)
URL_SERVIDOR = os.getenv("MADELINE_URL", "http://127.0.0.1:8000")
# MADELINE_ESCUCHA_DEBUG=1 imprime todo lo que Vosk entiende, para
# calibrar con tu voz. Apagado por defecto: no se registra lo que dices.
DEBUG = os.getenv("MADELINE_ESCUCHA_DEBUG", "") == "1"

# Mientras exista, no se escucha (lo crea/borra el toggle).
ARCHIVO_PAUSA = "/tmp/madeline_escucha_pausada"
# Lo crea madeline_mic.sh mientras grabas con Super+J: sin esto, decir
# "Madeline" en esa orden la mandaría dos veces.
ARCHIVO_MIC = "/tmp/madeline_mic.pid"
SONIDO_ACTIVACION = "/usr/share/sounds/freedesktop/stereo/message.oga"

TASA = 16000
BYTES_POR_SEGUNDO = TASA * 2
BLOQUE = 4000  # 0.125 s
# Se guarda el audio de la frase en curso (desde el último silencio,
# hasta este tope): así "Madeline, sube el volumen" dicho de corrido
# llega entero a Whisper aunque se detecte recién al final de la frase.
SEGUNDOS_PREVIOS = 10
# Si dices solo "Madeline" y haces una pausa, cuánto espera la orden.
SEGUNDOS_ESPERA_ORDEN = 6
SEGUNDOS_MAX_ORDEN = 15

# "madeleine" es como Vosk escribe "Madelain" (ma-de-lain).
PALABRAS_ACTIVACION = {"madeline", "madeleine"}
# Al cerrar cada frase se revisan las N transcripciones más probables,
# no solo la primera: con la voz de Keric "Madelain" a veces sale
# primero como "más de la" o "manuel hay", pero "madeleine" casi
# siempre está entre las alternativas. Calibrado con sus grabaciones:
# con 20 detecta 9/9 y 0 falsos en 111 frases parecidas. No cuesta CPU
# extra (las alternativas salen del mismo cálculo).
ALTERNATIVAS = 20


def avisar(texto: str, urgencia: str = "low", ms: int = 3000):
    subprocess.Popen(["notify-send", "Madeline", texto, "-t", str(ms), "-u", urgencia])


def tiene_palabra_activacion(texto: str) -> bool:
    return bool(PALABRAS_ACTIVACION & set(texto.split()))


def hay_orden(texto: str, frase_de_activacion: bool) -> bool:
    """Si el texto trae una orden además de "Madeline".

    En la frase donde se dijo "Madeline" solo cuenta lo que viene
    después: al cerrar la frase Vosk a veces corrige "madeline" por
    "madrid", y eso no es una orden."""
    palabras = texto.split()
    if frase_de_activacion:
        posiciones = [i for i, p in enumerate(palabras) if p in PALABRAS_ACTIVACION]
        palabras = palabras[posiciones[-1] + 1:] if posiciones else []
    return any(p not in PALABRAS_ACTIVACION and p != "oye" for p in palabras)


def a_wav(pcm: bytes) -> bytes:
    salida = io.BytesIO()
    with wave.open(salida, "wb") as archivo:
        archivo.setnchannels(1)
        archivo.setsampwidth(2)
        archivo.setframerate(TASA)
        archivo.writeframes(pcm)
    return salida.getvalue()


def _callar_servidor() -> None:
    try:
        requests.post(f"{URL_SERVIDOR}/callar", timeout=1.5)
    except requests.RequestException:
        pass


def enviar_orden(pcm: bytes, *, es_vigente: Optional[Callable[[], bool]] = None):
    if es_vigente is not None and not es_vigente():
        return
    avisar("Procesando orden...", ms=2000)
    try:
        respuesta = requests.post(
            f"{URL_SERVIDOR}/comando_audio",
            files={"audio": ("orden.wav", a_wav(pcm), "audio/wav")},
            timeout=120,
        )
        datos = respuesta.json()
    except Exception as e:
        if es_vigente is not None and not es_vigente():
            return
        avisar(f"No pude contactar al servidor: {e}", "critical", 4000)
        return

    if es_vigente is not None and not es_vigente():
        return

    if datos.get("detail"):
        print(f"[!] {datos['detail']}", flush=True)
        avisar(str(datos["detail"]), "critical", 4000)
    elif datos.get("response"):
        print(f"[Madeline] {datos['response']}", flush=True)
        avisar(datos["response"], ms=6000)


class DespachadorOrdenes:
    """Cola de despacho no bloqueante con un único worker daemon y cancelación por generación."""

    def __init__(
        self,
        *,
        callar_fn: Optional[Callable[[], None]] = None,
        enviar_fn: Optional[Callable[..., None]] = None,
        avisar_fn: Optional[Callable[..., None]] = None,
    ):
        self._callar_fn: Callable[[], None] = callar_fn if callar_fn is not None else _callar_servidor
        self._enviar_fn: Callable[..., None] = enviar_fn if enviar_fn is not None else enviar_orden
        self._avisar_fn: Callable[..., None] = avisar_fn if avisar_fn is not None else avisar
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._generacion: int = 0
        self._pendiente: Optional[tuple[int, bytes]] = None
        self._detenido: bool = False
        self._hilo: Optional[threading.Thread] = None
        self._callar_en_curso: bool = False
        self._hilo_callar: Optional[threading.Thread] = None

    def iniciar(self) -> None:
        with self._lock:
            if self._detenido:
                return
            if self._hilo is None or not self._hilo.is_alive():
                self._hilo = threading.Thread(
                    target=self._bucle_worker,
                    name="madeline-escucha-despachador",
                    daemon=True,
                )
                self._hilo.start()

    def descartar_pendientes(self) -> int:
        with self._lock:
            self._generacion += 1
            if self._pendiente is not None:
                self._pendiente = None
                return 1
            return 0

    def _ejecutar_callar(self) -> None:
        try:
            self._callar_fn()
        except Exception:
            pass
        finally:
            with self._lock:
                self._callar_en_curso = False

    def interrumpir(self) -> int:
        lanzar_callar = False
        hilo_callar: Optional[threading.Thread] = None
        with self._lock:
            self._generacion += 1
            if self._pendiente is not None:
                self._pendiente = None
                descartados = 1
            else:
                descartados = 0
            if not self._callar_en_curso and not self._detenido:
                self._callar_en_curso = True
                hilo_callar = threading.Thread(
                    target=self._ejecutar_callar,
                    name="madeline-escucha-callar",
                    daemon=True,
                )
                self._hilo_callar = hilo_callar
                lanzar_callar = True
        if lanzar_callar and hilo_callar is not None:
            hilo_callar.start()
        return descartados

    def esperar_callar(self, timeout: float = 1.0) -> bool:
        with self._lock:
            hilo = self._hilo_callar
        if hilo is not None and hilo is not threading.current_thread():
            hilo.join(timeout=timeout)
            return not hilo.is_alive()
        return True

    def enviar(self, pcm: bytes) -> int:
        with self._cond:
            if self._detenido:
                return self._generacion
            self._generacion += 1
            gen = self._generacion
            self._pendiente = (gen, pcm)
            self._cond.notify_all()
            return gen

    def cantidad_pendientes(self) -> int:
        with self._lock:
            return 1 if self._pendiente is not None else 0

    def es_generacion_vigente(self, gen: int) -> bool:
        with self._lock:
            return gen == self._generacion and not self._detenido

    def _bucle_worker(self) -> None:
        while True:
            with self._cond:
                while self._pendiente is None and not self._detenido:
                    self._cond.wait()
                if self._detenido:
                    return
                gen, pcm = self._pendiente
                self._pendiente = None

            try:
                self._enviar_fn(
                    pcm,
                    es_vigente=lambda g=gen: self.es_generacion_vigente(g),
                )
            except Exception as e:
                try:
                    self._avisar_fn(f"Error al enviar orden: {e}", "critical", 4000)
                except Exception:
                    pass

    def detener(self, timeout: float = 1.5) -> None:
        with self._cond:
            self._detenido = True
            self._generacion += 1
            self._pendiente = None
            self._cond.notify_all()
            hilo = self._hilo
            hilo_callar = self._hilo_callar
        if hilo is not None and hilo is not threading.current_thread():
            hilo.join(timeout=timeout)
        if hilo_callar is not None and hilo_callar is not threading.current_thread():
            hilo_callar.join(timeout=min(timeout, 0.5))


def al_activarse(despachador: Optional[DespachadorOrdenes] = None):
    print("[*] ¡Madeline!", flush=True)
    # Se calla si estaba hablando, para que no se grabe su propia voz.
    if despachador is not None:
        despachador.interrumpir()
    else:
        threading.Thread(
            target=_callar_servidor,
            name="madeline-escucha-callar",
            daemon=True,
        ).start()
    if os.path.exists(SONIDO_ACTIVACION):
        subprocess.Popen(["paplay", SONIDO_ACTIVACION], stderr=subprocess.DEVNULL)
    avisar("🎙️ Te escucho...", ms=2000)


def escuchar():
    SetLogLevel(-1)
    if not os.path.isdir(MODELO):
        sys.exit(f"[!] Falta el modelo de Vosk en {MODELO} (ver README).")
    modelo = Model(MODELO)
    reconocedor = KaldiRecognizer(modelo, TASA)
    reconocedor.SetMaxAlternatives(ALTERNATIVAS)

    despachador = DespachadorOrdenes()
    despachador.iniciar()

    microfono = subprocess.Popen(
        ["parecord", "--raw", "--format=s16le", f"--rate={TASA}", "--channels=1"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    print("[*] Escuchando la palabra de activación \"Madeline\"...", flush=True)

    previo = deque(maxlen=int(SEGUNDOS_PREVIOS * BYTES_POR_SEGUNDO / BLOQUE))
    grabando = False
    orden = bytearray()
    # Audio recibido desde "Madeline" (en bytes, no en reloj: así no
    # importa si el PC va atrasado procesando).
    bytes_desde_activacion = 0
    hubo_orden = False
    frase_de_activacion = False
    mic_hotkey_activo = False

    try:
        while True:
            bloque = microfono.stdout.read(BLOQUE)
            if not bloque:
                print("[!] Se cortó el micrófono.", flush=True)
                break

            pausa_activa = os.path.exists(ARCHIVO_PAUSA)
            mic_ahora = os.path.exists(ARCHIVO_MIC)
            if pausa_activa or mic_ahora:
                if (mic_ahora and not mic_hotkey_activo) or despachador.cantidad_pendientes() > 0:
                    despachador.descartar_pendientes()
                if grabando or previo:
                    grabando = False
                    previo.clear()
                    reconocedor.Reset()
                mic_hotkey_activo = mic_ahora
                continue
            mic_hotkey_activo = False

            if grabando:
                orden.extend(bloque)
            else:
                previo.append(bloque)

            fin_de_frase = reconocedor.AcceptWaveform(bloque)
            if fin_de_frase:
                resultado = json.loads(reconocedor.Result())
                alternativas = [a["text"] for a in resultado.get("alternatives", [])]
                alternativas = alternativas or [resultado.get("text", "")]
            else:
                alternativas = [json.loads(reconocedor.PartialResult()).get("partial", "")]
            texto = alternativas[0]
            con_activacion = next((t for t in alternativas if tiene_palabra_activacion(t)), None)

            if DEBUG and fin_de_frase and texto:
                print(f"[oído] {texto}  (activa: {con_activacion})", flush=True)

            if not grabando:
                if not con_activacion:
                    if fin_de_frase:
                        # Terminó una frase sin "Madeline": la próxima
                        # empieza de cero.
                        previo.clear()
                    continue
                grabando = True
                bytes_desde_activacion = 0
                orden = bytearray(b"".join(previo))
                previo.clear()
                hubo_orden = False
                frase_de_activacion = True
                al_activarse(despachador=despachador)

            # Grabando la orden: termina cuando Vosk detecta el fin de la
            # frase. Si solo dijiste "Madeline", espera a la frase siguiente.
            if frase_de_activacion and con_activacion:
                texto = con_activacion
            if hay_orden(texto, frase_de_activacion):
                hubo_orden = True
            if fin_de_frase:
                frase_de_activacion = False
            bytes_desde_activacion += len(bloque)
            duracion = bytes_desde_activacion / BYTES_POR_SEGUNDO

            if hubo_orden and (fin_de_frase or duracion > SEGUNDOS_MAX_ORDEN):
                if not os.path.exists(ARCHIVO_MIC) and not os.path.exists(ARCHIVO_PAUSA):
                    despachador.enviar(bytes(orden))
            elif not hubo_orden and duracion > SEGUNDOS_ESPERA_ORDEN:
                avisar("No escuché ninguna orden.", ms=2000)
            else:
                continue

            grabando = False
            orden = bytearray()
            reconocedor.Reset()
    finally:
        try:
            if microfono.poll() is None:
                try:
                    microfono.terminate()
                    microfono.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    try:
                        microfono.kill()
                        microfono.wait(timeout=0.5)
                    except (ProcessLookupError, OSError, subprocess.TimeoutExpired):
                        pass
                except (ProcessLookupError, OSError):
                    pass
        finally:
            despachador.detener(timeout=1.5)


if __name__ == "__main__":
    try:
        escuchar()
    except KeyboardInterrupt:
        pass
