"""Generated reference material: operator reference and JSON Schema files."""
from __future__ import annotations

import json
from pathlib import Path

from .expr import OPS
from .schema import MANIFEST, SECTIONS, _FIELD

CATEGORY_TITLES = {
    "logic": "Logic", "state": "Value states", "comparison": "Comparison", "sets": "Sets",
    "data": "Data access", "collections": "Collections", "quantifiers": "Quantifiers",
    "math": "Arithmetic", "aggregation": "Aggregation", "strings": "Strings", "units": "Units",
    "dates": "Dates and windows", "tables": "Tables", "relations": "Relations", "history": "History",
}
_FORMS = {"list": "list of operands", "unary": "single operand", "named": "named arguments",
          "flex": "single operand, or named arguments with `over`"}


def operator_reference() -> str:
    """Markdown reference of every operator, generated from the registry."""
    lines = ["# Operator reference", "",
             "Generated from the operator registry (`python -m app.engine operators`). "
             "An operator that is not listed here does not exist; using one is a catalog error.", ""]
    for category, title in CATEGORY_TITLES.items():
        ops = sorted((o for o in OPS.values() if o.category == category), key=lambda o: o.name)
        if not ops:
            continue
        lines += [f"## {title}", "", "| Operator | Arguments | Meaning | Example |", "|---|---|---|---|"]
        for spec in ops:
            if spec.form in ("named", "flex") and spec.params:
                shape = ", ".join(f"`{name}`" + ("" if not kind.endswith("?") else " (optional)")
                                  for name, kind in spec.params.items())
                if spec.form == "flex":
                    shape = f"one list, or {shape}"
            elif spec.form == "list":
                high = "n" if spec.max_args is None else str(spec.max_args)
                shape = f"{spec.min_args}" if high == str(spec.min_args) else f"{spec.min_args}–{high}"
                shape += " operands"
            else:
                shape = _FORMS[spec.form]
            example = spec.example.replace("|", "\\|")
            lines.append(f"| `{spec.name}` | {shape} | {spec.doc.replace('|', chr(92) + '|')} | `{example}` |")
        lines.append("")
    return "\n".join(lines)


def schemas() -> dict[str, dict]:
    """JSON Schema documents by file name."""
    base = "https://lyndrix.eu/schemas/server-manager/catalog/v3/"
    expression = {
        "$schema": "https://json-schema.org/draft/2020-12/schema", "$id": base + "expression.schema.json",
        "title": "Expression",
        "description": "A literal, a `$reference`, a list of expressions, or a mapping with exactly one "
                       "operator key. See the operator reference.",
        "anyOf": [
            {"type": ["string", "number", "boolean", "null"]},
            {"type": "array", "items": {"$ref": "#"}},
            {"type": "object", "minProperties": 1, "maxProperties": 1,
             "propertyNames": {"enum": sorted(OPS) + ["expr"]}},
        ],
    }
    out = {"expression.schema.json": expression}
    defs = {"field": _FIELD.schema()}
    manifest = MANIFEST.schema()
    out["manifest.schema.json"] = {"$schema": "https://json-schema.org/draft/2020-12/schema",
                                   "$id": base + "manifest.schema.json", "title": "Catalog manifest (catalog.yml)",
                                   **manifest}
    properties = {}
    for name, spec in SECTIONS.items():
        items = spec.schema()
        properties[name] = ({"anyOf": [{"type": "array", "items": items},
                                       {"type": "object", "description": "Short form: name → value."}]}
                            if name == "parameters" else {"type": "array", "items": items})
    out["catalog-file.schema.json"] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema", "$id": base + "catalog-file.schema.json",
        "title": "Catalog file", "description": "A registered catalog file: a mapping of section name to items.",
        "type": "object", "additionalProperties": False, "properties": properties, "$defs": defs,
    }
    return out


def write_schemas(directory: Path) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, schema in schemas().items():
        path = directory / name
        path.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        written.append(path)
    return written
