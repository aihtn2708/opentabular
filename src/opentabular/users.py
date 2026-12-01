"""Edit the people who can sign in: `security.users` in opentabular.yml.

The rest of the file is kept as it is, comments included. The `security:`
section itself is rewritten, so comments inside it are not kept.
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


def _security(project) -> tuple[Path, dict, list]:
    path = _config_file(project)
    config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    security = dict(config.get("security") or {})
    users = list(security.get("users") or [])
    return path, security, users


def upsert_user(project, name: str, password_hash: str, roles: list[str], editor: bool = False,
                admin: bool = False, email: str | None = None) -> bool:
    name = name.strip()
    if not re.match(r"^[^:\s][^:]*$", name):
        raise UserError("a user name cannot be empty, start with a space, or contain ':'")
    for r in roles:
        if r.casefold() not in project.model.roles:
            known = ", ".join(x.name for x in project.model.roles.values()) or "none"
            raise UserError(f"the model has no role named {r!r} (roles: {known})")
    path, security, users = _security(project)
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
    security["users"] = users
    _write_security(path, security)
    return replaced


def set_password(project, name: str, password_hash: str) -> None:
    path, security, users = _security(project)
    for spec in users:
        if isinstance(spec, dict) and str(spec.get("name", "")).casefold() == name.casefold():
            spec["password_hash"] = password_hash
            security["users"] = users
            return _write_security(path, security)
    raise UserError(f"no user named {name!r}")


def remove_user(project, name: str) -> None:
    path, security, users = _security(project)
    kept = [u for u in users if not (isinstance(u, dict) and str(u.get("name", "")).casefold() == name.casefold())]
    if len(kept) == len(users):
        raise UserError(f"no user named {name!r}")
    security["users"] = kept
    _write_security(path, security)
