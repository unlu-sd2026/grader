"""Where feedback goes.

Simulation is the default and the only mode the workflow uses. Real publishing
requires --publish AND FEEDBACK_ALLOW_PUBLISH=1, and is meant to be enabled only
after the teacher approves it (2027 cohort).
"""

from __future__ import annotations

import json
from pathlib import Path

import requests

from .config import ALLOW_PUBLISH

BOT_MARKER = "<!-- grader-feedback-bot -->"
HEADER = (
    "### Devolución automática (borrador formativo)\n\n"
    "_Generada por un asistente de IA a partir de tu entrega. No cambia tu nota: la nota la ponen los tests._\n\n"
)


class SimulationSink:
    def __init__(self, out_dir: Path):
        self.out_dir = out_dir
        (out_dir / "would_publish").mkdir(parents=True, exist_ok=True)
        (out_dir / "review").mkdir(parents=True, exist_ok=True)

    def emit(
        self, pseudo: str, exercise: str, action: str, body: str, meta: dict
    ) -> Path:
        folder = "would_publish" if action == "publish" else "review"
        path = self.out_dir / folder / f"{exercise}__{pseudo}.md"
        path.write_text(
            HEADER
            + body
            + "\n\n<!--\n"
            + json.dumps(meta, ensure_ascii=False, indent=1)
            + "\n-->\n"
        )
        return path


class GitHubCommentSink:
    """Posts a commit comment. Guarded twice; never used by the simulation workflow."""

    def __init__(self, token: str):
        if not ALLOW_PUBLISH:
            raise PermissionError(
                "Publicar está deshabilitado. Hace falta FEEDBACK_ALLOW_PUBLISH=1 y --publish."
            )
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        }

    def emit_real(self, repo_full: str, sha: str, body: str) -> None:
        r = requests.post(
            f"https://api.github.com/repos/{repo_full}/commits/{sha}/comments",
            headers=self.headers,
            json={"body": f"{BOT_MARKER}\n{HEADER}{body}"},
            timeout=30,
        )
        r.raise_for_status()
