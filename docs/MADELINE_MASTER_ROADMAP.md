# MADELINE MASTER ROADMAP

**Estado del documento:** Referencia oficial y permanente de desarrollo  
**Rama y commit base del repositorio:** `main` @ `d70f08504714f7f1d0ac01a5d8921c781830b1d7` (Stage 4 cerrado y publicado en `origin/main` @ `9819dae6b9d626a41466323269e08fe56c985509`; `U-5.1` publicada en `origin/main` en `81c5021` y `d3a5a987c53a7ccf46ed3bffae52e512eb96a8bf`; `U-5.2` publicada en `origin/main` en `c313cad`, `5ec954a` y `65f0be3`, `787/787 OK` y sonda E2E `4/4 PASS`; `U-5.3` publicada en `origin/main` en `ce4942b` y `c01e89f`, `800/800 OK` en `bwrap`, `13` pruebas en `tests/test_agente_u53.py`, `3/3` auditorías `RESUELTO`, sonda E2E real `PASS` con `gemini-helium` perfil `AGENT`, `thoughtSignature` reenviada sin HTTP `400`, `buscar_archivos_recientes` acotado a `2508.74 ms`, `0` fugas en `llm_metrics.jsonl` y `0` residuos; `U-5.4` publicada en `origin/main` en `78945cf` y `2bc8538` + parche de endurecimiento `D1–D6` validado: `824/824 OK` en `bwrap`, `0` infracciones, micro-sonda real Gemini `FAST` `gemini-3.5-flash-lite` HTTP `200` en `1523.5 ms` con los `4` schemas de `U-5.4`, y sonda real deep-link HTTPS `n61ULEU7CO0` en Aeri `v0.5.1` `PASS` sobre ventana única `ytm-rs`, `rc=0`, `0` residuos; commits publicados de endurecimiento `U-5.4` y refactor pre-`U-5.5`: `4bc4477`, `08914fa`, `413eb0d`, `d70f085`; `U-5.5` validada y lista para publicación en `origin/main`)
**Etapa actual:** `Stage 6 — Control del entorno` (`U-6.1` **Cerrada y validada** en `9e9866f`, `4497794`; `U-6.2` **Cerrada y validada**: `856` pruebas `OK (skipped=1)` en `bwrap`, `0` infracciones, `3/3` auditorías `RESUELTO`, catálogo `26`/`37`/`55`; `Stage 5 — Sistema agéntico` **CERRADO** con `U-5.1`–`U-5.5` completadas: `U-5.1` publicada en `origin/main` en `81c5021` y `d3a5a98`; `U-5.2` publicada en `origin/main` en `c313cad`, `5ec954a` y `65f0be3`; `U-5.3` publicada en `origin/main` en `ce4942b` y `c01e89f`; `U-5.4` publicada en `origin/main` en `78945cf`, `2bc8538`, `4bc4477`, `08914fa`, `413eb0d`, `d70f085`; `U-5.5` cerrada y validada lista para publicación en `origin/main`; Stage 4 cerrado y publicado en `origin/main` @ `9819dae6b9d626a41466323269e08fe56c985509`)
**Siguiente unidad prevista:** `Stage 6 — U-6.3` (sin iniciar; pendiente de autorización del usuario)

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
17. **Toda publicación requiere revisión de diff y autorización explícita** (detalles en la Sección 6).

---

## 3. Etapas Históricas y Estado de Stage 4 (Stages 1 a 4)

> Las etapas, unidades y hashes de commits listados a continuación han sido verificados dentro del historial alcanzable desde `main` mediante `git log main --format=%H` y `git merge-base --is-ancestor <HASH> main` (los 20 commits históricos referenciados originalmente en este documento son ancestros de `main`, y los commits de cierre de `U-4.3C` —`1e9422bf3dc8506945361d9f638320ae8a52ffaf` y `67f3ca9babb981640e87cda891ce136bb3ada8ce`— también son ancestros verificados en `main` / `origin/main`).
> **Clasificación oficial:**
> - **Stages 1–3:** **Completadas** (integradas).
> - **Stage 4:** **Cierre técnico local completado** (pendiente solo de commit/push para `U-4.4`–`U-4.6` y `F-01`/`F-02`): unidades publicadas en `origin/main` (`U-4.1`, `U-4.2A/B/C`, `U-4.3A`, `U-4.3B`, `U-4.3C`), unidades cerradas y auditadas localmente en suite oficial `740/740 OK` en `bwrap` (`U-4.4`, `U-4.5`, `U-4.6`) y compuerta previa a Stage 5 (`F-01` y `F-02`) satisfecha.

### Stage 1 — Confiabilidad *(Completada)*
- **Objetivo:** Garantizar confiabilidad de ejecución, tipado de resultados (`Resultado`, `EstadoResultado`), protección de acciones destructivas, verificación real de ventanas/procesos y modularización inicial de rutas FastAPI.
- **Estado:** Completada (integrada).
- **Commits de referencia:**
  - `fbf10fb2328710935fd05f439740c9eee621a721` — *Servidor y Deck: modularizar rutas de FastAPI, soporte Hyprland Lua e integración de Teclado RGB*
  - `8e28b251e7586dd5c7111eafe15230f7c168e592` — *feat(router): ampliación del router local y garantías de confiabilidad (Stages 1 y 2)*

### Stage 2 — Router local *(Completada)*
- **Objetivo:** Resolver de forma determinista y sin costo de tokens las órdenes frecuentes (multimedia, volumen, apps, ventanas, Bluetooth, clima, capturas, memoria directa, recordatorios, recados).
- **Estado:** Completada (integrada).
- **Commit de referencia:**
  - `8e28b251e7586dd5c7111eafe15230f7c168e592` — *feat(router): ampliación del router local y garantías de confiabilidad (Stages 1 y 2)*

### Stage 3 — Conversación y contexto *(Completada)*
- **Objetivo:** Optimización de esquemas y selección de tools, historiales conversacionales aislados por origen (`pc` / `telefono`), contexto verificado de acciones recientes, memoria contextual con TTL, repetición segura y confirmaciones.
- **Estado:** Completada (integrada).
- **Commits de referencia:**
  - `826d1ba32e6a35b14b251f0d9f49a284974bd8fd` — *feat(groq): optimización de esquemas, selección inteligente de tools y discriminación direccional (Stage 3.1)*
  - `638ad45a1cd36632e2ce5c547857f9b474d8ca9d` — *feat(groq): historial conversacional por origen y contexto verificado de acciones (Stage 3.2)*
  - `37c4970c5c5def4916e193d9d399e93d1d038021` — *feat(stage-3.3): repetición segura, contexto conversacional y confirmaciones*
  - `ad3761032d7be9c6f1ff8f224eb5030ead851af1` — *fix(stage-3.3): verificar identidad de ventanas por address*
  - `352feac7470f3adf633817764888737fd7aaa8ef` — *fix(context): aislar ultimo_resultado por origen*

### Stage 4 — Núcleo cognitivo *(Etapa actual: unidades completadas y pendientes)*

#### Stage 4.1 — Modularización y extracción de responsabilidades (`U-4.1`) — *Completada*
- **Estado:** Completada e integrada (ejecutada en commits `U-2.1`, `U-2.2`, `U-1`, `U-3.1`, `U-3.2`).
- **Commits verificados:**
  - `91a483eca959f47cf49b29640cbd0a77fd85f448` — `U-2.1`: extraer servicios de audio y multimedia a `server/services/audio.py`.
  - `ba388c66432bffa92dff70be8e01682a3803e380` — `U-2.2`: extraer telemetría, sensores y energía a `server/services/system.py`.
  - `bed585177ad1a83ca98a0b7d837160b66fef9194` — `U-1`: extraer modelos Pydantic (`server/core/models.py`) y estado central (`server/core/state.py`).
  - `062c7594f656e75367d7e8c832700a0373897472` — `U-3.1`: extraer servicio de capturas a `server/services/screen.py` y desacoplar routers.
  - `38831148b837ab117455a92a9433f5e497613501` — `U-3.2`: extraer servicio de voz a `server/services/tts.py` y garantizar terminación segura.

#### Stage 4.2 — Abstracción del proveedor LLM y desacoplamiento de Groq (`U-4.2`) — *Completada*
- **Estado:** Completada y publicada en `main`.
- **Commits verificados:**
  - `acb0d69867079aa09468eeb3fb9a8af13cc31b4d` — `U-4.2A`: definir contratos neutrales (`LLMProvider`, `LLMRequest`, `LLMResponse`, etc.) y adaptador `GroqProvider`.
  - `bf1310600d1246f1f66f7c72722852f330563646` — `U-4.2A` (fix): endurecer validaciones de contratos.
  - `65aecdc9fd5ffcf4d93680d44371212e2a9503ba` — `U-4.2B`: integrar proveedor agnóstico en el núcleo conversacional (`procesar_mensaje`, `resumir_busqueda`).
  - `731dbbda7d75b3a3c29f1aef14adef77a34e0ecd` — `U-4.2C`: completar abstracción de visión y STT (`STTProvider`, `GroqSTTProvider`, `analizar_pantalla`), preservando contratos Android/Flutter. (Validación reportada en su cierre: 488/488 pruebas unitarias/integración con mocks).

#### Stage 4.3 — Ollama y gobernanza de recursos (`U-4.3`) — *Completada y publicada*
- **`U-4.3A` — Completada y publicada:** `0aff4fbdaedebddd6675a2caf0332626424e90bc` (`feat(resource_manager): implementar gobernanza de recursos y admision local (U-4.3A)`).
  - `ResourceManager` en `server/services/resource_manager.py`: admisión/continuidad, detección multinivel de juegos, umbrales RAM/CPU/GPU, no administra procesos externos. (Validación reportada: 524/524 pruebas).
- **`U-4.3B` — Completada y publicada (base técnica de código actual):** `ab85a2e939802fb8c84caf7b621ec2af4b739956` (`feat(llm): implementar OllamaProvider aislado CPU-only y coordinador local (U-4.3B)`).
  - **Implementación completada y publicada:** incluye `server/services/llm/coordinator.py` (`OllamaCoordinator`), `server/services/llm/factory.py` (`crear_proveedor_llm`), `server/services/llm/providers/ollama.py` (`OllamaProvider` CPU-only), `server/services/llm/providers/ollama_lifecycle.py` (`OllamaServerManager` con `systemd --user`, `PrivateUsers`, `InaccessiblePaths=/sys/fs/cgroup`, `KillMode=control-group`, pidfd/cgroup/socket, `nvidia-smi`, `keep_alive`) y `tests/test_services_ollama.py`.
  - **Suite automatizada aprobada con mocks:** 53/53 pruebas específicas y 577/577 globales con mocks según la evidencia histórica reportada y verificada sobre `ab85a2e939802fb8c84caf7b621ec2af4b739956`.
  - **Validación E2E real con Ollama y `systemd --user`:** pendiente históricamente en el cierre de `U-4.3B`; ya quedó ejecutada posteriormente sobre la integración completa de `U-4.3C` (5/5 escenarios aprobados en hardware del usuario).
- **`U-4.3C` — Completada y publicada en `origin/main`:** código y pruebas en `1e9422bf3dc8506945361d9f638320ae8a52ffaf`; documentación en `67f3ca9babb981640e87cda891ce136bb3ada8ce`.
  - Coordinación de `server/memoria.py` con `OllamaCoordinator` / `OllamaServerManager`, integración del ciclo de vida (`lifespan` + `MadelineRuntime`) de FastAPI y selección independiente de proveedores por modalidad (`MADELINE_LLM_PROVIDER=groq` vs. `ollama`).
  - **Unidad única:** `U-4.3C` es una sola unidad oficial del roadmap (no se crean `U-4.3D`, `U-4.3E` ni subunidades adicionales); su trabajo interno se estructuró en los bloques verificables `C1`–`C5` (Sección 3.2).
  - **Bloques `C1`–`C5`:** `SATISFACTORIO` (incluyendo resolución auditada de `_terminar_por_identidad_kernel()` fail-closed con `cgroup.kill` + `pidfd_send_signal` sin `StopUnit`).
  - **Suite oficial aislada (mocks/fakes):** **`702/702 OK`** vía `bash tests/ejecutar_aisladas.sh` (`Marca real del avatar: metadatos sin cambios.`).
  - **Validación E2E real en hardware del usuario** (CachyOS, i5-7300HQ, GTX 1050 intacta, `systemd --user`): **`5/5` escenarios aprobados**:
    1. `C2` no-arranque por embeddings con unidad inactiva.
    2. Chat real CPU-only (`llama3:8b-instruct-q4_0`) con `size_vram=0` y `nvidia-smi` limpio.
    3. Embeddings reales (`embeddinggemma:latest`, `dim=768`) con `size_vram=0`.
    4. Bloqueo por perfil `JUEGO`.
    5. Apagado real verificado por kernel en `0.11 s` (puerto `11435` cerrado, 0 unidades activas, PID externo `768` intacto, `worker_bg_activo=false` y avatar intacto).
  - **Decisiones estratégicas vigentes sobre validaciones externas:** `cd mobile && flutter test`, la instalación del APK y las pruebas físicas Android quedan **diferidas oficialmente a Stage 9** junto a la aplicación de escritorio. El bloqueo `403 model_permission_blocked_org` en `qwen/qwen3.8-27b` (Groq Console) y la sonda de texto Groq quedan documentados como limitación externa de cuenta **no bloqueante para Stage 5** (en Stage 5 se evaluará migrar cerebro agéntico y visión a **Gemini API** Tier 1 manteniendo Groq Whisper para STT y `server/services/tts.py` para TTS).

#### Stage 4.4 — Estado conversacional (`U-4.4`) — *Cierre técnico local (pendiente de commit/push)*
- **Estado:** Cierre técnico local completado y auditado (`RESUELTO`; pendiente de commit/push). Modelo formal e inmutable de estado conversacional en `server/core/conversacion.py`; adaptadores legacy delegados sobre fuente única de verdad con aislamiento estricto `pc`/`telefono` y resolución de `"cancion"` por origen en `server/core/state.py` y `server/madeline_server.py`. Pruebas: `tests/test_estado_conversacional.py` (`711/711 OK` en su cierre; vigente en `740/740 OK` vía `bash tests/ejecutar_aisladas.sh` en `bwrap`).

#### Stage 4.5 — Desambiguación (`U-4.5`) — *Cierre técnico local (pendiente de commit/push)*
- **Estado:** Cierre técnico local completado y auditado (`RESUELTO`; pendiente de commit/push). Desambiguación e interpretación estructurada de intenciones en `server/core/intenciones.py`, integrada en `server/core/conversacion.py`, `server/core/state.py` y `server/madeline_server.py`. Pruebas: `tests/test_intenciones_desambiguacion.py` (`719/719 OK` en su cierre; vigente en `740/740 OK` vía `bash tests/ejecutar_aisladas.sh` en `bwrap`).

#### Stage 4.6 — Integración y validación (`U-4.6`) — *Cierre técnico local (pendiente de commit/push)*
- **Estado:** Cierre técnico local completado y auditado (`RESUELTO`; pendiente de commit/push). Integración completa del núcleo cognitivo en `tests/test_u46_integracion_nucleo.py` (mocks/fakes aislados, `ES_E2E_REAL = False`), consolidada junto con la corrección de confiabilidad de `ejecutar_comando_local()` (`server/resultado.py`, `tests/test_confiabilidad.py`) y la compuerta de seguridad `F-01`/`F-02`. Resultado oficial: **`740/740 OK`** vía `bash tests/ejecutar_aisladas.sh` (`bwrap`).

> **Decisiones estratégicas vigentes en el cierre de Stage 4:**
> 1. Instalación de APK, `flutter test` y pruebas físicas Android quedan diferidas oficialmente a **Stage 9** junto a la aplicación de escritorio.
> 2. El bloqueo `403 model_permission_blocked_org` en `qwen/qwen3.8-27b` (Groq Console) y la sonda de texto Groq quedan documentados como limitación externa de cuenta que **no bloquea Stage 5**, dado que en Stage 5 se evaluará migrar el cerebro agéntico y la visión a **Gemini API** (Tier 1 ya configurado por el usuario) manteniendo Groq Whisper para STT y `server/services/tts.py` para TTS.

### 3.1. Tabla de referencia rápida de etapas, unidades y commits verificados

| Etapa / Unidad | Estado | Commit (40 hex) |
|---|---|---|
| Stage 1 (modularización/base) | Completada | `fbf10fb2328710935fd05f439740c9eee621a721` |
| Stages 1 y 2 | Completada | `8e28b251e7586dd5c7111eafe15230f7c168e592` |
| Stage 3.1 | Completada | `826d1ba32e6a35b14b251f0d9f49a284974bd8fd` |
| Stage 3.2 | Completada | `638ad45a1cd36632e2ce5c547857f9b474d8ca9d` |
| Stage 3.3 | Completada | `37c4970c5c5def4916e193d9d399e93d1d038021` |
| Stage 3.3 (fixes) | Completada | `ad3761032d7be9c6f1ff8f224eb5030ead851af1`, `352feac7470f3adf633817764888737fd7aaa8ef` |
| Stage 4.1 (`U-2.1`) | Completada | `91a483eca959f47cf49b29640cbd0a77fd85f448` |
| Stage 4.1 (`U-2.2`) | Completada | `ba388c66432bffa92dff70be8e01682a3803e380` |
| Stage 4.1 (`U-1`) | Completada | `bed585177ad1a83ca98a0b7d837160b66fef9194` |
| Stage 4.1 (`U-3.1`) | Completada | `062c7594f656e75367d7e8c832700a0373897472` |
| Stage 4.1 (`U-3.2`) | Completada | `38831148b837ab117455a92a9433f5e497613501` |
| Stage 4.2 (`U-4.2A`) | Completada y publicada | `acb0d69867079aa09468eeb3fb9a8af13cc31b4d` |
| Stage 4.2 (`U-4.2A` fix) | Completada y publicada | `bf1310600d1246f1f66f7c72722852f330563646` |
| Stage 4.2 (`U-4.2B`) | Completada y publicada | `65aecdc9fd5ffcf4d93680d44371212e2a9503ba` |
| Stage 4.2 (`U-4.2C`) | Completada y publicada | `731dbbda7d75b3a3c29f1aef14adef77a34e0ecd` |
| Stage 4.3 (`U-4.3A`) | Completada y publicada | `0aff4fbdaedebddd6675a2caf0332626424e90bc` |
| Stage 4.3 (`U-4.3B`) | Completada y publicada (suite con mocks 577/577; E2E real pendiente) | `ab85a2e939802fb8c84caf7b621ec2af4b739956` |
| Stage 4.3 (`U-4.3C`) | Completada y publicada (suite 702/702 OK + E2E real CPU-only 5/5 OK) | `1e9422bf3dc8506945361d9f638320ae8a52ffaf`, `67f3ca9babb981640e87cda891ce136bb3ada8ce` |
| Stage 4.4 (`U-4.4`) | Cierre técnico local (auditada; suite 740/740 OK en bwrap; pendiente commit/push) | — (pendiente de commit/push) |
| Stage 4.5 (`U-4.5`) | Cierre técnico local (auditada; suite 740/740 OK en bwrap; pendiente commit/push) | — (pendiente de commit/push) |
| Stage 4.6 (`U-4.6`) | Cierre técnico local (auditada; suite 740/740 OK en bwrap; pendiente commit/push) | — (pendiente de commit/push) |

> **Historial documental independiente:** la publicación inicial de `docs/MADELINE_MASTER_ROADMAP.md` (fuera de las filas de etapas/unidades) quedó registrada en el commit `9d039121fc068b6a7036f78109dc6b46795c1dde` sobre `main`. Posteriormente, `21d35b565e9404168262908079b66df4a6940266` activó localmente `AGENTS.md`, `.agents/ORCHESTRATOR.md` y perfiles en `main`. La publicación posterior de `U-4.3C` quedó registrada en `1e9422bf3dc8506945361d9f638320ae8a52ffaf` (código y pruebas) y `67f3ca9babb981640e87cda891ce136bb3ada8ce` (documentación).

### 3.2. Descomposición interna y criterios de aceptación de `U-4.3C`

`U-4.3C` se mantiene como **una única unidad oficial del roadmap** (no crea `U-4.3D`, `U-4.3E` ni unidades adicionales). Su trabajo se organiza internamente en cinco bloques verificables:

1. **C1 — Selección de proveedores y modalidades:**
   - Conectar la factory real (`crear_proveedor_llm()`) en `server/madeline_server.py`.
   - Mantener **Groq** como proveedor predeterminado.
   - Permitir **Ollama** cuando se seleccione explícitamente (`MADELINE_LLM_PROVIDER=ollama`), sin fallback automático Groq → Ollama.
   - Mantener **Visión** (`analizar_pantalla`) y **STT** (`/comando_audio`) en **Groq**.
   - Preservar la inyección de dependencias (`obtener_*_provider` / `fijar_*_provider`) y la compatibilidad de tests.
2. **C2 — Integración de memoria con `OllamaCoordinator`:**
   - Eliminar el uso directo del endpoint externo `127.0.0.1:11434` en `server/memoria.py` para embeddings.
   - Utilizar exclusivamente la unidad gestionada y verificada (`11435` por defecto vía `OllamaServerManager` + `OllamaCoordinator`).
   - Respetar `ResourceManager`, prioridad de conversación (`slot_embedding`) y perfil `JUEGO`.
   - No iniciar Ollama únicamente para generar embeddings.
   - Mantener degradación segura a búsqueda por palabras clave (`_por_palabras_clave`) y `embedding=NULL` en SQLite cuando no haya disponibilidad.
3. **C3 — Operaciones de memoria y concurrencia:**
   - Evitar bloqueos del event loop de FastAPI.
   - Mantener las interfaces síncronas existentes de `server/memoria.py` cuando sea apropiado.
   - Ejecutar operaciones bloqueantes fuera del event loop (`asyncio.to_thread` / worker acotado).
   - Proteger correctamente el acceso concurrente a SQLite.
   - No introducir workers permanentes innecesarios.
4. **C4 — Lifecycle de FastAPI:**
   - Inicialización ordenada y única en `lifespan`.
   - Cierre ordenado de los componentes propios de Madeline (`memoria`, proveedor LLM, `OllamaServerManager`).
   - Cancelación y drenaje de tareas de memoria en shutdown (contemplando únicamente el drenaje mínimo necesario en reinicio, sin reestructurar el mecanismo de reinicio).
   - Compatibilidad con los modos de ejecución (`uvicorn`, `__main__`) y los tests existentes (`TestClient`).
   - No introducir procesos o servicios duplicados.
5. **C5 — Validación:**
   - Tests unitarios y de integración.
   - Compatibilidad con los contratos existentes y Android/Flutter.
   - Validación del comportamiento de ambos proveedores (`groq` y `ollama`).
   - Pruebas reales con Ollama gestionado (`systemd --user`) cuando el entorno lo permita.
   - Registrar explícitamente las pruebas que no puedan ejecutarse y distinguirlas de pruebas con mocks.

#### Criterios de aceptación verificables de `U-4.3C`
`U-4.3C` **no** puede declararse completada hasta disponer de evidencia de todos los siguientes criterios:
- [x] Groq sigue siendo el proveedor predeterminado.
- [x] Ollama funciona cuando se selecciona explícitamente (`MADELINE_LLM_PROVIDER=ollama`).
- [x] No existe selección/fallback automático Groq → Ollama.
- [x] Visión y STT siguen utilizando Groq.
- [x] La factory (`crear_proveedor_llm`) es la fuente real de selección del proveedor de conversación.
- [x] Los embeddings utilizan exclusivamente Ollama gestionado mediante `OllamaCoordinator` (sin endpoint externo `11434`).
- [x] No se inicia Ollama exclusivamente por una solicitud de embeddings.
- [x] No se utiliza GPU para inferencia Ollama (`num_gpu=0` y verificación fail-closed).
- [x] Las operaciones de memoria no bloquean el event loop.
- [x] El acceso concurrente a SQLite está protegido.
- [x] El shutdown no deja workers ni procesos propios de Madeline huérfanos.
- [ ] Se conserva la compatibilidad de la API y de Android/Flutter *(contratos HTTP backend verificados en suite Python `702/702 OK` en `U-4.3C` y `740/740 OK` en el cierre de Stage 4; `flutter test`, instalación de APK y pruebas físicas Android quedan **diferidas oficialmente a Stage 9**)*.
- [x] Los tests existentes continúan funcionando.
- [x] Las pruebas E2E reales se distinguen explícitamente de las pruebas con mocks.

> **Estado diferenciado (Sección 6.2):** `U-4.3C` fue **publicada en GitHub (`origin/main`)** (`1e9422bf3dc8506945361d9f638320ae8a52ffaf`, `67f3ca9babb981640e87cda891ce136bb3ada8ce`) con implementación `C1`–`C5`, suite aislada `702/702 OK` y validación E2E real CPU-only `5/5 OK` en hardware del usuario. Las validaciones externas pendientes siguen bajo las dos decisiones estratégicas vigentes: `flutter test`/APK/pruebas físicas Android diferidas oficialmente a Stage 9, y limitación externa de cuenta Groq (`403 model_permission_blocked_org` en `qwen/qwen3.8-27b` y sonda de texto Groq) no bloqueante para Stage 5.

---

## 4. Ampliación Conceptual del Roadmap (Stages 5 a 9)

> Stage 5 ya cuenta con su descomposición oficial en unidades (`U-5.1`–`U-5.5`). Las etapas 6 a 9 conservan su descomposición conceptual aprobada, que se detallará en unidades concretas al acercarse cada etapa.

### Stage 5 — Sistema agéntico
- Comprensión de objetivos expresados en lenguaje natural.
- Planificación estructurada en pasos.
- Decisiones intermedias basadas en resultados parciales.
- Selección dinámica de herramientas y permisos asociados.
- Ejecución iterativa con bucles acotados.
- Evaluación objetiva de resultados de cada paso.
- Replanificación y corrección ante fallos parciales.
- Finalización verificable con evidencia real (nunca éxito asumido).
- **Dirección tecnológica a evaluar en Stage 5:** se evaluará migrar el cerebro agéntico y la visión a **Gemini API** (Tier 1 ya configurado por el usuario), manteniendo **Groq Whisper** para STT y **`server/services/tts.py`** para TTS (con Ollama local CPU-only como opción explícita).

#### Descomposición oficial de Stage 5 (`U-5.1`–`U-5.5`)

| Unidad | Descripción | Estado |
|---|---|---|
| `U-5.1` | Proveedor `GeminiProvider` (texto, visión nativa y base para tool calling, con perfiles `FAST`, `AGENT` y `VISION`, manteniendo Groq Whisper para STT, `server/services/tts.py` para TTS y Ollama solo explícito CPU-only sin fallback automático). | Publicada en `origin/main` (`81c5021`, `d3a5a98`; `767/767 OK` en `bwrap`, `27` pruebas en `tests/test_services_gemini.py`, auditorías independientes `RESUELTO`; sonda E2E real `3/3 OK`, `0` reintentos: `FAST` `gemini-3.5-flash-lite` `1543.9 ms`, `AGENT` `gemini-helium` `1511.2 ms` con `thinkingConfig: LOW` + `functionCall`, `VISION` `gemini-3.5-flash-lite` `1576.3 ms`) |
| `U-5.2` | Catálogo formal de herramientas, contratos tipados, permisos (`F-01`) y primeras herramientas útiles de PC (archivos/descargas recientes, apertura segura, estado del sistema). | Publicada en `origin/main` (`c313cad`, `5ec954a`, `65f0be3`; `787/787 OK` en `bwrap`, `18` pruebas base + `2` de alineación en `tests/test_tools_u52.py`, `3/3` auditorías `RESUELTO`, sonda E2E real `4/4 PASS`) |
| `U-5.3` | Planificador y bucle agéntico acotado (tope de pasos/tokens/tiempo, evaluación objetiva de `Resultado`, replanificación, separación `respuesta_voz` vs. `detalle` y freno ante `ResourceManager` en modo `JUEGO`). | Publicada en origin/main (`ce4942b`, `c01e89f`; `800/800 OK` en `bwrap`, `13` pruebas en `tests/test_agente_u53.py`, `3/3` auditorías independientes `RESUELTO`: `madeline-arquitectura`, `madeline-seguridad`, `madeline-auditoria`; sonda E2E real `PASS`, `0` reintentos: `gemini-helium` perfil `AGENT` paso 1 `2793.73 ms` con `thoughtSignature` len `548`, paso 2 `1648.79 ms` reenviando `thoughtSignature` sin HTTP `400`, `thought_tokens` `58/148`, `cached_tokens` `null` bajo umbral mínimo del prompt, `buscar_archivos_recientes` `2508.74 ms` con `truncado_escaneo`/`tiempo_agotado=True`, `ResourceManager` `9.14 ms` refresh / `0.01 ms` caché, `llm_metrics.jsonl` con `0` fugas y `0` residuos) |
| `U-5.4` | Integración de `ytm-rs` (control completo de música por ánimo, artista, género, tema o playlist vía MPRIS + API local/IPC). | Publicada en origin/main (`78945cf`, `2bc8538`) + parche de endurecimiento `D1–D6` validado (`824/824 OK` en `bwrap`, `0` infracciones; histórico previo: `819/819 OK` en `bwrap`, `tests/test_u54_aeri_escenas.py`, `3/3` auditorías independientes `RESUELTO`: `madeline-arquitectura`, `madeline-seguridad`, `madeline-auditoria`; sonda E2E en vivo contra `Aeri`/`ytm-rs` en `ws://127.0.0.1:26540`: `leer_snapshot()` validado en vivo con `up_next=49`, `obtener_playlists()` degradación limpia `1.502s` en binario `v0.5.1` sin soporte, `buscar_musica_ytm` en `www.youtube.com/results` `0.670s` devolviendo `3` resultados con `video_id` válido, `enqueue` enviado por WS `ok=True` [sin reflejo inmediato en `up_next` de `v0.5.1`], y ciclo determinista `activar_escena('modo descanso')` → `deshacer_escena()` restaurando `perfil='DEFAULT'` y escritorio `4`, `0` residuos; endurecimiento `D1–D6`: `D1` `control_aeri.valor` tipado `"type": "number"` y `Optional[Union[int, float]]` sin `bool`/no finitos; `D2` triggers acotados en `TEMAS_TOOLS_CATALOGO` (`escenas`, `musica_aeri`); `D3` comandos WS de efecto observable (`enqueue`, `remove`, `move`, `jump`) exigen confirmación o cambio real en snapshot; `D4/D5` `deshacer_escena` sin `toggle` a ciegas + restauración de volumen previo, `activar_escena` con reintento de ventana lanzada y reporte honesto de fallos/parcial; `D6` ruta local 0-tokens en `RUTINAS` (`cerrar_distracciones=False`) respetando `F-01` y cabecera sincronizada; micro-sonda real Gemini `FAST` (`gemini-3.5-flash-lite`): HTTP `200`, `1523.5 ms`, `4` schemas `U-5.4` aceptados (`0` errores `400`); sonda real deep-link HTTPS `https://music.youtube.com/watch?v=n61ULEU7CO0` en Aeri `v0.5.1`: `PASS`, cambió pista a `n61ULEU7CO0` en la misma ventana única `ytm-rs`, `rc=0`, `0` residuos) |
| `U-5.5` | Integración E2E de Stage 5, pulido UX/personalidad, benchmark propio de modelos y cierre documental. | **Cerrada y validada (Stage 5 completo)** — Suite oficial `843` pruebas `OK (skipped=1)` en `bwrap` (`0` infracciones, avatar intacto; único `skip` en `scripts/benchmark_modelos_u55.py` no montado en `bwrap`, verificado aparte en sandbox con `--dry-run` y `benchmark_checks=OK`). `3/3` auditorías independientes (`madeline-arquitectura`, `madeline-seguridad`, `madeline-auditoria`) **`RESUELTO`**. Alcance cerrado: auto-play real en Aeri (`watch?v=`/`watch?v=...&list=...`, priorización oficial sobre fan/lyrics con fallback único antes de aceptar fan/lyrics, sin mezcla de `playlist_id` ajeno, `encolar=True` sin `video_id` → `FAILURE`, aviso `auto_play_confirmado=False` en playlist pausada, validación estricta de deep-links en `validar_deeplink_youtube`), variantes naturales y referentes contextuales con `calcular_edad`, personalidad `FAST` acotada (`formatear_respuesta_voz` 320c/2 frases, `<datos_herramienta>` con escape `</` anti prompt-injection, `PATRON_AFIRMA_ACCION` ampliado y aborto en fallos parciales multi-tool, exclusión de `tomar_captura`/`captura`/`respuesta_busqueda` y `F-01` intacto), cierre de 2 bypasses `F-01` de `cerrar_aplicacion` en frases mixtas y `CORRECCION_USUARIO`, afinado `FAST` vs `AGENT`, suite `tests/test_stage5_e2e_u55.py` y CLI `scripts/benchmark_modelos_u55.py`. Benchmark real `--live` (14 casos, `1m9s`, `0` residuos, sin secretos): `gemini-3.5-flash-lite` `OK`, Tool Acc `100.0%`, `F-01 OK = SI`, brevedad voz `50.0%`, latencia med `733.9 ms`, tokens `42948/402/0/0`, costo est. `USD 0.004456`; `gemini-helium:low` `OK`, Tool Acc `100.0%`, `F-01 OK = SI`, brevedad voz `0.0%`, latencia med `1729.4 ms`, tokens `44416/426/0/907`, costo est. `USD 0.026207`; `gemini-helium:medium` `OK`, Tool Acc `100.0%`, `F-01 OK = SI`, brevedad voz `0.0%`, latencia med `1828.6 ms`, tokens `44416/413/0/1326`, costo est. `USD 0.027425`; `groq` `PARCIAL(4_err)`, Tool Acc `90.0%`, `F-01 OK = N/A`, brevedad voz `100.0%`, latencia med `472.1 ms`, tokens `6588/933/1280/0`, costo est. `USD 0.001356`. Residuales menores documentados para seguimiento posterior: (1) `B1` en `server/core/conversacion.py` (`abrir_aplicacion` en estado `PENDING` no registra `entidades_activas["aplicacion"]`), y (2) nota lateral de desambiguación `cerrar_aplicacion` en `server/madeline_server.py:6651-6666`. |

> **Nota técnica verificada en `U-5.3`:** preservación de `thoughtSignature` confirmada en sonda E2E real multi-turno con `gemini-helium` (perfil `AGENT`): devuelta en el paso 1 (len `548`) y reenviada intacta dentro de `partes_raw` en el paso 2 (`functionCall`/`functionResponse`) sin errores HTTP `400`.
>
> **Notas operativas de `U-5.2`:**
> - **Política `router_local` preservada (histórico `U-5.2`):** en `U-5.2` se mantuvo la ejecución directa de `cerrar_aplicacion`/`cerrar_todo` en `router_local` por compatibilidad con tests existentes; la compuerta `F-01` unificada regía en HTTP `/deck/accion`, `response.tool_calls` (con `break` inmediato en multitool), `abrir_archivo` ejecutable y `procesar_repeticion_accion`. **Actualización `d70f085` / `U-5.5`:** la ejecución directa previa de `cerrar_aplicacion`/`cerrar_todo` en `router_local` (incluyendo frases mixtas y `CORRECCION_USUARIO`) fue cerrada posteriormente en `d70f085` y `U-5.5`, exigiendo confirmación `F-01` unificada.
> - **Configuración fail-closed en `.env` local:** el uso real de herramientas de archivos/`wl-paste`/`xdg-open` requiere configurar `MADELINE_RUTA_DESCARGAS` y/o `MADELINE_RUTAS_ARCHIVOS` en `.env`.

### Stage 6 — Control del entorno
- Automatización real del navegador (motor dedicado y sesión controlada, más allá de scraping HTTP y apertura de pestañas).
- Navegación e interacción con páginas web (DOM, clicks, espera de estado).
- Manejo controlado de formularios y descargas.
- Control seguro de aplicaciones (arranque, enfoque, cierre verificado por identidad de proceso/ventana).
- Interacción avanzada con ventanas y escritorios en Hyprland.
- Operaciones autorizadas con archivos y sistema bajo política granular de permisos.
- Percepción visual integrada como señal de verificación.
- Verificación obligatoria de postcondiciones tras cada acción.

#### Descomposición oficial de Stage 6 (`U-6.1`–`U-6.6`)

| Unidad | Descripción | Estado |
|---|---|---|
| `U-6.1` | Saneamiento de tools heredadas (`actualizar_sistema` eliminada, `verificar_actualizaciones` solo lectura conservada, `buscar_en_web` vieja deshabilitada del catálogo activo hasta `U-6.6`, reparación de `bluetooth`, telemetría `usage` en `analizar_pantalla`) y cierre de residuales `U-5.5` (`B1` y borde `F-01` en desambiguación `cerrar_aplicacion`/`cerrar_todo`). | **Cerrada y validada** — `849` pruebas `OK (skipped=1)` en `bwrap` (`25.738s`, `0` infracciones, avatar intacto; único `skip` heredado de `scripts/benchmark_modelos_u55.py` no montado en `bwrap`), `tests/test_u61_saneamiento_tools.py`, `3/3` auditorías independientes (`madeline-arquitectura`, `madeline-seguridad`, `madeline-auditoria`) `RESUELTO`; nuevos conteos: `len(ms.tools)==26`, `len(catalogo_unificado_gemini())==33`, `COMANDOS==51`. |
| `U-6.2` | Portapapeles completo (`wl-copy` + `wl-paste --primary`) y control de audio PipeWire (`wpctl`: cambio de sink audífonos ↔ parlantes con postcondición + mute/estado de micrófono). | **Cerrada y validada** — Suite oficial `856` pruebas `OK (skipped=1)` en `bwrap` (`27.980s`, `0` infracciones, avatar intacto; único `skip` heredado de `scripts/benchmark_modelos_u55.py`), `tests/test_u62_entorno_audio_portapapeles.py`, `3/3` auditorías independientes (`madeline-arquitectura`, `madeline-seguridad`, `madeline-auditoria`) `RESUELTO`; conteos: `len(ms.tools)==26`, `len(catalogo_unificado_gemini())==37`, `COMANDOS==55`. Verificación `wl-paste --help`: `--no-newline` evita añadir `\n` espurio y preserva bytes exactos (con y sin `\n` final) y textos `2001..8000` chars. Micro-sonda PipeWire en host real (solo lectura): `wpctl get-volume @DEFAULT_AUDIO_SOURCE@` → `Volume: 1.00`; 4 sinks (`36` `minecraft_obs`, `71` `PD100X Podcast Microphone` default `RUNNING`, `73` `Audio Interno Estéreo analógico` `SUSPENDED` con puertos compartidos `analog-output-speaker` y `analog-output-headphones`, `86` `HDMI` `SUSPENDED`). Nota: soporte `pactl set-sink-port` documentado para alcance futuro si se requiere alternar entre los 2 puertos del sink `73`. |
| `U-6.3` | Escenas Hyprland v2 por workspaces (`si_ya_abierta`: `mover` / `nueva_ventana` / `ignorar` vía `hyprctl clients -j` + manejo de ventanas lentas/launchers), corrección del bug real donde `"abre <app> en el escritorio X"` abre en el escritorio actual pero afirma haberla abierto en X (verificación real de postcondición), cierre verificado de procesos (`F-03`, retirar `pkill -i -f`) y soporte opcional de No Molestar vía `swaync-client`. | Pendiente |
| `U-6.4` | Lectura acotada de PDFs y documentos locales usando `pdftotext`/`pdfinfo` (`poppler`, ya instalados en el host, sin nuevas dependencias en `.venv`) + límites estrictos y protección anti prompt-injection. | Pendiente |
| `U-6.5` | Temporizador / Pomodoro integrado con Noctalia (barra activa confirmada; JSON atómico + endpoint + aviso por voz y `notify-send`). | Pendiente |
| `U-6.6` | Reconstrucción limpia y asíncrona de `buscar_en_web` v2 + suite E2E de cierre de Stage 6. | Pendiente |

> **Diferido fuera de `U-6.1`–`U-6.6`:** automatización DOM/navegador con Playwright (`D-01`) queda diferida para después de Stage 6.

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
  - **Android se mantiene como aplicación compañera** (no se reemplaza ni se asume sin evaluación que el código móvil actual sea directamente la app de escritorio). La instalación del APK, `flutter test` y las pruebas físicas de Android quedan **diferidas oficialmente a Stage 9** junto con el desarrollo e integración de la aplicación de escritorio Linux.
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
- **Estado tras U-4.3C (publicado en `1e9422b` / `67f3ca9`):** resuelto en `server/madeline_server.py` (`crear_proveedor_llm()` conectado en `lifespan` / `_crear_proveedores`).

#### Hallazgo A-02 — Acceso directo al global `llm_provider` y `model=MODEL` ("openai/gpt-oss-120b") incompatible con Ollama
- **Archivo y ubicación:** `server/madeline_server.py:62`, `4429-4436` (`resumir_busqueda`), `4876-4899` (`procesar_mensaje`)
- **Clasificación:** Defecto actual confirmado (bloqueante para selección explícita de Ollama).
- **Estado comprobado:** Tanto `resumir_busqueda()` como `procesar_mensaje()` leen el global `llm_provider` directamente (en vez de `obtener_llm_provider()`) y pasan explícitamente `model=MODEL` (`"openai/gpt-oss-120b"`). En `OllamaProvider._construir_payload()` (`server/services/llm/providers/ollama.py:253`), `target_model = solicitud.model or self._default_model`.
- **Consecuencia técnica:** Al activar `OllamaProvider`, ambos flujos enviarían `"openai/gpt-oss-120b"` a Ollama en lugar de `qwen2.5:3b` (`MADELINE_OLLAMA_MODEL`), fallando la inferencia conversacional.
- **Etapa / unidad:** Stage 4.3 — `U-4.3C`.
- **Prioridad:** Crítica para `U-4.3C`.
- **Recomendación:** Resolver el proveedor mediante `obtener_llm_provider()` y enviar `model=MODEL` solo si el proveedor es `"groq"` (o `None` para que cada proveedor use su `default_model`).
- **Estado tras U-4.3C (publicado en `1e9422b` / `67f3ca9`):** resuelto (`obtener_llm_provider()` y modelo resuelto por proveedor sin enviar `"openai/gpt-oss-120b"` a Ollama).

#### Hallazgo A-03 — `analizar_pantalla()` acoplado a `obtener_llm_provider()` rompería visión al seleccionar Ollama
- **Archivo y ubicación:** `server/madeline_server.py:778-784`, `server/services/llm/providers/ollama.py:838-849`, `tests/test_llm_core_integration.py:859-880`
- **Clasificación:** Defecto actual confirmado frente a la decisión funcional de `U-4.3C`.
- **Estado comprobado:** `analizar_pantalla()` llama a `obtener_llm_provider().analizar_vision(...)`. `OllamaProvider.analizar_vision()` lanza explícitamente `LLMProviderError`. Al mismo tiempo, los tests de integración existentes inyectan su doble de pruebas usando únicamente `fijar_llm_provider(mock_provider)`.
- **Consecuencia técnica:** Con `MADELINE_LLM_PROVIDER=ollama`, analizar la pantalla fallaría en lugar de usar Groq; y separar visión ingenuamente sin respetar `fijar_llm_provider` rompería los tests actuales de visión.
- **Etapa / unidad:** Stage 4.3 — `U-4.3C`.
- **Prioridad:** Alta.
- **Recomendación:** Incorporar `obtener_vision_provider()` / `fijar_vision_provider()` en `madeline_server.py` usando `GroqProvider` para visión cuando el proveedor conversacional sea Ollama (preservando delegación en dobles de prueba inyectados vía `fijar_llm_provider` si no hay override explícito de visión).
- **Estado tras U-4.3C (publicado en `1e9422b` / `67f3ca9`):** resuelto (visión y STT permanecen en Groq preservando inyección para pruebas).

#### Hallazgo A-04 — Requisito incondicional de `GROQ_API_KEY` y cliente `Groq` global al importar
- **Archivo y ubicación:** `server/madeline_server.py:52-58`, `4390-4418` (`_llamar_groq` legacy)
- **Clasificación:** Deuda técnica.
- **Estado comprobado:** Importar `madeline_server.py` exige `GROQ_API_KEY` (`raise RuntimeError` si falta) e instancia `client = Groq(...)` a nivel de módulo. `tests/test_llm_core_integration.py:805-809` verifica que `ms.client.audio.transcriptions` y `ms.llamar_groq` sigan existiendo por compatibilidad legacy. `GroqSTTProvider` en `server/services/stt/providers/groq.py:87` recibe ese `client` en `madeline_server.py:106-111`, aunque `routers/audio.py:26-50` ya consume correctamente `Depends(get_stt_provider)`.
- **Consecuencia técnica:** Con la decisión vigente de mantener Visión y STT en Groq también bajo `MADELINE_LLM_PROVIDER=ollama`, la clave sigue siendo necesaria para esas modalidades, pero acoplarla al `import` impide arrancar el módulo si en un entorno o prueba solo se usara texto local sin clave Groq.
- **Etapa / unidad:** Stage 4.3 — `U-4.3C` (evaluar política de validación) / Stage 4.6.
- **Prioridad:** Media.
- **Recomendación:** Confirmar con el usuario si `GROQ_API_KEY` sigue siendo obligatoria al arranque (por Visión + STT) o si se difiere el error hacia Visión/STT cuando `MADELINE_LLM_PROVIDER=ollama`. No existen coordinadores ni `OllamaServerManager` duplicados actualmente en el repositorio.
- **Estado tras U-4.3C (publicado en `1e9422b` / `67f3ca9`):** mitigado inicialmente en `_crear_proveedores`.
- **Estado actual — `RESUELTO` (cierre técnico local, pendiente de commit/push):** `server/madeline_server.py` ya no exige `GROQ_API_KEY` al importar ni al iniciar con `MADELINE_LLM_PROVIDER=ollama`; la validación queda diferida al instanciar o usar proveedores Groq (`server/madeline_server.py:466, 651, 756, 1572`), cubierto por `tests/test_runtime.py` dentro de `740/740 OK` vía `bash tests/ejecutar_aisladas.sh` (`bwrap`).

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
- **Estado tras U-4.3C (publicado en `1e9422b` / `67f3ca9`):** resuelto (`server/memoria.py` usa exclusivamente la unidad gestionada `11435` coordinada por `OllamaCoordinator` / `ResourceManager`, sin `11434`, sin auto-arranque y compartiendo `MADELINE_OLLAMA_KEEP_ALIVE`).

#### Hallazgo B-02 — Bloqueo del event loop por operaciones síncronas de memoria y threads en segundo plano sin gobierno
- **Archivo y ubicación:** `server/madeline_server.py:3810-3818` (`ejecutar_comandos_locales_async`), `3153-3175`, `5218`; `server/memoria.py:212-214` (`guardar_en_segundo_plano`), `315-331` (`rellenar_embeddings`)
- **Clasificación:** Defecto actual confirmado / Deuda técnica.
- **Estado comprobado:** Aunque `contexto_recuerdos()` ya usa `asyncio.to_thread` (`madeline_server.py:4830`), los comandos `memoria_guardar`, `memoria_olvidar` y `memoria_consultar` se invocan síncronamente dentro de `ejecutar_comandos_locales_async()`, bloqueando el event loop hasta 5 s durante SQLite + HTTP `/api/embed`. Además, `guardar_en_segundo_plano()` y `if __name__ == "__main__":` crean `threading.Thread(..., daemon=True)` no rastreados ni cancelables en shutdown. `rellenar_embeddings()` no cede el paso explícitamente ante solicitudes conversacionales en cola.
- **Consecuencia técnica:** Congelamiento del loop de FastAPI al guardar/consultar/olvidar recuerdos y riesgo de hilos huérfanos intentando usar SQLite o `OllamaCoordinator` mientras Ollama se detiene en el apagado.
- **Etapa / unidad:** Stage 4.3 — `U-4.3C`.
- **Prioridad:** Alta.
- **Recomendación:** Mantener `memoria.py` síncrono; ejecutar `memoria_guardar`/`memoria_olvidar`/`memoria_consultar` vía `await asyncio.to_thread(...)` en `ejecutar_comandos_locales_async`; usar un único worker secuencial acotado con evento de parada (`detener_tareas_memoria()`) en `memoria.py` y ceder inmediatamente en `rellenar_embeddings()` cuando `slot_embedding` o `ResourceManager` denieguen acceso.
- **Estado tras U-4.3C (publicado en `1e9422b` / `67f3ca9`):** resuelto (operaciones bloqueantes de memoria fuera del event loop y worker efímero acotado/drenable en shutdown).

#### Hallazgo B-03 — Persistencia y concurrencia de SQLite en `memoria.py`
- **Archivo y ubicación:** `server/memoria.py:50-71` (`_db`, `_lock`), `189-209`, `315-331`
- **Clasificación:** Deuda técnica (aceptable para carga actual, mejorable para `U-4.3C` / Stage 7).
- **Estado comprobado:** Usa una única conexión global `sqlite3.connect(RUTA_DB, check_same_thread=False)` protegida por `threading.Lock` en escrituras/búsquedas, aunque `recuerdos_sobre()` en modo sin tema (`memoria.py:267-270`) y `_por_palabras_clave()` (`memoria.py:160`, llamado dentro de `_lock` en `buscar`/`recuerdos_sobre`/`olvidar`) leen la conexión; no tiene `PRAGMA journal_mode=WAL` ni `busy_timeout`.
- **Consecuencia técnica:** Bajo concurrencia entre `contexto_recuerdos()` (`to_thread`), `recuerdos_sobre()` sin lock y el worker de fondo, podría producirse contención o error de hilo si una lectura corre fuera de `_lock`.
- **Etapa / unidad:** Stage 4.3 — `U-4.3C` (proteger lectura de `recuerdos_sobre` bajo `_lock`) y Stage 8 (evaluar WAL/timeout).
- **Prioridad:** Media.
- **Recomendación:** Proteger toda operación sobre `_db()` con `_lock` en `U-4.3C` y serializar escrituras en segundo plano mediante un único worker secuencial.
- **Estado tras U-4.3C (publicado en `1e9422b` / `67f3ca9`):** resuelto en el alcance de `U-4.3C` (protección concurrente SQLite, `busy_timeout`/WAL y `rollback()` atómico).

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
- **Estado tras U-4.3C (publicado en `1e9422b` / `67f3ca9`):** resuelto (`lifespan` + `MadelineRuntime` en `server/core/runtime.py` con orden y cierre verificado).

#### Hallazgo C-02 — `reiniciar_servidor_madeline()` ejecuta `os.execv` sin cerrar FastAPI ni drenar Ollama/memoria
- **Archivo y ubicación:** `server/madeline_server.py:341-359`
- **Clasificación:** Defecto potencial / Deuda técnica.
- **Estado comprobado:** Dispara `threading.Timer(6, _reemplazar_proceso_madeline)` y llama a `os.execv(sys.executable, ...)`. `os.execv` reemplaza la imagen del proceso sin ejecutar handlers `atexit` ni `lifespan` shutdown de FastAPI.
- **Consecuencia técnica:** Si una unidad transitoria `madeline-ollama-11435-*.service` estuviera activa, quedaría huérfana tras un autodespliegue/reinicio por voz hasta que expire o falle el puerto `11435` al reintentar.
- **Etapa / unidad:**
  - **Drenaje mínimo (protección de recursos gestionados):** evaluar en el diseño de `U-4.3C` (`C4`) qué drenaje mínimo síncrono/acotado resulta necesario antes de `os.execv` (p. ej. señalar parada de memoria y detener la unidad gestionada Ollama si estuviera activa). **No autoriza una reestructuración completa del mecanismo de reinicio dentro de `U-4.3C`.**
  - **Mejoras estructurales del supervisor y recuperación de trabajos:** permanecen en **Stage 7**, sin adelantarse.
- **Prioridad:** Media-Alta (en su alcance acotado de drenaje cuando se opere con Ollama gestionado).
- **Recomendación:** Determinar en la planificación técnica de `U-4.3C` el drenaje mínimo imprescindible para no dejar huérfanos los recursos propios de Madeline, posponiendo cualquier rediseño del supervisor y recuperación tras reinicios a `Stage 7`.
- **Estado tras U-4.3C (publicado en `1e9422b` / `67f3ca9`):** drenaje mínimo acotado abordado dentro de `U-4.3C`; la reestructuración del supervisor y recuperación tras reinicios permanecen en `Stage 7`.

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
- **Consecuencia técnica:** **Defecto confirmado:** `/deck/accion` ejecuta acciones destructivas (`control_energia`, `cerrar_todo`) sin exigir confirmación propia verificada en backend. **Alcance de acceso:** quién pueda invocarlo depende de la autenticación efectiva y de la accesibilidad real de red descritas en `F-02`.
- **Etapa / unidad:** Corrección transversal / Stage 1–3 (contrato de seguridad) y Stage 8 (endurecimiento); **requiere decisión del usuario sobre si se corrige antes de Stage 5** (verificando impacto en la app móvil `pantalla_deck.dart`).
- **Prioridad:** Alta (riesgo de pérdida de datos del usuario).
- **Recomendación:** Exigir confirmación explícita (o bandera de confirmación verificada en UI/backend) para `control_energia` y `cerrar_todo` también en `/deck/accion`.
- **Estado actual — `RESUELTO` (cierre técnico local y auditoría independiente aprobados; pendiente de commit/push):** challenge-confirm verificado en backend (`server/routers/deck.py`, `server/core/models.py`: nonce criptográfico, vinculación exacta a herramienta y argumentos canónicos, TTL de 30 s, consumo atómico de un solo uso) para `control_energia`, `cerrar_todo` y `cerrar_aplicacion`; adaptación en `mobile/lib/conexion.dart` y `mobile/lib/pantalla_deck.dart` (con guarda `mounted`); protección autenticada de `/audios/` y guarda de reproducción en `server/routers/audio.py`, `server/services/tts.py` y `mobile/lib/pantalla_principal.dart`. Pruebas backend `740/740 OK` (`bwrap`) y pruebas HTTP controladas aprobadas; pruebas físicas Android y `flutter test` diferidas a Stage 9.

#### Hallazgo F-02 — Servidor enlazado a todas las interfaces y sin autenticación efectiva cuando `MADELINE_TOKEN` está vacío (rutas `/captura/` y `/audios/` sin token)
- **Archivo y ubicación:** `server/madeline_server.py:167-188` (`verificar_token`, `RUTAS_SIN_TOKEN`), `5219` (`host="0.0.0.0"`)
- **Clasificación:** Deuda técnica / Riesgo de seguridad por defecto.
- **Estado comprobado:** El servidor escucha en `0.0.0.0:8000`. Si `MADELINE_TOKEN` está vacío en `.env`, el middleware deja pasar **todas** las peticiones remotas sin autenticación (solo imprime un aviso en consola). Además, `RUTAS_SIN_TOKEN = ("/audios/", "/captura/")` exime de token desde la red a cualquier archivo de captura/audio por nombre aleatorio (aunque `/bandeja/{id}` sí pide token).
- **Consecuencia técnica:** En código está comprobado que el middleware omite la autenticación cuando `MADELINE_TOKEN` está vacío y excluye `/audios/` y `/captura/` en `RUTAS_SIN_TOKEN`. El acceso efectivo desde otros equipos depende de las interfaces activas, firewall, router y conectividad del entorno (pendientes de verificación). Existe riesgo de acceso no autorizado desde redes alcanzables —incluyendo ejecución de acciones y lectura de endpoints— así como riesgo asociado en las rutas excluidas de autenticación (`/audios/`, `/captura/`) frente a peticiones sin cabecera `X-Madeline-Token`.
- **Etapa / unidad:** Stage 8 (Seguridad y permisos) o corrección puntual autorizada por el usuario.
- **Prioridad:** Alta (política segura por defecto).
- **Recomendación:** Política segura por defecto propuesta: si `MADELINE_TOKEN` está vacío, aceptar **únicamente** loopback (`127.0.0.1`, `::1`) o enlazar a `127.0.0.1` salvo opt-in explícito para acceso LAN con token obligatorio; en Stage 8/9 unificar autenticación para media/capturas mediante token de un solo uso o cabecera firmada.
- **Estado actual — `RESUELTO` (código + evidencia real de host en CachyOS; pendiente de commit/push):**
  - *Código:* middleware fail-closed restringido a loopback cuando `MADELINE_TOKEN` está vacío, `resolver_host_servidor()` con bind `127.0.0.1` sin token y `0.0.0.0`/configurable con token (`server/madeline_server.py:1006-1039, 6262`), `RUTAS_SIN_TOKEN = ()` (sin exenciones para `/captura/` ni `/audios/`), validación estricta `PATRON_ID_CAPTURA` (`server/services/screen.py`, `server/routers/sistema.py`); auditado independientemente (`RESUELTO`) y verificado en `740/740 OK` (`bwrap`).
  - *Evidencia real de host en CachyOS (27/12/2026):* `pid 911` escuchando con `MADELINE_TOKEN`, `ufw` activo (`default deny incoming`), reglas `8000/tcp` IPv4 e IPv6 `Anywhere` eliminadas (bloqueando `ham0` e IPv6 público) y acceso restringido exclusivamente a `192.168.1.0/24`.

#### Hallazgo F-03 — `cerrar_aplicacion()` utiliza `pkill -i -f` sin verificación de identidad
- **Archivo y ubicación:** `server/madeline_server.py:239-297` (`cerrar_aplicacion`)
- **Clasificación:** Deuda técnica / Riesgo de seguridad e integridad.
- **Estado comprobado:** `cerrar_aplicacion()` ejecuta `subprocess.run(["pkill", "-i", "-f", proceso])`, coincidencia insensible a mayúsculas sobre toda la línea de comandos (`-f`), sin comprobar UID, ventana Hyprland ni nombre exacto del ejecutable. (Contrasta con `mover_ventana` que sí verifica `address`, y con `OllamaServerManager` que verifica `pidfd`/`starttime`/`cgroup`).
- **Consecuencia técnica:** Un patrón corto como `"code"` o `"java"` puede matar procesos no deseados (p. ej. scripts o herramientas de desarrollo que contengan la subcadena en su ruta o argumentos).
- **Etapa / unidad:** Stage 6 (Control seguro de aplicaciones y procesos) / Stage 8.
- **Prioridad:** Media-Alta.
- **Recomendación:** Migrar hacia cierre por `pid` / `address` de Hyprland o nombre exacto de binario + verificación de UID, y pedir confirmación si afecta múltiples instancias.

#### Tratamiento obligatorio y auditoría específica para `F-01` y `F-02`
- **Auditoría específica requerida:** Ambos hallazgos (`F-01` y `F-02`) requieren una auditoría específica de seguridad antes de implementar cambios. No se implementan correcciones dentro de esta tarea documental y **no debe asumirse que su solución pertenece automáticamente a `U-4.3C`** ni se altera el alcance de `U-4.3C`.
- **Requisitos de auditoría para `F-01` — Operaciones destructivas:**
  - Las operaciones destructivas (`control_energia`, `cerrar_todo` en `/deck/accion`) requieren autorización explícita.
  - La autorización debe comprobarse en el **backend**; no basta con que la aplicación Android o la interfaz muestren un diálogo de confirmación.
  - Deben revisarse los consumidores existentes (`mobile/lib/pantalla_deck.dart`, `mobile/lib/conexion.dart`, clientes locales) y mantenerse los contratos legítimos.
  - No implementar ninguna corrección ahora.
- **Requisitos de auditoría para `F-02` — Autenticación y exposición de red:**
  - La auditoría debe distinguir explícitamente los siguientes planos (sin afirmar que escuchar en `0.0.0.0` implique automáticamente exposición pública a Internet):
    1. Dirección de escucha del servidor (`0.0.0.0`).
    2. Accesibilidad real desde la red local (LAN).
    3. Posible accesibilidad desde Internet.
    4. Reglas de firewall, router/NAT y entorno de despliegue.
    5. Comportamiento del middleware cuando `MADELINE_TOKEN` está vacío.
    6. Rutas excluidas de autenticación en `RUTAS_SIN_TOKEN`, incluidas `/audios/` y `/captura/`.
    7. Compatibilidad con los consumidores Android (`mobile/`) y clientes locales autorizados (`scripts/`).
  - En dicha auditoría deben separarse claramente:
    - **Hallazgos comprobados en código:** escucha en `0.0.0.0:8000`, omisión de verificación de token cuando `MADELINE_TOKEN` está vacío, y exclusión de `/audios/` y `/captura/` en `verificar_token`.
    - **Riesgos potenciales:** acceso no autorizado en LAN compartida o exposición mayor si existiera redirección/apertura de puertos.
    - **Aspectos pendientes de verificación:** reglas activas de firewall en el host, configuración del router/entorno de red y comportamiento de cabeceras en reproducción de medios/capturas de Android.
  - Mantener la política segura por defecto como objetivo de diseño y no implementar correcciones ahora.
- **Compuerta obligatoria previa a Stage 5:** Antes de iniciar `Stage 5`, `F-01` y `F-02` deben estar resueltos **o** contar con una decisión explícita, documentada y justificada del usuario que autorice continuar.
- **Dictamen vigente (27/12/2026):** **Compuerta obligatoria previa a Stage 5: SATISFECHA.** `F-01` y `F-02` quedaron resueltos en código, auditados independientemente (`RESUELTO`), validados en `740/740 OK` (`bwrap`) y confirmados en host real CachyOS el 27/12/2026; pendiente únicamente publicación Git.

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
- **Estado tras U-4.3C (publicado en `1e9422b` / `67f3ca9`):** `README.md` y `.env.example` sincronizados en este cierre documental; textos históricos menores en `resource_manager.py` quedan como deuda menor fuera de este cambio.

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

Se proponen a consideración del usuario para decidir su ubicación tras evaluar dependencias y alcance, sin alterar el orden actual (`U-4.3C`):
1. **Auditoría específica y resolución de `F-01` y `F-02`** (operaciones destructivas sin confirmación en `/deck/accion` y política segura por defecto con `MADELINE_TOKEN` vacío/rutas exentas): **compuerta obligatoria previa a Stage 5 SATISFECHA** — ambos resueltos en código, auditados independientemente, validados en `740/740 OK` (`bwrap`) y confirmados en host real CachyOS (27/12/2026); pendiente únicamente publicación Git.
2. **Mecanismo general de reinicio y recuperación tras reinicios (`C-02`):** la reestructuración completa del supervisor y recuperación de trabajos permanece en `Stage 7`; dentro de `U-4.3C` solo se evaluará el drenaje mínimo necesario para proteger los recursos gestionados.

### I. Puntos que NO pudieron verificarse en esta auditoría

1. **Roadmap histórico previo en el repositorio:** No existía un archivo de `MADELINE MASTER ROADMAP` previo en el workspace; las etapas históricas Stages 1–4 se verificaron contra los commits de `git log` y el documento de traspaso aportado por el usuario.
2. **Validación E2E real con `systemd --user` + Ollama (`U-4.3B` / `U-4.3C`) y sondas Groq:** Ollama CPU-only + `nvidia-smi` permanece verificado (`5/5 OK`). Se ejecutaron sondas reales Groq: STT OK (`434.5 ms`); texto `openai/gpt-oss-120b` conectó (`331.7 ms`) con respuesta vacía por `max_tokens=20` sin `reasoning_effort="low"`; visión `qwen/qwen3.8-27b` devolvió `403 model_permission_blocked_org` en Groq Console. Esto queda documentado como limitación externa de cuenta **no bloqueante para Stage 5** por decisión del usuario (en Stage 5 se evaluará migrar cerebro agéntico y visión a Gemini API Tier 1 manteniendo Groq Whisper para STT y `server/services/tts.py` para TTS).
3. **Suite de Flutter (`mobile/`):** `flutter test`, generación/instalación de APK y pruebas físicas Android quedan **diferidas oficialmente a Stage 9** junto a la aplicación de escritorio (código móvil preservado e inspeccionado estáticamente).
4. **Integración en vivo con Hyprland, Quickshell (`avatar/shell.qml`) y Noctalia (`noctalia/madeline-recados`):** Inspeccionados estáticamente en código sin ejecución en sesión gráfica ni mediciones de latencia/consumo en vivo (`nvidia-smi` sí fue verificado en la corrida E2E real de `U-4.3C`).

---

## 6. Gobernanza, Cierre de Unidades y Control de Alcance

### 6.1. Regla central

> **Proponer libremente, advertir inmediatamente y ejecutar desviaciones solamente con autorización explícita.**

Antigravity puede investigar, proponer y documentar mejoras de cualquier etapa sin restricciones, pero ninguna modificación de código, configuración, arquitectura o roadmap puede ejecutarse fuera del alcance autorizado.

### 6.2. Criterios generales de cierre de unidades

Una unidad del roadmap **solo puede declararse completada** cuando se cumplen las seis condiciones siguientes:
1. Su alcance fue respetado.
2. Sus criterios de aceptación fueron comprobados.
3. Los tests pertinentes fueron ejecutados.
4. Las limitaciones de validación fueron documentadas.
5. No existen regresiones conocidas sin justificar.
6. Se registraron commit y evidencia correspondiente cuando haya sido autorizado publicar.

Debe diferenciarse expresamente entre estados distintos (**no tratarlos como equivalentes**):
- **Implementación terminada:** cambios de código escritos conforme al alcance.
- **Tests automatizados aprobados:** pruebas unitarias o de integración ejecutadas con resultado satisfactorio (indicando mocks/fakes empleados).
- **Validación E2E real:** ejecución real contra dependencias/servicios reales cuando el entorno lo permite.
- **Validación en hardware del usuario:** verificación en el equipo de destino (CachyOS, Hyprland, i5-7300HQ, GTX 1050 intacta, PipeWire, Android real).
- **Publicación GitHub:** staging, commit y push ejecutados tras revisión del diff y autorización explícita.

### 6.3. Formato obligatorio para futuros informes

Todo informe de diseño, implementación, auditoría o cierre de unidad **debe** incluir este encabezado estructurado:

#### Ubicación en MADELINE MASTER ROADMAP
- **Stage y unidad exacta:** (ej. `Stage 4.3 — U-4.3C`)
- **Objetivo:** (objetivo oficial de la unidad según este roadmap)
- **Estado real:** (`Pendiente` | `En diseño` | `Implementación terminada` | `Tests automatizados aprobados` | `Validación E2E real` | `Validación en hardware del usuario` | `Publicación GitHub`)
- **Contribución al objetivo general:** (capacidad concreta que habilita)
- **Pendientes:** (criterios o validaciones aún no demostrados)
- **Dependencias:** (unidades o requisitos previos necesarios)
- **Siguiente unidad prevista:** (próxima unidad oficial del roadmap)

Además: no inventar etapas ni subunidades, no confundir pruebas con mocks con validación E2E real, y no marcar capacidades como completas sin evidencia funcional observada.

### 6.4. Control de alcance y detección de desviaciones

Antes de modificar código, configuración, dependencias, arquitectura o el propio roadmap, Antigravity debe contrastar la solicitud con este documento y el estado real del repositorio.

Si una solicitud:
- Se adelanta a una etapa o unidad que todavía no corresponde.
- Omite pasos, dependencias o criterios de aceptación pendientes.
- Intenta implementar capacidades de etapas posteriores.
- Mezcla varias unidades sin justificación técnica.
- Amplía el alcance de la unidad actualmente autorizada.
- Contradice decisiones arquitectónicas o principios establecidos.
- Propone cerrar una etapa o unidad sin evidencia suficiente.

Antigravity debe **detenerse antes de modificar archivos** e informar:
1. Qué parte de la solicitud se desvía del roadmap.
2. En qué Stage y unidad estamos actualmente.
3. Qué pasos o dependencias se estarían omitiendo.
4. Qué riesgos técnicos o de planificación implica.
5. Qué alternativa respeta el roadmap.
6. Qué autorización o decisión necesita del usuario para continuar.

**Diferenciación de seguridad e integridad:** Los hallazgos críticos de seguridad o integridad deben informarse inmediatamente y recibir tratamiento prioritario, sin introducir cambios fuera del alcance autorizado sin aprobación explícita.

### 6.5. Reglas estrictas de autorización

- **Una autorización para investigar no autoriza implementar.**
- **Una autorización para implementar no autoriza staging, commit ni push.**
- **Una autorización para modificar documentación no autoriza automáticamente publicar esa documentación.**
- **Commit y push (`git add`, `git commit`, `git push`) requieren siempre autorización explícita.**
- **No asumir autorización implícita:** nunca interpretar entusiasmo, aprobación conceptual o frases ambiguas como autorización de ejecución o de desviación de alcance.
- Si el usuario confirma explícita y conscientemente una desviación, debe documentarse su impacto en el roadmap antes de proceder.

**El roadmap gobierna el orden del desarrollo. El usuario conserva la autoridad para aprobar excepciones, pero esas excepciones deben ser conscientes, explícitas y documentadas.**
