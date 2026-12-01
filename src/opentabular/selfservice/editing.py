"""Changes to a project made from the browser: data uploads and measures.

Every change is checked before it is kept: the model is reloaded and the
measure compiled; if anything fails, the files are put back as they were.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from opentabular.engine import CompileError, Query, UnsupportedError
from opentabular.engine.lineage import used_by
from opentabular.model.edit import EditError, delete_measure, upsert_measure
from opentabular.model.tmdl import TmdlError
from opentabular.project import Project, ProjectError
from opentabular.security import Identity
from opentabular.selfservice.ingest import SUPPORTED, ImportError_, import_files

MAX_UPLOAD = int(float(os.environ.get("OTAB_MAX_UPLOAD_MB", "200")) * 1024 * 1024)


class ChangeRefused(Exception):
    """The change was not made; the message says why."""


def can_edit(identity: Identity | None) -> bool:
    """Who may change the model from the browser: anyone on a server without
    sign-in (unless it previews a role), admins, and users marked editor."""
    if identity is None:
        return True
    return identity.admin or identity.editor


def _snapshot(root: Path) -> dict[Path, bytes]:
    files = list((root / "definition").rglob("*.tmdl")) + [root / "opentabular.yml"]
    return {f: f.read_bytes() for f in files if f.exists()}


def _restore(root: Path, saved: dict[Path, bytes]) -> None:
    for f in list((root / "definition").rglob("*.tmdl")) + [root / "opentabular.yml"]:
        if f not in saved and f.exists():
            f.unlink()
    for f, data in saved.items():
        f.write_bytes(data)


def save_upload(root: Path, filename: str, stream, length: int) -> dict:
    """Store an uploaded file in data/ and add it to the model."""
    name = Path(filename).name
    stem, ext = Path(name).stem, Path(name).suffix.lower()
    if ext not in SUPPORTED:
        raise ChangeRefused(f"{name}: unsupported file type (use CSV, TSV, Parquet or Excel)")
    if length <= 0 or length > MAX_UPLOAD:
        raise ChangeRefused(f"files must be between 1 byte and {MAX_UPLOAD // (1024 * 1024)} MB")
    data_dir = root / "data"
    data_dir.mkdir(exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-z._ ()-]+", "_", stem).strip(" .") or "upload"
    target, n = data_dir / f"{safe}{ext}", 2
    while target.exists():
        target, n = data_dir / f"{safe}_{n}{ext}", n + 1
    remaining = length
    with open(target, "wb") as f:
        while remaining:
            chunk = stream.read(min(remaining, 1 << 20))
            if not chunk:
                break
            f.write(chunk)
            remaining -= len(chunk)
    if remaining:
        target.unlink()
        raise ChangeRefused("the upload was cut off")
    saved = _snapshot(root)
    try:
        result = import_files(root, [target], move=True)
        Project.load(root)  # the whole model must still load
    except Exception as e:
        _restore(root, saved)
        if target.exists():
            target.unlink()
        if isinstance(e, (ImportError_, ProjectError, TmdlError, EditError)):
            raise ChangeRefused(str(e)) from None
        raise ChangeRefused(f"{name} could not be added: {e}") from None
    return result.as_dict()


def save_measure(root: Path, body: dict) -> dict:
    """Add or replace a measure, keeping it only if it compiles."""
    table = str(body.get("table") or "").strip()
    name = str(body.get("name") or "").strip()
    expression = str(body.get("expression") or "").strip()
    if not table or not name or not expression:
        raise ChangeRefused("a measure needs a table, a name and a DAX expression")
    if any(ch in name for ch in "[]\n"):
        raise ChangeRefused("a measure name cannot contain [ ] or line breaks")
    original = str(body.get("original") or "").strip()
    old_name = original or name
    project = Project.load(root)
    clash = project.model.find_measure(name)
    if clash is not None and clash.name.casefold() != original.casefold():
        raise ChangeRefused(f"a measure named [{clash.name}] already exists")
    if original and project.model.find_measure(original) is None:
        raise ChangeRefused(f"no measure named [{original}]")
    table_obj = project.model.tables.get(table.casefold())
    if table_obj is None or table_obj.column(name) is not None:
        raise ChangeRefused(f"unknown table '{table}'" if table_obj is None
                            else f"'{table}' has a column named {name}; choose another name")
    saved = _snapshot(root)
    definition = root / str(project.config.get("model", "definition"))
    try:
        renamed = project.model.find_measure(old_name) if old_name.casefold() != name.casefold() else None
        if renamed is not None:
            dependents = used_by(project.model, renamed)
            if dependents:
                raise ChangeRefused(f"[{old_name}] is used by {', '.join(f'[{d}]' for d in dependents)}; "
                                    "renaming it would break them")
            delete_measure(definition, old_name)
        home = next((t for t in project.model.tables.values() if name.casefold() in t.measures), None)
        if home is not None and home is not table_obj:
            delete_measure(definition, name)  # moving it to another table
        upsert_measure(definition, table_obj.name, name, expression, body.get("description") or None,
                       body.get("format") or None, body.get("folder") or None)
        reloaded = Project.load(root)
        saved_measure = reloaded.model.find_measure(name)
        if saved_measure is None:
            raise ChangeRefused(f"[{name}] was not written")
        reloaded.compiler().check_measure(saved_measure)
    except UnsupportedError as e:
        _restore(root, saved)
        raise ChangeRefused(f"not saved: {_short(e, name)}") from None
    except (CompileError, ProjectError, TmdlError, EditError) as e:
        _restore(root, saved)
        raise ChangeRefused(f"not saved: {_short(e, name)}") from None
    except ChangeRefused:
        _restore(root, saved)
        raise
    return {"saved": name, "table": table_obj.name}


def remove_measure(root: Path, name: str, force: bool = False) -> dict:
    project = Project.load(root)
    m = project.model.find_measure(name)
    if m is None:
        raise ChangeRefused(f"no measure named [{name}]")
    dependents = used_by(project.model, m)
    if dependents and not force:
        raise ChangeRefused(f"[{m.name}] is used by {', '.join(f'[{d}]' for d in dependents)}")
    saved = _snapshot(root)
    try:
        delete_measure(root / str(project.config.get("model", "definition")), m.name)
        Project.load(root)
    except (EditError, ProjectError, TmdlError) as e:
        _restore(root, saved)
        raise ChangeRefused(str(e)) from None
    return {"deleted": m.name}


def preview_measure(project: Project, expression: str, identity: Identity | None) -> dict:
    """The grand total of a DAX expression, to try it before saving."""
    if not expression.strip():
        raise ChangeRefused("write a DAX expression to preview")
    result = project.run(Query([f"Preview = {expression}"]), allow_adhoc_measures=True, identity=identity)
    return {"value": result.rows[0][0] if result.rows else None}


def data_summary(project: Project) -> dict:
    """Tables with their files, sizes, columns and measures."""
    engine = project.engine()
    tables: list[dict[str, Any]] = []
    for t in project.model.tables.values():
        if t.is_calc_group:
            tables.append({"name": t.name, "kind": "calculation group",
                           "items": [i.name for i in t.calc_items or []], "measures": []})
            continue
        src = project._source(t)
        try:
            rows = engine.query(f"SELECT COUNT(*) FROM {project.relation_for(t)}")[0][0]
        except Exception:
            rows = None
        tables.append({
            "name": t.name, "kind": "table", "description": t.description, "file": src.get("file"),
            "relation": src.get("table"), "rows": rows,
            "key": key.name if (key := project.model.key_column(t.name)) else None,
            "columns": [{"name": c.name, "type": c.data_type, "calculated": c.expression is not None}
                        for c in t.columns.values()],
            "measures": [{"name": m.name, "expression": m.expression, "description": m.description,
                          "format": m.format_string, "folder": m.display_folder}
                         for m in t.measures.values()],
        })
    rels = [{"from": f"'{r.from_table}'[{r.from_column}]", "to": f"'{r.to_table}'[{r.to_column}]",
             "active": r.is_active} for r in project.model.relationships]
    return {"tables": tables, "relationships": rels}


def _short(e: Exception, name: str) -> str:
    text = str(e)
    prefix = f"in measure [{name}]: "
    return text[len(prefix):] if text.startswith(prefix) else text
