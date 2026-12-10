"""Stable pseudonyms for student handles.

HMAC-SHA256(salt, handle). The salt lives outside the repo
(FEEDBACK_PSEUDONYM_SALT or ~/.config/grader-feedback/salt), so the public
report cannot be reversed by hashing the public list of fork owners.
"""

import hashlib
import hmac
import os
import secrets
from pathlib import Path

_SALT_FILE = Path.home() / ".config" / "grader-feedback" / "salt"


def _salt() -> bytes:
    env = os.environ.get("FEEDBACK_PSEUDONYM_SALT")
    if env:
        return env.encode()
    if not _SALT_FILE.exists():
        _SALT_FILE.parent.mkdir(parents=True, exist_ok=True)
        _SALT_FILE.write_text(secrets.token_hex(32))
        _SALT_FILE.chmod(0o600)
    return _SALT_FILE.read_text().strip().encode()


def pseudonym(handle: str) -> str:
    digest = hmac.new(_salt(), handle.lower().encode(), hashlib.sha256).hexdigest()
    return f"student-{digest[:8]}"


if __name__ == "__main__":
    # Local only: prints pseudonym -> handle for every fork owner of the exercises.
    import sys

    from .sources import list_fork_owners, load_exercises

    exs = load_exercises()
    names = sys.argv[1:] or list(exs)
    seen = set()
    for n in names:
        for handle, _ in list_fork_owners(exs[n]):
            if handle not in seen:
                seen.add(handle)
                print(f"{pseudonym(handle)},{handle}")
