"""Edit the people who can sign in.

They are kept in `users.yml` next to opentabular.yml (named by
`security.users_file`), so password hashes stay out of the model's git
history; `users.yml` is added to .gitignore. A project that already lists
users inline under `security.users` keeps them there; in that case the
`security:` section of opentabular.yml is rewritten (comments inside it are
not kept) and the rest of the file stays as it is.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml


class UserError(Exception):
    pass


def _config_file(project) -> Path:
    path = Path(project.root) / "opentabular.yml"
    if not path.exists():
        raise UserError(f"{project.root} has no opentabular.yml; users live there")
    return path


def _write_security(path: Path, security: dict) -> None:
    lines = path.read_text(encoding="utf-8").split("\n")
    start = next((k for k, ln in enumerate(lines) if re.match(r"^security\s*:", ln)), None)
    block = ("security:\n" + "\n".join("  " + ln for ln in
             yaml.safe_dump(security, sort_keys=False, allow_unicode=True, width=120).rstrip("\n").split("\n")))
    if start is None:
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ["", block, ""]
    else:
        end = start + 1
        while end < len(lines) and (not lines[end].strip() or lines[end][0] in " \t#"):
            end += 1
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        lines[start:end] = [block]
    path.write_text("\n".join(lines), encoding="utf-8")
    check = yaml.safe_load(path.read_text(encoding="utf-8"))
    if (check or {}).get("security") != security:  # never leave a file that reads differently
        raise UserError("opentabular.yml could not be updated safely; edit security.users by hand")


USERS_FILE = "users.yml"


class _Store:
    """Where the users of a project are written."""

    def __init__(self, project):
        self.config_path = _config_file(project)
        config = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {}
        self.security = dict(config.get("security") or {})
        self.inline = bool(self.security.get("users")) and not self.security.get("users_file")
        if self.inline:
            self.users = list(self.security["users"])
            self.users_path = None
        else:
            self.users_path = Path(project.root) / str(self.security.get("users_file") or USERS_FILE)
            data = yaml.safe_load(self.users_path.read_text(encoding="utf-8")) if self.users_path.is_file() else None
            self.users = list((data.get("users") if isinstance(data, dict) else data) or [])

    def save(self) -> None:
        if self.inline:
            self.security["users"] = self.users
            return _write_security(self.config_path, self.security)
        if not self.security.get("users_file"):
            self.security["users_file"] = self.users_path.name
            self.security.pop("users", None)
            _write_security(self.config_path, self.security)
        text = ("# People who can sign in; see `otab user --help`. Keep this file out of git.\n"
                + yaml.safe_dump({"users": self.users}, sort_keys=False, allow_unicode=True, width=120))
        tmp = self.users_path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(self.users_path)
        ignore = self.users_path.parent / ".gitignore"
        lines = ignore.read_text(encoding="utf-8").splitlines() if ignore.exists() else []
        if self.users_path.name not in lines:
            ignore.write_text("\n".join(lines + [self.users_path.name]) + "\n", encoding="utf-8")


def upsert_user(project, name: str, password_hash: str, roles: list[str], editor: bool = False,
                admin: bool = False, email: str | None = None) -> bool:
    name = name.strip()
    if not re.match(r"^[^:\s][^:]*$", name):
        raise UserError("a user name cannot be empty, start with a space, or contain ':'")
    for r in roles:
        if r.casefold() not in project.model.roles:
            known = ", ".join(x.name for x in project.model.roles.values()) or "none"
            raise UserError(f"the model has no role named {r!r} (roles: {known})")
    store = _Store(project)
    users = store.users
    entry: dict = {"name": name, "password_hash": password_hash}
    if roles:
        entry["roles"] = roles
    if admin:
        entry["admin"] = True
    if editor:
        entry["editor"] = True
    if email:
        entry["email"] = email
    replaced = False
    for k, spec in enumerate(users):
        if isinstance(spec, dict) and str(spec.get("name", "")).casefold() == name.casefold():
            users[k], replaced = entry, True
    if not replaced:
        users.append(entry)
    store.save()
    return replaced


def set_password(project, name: str, password_hash: str) -> None:
    store = _Store(project)
    for spec in store.users:
        if isinstance(spec, dict) and str(spec.get("name", "")).casefold() == name.casefold():
            spec["password_hash"] = password_hash
            return store.save()
    raise UserError(f"no user named {name!r}")


def remove_user(project, name: str) -> None:
    store = _Store(project)
    kept = [u for u in store.users
            if not (isinstance(u, dict) and str(u.get("name", "")).casefold() == name.casefold())]
    if len(kept) == len(store.users):
        raise UserError(f"no user named {name!r}")
    store.users[:] = kept
    store.save()
