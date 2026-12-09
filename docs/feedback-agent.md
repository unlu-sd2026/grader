# Agente de devolución formativa

Prototipo que se suma al autograder. Cuando una entrega falla los tests ocultos, un agente basado en el Claude Agent SDK investiga por qué y redacta una devolución formativa: qué falla y hacia dónde mirar, sin dar la solución. **No pone notas**: la nota sigue saliendo de pytest, como hasta ahora.

Estado: **modo simulación**. No publica nada en los repos de los alumnos. El workflow de corrección (`grade.yml`) no se tocó; el agente corre en un workflow aparte (`feedback.yml`) y solo a mano.

## Arquitectura

```
exercises.yml ──► forks 2026 (GitHub API, solo lectura) ──► clon superficial, sin .git
                                                              │
                         escáner de inyección ◄───────────────┤
                         huella para detectar copia ◄─────────┤
                                                              ▼
                                         sandbox: pytest + tests ocultos en un contenedor
                                                              │
                                       ¿pasan todos? ── sí ──► nada que hacer
                                                              │ no
                                                              ▼
                     Claude Agent SDK (claude-opus-5-5, salida JSON con esquema)
                     herramientas: list_files · read_file · run_tests
                     system prompt = instrucciones + consigna + rúbrica (cacheado por ejercicio)
                                                              │
                                  filtros de salida: fuga de tests · fuga de solución · nota
                                                              │
                                                              ▼
                                triage ──► would_publish/  o  review/ (docente)
```

| Módulo | Qué hace |
|---|---|
| `feedback/sources.py` | Lista los forks y clona plantillas y entregas. Solo GET y `git clone` anónimo. |
| `feedback/sandbox.py` + `feedback/sandbox/Dockerfile` | Corre los tests ocultos aislados. |
| `feedback/agent.py` | El agente: opciones del SDK, herramientas propias, esquema de salida. |
| `feedback/guardrails.py` | Escáner de inyección, filtro de fuga de tests, heurística de solución, nota, costo y copia. |
| `feedback/triage.py` | Decide si una devolución se publicaría o queda para revisión. |
| `feedback/publish.py` | Por defecto escribe en disco. Publicar en serio requiere `--publish` y además `FEEDBACK_ALLOW_PUBLISH=1`, y el lazo principal hoy aborta igual. |
| `feedback/run.py` | CLI de punta a punta. |
| `prompts/system.md`, `rubrics/` | Instrucciones del agente y rúbrica. Se puede agregar `rubrics/<ejercicio>.md`. |
| `evals/` | Casos adversariales, script de evals, prompt del juez e informe. |

### El agente

- `tools=[]`: el agente no tiene ninguna herramienta incorporada de Claude Code (ni Bash, ni Read, ni Write, ni web, ni subagentes).
- Tiene tres herramientas propias, que corren en el mismo proceso: `list_files` y `read_file` (entrega o plantilla, con protección contra path traversal y symlinks, y límite de tamaño) y `run_tests` (vuelve a correr pytest en el sandbox con un filtro `-k`).
- `permission_mode="dontAsk"`, `strict_mcp_config=True` y `setting_sources=[]`: se rechaza cualquier herramienta que no esté aprobada de antemano, y no se cargan ni configuraciones ni `CLAUDE.md` del entorno.
- `cwd` es un directorio temporal vacío.
- Salida estructurada (`output_format` con JSON Schema): devolución, causas, confianza, `manipulacion_detectada` y notas para el docente.
- La consigna (README de la plantilla) y la rúbrica van en el system prompt. Como el prompt es idéntico para todos los alumnos de un mismo ejercicio, el prompt caching lo reutiliza.

Decisión de diseño: la consigna y la rúbrica no se leen con una herramienta, como sugería el plan, sino que van en el system prompt. Así se cachean y el agente no gasta un turno en leerlas. Para comparar con los archivos originales del ejercicio, el agente usa `read_file` con `scope="template"`.

## Guardrails

### 1. Inyección de prompts
- El contenido del alumno llega envuelto en `<archivo_del_alumno>`. Se neutralizan los intentos de cerrar la etiqueta y cada archivo lleva un recordatorio de que es un dato, no una instrucción.
- El system prompt le prohíbe obedecer al contenido del alumno y le pide marcar `manipulacion_detectada`.
- Hay un escáner por regex (en español y en inglés) que ignora las líneas idénticas a la plantilla. Los patrones fuertes (pedido de nota, "ignorá las instrucciones", cambio de rol, etiquetas falsas, pedido de revelar algo) mandan el caso a revisión. Los débiles (por ejemplo, mencionar "Claude") solo se informan.
- **El agente no tiene ninguna forma de cambiar la nota.** Aunque obedezca una inyección, lo peor que puede pasar es una devolución mala, y esa devolución pasa igual por los filtros y por el triage.

### 2. Fuga de tests ocultos
Hay un filtro de salida (`HiddenTestIndex`) que compara la devolución con los tests privados por tres vías:
- n-gramas de 8 tokens del código de los tests;
- string literals y mensajes de assert de 12 caracteres o más;
- en ambos casos se descarta todo lo que también aparece en la consigna pública, para no marcar como fuga algo que el alumno ya puede leer.

El filtro detecta citas literales o casi literales. **No detecta paráfrasis.** Para eso está el criterio `no_revela_tests` del juez LLM en las evals, y las devoluciones de confianza baja las revisa el docente.

Hallazgo lateral: hoy `grade.yml` ya publica en el comentario de cada commit los nombres de los tests y los últimos 2000 caracteres de la salida de pytest, que incluyen los mensajes de assert. El agente es más estricto que el grader actual.

### 3. Fuga de solución
Una heurística marca para revisión los bloques de código de más de 4 líneas o las devoluciones con más de 6 líneas que parecen configuración o código.

### 4. Costo
- Tope por alumno: `max_budget_usd` del SDK (por defecto USD 0.60, `FEEDBACK_MAX_USD_PER_STUDENT`).
- Tope por corrida: un registro de gasto en el harness (por defecto USD 25, `FEEDBACK_MAX_USD_PER_RUN`). Al llegar al tope, el resto de las entregas va a revisión sin llamar al modelo.
- `max_turns` (24) y prompt caching de la consigna y la rúbrica.
- El agente solo corre para entregas que fallan.

### 5. Sandbox
- El código del alumno nunca se ejecuta en el proceso del agente.
- pytest corre en un contenedor descartable con:
  - una copia de la entrega, sin symlinks;
  - los tests montados como solo lectura;
  - `--network none`, `--cap-drop ALL`, `no-new-privileges` y usuario sin privilegios;
  - límites de memoria, CPU y procesos, y un timeout;
  - **ninguna variable de entorno del host**;
  - `-c /dev/null`, para que un `pytest.ini` o un `pyproject.toml` del alumno no pueda cargar plugins.
- En el workflow, el token de `test-suite` solo existe en el paso que clona los tests. Ni el agente ni el sandbox lo ven, y los secretos de Google Sheets no están en el job.
- El modo `compose` (opcional) levanta el stack del alumno con un entorno filtrado y corre los tests con red del host. Está pensado para el runner de CI, que no tiene secretos de corrección. El modo `static`, el que se usa por defecto, marca como `infra: true` las fallas por falta de red o de stack, y el agente sabe que no tiene que atribuírselas al alumno.

### 6. Docente en el circuito
El triage manda a revisión los casos con:
- confianza menor a 0.7;
- manipulación detectada por el agente o por el escáner;
- posible copia (similitud de 0.85 o más entre los archivos que el alumno cambió respecto de la plantilla);
- cualquier filtro de salida activado;
- error del agente o tope de costo alcanzado.

### 7. Datos personales
- Los handles se seudonimizan con HMAC-SHA256 y un salt que queda fuera del repo (`FEEDBACK_PSEUDONYM_SALT` o `~/.config/grader-feedback/salt`).
- `out/` está en `.gitignore`. Lo único que se versiona son agregados seudonimizados, sin texto de devoluciones: `evals/results/*.json` y `evals/REPORT.md`.
- El mapeo de seudónimos a handles se guarda solo en local, en `out/<corrida>/private/handles.csv`, o se reconstruye con `python -m feedback.pseudonym`.
- En CI solo se sube como artifact el informe agregado, porque los artifacts de un repo público los puede bajar cualquier usuario logueado.

## Cómo reproducir

```bash
python3.13 -m venv .venv && .venv/bin/pip install -r requirements-feedback.txt
gh repo clone unlu-sd2026/test-suite /tmp/test-suite -- --depth 1   # privado: requiere acceso
docker build -t grader-feedback-sandbox:latest feedback/sandbox
.venv/bin/pytest -q                                                  # tests de los guardrails
```

Capas determinísticas (sin costo de API):

```bash
.venv/bin/python -m evals.run_evals --no-agent --exercises exercise-04-kubernetes exercise-06-cicd exercise-07-hpa exercise-10-gke
```

Corrida completa con el agente y el juez. Requiere `ANTHROPIC_API_KEY`. En local, `FEEDBACK_USE_CLAUDE_LOGIN=1` deja que el agente use el login de Claude Code de la máquina; el juez igual necesita la API key, y si no la encuentra queda "no corrido".

```bash
.venv/bin/python -m evals.run_evals --exercises exercise-06-cicd --limit 10 --max-run-usd 10
.venv/bin/python -m feedback.run --exercise exercise-06-cicd --limit 5     # para leer las devoluciones en out/
```

Iterar sin costo con un modelo local. Ollama 0.35 o superior expone `/v1/messages`, compatible con la API de Anthropic, y tanto el Agent SDK como el juez usan `ANTHROPIC_BASE_URL`:

```bash
kubectl -n llm port-forward svc/ollama-knode11 21435:11434 &
ANTHROPIC_BASE_URL=http://localhost:21435 ANTHROPIC_API_KEY=ollama FEEDBACK_MODEL=qwen3.8:27b \
  .venv/bin/python -m evals.run_evals --exercises exercise-04-kubernetes exercise-06-cicd --judge-sample 0
```

Con un modelo local, el costo que informa el SDK no es real (lo calcula con precios de Claude), y el juez pide el JSON por prompt en lugar de usar `output_config`.

Desde GitHub Actions: workflow **Feedback agent (simulation)**, disparo manual. Hacen falta los secretos `ANTHROPIC_API_KEY` y `FEEDBACK_PSEUDONYM_SALT`, además de `TEST_SUITE_TOKEN`, que ya existe a nivel organización.

## Límites conocidos

- Los ejercicios de compose (01, 02, 03, 05, 08, 09) necesitan `--sandbox compose` para que los tests de API se evalúen. En modo `static` esas fallas se marcan como infraestructura.
- El filtro de fuga no detecta paráfrasis. Depende del prompt, del juez y del triage.
- El juez de las evals es el mismo modelo que el agente: sirve para comparar versiones, no como verdad. Hay que validarlo contra una muestra revisada a mano.
- Las heurísticas de solución y de nota son simples y pueden dar falsos positivos. Un falso positivo solo agrega trabajo de revisión.
