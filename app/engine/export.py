"""Configurable exports in declared standard formats (JSON, YAML, CSV).

An export profile maps data to columns or to an object structure with
expressions. Profiles cannot run programs, and they never see more than the
caller may read: fields whose classification is excluded (by the profile or
by the caller's permissions) are removed before any expression runs.
"""
from __future__ import annotations

import csv
import io
import json
import re
from typing import Any, Iterable, Mapping

import yaml

from .diagnostics import EvalError
from .loader import Catalog, is_document_leaf
from .model import object_fields
from .rules import RuleRunner
from .values import Quantity, is_gap, is_number, round_decimal, to_decimal, to_plain

CONTENT_TYPES = {"json": "application/json", "yaml": "application/yaml", "csv": "text/csv"}
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t")
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


def filter_classified(catalog: Catalog, fields: Iterable[Mapping[str, Any]], values: Any,
                      excluded: set[str]) -> Any:
    """Drop every field whose classification is excluded (recursively)."""
    if not isinstance(values, Mapping):
        return values
    out = dict(values)
    for field in fields:
        field_id = str(field["id"])
        if field_id not in out:
            continue
        if str(field.get("classification", "")) in excluded:
            del out[field_id]
            continue
        value = out[field_id]
        if field["type"] == "object":
            out[field_id] = filter_classified(catalog, object_fields(catalog, field), value, excluded)
        elif field["type"] in ("list", "set") and field["items"]["type"] == "object" and isinstance(value, list):
            inner = object_fields(catalog, field["items"])
            out[field_id] = [filter_classified(catalog, inner, entry, excluded) for entry in value]
    return out


def _cell(runner: RuleRunner, value: Any, spec: Mapping[str, Any] | None) -> Any:
    if is_gap(value) or value is None:
        return None
    spec = spec or {}
    if isinstance(value, Quantity) and spec.get("unit"):
        value = runner.services.units.convert(value, str(spec["unit"])).value
    if "digits" in spec and (is_number(value) or isinstance(value, Quantity)):
        number = value.value if isinstance(value, Quantity) else to_decimal(value)
        rounded = round_decimal(number, digits=int(spec["digits"]), mode=spec.get("mode", "half_up"))
        return format(rounded, f".{int(spec['digits'])}f")
    return _without_states(to_plain(value))


def _without_states(value: Any) -> Any:
    """Unavailable values nested inside an exported structure become ``null``."""
    if isinstance(value, dict):
        if set(value) == {"$state"}:
            return None
        return {key: _without_states(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_without_states(item) for item in value]
    return value


def _csv_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        value = "; ".join(_csv_text(v) for v in value)
    elif isinstance(value, Mapping):
        value = json.dumps(value, sort_keys=True, default=str)
    # One record per line: line breaks inside a cell become a space, so no
    # reader can take the rest of a cell for a new row.
    text = " ".join(str(value).splitlines()) if isinstance(value, str) else str(value)
    # Spreadsheet programs execute cells that start like a formula. Plain
    # numbers (also negative, also formatted ones) are left alone.
    if isinstance(value, str) and not _NUMBER.match(text) and text.startswith(_FORMULA_PREFIXES):
        text = "'" + text
    return text


def _document(runner: RuleRunner, node: Any, loc: Mapping[str, Any]) -> Any:
    if is_document_leaf(node):
        return _cell(runner, runner.eval(node, loc), None)
    if isinstance(node, Mapping):
        return {str(key): _document(runner, child, loc) for key, child in node.items()}
    return [_document(runner, child, loc) for child in node]


def render_export(catalog: Catalog, export_id: str, roots: Mapping[str, Any], context: Mapping[str, Any],
                  locale: str | None = None) -> dict:
    """Render one export profile. Raises :class:`EvalError` on a technical failure."""
    profile = catalog.get("exports", export_id)
    if profile is None:
        raise EvalError("UNKNOWN_EXPORT", f"unknown export profile '{export_id}'")
    runner = RuleRunner(catalog, roots, context, locale=locale)
    rows: list[dict] | None = None
    groups: list[dict] | None = None
    if profile.get("columns"):
        spec = profile.get("rows")
        if spec:
            entries, _origin = runner.evaluator.collection(spec["over"], {})
            if is_gap(entries):
                entries = []
            name = str(spec.get("as") or "row")
        else:
            entries, name = [roots], "row"
        scoped = []
        for index, entry in enumerate(entries):
            loc = {"row": entry, name: entry, "row_index": index}
            if spec and "where" in spec:
                keep = runner.condition(spec["where"], loc)
                if is_gap(keep) or not keep:
                    continue
            scoped.append(loc)
        for sort in reversed(profile.get("sort_by") or ()):
            units: dict[str, str] = {}

            def key(loc: Mapping[str, Any], sort=sort, units=units) -> tuple:
                value = runner.eval(sort["value"], loc)
                if is_gap(value) or value is None:
                    return (1, "")
                if isinstance(value, Quantity):
                    # Compare quantities in one unit — the first one seen.
                    target = units.setdefault("unit", value.unit)
                    value = runner.services.units.convert(value, target).value
                return (0, to_decimal(value)) if is_number(value) else (0, str(value))
            scoped.sort(key=key, reverse=bool(sort.get("desc", False)))
        rows = []
        for loc in scoped:
            row = {str(c["name"]): _cell(runner, runner.eval(c["value"], loc), c.get("format"))
                   for c in profile["columns"]}
            if "group_by" in profile:
                row["__group__"] = to_plain(runner.eval(profile["group_by"], loc))
            rows.append(row)
        if "group_by" in profile:
            groups = []
            for row in rows:
                group_key = row.pop("__group__")
                group_key = None if isinstance(group_key, dict) and "$state" in group_key else group_key
                bucket = next((g for g in groups if g["group"] == group_key), None)
                if bucket is None:
                    bucket = {"group": group_key, "rows": []}
                    groups.append(bucket)
                bucket["rows"].append(row)
            rows = [row for group in groups for row in group["rows"]]
    fmt = profile["format"]
    if fmt == "csv":
        buffer = io.StringIO()
        names = [str(c["name"]) for c in profile["columns"]]
        writer = csv.writer(buffer, delimiter=str(profile.get("delimiter", ",")), lineterminator="\n")
        writer.writerow(names)
        for row in rows or ():
            writer.writerow([_csv_text(row[name]) for name in names])
        content = buffer.getvalue()
    else:
        if "document" in profile:
            data = _document(runner, profile["document"], {"rows": groups if groups is not None else rows})
            if rows is not None and isinstance(data, dict):
                data.setdefault("rows", groups if groups is not None else rows)
        else:
            data = groups if groups is not None else rows
        if fmt == "json":
            content = json.dumps(data, indent=2, sort_keys=False, ensure_ascii=False, default=str) + "\n"
        else:
            content = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    return {"export": str(export_id), "format": fmt, "content_type": CONTENT_TYPES[fmt],
            "filename": f"{export_id}.{fmt}", "content": content, "errors": runner.errors}
