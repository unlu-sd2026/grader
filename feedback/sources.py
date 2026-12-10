"""Read-only access to exercise templates and student forks.

Nothing here writes to GitHub: only GET requests and shallow clones.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import requests
import yaml

from .config import ORG, REPO_ROOT


@dataclass
class Exercise:
    name: str
    repo: str
    test_dir: str
    type: str


@dataclass
class Submission:
    exercise: Exercise
    handle: str  # real GitHub login: never written to versioned files
    repo_full: str
    sha: str | None
    workdir: Path  # local clone
    commit_date: str | None = None  # ISO 8601, HEAD of the fork


def load_exercises() -> dict[str, Exercise]:
    data = yaml.safe_load((REPO_ROOT / "exercises.yml").read_text())
    return {
        e["name"]: Exercise(
            e["name"], e["repo"], e["test_dir"], e.get("type", "python")
        )
        for e in data["exercises"]
    }


def _headers() -> dict[str, str]:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        try:
            token = subprocess.run(
                ["gh", "auth", "token"], capture_output=True, text=True, timeout=10
            ).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            token = ""
    h = {"Accept": "application/vnd.github+json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def list_fork_owners(exercise: Exercise) -> list[tuple[str, str]]:
    """Returns [(owner_login, repo_full_name)] for every fork that is not the org."""
    out, page = [], 1
    while True:
        r = requests.get(
            f"https://api.github.com/repos/{exercise.repo}/forks",
            headers=_headers(),
            params={"per_page": 100, "page": page},
            timeout=30,
        )
        r.raise_for_status()
        batch = r.json()
        if not batch:
            return out
        out += [
            (f["owner"]["login"], f["full_name"])
            for f in batch
            if f["owner"]["login"] != ORG
        ]
        page += 1


def shallow_clone(repo_full: str, dest: Path) -> str | None:
    """Clones without credentials in the URL (all repos involved are public).

    Returns the HEAD sha, or None if the clone failed. The HEAD commit date is available
    afterwards through commit_date(dest).
    """
    if dest.exists():
        shutil.rmtree(dest)
    r = subprocess.run(
        [
            "git",
            "clone",
            "--depth",
            "1",
            "--quiet",
            f"https://github.com/{repo_full}.git",
            str(dest),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        env={
            "PATH": os.environ["PATH"],
            "GIT_TERMINAL_PROMPT": "0",
            "HOME": os.environ.get("HOME", "/tmp"),
        },
    )
    if r.returncode != 0 or not dest.exists():
        return None
    sha = subprocess.run(
        ["git", "-C", str(dest), "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    date = subprocess.run(
        ["git", "-C", str(dest), "log", "-1", "--format=%cI"], capture_output=True, text=True
    ).stdout.strip()
    # Drop .git so the agent and the sandbox only see the working tree. The commit date is
    # kept next to the clone (not inside it), for --freeze-deps.
    shutil.rmtree(dest / ".git", ignore_errors=True)
    if date:
        _date_file(dest).write_text(date)
    return sha or None


def _date_file(dest: Path) -> Path:
    return dest.parent / f".{dest.name}.commit-date"


def commit_date(dest: Path) -> str | None:
    f = _date_file(dest)
    return f.read_text().strip() if f.exists() else None


def template_dir(exercise: Exercise, cache: Path) -> Path:
    dest = cache / "templates" / exercise.name
    if not dest.exists():
        if shallow_clone(exercise.repo, dest) is None:
            raise RuntimeError(f"No pude clonar la plantilla {exercise.repo}")
    return dest


def hidden_tests_dir(exercise: Exercise, test_suite: Path) -> Path:
    d = test_suite / "exercises" / exercise.test_dir
    if not d.is_dir():
        raise FileNotFoundError(
            f"No encuentro los tests ocultos en {d}. Cloná unlu-sd2026/test-suite en TEST_SUITE_DIR."
        )
    return d
