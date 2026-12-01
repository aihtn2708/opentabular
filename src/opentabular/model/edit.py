"""Targeted edits to TMDL and project files.

Edits change only the lines they must: the rest of each file, including
lineage tags and annotations written by Power BI, stays byte for byte, so the
change reads cleanly in a git diff.
"""
from __future__ import annotations

import re
from pathlib import Path

_SIMPLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class EditError(Exception):
    pass


# ---------------------------------------------------------------------------
# Quoting
# ---------------------------------------------------------------------------

def quote_name(name: str) -> str:
    """A TMDL object name, quoted when it needs to be."""
    if _SIMPLE.match(name):
        return name
    return "'" + name.replace("'", "''") + "'"


def quote_value(value: str) -> str:
    """A TMDL property value; quoted when it has outer spaces or quotes."""
    if value != value.strip() or value.startswith('"'):
        return '"' + value.replace('"', '""') + '"'
    return value


def dax_table(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def dax_column(table: str, column: str) -> str:
    return f"{dax_table(table)}[{column.replace(']', ']]')}]"


def file_stem(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip() or "table"


# ---------------------------------------------------------------------------
# Reading the layout of a file
# ---------------------------------------------------------------------------

def _unit(lines: list[str]) -> str:
    for ln in lines:
        if ln.startswith("\t"):
            return "\t"
        m = re.match(r"^( +)\S", ln)
        if m:
            return m.group(1)
    return "\t"


def _level(line: str, unit: str) -> int:
    lead = line[: len(line) - len(line.lstrip())]
    return lead.count("\t") if unit == "\t" else len(lead.replace("\t", unit)) // len(unit)


def _decl_name(text: str, keyword: str) -> str | None:
    """The object name of a `keyword name ...` declaration line."""
    if not text.lower().startswith(keyword.lower() + " "):
        return None
    rest = text[len(keyword) + 1:].lstrip()
    if rest.startswith("'"):
        out, i = [], 1
        while i < len(rest):
            if rest[i] == "'":
                if rest[i + 1: i + 2] == "'":
                    out.append("'")
                    i += 2
                    continue
                return "".join(out)
            out.append(rest[i])
            i += 1
        return None
    m = re.match(r"^([^\s=]+)", rest)
    return m.group(1) if m else None


def find_table_file(definition: Path, table: str) -> Path:
    for f in sorted(definition.rglob("*.tmdl")):
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            name = _decl_name(line, "table")
            if name is not None and name.casefold() == table.casefold():
                return f
    raise EditError(f"no TMDL file declares table '{table}'")


def _block(lines: list[str], start: int, level: int, unit: str) -> int:
    """End (exclusive) of the object declared at `start`."""
    end = start + 1
    while end < len(lines):
        ln = lines[end]
        if ln.strip() and _level(ln, unit) <= level:
            break
        end += 1
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return end


def _with_description(lines: list[str], start: int) -> int:
    while start > 0 and lines[start - 1].strip().startswith("///"):
        start -= 1
    return start


# ---------------------------------------------------------------------------
# Measures
# ---------------------------------------------------------------------------

def _measure_lines(unit: str, name: str, expression: str, description: str | None,
                   format_string: str | None, folder: str | None) -> list[str]:
    i1, i2, i3 = unit, unit * 2, unit * 3
    out = [f"{i1}/// {d}" for d in (description or "").strip().splitlines() if d.strip()]
    expr = expression.strip()
    if "\n" in expr:
        out.append(f"{i1}measure {quote_name(name)} =")
        out += [f"{i3}{ln.rstrip()}" if ln.strip() else "" for ln in expr.splitlines()]
    else:
        out.append(f"{i1}measure {quote_name(name)} = {expr}")
    if format_string:
        out.append(f"{i2}formatString: {quote_value(format_string)}")
    if folder:
        out.append(f"{i2}displayFolder: {quote_value(folder)}")
    return out


def _find_measure(definition: Path, name: str) -> tuple[Path, list[str], int, int, str] | None:
    for f in sorted(definition.rglob("*.tmdl")):
        lines = f.read_text(encoding="utf-8-sig").split("\n")
        unit = _unit(lines)
        for k, ln in enumerate(lines):
            got = _decl_name(ln.strip(), "measure")
            if got is not None and got.casefold() == name.casefold() and _level(ln, unit) == 1:
                return f, lines, _with_description(lines, k), _block(lines, k, 1, unit), unit
    return None


def upsert_measure(definition: Path, table: str, name: str, expression: str, description: str | None = None,
                   format_string: str | None = None, folder: str | None = None) -> Path:
    """Add a measure to `table`, or replace the measure of that name. Returns
    the file written. Properties not given keep their current values only
    when they are written again by the caller."""
    found = _find_measure(definition, name)
    if found is not None:
        f, lines, start, end, unit = found
        new = _measure_lines(unit, name, expression, description, format_string, folder)
        lines[start:end] = new
        f.write_text("\n".join(lines), encoding="utf-8")
        return f
    f = find_table_file(definition, table)
    lines = f.read_text(encoding="utf-8-sig").split("\n")
    unit = _unit(lines)
    head = next(k for k, ln in enumerate(lines)
                if (_decl_name(ln, "table") or "").casefold() == table.casefold())
    end = _block(lines, head, 0, unit)
    # Before the first column, partition or hierarchy; else at the end of the table.
    at = end
    for k in range(head + 1, end):
        text = lines[k].strip()
        if _level(lines[k], unit) == 1 and re.match(r"^(column|partition|hierarchy|calculationGroup)\b", text):
            at = _with_description(lines, k)
            break
    new = _measure_lines(unit, name, expression, description, format_string, folder)
    lines[at:at] = new + [""] if at < end else [""] + new
    f.write_text("\n".join(lines), encoding="utf-8")
    return f


def delete_measure(definition: Path, name: str) -> Path:
    found = _find_measure(definition, name)
    if found is None:
        raise EditError(f"no measure named [{name}]")
    f, lines, start, end, _ = found
    while end < len(lines) and not lines[end].strip() and (start == 0 or not lines[start - 1].strip()):
        end += 1  # do not leave two blank lines behind
    del lines[start:end]
    f.write_text("\n".join(lines), encoding="utf-8")
    return f


# ---------------------------------------------------------------------------
# Relationships and project sources
# ---------------------------------------------------------------------------

def _rel_ref(table: str, column: str) -> str:
    return f"{quote_name(table)}.{quote_name(column)}"


def add_relationship(root: Path, frm: tuple[str, str], to: tuple[str, str], active: bool = True) -> str:
    path = root / "definition" / "relationships.tmdl"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    base = re.sub(r"[^0-9A-Za-z]+", "_", f"{frm[0]}_{frm[1]}_to_{to[0]}").strip("_").lower()
    taken = {(_decl_name(ln, "relationship") or "").casefold() for ln in text.splitlines()}
    name, n = base, 2
    while name.casefold() in taken:
        name, n = f"{base}_{n}", n + 1
    block = [f"relationship {name}"]
    if not active:
        block.append("\tisActive: false")
    block += [f"\tfromColumn: {_rel_ref(*frm)}", f"\ttoColumn: {_rel_ref(*to)}"]
    text = (text.rstrip("\n") + "\n\n" if text.strip() else "") + "\n".join(block) + "\n"
    path.write_text(text, encoding="utf-8")
    return name


def add_sources(cfg: Path, mapping: dict[str, str]) -> None:
    """Add `Table: path` entries under `sources:` in opentabular.yml, keeping
    the rest of the file (comments included) as it is."""
    if not mapping:
        return
    lines = cfg.read_text(encoding="utf-8").split("\n")
    entries = [f"  {_yaml_key(k)}: {v}" for k, v in mapping.items()]
    head = next((k for k, ln in enumerate(lines) if re.match(r"^sources\s*:\s*(#.*)?$", ln)), None)
    if head is None:
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ["", "sources:"] + entries + [""]
    else:
        end = head + 1
        while end < len(lines) and (not lines[end].strip() or lines[end].startswith((" ", "\t", "#"))):
            end += 1
        while end > head + 1 and not lines[end - 1].strip():
            end -= 1
        lines[end:end] = entries
    cfg.write_text("\n".join(lines), encoding="utf-8")


def _yaml_key(key: str) -> str:
    return key if re.match(r"^[A-Za-z_][A-Za-z0-9_ ]*$", key) and key == key.strip() else \
        "'" + key.replace("'", "''") + "'"
