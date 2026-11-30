"""Rule execution: one mechanism for every check the engine reports.

A check has three independent properties:

* **outcome** — ``passed``, ``failed``, ``needs_input``, ``requires_approval``,
  ``not_applicable`` or ``unresolved``;
* **severity** — ``error``, ``warning`` or ``info``;
* **effect** on the operation — ``block``, ``warn`` or ``none``.

Technical evaluation errors are *not* outcomes; they are collected separately.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Any, Iterable, Mapping

from .diagnostics import EvalError
from .expr import Budget, Evaluator, Services, collect_refs, render_message
from .loader import Catalog
from .timecalc import add_duration, compare, parse_instant
from .values import Gap, is_gap, to_plain

KIND_DEFAULTS = {
    "limit": {"outcome": "failed", "severity": "error", "effect": "block"},
    "recommendation": {"outcome": "failed", "severity": "warning", "effect": "warn"},
    "exception": {"outcome": "requires_approval", "severity": "warning", "effect": "block"},
}
# Outcomes that stop an operation regardless of the declared effect: a check
# that could not be decided is never "good enough".
ALWAYS_BLOCKING = ("needs_input", "requires_approval", "unresolved")


def text_of(value: Any, locale: str | None = None) -> str:
    """A display text that may be a plain string or a locale mapping."""
    if isinstance(value, Mapping):
        if locale and locale in value:
            return str(value[locale])
        return str(value.get("en") or next(iter(value.values()), ""))
    return "" if value is None else str(value)


def fingerprint(*parts: Any) -> str:
    """Stable hash of plain data — used for revisions and approval scopes."""
    canonical = json.dumps(to_plain(list(parts)), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def gap_outcome(gap: Gap) -> str:
    """Which outcome an undecidable assertion gets.

    * only "not applicable" operands → ``not_applicable``;
    * anything unknown, contradictory or missing on the catalog/system side →
      ``unresolved``;
    * otherwise (a user input is missing or explicitly empty) → ``needs_input``.
    """
    kinds = gap.kinds
    if kinds == {"not_applicable"}:
        return "not_applicable"
    if kinds & {"unknown", "ambiguous"}:
        return "unresolved"
    for kind, path, _note in gap.parts:
        if kind in ("missing", "empty") and path and not path.startswith("input"):
            return "unresolved"
    return "needs_input"


class EngineServices(Services):
    """Catalog and trusted-context facts for expressions."""

    def __init__(self, catalog: Catalog, context: Mapping[str, Any]) -> None:
        self.catalog = catalog
        self.units = catalog.units
        self.calendars = catalog.calendars
        self.events = context.get("events") or {}
        self.context = context
        date = context.get("evaluation_date")
        self.evaluation_date = parse_instant(date) if date is not None else None

    def parameter(self, name: str) -> Any:
        parameter = self.catalog.get("parameters", name)
        if parameter is None:
            raise EvalError("UNKNOWN_PARAMETER", f"unknown parameter '{name}'")
        path = f"catalog.parameters.{name}"
        status = (parameter.get("provenance") or {}).get("status")
        if status in ("disputed", "open"):
            return Gap("unknown", path, f"parameter '{name}' is marked '{status}'")
        if "value" in parameter:
            return self._with_unit(parameter, parameter["value"])
        candidates = parameter.get("candidates") or ()
        resolution = parameter.get("resolution")
        if resolution:
            chosen = next(c for c in candidates if str(c["id"]) == str(resolution["choose"]))
            return self._with_unit(parameter, chosen["value"])
        if len(candidates) == 1:
            return self._with_unit(parameter, candidates[0]["value"])
        return Gap("ambiguous", path, f"parameter '{name}' has {len(candidates)} contradicting candidates")

    def _with_unit(self, parameter: Mapping[str, Any], value: Any) -> Any:
        if parameter.get("unit") and value is not None:
            return self.units.parse(value, str(parameter["unit"]))
        return value

    def definition(self, name: str) -> Any:
        definition = self.catalog.get("definitions", name)
        if definition is None:
            raise EvalError("UNKNOWN_DEFINITION", f"unknown definition '{name}'")
        return definition["expr"]

    def lookup(self, section: str, item_id: str) -> Any:
        if section not in self.catalog.sections:
            return None
        item = self.catalog.get(section, item_id)
        if item is not None and section == "objects":
            return {**(item.get("data") or {}), "id": item["id"], "type": item["type"], "label": item.get("label")}
        return item

    def format(self, name: str) -> Mapping[str, Any]:
        spec = self.catalog.get("formats", name)
        if spec is None:
            raise EvalError("UNKNOWN_FORMAT", f"unknown format '{name}'")
        return spec

    def window(self, name: str) -> Mapping[str, Any]:
        spec = self.catalog.get("windows", name)
        if spec is None:
            raise EvalError("UNKNOWN_WINDOW", f"unknown window '{name}'")
        return spec

    def table(self, name: str) -> Mapping[str, Any]:
        spec = self.catalog.get("tables", name)
        if spec is None:
            raise EvalError("UNKNOWN_TABLE", f"unknown table '{name}'")
        return spec

    def members(self, group: str, role: str | None) -> Any:
        groups = self.context.get("groups") or {}
        if group not in groups:
            return Gap("missing", f"context.groups.{group}", f"group '{group}' is not known to the system")
        members = list((groups[group] or {}).get("members") or ())
        if role is not None:
            members = [m for m in members if m.get("role") == role]
        return members


def resolve_on_fail(*levels: Mapping[str, Any] | None) -> dict:
    """Effective outcome/severity/effect: later levels override earlier ones."""
    result = dict(KIND_DEFAULTS["limit"])
    for level in levels:
        if not level:
            continue
        if level.get("kind"):
            result.update(KIND_DEFAULTS[level["kind"]])
        result.update({k: v for k, v in (level.get("on_fail") or {}).items()})
    if result["outcome"] == "unresolved":
        result["effect"] = "block"
    return result


class RuleRunner:
    """Runs rules against one set of root namespaces."""

    def __init__(self, catalog: Catalog, roots: Mapping[str, Any], context: Mapping[str, Any],
                 budget: Budget | None = None, locale: str | None = None) -> None:
        self.catalog = catalog
        self.context = context
        self.services = EngineServices(catalog, context)
        limits = catalog.limits
        self.budget = budget or Budget(
            int(limits.get("max_steps", 400_000)), float(limits.get("max_seconds", 3.0)))
        self.evaluator = Evaluator(roots, self.services, self.budget)
        self.locale = locale
        self.errors: list[dict] = []

    # -- helpers ----------------------------------------------------------------

    def eval(self, node: Any, loc: Mapping[str, Any] | None = None) -> Any:
        return self.evaluator.eval(node, loc or {})

    def condition(self, node: Any, loc: Mapping[str, Any]) -> bool | Gap:
        """A boolean condition; ``True`` when no node is given."""
        if node is None:
            return True
        return self.evaluator.truth(self.eval(node, loc))

    def error(self, source: str, exc: EvalError, path: str = "") -> None:
        self.errors.append({"source": source, "code": exc.code, "message": exc.message, "path": path})

    def message(self, template: Any, loc: Mapping[str, Any], fallback: str = "") -> str:
        text = text_of(template, self.locale) or fallback
        return render_message(text, self.evaluator, loc) if text else ""

    def result(self, check_id: str, source: str, outcome: str, *, severity: str = "error",
               effect: str = "block", code: str = "", message: str = "", paths: Iterable[str] = (),
               scope: str = "server", **extra: Any) -> dict:
        if outcome in ("passed", "not_applicable"):
            severity, effect = "info", "none"
        elif outcome in ALWAYS_BLOCKING:
            effect = "block"
            if outcome == "needs_input":
                severity = "info"
        return {"id": check_id, "source": source, "outcome": outcome, "severity": severity,
                "effect": effect, "code": code, "message": message, "paths": sorted(set(paths)),
                "scope": scope, **extra}

    def from_gap(self, check_id: str, source: str, gap: Gap, *, code: str, paths: Iterable[str],
                 scope: str = "server", what: str = "") -> dict:
        outcome = gap_outcome(gap)
        missing = [{"path": path, "reason": kind, **({"note": note} if note else {})}
                   for kind, path, note in sorted(gap.parts)]
        notes = gap.notes()
        if outcome == "needs_input":
            need = ", ".join(p for p in gap.paths("missing", "empty")) or "further input"
            message = f"{what or 'This check'} needs: {need}."
            code = code or "INPUT_REQUIRED"
        elif outcome == "not_applicable":
            message = f"{what or 'This check'} does not apply."
        else:
            message = f"{what or 'This check'} cannot be decided: {'; '.join(notes) or 'a required basis is missing'}."
            code = "UNRESOLVED_BASIS" if not code or code == "INPUT_REQUIRED" else code
        return self.result(check_id, source, outcome, code=code, message=message,
                           paths=set(paths) | set(gap.paths("missing", "empty")), scope=scope, missing=missing)

    # -- applicability ------------------------------------------------------------

    def applies(self, applies_to: Mapping[str, Any] | None, product_id: str | None,
                variant_id: str | None, operation_id: str | None) -> bool | Gap:
        """The uniform filter. ``False`` = does not concern this request at all."""
        applies_to = applies_to or {}
        if "products" in applies_to and (product_id is None or product_id not in map(str, applies_to["products"])):
            return False
        if "variants" in applies_to and (variant_id is None or variant_id not in map(str, applies_to["variants"])):
            return False
        if "operations" in applies_to and (operation_id is None or operation_id not in map(str, applies_to["operations"])):
            return False
        return self.condition(applies_to.get("when"), {})

    # -- rules --------------------------------------------------------------------

    def run_rule(self, rule: Mapping[str, Any], *, product_id: str | None = None,
                 variant_id: str | None = None, operation_id: str | None = None,
                 source: str = "rule", base_loc: Mapping[str, Any] | None = None) -> list[dict]:
        rule_id = str(rule["id"])
        scope = str(rule.get("scope", "server"))
        paths = list(rule.get("paths") or ())
        title = text_of(rule.get("title") or rule.get("label"), self.locale) or f"Rule '{rule_id}'"
        if rule.get("enabled") is False:
            return []
        loc: dict[str, Any] = dict(base_loc or {})
        if "args" in rule:
            loc["args"] = rule["args"]
        try:
            applies_to = rule.get("applies_to") or {}
            static = self.applies({k: v for k, v in applies_to.items() if k != "when"},
                                  product_id, variant_id, operation_id)
            if static is False:
                return []
            status = (rule.get("provenance") or {}).get("status")
            if status in ("disputed", "open"):
                return [self.result(rule_id, source, "unresolved", code="UNRESOLVED_BASIS",
                                    message=f"{title}: the basis of this rule is marked '{status}'.",
                                    paths=paths, scope=scope)]
            looped = "for_each" in rule   # then `when` is judged per element
            lets = set(map(str, rule.get("let") or ()))
            uses_let = bool(lets) and any(ref.split(".")[0].split("[")[0] in lets for ref in collect_refs(rule.get("when")))
            if uses_let and not looped:
                self._bind_lets(rule, loc)   # the condition reads intermediate values
            for condition in (applies_to.get("when"), None if looped else rule.get("when")):
                verdict = self.condition(condition, loc)
                if is_gap(verdict):
                    return [self.from_gap(rule_id, source, verdict, code="APPLICABILITY_UNDETERMINED",
                                          paths=paths, scope=scope, what=title)]
                if not verdict:
                    return [self.result(rule_id, source, "not_applicable", code=str(rule.get("code", "")),
                                        message="", paths=paths, scope=scope)]
            if "for_each" not in rule:
                return [self._run_body(rule, rule_id, source, loc, paths, scope, title)]
            items, origin = self.evaluator.collection(rule["for_each"]["over"], loc)
            if is_gap(items):
                return [self.from_gap(rule_id, source, items, code="INPUT_REQUIRED", paths=paths,
                                      scope=scope, what=title)]
            name = str(rule["for_each"].get("as") or "item")
            results = []
            for index, entry in enumerate(items):
                inner = self.evaluator.bind(loc, name, entry, index, origin)
                item_paths = paths + ([f"{origin}[{index}]"] if origin else [])
                if uses_let:
                    self._bind_lets(rule, inner)
                verdict = self.condition(rule.get("when"), inner)
                if is_gap(verdict):
                    results.append({**self.from_gap(f"{rule_id}[{index}]", source, verdict, paths=item_paths,
                                                    code="APPLICABILITY_UNDETERMINED", scope=scope, what=title),
                                    "rule_id": rule_id, "index": index})
                    continue
                if not verdict:
                    continue
                results.append(self._run_body(rule, f"{rule_id}[{index}]", source, inner, item_paths, scope, title,
                                              rule_id=rule_id, index=index))
            if not results:
                results.append(self.result(rule_id, source, "not_applicable", paths=paths, scope=scope))
            return results
        except EvalError as exc:
            self.error(f"{source}:{rule_id}", exc)
            return []

    def _bind_lets(self, rule: Mapping[str, Any], loc: dict[str, Any]) -> None:
        for name, node in (rule.get("let") or {}).items():
            if name not in loc:
                loc[name] = self.eval(node, loc)

    def _run_body(self, rule: Mapping[str, Any], check_id: str, source: str, loc: dict[str, Any],
                  paths: list[str], scope: str, title: str, **extra: Any) -> dict:
        self._bind_lets(rule, loc)
        steps = rule.get("steps") or [{"assert": rule.get("assert")}]
        details = {name: to_plain(loc.get(name)) for name in rule.get("expose") or ()}
        if details:
            extra["details"] = details
        for step in steps:
            step_paths = paths + list(step.get("paths") or ())
            code = str(step.get("code") or rule.get("code") or "")
            applies = self.condition(step.get("when"), loc)
            if is_gap(applies):
                return {**self.from_gap(check_id, source, applies, code=code, paths=step_paths, scope=scope,
                                        what=title), **extra}
            if not applies:
                continue
            verdict = self.evaluator.truth(self.eval(step.get("assert"), loc))
            if is_gap(verdict):
                return {**self.from_gap(check_id, source, verdict, code=code, paths=step_paths, scope=scope,
                                        what=title), **extra}
            if verdict:
                continue
            on_fail = resolve_on_fail(rule, step)
            message = self.message(step.get("message") or rule.get("message"), loc, f"{title} is not satisfied.")
            result = self.result(check_id, source, on_fail["outcome"], severity=on_fail["severity"],
                                 effect=on_fail["effect"], code=code or "RULE_FAILED", message=message,
                                 paths=step_paths, scope=scope, **extra)
            if on_fail["outcome"] == "requires_approval":
                if not on_fail.get("approval"):
                    raise EvalError("APPROVAL_TYPE_MISSING", f"'{check_id}' needs an approval type")
                result["approval"] = {"type": str(on_fail["approval"]), "subject": extra.get("rule_id", check_id)}
            suggestions = []
            for suggestion in rule.get("suggest") or ():
                value = self.eval(suggestion["value"], loc)
                if not is_gap(value):
                    suggestions.append({"path": suggestion["set"], "value": to_plain(value),
                                        "message": self.message(suggestion.get("message"), loc)})
            if suggestions:
                result["suggestions"] = suggestions
            return result
        return self.result(check_id, source, "passed", code=str(rule.get("code", "")), paths=paths,
                           scope=scope, **extra)


# ── Approvals ─────────────────────────────────────────────────────────────────

def approval_fingerprint(approval_type: Mapping[str, Any], subject: str, values: Mapping[str, Any],
                         paths: Iterable[str]) -> str:
    """Hash of what an approval covers: its type, subject and the covered field values.

    The covered fields are the type's ``scope.fields``; without them, the
    paths of the check; without those, the whole configuration.
    """
    fields = list((approval_type.get("scope") or {}).get("fields") or ())
    if not fields:
        fields = [p[len("input."):] for p in paths if p.startswith("input.")]
    if not fields:
        return fingerprint(str(approval_type["id"]), subject, values)
    covered = {}
    for field in sorted(set(fields)):
        value: Any = values
        for part in field.replace("[", ".").replace("]", "").split("."):
            if isinstance(value, Mapping):
                value = value.get(part, {"$state": "missing"})
            elif isinstance(value, (list, tuple)) and part.isdigit() and int(part) < len(value):
                value = value[int(part)]
            else:
                value = {"$state": "missing"}
                break
        covered[field] = value
    return fingerprint(str(approval_type["id"]), subject, covered)


def approval_expiry(approval_type: Mapping[str, Any], decided_at: Any, calendars: Mapping[str, Any]) -> Any:
    validity = approval_type.get("validity")
    if not validity or decided_at is None:
        return None
    calendar = calendars.get(validity["calendar"]) if validity.get("calendar") else None
    return add_duration(parse_instant(decided_at), validity["amount"], validity["unit"], calendar)


def match_approval(catalog: Catalog, need: Mapping[str, Any], approvals: Iterable[Mapping[str, Any]],
                   at: dt.date | dt.datetime | None) -> dict:
    """Status of the approval a check needs: granted / expired / stale / rejected / none."""
    best = {"status": "none"}
    rank = {"none": 0, "rejected": 1, "stale": 2, "expired": 3, "granted": 4}
    for record in approvals or ():
        if str(record.get("type")) != need["type"] or str(record.get("subject")) != need["subject"]:
            continue
        if record.get("decision") == "rejected":
            status = "rejected"
        elif record.get("decision") != "granted":
            continue
        elif record.get("fingerprint") != need["fingerprint"]:
            status = "stale"
        else:
            expires = record.get("valid_until")
            if expires is not None and at is None:
                status = "expired"
            elif expires is not None and compare(parse_instant(at), parse_instant(expires)) >= 0:
                status = "expired"
            else:
                status = "granted"
        if rank[status] > rank[best["status"]]:
            best = {"status": status, "approval_id": record.get("id"), "decided_by": record.get("decided_by"),
                    "valid_until": to_plain(record.get("valid_until"))}
    return best
