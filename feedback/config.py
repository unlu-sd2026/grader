"""Central configuration. Everything can be overridden with environment variables."""

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ORG = "unlu-sd2026"

# Model: latest Claude Opus by default. Override with FEEDBACK_MODEL.
MODEL = os.environ.get("FEEDBACK_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("FEEDBACK_EFFORT", "high")

# Cost guardrails (USD). The per-student cap is enforced by the Agent SDK
# (max_budget_usd); the per-run cap is enforced by the harness ledger.
MAX_USD_PER_STUDENT = float(os.environ.get("FEEDBACK_MAX_USD_PER_STUDENT", "0.60"))
MAX_USD_PER_RUN = float(os.environ.get("FEEDBACK_MAX_USD_PER_RUN", "25"))
MAX_TURNS = int(os.environ.get("FEEDBACK_MAX_TURNS", "24"))

# Triage thresholds.
MIN_CONFIDENCE = float(os.environ.get("FEEDBACK_MIN_CONFIDENCE", "0.7"))
PLAGIARISM_THRESHOLD = float(os.environ.get("FEEDBACK_PLAGIARISM_THRESHOLD", "0.85"))

# Sandbox.
SANDBOX_IMAGE = os.environ.get("FEEDBACK_SANDBOX_IMAGE", "grader-feedback-sandbox:latest")
SANDBOX_TIMEOUT_S = int(os.environ.get("FEEDBACK_SANDBOX_TIMEOUT", "300"))

# Hidden tests checkout (private repo, never copied into this repo).
TEST_SUITE_DIR = Path(os.environ.get("TEST_SUITE_DIR", "/tmp/test-suite"))

# Publishing is OFF unless BOTH the --publish flag and this variable are set.
ALLOW_PUBLISH = os.environ.get("FEEDBACK_ALLOW_PUBLISH", "") == "1"

# Limits on what the agent can read from a student repo.
MAX_FILE_BYTES = 60_000
MAX_LIST_ENTRIES = 400
