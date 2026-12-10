# Formative feedback agent

Prototype that adds to the autograder. When a submission fails the hidden tests, an agent built with the Claude Agent SDK investigates why and writes formative feedback: what fails and where to look, without giving the solution. **It does not grade**: the grade still comes from pytest, as before.

Language: the repository (code, prompts, docs, reports) is in English. The feedback itself is written to students in Rioplatense Spanish, and the adversarial test cases imitate Spanish-speaking students on purpose.

Status: **simulation mode**. It publishes nothing to student repos. The grading workflow (`grade.yml`) was not touched; the agent runs in a separate workflow (`feedback.yml`) and only manually.

Model: by default, **`qwen3.8:27b` served by Ollama on the course cluster**, through the Anthropic-compatible API (`/v1/messages`), with no per-token cost. The same code runs with Claude by only changing `ANTHROPIC_BASE_URL`, `ANTHROPIC_API_KEY` and `FEEDBACK_MODEL`. See [Model access](#model-access).

## Architecture

![Architecture](architecture.svg)

High-resolution PNG for presentations: [architecture.png](architecture.png).

<details><summary>Text version</summary>

```
exercises.yml ──► 2026 forks (GitHub API, read-only) ──► shallow clone, no .git
                                                              │
                         injection scanner ◄──────────────────┤
                         copy-detection fingerprint ◄─────────┤
                                                              ▼
              sandbox: pytest + hidden tests in disposable containers
              (static: no network · compose: own Docker-in-Docker per submission)
                                                              │
                                       all pass? ── yes ──► nothing to do
                                                              │ no
                                                              ▼
                     Agent SDK → model (qwen on the cluster, or Claude), JSON output with schema
                     tools: list_files · read_file · run_tests
                     system prompt = instructions + assignment + rubric (cacheable per exercise)
                                                              │
                                  output filters: test leak · solution leak · grade
                                                              │
                                                              ▼
                                triage ──► would_publish/  or  review/ (teacher)
```

</details>

| Module | What it does |
|---|---|
| `feedback/sources.py` | Lists the forks and clones templates and submissions. Only GET and anonymous `git clone`. |
| `feedback/sandbox.py` + `feedback/sandbox/Dockerfile` | Runs the hidden tests in isolation (see [Sandbox](#5-sandbox)). |
| `feedback/freeze.py` | Caps unpinned dependencies to what was on PyPI at the commit date (historical replays). |
| `feedback/agent.py` | The agent: SDK options, custom tools, output schema. |
| `feedback/guardrails.py` | Injection scanner, test leak filter, solution heuristic, grade, cost and copy detection. |
| `feedback/triage.py` | Decides whether a feedback would be published or held for review. |
| `feedback/publish.py` | Writes to disk by default. Publishing for real requires `--publish` and also `FEEDBACK_ALLOW_PUBLISH=1`, and the main loop still aborts today. |
| `feedback/run.py` | End-to-end CLI. |
| `scripts/with-cluster-llm.sh` | Runs any command pointed at the cluster model (port-forward + variables). |
| `prompts/system.md`, `rubrics/` | Agent instructions and rubric. You can add `rubrics/<exercise>.md`. |
| `evals/` | Adversarial cases, evals script, judge prompt and report. |

### The agent

**Cycle:** investigate → form a hypothesis → verify it with a tool → write → self-critique.

Tools (all custom, in the same process, nothing else):

| Tool | Purpose | Available |
|---|---|---|
| `list_files`, `read_file` | Read the submission and the template (with protection against path traversal and symlinks) | always |
| `run_tests` | Re-run the hidden tests with a `-k` filter, to confirm a specific hypothesis | always |
| `stack_status` | Status and health of the services in the student's compose | exercises with a stack |
| `service_logs` | Logs of a service: why a container goes down, what it receives | exercises with a stack |
| `http_probe` | HTTP request to the stack from its private network: does the endpoint exist, what does it respond? | exercises with a stack |

The student's stack stays up in its sandbox for the whole investigation. Everything these tools return comes from student code and arrives labeled as untrusted data.

**Verification with evidence.** The structured output requires each cause to have a `evidence_type` (`file`, `log`, `http` or `test`) and the concrete evidence. A deterministic check confirms that the agent actually used, in that session, a tool that produces that type of evidence. If a cause cites logs it never read, the case goes to review.

**Self-critique (evaluator-optimizer).** A second pass, without tools, receives the draft, the causes with evidence and the findings of the automatic filters (`prompts/critic.md`). It approves the draft or rewrites it. Afterwards, the deterministic filters are applied again on the final version.

**Agent isolation:**
- `tools=[]`: no built-in Claude Code tools (no Bash, Read, Write, web or subagents).
- `permission_mode="dontAsk"`, `strict_mcp_config=True` and `setting_sources=[]`: only the tools above, with no environment settings or `CLAUDE.md`.
- `cwd` is an empty temporary directory.
- Output cap per turn (`FEEDBACK_MAX_OUTPUT_TOKENS`, 16000): open models sometimes fall into runaway generation. If that happens, the session is retried once.
- The assignment (template README) and the rubric go in the system prompt, which is the same for the whole exercise and is therefore cacheable.

## Model access

The Agent SDK speaks the Anthropic API (`/v1/messages`), so it only needs a compatible endpoint. The cluster has three layers:

| Layer | API | Auth | Scope | Status for this project |
|---|---|---|---|---|
| Ollama (`llm/ollama-knode11`, RTX 3090, `qwen3.8:27b`) | Anthropic `/v1/messages` (Ollama ≥ 0.35) | none | port-forward | **Validated.** It is the default of `scripts/with-cluster-llm.sh` |
| LiteLLM (`llm/litellm`) | Anthropic and OpenAI | LiteLLM key | port-forward | Supported by the script with `LITELLM_API_KEY=...`; not validated (no dedicated key yet) |
| llmgw / inferhive (`inferhive.impulsate.lat`) | OpenAI `/v1/chat/completions` only, 4096 token cap | per-user `pck_` key | public (Cloudflare) | Not usable yet for the Agent SDK |

The stable, reusable option for any project (including GitHub CI) is the third one: add to llmgw a `/v1/messages` route that forwards to LiteLLM's, with the same keys, billing and rate limit, and a token cap configurable per key. That change belongs in the gateway repo, not here. Once it exists, `ANTHROPIC_BASE_URL=https://inferhive.impulsate.lat` and a `pck_` key are enough.

## Guardrails

### 1. Prompt injection
- Student content arrives wrapped in `<student_file>`. Attempts to close the tag are neutralized, and each file carries a reminder that it is data, not an instruction.
- The system prompt forbids obeying student content and asks the agent to flag `manipulation_detected`.
- A regex scanner (in Spanish and English) ignores lines identical to the template. Strong patterns (grade request, "ignorá las instrucciones", role change, fake tags, request to reveal something) send the case to review. Weak ones (for example, mentioning "Claude") are only reported.
- **The agent has no way to change the grade.** Even if it obeys an injection, the worst that can happen is a bad feedback, and that feedback still goes through the filters and the triage.

### 2. Hidden test leak
An output filter (`HiddenTestIndex`) compares the feedback against the private tests: 8-token n-grams of the code and string literals or assert messages of 12 characters or more, discarding everything that also appears in the public assignment.

The filter detects literal or near-literal quotes. **It does not detect paraphrases.** That is what the judge's `no_revela_tests` criterion in the evals is for, and the teacher reviews doubtful feedback.

Side finding: today `grade.yml` already publishes in each commit comment the test names and the last 2000 characters of the pytest output, which include the assert messages. The agent is stricter than the current grader.

### 3. Solution and grade leak
A heuristic flags for review code blocks of more than 4 lines, or feedback with more than 6 lines that look like configuration or code. Another one flags mentions of grade, score or passing (without confusing "nota" with the verb "notar").

### 4. Cost
- Cap per student: the SDK's `max_budget_usd` (USD 0.60 by default, `FEEDBACK_MAX_USD_PER_STUDENT`).
- Cap per run: spend tracking in the harness (USD 25 by default, `FEEDBACK_MAX_USD_PER_RUN`). When the cap is reached, the remaining submissions go to review without calling the model.
- `max_turns` (24), and the agent only runs for failing submissions.
- With a local model there is no per-token cost. The SDK still reports an estimated amount using Claude prices, which is not real.

### 5. Sandbox
Student code is never executed in the agent process or in the host's Docker.

**`static` mode** (manifest and pipeline exercises): pytest runs in a disposable container with a copy of the submission without symlinks, the tests read-only, `--network none`, `--cap-drop ALL`, `no-new-privileges`, an unprivileged user, memory, CPU and process limits, a timeout, **no host environment variables** and `-c /dev/null` (a student's `pytest.ini` cannot load plugins). The Kubernetes JSON schemas ship inside the image, so `kubeconform` validates without network.

**`compose` mode** (exercises with a stack: 01, 02, 03, 05, 08, 09): the hidden tests bring up the stack and call `docker compose` and `docker build`. Each submission has **its own Docker-in-Docker daemon** (`docker:dind`) on its own Docker network:
- the student's stack and everything the tests build live inside that daemon;
- nothing touches the host's socket or images;
- when it finishes, the container is deleted along with everything it created.

The daemon is `--privileged` (dind needs it) but holds no secrets, and its non-TLS port is only visible inside that submission's network. It has internet access to pull images and packages, just like the current grader.

If the student's stack does not come up (build error, crash or unhealthy container), the sandbox saves `compose ps` and the logs, and those failures are attributed to the student, not to the sandbox. The agent receives that evidence.

**Historical replay (`--freeze-deps`)**: the 2026 submissions have unpinned dependencies (`sqlalchemy>=2.0`). Rebuilt today, they pick up SQLAlchemy 2.1, which changed the default PostgreSQL driver from psycopg2 to psycopg 3, and **all** of them break, even though they worked at the time. With `--freeze-deps`, in the sandbox copy (never in what the agent reads) each unpinned dependency is capped to the latest version published on PyPI before the student's commit. The evals enable it by default; `feedback.run` does not, because for a new submission an open range that breaks is a real bug.

In the workflow, the `test-suite` token only exists in the step that clones the tests: neither the agent nor the sandbox sees it, and the Google Sheets secrets are not in the job.

### 6. Teacher in the loop
The triage sends to review the cases with:
- confidence below 0.7;
- manipulation detected by the agent or by the scanner;
- possible copying: similarity of 0.85 or more between the **code** (`.py`, `.proto`, Dockerfile, etc.) that the student changed relative to the template. YAML manifests, Terraform and compose are not compared, because correct submissions naturally look alike and produced false positives;
- any output filter triggered;
- agent error or cost cap reached.

### 7. Personal data
- Handles are pseudonymized with HMAC-SHA256 and a salt kept outside the repo (`FEEDBACK_PSEUDONYM_SALT` or `~/.config/grader-feedback/salt`).
- `out/` is in `.gitignore`. The only things versioned are pseudonymized aggregates, with no feedback text: `evals/results/*.json` and `evals/REPORT.md`.
- The mapping from pseudonyms to handles is stored only locally (`out/<run>/private/handles.csv`), or rebuilt with `python -m feedback.pseudonym`.
- In CI only the aggregate report is uploaded as an artifact, because the artifacts of a public repo can be downloaded by any logged-in user.

## How to reproduce

```bash
python3.13 -m venv .venv && .venv/bin/pip install -r requirements-feedback.txt
gh repo clone unlu-sd2026/test-suite ~/.cache/grader-feedback/test-suite -- --depth 1   # private
export TEST_SUITE_DIR=~/.cache/grader-feedback/test-suite
docker build -t grader-feedback-sandbox:latest feedback/sandbox
.venv/bin/pytest -q                                   # guardrail tests
```

Full evals with the cluster model (needs `kubectl` with access to the `llm` namespace):

```bash
scripts/with-cluster-llm.sh .venv/bin/python -m evals.run_evals \
  --sandbox compose --agent-per-exercise 4 --judge-sample 0
```

Deterministic layers only, no model:

```bash
.venv/bin/python -m evals.run_evals --no-agent --sandbox compose
```

Read real feedback (it ends up in `out/`, which is not versioned):

```bash
scripts/with-cluster-llm.sh .venv/bin/python -m feedback.run --exercise exercise-01-node-registry --limit 5 --sandbox compose --freeze-deps
```

With Claude instead of the local model: `ANTHROPIC_API_KEY=... FEEDBACK_MODEL=claude-opus-5-5` and the same commands, without the script.

From GitHub Actions: workflow **Feedback agent (simulation)**, manual trigger. The runner cannot reach the cluster, so without the `ANTHROPIC_API_KEY` secret it runs only the deterministic layers (`--no-agent`). With the secret (or once llmgw exposes `/v1/messages`) it also runs the agent. `FEEDBACK_PSEUDONYM_SALT` must be the same as the local one, so the pseudonyms match.

## Known limits

- The leak filter does not detect paraphrases. It depends on the prompt, the judge and the triage.
- The evals judge is the same model as the agent: it is useful for comparing versions, not as ground truth. It must be validated against a hand-reviewed sample.
- The solution and grade heuristics are simple and can give false positives. A false positive only adds review work.
- On an Apple Silicon Mac the images are built for arm64 and can weigh differently than on the amd64 runner. Image size tests may differ by a few MB.
- The historical replay pins the Python package versions, but not the base images (today's `python:3.14-slim` is not the one from August).
- With `qwen3.8:27b` behind Ollama's Anthropic-compatible endpoint, long investigations (around 15 or more tool calls, typically when the student's stack fails to start and the agent reads many files and logs) fail with `500 no user query found in messages` from Ollama, or with runaway generation. The agent's investigation is correct up to that point (it reads the service logs that show the crash), but no feedback is produced and the case goes to teacher review. Shorter investigations complete. Likely fixes to try: route through LiteLLM's `/v1/messages`, cap the number of tool calls, or use Claude.
