"""Pin unpinned Python dependencies to what PyPI offered at a given date.

Why: replaying 2026 submissions today rebuilds their images against today's PyPI. An
open range like `sqlalchemy>=2.0` now resolves to 2.1, whose default PostgreSQL driver
changed from psycopg2 to psycopg 3, so every submission that worked in August breaks.
That is environment drift, not the student's fault.

Only the sandbox's throwaway copy is modified, never the clone the agent reads, and only
when --freeze-deps is on (historical evals). Live grading of new submissions leaves the
requirements untouched: if a student's open range breaks today, that is a real bug.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import requests

_REQ_RE = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?\s*([^;#]*?)\s*(;[^#]*)?(#.*)?$"
)
_PRE_RE = re.compile(r"(a|b|rc|dev)\d*", re.IGNORECASE)
_CACHE = Path.home() / ".cache" / "grader-feedback" / "pypi"


@lru_cache(maxsize=512)
def _releases(name: str) -> tuple[tuple[str, str], ...]:
    """((version, first_upload_iso), ...) for non-prerelease versions."""
    _CACHE.mkdir(parents=True, exist_ok=True)
    cache = _CACHE / f"{name.lower()}.json"
    if cache.exists():
        data = json.loads(cache.read_text())
    else:
        r = requests.get(f"https://pypi.org/pypi/{name}/json", timeout=20)
        if r.status_code != 200:
            return ()
        data = {
            v: [f["upload_time_iso_8601"] for f in files]
            for v, files in r.json()["releases"].items()
        }
        cache.write_text(json.dumps(data))
    out = []
    for ver, uploads in data.items():
        if uploads and not _PRE_RE.search(ver.split("+")[0].split(".")[-1]):
            out.append((ver, min(uploads)))
    return tuple(out)


def _vkey(v: str) -> tuple:
    return tuple(int(p) if p.isdigit() else -1 for p in re.split(r"[.+-]", v))


def latest_before(name: str, before: datetime) -> str | None:
    cands = [
        v
        for v, t in _releases(name)
        if datetime.fromisoformat(t.replace("Z", "+00:00")) <= before
    ]
    return max(cands, key=_vkey) if cands else None


def freeze_requirements(root: Path, before_iso: str) -> list[str]:
    """Adds `<=X` to unpinned lines of requirements*.txt under root. Returns the changes."""
    before = datetime.fromisoformat(before_iso.replace("Z", "+00:00"))
    changes = []
    for req in root.rglob("requirements*.txt"):
        lines = req.read_text(errors="ignore").splitlines()
        new = []
        for line in lines:
            m = _REQ_RE.match(line)
            if (
                not m
                or line.lstrip().startswith(("-", "#"))
                or "==" in (m.group(3) or "")
                or "@" in line
            ):
                new.append(line)
                continue
            name, extras, spec, marker = (
                m.group(1),
                m.group(2) or "",
                (m.group(3) or "").strip(),
                m.group(4) or "",
            )
            ver = latest_before(name, before)
            if not ver:
                new.append(line)
                continue
            spec = f"{spec},<={ver}" if spec else f"<={ver}"
            new.append(f"{name}{extras}{spec}{marker}")
            changes.append(f"{req.relative_to(root)}: {name} <= {ver}")
        req.write_text("\n".join(new) + "\n")
    return changes
