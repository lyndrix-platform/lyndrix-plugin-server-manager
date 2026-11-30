"""Catalog loading: read → structure → references → semantics → capabilities → freeze.

``load_catalog`` either returns a complete, immutable :class:`Catalog` or
raises :class:`CatalogError` with every diagnostic. There is no partially
loaded state; callers swap one reference to activate a new snapshot.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from .diagnostics import CatalogError, Diagnostic, EvalError, format_path
from .expr import check_pattern, collect_ops, collect_refs, expand_infix
from .schema import MANIFEST, RULE, SCHEMA_VERSION, SECTIONS
from .spec import Checker
from .timecalc import Calendar, compare, parse_instant
from .values import Units, to_decimal, to_plain
from .yamlio import Document, read_document

# What this engine version can do. A manifest that requires anything else is
# rejected with a readable error instead of being half-understood.
ENGINE_CAPABILITIES = frozenset({
    "core/1", "expressions/1", "units/1", "time/1", "tables/1", "types/1", "products/1",
    "options/1", "rules/1", "templates/1", "derivations/1", "operations/1", "pricing/1",
    "objects/1", "forms/1", "workflows/1", "approvals/1", "exports/1", "tests/1",
    "provenance/1",
})
SUPPORTED_SCHEMA_VERSIONS = (SCHEMA_VERSION,)
MANIFEST_NAMES = ("catalog.yml", "catalog.yaml", "catalog.json")
CATALOG_SUFFIXES = (".yml", ".yaml", ".json")
RESERVED_PREFIXES = ("std.",)
MAX_TABLE_ROWS = 1500
MAX_TEMPLATE_DEPTH = 8
MAX_FILES = 200

_BUILTIN_DIR = Path(__file__).parent / "builtin"


# ── Immutable containers ──────────────────────────────────────────────────────

class FrozenDict(dict):
    """A read-only dict. Getters may hand it out without risking the snapshot."""

    def _readonly(self, *args: Any, **kwargs: Any) -> Any:
        raise TypeError("the active catalog is immutable")

    __setitem__ = __delitem__ = _readonly  # type: ignore[assignment]
    clear = pop = popitem = setdefault = update = _readonly  # type: ignore[assignment]
    __ior__ = _readonly  # type: ignore[assignment]

    def __hash__(self) -> int:  # type: ignore[override]
        return id(self)

    def __reduce__(self):
        return (dict, (dict(self),))


def freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return FrozenDict({key: freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(item) for item in value)
    return value


def thaw(value: Any) -> Any:
    """A private, mutable deep copy of catalog data."""
    if isinstance(value, Mapping):
        return {key: thaw(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [thaw(item) for item in value]
    return value


class Catalog:
    """One validated, immutable catalog state."""

    def __init__(self, *, manifest: Mapping[str, Any], sections: Mapping[str, Mapping[str, Any]],
                 diagnostics: Iterable[Diagnostic], directory: str, files: Iterable[str],
                 raw: Mapping[str, Any] | None = None) -> None:
        self.manifest = freeze(manifest)
        # The sections as written (before template and inheritance expansion);
        # the test runner re-validates patched copies of them.
        self.raw = freeze(raw or {})
        self.sections: Mapping[str, Mapping[str, Any]] = freeze(sections)
        self.diagnostics = tuple(diagnostics)
        self.directory = directory
        self.files = tuple(files)
        info = manifest.get("catalog") or {}
        self.id = str(info.get("id", ""))
        self.version = str(info.get("version", ""))
        self.mode = str(info.get("mode", "production"))
        self.schema_version = int(manifest["schema_version"])
        self.limits = self.manifest.get("limits") or FrozenDict()
        canonical = json.dumps(
            to_plain({"manifest": {k: v for k, v in manifest.items() if k != "files"},
                      "sections": sections}),
            sort_keys=True, separators=(",", ":"), default=str,
        )
        self.content_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        self.units = Units(self.sections.get("units") or {})
        self.calendars = {cid: Calendar(spec) for cid, spec in (self.sections.get("calendars") or {}).items()}

    def section(self, name: str) -> Mapping[str, Any]:
        return self.sections.get(name) or FrozenDict()

    def get(self, section: str, item_id: Any) -> Any:
        return self.section(section).get(str(item_id)) if item_id is not None else None

    def describe(self) -> dict:
        return {
            "id": self.id, "version": self.version, "hash": self.content_hash,
            "schema_version": self.schema_version, "mode": self.mode,
        }

    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity != "error"]


# ── Loading context ───────────────────────────────────────────────────────────

class _Build:
    """Mutable state of one load: diagnostics and where every item came from."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.diagnostics: list[Diagnostic] = []
        self.sections: dict[str, dict[str, Any]] = {}
        self.origins: dict[tuple[str, str], tuple[Document, tuple]] = {}
        self.references: list[tuple[str, str, Document | None, tuple]] = []

    def add(self, diagnostic: Diagnostic) -> None:
        self.diagnostics.append(diagnostic)

    def error(self, code: str, message: str, section: str | None = None, item_id: Any = None,
              sub: tuple = (), severity: str = "error") -> None:
        origin = self.origins.get((section or "", str(item_id))) if section else None
        if origin:
            doc, path = origin
            self.add(doc.diagnostic(code, message, path + tuple(sub), severity))
        else:
            where = format_path(([section] if section else []) + ([item_id] if item_id is not None else []) + list(sub))
            self.add(Diagnostic(code, message, severity, None, where))

    def warn(self, code: str, message: str, section: str | None = None, item_id: Any = None,
             sub: tuple = ()) -> None:
        self.error(code, message, section, item_id, sub, severity="warning")

    @property
    def failed(self) -> bool:
        return any(d.severity == "error" for d in self.diagnostics)

    def items(self, section: str) -> dict[str, Any]:
        return self.sections.get(section) or {}


def _confined(directory: Path, relative: str) -> Path | None:
    """Resolve a manifest path; ``None`` when it would leave the catalog directory."""
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts:
        return None
    root = directory.resolve()
    resolved = (root / candidate).resolve()
    if resolved != root and root not in resolved.parents:
        return None
    return resolved


def find_manifest(directory: Path) -> Path | None:
    for name in MANIFEST_NAMES:
        path = directory / name
        if path.is_file():
            return path
    return None


# ── Step 1: read ──────────────────────────────────────────────────────────────

def _read_manifest(build: _Build, path: Path) -> tuple[dict, Document] | None:
    try:
        doc = read_document(path)
    except CatalogError as exc:
        build.diagnostics.extend(exc.diagnostics)
        return None
    checker = Checker()
    MANIFEST.check(doc.data, (), checker)
    for code, message, where in checker.problems:
        build.add(doc.diagnostic(code, message, where))
    if checker.problems or not isinstance(doc.data, dict):
        return None
    manifest = doc.data
    version = manifest["schema_version"]
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        build.add(doc.diagnostic(
            "UNSUPPORTED_SCHEMA_VERSION",
            f"schema_version {version} is not supported by this engine "
            f"(supported: {', '.join(map(str, SUPPORTED_SCHEMA_VERSIONS))})", ("schema_version",)))
    for index, capability in enumerate(manifest.get("requires") or ()):
        if capability not in ENGINE_CAPABILITIES:
            build.add(doc.diagnostic(
                "UNSUPPORTED_CAPABILITY",
                f"the catalog requires the engine capability '{capability}', which this version "
                f"does not provide (available: {', '.join(sorted(ENGINE_CAPABILITIES))})",
                ("requires", index)))
    info = manifest["catalog"]
    if "valid_from" in info and "valid_until" in info:
        if compare(parse_instant(info["valid_from"]), parse_instant(info["valid_until"])) >= 0:
            build.add(doc.diagnostic("INVALID_WINDOW", "valid_from must be before valid_until", ("catalog",)))
    return manifest, doc


def _read_files(build: _Build, manifest: Mapping[str, Any], manifest_doc: Document | None) -> list[str]:
    entries = list(manifest.get("files") or ())
    names: list[str] = []
    if len(entries) > MAX_FILES:
        build.add(Diagnostic("TOO_MANY_FILES", f"more than {MAX_FILES} catalog files"))
        return names
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        where = ("files", index)
        relative = str(entry["path"])
        target = _confined(build.directory, relative)
        if target is None:
            build.add(_at(manifest_doc, "PATH_OUTSIDE_CATALOG",
                          f"'{relative}' leaves the catalog directory", where))
            continue
        if relative in seen:
            build.add(_at(manifest_doc, "DUPLICATE_FILE", f"file '{relative}' is registered twice", where))
            continue
        seen.add(relative)
        for position, section in enumerate(entry["sections"]):
            if section not in SECTIONS:
                build.add(_at(manifest_doc, "UNKNOWN_SECTION",
                              f"unknown section '{section}' (known: {', '.join(sorted(SECTIONS))})",
                              where + ("sections", position)))
        if not target.is_file():
            if entry.get("required", True):
                build.add(_at(manifest_doc, "FILE_MISSING", f"registered file '{relative}' does not exist", where))
            else:
                build.add(_at(manifest_doc, "OPTIONAL_FILE_MISSING",
                              f"optional file '{relative}' does not exist", where, "info"))
            continue
        try:
            doc = read_document(target, relative)
        except CatalogError as exc:
            build.diagnostics.extend(exc.diagnostics)
            continue
        names.append(relative)
        _read_sections(build, doc, set(entry["sections"]))
    registered = seen | set(MANIFEST_NAMES)
    for path in sorted(build.directory.rglob("*")):
        relative = path.relative_to(build.directory).as_posix()
        if path.is_file() and path.suffix in CATALOG_SUFFIXES and relative not in registered:
            build.add(Diagnostic("UNREGISTERED_FILE",
                                 "file is not registered in the manifest and was ignored",
                                 "warning", relative))
    return names


def _at(doc: Document | None, code: str, message: str, path: tuple, severity: str = "error") -> Diagnostic:
    if doc is None:
        return Diagnostic(code, message, severity, None, format_path(path))
    return doc.diagnostic(code, message, path, severity)


def _read_sections(build: _Build, doc: Document, allowed: set[str]) -> None:
    if not isinstance(doc.data, dict):
        build.add(doc.diagnostic("INVALID_TYPE", "a catalog file must be a mapping of sections"))
        return
    for section, content in doc.data.items():
        if section not in SECTIONS:
            build.add(doc.diagnostic(
                "UNKNOWN_SECTION",
                f"unknown section '{section}' (known: {', '.join(sorted(SECTIONS))})", (section,)))
            continue
        if section not in allowed:
            build.add(doc.diagnostic(
                "SECTION_NOT_REGISTERED",
                f"section '{section}' is not registered for this file in the manifest", (section,)))
            continue
        if section == "parameters" and isinstance(content, dict):
            content = [{"id": key, "value": value} for key, value in content.items()]
            paths = [(section, key) for key in doc.data[section]]
        elif isinstance(content, list):
            paths = [(section, index) for index in range(len(content))]
        elif content is None:
            continue
        else:
            build.add(doc.diagnostic("INVALID_TYPE", f"section '{section}' must be a list of items", (section,)))
            continue
        store = build.sections.setdefault(section, {})
        for entry, path in zip(content, paths):
            _add_item(build, doc, section, entry, path, store)


def _add_item(build: _Build, doc: Document, section: str, entry: Any, path: tuple, store: dict) -> None:
    checker = Checker()
    SECTIONS[section].check(entry, path, checker)
    for code, message, where in checker.problems:
        build.add(doc.diagnostic(code, message, where))
    if not isinstance(entry, dict) or "id" not in entry:
        return
    item_id = str(entry["id"])
    if item_id.startswith(RESERVED_PREFIXES) and not doc.file.startswith("<builtin>"):
        build.add(doc.diagnostic("RESERVED_ID", f"ids starting with {' or '.join(RESERVED_PREFIXES)} are reserved",
                                 path + ("id",)))
    if item_id in store:
        first_doc, first_path = build.origins[(section, item_id)]
        build.add(doc.diagnostic(
            "DUPLICATE_ID",
            f"{section} id '{item_id}' is defined twice (first at {first_doc.file}:{first_doc.line(first_path)}); "
            "definitions are never merged or overridden by file order", path + ("id",)))
        return
    store[item_id] = entry
    build.origins[(section, item_id)] = (doc, path)
    for ref_section, ref_id, where in checker.references:
        build.references.append((ref_section, ref_id, doc, where))


# ── Step 2: expansion (templates, inheritance) ────────────────────────────────

def _load_builtin(build: _Build) -> None:
    """Rule templates and definitions shipped with the engine (``std.*``)."""
    for path in sorted(_BUILTIN_DIR.glob("*.yml")):
        doc = read_document(path, f"<builtin>/{path.name}")
        _read_sections(build, doc, {"templates", "definitions"})


def expand_rule(build: _Build, rule: Mapping[str, Any], section: str, owner: Any, sub: tuple,
                depth: int = 0, trail: tuple = ()) -> dict | None:
    """Apply ``use``/``with``. Merge rule: keys written on the rule replace the
    template's keys as a whole (no deep merge, lists are never concatenated);
    ``{arg: name}`` inside the template body is replaced by the argument, and
    constant arguments can be shown in messages as ``{args.name}``."""
    if "use" not in rule:
        return dict(rule)
    template_id = str(rule["use"])
    template = build.items("templates").get(template_id)
    if template is None:
        build.error("UNKNOWN_REFERENCE", f"unknown template '{template_id}'", section, owner, sub + ("use",))
        return None
    if template_id in trail or depth >= MAX_TEMPLATE_DEPTH:
        build.error("TEMPLATE_CYCLE", f"template '{template_id}' is used recursively or nested too deeply",
                    section, owner, sub + ("use",))
        return None
    params = template.get("params") or {}
    given = dict(rule.get("with") or {})
    for name in given:
        if name not in params:
            build.error("UNKNOWN_ARGUMENT",
                        f"template '{template_id}' has no parameter '{name}' (known: {', '.join(params) or 'none'})",
                        section, owner, sub + ("with", name))
    args: dict[str, Any] = {}
    for name, spec in params.items():
        if name in given:
            args[name] = given[name]
        elif "default" in (spec or {}):
            args[name] = spec["default"]
        elif (spec or {}).get("required", False):
            build.error("MISSING_ARGUMENT", f"template '{template_id}' needs the argument '{name}'",
                        section, owner, sub + ("with",))
        else:
            args[name] = None
    body = _substitute(template["rule"], args)
    base = expand_rule(build, {**body, "id": rule.get("id", template_id)}, section, owner, sub,
                       depth + 1, trail + (template_id,))
    if base is None:
        return None
    own = {key: value for key, value in rule.items() if key not in ("use", "with")}
    merged = {**base, **own}
    merged["args"] = {**(base.get("args") or {}), **args}
    merged["template"] = template_id
    return merged


def _substitute(node: Any, args: Mapping[str, Any]) -> Any:
    """Replace every ``{arg: name}`` of a template body by the argument."""
    if isinstance(node, dict):
        if len(node) == 1 and "arg" in node and isinstance(node["arg"], str) and node["arg"] in args:
            return args[node["arg"]]
        return {key: _substitute(child, args) for key, child in node.items()}
    if isinstance(node, list):
        return [_substitute(child, args) for child in node]
    return node


def _check_expanded_rule(build: _Build, rule: Mapping[str, Any], section: str, owner: Any, sub: tuple) -> None:
    probe = {k: v for k, v in rule.items() if k not in ("args", "template")}
    checker = Checker()
    RULE.check(probe, (), checker)
    for code, message, where in checker.problems:
        build.error(code, message, section, owner, sub + tuple(where))
    origin = build.origins.get((section, str(owner)))
    for ref_section, ref_id, where in checker.references:
        build.references.append((ref_section, ref_id, origin[0] if origin else None,
                                 (origin[1] if origin else ()) + sub + tuple(where)))


def _expand_rules(build: _Build) -> None:
    rules = build.items("rules")
    for rule_id in list(rules):
        expanded = expand_rule(build, rules[rule_id], "rules", rule_id, ())
        if expanded is None:
            del rules[rule_id]
            continue
        rules[rule_id] = expanded
        if "use" in build.sections["rules"].get(rule_id, {}) or expanded.get("template"):
            _check_expanded_rule(build, expanded, "rules", rule_id, ())
    for product_id, product in build.items("products").items():
        inline = []
        for index, rule in enumerate(product.get("rules") or ()):
            expanded = expand_rule(build, rule, "products", product_id, ("rules", index))
            if expanded is None:
                continue
            if expanded.get("template"):
                _check_expanded_rule(build, expanded, "products", product_id, ("rules", index))
            if str(expanded.get("id")) in rules:
                build.error("DUPLICATE_ID", f"rule id '{expanded.get('id')}' is already used by a global rule",
                            "products", product_id, ("rules", index, "id"))
            inline.append(expanded)
        if "rules" in product:
            product["rules"] = inline


def _merge_product(base: Mapping[str, Any], child: Mapping[str, Any]) -> dict:
    """Inheritance merge rule: mappings merge one level deep (child wins),
    ``fields``/``variants``/``rules`` merge by id (child replaces the whole
    entry), every other list is replaced as a whole."""
    merged = {key: value for key, value in base.items() if key not in ("abstract", "id")}
    for key, value in child.items():
        if key in ("fields", "variants", "rules", "compatibility") and isinstance(value, list):
            by_id = {str(entry.get("id")): entry for entry in merged.get(key) or ()}
            for entry in value:
                by_id[str(entry.get("id"))] = entry
            merged[key] = list(by_id.values())
        elif isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    merged.pop("extends", None)
    return merged


def _expand_products(build: _Build) -> None:
    products = build.items("products")
    resolved: dict[str, dict] = {}

    def resolve(product_id: str, trail: tuple) -> dict | None:
        if product_id in resolved:
            return resolved[product_id]
        product = products.get(product_id)
        if product is None:
            return None
        parent_id = product.get("extends")
        if parent_id is None:
            resolved[product_id] = dict(product)
            return resolved[product_id]
        if parent_id in trail or product_id == parent_id:
            build.error("INHERITANCE_CYCLE", f"product '{product_id}' extends itself through '{parent_id}'",
                        "products", product_id, ("extends",))
            return None
        parent = resolve(str(parent_id), trail + (product_id,))
        if parent is None:
            return None  # an unknown parent is reported by the reference check
        resolved[product_id] = _merge_product(parent, product)
        return resolved[product_id]

    for product_id in list(products):
        merged = resolve(product_id, ())
        if merged is not None:
            products[product_id] = merged


# ── Step 3: references ────────────────────────────────────────────────────────

def _check_references(build: _Build) -> None:
    known_sections = set(SECTIONS)
    for section, item_id, doc, where in build.references:
        if section == "section":
            if item_id not in known_sections:
                build.add(_at(doc, "UNKNOWN_REFERENCE", f"unknown catalog section '{item_id}'", where))
            continue
        if item_id not in build.items(section):
            build.add(_at(doc, "UNKNOWN_REFERENCE",
                          f"'{item_id}' does not exist in section '{section}'", where))


# ── Step 4: semantics ─────────────────────────────────────────────────────────

def _const_number(value: Any) -> Any:
    try:
        return to_decimal(value) if not isinstance(value, (dict, list, str, bool)) and value is not None else None
    except EvalError:
        return None


def _check_domain(build: _Build, domain: Mapping[str, Any], section: str, owner: str, sub: tuple) -> None:
    blocks = [(domain, sub)] + [(exc, sub + ("exceptions", i)) for i, exc in enumerate(domain.get("exceptions") or ())]
    for block, where in blocks:
        for index, interval in enumerate(block.get("intervals") or ()):
            low, high = _const_number(interval.get("min")), _const_number(interval.get("max"))
            if low is not None and high is not None and low > high:
                build.error("INVALID_INTERVAL", f"interval minimum {low} is above its maximum {high}",
                            section, owner, where + ("intervals", index))
            step = interval.get("step")
            if step is not None and to_decimal(step) <= 0:
                build.error("INVALID_INTERVAL", "an interval step must be positive",
                            section, owner, where + ("intervals", index, "step"))
            if step is not None and low is None and interval.get("step_base") is None:
                build.error("INVALID_INTERVAL", "a step needs a constant `min` or a `step_base` to count from",
                            section, owner, where + ("intervals", index, "step"))
        values = block.get("values") or ()
        if len({json.dumps(to_plain(v), default=str) for v in values}) != len(values):
            build.error("DUPLICATE_VALUE", "a discrete value is listed twice", section, owner, where + ("values",))


def _field_ids(build: _Build, fields: Iterable[Mapping[str, Any]], section: str, owner: str, sub: tuple) -> dict[str, Mapping]:
    seen: dict[str, Mapping] = {}
    for index, field in enumerate(fields or ()):
        where = sub + (index,)
        field_id = str(field.get("id"))
        if field_id in seen:
            build.error("DUPLICATE_ID", f"field '{field_id}' is declared twice", section, owner, where + ("id",))
        seen[field_id] = field
        _check_field(build, field, section, owner, where)
    return seen


def _check_field(build: _Build, field: Mapping[str, Any], section: str, owner: str, where: tuple) -> None:
    if "domain" in field:
        _check_domain(build, field["domain"], section, owner, where + ("domain",))
    if field.get("type") == "enum" and "values" in field:
        ids = [str(v["id"]) if isinstance(v, dict) else str(v) for v in field["values"]]
        if len(set(ids)) != len(ids):
            build.error("DUPLICATE_VALUE", "an enum value is listed twice", section, owner, where + ("values",))
    source = field.get("source") or {}
    if "section" in source and source["section"] not in SECTIONS:
        build.error("UNKNOWN_REFERENCE", f"unknown catalog section '{source['section']}'",
                    section, owner, where + ("source", "section"))
    if isinstance(field.get("items"), dict):
        _check_field(build, field["items"], section, owner, where + ("items",))
    if field.get("fields"):
        _field_ids(build, field["fields"], section, owner, where + ("fields",))


def _find_cycle(graph: Mapping[str, set[str]]) -> list[str] | None:
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for nxt in sorted(graph.get(node, ())):
            if nxt not in graph:
                continue
            if state.get(nxt) == 1:
                return stack[stack.index(nxt):] + [nxt]
            if state.get(nxt) is None:
                found = visit(nxt)
                if found:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for node in sorted(graph):
        if state.get(node) is None:
            found = visit(node)
            if found:
                return found
    return None


def topological_order(graph: Mapping[str, set[str]]) -> list[str]:
    """Dependencies first; ties in name order (deterministic)."""
    order: list[str] = []
    done: set[str] = set()

    def visit(node: str) -> None:
        if node in done:
            return
        done.add(node)
        for dep in sorted(graph.get(node, ())):
            if dep in graph:
                visit(dep)
        order.append(node)

    for node in sorted(graph):
        visit(node)
    return order


def _cells_overlap(a: Any, b: Any) -> bool:
    def bounds(cell: Any):
        if isinstance(cell, dict) and ("min" in cell or "max" in cell):
            return cell.get("min"), cell.get("max"), cell.get("min_inclusive", True), cell.get("max_inclusive", True)
        return None
    if a == "*" or b == "*":
        return True
    ra, rb = bounds(a), bounds(b)
    try:
        if ra and rb:
            lo_a, hi_a, lo_ai, hi_ai = ra
            lo_b, hi_b, lo_bi, hi_bi = rb
            if hi_a is not None and lo_b is not None and (hi_a < lo_b or (hi_a == lo_b and not (hi_ai and lo_bi))):
                return False
            if hi_b is not None and lo_a is not None and (hi_b < lo_a or (hi_b == lo_a and not (hi_bi and lo_ai))):
                return False
            return True
        if ra or rb:
            (lo, hi, lo_i, hi_i), other = (ra, b) if ra else (rb, a)
            values = other if isinstance(other, list) else [other]
            return any((lo is None or v > lo or (v == lo and lo_i)) and (hi is None or v < hi or (v == hi and hi_i))
                       for v in values)
        set_a = a if isinstance(a, list) else [a]
        set_b = b if isinstance(b, list) else [b]
        return any(x == y for x in set_a for y in set_b)
    except TypeError:
        return False


def find_overlaps(rows: list[Mapping[str, Any]], keys: list[str]) -> list[tuple[int, int]]:
    """Pairs of rows that can match the same key combination."""
    pairs = []
    for i, first in enumerate(rows):
        for j in range(i + 1, len(rows)):
            second = rows[j]
            if all(_cells_overlap(first.get(k, "*"), second.get(k, "*")) for k in keys):
                pairs.append((i, j))
                if len(pairs) >= 20:
                    return pairs
    return pairs


def _check_tables(build: _Build) -> None:
    for table_id, table in build.items("tables").items():
        rows = table.get("rows") or []
        if len(rows) > MAX_TABLE_ROWS:
            build.error("TABLE_TOO_LARGE", f"table has {len(rows)} rows (limit {MAX_TABLE_ROWS}); "
                        "use ranges instead of one row per value", "tables", table_id, ("rows",))
            continue
        keys = [str(k["id"]) for k in table["keys"]]
        for index, row in enumerate(rows):
            for key in keys:
                if key not in row:
                    build.error("MISSING_KEY", f"table row has no value for key '{key}'", "tables", table_id, ("rows", index))
            for key_spec in table["keys"]:
                cell = row.get(str(key_spec["id"]))
                kind = key_spec["match"]
                fits = (not isinstance(cell, (dict, list)) or cell == "*" or (kind == "range" and isinstance(cell, dict))
                        or (kind == "set" and isinstance(cell, list)))
                if cell is not None and not fits:
                    build.error("INVALID_VALUE",
                                f"key '{key_spec['id']}' is declared `match: {kind}` but the row holds a "
                                f"{'range' if isinstance(cell, dict) else 'list'}", "tables", table_id,
                                ("rows", index, str(key_spec["id"])))
            cell_problem = next((k for k in keys if isinstance(row.get(k), dict)
                                 and not ({"min", "max"} & set(row[k]))), None)
            if cell_problem:
                build.error("INVALID_VALUE", f"range cell '{cell_problem}' needs `min` and/or `max`",
                            "tables", table_id, ("rows", index, cell_problem))
        policy = table.get("on_overlap", "reject")
        for i, j in find_overlaps(rows, keys):
            if policy == "priority":
                pi, pj = rows[i].get("priority"), rows[j].get("priority")
                if pi is not None and pj is not None and pi != pj:
                    continue
                build.error("AMBIGUOUS_TABLE", f"rows {i + 1} and {j + 1} overlap and have no distinct `priority`",
                            "tables", table_id, ("rows", j))
            else:
                build.error("AMBIGUOUS_TABLE",
                            f"rows {i + 1} and {j + 1} can match the same keys; declare `on_overlap: priority` "
                            "with distinct priorities or make the rows disjoint", "tables", table_id, ("rows", j))


def _match_sets_overlap(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    for key in set(a) | set(b):
        if key not in a or key not in b:
            continue
        left = a[key] if isinstance(a[key], list) else [a[key]]
        right = b[key] if isinstance(b[key], list) else [b[key]]
        if not any(x == y for x in left for y in right):
            return False
    return True


def _check_products(build: _Build) -> None:
    for product_id, product in build.items("products").items():
        fields = _field_ids(build, product.get("fields") or (), "products", product_id, ("fields",))
        computed = {fid: {ref.split(".", 1)[1].split(".")[0].split("[")[0]
                          for ref in collect_refs(f.get("expr")) if ref.startswith("input.")}
                    for fid, f in fields.items() if f.get("type") == "computed"}
        cycle = _find_cycle(computed)
        if cycle:
            build.error("COMPUTATION_CYCLE", f"computed fields depend on each other: {' → '.join(cycle)}",
                        "products", product_id, ("fields",))
        variants = product.get("variants") or []
        seen_variants: set[str] = set()
        for index, variant in enumerate(variants):
            variant_id = str(variant.get("id"))
            if variant_id in seen_variants:
                build.error("DUPLICATE_ID", f"variant '{variant_id}' is declared twice", "products", product_id,
                            ("variants", index, "id"))
            seen_variants.add(variant_id)
            for key in list(variant.get("match") or {}) + list(variant.get("fixed") or {}) + list(variant.get("defaults") or {}):
                if key not in fields:
                    build.error("UNKNOWN_REFERENCE", f"variant '{variant_id}' refers to the undeclared field '{key}'",
                                "products", product_id, ("variants", index))
        by_priority = product.get("variant_selection", "unique") == "priority"
        for i, first in enumerate(variants):
            for j in range(i + 1, len(variants)):
                second = variants[j]
                if not _match_sets_overlap(first.get("match") or {}, second.get("match") or {}):
                    continue
                pi, pj = first.get("priority"), second.get("priority")
                if by_priority and pi is not None and pj is not None and pi != pj:
                    continue
                build.error(
                    "AMBIGUOUS_VARIANTS",
                    f"variants '{first.get('id')}' and '{second.get('id')}' can match the same selection; "
                    "make them disjoint or set `variant_selection: priority` with distinct priorities",
                    "products", product_id, ("variants", j))
        for index, row in enumerate(product.get("compatibility") or ()):
            if ("allow" in row) == ("deny" in row):
                build.error("AMBIGUOUS_DEFINITION", "a compatibility row has exactly one of `allow` and `deny`",
                            "products", product_id, ("compatibility", index))
            for key in list(row.get("allow") or {}) + list(row.get("deny") or {}):
                if key not in fields:
                    build.error("UNKNOWN_REFERENCE", f"compatibility row refers to the undeclared field '{key}'",
                                "products", product_id, ("compatibility", index))
        options = product.get("options") or {}
        clash = set(options.get("excluded") or ()) & (set(options.get("included") or ()) | set(options.get("optional") or ()))
        if clash:
            build.error("CONTRADICTION", f"options both offered and excluded: {', '.join(sorted(map(str, clash)))}",
                        "products", product_id, ("options",))
        seen_rules: set[str] = set()
        for index, rule in enumerate(product.get("rules") or ()):
            rule_id = str(rule.get("id"))
            if rule_id in seen_rules:
                build.error("DUPLICATE_ID", f"rule '{rule_id}' is declared twice", "products", product_id,
                            ("rules", index, "id"))
            seen_rules.add(rule_id)
    for type_id, spec in build.items("types").items():
        _field_ids(build, spec.get("fields") or (), "types", type_id, ("fields",))


def _check_options(build: _Build) -> None:
    options = build.items("options")
    for option_id, option in options.items():
        both = set(map(str, option.get("requires") or ())) & set(map(str, option.get("excludes") or ()))
        if both:
            build.error("CONTRADICTION", f"option both requires and excludes: {', '.join(sorted(both))}",
                        "options", option_id)
        if option_id in map(str, option.get("requires") or ()) or option_id in map(str, option.get("excludes") or ()):
            build.error("CONTRADICTION", "an option cannot require or exclude itself", "options", option_id)
    graph = {oid: set(map(str, o.get("requires") or ())) for oid, o in options.items()}
    for option_id, option in options.items():
        closure: set[str] = set()
        todo = list(graph.get(option_id, ()))
        while todo:
            nxt = todo.pop()
            if nxt not in closure:
                closure.add(nxt)
                todo.extend(graph.get(nxt, ()))
        clash = closure & set(map(str, option.get("excludes") or ()))
        if clash:
            build.error("CONTRADICTION",
                        f"option requires (directly or indirectly) what it excludes: {', '.join(sorted(clash))}",
                        "options", option_id)


def _check_misc(build: _Build) -> None:
    for unit_id, unit in build.items("units").items():
        if "factor" in unit and to_decimal(unit["factor"]) <= 0:
            build.error("INVALID_VALUE", "a unit factor must be positive", "units", unit_id, ("factor",))
    for format_id, spec in build.items("formats").items():
        problem = check_pattern(str(spec["pattern"])) if "pattern" in spec else None
        if problem:
            build.error("INVALID_PATTERN", problem, "formats", format_id, ("pattern",))
    for parameter_id, parameter in build.items("parameters").items():
        has_value, candidates = "value" in parameter, parameter.get("candidates") or []
        if has_value == bool(candidates):
            build.error("AMBIGUOUS_DEFINITION", "a parameter has either `value` or `candidates`",
                        "parameters", parameter_id)
            continue
        if candidates:
            ids = [str(c["id"]) for c in candidates]
            if len(set(ids)) != len(ids):
                build.error("DUPLICATE_ID", "candidate ids must be unique", "parameters", parameter_id, ("candidates",))
            resolution = parameter.get("resolution")
            if resolution and str(resolution["choose"]) not in ids:
                build.error("UNKNOWN_REFERENCE", f"resolution chooses the unknown candidate '{resolution['choose']}'",
                            "parameters", parameter_id, ("resolution",))
            if not resolution and len(candidates) > 1:
                build.warn("UNRESOLVED_CONFLICT",
                           f"{len(candidates)} contradicting candidates and no resolution — every check using "
                           "this parameter stays unresolved", "parameters", parameter_id)
        status = (parameter.get("provenance") or {}).get("status")
        if status in ("disputed", "open"):
            build.warn("UNRESOLVED_BASIS", f"parameter is marked '{status}' — dependent checks stay unresolved",
                       "parameters", parameter_id)
    definitions = build.items("definitions")
    graph = {did: {str(arg) for arg in collect_ops(d.get("expr"), "def")} for did, d in definitions.items()}
    cycle = _find_cycle(graph)
    if cycle:
        build.error("DEFINITION_CYCLE", f"definitions depend on each other: {' → '.join(cycle)}",
                    "definitions", cycle[0])
    for window_id, window in build.items("windows").items():
        start, end = window.get("from"), window.get("until")
        if start is not None and end is not None and not isinstance(start, dict) and not isinstance(end, dict):
            if compare(parse_instant(start), parse_instant(end)) > 0:
                build.error("INVALID_WINDOW", "`from` is after `until`", "windows", window_id)
    for dimension_id, dimension in build.items("dimensions").items():
        ids = [str(v["id"]) for v in dimension["values"]]
        if len(set(ids)) != len(ids):
            build.error("DUPLICATE_VALUE", "a dimension value is listed twice", "dimensions", dimension_id, ("values",))
    for rule_id, rule in build.items("rules").items():
        status = (rule.get("provenance") or {}).get("status")
        if status in ("disputed", "open"):
            build.warn("UNRESOLVED_BASIS", f"rule basis is marked '{status}' — the check stays unresolved",
                       "rules", rule_id)
    types = build.items("types")
    for object_id, obj in build.items("objects").items():
        spec = types.get(str(obj.get("type")))
        if spec is None:
            continue
        declared = {str(f["id"]): f for f in spec.get("fields") or ()}
        data = obj.get("data") or {}
        for key in ("id", "type", "label"):
            if key in declared:
                build.error("RESERVED_KEY", f"an object type cannot declare the field '{key}'; "
                            "it is the object's own key", "types", str(obj["type"]))
        for key in data:
            if key not in declared:
                build.error("UNDECLARED_FIELD", f"'{key}' is not a field of type '{obj['type']}'",
                            "objects", object_id, ("data", key))
        for field_id, field in declared.items():
            if field.get("required") is True and field_id not in data:
                build.error("MISSING_KEY", f"required field '{field_id}' of type '{obj['type']}' is missing",
                            "objects", object_id, ("data",))


def _check_derivations(build: _Build) -> list[str]:
    derivations = build.items("derivations")
    producers: dict[str, list[str]] = {}
    for derivation_id, derivation in derivations.items():
        for name in derivation.get("set") or {}:
            producers.setdefault(str(name), []).append(derivation_id)
    graph: dict[str, set[str]] = {}
    for derivation_id, derivation in derivations.items():
        nodes = [derivation.get("when"), (derivation.get("applies_to") or {}).get("when"),
                 list((derivation.get("set") or {}).values()),
                 [[i.get("quantity"), i.get("share_key"), list((i.get("attrs") or {}).values())]
                  for i in derivation.get("items") or ()]]
        reads = {ref.split(".")[1].split("[")[0] for ref in collect_refs(nodes)
                 if ref.startswith("derived.") and "." in ref}
        graph[derivation_id] = {p for name in reads for p in producers.get(name, ()) if p != derivation_id}
        own = set(map(str, derivation.get("set") or {}))
        if reads & own:
            build.error("DERIVATION_CYCLE", f"derivation reads its own output: {', '.join(sorted(reads & own))}",
                        "derivations", derivation_id)
    cycle = _find_cycle(graph)
    if cycle:
        build.error("DERIVATION_CYCLE", f"derivations depend on each other: {' → '.join(cycle)}",
                    "derivations", cycle[0])
        return []
    return topological_order(graph)


def _check_prices(build: _Build) -> None:
    for list_id, price_list in build.items("price_lists").items():
        seen: set[str] = set()
        for index, entry in enumerate(price_list.get("items") or ()):
            where = ("items", index)
            entry_id = str(entry.get("id"))
            if entry_id in seen:
                build.error("DUPLICATE_ID", f"price item '{entry_id}' is declared twice", "price_lists", list_id, where)
            seen.add(entry_id)
            model = entry.get("model")
            if model in ("graduated", "volume"):
                tiers = entry.get("tiers") or []
                if not tiers:
                    build.error("MISSING_KEY", f"model '{model}' needs `tiers`", "price_lists", list_id, where)
                last = None
                for position, tier in enumerate(tiers):
                    limit = tier.get("up_to")
                    if limit is None and position != len(tiers) - 1:
                        build.error("INVALID_TIERS", "only the last tier may be open (`up_to: null`)",
                                    "price_lists", list_id, where + ("tiers", position))
                    if limit is not None and last is not None and limit <= last:
                        build.error("INVALID_TIERS", "tier limits must increase", "price_lists", list_id,
                                    where + ("tiers", position))
                    last = limit if limit is not None else last
            elif model == "flat" and "amount" not in entry:
                build.error("MISSING_KEY", "model 'flat' needs `amount`", "price_lists", list_id, where)
            elif model == "per_unit" and "unit_price" not in entry:
                build.error("MISSING_KEY", "model 'per_unit' needs `unit_price`", "price_lists", list_id, where)
            if model != "flat" and "quantity" not in entry:
                build.error("MISSING_KEY", f"model '{model}' needs `quantity`", "price_lists", list_id, where)
            if entry.get("charge") in ("recurring", "usage") and "period" not in entry:
                build.error("MISSING_KEY", "recurring and usage charges need a `period`", "price_lists", list_id, where)
        orders: set[int] = set()
        for index, adjustment in enumerate(price_list.get("adjustments") or ()):
            where = ("adjustments", index)
            if ("percent" in adjustment) == ("amount" in adjustment):
                build.error("AMBIGUOUS_DEFINITION", "an adjustment has either `percent` or `amount`",
                            "price_lists", list_id, where)
            if adjustment["order"] in orders:
                build.error("AMBIGUOUS_ORDER", "two adjustments share the same `order`; the sequence must be explicit",
                            "price_lists", list_id, where + ("order",))
            orders.add(adjustment["order"])
            if adjustment["base"] == "items":
                for name in adjustment.get("items") or ():
                    if str(name) not in seen:
                        build.error("UNKNOWN_REFERENCE", f"unknown price item '{name}'", "price_lists", list_id, where)


def _check_workflows(build: _Build) -> None:
    for workflow_id, workflow in build.items("workflows").items():
        states = [str(s["id"]) for s in workflow["states"]]
        if len(set(states)) != len(states):
            build.error("DUPLICATE_ID", "a workflow state is declared twice", "workflows", workflow_id, ("states",))
        if str(workflow["initial"]) not in states:
            build.error("UNKNOWN_REFERENCE", f"initial state '{workflow['initial']}' is not declared",
                        "workflows", workflow_id, ("initial",))
        for index, state in enumerate(workflow["states"]):
            target = (state.get("expires") or {}).get("to")
            if target is not None and str(target) not in states:
                build.error("UNKNOWN_REFERENCE", f"expiry target '{target}' is not a state",
                            "workflows", workflow_id, ("states", index, "expires"))
        seen: set[str] = set()
        reachable = {str(workflow["initial"])}
        edges: list[tuple[str, str]] = []
        for index, transition in enumerate(workflow.get("transitions") or ()):
            where = ("transitions", index)
            if str(transition["id"]) in seen:
                build.error("DUPLICATE_ID", f"transition '{transition['id']}' is declared twice",
                            "workflows", workflow_id, where)
            seen.add(str(transition["id"]))
            for name in list(transition["from"]) + [transition["to"]]:
                if str(name) not in states:
                    build.error("UNKNOWN_REFERENCE", f"'{name}' is not a state of this workflow",
                                "workflows", workflow_id, where)
            edges.extend((str(src), str(transition["to"])) for src in transition["from"])
            for position, action in enumerate(transition.get("actions") or ()):
                if action["type"] == "export" and "export" not in action:
                    build.error("MISSING_KEY", "an export action needs `export`", "workflows", workflow_id,
                                where + ("actions", position))
                if action["type"] == "emit_event" and "name" not in action:
                    build.error("MISSING_KEY", "an emit_event action needs `name`", "workflows", workflow_id,
                                where + ("actions", position))
        edges.extend((str(s["id"]), str(s["expires"]["to"])) for s in workflow["states"] if s.get("expires"))
        changed = True
        while changed:
            changed = False
            for src, dst in edges:
                if src in reachable and dst not in reachable:
                    reachable.add(dst)
                    changed = True
        for state in states:
            if state not in reachable:
                build.warn("UNREACHABLE_STATE", f"state '{state}' cannot be reached from the initial state",
                           "workflows", workflow_id)


def _check_forms_exports(build: _Build) -> None:
    products = build.items("products")
    for form_id, form in build.items("forms").items():
        targets = [products[str(p)] for p in (form.get("applies_to") or {}).get("products") or () if str(p) in products]
        seen: set[str] = set()
        for s_index, step in enumerate(form["steps"]):
            for g_index, group in enumerate(step["groups"]):
                for f_index, entry in enumerate(group["fields"]):
                    name = str(entry["field"] if isinstance(entry, dict) else entry)
                    where = ("steps", s_index, "groups", g_index, "fields", f_index)
                    if name in seen:
                        build.error("DUPLICATE_ID", f"field '{name}' appears twice in the form", "forms", form_id, where)
                    seen.add(name)
                    for product in targets:
                        declared = {str(f["id"]) for f in product.get("fields") or ()} | {"options"}
                        if name.split(".")[0] not in declared:
                            build.error("UNKNOWN_REFERENCE",
                                        f"field '{name}' is not declared by product '{product.get('id')}'",
                                        "forms", form_id, where)
    for export_id, export in build.items("exports").items():
        if export["format"] == "csv" and not export.get("columns"):
            build.error("MISSING_KEY", "a csv export needs `columns`", "exports", export_id)
        if export["format"] != "csv" and not (export.get("columns") or "document" in export):
            build.error("MISSING_KEY", "a json/yaml export needs `document` or `columns`", "exports", export_id)
        if "document" in export:
            checker = Checker()
            _check_document(export["document"], ("document",), checker)
            for code, message, where in checker.problems:
                build.error(code, message, "exports", export_id, tuple(where))
            origin = build.origins.get(("exports", export_id))
            for ref_section, ref_id, where in checker.references:
                build.references.append((ref_section, ref_id, origin[0] if origin else None,
                                         (origin[1] if origin else ()) + tuple(where)))


def _check_document(node: Any, path: tuple, checker: Checker) -> None:
    """An export document: nested mappings/lists whose leaves are expressions."""
    if isinstance(node, dict) and not (len(node) == 1 and _is_operator(next(iter(node)))):
        for key, child in node.items():
            _check_document(child, path + (key,), checker)
    elif isinstance(node, list):
        for index, child in enumerate(node):
            _check_document(child, path + (index,), checker)
    else:
        checker.expression(node, path, ("row", "row_index"))


def _is_operator(key: Any) -> bool:
    from .expr import OPS
    return key in OPS or key == "expr"


def is_document_leaf(node: Any) -> bool:
    return not isinstance(node, (dict, list, tuple)) or (
        isinstance(node, Mapping) and len(node) == 1 and _is_operator(next(iter(node))))


# ── Entry point ───────────────────────────────────────────────────────────────

def load_catalog(directory: str | Path, *, run_tests: bool | None = None) -> Catalog:
    """Load and validate a catalog directory. Raises :class:`CatalogError`.

    ``run_tests`` forces (``True``) or suppresses (``False``) the catalog's own
    YAML tests as an activation gate; ``None`` follows ``activation.run_tests``
    of the manifest.
    """
    root = Path(directory)
    build = _Build(root)
    if not root.is_dir():
        raise CatalogError([Diagnostic("DIRECTORY_MISSING", "catalog directory does not exist")])
    manifest_path = find_manifest(root)
    manifest_doc: Document | None = None
    if manifest_path is None:
        raise CatalogError([Diagnostic(
            "MANIFEST_MISSING",
            "no catalog.yml found — a catalog needs a manifest that registers its files "
            "(see docs/catalog/migration.md for catalogs written before schema 3)")])
    loaded = _read_manifest(build, manifest_path)
    if loaded is None or build.failed:
        raise CatalogError(build.diagnostics)
    manifest, manifest_doc = loaded
    _load_builtin(build)
    files = _read_files(build, manifest, manifest_doc)
    if build.failed:
        # Structure first: the later passes rely on well-formed items.
        raise CatalogError(build.diagnostics)
    raw = {name: [thaw(item) for item_id, item in items.items() if not item_id.startswith(RESERVED_PREFIXES)]
           for name, items in build.sections.items()}
    _expand_products(build)
    _expand_rules(build)
    if build.failed:
        raise CatalogError(build.diagnostics)
    _check_misc(build)
    _check_tables(build)
    _check_options(build)
    _check_products(build)
    order = _check_derivations(build)
    _check_prices(build)
    _check_workflows(build)
    _check_forms_exports(build)
    _check_references(build)
    if build.failed:
        raise CatalogError(build.diagnostics)
    sections = {name: items for name, items in build.sections.items()}
    sections["_derivation_order"] = {"order": {"id": "order", "ids": order}}
    for name in list(sections):
        sections[name] = {key: _prepare(value) for key, value in sections[name].items()}
    catalog = Catalog(manifest=manifest, sections=sections, diagnostics=build.diagnostics,
                      directory=str(root), files=files, raw=raw)
    wants_tests = run_tests if run_tests is not None else bool((manifest.get("activation") or {}).get("run_tests"))
    if wants_tests and catalog.section("tests"):
        from .testing import run_catalog_tests  # late import: the runner needs the engine

        report = run_catalog_tests(catalog)
        if not report["ok"]:
            failures = [Diagnostic("CATALOG_TEST_FAILED", f"test '{r['id']}': {'; '.join(r['failures'])}",
                                   path=f"tests.{r['id']}") for r in report["results"] if not r["ok"]]
            raise CatalogError(list(build.diagnostics) + failures)
    return catalog


def _prepare(value: Any) -> Any:
    """Parse infix short forms once, so evaluation only ever sees operator nodes."""
    if isinstance(value, dict):
        if len(value) == 1 and "expr" in value and isinstance(value["expr"], str):
            try:
                return expand_infix(value)
            except EvalError:
                return value
        return {key: (child if key in ("literal", "data", "input", "existing", "context", "expect", "patch", "rows")
                      else _prepare(child)) for key, child in value.items()}
    if isinstance(value, list):
        return [_prepare(child) for child in value]
    return value
