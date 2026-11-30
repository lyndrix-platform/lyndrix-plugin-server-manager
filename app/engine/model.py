"""Typed configuration values: parsing, defaults, domains and field checks.

Input values are validated against the fields a product declares. Undeclared
keys are findings, never silently stored. The four "no value" states are kept
apart: a key that is absent is *missing*, ``null`` is *explicitly empty*, and
``{"$state": "unknown"}`` / ``{"$state": "not_applicable"}`` say so.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any, Iterable, Mapping

from .diagnostics import EvalError
from .expr import text_matches_format
from .loader import Catalog, thaw
from .rules import RuleRunner, resolve_on_fail, text_of
from .spec import ID_PATTERN
from .timecalc import DURATION_UNITS, parse_instant
from .values import INPUT_STATES, STATE_KEY, Gap, Quantity, is_gap, to_decimal, to_plain

import re

_ID = re.compile(ID_PATTERN)
MAX_LIST_ITEMS = 2000


class Invalid(Exception):
    """A value does not fit its declared type."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def field_values(catalog: Catalog, field: Mapping[str, Any]) -> list[dict] | None:
    """Declared choices of an enum field as ``[{id, label, …}]``."""
    if field.get("dimension"):
        dimension = catalog.get("dimensions", field["dimension"]) or {}
        return [dict(v) for v in dimension.get("values") or ()]
    if "values" in field:
        return [dict(v) if isinstance(v, Mapping) else {"id": v} for v in field["values"]]
    return None


def object_fields(catalog: Catalog, field: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if field.get("fields"):
        return list(field["fields"])
    spec = catalog.get("types", field.get("object")) or {}
    return list(spec.get("fields") or ())


def parse_scalar(catalog: Catalog, field: Mapping[str, Any], raw: Any) -> Any:
    """Convert one raw value to its typed form. Raises :class:`Invalid`."""
    kind = field["type"]
    try:
        if kind in ("string", "identifier"):
            if not isinstance(raw, str):
                raise Invalid("FIELD_TYPE", "expected text")
            if kind == "identifier" and not field.get("format") and not _ID.match(raw):
                raise Invalid("FIELD_FORMAT", "is not a valid identifier")
            if field.get("format") and not text_matches_format(raw, catalog.get("formats", field["format"])):
                raise Invalid("FIELD_FORMAT", f"does not match the format '{field['format']}'")
            if "min_length" in field and len(raw) < field["min_length"]:
                raise Invalid("FIELD_FORMAT", f"is shorter than {field['min_length']} characters")
            if len(raw) > field.get("max_length", 4000):
                raise Invalid("FIELD_FORMAT", f"is longer than {field.get('max_length', 4000)} characters")
            return raw
        if kind == "boolean":
            if not isinstance(raw, bool):
                raise Invalid("FIELD_TYPE", "expected true or false")
            return raw
        if kind == "integer":
            if isinstance(raw, bool) or isinstance(raw, str):
                raise Invalid("FIELD_TYPE", "expected a whole number")
            number = to_decimal(raw)
            if number != number.to_integral_value():
                raise Invalid("FIELD_TYPE", "expected a whole number")
            return int(number)
        if kind == "decimal":
            if isinstance(raw, bool):
                raise Invalid("FIELD_TYPE", "expected a number")
            return to_decimal(raw)
        if kind == "quantity":
            if isinstance(raw, bool):
                raise Invalid("FIELD_TYPE", "expected a quantity")
            quantity = catalog.units.parse(raw, field["unit"])
            if catalog.units.dimension(quantity.unit) != catalog.units.dimension(field["unit"]):
                raise Invalid("UNIT_MISMATCH", f"unit '{quantity.unit}' is not compatible with '{field['unit']}'")
            return quantity
        if kind in ("date", "datetime"):
            instant = parse_instant(raw)
            if kind == "date" and isinstance(instant, dt.datetime):
                return instant.date()
            return instant
        if kind == "duration":
            if not isinstance(raw, Mapping) or set(raw) - {"amount", "unit", "calendar"} or "amount" not in raw:
                raise Invalid("FIELD_TYPE", "expected {amount, unit}")
            if raw.get("unit") not in DURATION_UNITS:
                raise Invalid("FIELD_TYPE", f"unknown duration unit '{raw.get('unit')}'")
            return {**raw, "amount": to_decimal(raw["amount"])}
        if kind == "enum":
            choices = field_values(catalog, field) or []
            if isinstance(raw, (Mapping, list)) or not any(c["id"] == raw and type(c["id"]) is type(raw) for c in choices):
                raise Invalid("NOT_A_CHOICE", f"'{raw}' is not one of the declared values")
            return raw
        if kind == "ref":
            if isinstance(raw, (Mapping, list, bool)):
                raise Invalid("FIELD_TYPE", "expected an id")
            return raw
    except EvalError as exc:
        raise Invalid("FIELD_TYPE" if exc.code == "TYPE_MISMATCH" else exc.code, exc.message) from exc
    raise Invalid("FIELD_TYPE", f"unsupported field type '{kind}'")


class Normalizer:
    """Turns raw input into typed values and collects structural findings."""

    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog
        self.findings: list[dict] = []
        self.defaulted: list[str] = []   # paths that received their declared default

    def finding(self, path: str, code: str, message: str, outcome: str = "failed") -> None:
        self.findings.append({
            "id": f"field:{path[len('input.'):] if path.startswith('input.') else path}:{code.lower()}",
            "source": "field", "outcome": outcome,
            "severity": "info" if outcome == "needs_input" else "error", "effect": "block",
            "code": code, "message": message, "paths": [path], "scope": "resource" if "[" in path else "server",
        })

    def mapping(self, fields: Iterable[Mapping[str, Any]], raw: Any, base: str, reserved: Iterable[str] = ()) -> dict:
        """Normalise one object: every declared field, nothing undeclared."""
        result: dict[str, Any] = {}
        declared = {str(f["id"]): f for f in fields}
        if not isinstance(raw, Mapping):
            self.finding(base, "FIELD_TYPE", f"'{base}': expected a mapping of fields")
            raw = {}
        for key in raw:
            if key not in declared and key not in reserved:
                self.finding(f"{base}.{key}", "UNDECLARED_FIELD",
                             f"'{key}' is not a declared field and was not accepted.")
        for field_id, field in declared.items():
            path = f"{base}.{field_id}"
            if field["type"] == "computed":
                # A computed value is never taken from the input: whatever a
                # client sends back (usually the engine's own earlier result)
                # is replaced by the fresh computation.
                continue
            if field_id not in raw:
                if "default" in field:
                    result[field_id] = self.value(field, thaw(field["default"]), path)
                    self.defaulted.append(path)
                else:
                    result[field_id] = Gap("missing", path)
                continue
            result[field_id] = self.value(field, raw[field_id], path)
        return result

    def value(self, field: Mapping[str, Any], raw: Any, path: str) -> Any:
        if raw is None:
            return None
        if isinstance(raw, Mapping) and set(raw) == {STATE_KEY}:
            if raw[STATE_KEY] in INPUT_STATES:
                return Gap(raw[STATE_KEY], path)
            if raw[STATE_KEY] == "missing":
                return Gap("missing", path)
            self.finding(path, "FIELD_TYPE", f"unknown state '{raw[STATE_KEY]}'")
            return Gap("unknown", path, "invalid value")
        kind = field["type"]
        if kind == "object":
            return self.mapping(object_fields(self.catalog, field), raw, path)
        if kind in ("list", "set"):
            if not isinstance(raw, (list, tuple)):
                self.finding(path, "FIELD_TYPE", f"'{path}': expected a list")
                return Gap("unknown", path, "invalid value")
            if len(raw) > min(int(field.get("max_items", MAX_LIST_ITEMS)), MAX_LIST_ITEMS):
                self.finding(path, "TOO_MANY_ITEMS",
                             f"{len(raw)} entries; at most {min(int(field.get('max_items', MAX_LIST_ITEMS)), MAX_LIST_ITEMS)} are allowed.")
                if len(raw) > MAX_LIST_ITEMS:
                    return Gap("unknown", path, "invalid value")
            items = [self.value(field["items"], entry, f"{path}[{index}]") for index, entry in enumerate(raw)]
            plain = [repr(to_plain(i)) for i in items]
            if kind == "set" and len(set(plain)) != len(plain):
                self.finding(path, "DUPLICATE_ENTRY", f"'{path}' contains the same entry more than once.")
            key = field.get("unique_by")
            if key:
                keys = [repr(to_plain(i.get(key))) for i in items if isinstance(i, Mapping) and not is_gap(i.get(key))]
                if len(set(keys)) != len(keys):
                    self.finding(path, "DUPLICATE_ENTRY", f"'{key}' must be unique within '{path}'.")
            return items
        try:
            return parse_scalar(self.catalog, field, raw)
        except Invalid as exc:
            self.finding(path, exc.code, f"'{path[len('input.'):] if path.startswith('input.') else path}': {exc.message}.")
            return Gap("unknown", path, "invalid value")


def number_of(runner: RuleRunner, value: Any, unit: str | None) -> Decimal | None:
    """Plain magnitude of a domain operand in the field's canonical unit."""
    if value is None or is_gap(value):
        return None
    if isinstance(value, Quantity):
        return runner.services.units.convert(value, unit or value.unit).value
    if unit and isinstance(value, str):
        return runner.services.units.convert(runner.services.units.parse(value, unit), unit).value
    return to_decimal(value)


def resolve_intervals(runner: RuleRunner, block: Mapping[str, Any], unit: str | None,
                      loc: Mapping[str, Any]) -> tuple[list[dict], Gap | None]:
    """Evaluate interval bounds (they may be expressions). Returns plain intervals."""
    intervals, gaps = [], []
    for interval in block.get("intervals") or ():
        low = runner.eval(interval.get("min"), loc) if "min" in interval else None
        high = runner.eval(interval.get("max"), loc) if "max" in interval else None
        # A missing key is an open end. A bound that was written (an
        # expression) and evaluates to null is unavailable, not open.
        if low is None and interval.get("min") is not None:
            low = Gap("empty", "", "the lower bound of the allowed range is not defined")
        if high is None and interval.get("max") is not None:
            high = Gap("empty", "", "the upper bound of the allowed range is not defined")
        gaps.extend(g for g in (low, high) if is_gap(g))
        if is_gap(low) or is_gap(high):
            continue
        intervals.append({
            "min": number_of(runner, low, unit), "max": number_of(runner, high, unit),
            "min_inclusive": interval.get("min_inclusive", True),
            "max_inclusive": interval.get("max_inclusive", True),
            "step": to_decimal(interval["step"]) if "step" in interval else None,
            "step_base": to_decimal(interval["step_base"]) if "step_base" in interval else None,
        })
    return intervals, (Gap.merge(gaps) if gaps else None)


def in_intervals(number: Decimal, intervals: Iterable[Mapping[str, Any]]) -> bool:
    for interval in intervals:
        low, high = interval["min"], interval["max"]
        if low is not None and (number < low or (number == low and not interval["min_inclusive"])):
            continue
        if high is not None and (number > high or (number == high and not interval["max_inclusive"])):
            continue
        step = interval["step"]
        if step is not None:
            base = interval["step_base"] if interval["step_base"] is not None else (low or Decimal(0))
            if (number - base) % step != 0:
                continue
        return True
    return False


def in_values(runner: RuleRunner, value: Any, values: Iterable[Any], unit: str | None) -> bool:
    if isinstance(value, Quantity) or (unit and is_number_like(value)):
        number = number_of(runner, value, unit)
        return any(number_of(runner, candidate, unit) == number for candidate in values)
    return any(runner.evaluator.equal(candidate, value) for candidate in values)


def is_number_like(value: Any) -> bool:
    return isinstance(value, (int, Decimal, float)) and not isinstance(value, bool)


def check_domain(runner: RuleRunner, field: Mapping[str, Any], value: Any, path: str,
                 loc: Mapping[str, Any]) -> dict | None:
    """Judge a value against its domain: discrete values, intervals, exceptions.

    Returns a check result, or ``None`` when the field has no domain.
    """
    domain = field.get("domain")
    if not domain:
        return None
    check_id = f"field:{path[len('input.'):]}:domain"
    unit = field.get("unit")
    name = text_of(field.get("label"), runner.locale) or str(field.get("id", path))
    numeric = isinstance(value, Quantity) or is_number_like(value)
    intervals, gap = resolve_intervals(runner, domain, unit, loc)
    allowed = in_values(runner, value, domain.get("values") or (), unit)
    if not allowed and numeric and intervals:
        allowed = in_intervals(number_of(runner, value, unit), intervals)
    if allowed:
        return runner.result(check_id, "field", "passed", code="DOMAIN", paths=[path])
    for exception in domain.get("exceptions") or ():
        applies = runner.condition(exception.get("when"), loc)
        if is_gap(applies):
            gap = Gap.merge([g for g in (gap, applies) if g is not None])
            continue
        if not applies:
            continue
        extra, extra_gap = resolve_intervals(runner, exception, unit, loc)
        if extra_gap is not None:
            gap = Gap.merge([g for g in (gap, extra_gap) if g is not None])
        hit = in_values(runner, value, exception.get("values") or (), unit) or (
            numeric and bool(extra) and in_intervals(number_of(runner, value, unit), extra))
        if not hit:
            continue
        message = runner.message(exception.get("message"), loc,
                                 f"{name}: {to_text(value)} is only possible as an approved exception.")
        if exception.get("approval"):
            result = runner.result(check_id, "field", "requires_approval", severity="warning",
                                   code="DOMAIN_EXCEPTION", message=message, paths=[path],
                                   exception=str(exception["id"]))
            result["approval"] = {"type": str(exception["approval"]), "subject": f"{check_id}:{exception['id']}"}
            return result
        return runner.result(check_id, "field", "passed", code="DOMAIN_EXCEPTION", paths=[path],
                             exception=str(exception["id"]))
    if gap is not None:
        return runner.from_gap(check_id, "field", gap, code="DOMAIN", paths=[path], what=f"The allowed range of {name}")
    return runner.result(check_id, "field", "failed", code="OUTSIDE_DOMAIN",
                         message=f"{name}: {to_text(value)} is not an allowed value.", paths=[path],
                         details={"domain": describe_domain(domain, intervals)})


def to_text(value: Any) -> str:
    from .expr import display
    return display(value)


def describe_domain(domain: Mapping[str, Any], intervals: Iterable[Mapping[str, Any]]) -> dict:
    """A compact, never-expanded description of a domain for clients."""
    return {
        "values": to_plain(list(domain.get("values") or ())),
        "intervals": [{k: to_plain(v) for k, v in interval.items() if v is not None} for interval in intervals],
        "exceptions": [str(e["id"]) for e in domain.get("exceptions") or ()],
    }


def field_state(runner: RuleRunner, field: Mapping[str, Any], key: str, loc: Mapping[str, Any],
                default: bool) -> bool | Gap:
    """Evaluate ``required`` / ``visible`` / ``editable`` (constant or expression)."""
    spec = field.get(key, default)
    if isinstance(spec, bool):
        return spec
    return runner.condition(spec, loc)


def run_field_checks(runner: RuleRunner, fields: Iterable[Mapping[str, Any]], values: Mapping[str, Any],
                     base: str, loc: Mapping[str, Any], out: list[dict], states: dict[str, dict]) -> None:
    """Second pass over typed values: required, visibility, domains, field checks."""
    for field in fields:
        field_id = str(field["id"])
        path = f"{base}.{field_id}"
        short = path[len("input."):]
        name = text_of(field.get("label"), runner.locale) or field_id
        value = values.get(field_id, Gap("missing", path))
        inner = {**loc, "value": value}
        try:
            visible = field_state(runner, field, "visible", inner, True)
            editable = field_state(runner, field, "editable", inner, True)
            required = field_state(runner, field, "required", inner, False)
            states[short] = {"visible": _flag(visible, True), "editable": _flag(editable, True),
                             "required": _flag(required, False)}
            present = not (is_gap(value) and "missing" in value.kinds)
            if visible is False and present and field["type"] != "computed":
                policy = field.get("when_hidden", "keep")
                if policy == "reject":
                    out.append(runner.result(f"field:{short}:hidden", "field", "failed", code="FIELD_NOT_AVAILABLE",
                                             message=f"{name} cannot be set in this configuration.", paths=[path]))
                elif policy == "clear":
                    states[short]["cleared"] = True
            if is_gap(required):
                out.append(runner.from_gap(f"field:{short}:required", "field", required, code="REQUIRED",
                                           paths=[path], what=f"Whether {name} is required"))
            elif required and field["type"] != "computed":
                empty = value is None or (isinstance(value, (str, list, tuple)) and len(value) == 0)
                if (is_gap(value) and value.kinds <= {"missing", "empty"}) or empty:
                    out.append(runner.result(f"field:{short}:required", "field", "needs_input", code="REQUIRED",
                                             message=f"{name} is required.", paths=[path],
                                             missing=[{"path": path, "reason": "empty" if empty else "missing"}]))
                    continue
                if is_gap(value) and "unknown" in value.kinds and not value.notes():
                    out.append(runner.result(f"field:{short}:required", "field", "unresolved", code="VALUE_UNKNOWN",
                                             message=f"{name} is declared unknown; the configuration cannot be decided.",
                                             paths=[path]))
                    continue
            if is_gap(value) or value is None:
                continue
            if field["type"] == "ref":
                problem = check_reference(runner, field, value, path, values, inner)
                if problem:
                    out.append(problem)
                    continue
            verdict = check_domain(runner, field, value, path, inner)
            if verdict is not None:
                out.append(verdict)
            for index, check in enumerate(field.get("checks") or ()):
                rule = {"id": f"field:{short}:{check.get('id', index)}", "scope": "resource" if "[" in path else "server",
                        "paths": [path], "title": name, **{k: v for k, v in check.items() if k != "id"}}
                out.extend(runner.run_rule(rule, source="field", base_loc=inner))
            if field["type"] == "object" and isinstance(value, Mapping):
                run_field_checks(runner, object_fields(runner.catalog, field), value, path,
                                 {**loc, "item": value}, out, states)
            elif field["type"] in ("list", "set") and isinstance(value, list):
                item_field = field["items"]
                for index, entry in enumerate(value):
                    item_path = f"{path}[{index}]"
                    if item_field["type"] == "object" and isinstance(entry, Mapping):
                        run_field_checks(runner, object_fields(runner.catalog, item_field), entry, item_path,
                                         {**loc, "item": entry, "item_index": index}, out, states)
                    elif not is_gap(entry) and entry is not None:
                        probe = {**item_field, "id": f"{field_id}[{index}]"}
                        run_field_checks(runner, [probe], {probe["id"]: entry}, base,
                                         {**loc, "item": entry, "item_index": index}, out, states)
                if "min_items" in field and len(value) < field["min_items"]:
                    out.append(runner.result(f"field:{short}:min_items", "field", "needs_input", code="TOO_FEW_ITEMS",
                                             message=f"{name} needs at least {field['min_items']} entries.",
                                             paths=[path], missing=[{"path": path, "reason": "missing"}]))
        except EvalError as exc:
            runner.error(f"field:{short}", exc, path)


def _flag(value: Any, fallback: bool) -> bool:
    return fallback if is_gap(value) else bool(value)


def reference_candidates(runner: RuleRunner, field: Mapping[str, Any], siblings: Mapping[str, Any],
                         loc: Mapping[str, Any]) -> list[dict]:
    """Selectable targets of a ref field: ``[{id, label, …}]``."""
    source = field["source"]
    if "path" in source:
        key = str(source.get("key", "id"))
        entries = runner.evaluator.ref(f"input.{source['path']}", loc)
        if is_gap(entries) or not isinstance(entries, list):
            return []
        out = []
        for entry in entries:
            if not isinstance(entry, Mapping) or key not in entry or is_gap(entry[key]) or entry[key] is None:
                continue
            label = entry.get("label")
            out.append({"id": entry[key],
                        "label": str(entry[key] if label is None or is_gap(label) or label == "" else label)})
        return out
    out = []
    for item_id, item in runner.catalog.section(str(source["section"])).items():
        if source.get("type") and str(item.get("type")) != str(source["type"]):
            continue
        candidate = runner.services.lookup(str(source["section"]), item_id)
        verdict = runner.condition(source.get("where"), {**loc, "candidate": candidate})
        if is_gap(verdict) or verdict:
            entry = {"id": item["id"], "label": text_of(item.get("label"), runner.locale) or str(item["id"]),
                     "description": text_of(item.get("description"), runner.locale),
                     "undetermined": is_gap(verdict)}
            for key in ("icon", "color", "group"):
                if item.get(key) is not None:
                    entry[key] = item[key]
            if item.get("group_label") is not None:
                entry["group_label"] = text_of(item["group_label"], runner.locale)
            if isinstance(item.get("data"), Mapping):      # typed objects: their data for card subtitles
                entry["data"] = to_plain(item["data"])
            elif isinstance(item.get("attrs"), Mapping):
                entry["data"] = to_plain(item["attrs"])
            out.append(entry)
    return out


def check_reference(runner: RuleRunner, field: Mapping[str, Any], value: Any, path: str,
                    siblings: Mapping[str, Any], loc: Mapping[str, Any]) -> dict | None:
    """A reference must point to something that exists and is selectable here."""
    candidates = reference_candidates(runner, field, siblings, loc)
    hit = next((c for c in candidates if runner.evaluator.equal(c["id"], value)), None)
    short = path[len("input."):]
    if hit is None:
        return runner.result(f"field:{short}:reference", "field", "failed", code="INVALID_REFERENCE",
                             message=f"'{value}' is not a valid reference for {field.get('id', short)}.",
                             paths=[path])
    if hit.get("undetermined"):
        return runner.result(f"field:{short}:reference", "field", "needs_input", code="REFERENCE_UNDETERMINED",
                             message=f"Whether '{value}' can be selected depends on missing input.", paths=[path],
                             missing=[{"path": path, "reason": "missing"}])
    return None
