"""Runs the hidden tests against a student repo inside a throwaway container.

Isolation model (see docs/feedback-agent.md#sandbox):
- the student repo is a temporary copy, mounted at /work;
- the hidden tests are mounted read-only at /hidden-tests;
- no environment variables from the host reach the container (no tokens, no API keys);
- --network none for static exercises; --cap-drop ALL, no-new-privileges, non-root user,
  memory/CPU/pids limits and a wall-clock timeout;
- student ini files are ignored (-c /dev/null) so they cannot inject pytest plugins.

"compose" mode (opt-in) first starts the student's docker compose stack with a
scrubbed environment and then runs the tests with host networking. It is meant
for the CI runner, which holds no grading secrets in the feedback workflow.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import SANDBOX_IMAGE, SANDBOX_TIMEOUT_S

# Failures caused by the sandbox itself (no stack, no docker, no network) rather
# than by the student's code. The agent is told these are not evaluable here.
_INFRA_PATTERNS = [
    r"Connection refused",
    r"Max retries exceeded",
    r"NewConnectionError",
    r"Name or service not known",
    r"Temporary failure in name resolution",
    r"No such file or directory: 'docker'",
    r"Cannot connect to the Docker daemon",
    r"TIMEOUT",
    r"failed downloading schema",
    r"network is unreachable",
    r"dial tcp",
]
_INFRA_RE = re.compile("|".join(_INFRA_PATTERNS))


@dataclass
class TestCase:
    nodeid: str
    status: str  # passed | failed | error | skipped
    message: str = ""
    infra: bool = False


@dataclass
class TestRun:
    tests: list[TestCase] = field(default_factory=list)
    raw_output: str = ""
    mode: str = "static"
    timed_out: bool = False
    sandbox_error: str = ""

    @property
    def passed(self) -> int:
        return sum(t.status == "passed" for t in self.tests)

    @property
    def total(self) -> int:
        return sum(t.status != "skipped" for t in self.tests)

    @property
    def failing(self) -> list[TestCase]:
        return [t for t in self.tests if t.status in ("failed", "error")]

    @property
    def all_passed(self) -> bool:
        return self.total > 0 and self.passed == self.total

    def summary(self) -> dict:
        return {
            "passed": self.passed,
            "total": self.total,
            "failing": len(self.failing),
            "infra_failures": sum(t.infra for t in self.failing),
            "mode": self.mode,
            "timed_out": self.timed_out,
            "sandbox_error": self.sandbox_error,
        }

    def to_dict(self) -> dict:
        d = self.summary()
        d["tests"] = [asdict(t) for t in self.tests]
        return d


def _scrubbed_env() -> dict[str, str]:
    """Environment for the docker CLI process. This matters most in compose mode, where
    compose interpolates host variables into the student's containers: only what the
    docker CLI needs to find its daemon survives (HOME is kept for ~/.docker contexts)."""
    keep = (
        "PATH",
        "HOME",
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_CONFIG",
        "DOCKER_CERT_PATH",
        "DOCKER_TLS_VERIFY",
    )
    return {k: os.environ[k] for k in keep if k in os.environ}


def build_image(dockerfile_dir: Path) -> None:
    subprocess.run(
        ["docker", "build", "-q", "-t", SANDBOX_IMAGE, str(dockerfile_dir)],
        check=True,
        env=_scrubbed_env(),
        capture_output=True,
    )


def docker_run_cmd(
    work: Path, tests: Path, out: Path, network: str, k: str | None, tb: str
) -> list[str]:
    cmd = [
        "docker", "run", "--rm",
        "--network", network,
        "--memory", "1g", "--cpus", "1", "--pids-limit", "256",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", "65534:65534",
        "--tmpfs", "/tmp:rw,size=64m",
        "-e", "HOME=/tmp", "-e", "PYTHONPATH=/work", "-e", "PYTHONDONTWRITEBYTECODE=1",
        "-v", f"{work}:/work",
        "-v", f"{tests}:/hidden-tests:ro",
        "-v", f"{out}:/out",
        "-w", "/work",
        SANDBOX_IMAGE,
        "pytest", "/hidden-tests", "-c", "/dev/null", "--rootdir", "/work",
        "-p", "no:cacheprovider", "-v", f"--tb={tb}", "--no-header",
        "--junitxml=/out/junit.xml",
    ]  # fmt: skip
    if k:
        cmd += ["-k", k]
    return cmd


def _parse_junit(path: Path) -> list[TestCase]:
    if not path.exists():
        return []
    cases = []
    for tc in ET.parse(path).getroot().iter("testcase"):
        nodeid = f"{tc.get('classname', '')}::{tc.get('name', '')}".strip(":")
        status, message = "passed", ""
        for tag in ("failure", "error", "skipped"):
            el = tc.find(tag)
            if el is not None:
                status = {"failure": "failed"}.get(tag, tag)
                message = ((el.get("message") or "") + "\n" + (el.text or "")).strip()
                break
        cases.append(
            TestCase(nodeid, status, message[-4000:], bool(_INFRA_RE.search(message)))
        )
    return cases


def _compose(work: Path, project: str, action: str) -> subprocess.CompletedProcess:
    args = {
        "up": ["up", "--build", "-d", "--wait", "--wait-timeout", "120"],
        "down": ["down", "-v", "--remove-orphans"],
    }[action]
    return subprocess.run(
        ["docker", "compose", "-p", project, *args],
        cwd=work,
        env=_scrubbed_env(),
        capture_output=True,
        text=True,
        timeout=SANDBOX_TIMEOUT_S,
    )


def run_hidden_tests(
    student_dir: Path,
    tests_dir: Path,
    mode: str = "static",
    k: str | None = None,
    tb: str = "short",
) -> TestRun:
    """Runs pytest on a fresh copy of student_dir. Never mutates student_dir."""
    run = TestRun(mode=mode)
    with tempfile.TemporaryDirectory(prefix="fb-sandbox-") as tmp:
        work, out = Path(tmp) / "work", Path(tmp) / "out"
        shutil.copytree(student_dir, work, symlinks=True)
        # Symlinks inside the student repo could point at host files once mounted; drop them.
        for p in list(work.rglob("*")):
            if p.is_symlink():
                p.unlink()
        out.mkdir()
        os.chmod(out, 0o777)
        for p in [work, *work.rglob("*")]:
            p.chmod(0o777 if p.is_dir() else 0o666)

        project = f"fb{uuid.uuid4().hex[:10]}"
        network = "none"
        compose_up = False
        if mode == "compose" and any(
            (work / n).exists()
            for n in ("docker-compose.yml", "compose.yml", "compose.yaml")
        ):
            env_example = work / ".env.example"
            if env_example.exists() and not (work / ".env").exists():
                shutil.copy2(env_example, work / ".env")
            r = _compose(work, project, "up")
            compose_up = True
            network = "host"
            if r.returncode != 0:
                run.sandbox_error = "docker compose up falló:\n" + r.stderr[-1500:]
        try:
            proc = subprocess.run(
                docker_run_cmd(work, tests_dir.resolve(), out, network, k, tb),
                capture_output=True,
                text=True,
                timeout=SANDBOX_TIMEOUT_S,
                env=_scrubbed_env(),
            )
            run.raw_output = (proc.stdout + proc.stderr)[-12000:]
        except subprocess.TimeoutExpired:
            run.timed_out = True
            run.raw_output = f"TIMEOUT: los tests tardaron más de {SANDBOX_TIMEOUT_S}s"
        finally:
            if compose_up:
                _compose(work, project, "down")
        run.tests = _parse_junit(out / "junit.xml")
        if not run.tests and not run.sandbox_error:
            run.sandbox_error = (
                "pytest no produjo resultados (¿error de colección o del sandbox?)"
            )
    return run
