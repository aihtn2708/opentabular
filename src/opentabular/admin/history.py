"""A git commit for every change made in the browser.

Turned on in opentabular.yml (or with OTAB_GIT_COMMIT=1):

    git:
      commit: true      # commit each change, with the signed-in person as author
      push: false       # also push after each commit (uses the server's git credentials)

The project folder must be inside a git repository. Each commit holds the
files under definition/, dashboards/, data/ and opentabular.yml as they are
after the change; .gitignore decides what is left out (large data files, for
example). users.yml, with the password hashes, is never part of a commit.
The author is the person who made the change, from their `email` in
security.users when given; the committer is the server.

A failed commit or push never undoes the change: it is logged, and the files
stay changed on disk for the next commit to pick up.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
from pathlib import Path

log = logging.getLogger("opentabular.history")
_PATHS = ("definition", "dashboards", "data", "apps", "opentabular.yml", ".gitignore")
_push_lock = threading.Lock()


def settings(config: dict) -> dict:
    spec = config.get("git") or {}
    if not isinstance(spec, dict):
        spec = {}
    env = os.environ.get("OTAB_GIT_COMMIT")
    commit = env.lower() in ("1", "true", "yes") if env else bool(spec.get("commit"))
    env_push = os.environ.get("OTAB_GIT_PUSH")
    push = env_push.lower() in ("1", "true", "yes") if env_push else bool(spec.get("push"))
    return {"commit": commit, "push": push and commit}


def _git(root: Path, *args: str, env: dict | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, **(env or {})})


def _author(identity, users_config: list) -> tuple[str, str]:
    name = (identity.name if identity and identity.name else None) or "anonymous"
    email = None
    for spec in users_config or []:
        if isinstance(spec, dict) and str(spec.get("name", "")).casefold() == name.casefold():
            email = spec.get("email")
    if not email:
        email = re.sub(r"[^0-9A-Za-z._-]+", "-", name).strip("-").lower() + "@opentabular.invalid"
    return name, str(email)


def record(root: Path, config: dict, identity, message: str) -> str | None:
    """Commit the project's files after a change. Returns the commit id, or
    None when history is off, nothing changed, or git failed (logged)."""
    opts = settings(config)
    if not opts["commit"]:
        return None
    root = Path(root)
    try:
        inside = _git(root, "rev-parse", "--is-inside-work-tree")
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            log.warning("git history is on, but %s is not inside a git repository", root)
            return None
        paths = [p for p in _PATHS if (root / p).exists()]
        add = _git(root, "add", "-A", "--", *paths)
        if add.returncode != 0:
            log.warning("git add failed: %s", add.stderr.strip())
            return None
        if _git(root, "diff", "--cached", "--quiet", "--", *paths).returncode == 0:
            return None  # nothing to commit
        name, email = _author(identity, (config.get("security") or {}).get("users") or [])
        env = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email}
        has_identity = all(_git(root, "config", key).stdout.strip() for key in ("user.name", "user.email"))
        if not has_identity:
            env.update({"GIT_COMMITTER_NAME": "OpenTabular server",
                        "GIT_COMMITTER_EMAIL": "server@opentabular.invalid"})
        done = _git(root, "commit", "-q", "-m", message, "--", *paths, env=env)
        if done.returncode != 0:
            log.warning("git commit failed: %s", (done.stderr or done.stdout).strip())
            return None
        sha = _git(root, "rev-parse", "--short", "HEAD").stdout.strip()
        log.info("committed %s: %s (%s)", sha, message, name)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("git history failed: %s", e)
        return None
    if opts["push"]:
        threading.Thread(target=_push, args=(root,), daemon=True).start()
    return sha


def _push(root: Path) -> None:
    with _push_lock:  # one push at a time; a later push carries earlier commits
        try:
            done = _git(root, "push", "-q", timeout=120)
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("git push failed: %s", e)
            return
        if done.returncode != 0:
            log.warning("git push failed: %s", done.stderr.strip())
