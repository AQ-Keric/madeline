# MADELINE MASTER ROADMAP

**Estado del documento:** Referencia oficial y permanente de desarrollo  
**Rama y commit base auditado:** `main` @ `ab85a2e939802fb8c84caf7b621ec2af4b739956`  
**Unidad actual en curso / siguiente a implementar:** `Stage 4.3` → `U-4.3C` (diseño técnico en revisión; implementación aún no iniciada)

---

## 1. Objetivo General de Madeline

Madeline será una **asistente personal agéntica de escritorio, híbrida y local-first** para Linux (con app móvil Android compañera).

Debe ser capaz de:
- Comprender solicitudes y objetivos expresados de forma natural.
- Mantener contexto y memoria persistente.
- Razonar, planificar tareas de varios pasos y tomar decisiones intermedias.
- Seleccionar y ejecutar herramientas sobre el PC y el navegador.
- Verificar los resultados reales de sus acciones.
- Trabajar con voz, visión y multimedia.
- Ejecutar automatizaciones y mantener trabajos agénticos persistentes.

La autonomía será **selectiva**: Madeline podrá decidir dentro de los permisos autorizados, solicitando confirmación explícita ante acciones sensibles, destructivas o ambiguas.

La eficiencia es un principio central: Python y herramientas deterministas resolverán las operaciones que no requieren LLM; **Groq** es el proveedor principal predeterminado cuando hace falta razonamiento, visión o STT; **Ollama** es una capacidad local complementaria seleccionable explícitamente y restringida a **CPU-only**. El usuario debe poder usar su PC normalmente para trabajar, desarrollar y jugar sin que Madeline compita significativamente por recursos.

### Entorno y hardware de referencia

- **Equipo:** Acer Nitro AN515-51 (Intel Core i5-7300HQ 4C/4T, NVIDIA GTX 1050 Mobile 4 GB VRAM, Intel HD 630, ~15 GiB RAM útiles).
- **Sistema:** CachyOS Linux, Hyprland (dotfiles ml4w), shell `fish`.
- **Arquitectura híbrida Python + Rust:**
  - **Python:** capa cognitiva, conversación, contexto, proveedores LLM/STT/visión, memoria SQLite, FastAPI, herramientas e integración inicial.
  - **Rust (dirección futura gradual):** infraestructura de bajo nivel (`ResourceManager`, concurrencia, supervisión/lifecycle, aislamiento de Ollama, operaciones Linux de bajo nivel) únicamente cuando se justifique con benchmarks reales, sin reescribir ni migrar prematuramente mientras no se complete y valide la arquitectura Python actual.

---

## 2. Principios Transversales Permanentes

1. **Autonomía selectiva** y confirmaciones obligatorias para acciones sensibles, destructivas o ambiguas.
2. **Eficiencia cognitiva y ahorro de tokens** mediante router local determinista.
3. **Groq principal por defecto**; **Ollama local seleccionable explícitamente** (`MADELINE_LLM_PROVIDER=ollama`).
4. **Sin fallback automático Groq → Ollama** por decisión vigente.
5. **Python para capa cognitiva e integración**; **Rust gradual** únicamente justificado por benchmarks reales.
6. **`ResourceManager` gobierna únicamente recursos propios de Madeline**; nunca altera ni administra arbitrariamente procesos externos.
7. **No interferir con trabajo, desarrollo o juegos**; el perfil `JUEGO` protege el rendimiento del usuario.
8. **Ollama exclusivamente CPU-only** (`num_gpu=0`, aislamiento `systemd --user`); prohibido usar la GTX 1050 (CUDA/Vulkan/ROCm) o iGPU para inferencia local.
9. **Sin procesos residentes, polling agresivo ni indexaciones masivas injustificadas.**
10. **Procesos y tareas cancelables y recuperables.**
11. **Verificación real de acciones:** nunca declarar éxito sin verificar la ejecución.
12. **Preservar contratos existentes y compatibilidad Android/Flutter.**
13. **Modularización incremental**, sin refactorizar por estética.
14. **Pruebas demostrativas de comportamiento real**, diferenciando unitarias con mocks, integración y validación E2E real.
15. **Seguridad por defecto y permisos granulares.**
16. **Documentación sincronizada con el código.**
17. **Toda publicación requiere revisión de diff y autorización explícita** (sin staging, commits ni push anticipados).

---

## 3. Etapas Históricas Confirmadas (Stages 1 a 4)

> Las etapas, unidades y hashes de commits listados a continuación han sido verificados contra `git log` sobre `main`.

### Stage 1 — Confiabilidad
- **Objetivo:** Garantizar confiabilidad de ejecución, tipado de resultados (`Resultado`, `EstadoResultado`), protección de acciones destructivas, verificación real de ventanas/procesos y modularización inicial de rutas FastAPI.
- **Estado:** Integrada.
- **Commits de referencia:**
  - `fbf10fb2328710935fd05f439740c9eee621a721` — *Servidor y Deck: modularizar rutas de FastAPI, soporte Hyprland Lua e integración de Teclado RGB*
  - `8e28b251e7586dd5c7111eafe15230f7c168e592` — *feat(router): ampliación del router local y garantías de confiabilidad (Stages 1 y 2)*

### Stage 2 — Router local
- **Objetivo:** Resolver de forma determinista y sin costo de tokens las órdenes frecuentes (multimedia, volumen, apps, ventanas, Bluetooth, clima, capturas, memoria directa, recordatorios, recados).
- **Estado:** Integrada.
- **Commit de referencia:**
  - `8e28b251e7586dd5c7111eafe15230f7c168e592` — *feat(router): ampliación del router local y garantías de confiabilidad (Stages 1 y 2)*

### Stage 3 — Conversación y contexto
- **Objetivo:** Optimización de esquemas y selección de tools, historiales conversacionales aislados por origen (`pc` / `telefono`), contexto verificado de acciones recientes, memoria contextual con TTL, repetición segura y confirmaciones.
- **Estado:** Integrada.
- **Commits de referencia:**
  - `826d1ba32e6a35b14b251f0d9f49a284974bd8fd` — *feat(groq): optimización de esquemas, selección inteligente de tools y discriminación direccional (Stage 3.1)*
  - `638ad45a1cd36632e2ce5c547857f9b474d8ca9d` — *feat(groq): historial conversacional por origen y contexto verificado de acciones (Stage 3.2)*
  - `37c4970c5c5def4916e193d9d399e93d1d038021` — *feat(stage-3.3): repetición segura, contexto conversacional y confirmaciones*
  - `ad3761032d7be9c6f1ff8f224eb5030ead851af1` — *fix(stage-3.3): verificar identidad de ventanas por address*
  - `352feac7470f3adf633817764888737fd7aaa8ef` — *fix(context): aislar ultimo_resultado por origen*

### Stage 4 — Núcleo cognitivo

#### Stage 4.1 — Modularización y extracción de responsabilidades (`U-4.1`)
- **Estado:** Integrada (ejecutada en commits `U-2.1`, `U-2.2`, `U-1`, `U-3.1`, `U-3.2`).
- **Commits verificados:**
  - `91a483eca959f47cf49b29640cbd0a77fd85f448` — `U-2.1`: extraer servicios de audio y multimedia a `server/services/audio.py`.
  - `ba388c66432bffa92dff70be8e01682a3803e380` — `U-2.2`: extraer telemetría, sensores y energía a `server/services/system.py`.
  - `bed585177ad1a83ca98a0b7d837160b66fef9194` — `U-1`: extraer modelos Pydantic (`server/core/models.py`) y estado central (`server/core/state.py`).
  - `062c7594f656e75367d7e8c832700a0373897472` — `U-3.1`: extraer servicio de capturas a `server/services/screen.py` y desacoplar routers.
  - `38831148b837ab117455a92a9433f5e497613501` — `U-3.2`: extraer servicio de voz a `server/services/tts.py` y garantizar terminación segura.

#### Stage 4.2 — Abstracción del proveedor LLM y desacoplamiento de Groq (`U-4.2`)
- **Estado:** Publicada y sincronizada en `main`.
- **Commits verificados:**
  - `acb0d69867079aa09468eeb3fb9a8af13cc31b4d` — `U-4.2A`: definir contratos neutrales (`LLMProvider`, `LLMRequest`, `LLMResponse`, etc.) y adaptador `GroqProvider`.
  - `bf1310600d1246f1f66f7c72722852f330563646` — `U-4.2A` (fix): endurecer validaciones de contratos.
  - `65aecdc9fd5ffcf4d93680d44371212e2a9503ba` — `U-4.2B`: integrar proveedor agnóstico en el núcleo conversacional (`procesar_mensaje`, `resumir_busqueda`).
  - `731dbbda7d75b3a3c29f1aef14adef77a34e0ecd` — `U-4.2C`: completar abstracción de visión y STT (`STTProvider`, `GroqSTTProvider`, `analizar_pantalla`), preservando contratos Android/Flutter. (Validación reportada en su cierre: 488/488 pruebas unitarias/integración con mocks).

#### Stage 4.3 — Ollama y gobernanza de recursos (`U-4.3`)
- **`U-4.3A` — Publicada:** `0aff4fbdaedebddd6675a2caf0332626424e90bc` (`feat(resource_manager): implementar gobernanza de recursos y admision local (U-4.3A)`).
  - `ResourceManager` en `server/services/resource_manager.py`: admisión/continuidad, detección multinivel de juegos, umbrales RAM/CPU/GPU, no administra procesos externos. (Validación reportada: 524/524 pruebas).
- **`U-4.3B` — Publicada (base oficial actual):** `ab85a2e939802fb8c84caf7b621ec2af4b739956` (`feat(llm): implementar OllamaProvider aislado CPU-only y coordinador local (U-4.3B)`).
  - Incluye `server/services/llm/coordinator.py` (`OllamaCoordinator`), `server/services/llm/factory.py` (`crear_proveedor_llm`), `server/services/llm/providers/ollama.py` (`OllamaProvider` CPU-only), `server/services/llm/providers/ollama_lifecycle.py` (`OllamaServerManager` con `systemd --user`, `PrivateUsers`, `InaccessiblePaths=/sys/fs/cgroup`, `KillMode=control-group`, pidfd/cgroup/socket, `nvidia-smi`, `keep_alive`) y `tests/test_services_ollama.py` (53 pruebas específicas; 577/577 pruebas globales con mocks verificadas sobre `HEAD`).
  - **Pendiente de validación real:** repetir prueba E2E real con `systemd --user` y Ollama sobre la versión corregida final.
- **`U-4.3C` — Siguiente unidad prevista (NO iniciada):**
  - Coordinación de `server/memoria.py` con `OllamaCoordinator` / `OllamaServerManager` (puerto gestionado `11435`, sin depender de `11434`, prioridad conversacional, sin arrancar Ollama solo por embeddings, preservando SQLite y respaldo por palabras clave, sin bloquear el event loop).
  - Integración en el ciclo de vida (`lifespan`) de FastAPI (inicialización única vía `crear_proveedor_llm`, shutdown ordenado y drenaje).
  - Selección independiente de proveedores por modalidad:
    - `MADELINE_LLM_PROVIDER=groq` → Conversación: Groq, Visión: Groq, STT: Groq.
    - `MADELINE_LLM_PROVIDER=ollama` → Conversación: Ollama (CPU-only), Visión: Groq, STT: Groq, Embeddings: Ollama coordinado vía U-4.3B.

#### Stage 4.4 — Estado conversacional (`U-4.4`)
- **Estado:** Pendiente (posterior a `U-4.3C`). Evolución formal del estado conversacional más allá de ventanas temporales simples y confirmaciones puntuales.

#### Stage 4.5 — Desambiguación (`U-4.5`)
- **Estado:** Pendiente. Desambiguación e interpretación estructurada de intenciones antes de ejecutar acciones o invocar herramientas.

#### Stage 4.6 — Integración y validación (`U-4.6`)
- **Estado:** Pendiente. Integración completa del núcleo cognitivo de Stage 4 y validación end-to-end antes de abrir Stage 5.

### 3.1. Tabla de referencia rápida de commits verificados

| Etapa / Unidad | Estado | Commit (40 hex) |
|---|---|---|
| Stage 1 (modularización/base) | Integrada | `fbf10fb2328710935fd05f439740c9eee621a721` |
| Stages 1 y 2 | Integrada | `8e28b251e7586dd5c7111eafe15230f7c168e592` |
| Stage 3.1 | Integrada | `826d1ba32e6a35b14b251f0d9f49a284974bd8fd` |
| Stage 3.2 | Integrada | `638ad45a1cd36632e2ce5c547857f9b474d8ca9d` |
| Stage 3.3 | Integrada | `37c4970c5c5def4916e193d9d399e93d1d038021` |
| Stage 3.3 (fixes) | Integrada | `ad3761032d7be9c6f1ff8f224eb5030ead851af1`, `352feac7470f3adf633817764888737fd7aaa8ef` |
| Stage 4.1 (`U-2.1`) | Integrada | `91a483eca959f47cf49b29640cbd0a77fd85f448` |
| Stage 4.1 (`U-2.2`) | Integrada | `ba388c66432bffa92dff70be8e01682a3803e380` |
| Stage 4.1 (`U-1`) | Integrada | `bed585177ad1a83ca98a0b7d837160b66fef9194` |
| Stage 4.1 (`U-3.1`) | Integrada | `062c7594f656e75367d7e8c832700a0373897472` |
| Stage 4.1 (`U-3.2`) | Integrada | `38831148b837ab117455a92a9433f5e497613501` |
| Stage 4.2 (`U-4.2A`) | Publicada | `acb0d69867079aa09468eeb3fb9a8af13cc31b4d` |
| Stage 4.2 (`U-4.2A` fix) | Publicada | `bf1310600d1246f1f66f7c72722852f330563646` |
| Stage 4.2 (`U-4.2B`) | Publicada | `65aecdc9fd5ffcf4d93680d44371212e2a9503ba` |
| Stage 4.2 (`U-4.2C`) | Publicada | `731dbbda7d75b3a3c29f1aef14adef77a34e0ecd` |
| Stage 4.3 (`U-4.3A`) | Publicada | `0aff4fbdaedebddd6675a2caf0332626424e90bc` |
| Stage 4.3 (`U-4.3B`) | Publicada | `ab85a2e939802fb8c84caf7b621ec2af4b739956` |
| Stage 4.3 (`U-4.3C`) | Pendiente (siguiente) | — |

---

## 4. Ampliación Conceptual del Roadmap (Stages 5 a 9)

> Las etapas siguientes constituyen la ampliación conceptual aprobada posterior a Stage 4. Su descomposición en unidades concretas se definirá al acercarse cada etapa, manteniendo el control de alcance y sin implementarse antes de cerrar Stage 4.

### Stage 5 — Sistema agéntico
- Comprensión de objetivos expresados en lenguaje natural.
- Planificación estructurada en pasos.
- Decisiones intermedias basadas en resultados parciales.
- Selección dinámica de herramientas y permisos asociados.
- Ejecución iterativa con bucles acotados.
- Evaluación objetiva de resultados de cada paso.
- Replanificación y corrección ante fallos parciales.
- Finalización verificable con evidencia real (nunca éxito asumido).

### Stage 6 — Control del entorno
- Automatización real del navegador (motor dedicado y sesión controlada, más allá de scraping HTTP y apertura de pestañas).
- Navegación e interacción con páginas web (DOM, clicks, espera de estado).
- Manejo controlado de formularios y descargas.
- Control seguro de aplicaciones (arranque, enfoque, cierre verificado por identidad de proceso/ventana).
- Interacción avanzada con ventanas y escritorios en Hyprland.
- Operaciones autorizadas con archivos y sistema bajo política granular de permisos.
- Percepción visual integrada como señal de verificación.
- Verificación obligatoria de postcondiciones tras cada acción.

### Stage 7 — Autonomía y tareas persistentes
- Gestor de tareas agénticas con ciclo de vida explícito (pendiente, en ejecución, esperando permiso, pausada, completada, fallida, cancelada).
- Estado persistente en almacenamiento duradero (SQLite).
- Registro de resultados parciales y trazabilidad.
- Ejecución en segundo plano gobernada por `ResourceManager`.
- Recuperación segura tras reinicios del servidor o del sistema.
- Seguimiento, progreso y notificaciones (PC y app compañera).
- Agenda y automatizaciones programables.
- Gobernanza estricta de concurrencia y recursos.

**Diferenciación conceptual obligatoria en Stage 7 (y en contratos previos):**
1. **Recordatorios hablados:** avisos temporales de corto plazo por voz (hoy efímeros en RAM en `RECORDATORIOS_ACTIVOS`; requieren persistencia o migración controlada).
2. **Recados:** lista ligera de pendientes sin hora (`data/recados.json`), sincronizada con Noctalia y app Android.
3. **Agenda:** eventos con fecha/hora en Google Calendar (`server/agenda.py`, OAuth + fallback iCal).
4. **Trabajos agénticos persistentes:** objetivos multi-paso con plan, estado, resultados parciales, confirmaciones pendientes y recuperación tras reinicio.
5. **Procesos internos:** operaciones de infraestructura propia de Madeline (unidad `systemd --user` de Ollama, rellenado de embeddings, generación TTS, limpieza de capturas/audios).

### Stage 8 — Optimización y estabilización integral
- Optimización de rendimiento general.
- Control de consumo de CPU y RAM en reposo y bajo carga.
- Optimización del consumo de tokens y tamaño de prompts/contexto.
- Reducción de latencia por tarea y por turno de voz.
- Estabilidad y ausencia de deadlocks/fugas bajo concurrencia.
- Endurecimiento de seguridad, autenticación y modelo de permisos.
- Suite integral de pruebas de integración y E2E reproducibles.
- Evaluación empírica Python vs. Rust mediante benchmarks reales (justificando cualquier migración de infraestructura de bajo nivel).
- Calidad y fluidez general de la experiencia de uso.

### Stage 9 — Aplicación de escritorio Madeline (producto final)
> **Stage 9 es la última gran etapa de producto.** Su interfaz gráfica se implementa aquí, pero los contratos de API, eventos y datos necesarios deben prepararse ordenadamente durante los Stages 4 a 8.

- **Concepto:** Aplicación de escritorio ligera para Linux acompañada de un widget/indicador discreto de consumo mínimo que permita abrir rápidamente la aplicación principal.
- **Secciones previstas en la aplicación principal:**
  1. **Inicio:** saludo, estado general de Madeline, accesos rápidos y tareas importantes (pantalla clara, sin saturación).
  2. **Chats:** conversaciones e historial por origen.
  3. **Tareas:** objetivos, planes, progreso, trabajos agénticos e informes.
  4. **Requerimientos:** permisos, autorizaciones y confirmaciones pendientes.
  5. **Procesos:** tareas internas de Madeline, herramientas y operaciones activas.
  6. **Sistema:** CPU, RAM, GPU, almacenamiento, red y perfil de recursos (`ResourceManager`).
  7. **Ajustes:** proveedores, modelos, voz, comportamiento, apariencia y configuración.
- **Requisitos técnicos y de UX:**
  - Identidad visual coherente con Madeline (inspiración *Celeste*, integrada al escritorio Linux/Hyprland).
  - Widget de escritorio con consumo mínimo de recursos.
  - La ventana principal **no** debe levantar un segundo backend; debe consumir el backend FastAPI único existente.
  - Actualización eficiente de estado sin polling agresivo (p. ej. eventos/SSE/WebSocket o refresco bajo demanda cuando la vista está activa).
  - Navegación sencilla; detalles técnicos relegados a menús secundarios.
  - Supervisión, pausa/cancelación de tareas y confirmaciones/permisos visibles y accionables.
  - **Android se mantiene como aplicación compañera** (no se reemplaza ni se asume sin evaluación que el código móvil actual sea directamente la app de escritorio).
- **Selección tecnológica diferida:** No se elige aún framework de UI (Flutter Desktop, Tauri, GTK, Qt u otros). Se evaluarán con evidencia real comparando mantenibilidad, integración con Hyprland/Wayland, consumo de RAM/CPU y complejidad antes de iniciar Stage 9.

---

## 5. Auditoría de Alineación Técnica del Repositorio

**Base auditada:** rama `main`, commit `ab85a2e939802fb8c84caf7b621ec2af4b739956`, árbol limpio.

### Leyenda de clasificación
- **Defecto actual confirmado:** comportamiento incompatible con decisiones ya tomadas o que falla en un escenario ya declarado.
- **Deuda técnica:** diseño acoplado o provisorio que funciona hoy bajo el camino actual pero bloquea evolución o limpieza.
- **Capacidad pendiente:** funcionalidad perteneciente a una etapa/unidad presente o futura aún no implementada.
- **Mejora opcional:** optimización o refinamiento no bloqueante.
- **Hipótesis que requiere pruebas:** sospecha técnica que debe confirmarse con prueba funcional/E2E o benchmark.

---

### A. Integración LLM

#### Hallazgo A-01 — `crear_proveedor_llm()` no está conectado en el punto de entrada
- **Archivo y ubicación:** `server/madeline_server.py:67-88` frente a `server/services/llm/factory.py:38-108`
- **Clasificación:** Capacidad pendiente (alcance directo de `U-4.3C`).
- **Estado comprobado:** `madeline_server.py` no importa ni invoca `crear_proveedor_llm()`. Instancia directamente `llm_provider = GroqProvider(...)` a nivel de módulo (`server/madeline_server.py:83-88`).
- **Consecuencia técnica:** Configurar `MADELINE_LLM_PROVIDER=ollama` no tiene efecto en el servidor real; la conversación sigue yendo siempre a Groq.
- **Etapa / unidad:** Stage 4.3 — `U-4.3C`.
- **Prioridad:** Alta.
- **Recomendación:** Conectar `crear_proveedor_llm()` dentro del ciclo de vida (`lifespan`) de FastAPI en `U-4.3C`, respetando inyecciones de tests vía `fijar_llm_provider()`.

#### Hallazgo A-02 — Acceso directo al global `llm_provider` y `model=MODEL` ("openai/gpt-oss-120b") incompatible con Ollama
- **Archivo y ubicación:** `server/madeline_server.py:62`, `4429-4436` (`resumir_busqueda`), `4876-4899` (`procesar_mensaje`)
- **Clasificación:** Defecto actual confirmado (bloqueante para selección explícita de Ollama).
- **Estado comprobado:** Tanto `resumir_busqueda()` como `procesar_mensaje()` leen el global `llm_provider` directamente (en vez de `obtener_llm_provider()`) y pasan explícitamente `model=MODEL` (`"openai/gpt-oss-120b"`). En `OllamaProvider._construir_payload()` (`server/services/llm/providers/ollama.py:253`), `target_model = solicitud.model or self._default_model`.
- **Consecuencia técnica:** Al activar `OllamaProvider`, ambos flujos enviarían `"openai/gpt-oss-120b"` a Ollama en lugar de `qwen2.5:3b` (`MADELINE_OLLAMA_MODEL`), fallando la inferencia conversacional.
- **Etapa / unidad:** Stage 4.3 — `U-4.3C`.
- **Prioridad:** Crítica para `U-4.3C`.
- **Recomendación:** Resolver el proveedor mediante `obtener_llm_provider()` y enviar `model=MODEL` solo si el proveedor es `"groq"` (o `None` para que cada proveedor use su `default_model`).

#### Hallazgo A-03 — `analizar_pantalla()` acoplado a `obtener_llm_provider()` rompería visión al seleccionar Ollama
- **Archivo y ubicación:** `server/madeline_server.py:778-784`, `server/services/llm/providers/ollama.py:838-849`, `tests/test_llm_core_integration.py:859-880`
- **Clasificación:** Defecto actual confirmado frente a la decisión funcional de `U-4.3C`.
- **Estado comprobado:** `analizar_pantalla()` llama a `obtener_llm_provider().analizar_vision(...)`. `OllamaProvider.analizar_vision()` lanza explícitamente `LLMProviderError`. Al mismo tiempo, los tests de integración existentes inyectan su doble de pruebas usando únicamente `fijar_llm_provider(mock_provider)`.
- **Consecuencia técnica:** Con `MADELINE_LLM_PROVIDER=ollama`, analizar la pantalla fallaría en lugar de usar Groq; y separar visión ingenuamente sin respetar `fijar_llm_provider` rompería los tests actuales de visión.
- **Etapa / unidad:** Stage 4.3 — `U-4.3C`.
- **Prioridad:** Alta.
- **Recomendación:** Incorporar `obtener_vision_provider()` / `fijar_vision_provider()` en `madeline_server.py` usando `GroqProvider` para visión cuando el proveedor conversacional sea Ollama (preservando delegación en dobles de prueba inyectados vía `fijar_llm_provider` si no hay override explícito de visión).

#### Hallazgo A-04 — Requisito incondicional de `GROQ_API_KEY` y cliente `Groq` global al importar
- **Archivo y ubicación:** `server/madeline_server.py:52-58`, `4390-4418` (`_llamar_groq` legacy)
- **Clasificación:** Deuda técnica.
- **Estado comprobado:** Importar `madeline_server.py` exige `GROQ_API_KEY` (`raise RuntimeError` si falta) e instancia `client = Groq(...)` a nivel de módulo. `tests/test_llm_core_integration.py:805-809` verifica que `ms.client.audio.transcriptions` y `ms.llamar_groq` sigan existiendo por compatibilidad legacy. `GroqSTTProvider` en `server/services/stt/providers/groq.py:87` recibe ese `client` en `madeline_server.py:106-111`, aunque `routers/audio.py:26-50` ya consume correctamente `Depends(get_stt_provider)`.
- **Consecuencia técnica:** Con la decisión vigente de mantener Visión y STT en Groq también bajo `MADELINE_LLM_PROVIDER=ollama`, la clave sigue siendo necesaria para esas modalidades, pero acoplarla al `import` impide arrancar el módulo si en un entorno o prueba solo se usara texto local sin clave Groq.
- **Etapa / unidad:** Stage 4.3 — `U-4.3C` (evaluar política de validación) / Stage 4.6.
- **Prioridad:** Media.
- **Recomendación:** Confirmar con el usuario si `GROQ_API_KEY` sigue siendo obligatoria al arranque (por Visión + STT) o si se difiere el error hacia Visión/STT cuando `MADELINE_LLM_PROVIDER=ollama`. No existen coordinadores ni `OllamaServerManager` duplicados actualmente en el repositorio.

---

### B. U-4.3C y memoria

#### Hallazgo B-01 — `memoria.py` realiza HTTP directo a `127.0.0.1:11434` evitando `OllamaCoordinator` y el puerto gestionado `11435`
- **Archivo y ubicación:** `server/memoria.py:29-33`, `74-90` (`_embedding`) frente a `server/services/llm/providers/ollama_lifecycle.py:36-38` (`11435`, `keep_alive="5m"`)
- **Clasificación:** Defecto actual confirmado / Capacidad pendiente (`U-4.3C`).
- **Estado comprobado:** `_embedding()` ejecuta `requests.post(f"{OLLAMA_URL}/api/embed", ...)` contra `127.0.0.1:11434` con `MADELINE_EMBED_KEEP_ALIVE="10m"`. No usa `OllamaCoordinator.slot_embedding()`, no comprueba `OllamaServerManager.aislamiento_verificado`, no consulta `ResourceManager.evaluar_admision()` y no verifica `num_gpu=0` ni `/api/ps`.
- **Consecuencia técnica:** Los embeddings compiten con la conversación CPU, pueden invocar un daemon externo en `11434` (sin aislamiento `PrivateUsers`/cgroup/GPU), ignoran el perfil `JUEGO` y desincronizan la política `keep_alive` (`10m` vs `5m`).
- **Etapa / unidad:** Stage 4.3 — `U-4.3C`.
- **Prioridad:** Alta.
- **Recomendación:** Inyectar desde `lifespan` el contexto compartido (`OllamaCoordinator`, `OllamaServerManager`, `ResourceManager`, `keep_alive`), exigir unidad gestionada activa y verificada en `11435` sin arrancarla por embeddings, adquirir `slot_embedding` + `marcar_running`, forzar `num_gpu=0` y verificar aislamiento, degradando a `None` (palabras clave) en caso contrario.

#### Hallazgo B-02 — Bloqueo del event loop por operaciones síncronas de memoria y threads en segundo plano sin gobierno
- **Archivo y ubicación:** `server/madeline_server.py:3810-3818` (`ejecutar_comandos_locales_async`), `3153-3175`, `5218`; `server/memoria.py:212-214` (`guardar_en_segundo_plano`), `315-331` (`rellenar_embeddings`)
- **Clasificación:** Defecto actual confirmado / Deuda técnica.
- **Estado comprobado:** Aunque `contexto_recuerdos()` ya usa `asyncio.to_thread` (`madeline_server.py:4830`), los comandos `memoria_guardar`, `memoria_olvidar` y `memoria_consultar` se invocan síncronamente dentro de `ejecutar_comandos_locales_async()`, bloqueando el event loop hasta 5 s durante SQLite + HTTP `/api/embed`. Además, `guardar_en_segundo_plano()` y `if __name__ == "__main__":` crean `threading.Thread(..., daemon=True)` no rastreados ni cancelables en shutdown. `rellenar_embeddings()` no cede el paso explícitamente ante solicitudes conversacionales en cola.
- **Consecuencia técnica:** Congelamiento del loop de FastAPI al guardar/consultar/olvidar recuerdos y riesgo de hilos huérfanos intentando usar SQLite o `OllamaCoordinator` mientras Ollama se detiene en el apagado.
- **Etapa / unidad:** Stage 4.3 — `U-4.3C`.
- **Prioridad:** Alta.
- **Recomendación:** Mantener `memoria.py` síncrono; ejecutar `memoria_guardar`/`memoria_olvidar`/`memoria_consultar` vía `await asyncio.to_thread(...)` en `ejecutar_comandos_locales_async`; usar un único worker secuencial acotado con evento de parada (`detener_tareas_memoria()`) en `memoria.py` y ceder inmediatamente en `rellenar_embeddings()` cuando `slot_embedding` o `ResourceManager` denieguen acceso.

#### Hallazgo B-03 — Persistencia y concurrencia de SQLite en `memoria.py`
- **Archivo y ubicación:** `server/memoria.py:50-71` (`_db`, `_lock`), `189-209`, `315-331`
- **Clasificación:** Deuda técnica (aceptable para carga actual, mejorable para `U-4.3C` / Stage 7).
- **Estado comprobado:** Usa una única conexión global `sqlite3.connect(RUTA_DB, check_same_thread=False)` protegida por `threading.Lock` en escrituras/búsquedas, aunque `recuerdos_sobre()` en modo sin tema (`memoria.py:267-270`) y `_por_palabras_clave()` (`memoria.py:160`, llamado dentro de `_lock` en `buscar`/`recuerdos_sobre`/`olvidar`) leen la conexión; no tiene `PRAGMA journal_mode=WAL` ni `busy_timeout`.
- **Consecuencia técnica:** Bajo concurrencia entre `contexto_recuerdos()` (`to_thread`), `recuerdos_sobre()` sin lock y el worker de fondo, podría producirse contención o error de hilo si una lectura corre fuera de `_lock`.
- **Etapa / unidad:** Stage 4.3 — `U-4.3C` (proteger lectura de `recuerdos_sobre` bajo `_lock`) y Stage 8 (evaluar WAL/timeout).
- **Prioridad:** Media.
- **Recomendación:** Proteger toda operación sobre `_db()` con `_lock` en `U-4.3C` y serializar escrituras en segundo plano mediante un único worker secuencial.

---

### C. Ciclo de vida y tareas

#### Hallazgo C-01 — FastAPI carece de `lifespan`; inicialización y tareas de arranque acopladas a importación y `__main__`
- **Archivo y ubicación:** `server/madeline_server.py:83-123`, `147`, `5214-5219`
- **Clasificación:** Capacidad pendiente (`U-4.3C`).
- **Estado comprobado:** `app = FastAPI(...)` no define `lifespan` ni hooks de shutdown. `OllamaProvider.aclose()` (`ollama.py:911`) y `OllamaServerManager.aclose()` (`ollama_lifecycle.py:1528`) no son invocados al cerrar la app (solo existe respaldo `atexit`). Además, `memoria.rellenar_embeddings` se lanza solo dentro de `if __name__ == "__main__":`, por lo que no se ejecuta si el servidor se inicia con `uvicorn server.madeline_server:app`.
- **Consecuencia técnica:** No hay garantía de orden de apagado (memoria → proveedor LLM → unidad `systemd --user`) ni equivalencia entre `uvicorn` y ejecución directa.
- **Etapa / unidad:** Stage 4.3 — `U-4.3C`.
- **Prioridad:** Alta.
- **Recomendación:** Definir `lifespan` en `madeline_server.py` (respetando inicializaciones/overrides en pruebas que usan `TestClient(app)` sin `with`).

#### Hallazgo C-02 — `reiniciar_servidor_madeline()` ejecuta `os.execv` sin cerrar FastAPI ni drenar Ollama/memoria
- **Archivo y ubicación:** `server/madeline_server.py:341-359`
- **Clasificación:** Defecto potencial / Deuda técnica.
- **Estado comprobado:** Dispara `threading.Timer(6, _reemplazar_proceso_madeline)` y llama a `os.execv(sys.executable, ...)`. `os.execv` reemplaza la imagen del proceso sin ejecutar handlers `atexit` ni `lifespan` shutdown de FastAPI.
- **Consecuencia técnica:** Si una unidad transitoria `madeline-ollama-11435-*.service` estuviera activa, quedaría huérfana tras un autodespliegue/reinicio por voz hasta que expire o falle el puerto `11435` al reintentar.
- **Etapa / unidad:** Stage 4.3 (`U-4.3C` mitigación básica de drenaje) / Stage 7 (lifecycle de servidor y trabajos).
- **Prioridad:** Media-Alta (Alta cuando se opere habitualmente con Ollama gestionado).
- **Recomendación:** Antes de `os.execv` (o vía señal de salida controlada hacia el supervisor / `lifespan`), detener `memoria` y `llm_provider.aclose()` de forma síncrona/segura (p. ej. `server_manager.detener()`).

#### Hallazgo C-03 — Recordatorios hablados son efímeros en RAM sin persistencia ni cancelación
- **Archivo y ubicación:** `server/madeline_server.py:447-467` (`RECORDATORIOS_ACTIVOS`)
- **Clasificación:** Capacidad pendiente (alineada con Stage 7).
- **Estado comprobado:** `programar_recordatorio()` crea `asyncio.create_task(recordatorio_en_segundo_plano(...))` guardado en un `set` en memoria RAM (`RECORDATORIOS_ACTIVOS`). No existe persistencia en SQLite, no hay endpoint para listar/cancelar recordatorios ni cancelación en shutdown.
- **Consecuencia técnica:** Cualquier reinicio pierde todos los recordatorios pendientes; tampoco se distinguen todavía de futuros trabajos agénticos persistentes.
- **Etapa / unidad:** Stage 7 (Autonomía y tareas persistentes; opcionalmente drenaje mínimo de cancelación en `lifespan`).
- **Prioridad:** Media (para Stage 7).
- **Recomendación:** Documentar explícitamente esta limitación; no añadir un motor de tareas persistentes en Stage 4.3, sino diseñarlo en Stage 7 diferenciando recordatorios, recados (`data/recados.json`), agenda (`agenda.py`) y trabajos agénticos.

---

### D. Control del PC y navegador

#### Hallazgo D-01 — Inventario de capacidades actuales de PC y navegador (sin automatización real DOM/UI)
- **Archivo y ubicación:** `server/madeline_server.py:239-490`, `886-1082`, `1621-2533`, `server/services/hyprland.py`, `server/services/audio.py`, `server/services/screen.py`, `server/services/system.py`, `server/services/tts.py`, `requirements.txt`
- **Clasificación:** Capacidad pendiente (alcance de Stage 6).
- **Estado comprobado:**
  - **Lo que SÍ existe:** control multimedia (`playerctl`), volumen (`pactl`), captura (`grim` + `Pillow`), visión (`GroqProvider`), aplicaciones (`DICCIONARIO_APPS` + `hyprctl`), ventanas/escritorios (`hyprland.py` vía socket UNIX / `hyprctl` con Lua 0.57+ y verificación por `address` en `mover_ventana`), Bluetooth (`bluetoothctl`), actualizaciones (`paru`/`yay`/`pacman`/`checkupdates`), energía (`systemctl poweroff/reboot`), teclado RGB (`teclado_control.py`), recados (`recados.py`), Google Calendar (`agenda.py`), búsqueda HTTP en DuckDuckGo/Wikipedia/arXiv (`requests` + `BeautifulSoup`) y apertura de pestañas vía `zen-browser -new-tab`.
  - **Lo que NO existe:** integración con **Playwright, Selenium, Puppeteer** ni automatización real de navegador (interacción con páginas, formularios, sesiones, descargas verificadas), ni operaciones autorizadas sobre archivos locales del usuario, ni verificación de postcondiciones en apertura/cierre general de apps (`abrir_aplicacion` retorna `PENDING` sin verificar carga posterior completa; `cerrar_aplicacion` no verifica cierre en árbol/ventana).
- **Consecuencia técnica:** Madeline solo puede abrir URLs o resumir snippets estáticos; no puede ejecutar flujos web interactivos ni tareas de varios pasos con verificación de entorno.
- **Etapa / unidad:** Stage 6 (Control del entorno).
- **Prioridad:** Planificada para Stage 6.
- **Recomendación:** Mantener el alcance actual hasta completar Stage 4 y Stage 5; planificar Playwright/control verificado de procesos y archivos dentro de Stage 6 con modelo de permisos granulares.

---

### E. Interfaz y aplicaciones

#### Hallazgo E-01 — Inventario de interfaces actuales (Android Flutter, Quickshell, Noctalia; sin app de escritorio)
- **Archivo y ubicación:** `mobile/lib/*`, `mobile/pubspec.yaml`, `mobile/linux/`, `avatar/shell.qml`, `noctalia/madeline-recados/*`
- **Clasificación:** Capacidad pendiente (alcance de Stage 9; preparación de contratos en Stages 4–8).
- **Estado comprobado:**
  - **App Android Flutter (`mobile/`):** v1.1.0+2 (`madeline_mobile`). Consume `/`, `/comando_texto`, `/comando_audio`, `/bandeja`, `/bandeja/{id}`, `/deck/apps`, `/deck/icono/{id}`, `/deck/estado`, `/deck/accion`, `/deck/teclado/*`, `/recados`, `/agenda`, `/sensores`. Hace descubrimiento por escaneo de subred y polling cada 2 s en `PanelSensores` (`mobile/lib/widgets/panel_sensores.dart:26`). Aunque existe carpeta estándar de plantilla `mobile/linux/`, la app está diseñada para móvil Android (permisos `record`, `gal`, `permission_handler`, escaneo WiFi). No debe asumirse reutilización directa como app de escritorio sin evaluación en Stage 9.
  - **Avatar de escritorio (`avatar/shell.qml`):** overlay transparente Quickshell/QtQuick sobre Hyprland (no interactivo, sin clics), lee estado desde `$XDG_RUNTIME_DIR/madeline_estado` y MPRIS.
  - **Widget de barra (`noctalia/madeline-recados/`):** plugin Luau para Noctalia (`widget.luau` + `panel.luau`), relee directamente el archivo local `~/asistente_local/data/recados.json` cada 2 s.
  - **Aplicación de escritorio independiente:** **no existe**.
- **Consecuencia técnica:** Los endpoints actuales cubren chat, deck, recados, agenda, capturas y sensores básicos, pero faltan endpoints/contratos para las 7 secciones de Stage 9 (chats/historiales, tareas agénticas y planes, requerimientos/permisos pendientes, procesos internos de Madeline, estado detallado de `ResourceManager`/perfil `JUEGO`/Ollama y ajustes/proveedores/modelos), así como un canal de eventos sin polling agresivo (SSE/WebSocket).
- **Etapa / unidad:** Preparación de contratos API en Stages 4.4–8; evaluación de tecnología UI e implementación en Stage 9.
- **Prioridad:** Baja ahora (planificada para Stage 9); diseño de contratos progresivo.
- **Recomendación:** No iniciar UI en escritorio todavía; ir exponiendo datos estructurados limpios en el backend único cuando madure cada etapa (p. ej. estado de `ResourceManager`/proveedor en Stage 4.6/8, tareas/permisos en Stage 5–7).

---

### F. Seguridad

#### Hallazgo F-01 — `/deck/accion` permite apagar, reiniciar y `cerrar_todo` sin confirmación
- **Archivo y ubicación:** `server/routers/deck.py:45-75` (`deck_accion_endpoint`), `server/madeline_server.py:5176-5196` (`DECK_ACCIONES`) frente a `4924-4931`
- **Clasificación:** Defecto actual confirmado de seguridad / integridad (fuera de `U-4.3C`, reportado por regla de criticidad).
- **Estado comprobado:** En `procesar_mensaje`, `control_energia` (`apagar`/`reiniciar`) obliga a pasar por `memoria_contexto.fijar_confirmacion(...)`. Sin embargo, `POST /deck/accion` ejecuta directamente `system.control_energia(**accion.args)` (`debian/systemd poweroff/reboot`) y `cerrar_todo()` sin confirmación previa ni política diferenciada.
- **Consecuencia técnica:** Cualquier petición HTTP autorizada (o cualquiera en la red local si `MADELINE_TOKEN` está vacío) puede apagar el PC instantáneamente mediante un solo POST a `/deck/accion`.
- **Etapa / unidad:** Corrección transversal / Stage 1–3 (contrato de seguridad) y Stage 8 (endurecimiento); **requiere decisión del usuario sobre si se corrige antes de Stage 5** (verificando impacto en la app móvil `pantalla_deck.dart`).
- **Prioridad:** Alta (riesgo de pérdida de datos del usuario).
- **Recomendación:** Exigir confirmación explícita (o bandera de confirmación verificada en UI/backend) para `control_energia` y `cerrar_todo` también en `/deck/accion`.

#### Hallazgo F-02 — Servidor abierto a toda la LAN si `MADELINE_TOKEN` está vacío y rutas `/captura/` y `/audios/` sin token
- **Archivo y ubicación:** `server/madeline_server.py:167-188` (`verificar_token`, `RUTAS_SIN_TOKEN`), `5219` (`host="0.0.0.0"`)
- **Clasificación:** Deuda técnica / Riesgo de seguridad por defecto.
- **Estado comprobado:** El servidor escucha en `0.0.0.0:8000`. Si `MADELINE_TOKEN` está vacío en `.env`, el middleware deja pasar **todas** las peticiones remotas sin autenticación (solo imprime un aviso en consola). Además, `RUTAS_SIN_TOKEN = ("/audios/", "/captura/")` exime de token desde la red a cualquier archivo de captura/audio por nombre aleatorio (aunque `/bandeja/{id}` sí pide token).
- **Consecuencia técnica:** En redes WiFi compartidas o no confiables, un olvido al configurar `MADELINE_TOKEN` expone ejecución de acciones, lectura de calendario/recados, capturas de pantalla y apagado del PC a toda la subred.
- **Etapa / unidad:** Stage 8 (Seguridad y permisos) o corrección puntual autorizada por el usuario.
- **Prioridad:** Alta (política segura por defecto).
- **Recomendación:** Política segura por defecto propuesta: si `MADELINE_TOKEN` está vacío, aceptar **únicamente** loopback (`127.0.0.1`, `::1`) o enlazar a `127.0.0.1` salvo opt-in explícito para acceso LAN con token obligatorio; en Stage 8/9 unificar autenticación para media/capturas mediante token de un solo uso o cabecera firmada.

#### Hallazgo F-03 — `cerrar_aplicacion()` utiliza `pkill -i -f` sin verificación de identidad
- **Archivo y ubicación:** `server/madeline_server.py:239-297` (`cerrar_aplicacion`)
- **Clasificación:** Deuda técnica / Riesgo de seguridad e integridad.
- **Estado comprobado:** `cerrar_aplicacion()` ejecuta `subprocess.run(["pkill", "-i", "-f", proceso])`, coincidencia insensible a mayúsculas sobre toda la línea de comandos (`-f`), sin comprobar UID, ventana Hyprland ni nombre exacto del ejecutable. (Contrasta con `mover_ventana` que sí verifica `address`, y con `OllamaServerManager` que verifica `pidfd`/`starttime`/`cgroup`).
- **Consecuencia técnica:** Un patrón corto como `"code"` o `"java"` puede matar procesos no deseados (p. ej. scripts o herramientas de desarrollo que contengan la subcadena en su ruta o argumentos).
- **Etapa / unidad:** Stage 6 (Control seguro de aplicaciones y procesos) / Stage 8.
- **Prioridad:** Media-Alta.
- **Recomendación:** Migrar hacia cierre por `pid` / `address` de Hyprland o nombre exacto de binario + verificación de UID, y pedir confirmación si afecta múltiples instancias.

---

### G. Documentación

#### Hallazgo G-01 — `README.md` y `.env.example` desactualizados respecto a arquitectura modular, puertos y proveedores
- **Archivo y ubicación:** `README.md:47-87`, `96-97`, `199-201`, `233-242`; `.env.example:1-23`; `server/services/resource_manager.py:4, 284, 508`; `server/madeline_server.py:147`
- **Clasificación:** Deuda técnica documental.
- **Estado comprobado:**
  - `README.md` describe la estructura antigua de `server/` sin `core/`, `routers/`, `services/` ni los 21 archivos de `tests/`.
  - `README.md` presenta a Groq como único LLM y a Ollama en `127.0.0.1:11434` (`MADELINE_EMBED_KEEP_ALIVE=10m`), sin documentar `LLMProvider`, `STTProvider`, `OllamaProvider`, `ResourceManager`, `MADELINE_LLM_PROVIDER`, `MADELINE_OLLAMA_PORT=11435` ni `MADELINE_OLLAMA_KEEP_ALIVE=5m`.
  - `.env.example` no incluye las variables `MADELINE_LLM_PROVIDER`, `MADELINE_OLLAMA_*`, `MADELINE_WHISPER_MODELO` ni `MADELINE_RES_*`.
  - `server/services/resource_manager.py` mantiene en docstrings/mensajes la frase obsoleta `"fallback local a Ollama"`, descartada en `U-4.3B`.
- **Consecuencia técnica:** Confusión operativa al configurar el entorno y discrepancia entre documentación pública y comportamiento real.
- **Etapa / unidad:** Sincronización documental al cerrar `U-4.3C` y actualización continua en cada unidad.
- **Prioridad:** Media.
- **Recomendación:** Actualizar `.env.example` y `README.md` después de implementar y verificar `U-4.3C`, y limpiar los textos obsoletos sobre fallback en `resource_manager.py` cuando corresponda.

#### Hallazgo G-02 — Afirmaciones de rendimiento en documentación sin suite de benchmarks que las respalde
- **Archivo y ubicación:** `README.md:39` (`~1,5 % CPU` avatar), `152` (`~4 % núcleo y ~190 MB RAM` Vosk), `197` (`~30-60 extra` tokens), `200-201` (`~700 MB RAM`, `~25 ms` embeddings), `250` (alcance de tests); `server/madeline_server.py:4333-4335` (`~170 + ~90` tokens); `server/services/hyprland.py:5` (`~25 ms` a `<0.5 ms`)
- **Clasificación:** Hipótesis que requiere pruebas / Deuda documental.
- **Estado comprobado:** No existe ningún script ni registro reproducible de benchmarks en el repositorio que respalde actualmente esas cifras sobre el hardware real tras las refactorizaciones recientes.
- **Consecuencia técnica:** Cifras históricas pueden quedar desactualizadas o inducir decisiones erróneas (especialmente si se usan como referencia antes de Stage 8).
- **Etapa / unidad:** Stage 8 (Optimización y benchmarks reales) y sincronización de `README.md`.
- **Prioridad:** Baja-Media (Alta en Stage 8 antes de evaluar Rust).
- **Recomendación:** Etiquetar dichas cifras como estimaciones históricas en `README.md` hasta medirlas formalmente con benchmarks reproducibles en Stage 8.

---

### H. Hallazgos fuera de `U-4.3C` propuestos por separado (no generan subunidades automáticas)

Se proponen a consideración del usuario para decidir en qué etapa atenderlos, sin alterar el orden actual (`U-4.3C`):
1. **Seguridad urgente de `/deck/accion` y política por defecto de `MADELINE_TOKEN` vacío** (Hallazgos `F-01` y `F-02`): aunque pertenecen conceptualmente a endurecimiento de Stage 8 / contratos previos, por su impacto directo en integridad/seguridad se recomienda confirmar si se corrigen en un parche acotado independiente o en Stage 8.
2. **Drenaje de Ollama/memoria antes de `os.execv` en `reiniciar_servidor_madeline()`** (Hallazgo `C-02`): conviene contemplar al menos el cierre seguro si se invoca estando Ollama activo, o documentar su restricción hasta Stage 7.

### I. Puntos que NO pudieron verificarse en esta auditoría

1. **Roadmap histórico previo en el repositorio:** No existía un archivo de `MADELINE MASTER ROADMAP` previo en el workspace; las etapas históricas Stages 1–4 se verificaron contra los commits de `git log` y el documento de traspaso aportado por el usuario.
2. **Validación E2E real con `systemd --user` + Ollama (`U-4.3B`):** En esta tarea de documentación y análisis no se ejecutaron llamadas reales a Groq ni inferencia real contra `ollama` + `systemd-run`.
3. **Suite de Flutter (`mobile/`):** No se ejecutó `flutter test`; la app móvil y `mobile/linux/` se inspeccionaron únicamente de forma estática.
4. **Integración en vivo con Hyprland, Quickshell (`avatar/shell.qml`), Noctalia (`noctalia/madeline-recados`) y `nvidia-smi`:** Inspeccionados estáticamente en código sin ejecución en sesión gráfica ni mediciones de latencia/consumo en vivo.

---

## 6. Reglas de Gobernanza para Futuros Informes

Todo informe de diseño, implementación, auditoría o cierre de unidad emitido en el proyecto **debe** incluir obligatoriamente el siguiente encabezado estructurado:

### Ubicación en MADELINE MASTER ROADMAP
- **Stage y unidad exacta:** (ej. `Stage 4.3 — U-4.3C`)
- **Objetivo:** (objetivo textual de la unidad según este roadmap)
- **Estado real:** (`Pendiente` | `En diseño` | `En implementación` | `Auditado` | `Validado con mocks` | `Validado E2E real` | `Publicado`)
- **Contribución al objetivo general:** (qué capacidad concreta habilita)
- **Pendientes:** (lista explícita de lo que falta, incluyendo validaciones reales si solo hubo mocks)
- **Dependencias:** (unidades o requisitos previos necesarios)
- **Siguiente unidad prevista:** (próxima unidad oficial del roadmap)

**Reglas adicionales de reporte:**
1. No inventar etapas ni subunidades.
2. No cambiar objetivos ni ampliar alcance sin autorización explícita.
3. No confundir pruebas unitarias con integración o validación E2E real.
4. No marcar capacidades como completas sin evidencia funcional observada.
5. Informar toda desviación antes de implementar.
6. No hacer `git add`, `commit` ni `push` sin revisión del diff y autorización explícita.

---

## 7. Regla Obligatoria: Control de Alcance y Cumplimiento del Roadmap

Antes de realizar cualquier modificación de código, configuración o arquitectura, Antigravity **debe contrastar** la solicitud recibida con el `MADELINE MASTER ROADMAP` y el estado real del repositorio.

### 1. Detección de desviaciones
Si una solicitud del usuario:
- Se adelanta a una etapa o unidad que todavía no corresponde.
- Omite pasos, dependencias o criterios de aceptación pendientes.
- Intenta implementar capacidades pertenecientes a etapas posteriores.
- Mezcla varias unidades sin justificación técnica.
- Amplía el alcance de la unidad actualmente autorizada.
- Contradice decisiones arquitectónicas o principios establecidos.
- Propone cerrar una etapa sin evidencia suficiente.

Antigravity debe **detenerse antes de realizar cambios** y comunicarlo inmediatamente.

### 2. Informe obligatorio antes de continuar
Debe indicar claramente:
1. Qué parte de la solicitud se desvía del roadmap.
2. En qué Stage y unidad estamos actualmente.
3. Qué pasos o dependencias se estarían omitiendo.
4. Qué riesgos técnicos o de planificación implica.
5. Qué alternativa respeta el roadmap.
6. Qué autorización o decisión necesita del usuario para continuar.

### 3. No asumir autorización implícita
- Una solicitud nueva no autoriza automáticamente a saltarse etapas, modificar el roadmap ni ampliar el alcance de una unidad.
- Antigravity debe esperar confirmación explícita del usuario cuando la petición implique una desviación.
- Si el usuario confirma conscientemente la desviación, documentarla y explicar su impacto en el roadmap antes de proceder.

### 4. Diferenciar desviaciones de tareas legítimas
- No bloquear correcciones de errores, vulnerabilidades o problemas que afecten a etapas anteriores.
- Si se descubre un problema fuera de la unidad actual:
  - Informarlo.
  - Evaluar su gravedad.
  - Determinar si bloquea el trabajo actual.
  - Proponer su resolución en la etapa correspondiente.
- Los problemas críticos de seguridad o integridad deben comunicarse inmediatamente, aunque no pertenezcan a la unidad actual.

### 5. Prioridad de esta regla
Esta regla es obligatoria para:
- Implementaciones.
- Refactorizaciones.
- Auditorías que propongan cambios.
- Incorporación de dependencias.
- Cambios arquitectónicos.
- Actualizaciones del propio roadmap.

**El roadmap gobierna el orden del desarrollo. El usuario conserva la autoridad para aprobar excepciones, pero esas excepciones deben ser conscientes, explícitas y documentadas.**
