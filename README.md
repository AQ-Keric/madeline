# Madeline

> Asistente de voz personal para escritorio Linux (Hyprland), con app móvil compañera.

![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Flutter](https://img.shields.io/badge/Flutter-02569B?logo=flutter&logoColor=white)
![Groq](https://img.shields.io/badge/LLM-Groq-F55036)
![Hyprland](https://img.shields.io/badge/WM-Hyprland-58E1FF)

Madeline (inspirada en la protagonista de *Celeste*) escucha órdenes por voz o texto, controla el PC
—aplicaciones, música, volumen, ventanas, Bluetooth, actualizaciones— y responde hablando. Las
preguntas abiertas usan **Groq** como proveedor conversacional predeterminado, con soporte opcional
para **Ollama local CPU-only** mediante selección explícita (`MADELINE_LLM_PROVIDER=ollama`, sin
fallback automático Groq → Ollama). Visión y STT permanecen en Groq. Las órdenes comunes se
resuelven **localmente**, sin gastar tokens.

---

## Características

- **Palabra de activación**: di *"Madeline, …"* y te escucha, como Alexa. La detección es offline
  (Vosk) y nada sale del PC hasta que oye su nombre.
- **Control por voz** con un atajo global (`Super + J`): grabar, transcribir con Whisper y ejecutar.
- **Router local**: las órdenes frecuentes (multimedia, volumen, apps, clima, charla corta) se
  detectan con expresiones regulares y no llaman al LLM. Pensado para el plan gratuito de Groq.
- **Herramientas (tool calling)** cuando hace falta el LLM: abrir/cerrar apps, mover ventanas,
  Bluetooth, buscar en la web, reporte del sistema, actualizaciones, captura y análisis de pantalla.
- **Voz natural** con `edge-tts` (`es-MX-DaliaNeural`) y efecto de audio opcional; voz local de
  respaldo con Piper o `espeak-ng` si no hay internet.
- **Proveedores por modalidad y gobernanza de recursos**: selección explícita `groq` (predeterminado)
  o `ollama` local CPU-only (`num_gpu=0`, aislamiento `systemd --user`), sin fallback automático
  Groq → Ollama, manteniendo Visión y STT en Groq. `ResourceManager` gobierna únicamente los
  recursos propios de Madeline y respeta el perfil `JUEGO`.
- **Memoria a largo plazo local**: recuerda lo que le pides ("recuerda que…"), los datos que
  cuentas al pasar ("estoy aprendiendo Flutter") y las conversaciones. Todo se guarda en SQLite
  con embeddings calculados exclusivamente vía la unidad Ollama gestionada (`127.0.0.1:11435`)
  cuando ya está activa, coordinados con `OllamaCoordinator` / `ResourceManager`, sin arrancar
  Ollama solo para embeddings y con degradación segura a palabras clave; a Groq solo llegan los
  2–3 recuerdos relevantes, o ninguno.
- **Recados y agenda**: "recuérdame que debo pagar la luz" queda en tus recados, que se ven en
  la barra (Noctalia). "¿Qué tengo mañana?" y "agéndame dentista el jueves a las 4" usan tu
  Google Calendar.
- **Avatar en pantalla**: "Madeline, sal a pasear" y aparece una monita pixel art (pelo morado,
  sudadera lila, audífonos) que usa tus ventanas como niveles de Celeste: pasea, se sube encima
  con un dash (con estela y el pelo azul) y se tira para abajo. Reacciona cuando escucha, piensa o habla (la luz
  de los audífonos pasa por el arcoíris), parpadea con la música y a veces se sienta a dormir.
  Llega con destellos y un saludo ("¡Ya llegué!"); "escóndete" la despide con un dash hacia arriba. No recibe clics, se esconde con apps en pantalla completa y gasta ~1,5 % de CPU (*estimación histórica*).
- **App móvil (Flutter)**: con la misma Madeline pixel art animada en la cabecera (escucha, piensa
  y habla contigo); hablarle desde el celular, recibir la respuesta en audio, ver capturas,
  un panel de sensores del PC en tiempo real, un deck de botones, los recados y la agenda (también
  fuera de casa: se sincronizan al volver) y una ayuda con frases de ejemplo.
- **Seguridad**: token configurable `X-Madeline-Token` para peticiones desde la red cuando
  `MADELINE_TOKEN` está definido (si se deja vacío, el middleware omite la verificación de token),
  confirmación en voz/texto antes de apagar/reiniciar, validación de URLs y de nombres de apps.

## Arquitectura

```mermaid
flowchart LR
    Mic["Super+J<br/>scripts/madeline_mic.sh"] -->|audio| API
    Wake["&quot;Madeline, …&quot;<br/>scripts/madeline_escucha.py (Vosk)"] -->|audio| API
    App["App Flutter<br/>(mobile/)"] -->|audio / texto + token| API
    API["FastAPI<br/>server/madeline_server.py<br/>(lifespan / MadelineRuntime)"] --> Router{"Router local"}
    Router -->|orden conocida| Acciones["Acciones del sistema<br/>hyprctl · playerctl · grim · bluetoothctl"]
    Router -->|pregunta abierta| Selector{"Proveedor LLM<br/>(MADELINE_LLM_PROVIDER)"}
    Selector -->|"predeterminado"| Groq["Groq<br/>(chat, Whisper y visión)"]
    Selector -->|"selección explícita"| Ollama["Ollama gestionado CPU-only<br/>(11435, selección explícita + embeddings)"]
    RM["ResourceManager<br/>(admisión / perfil JUEGO)"] -.->|gobierna| Ollama
    Groq -->|tool calls| Acciones
    Ollama -->|tool calls| Acciones
    API --> Mem["Memoria SQLite<br/>(worker acotado)"]
    Mem -.->|solo si ya está activa| Ollama
    API --> TTS["edge-tts / Piper / espeak-ng"]
    TTS -->|parlantes| PC["PC"]
    TTS -->|mp3| App
```

## Estructura del proyecto

```
.
├── server/
│   ├── madeline_server.py     # API FastAPI: lifespan, router local, herramientas y voz
│   ├── memoria.py             # Memoria a largo plazo (SQLite + embeddings coordinados)
│   ├── recados.py             # Recados sin hora (data/recados.json)
│   ├── agenda.py              # Google Calendar y horas dichas ("a las 4" -> 16:00)
│   ├── core/
│   │   ├── models.py          # Modelos Pydantic y estructuras internas
│   │   ├── runtime.py         # MadelineRuntime: admisión, drenaje y cierre verificado
│   │   └── state.py           # Estado central compartido
│   ├── routers/
│   │   ├── audio.py           # Endpoints /comando_audio, /comando_texto, /callar, /bienvenida
│   │   ├── deck.py            # Endpoints /deck/*
│   │   ├── recados_agenda.py  # Endpoints /recados y /agenda
│   │   ├── sistema.py         # Endpoints /sensores, /captura y /bandeja
│   │   └── teclado.py         # Endpoints /deck/teclado/*
│   └── services/
│       ├── audio.py           # Audio y multimedia
│       ├── hyprland.py        # Integración Hyprland (socket / hyprctl)
│       ├── resource_manager.py # Gobernanza de recursos y perfil JUEGO
│       ├── screen.py          # Capturas y bandeja
│       ├── system.py          # Telemetría, sensores y energía
│       ├── tts.py             # Síntesis de voz (edge-tts, Piper, espeak-ng)
│       ├── llm/               # Contratos, factory, coordinador, GroqProvider y OllamaProvider
│       └── stt/               # Contratos STT y GroqSTTProvider (Whisper)
├── docs/
│   └── MADELINE_MASTER_ROADMAP.md  # Roadmap oficial, auditoría y criterios de cierre
├── avatar/                    # Monita que pasea por la pantalla (Quickshell + sprites)
├── noctalia/madeline-recados/ # Widget de los recados para la barra de Noctalia
├── mobile/                    # App Flutter compañera (Android)
├── scripts/
│   ├── madeline_mic.sh        # Atajo de micrófono para Hyprland (Super+J)
│   ├── madeline_escucha.py    # Palabra de activación "Madeline" (Vosk, offline)
│   ├── madeline_escucha_toggle.sh  # Pausar/reanudar la escucha (Super+Shift+J)
│   ├── calibrar_activacion.py      # Graba tu voz para calibrar la activación
│   └── autorizar_google.py    # Conecta la agenda con tu cuenta de Google (una vez)
├── tests/
│   ├── ejecutar_aisladas.sh   # Lanzador oficial aislado de la suite Python
│   ├── AISLAMIENTO.md         # Guía y requisitos de aislamiento de pruebas
│   ├── test_madeline.py       # Tests del router y de la seguridad (sin red)
│   ├── test_memoria.py        # Tests de memoria, C2 y concurrencia C3
│   ├── test_runtime.py        # Tests de MadelineRuntime, lifespan y cgroup.kill/pidfd
│   ├── test_services_ollama.py # Tests de OllamaProvider, coordinador y lifecycle
│   ├── test_u43c_integracion_c5.py # Integración con mocks C1-C4 y contratos Android/Flutter
│   └── test_escucha.py        # Tests de la palabra de activación
├── .env.example               # Variables de entorno de ejemplo
└── requirements.txt
```

## Requisitos

- Linux con **Hyprland** (usa `hyprctl`) y PipeWire/PulseAudio.
- Python 3.12+.
- Herramientas del sistema: `mpv`, `ffmpeg`, `grim`, `playerctl`, `parecord`, `jq`, `notify-send`,
  `bluetoothctl`. Opcionales: `espeak-ng` o `piper-tts` (voz offline), `checkupdates`, `paru`/`yay`.
- Una API key de [Groq](https://console.groq.com/keys) (`GROQ_API_KEY`, obligatoria para Groq
  conversacional, visión y STT/Whisper).
- [Ollama](https://ollama.com) + `systemd --user` (opcionales): permiten conversación local
  **CPU-only** con `MADELINE_LLM_PROVIDER=ollama` y embeddings locales coordinados con
  `embeddinggemma` (`ollama pull embeddinggemma`). Sin unidad Ollama gestionada activa, la memoria
  funciona por palabras clave.

En Arch / CachyOS:

```bash
sudo pacman -S mpv ffmpeg grim playerctl libpulse jq libnotify bluez-utils espeak-ng pacman-contrib
```

## Instalación

```bash
git clone https://github.com/AQ-Keric/madeline.git
cd madeline

python -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env   # y completa GROQ_API_KEY y MADELINE_TOKEN

# Modelo de voz offline para la palabra de activación (~40 MB)
mkdir -p data/modelos && cd data/modelos
curl -LO https://alphacephei.com/vosk/models/vosk-model-small-es-0.42.zip
unzip vosk-model-small-es-0.42.zip && rm vosk-model-small-es-0.42.zip
```

## Uso

### Servidor

```bash
.venv/bin/python server/madeline_server.py
# API en http://0.0.0.0:8000  ·  docs interactivas en http://localhost:8000/docs
```

Para arrancarla con la sesión y tener el atajo de voz, en `hyprland.conf`:

```ini
bind = SUPER, J, exec, /ruta/a/madeline/scripts/madeline_mic.sh
bind = SUPER SHIFT, J, exec, /ruta/a/madeline/scripts/madeline_escucha_toggle.sh
exec-once = bash -c 'cd /ruta/a/madeline && .venv/bin/python server/madeline_server.py'
exec-once = bash -c 'cd /ruta/a/madeline && .venv/bin/python scripts/madeline_escucha.py'
exec-once = /ruta/a/madeline/scripts/madeline_bienvenida.sh
```

Hay dos formas de hablarle:

- Di **"Madeline, …"** (por ejemplo *"Madeline, pon música"*). Suena un aviso y graba hasta que te
  callas. Si solo dices "Madeline", espera unos segundos a que digas la orden. `Super + Shift + J`
  pausa o reanuda la escucha.
- Presiona `Super + J` para empezar a grabar y otra vez para enviar.

Reconoce tanto "Madeline" como "Madelain" (ma-de-lain). Si no te detecta bien, graba muestras con
`scripts/calibrar_activacion.py` (quedan en `data/calibracion/`) y prueba con
`MADELINE_ESCUCHA_DEBUG=1`, que muestra lo que entiende Vosk en cada frase.

La escucha continua usa ~4 % de un núcleo y ~190 MB de RAM (*estimación histórica*). Lo que dices antes de "Madeline" se
procesa solo en tu PC y se descarta.

### App móvil

```bash
cd mobile
flutter pub get
flutter build apk --dart-define=MADELINE_TOKEN=<tu_token>
```

No hace falta configurar la IP: la app busca sola al PC en la red del celular (prueba el puerto 8000
en las direcciones de esa red) y recuerda la última que funcionó. Si cambia, la vuelve a buscar. En
Ajustes se puede escribir a mano. El celular debe estar en la misma red que el PC.

El ícono (la montaña de Celeste con la fresa) se genera con `mobile/tool/generar_icono.py`.

### Endpoints principales

| Método | Ruta              | Descripción                                          |
|--------|-------------------|------------------------------------------------------|
| GET    | `/`               | Estado del servidor                                  |
| POST   | `/comando_texto`  | Orden en texto (`origen=pc` o `telefono`)            |
| POST   | `/comando_audio`  | Orden en audio; se transcribe con Whisper            |
| POST   | `/callar`         | Corta la voz que esté sonando en el PC               |
| POST   | `/bienvenida`     | Saludo + clima al iniciar sesión                     |
| GET    | `/captura/{id}`   | Descarga una captura de pantalla (una sola vez)      |
| GET    | `/bandeja`        | Capturas pedidas desde el PC que esperan al celular  |
| GET    | `/sensores`       | CPU, RAM y temperaturas para el panel del celular    |
| GET    | `/recados`        | Recados pendientes                                   |
| POST   | `/recados`        | Agrega un recado (`{"texto": …}`)                    |
| DELETE | `/recados/{id}`   | Tacha un recado                                      |
| GET    | `/agenda?dias=7`  | Eventos de Google Calendar desde hoy                 |

Las peticiones que no vienen del propio PC necesitan el header `X-Madeline-Token`.

## Memoria

| Le dices                                   | Qué hace                                         | Tokens de Groq |
|--------------------------------------------|--------------------------------------------------|----------------|
| "Recuerda que mi hermana se llama Ana"     | Guarda el dato                                   | 0              |
| "Estoy aprendiendo Flutter, ¿qué opinas?"  | Guarda el dato y responde normalmente            | lo de siempre  |
| "¿Qué recuerdas de mi hermana?"            | Lee la memoria                                   | 0              |
| "¿Qué sabes de mí?"                        | Lista los últimos datos                          | 0              |
| "Olvida lo de mi hermana"                  | Borra el dato y las charlas que lo repiten       | 0              |
| Cualquier pregunta que vaya a Groq         | Agrega los 2–3 recuerdos relevantes (si hay)     | ~30–60 extra (*estimación histórica*) |

Las órdenes ("sube el volumen") no se guardan. Los recuerdos viven en `data/memoria.db`, que no se
sube al repositorio. Los embeddings usan únicamente la unidad Ollama gestionada en `127.0.0.1:11435`
cuando ya está activa (no arrancan Ollama por sí solos y respetan el perfil `JUEGO`); comparten
`MADELINE_OLLAMA_KEEP_ALIVE` con conversación. Como *estimación histórica*, el modelo de embeddings
ocupa ~700 MB de RAM mientras está cargado y tarda ~25 ms por búsqueda en CPU.

## Recados y agenda

| Le dices                                     | Qué hace                                        |
|----------------------------------------------|-------------------------------------------------|
| "Recuérdame que debo pagar la luz"           | Agrega un recado (sin hora)                     |
| "¿Qué recados tengo?"                        | Los lee                                         |
| "Ya pagué la luz" / "borra todos los recados" | Tacha el que más se parece, o todos            |
| "¿Qué tengo mañana?" / "¿y esta semana?"     | Lee tu Google Calendar                          |
| "Agéndame dentista el jueves a las 4"        | Crea el evento (de 1 a 6 sin aclarar es de tarde) |
| "Recuérdame en 10 minutos que…"              | Sigue siendo el recordatorio hablado (0 tokens) |

Van por Groq con las tools de su tema, igual que el resto. "Recuerda que…" (sin *-me*) sigue
guardando en la memoria.

**Barra**: el widget `noctalia/madeline-recados` muestra cuántos recados hay y los lista en el
tooltip. El clic abre un panel para escribir recados nuevos y tacharlos. Se instala una vez:

```bash
noctalia msg plugins source add madeline path ~/asistente_local/noctalia
noctalia msg plugins enable keric/madeline-recados
# y en ~/.config/noctalia/config.toml: "recados" en la barra + [widget.recados] type = "keric/madeline-recados:widget"
```

**Google Calendar**: sin autorizar, Madeline lee la agenda con la URL iCal del calendario de
quickshell (`~/.config/ml4w/settings/gcal-urls`) pero no puede crear eventos. Para crearlos, sigue
los pasos al inicio de `scripts/autorizar_google.py` y córrelo una vez. El permiso queda en
`data/google/token.json`.

## Configuración

| Variable                 | Descripción                                                                 | Por defecto          |
|--------------------------|-----------------------------------------------------------------------------|----------------------|
| `MADELINE_LLM_PROVIDER`  | Proveedor conversacional (`groq` o `ollama` explícito CPU-only)             | `groq`               |
| `GROQ_API_KEY`           | API key de Groq (obligatoria para Groq chat, visión y STT/Whisper)          | —                    |
| `MADELINE_WHISPER_MODELO` | Modelo Whisper de Groq STT                                                 | `whisper-large-v3-turbo` |
| `MADELINE_OLLAMA_MODEL`  | Modelo conversacional de Ollama gestionado                                  | `qwen2.5:3b`         |
| `MADELINE_OLLAMA_HOST`   | Host loopback de Ollama gestionado                                          | `127.0.0.1`          |
| `MADELINE_OLLAMA_PORT`   | Puerto dedicado de Ollama gestionado                                        | `11435`              |
| `MADELINE_OLLAMA_KEEP_ALIVE` | Tiempo de retención compartido entre conversación y embeddings          | `5m`                 |
| `MADELINE_OLLAMA_TIMEOUT` | Timeout de inferencia de Ollama en segundos                                | `60.0`               |
| `MADELINE_OLLAMA_NUM_THREAD` | Hilos CPU asignados a Ollama                                            | `3`                  |
| `MADELINE_OLLAMA_MODELS` | Directorio opcional de modelos Ollama                                       | predeterminado       |
| `MADELINE_OLLAMA_HOME`   | `HOME` opcional de la unidad gestionada                                     | predeterminado       |
| `MADELINE_MODELO_EMBED`  | Modelo de embeddings de Ollama gestionado                                   | `embeddinggemma`     |
| `MADELINE_MEMORIA_DB`    | Ruta de la base de datos de recuerdos                                       | `data/memoria.db`    |
| `MADELINE_TOKEN`         | Token para peticiones desde la red (vacío: el middleware omite auth)        | vacío (sin auth)     |
| `MADELINE_VOZ`           | Voz de edge-tts                                                             | `es-MX-DaliaNeural`  |
| `MADELINE_EFECTO_VOZ`    | `sutil`, `holografico` o `ninguno`                                          | `ninguno`            |
| `MADELINE_PIPER_MODELO`  | Modelo `.onnx` de Piper para la voz offline                                 | vacío                |

Consulta `.env.example` para los umbrales opcionales `MADELINE_RES_*`, `MADELINE_PERFIL_ACTIVO`,
`MADELINE_CIERRE_*_S` y `MADELINE_CALENDARIO`.

## Pruebas

Ejecuta la suite completa de Python desde la raíz del repositorio con el lanzador oficial:

```bash
bash tests/ejecutar_aisladas.sh
```

Consulta los requisitos, las sondas y el procedimiento ante fallos en la [guía de aislamiento de pruebas](tests/AISLAMIENTO.md).

Para las pruebas de sincronización de recados de la app móvil, usa `cd mobile && flutter test`.

## Autor

**Keric** — [@AQ-Keric](https://github.com/AQ-Keric)
