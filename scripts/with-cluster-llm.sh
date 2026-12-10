#!/usr/bin/env bash
# Runs a command with the Agent SDK (and the eval judge) pointed at an open model in the
# course cluster, through a kubectl port-forward. No API cost. Reusable by any project that
# speaks the Anthropic Messages API: it only sets ANTHROPIC_BASE_URL / ANTHROPIC_API_KEY.
#
#   scripts/with-cluster-llm.sh python -m evals.run_evals --exercises exercise-06-cicd
#
# Backends:
#   default        Ollama on knode11 (RTX 3090, qwen3.8:27b). Ollama >= 0.35 serves /v1/messages.
#                  No key needed.
#   LITELLM_API_KEY=<key> scripts/with-cluster-llm.sh ...
#                  LiteLLM (namespace llm): one endpoint for every model, failover across GPUs,
#                  OTel traces. Model names are LiteLLM aliases (qwen3.8-27b, gemma4-e4b, qwen3-8b).
#
# Overrides: KUBE_CONTEXT, FEEDBACK_MODEL, LOCAL_PORT.
set -euo pipefail

CTX=${KUBE_CONTEXT:-free-k3s-gcp}
PORT=${LOCAL_PORT:-21435}

if [[ -n "${LITELLM_API_KEY:-}" ]]; then
  SVC=svc/litellm; REMOTE=8080
  export ANTHROPIC_API_KEY="$LITELLM_API_KEY"
  export FEEDBACK_MODEL=${FEEDBACK_MODEL:-qwen3.8-27b}
else
  SVC=svc/ollama-knode11; REMOTE=11434
  export ANTHROPIC_API_KEY=ollama   # Ollama ignores it; the SDK requires a value
  export FEEDBACK_MODEL=${FEEDBACK_MODEL:-qwen3.8:27b}
fi
export ANTHROPIC_BASE_URL="http://127.0.0.1:${PORT}"

kubectl --context "$CTX" -n llm port-forward "$SVC" "${PORT}:${REMOTE}" >/dev/null 2>&1 &
PF=$!
trap 'kill $PF 2>/dev/null || true' EXIT

for _ in $(seq 1 30); do
  curl -fsS -o /dev/null "http://127.0.0.1:${PORT}/" 2>/dev/null && break
  curl -fsS -o /dev/null "http://127.0.0.1:${PORT}/health/liveliness" 2>/dev/null && break
  sleep 1
done

echo "LLM: ${SVC} via ${ANTHROPIC_BASE_URL}, model ${FEEDBACK_MODEL}" >&2
"$@"
