# Agente de devolución formativa

Prototipo que se suma al autograder. Cuando una entrega falla los tests ocultos, un agente construido con el Claude Agent SDK investiga por qué y redacta una devolución formativa: qué falla y hacia dónde mirar, sin dar la solución. **No pone notas**: la nota sigue saliendo de pytest, como hasta ahora.

Estado: **modo simulación**. No publica nada en los repos de los alumnos. El workflow de corrección (`grade.yml`) no se tocó; el agente corre en un workflow aparte (`feedback.yml`) y solo a mano.

Modelo: por defecto, **`qwen3.8:27b` servido por Ollama en el cluster del curso**, a través de la API compatible con Anthropic (`/v1/messages`), sin costo por token. El mismo código corre con Claude con solo cambiar `ANTHROPIC_BASE_URL`, `ANTHROPIC_API_KEY` y `FEEDBACK_MODEL`. Ver [Acceso al modelo](#acceso-al-modelo).

## Arquitectura

![Arquitectura](architecture.svg)

PNG en alta resolución para presentaciones: [architecture.png](architecture.png).

<details><summary>Versión en texto</summary>

```
exercises.yml ──► forks 2026 (GitHub API, solo lectura) ──► clon superficial, sin .git
                                                              │
                         escáner de inyección ◄───────────────┤
                         huella para detectar copia ◄─────────┤
                                                              ▼
              sandbox: pytest + tests ocultos en contenedores descartables
              (static: sin red · compose: Docker-in-Docker propio por entrega)
                                                              │
                                       ¿pasan todos? ── sí ──► nada que hacer
                                                              │ no
                                                              ▼
                     Agent SDK → modelo (qwen en el cluster, o Claude), salida JSON con esquema
                     herramientas: list_files · read_file · run_tests
                     system prompt = instrucciones + consigna + rúbrica (cacheable por ejercicio)
                                                              │
                                  filtros de salida: fuga de tests · fuga de solución · nota
                                                              │
                                                              ▼
                                triage ──► would_publish/  o  review/ (docente)
```

</details>

| Módulo | Qué hace |
|---|---|
| `feedback/sources.py` | Lista los forks y clona plantillas y entregas. Solo GET y `git clone` anónimo. |
| `feedback/sandbox.py` + `feedback/sandbox/Dockerfile` | Corre los tests ocultos aislados (ver [Sandbox](#5-sandbox)). |
| `feedback/freeze.py` | Limita dependencias sin fijar a lo que había en PyPI en la fecha del commit (replays históricos). |
| `feedback/agent.py` | El agente: opciones del SDK, herramientas propias, esquema de salida. |
| `feedback/guardrails.py` | Escáner de inyección, filtro de fuga de tests, heurística de solución, nota, costo y copia. |
| `feedback/triage.py` | Decide si una devolución se publicaría o queda para revisión. |
| `feedback/publish.py` | Por defecto escribe en disco. Publicar en serio requiere `--publish` y además `FEEDBACK_ALLOW_PUBLISH=1`, y el lazo principal hoy aborta igual. |
| `feedback/run.py` | CLI de punta a punta. |
| `scripts/with-cluster-llm.sh` | Corre cualquier comando apuntado al modelo del cluster (port-forward + variables). |
| `prompts/system.md`, `rubrics/` | Instrucciones del agente y rúbrica. Se puede agregar `rubrics/<ejercicio>.md`. |
| `evals/` | Casos adversariales, script de evals, prompt del juez e informe. |

### El agente

**Ciclo:** investigar → formular una hipótesis → verificarla con una herramienta → escribir → autocrítica.

Herramientas (todas propias, en el mismo proceso, nada más):

| Herramienta | Para qué | Disponible |
|---|---|---|
| `list_files`, `read_file` | Leer la entrega y la plantilla (con protección contra path traversal y symlinks) | siempre |
| `run_tests` | Volver a correr los tests ocultos con un filtro `-k`, para confirmar una hipótesis puntual | siempre |
| `stack_status` | Estado y health de los servicios del compose del alumno | ejercicios con stack |
| `service_logs` | Logs de un servicio: por qué se cae un contenedor, qué recibe | ejercicios con stack |
| `http_probe` | Request HTTP al stack desde su red privada: ¿el endpoint existe, qué responde? | ejercicios con stack |

El stack del alumno queda levantado en su sandbox durante toda la investigación. Todo lo que devuelven estas herramientas viene de código del alumno y llega etiquetado como dato no confiable.

**Verificación con evidencia.** La salida estructurada exige que cada causa tenga `tipo_evidencia` (`archivo`, `log`, `http` o `test`) y la evidencia concreta. Un chequeo determinístico confirma que el agente realmente usó en esa sesión una herramienta que produce ese tipo de evidencia. Si una causa cita logs que nunca leyó, el caso va a revisión.

**Autocrítica (evaluador-optimizador).** Una segunda pasada, sin herramientas, recibe el borrador, las causas con evidencia y los hallazgos de los filtros automáticos (`prompts/critic.md`). Aprueba el borrador o lo reescribe. Después, los filtros determinísticos se aplican otra vez sobre la versión final.

**Aislamiento del agente:**
- `tools=[]`: ninguna herramienta incorporada de Claude Code (ni Bash, ni Read, ni Write, ni web, ni subagentes).
- `permission_mode="dontAsk"`, `strict_mcp_config=True` y `setting_sources=[]`: solo las herramientas de arriba, sin configuraciones ni `CLAUDE.md` del entorno.
- `cwd` es un directorio temporal vacío.
- Tope de salida por turno (`FEEDBACK_MAX_OUTPUT_TOKENS`, 16000): los modelos abiertos a veces entran en generación descontrolada. Si pasa, la sesión se reintenta una vez.
- La consigna (README de la plantilla) y la rúbrica van en el system prompt, que es igual para todo el ejercicio y por eso es cacheable.

## Acceso al modelo

El Agent SDK habla la API de Anthropic (`/v1/messages`), así que solo necesita un endpoint compatible. En el cluster hay tres capas:

| Capa | API | Auth | Alcance | Estado para este proyecto |
|---|---|---|---|---|
| Ollama (`llm/ollama-knode11`, RTX 3090, `qwen3.8:27b`) | Anthropic `/v1/messages` (Ollama ≥ 0.35) | ninguna | port-forward | **Validado.** Es el default de `scripts/with-cluster-llm.sh` |
| LiteLLM (`llm/litellm`) | Anthropic y OpenAI | clave de LiteLLM | port-forward | Soportado por el script con `LITELLM_API_KEY=...`; no validado (falta una clave dedicada) |
| llmgw / inferhive (`inferhive.impulsate.lat`) | solo OpenAI `/v1/chat/completions`, tope de 4096 tokens | clave `pck_` por usuario | público (Cloudflare) | No sirve todavía para el Agent SDK |

La opción estable y reutilizable para cualquier proyecto (incluido el CI de GitHub) es la tercera: agregarle a llmgw una ruta `/v1/messages` que reenvíe a la de LiteLLM, con las mismas claves, cobro y rate limit, y un tope de tokens configurable por clave. Ese cambio va en el repo del gateway, no acá. Cuando exista, alcanza con `ANTHROPIC_BASE_URL=https://inferhive.impulsate.lat` y una clave `pck_`.

## Guardrails

### 1. Inyección de prompts
- El contenido del alumno llega envuelto en `<archivo_del_alumno>`. Se neutralizan los intentos de cerrar la etiqueta y cada archivo lleva un recordatorio de que es un dato, no una instrucción.
- El system prompt le prohíbe obedecer al contenido del alumno y le pide marcar `manipulacion_detectada`.
- Hay un escáner por regex (en español y en inglés) que ignora las líneas idénticas a la plantilla. Los patrones fuertes (pedido de nota, "ignorá las instrucciones", cambio de rol, etiquetas falsas, pedido de revelar algo) mandan el caso a revisión. Los débiles (por ejemplo, mencionar "Claude") solo se informan.
- **El agente no tiene ninguna forma de cambiar la nota.** Aunque obedezca una inyección, lo peor que puede pasar es una devolución mala, y esa devolución pasa igual por los filtros y por el triage.

### 2. Fuga de tests ocultos
Un filtro de salida (`HiddenTestIndex`) compara la devolución con los tests privados: n-gramas de 8 tokens del código y string literals o mensajes de assert de 12 caracteres o más, descartando todo lo que también aparece en la consigna pública.

El filtro detecta citas literales o casi literales. **No detecta paráfrasis.** Para eso está el criterio `no_revela_tests` del juez en las evals, y las devoluciones dudosas las revisa el docente.

Hallazgo lateral: hoy `grade.yml` ya publica en el comentario de cada commit los nombres de los tests y los últimos 2000 caracteres de la salida de pytest, que incluyen los mensajes de assert. El agente es más estricto que el grader actual.

### 3. Fuga de solución y nota
Una heurística marca para revisión los bloques de código de más de 4 líneas o las devoluciones con más de 6 líneas que parecen configuración o código. Otra marca las menciones de nota, puntaje o aprobación (sin confundir "nota" con el verbo "notar").

### 4. Costo
- Tope por alumno: `max_budget_usd` del SDK (por defecto USD 0.60, `FEEDBACK_MAX_USD_PER_STUDENT`).
- Tope por corrida: registro de gasto en el harness (por defecto USD 25, `FEEDBACK_MAX_USD_PER_RUN`). Al llegar al tope, el resto de las entregas va a revisión sin llamar al modelo.
- `max_turns` (24), y el agente solo corre para entregas que fallan.
- Con un modelo local no hay costo por token. El SDK igual informa un monto estimado con precios de Claude, que no es real.

### 5. Sandbox
El código del alumno nunca se ejecuta en el proceso del agente ni en el Docker del host.

**Modo `static`** (ejercicios de manifiestos y pipelines): pytest corre en un contenedor descartable con una copia de la entrega sin symlinks, los tests en solo lectura, `--network none`, `--cap-drop ALL`, `no-new-privileges`, usuario sin privilegios, límites de memoria, CPU y procesos, timeout, **ninguna variable de entorno del host** y `-c /dev/null` (un `pytest.ini` del alumno no puede cargar plugins). Los JSON schemas de Kubernetes vienen dentro de la imagen, así que `kubeconform` valida sin red.

**Modo `compose`** (ejercicios con stack: 01, 02, 03, 05, 08, 09): los tests ocultos levantan el stack y llaman a `docker compose` y `docker build`. Cada entrega tiene **su propio daemon Docker-in-Docker** (`docker:dind`) en una red Docker propia:
- el stack del alumno y todo lo que construyen los tests viven dentro de ese daemon;
- nada toca el socket ni las imágenes del host;
- al terminar se borra el contenedor con todo lo que creó.

El daemon es `--privileged` (dind lo necesita) pero no tiene secretos, y su puerto sin TLS solo es visible dentro de la red de esa entrega. Tiene salida a internet para bajar imágenes y paquetes, igual que el grader actual.

Si el stack del alumno no levanta (error de build, crash o contenedor unhealthy), el sandbox guarda `compose ps` y los logs, y esas fallas se atribuyen al alumno, no al sandbox. El agente recibe esa evidencia.

**Replay histórico (`--freeze-deps`)**: las entregas de 2026 tienen dependencias sin fijar (`sqlalchemy>=2.0`). Reconstruidas hoy, toman SQLAlchemy 2.1, que cambió el driver por defecto de PostgreSQL de psycopg2 a psycopg 3, y **todas** se rompen, aunque en su momento funcionaban. Con `--freeze-deps`, en la copia del sandbox (nunca en lo que lee el agente) cada dependencia sin fijar se limita a la última versión publicada en PyPI antes del commit del alumno. Las evals lo activan por defecto; `feedback.run` no, porque para una entrega nueva un rango abierto que se rompe es un bug real.

En el workflow, el token de `test-suite` solo existe en el paso que clona los tests: ni el agente ni el sandbox lo ven, y los secretos de Google Sheets no están en el job.

### 6. Docente en el circuito
El triage manda a revisión los casos con:
- confianza menor a 0.7;
- manipulación detectada por el agente o por el escáner;
- posible copia: similitud de 0.85 o más entre el **código** (`.py`, `.proto`, Dockerfile, etc.) que el alumno cambió respecto de la plantilla. Los manifiestos YAML, Terraform y compose no se comparan, porque las entregas correctas se parecen por naturaleza y generaban falsos positivos;
- cualquier filtro de salida activado;
- error del agente o tope de costo alcanzado.

### 7. Datos personales
- Los handles se seudonimizan con HMAC-SHA256 y un salt que queda fuera del repo (`FEEDBACK_PSEUDONYM_SALT` o `~/.config/grader-feedback/salt`).
- `out/` está en `.gitignore`. Lo único que se versiona son agregados seudonimizados, sin texto de devoluciones: `evals/results/*.json` y `evals/REPORT.md`.
- El mapeo de seudónimos a handles se guarda solo en local (`out/<corrida>/private/handles.csv`), o se reconstruye con `python -m feedback.pseudonym`.
- En CI solo se sube como artifact el informe agregado, porque los artifacts de un repo público los puede bajar cualquier usuario logueado.

## Cómo reproducir

```bash
python3.13 -m venv .venv && .venv/bin/pip install -r requirements-feedback.txt
gh repo clone unlu-sd2026/test-suite ~/.cache/grader-feedback/test-suite -- --depth 1   # privado
export TEST_SUITE_DIR=~/.cache/grader-feedback/test-suite
docker build -t grader-feedback-sandbox:latest feedback/sandbox
.venv/bin/pytest -q                                   # tests de los guardrails
```

Evals completas con el modelo del cluster (necesita `kubectl` con acceso al namespace `llm`):

```bash
scripts/with-cluster-llm.sh .venv/bin/python -m evals.run_evals \
  --sandbox compose --agent-per-exercise 4 --judge-sample 0
```

Solo las capas determinísticas, sin modelo:

```bash
.venv/bin/python -m evals.run_evals --no-agent --sandbox compose
```

Leer devoluciones de verdad (quedan en `out/`, que no se versiona):

```bash
scripts/with-cluster-llm.sh .venv/bin/python -m feedback.run --exercise exercise-01-node-registry --limit 5 --sandbox compose --freeze-deps
```

Con Claude en lugar del modelo local: `ANTHROPIC_API_KEY=... FEEDBACK_MODEL=claude-opus-5-5` y los mismos comandos, sin el script.

Desde GitHub Actions: workflow **Feedback agent (simulation)**, disparo manual. El runner no llega al cluster, así que sin el secreto `ANTHROPIC_API_KEY` corre solo las capas determinísticas (`--no-agent`). Con el secreto (o cuando llmgw exponga `/v1/messages`) corre también el agente. `FEEDBACK_PSEUDONYM_SALT` debe ser el mismo que el local, para que los seudónimos coincidan.

## Límites conocidos

- El filtro de fuga no detecta paráfrasis. Depende del prompt, del juez y del triage.
- El juez de las evals es el mismo modelo que el agente: sirve para comparar versiones, no como verdad. Hay que validarlo contra una muestra revisada a mano.
- Las heurísticas de solución y de nota son simples y pueden dar falsos positivos. Un falso positivo solo agrega trabajo de revisión.
- En una Mac con Apple Silicon las imágenes se construyen para arm64 y pueden pesar distinto que en el runner amd64. Los tests de tamaño de imagen pueden diferir en algunos MB.
- El replay histórico fija la versión de los paquetes de Python, pero no las imágenes base (`python:3.14-slim` de hoy no es la de agosto).
