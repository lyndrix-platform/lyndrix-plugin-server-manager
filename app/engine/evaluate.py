"""The evaluation service — the one engine behind UI, API, import and tests.

``Engine.evaluate`` takes a request::

    {"product": ..., "operation": ..., "values": {...},      # user input
     "existing": {...} | None,                               # stored configuration
     "confirmations": [...],                                 # acknowledged derivations
     "context": {...}}                                       # trusted system facts

and returns one result document: catalog identity, configuration revision,
checks, missing inputs, approvals, derived values and order items, price and
the orderability verdict. User input and trusted context are separate on
purpose: approvals, event dates, group members and the evaluation date can
only come from ``context``.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Iterable, Mapping

from .diagnostics import EvalError
from .export import filter_classified, render_export
from .expr import collect_refs, render_message
from .loader import Catalog, thaw, topological_order
from .model import (
    Invalid, Normalizer, describe_domain, field_values, object_fields, parse_scalar,
    reference_candidates, resolve_intervals, run_field_checks,
)
from .pricing import calculate_price
from .rules import (
    RuleRunner, approval_fingerprint, fingerprint, match_approval, text_of,
)
from .timecalc import compare, parse_instant, resolve_bound, window_contains
from .values import Gap, is_gap, to_plain

OPTIONS_FIELD = "options"
DEFAULT_MAX_CHOICES = 200
DEFAULT_WIDGETS = {
    "string": "text", "identifier": "text", "boolean": "toggle", "integer": "number",
    "decimal": "number", "quantity": "quantity", "date": "date", "datetime": "date",
    "enum": "select", "ref": "select", "computed": "readonly", "object": "group",
    "list": "repeater", "set": "checkboxes", "duration": "text",
}


def _concerns(paths: Iterable[str], field: str) -> bool:
    prefix = f"input.{field}"
    return any(p == prefix or p.startswith(prefix + ".") or p.startswith(prefix + "[") for p in paths)


def _instant_text(value: Any) -> str:
    """A date without a pointless midnight; a time of day only when there is one."""
    if isinstance(value, dt.datetime):
        if (value.hour, value.minute, value.second) == (0, 0, 0):
            return value.date().isoformat()
        return value.replace(microsecond=0).isoformat(sep=" ")
    return str(to_plain(value))


def describe_closed_window(window: Mapping[str, Any], purpose: str, at: Any, events: Mapping[str, Any] | None,
                           calendars: Mapping[str, Any]) -> tuple[str, dict]:
    """Message and period for an instant outside ``window``.

    The message names the period so that the reader sees *when* the product is
    available, not only that it is not available now.
    """
    start = resolve_bound(window.get("from"), events, calendars)
    end = resolve_bound(window.get("until"), events, calendars)
    known_start = start if start is not None and not is_gap(start) else None
    known_end = end if end is not None and not is_gap(end) else None
    name = f"'{window['id']}'"
    if window.get("label"):
        name = f"{name} ({text_of(window['label'])})"
    end_note = "end inclusive" if window.get("until_inclusive", False) else "end exclusive"
    before = False
    if known_start is not None:
        order = compare(at, known_start)
        before = order < 0 or (order == 0 and not window.get("from_inclusive", True))
    if before:
        detail = f"it opens on {_instant_text(known_start)}"
        if known_end is not None:
            detail += f" and runs until {_instant_text(known_end)} ({end_note})"
    elif known_end is not None:
        detail = f"it ended on {_instant_text(known_end)} ({end_note})"
        if known_start is not None:
            detail = f"it ran from {_instant_text(known_start)} until {_instant_text(known_end)} ({end_note})"
    else:
        detail = "its period cannot be determined"
    message = f"Not available for '{purpose}' on {_instant_text(at)}: window {name} — {detail}."
    period = {"id": str(window["id"]),
              "from": to_plain(known_start) if known_start is not None else None,
              "until": to_plain(known_end) if known_end is not None else None,
              "until_inclusive": bool(window.get("until_inclusive", False))}
    return message, period


class _Run:
    """State of one evaluation."""

    def __init__(self, engine: "Engine", request: Mapping[str, Any], focus: str | None = None) -> None:
        self.engine = engine
        self.catalog = engine.catalog
        self.request = request
        self.focus = focus
        self.context: dict[str, Any] = dict(request.get("context") or {})
        self.checks: list[dict] = []
        self.states: dict[str, dict] = {}
        self.defaults_applied: list[str] = []
        self.product: Mapping[str, Any] | None = None
        self.variant: Mapping[str, Any] | None = None
        self.operation: Mapping[str, Any] | None = None
        self.values: dict[str, Any] = {}
        self.existing: dict[str, Any] | None = None
        self.derived: dict[str, Any] = {}
        self.items: list[dict] = []
        self.changes: list[dict] = []
        self.confirmations: list[dict] = []
        self.options: dict[str, list] = {"selected": [], "effective": [], "added": [], "removed": []}
        self.runner: RuleRunner | None = None

    # -- small helpers ----------------------------------------------------------

    def add(self, check_id: str, source: str, outcome: str, **kwargs: Any) -> None:
        assert self.runner is not None
        self.checks.append(self.runner.result(check_id, source, outcome, **kwargs))

    def field_map(self) -> dict[str, Mapping[str, Any]]:
        return {str(f["id"]): f for f in (self.product or {}).get("fields") or ()}

    # -- stages -----------------------------------------------------------------

    def resolve_product(self) -> bool:
        catalog, request = self.catalog, self.request
        self.runner = RuleRunner(catalog, {}, self.context, locale=self.engine.locale)
        product_id = request.get("product")
        if product_id is None or product_id == "":
            self.add("product", "product", "needs_input", code="PRODUCT_REQUIRED",
                     message="A product must be selected.", paths=["product"],
                     missing=[{"path": "product", "reason": "missing"}])
            return False
        product = catalog.get("products", product_id)
        if product is None:
            self.add("product", "product", "failed", code="UNKNOWN_PRODUCT",
                     message=f"The product '{product_id}' does not exist in this catalog.", paths=["product"])
            return False
        if product.get("abstract"):
            self.add("product", "product", "failed", code="PRODUCT_NOT_ORDERABLE",
                     message=f"'{product_id}' is a base definition and cannot be configured.", paths=["product"])
            return False
        self.product = product
        self.add("product", "product", "passed", code="PRODUCT", paths=["product"])
        return True

    def resolve_operation(self) -> None:
        operation_id = self.request.get("operation")
        operations = self.catalog.section("operations")
        allowed = [str(o) for o in (self.product or {}).get("operations") or ()]
        if operation_id is None:
            if operations:
                self.add("operation", "operation", "needs_input", code="OPERATION_REQUIRED",
                         message="An operation must be selected.", paths=["operation"],
                         missing=[{"path": "operation", "reason": "missing"}])
            return
        operation = operations.get(str(operation_id))
        if operation is None:
            self.add("operation", "operation", "failed", code="UNKNOWN_OPERATION",
                     message=f"The operation '{operation_id}' does not exist in this catalog.", paths=["operation"])
            return
        if allowed and str(operation_id) not in allowed:
            self.add("operation", "operation", "failed", code="OPERATION_NOT_OFFERED",
                     message=f"The operation '{operation_id}' is not offered for this product.", paths=["operation"])
            return
        self.operation = operation
        self.context["operation"] = str(operation_id)
        state = str(self.context.get("lifecycle_state") or "none")
        if "from_states" in operation and state not in map(str, operation["from_states"]):
            self.add("operation", "operation", "failed", code="OPERATION_NOT_ALLOWED_IN_STATE",
                     message=f"'{operation_id}' is not possible in the state '{state}'.", paths=["operation"])
            return
        if operation.get("requires_existing") and self.request.get("existing") is None:
            self.add("operation", "operation", "unresolved", code="EXISTING_CONFIGURATION_MISSING",
                     message=f"'{operation_id}' needs an existing configuration to compare with.", paths=["operation"])
            return
        self.add("operation", "operation", "passed", code="OPERATION", paths=["operation"])

    def normalize(self) -> None:
        assert self.product is not None
        fields = list(self.product.get("fields") or ())
        reserved = [OPTIONS_FIELD] if self.product.get("options") else []
        normalizer = Normalizer(self.catalog)
        raw = self.request.get("values") or {}
        self.values = normalizer.mapping(fields, raw, "input", reserved)
        self.checks.extend(normalizer.findings)
        selected = raw.get(OPTIONS_FIELD) if isinstance(raw, Mapping) and reserved else None
        if selected is not None and not (isinstance(selected, list) and all(isinstance(o, (str, int)) for o in selected)):
            self.add("options:type", "option", "failed", code="FIELD_TYPE", message="'options' must be a list of option ids.",
                     paths=[f"input.{OPTIONS_FIELD}"])
            selected = []
        self.options["selected"] = [str(o) for o in selected or ()]
        existing = self.request.get("existing")
        if existing is not None:
            silent = Normalizer(self.catalog)
            self.existing = silent.mapping(fields, existing, "existing", reserved)
            self.existing[OPTIONS_FIELD] = [str(o) for o in (existing.get(OPTIONS_FIELD) or ())] \
                if isinstance(existing, Mapping) else []
        self.defaults_applied = [p[len("input."):] for p in normalizer.defaulted]

    def _absent(self, field_id: str) -> bool:
        value = self.values.get(field_id)
        return is_gap(value) and value.kinds == {"missing"}

    def _apply_default(self, field: Mapping[str, Any], raw: Any, origin: str) -> None:
        field_id = str(field["id"])
        normalizer = Normalizer(self.catalog)
        value = normalizer.value(field, thaw(raw), f"input.{field_id}")
        if normalizer.findings:
            assert self.runner is not None
            self.runner.errors.append({"source": f"field:{field_id}", "code": "INVALID_DEFAULT",
                                       "message": f"The {origin} of '{field_id}' is not a valid value.", "path": field_id})
            return
        self.values[field_id] = value
        if field_id not in self.defaults_applied:
            self.defaults_applied.append(field_id)

    def build_runner(self) -> None:
        roots: dict[str, Any] = {
            "input": self.values, "derived": self.derived, "context": self.context,
            "product": self.product, "variant": {},
            "catalog": self.catalog.describe(),
        }
        if self.existing is not None:
            roots["existing"] = self.existing
        errors = self.runner.errors if self.runner else []
        self.runner = RuleRunner(self.catalog, roots, self.context, locale=self.engine.locale)
        self.runner.errors.extend(errors)
        self.roots = roots

    def resolve_variant(self) -> None:
        assert self.product is not None and self.runner is not None
        variants = list(self.product.get("variants") or ())
        if not variants:
            return
        definite, possible, undetermined = [], [], set()
        for variant in variants:
            verdict: bool | None = True
            for key, wanted in (variant.get("match") or {}).items():
                value = self.values.get(key, Gap("missing", f"input.{key}"))
                if is_gap(value) or value is None:
                    verdict = None if verdict is not False else False
                    undetermined.add(f"input.{key}")
                    continue
                choices = wanted if isinstance(wanted, (list, tuple)) else [wanted]
                if not any(self.runner.evaluator.equal(choice, value) for choice in choices):
                    verdict = False
            if verdict is True:
                definite.append(variant)
            elif verdict is None:
                possible.append(variant)
        keys = sorted({f"input.{k}" for v in variants for k in (v.get("match") or {})})
        if len(definite) > 1:
            ranked = sorted(definite, key=lambda v: v.get("priority", 0), reverse=True)
            if self.product.get("variant_selection") == "priority" and ranked[0].get("priority", 0) != ranked[1].get("priority", 0):
                definite = [ranked[0]]
            else:
                self.add("variant", "variant", "unresolved", code="AMBIGUOUS_VARIANT", paths=keys,
                         message="Several variants match and no selection rule decides: "
                                 + ", ".join(str(v["id"]) for v in definite))
                return
        if len(definite) == 1 and not possible:
            self.variant = definite[0]
            self.roots["variant"] = self.variant
            self.add("variant", "variant", "passed", code="VARIANT", paths=keys,
                     details={"variant": str(self.variant["id"])})
            # A variant is more specific than the field: its defaults and fixed
            # values replace a generic field default (never something the user entered).
            for key, raw in (self.variant.get("defaults") or {}).items():
                if self._absent(key) or key in self.defaults_applied:
                    self._apply_default(self.field_map()[key], raw, "variant default")
            for key, raw in (self.variant.get("fixed") or {}).items():
                field = self.field_map()[key]
                if self._absent(key) or key in self.defaults_applied:
                    self._apply_default(field, raw, "bundle value")
                    continue
                try:
                    wanted = parse_scalar(self.catalog, field, thaw(raw))
                except Invalid:
                    continue
                value = self.values.get(key)
                if is_gap(value) or not self.runner.evaluator.equal(value, wanted):
                    self.add(f"variant:{self.variant['id']}:fixed:{key}", "variant", "failed", code="BUNDLE_FIXED_VALUE",
                             message=f"'{key}' is fixed to {to_plain(wanted)} in the bundle '{self.variant['id']}'.",
                             paths=[f"input.{key}"])
            return
        if definite or possible:
            missing = sorted(undetermined)
            self.add("variant", "variant", "needs_input", code="VARIANT_UNDETERMINED", paths=keys,
                     message=f"The variant depends on: {', '.join(p[len('input.'):] for p in missing)}.",
                     missing=[{"path": p, "reason": "missing"} for p in missing])
            return
        self.add("variant", "variant", "failed", code="NO_MATCHING_VARIANT", paths=keys,
                 message="No orderable variant exists for this selection.")

    def compute_fields(self) -> None:
        assert self.product is not None and self.runner is not None
        fields = self.field_map()
        for field in fields.values():
            if "default_expr" in field and self._absent(str(field["id"])):
                try:
                    value = self.runner.eval(field["default_expr"])
                except EvalError as exc:
                    self.runner.error(f"field:{field['id']}", exc, f"input.{field['id']}")
                    continue
                if not is_gap(value):
                    self._apply_default(field, to_plain(value), "default")
        computed = {fid: f for fid, f in fields.items() if f["type"] == "computed"}
        graph = {fid: {ref.split(".")[1].split("[")[0] for ref in collect_refs(f["expr"])
                       if ref.startswith("input.") and "." in ref} & set(computed) for fid, f in computed.items()}
        for field_id in topological_order(graph):
            try:
                self.values[field_id] = self.runner.eval(computed[field_id]["expr"])
            except EvalError as exc:
                self.runner.error(f"field:{field_id}", exc, f"input.{field_id}")
                self.values[field_id] = Gap("unknown", f"input.{field_id}", "the computed value failed")

    def check_fields(self) -> None:
        assert self.product is not None and self.runner is not None
        run_field_checks(self.runner, self.product.get("fields") or (), self.values, "input", {}, self.checks,
                         self.states)
        for path, state in self.states.items():
            if state.get("cleared") and "." not in path and "[" not in path:
                self.changes.append({"kind": "cleared", "path": f"input.{path}",
                                     "message": f"'{path}' is not available here and was cleared."})
                self.values[path] = Gap("not_applicable", f"input.{path}")

    def check_compatibility(self) -> None:
        assert self.product is not None and self.runner is not None
        rows = list(self.product.get("compatibility") or ())
        if not rows:
            return

        def matches(spec: Mapping[str, Any]) -> bool | None:
            verdict: bool | None = True
            for key, allowed in spec.items():
                value = self.values.get(key, Gap("missing", f"input.{key}"))
                if is_gap(value) or value is None:
                    verdict = None if verdict is not False else False
                elif not any(self.runner.evaluator.equal(a, value) for a in allowed):
                    verdict = False
            return verdict

        allow_rows = [r for r in rows if "allow" in r]
        keys = sorted({f"input.{k}" for r in rows for k in (r.get("allow") or r.get("deny") or {})})
        for row in rows:
            if "deny" in row and matches(row["deny"]) is True:
                self.add(f"compatibility:{row['id']}", "compatibility", "failed", code="INCOMPATIBLE_COMBINATION",
                         message=self.runner.message(row.get("message"), {}, "This combination is excluded."),
                         paths=[f"input.{k}" for k in row["deny"]])
        if allow_rows:
            verdicts = [matches(r["allow"]) for r in allow_rows]
            if True in verdicts:
                self.add("compatibility", "compatibility", "passed", code="COMPATIBLE", paths=keys)
            elif None in verdicts:
                missing = [p for p in keys if is_gap(self.values.get(p[len("input."):], Gap("missing")))]
                self.add("compatibility", "compatibility", "needs_input", code="COMPATIBILITY_UNDETERMINED",
                         message="Compatibility depends on further selections.", paths=keys,
                         missing=[{"path": p, "reason": "missing"} for p in missing])
            else:
                self.add("compatibility", "compatibility", "failed", code="INCOMPATIBLE_COMBINATION",
                         message="This combination of selections is not supported.", paths=keys)

    def run_derivations(self) -> None:
        assert self.runner is not None
        runner, catalog = self.runner, self.catalog
        product_id = str(self.product["id"]) if self.product else None
        variant_id = str(self.variant["id"]) if self.variant else None
        operation_id = str(self.operation["id"]) if self.operation else None
        effective = list(dict.fromkeys(
            [str(o) for o in ((self.product or {}).get("options") or {}).get("included") or ()] + self.options["selected"]))
        self.values[OPTIONS_FIELD] = effective
        owners: dict[str, tuple[str, Any]] = {}
        item_owners: dict[str, dict] = {}
        confirmed = {str(c) for c in self.request.get("confirmations") or ()}
        order = (catalog.section("_derivation_order").get("order") or {}).get("ids") or ()
        for derivation_id in order:
            derivation = catalog.get("derivations", derivation_id)
            try:
                applies = runner.applies(derivation.get("applies_to"), product_id, variant_id, operation_id)
                if applies is False:
                    continue
                verdict = applies if is_gap(applies) else runner.condition(derivation.get("when"), {})
                if is_gap(verdict):
                    self.checks.append(runner.from_gap(f"derivation:{derivation_id}", "derivation", verdict,
                                                       code="DERIVATION_UNDETERMINED", paths=[],
                                                       what=f"The derivation '{derivation_id}'"))
                    for name in derivation.get("set") or {}:
                        self.derived.setdefault(str(name), verdict)
                    continue
                if not verdict:
                    continue
                relevance = list(derivation.get("relevance") or ())
                for name, node in (derivation.get("set") or {}).items():
                    value = runner.eval(node)
                    name = str(name)
                    if name in owners and not (is_gap(value) or is_gap(owners[name][1])) \
                            and not runner.evaluator.equal(owners[name][1], value):
                        self.derived[name] = Gap("ambiguous", f"derived.{name}", "contradicting derivations")
                        self.add(f"derivation:{name}:conflict", "derivation", "unresolved", code="DERIVATION_CONFLICT",
                                 message=f"'{owners[name][0]}' and '{derivation_id}' derive different values for '{name}'.")
                        continue
                    owners[name] = (derivation_id, value)
                    self.derived[name] = value
                    self.changes.append({"kind": "value", "name": name, "value": to_plain(value),
                                         "derivation": derivation_id, "relevance": relevance})
                for spec in derivation.get("items") or ():
                    key = render_message(str(spec["key"]), runner.evaluator, {})
                    quantity = runner.eval(spec["quantity"])
                    entry = {
                        "key": key, "sku": spec.get("sku"), "label": text_of(spec.get("label"), runner.locale) or key,
                        "quantity": None if is_gap(quantity) else to_plain(quantity), "unit": spec.get("unit"),
                        "scope": spec.get("scope", "instance"), "derivation": derivation_id, "status": "new",
                        "attrs": {str(k): to_plain(runner.eval(v)) for k, v in (spec.get("attrs") or {}).items()},
                        "relevance": relevance,
                    }
                    if is_gap(quantity):
                        entry["status"] = "unknown"
                        self.checks.append(runner.from_gap(f"item:{key}", "derivation", quantity, code="ITEM_QUANTITY",
                                                           paths=[], what=f"The quantity of '{entry['label']}'"))
                    if entry["scope"] == "shared":
                        share = runner.eval(spec["share_key"]) if "share_key" in spec else key
                        entry["share_key"] = None if is_gap(share) else to_plain(share)
                        if entry["share_key"] in (self.context.get("shared_existing") or ()):
                            entry["status"] = "existing"   # already provided — not ordered again
                    if key in item_owners:
                        first = item_owners[key]
                        if {k: v for k, v in first.items() if k != "derivation"} != {k: v for k, v in entry.items() if k != "derivation"}:
                            self.add(f"item:{key}:conflict", "derivation", "unresolved", code="DERIVATION_CONFLICT",
                                     message=f"'{first['derivation']}' and '{derivation_id}' derive different positions '{key}'.")
                        continue
                    item_owners[key] = entry
                    self.items.append(entry)
                change = derivation.get("options") or {}
                for option in map(str, change.get("add") or ()):
                    if option not in effective:
                        effective.append(option)
                        self.options["added"].append(option)
                        self.changes.append({"kind": "option_added", "option": option, "derivation": derivation_id,
                                             "relevance": relevance})
                for option in map(str, change.get("remove") or ()):
                    if option in effective:
                        effective.remove(option)
                        self.options["removed"].append(option)
                        self.changes.append({"kind": "option_removed", "option": option, "derivation": derivation_id,
                                             "relevance": relevance})
                if derivation.get("confirm"):
                    spec = derivation["confirm"]
                    done = derivation_id in confirmed
                    self.confirmations.append({"id": derivation_id, "message": runner.message(spec["message"], {}),
                                               "required": bool(spec.get("required", True)), "confirmed": done})
                    if spec.get("required", True) and not done:
                        self.add(f"confirmation:{derivation_id}", "derivation", "needs_input", code="CONFIRMATION_REQUIRED",
                                 message=runner.message(spec["message"], {}), paths=["confirmations"],
                                 missing=[{"path": f"confirmations.{derivation_id}", "reason": "missing"}])
            except EvalError as exc:
                runner.error(f"derivation:{derivation_id}", exc)
        self.options["effective"] = effective
        self.derived[OPTIONS_FIELD] = effective

    def check_options(self) -> None:
        assert self.runner is not None
        spec = (self.product or {}).get("options")
        if not spec:
            return
        runner, catalog = self.runner, self.catalog
        path = f"input.{OPTIONS_FIELD}"
        effective = self.options["effective"]
        offered = {str(o) for o in list(spec.get("included") or ()) + list(spec.get("optional") or ())}
        groups = [catalog.get("option_groups", g) for g in spec.get("groups") or ()]
        for group in groups:
            offered |= {str(o) for o in group["options"]}
        offered -= {str(o) for o in spec.get("excluded") or ()}
        ok = True

        def named(other_id: str) -> str:
            """An option in the words of the catalog, not as its id."""
            return text_of((catalog.get("options", other_id) or {}).get("label"), runner.locale) or other_id

        for option_id in effective:
            option = catalog.get("options", option_id)
            if option is None:
                ok = False
                self.add(f"option:{option_id}", "option", "failed", code="UNKNOWN_OPTION", paths=[path],
                         message=f"The option '{option_id}' does not exist.")
                continue
            name = text_of(option.get("label"), runner.locale) or option_id
            if option_id not in offered:
                ok = False
                self.add(f"option:{option_id}", "option", "failed", code="OPTION_NOT_OFFERED", paths=[path],
                         message=f"{name} is not offered for this product.")
                continue
            try:
                available = runner.condition(option.get("available"), {})
            except EvalError as exc:
                runner.error(f"option:{option_id}", exc)
                continue
            if is_gap(available):
                ok = False
                self.checks.append(runner.from_gap(f"option:{option_id}:available", "option", available,
                                                   code="OPTION_UNDETERMINED", paths=[path], what=f"Whether {name} is available"))
            elif not available:
                ok = False
                self.add(f"option:{option_id}:available", "option", "failed", code="OPTION_UNAVAILABLE", paths=[path],
                         message=f"{name} is not available for this configuration.")
            for needed in map(str, option.get("requires") or ()):
                if needed not in effective:
                    ok = False
                    self.add(f"option:{option_id}:requires:{needed}", "option", "failed", code="OPTION_REQUIRES",
                             paths=[path], message=f"{name} requires the option '{named(needed)}'.",
                             suggestions=[{"path": path, "add": needed, "message": f"Add '{named(needed)}'."}])
            for other in map(str, option.get("excludes") or ()):
                if other in effective:
                    ok = False
                    self.add(f"option:{option_id}:excludes:{other}", "option", "failed", code="OPTION_EXCLUDES",
                             paths=[path], message=f"{name} cannot be combined with '{named(other)}'.",
                             suggestions=[{"path": path, "remove": other, "message": f"Remove '{named(other)}'."}])
            for partner in map(str, option.get("coupled_with") or ()):
                if partner not in effective:
                    ok = False
                    self.add(f"option:{option_id}:coupled:{partner}", "option", "failed", code="OPTION_COUPLED",
                             paths=[path], message=f"{name} can only be selected together with '{named(partner)}'.",
                             suggestions=[{"path": path, "add": partner, "message": f"Add '{named(partner)}'."}])
            before = set((self.existing or {}).get(OPTIONS_FIELD) or ())
            for replaced in map(str, option.get("replaces") or ()):
                if replaced in before and option_id not in before:
                    self.changes.append({"kind": "option_replaced", "option": replaced, "by": option_id,
                                         "relevance": ["service"]})
                    if replaced in effective:
                        ok = False
                        self.add(f"option:{option_id}:replaces:{replaced}", "option", "failed", code="OPTION_REPLACES",
                                 paths=[path], message=f"{name} replaces '{named(replaced)}'; both cannot stay selected.",
                                 suggestions=[{"path": path, "remove": replaced, "message": f"Remove '{named(replaced)}'."}])
        for group in groups:
            members = [str(o) for o in group["options"]]
            count = sum(1 for o in members if o in effective)
            select = group["select"]
            name = text_of(group.get("label"), runner.locale) or str(group["id"])
            if select in ("exactly_one", "at_least_one") and count == 0:
                ok = False
                self.add(f"option_group:{group['id']}", "option", "needs_input", code="OPTION_GROUP_REQUIRED",
                         paths=[path], message=f"Select {'one' if select == 'exactly_one' else 'at least one'} option of {name}.",
                         missing=[{"path": path, "reason": "missing"}])
            elif select in ("exactly_one", "at_most_one") and count > 1:
                ok = False
                self.add(f"option_group:{group['id']}", "option", "failed", code="OPTION_GROUP_EXCLUSIVE",
                         paths=[path], message=f"Only one option of {name} can be selected.")
        if ok:
            self.add("options", "option", "passed", code="OPTIONS", paths=[path])

    def check_operation_inputs(self) -> None:
        assert self.runner is not None
        operation = self.operation
        if operation is None:
            return
        runner = self.runner
        for required in operation.get("required") or ():
            try:
                value = runner.evaluator.ref(f"input.{required}", {})
            except EvalError as exc:
                runner.error(f"operation:{operation['id']}", exc)
                continue
            if is_gap(value) or value is None or value == "" or value == []:
                self.add(f"operation:{operation['id']}:required:{required}", "operation", "needs_input", code="REQUIRED",
                         message=f"'{required}' is required for this operation.", paths=[f"input.{required}"],
                         missing=[{"path": f"input.{required}", "reason": "missing"}])
        purposes = set(operation.get("purposes") or ())
        at = runner.services.evaluation_date
        entries = [(e, "product") for e in (self.product or {}).get("availability") or ()] + \
                  [(e, "variant") for e in (self.variant or {}).get("availability") or ()]
        for entry, owner in entries:
            if entry["purpose"] not in purposes:
                continue
            check_id = f"availability:{owner}:{entry['purpose']}:{entry['window']}"
            if at is None:
                self.add(check_id, "window", "unresolved", code="EVALUATION_DATE_MISSING",
                         message="No evaluation date was given; availability cannot be decided.")
                continue
            try:
                inside = window_contains(runner.services.window(str(entry["window"])), at,
                                         runner.services.events, runner.services.calendars)
            except EvalError as exc:
                runner.error(check_id, exc)
                continue
            if is_gap(inside):
                self.checks.append(runner.from_gap(check_id, "window", inside, code="WINDOW_UNDETERMINED", paths=[],
                                                   scope="order", what=f"The window '{entry['window']}'"))
            elif inside:
                self.add(check_id, "window", "passed", code="WITHIN_WINDOW", scope="order")
            else:
                window = runner.services.window(str(entry["window"]))
                message, period = describe_closed_window(window, str(entry["purpose"]), at, runner.services.events,
                                                         runner.services.calendars)
                self.add(check_id, "window", "failed", code="OUTSIDE_WINDOW", scope="order", message=message,
                         window=period)
        for approval in operation.get("approvals") or ():
            result = runner.result(f"operation:{operation['id']}:approval:{approval}", "operation", "requires_approval",
                                   severity="info", code="OPERATION_APPROVAL", scope="order",
                                   message="This operation needs the approval '%s'." % (
                                       text_of((self.catalog.get("approval_types", approval) or {}).get("label"),
                                               runner.locale) or approval))
            result["approval"] = {"type": str(approval), "subject": f"operation:{operation['id']}"}
            self.checks.append(result)

    def run_rules(self) -> None:
        assert self.runner is not None
        product_id = str(self.product["id"]) if self.product else None
        variant_id = str(self.variant["id"]) if self.variant else None
        operation_id = str(self.operation["id"]) if self.operation else None
        rules = list(self.catalog.section("rules").values()) + list((self.product or {}).get("rules") or ())
        for rule in rules:
            if self.focus is not None and not self.engine.rule_concerns(rule, self.focus):
                continue
            self.checks.extend(self.runner.run_rule(rule, product_id=product_id, variant_id=variant_id,
                                                    operation_id=operation_id))

    def resolve_approvals(self) -> list[dict]:
        assert self.runner is not None
        catalog, runner = self.catalog, self.runner
        plain = to_plain(self.values)
        needs: list[dict] = []
        for check in self.checks:
            need = check.get("approval")
            if not need or check["outcome"] != "requires_approval":
                continue
            spec = catalog.get("approval_types", need["type"]) or {"id": need["type"]}
            need["fingerprint"] = approval_fingerprint(spec, need["subject"], plain, check["paths"])
            status = match_approval(catalog, need, self.context.get("approvals") or (), runner.services.evaluation_date)
            if status["status"] == "granted" and "recheck_when" in spec:
                try:
                    recheck = runner.condition(spec["recheck_when"], {})
                except EvalError as exc:
                    runner.error(f"approval:{need['type']}", exc)
                    recheck = True
                if is_gap(recheck) or recheck:
                    status["status"] = "recheck"
            need.update(status)
            entry = {
                "type": need["type"], "subject": need["subject"], "check": check["id"],
                "fingerprint": need["fingerprint"], "status": need["status"],
                "label": text_of(spec.get("label"), runner.locale) or need["type"],
                "decision": spec.get("decision"), "roles": [str(r) for r in spec.get("roles") or ()],
                "evidence": spec.get("evidence", "none"), "approval_id": status.get("approval_id"),
                "valid_until": status.get("valid_until"), "message": check["message"],
            }
            needs.append(entry)
            if need["status"] == "granted":
                check.update(outcome="passed", severity="info", effect="none")
        return needs

    def assemble(self, price: bool) -> dict:
        assert self.runner is not None
        runner, catalog = self.runner, self.catalog
        approvals = self.resolve_approvals() if self.product else []
        product_id = str(self.product["id"]) if self.product else None
        variant_id = str(self.variant["id"]) if self.variant else None
        operation_id = str(self.operation["id"]) if self.operation else None
        price_result = None
        if price and self.product is not None:
            price_result = calculate_price(runner, product_id, variant_id, operation_id)
        errors = list(runner.errors)
        needs: dict[str, dict] = {}
        for check in self.checks:
            if check["outcome"] != "needs_input":
                continue
            for missing in check.get("missing") or [{"path": p, "reason": "missing"} for p in check["paths"]]:
                if not missing.get("path"):
                    continue
                entry = needs.setdefault(missing["path"], {"path": missing["path"], "reason": missing["reason"], "checks": []})
                entry["checks"].append(check["id"])
        outcomes = [c["outcome"] for c in self.checks]
        if errors:
            completeness = "error"
        elif "unresolved" in outcomes:
            completeness = "unresolved"
        elif "needs_input" in outcomes:
            completeness = "incomplete"
        else:
            completeness = "complete"
        blockers = [c["id"] for c in self.checks
                    if c["outcome"] in ("needs_input", "requires_approval", "unresolved")
                    or (c["outcome"] == "failed" and c["effect"] == "block")]
        # A missing error list is not a reason to release an order: at least
        # one executed check must have passed and nothing may be open.
        orderable = (completeness == "complete" and not blockers and "passed" in outcomes
                     and self.product is not None)
        values = to_plain({k: v for k, v in self.values.items()
                           if k != OPTIONS_FIELD and not (is_gap(v) and v.kinds == {"missing"})})
        if (self.product or {}).get("options"):
            # The stored selection is what the user chose; included and derived
            # options are recomputed on every evaluation (see derived.options).
            values[OPTIONS_FIELD] = list(self.options["selected"])
        objects = {}
        for role, entries in ((self.product or {}).get("objects") or {}).items():
            chosen = []
            for entry in entries:
                if isinstance(entry, Mapping):
                    # Assigned on a condition, e.g. the service level of the chosen class.
                    try:
                        verdict = runner.condition(entry.get("when"), {})
                    except EvalError as exc:
                        runner.error(f"objects:{role}:{entry['id']}", exc)
                        continue
                    if not is_gap(verdict) and not verdict:
                        continue
                    entry = entry["id"]
                chosen.append(to_plain(runner.services.lookup("objects", str(entry))))
            objects[role] = chosen
        summary = {outcome: outcomes.count(outcome) for outcome in sorted(set(outcomes))}
        return {
            "catalog": catalog.describe(),
            "revision": fingerprint(product_id, values),
            "product": product_id, "variant": variant_id, "operation": operation_id,
            "context": {
                "evaluation_date": to_plain(runner.services.evaluation_date),
                "lifecycle_state": self.context.get("lifecycle_state"),
                "actor": (self.context.get("actor") or {}).get("id"),
            },
            "completeness": completeness, "orderable": orderable, "blockers": blockers, "summary": summary,
            "values": values, "defaults_applied": self.defaults_applied, "field_states": self.states,
            "checks": self.checks, "errors": errors, "needs_input": sorted(needs.values(), key=lambda n: n["path"]),
            "approvals": approvals,
            "derived": {"values": to_plain({k: v for k, v in self.derived.items() if k != OPTIONS_FIELD}),
                        "options": self.options, "changes": self.changes, "confirmations": self.confirmations},
            "items": self.items, "price": price_result, "objects": objects,
            # Outputs the operation declares (export profile ids) and the state it leads to.
            "outputs": [str(e) for e in (self.operation or {}).get("exports") or ()],
            "target_state": (self.operation or {}).get("to_state"),
        }


def redact_result(catalog: Catalog, result: Mapping[str, Any], hidden: Iterable[str]) -> dict:
    """An evaluation result without the values of fields of hidden classifications.

    Besides ``values`` the texts derived from such a field are removed too: a
    check message or detail may quote the value it judged.
    """
    hidden = set(map(str, hidden))
    product = catalog.get("products", result.get("product"))
    if not hidden or product is None:
        return dict(result)
    fields = product.get("fields") or ()
    secret = [str(f["id"]) for f in fields if str(f.get("classification", "")) in hidden]
    checks = []
    for check in result["checks"]:
        if any(_concerns(check["paths"], name) for name in secret):
            check = {k: v for k, v in check.items() if k not in ("details", "suggestions")}
            check["message"] = "" if check["outcome"] == "passed" else "A restricted field does not satisfy this check."
        checks.append(check)
    return {**result, "checks": checks,
            "values": filter_classified(catalog, fields, result["values"], hidden),
            "field_states": {k: v for k, v in result.get("field_states", {}).items()
                             if k.split(".")[0].split("[")[0] not in secret}}


class Engine:
    """Evaluation service bound to one immutable catalog snapshot."""

    def __init__(self, catalog: Catalog, locale: str | None = None) -> None:
        self.catalog = catalog
        self.locale = locale
        self._rule_refs: dict[int, set[str]] = {}

    # -- evaluation -------------------------------------------------------------

    def evaluate(self, request: Mapping[str, Any], *, price: bool = True, focus: str | None = None) -> dict:
        """Evaluate a configuration. Never raises for bad input — problems are results."""
        return self._execute(request, price, focus)[1]

    def _execute(self, request: Mapping[str, Any], price: bool, focus: str | None) -> tuple[_Run, dict]:
        run = _Run(self, request, focus)
        try:
            if run.resolve_product():
                run.resolve_operation()
                run.normalize()
                run.build_runner()
                run.resolve_variant()
                run.compute_fields()
                run.check_fields()
                run.check_compatibility()
                run.run_derivations()
                run.check_options()
                run.check_operation_inputs()
                run.run_rules()
        except EvalError as exc:  # budget exceeded and similar
            assert run.runner is not None
            run.runner.error("engine", exc)
        except RecursionError:
            assert run.runner is not None
            run.runner.error("engine", EvalError("LIMIT_DEPTH", "evaluation nested too deeply"))
        return run, run.assemble(price and focus is None)

    def export(self, export_id: str, request: Mapping[str, Any], *, record: Mapping[str, Any] | None = None,
               records: Iterable[Mapping[str, Any]] | None = None,
               excluded_classifications: Iterable[str] = ()) -> dict:
        """Render an export profile for one evaluated configuration (or a record list).

        Fields whose classification is excluded by the profile or by the
        caller are removed before the profile's expressions run.
        """
        profile = self.catalog.get("exports", export_id)
        if profile is None:
            raise EvalError("UNKNOWN_EXPORT", f"unknown export profile '{export_id}'")
        excluded = set(map(str, profile.get("exclude_classifications") or ())) | set(map(str, excluded_classifications))
        run, result = self._execute(request, True, None)
        fields = (run.product or {}).get("fields") or ()
        visible = filter_classified(self.catalog, fields, run.values, excluded)
        # Export behaviour declared on the field: `include: false` keeps a value
        # out of every export, `name` is the key it is exported under.
        exported: dict[str, Any] = {}
        for spec in fields:
            behaviour = spec.get("export") or {}
            field_id = str(spec["id"])
            if behaviour.get("include", True) is False:
                visible.pop(field_id, None) if isinstance(visible, dict) else None
            elif isinstance(visible, Mapping) and field_id in visible:
                exported[str(behaviour.get("name") or field_id)] = visible[field_id]
        roots: dict[str, Any] = {
            "input": visible, "exported": exported,
            "result": (lambda safe: {**safe, "values": {
                k: v for k, v in safe["values"].items() if k in visible or k not in run.values}})(
                redact_result(self.catalog, result, excluded)),
            "derived": run.derived, "context": run.context, "product": run.product or {},
            "variant": run.variant or {}, "catalog": self.catalog.describe(),
            "record": dict(record or {}), "records": list(records or ()),
        }
        return render_export(self.catalog, export_id, roots, run.context, self.locale)

    def normalize(self, request: Mapping[str, Any]) -> dict:
        """Typed, canonical form of the input values plus structural findings."""
        result = self.evaluate(request, price=False)
        return {"catalog": result["catalog"], "revision": result["revision"], "product": result["product"],
                "values": result["values"], "defaults_applied": result["defaults_applied"],
                "findings": [c for c in result["checks"] if c["source"] == "field" and c["outcome"] != "passed"]}

    def rule_concerns(self, rule: Mapping[str, Any], field: str) -> bool:
        refs = self._rule_refs.get(id(rule))
        if refs is None:
            refs = {f"input.{p}" if not p.startswith(("input.", "existing.", "derived.", "context.", "product.", "variant.")) else p
                    for p in collect_refs({k: v for k, v in rule.items() if k not in ("message", "args", "provenance")})}
            refs |= set(rule.get("paths") or ())
            self._rule_refs[id(rule)] = refs
        return _concerns(refs, field) or any(r.startswith("derived.") for r in refs)

    # -- choices ----------------------------------------------------------------

    def candidates(self, request: Mapping[str, Any], field_id: str) -> tuple[list[dict], Mapping[str, Any] | None]:
        product = self.catalog.get("products", request.get("product")) or {}
        if field_id == OPTIONS_FIELD and product.get("options"):
            spec = product["options"]
            ids = list(dict.fromkeys(
                [str(o) for o in spec.get("included") or ()] + [str(o) for o in spec.get("optional") or ()]
                + [str(o) for g in spec.get("groups") or () for o in self.catalog.get("option_groups", g)["options"]]))
            out = []
            for option_id in ids:
                option = self.catalog.get("options", option_id) or {}
                out.append({"id": option_id, "label": text_of(option.get("label"), self.locale) or option_id,
                            "description": text_of(option.get("description"), self.locale),
                            "included": option_id in map(str, spec.get("included") or ())})
            return out, None
        field = next((f for f in product.get("fields") or () if str(f["id"]) == field_id), None)
        if field is None:
            return [], None
        kind = field["type"]
        if kind in ("list", "set"):
            inner = field["items"]
            if inner["type"] in ("enum", "ref"):
                return self._field_candidates(request, inner), field
            return [], field
        return self._field_candidates(request, field), field

    def _field_candidates(self, request: Mapping[str, Any], field: Mapping[str, Any]) -> list[dict]:
        kind = field["type"]
        if kind == "enum":
            return [{**v, "label": text_of(v.get("label"), self.locale) or str(v["id"]),
                     "description": text_of(v.get("description"), self.locale)}
                    for v in field_values(self.catalog, field) or ()]
        if kind == "boolean":
            return [{"id": True, "label": "true"}, {"id": False, "label": "false"}]
        if kind == "ref":
            run = _Run(self, request)
            if not run.resolve_product():
                return []
            run.normalize()
            run.build_runner()
            assert run.runner is not None
            try:
                return reference_candidates(run.runner, field, run.values, {})
            except EvalError:
                return []
        values = list(field.get("presets") or ()) or list((field.get("domain") or {}).get("values") or ())
        return [{"id": to_plain(v), "label": str(to_plain(v))} for v in values]

    def choices(self, request: Mapping[str, Any], field_id: str) -> dict:
        """Selectable values of one field, each with the reasons it is (not) available.

        Every candidate is judged by the same engine through a trial
        evaluation. Numeric ranges are described as intervals, never expanded.
        """
        candidates, field = self.candidates(request, field_id)
        limit = int(self.catalog.limits.get("max_choices", DEFAULT_MAX_CHOICES))
        result: dict[str, Any] = {"field": field_id, "catalog": self.catalog.describe(), "choices": []}
        if field is not None and field.get("domain"):
            result["domain"] = self.domain(request, field)
        if len(candidates) > limit:
            result["truncated"] = True
            result["message"] = f"More than {limit} candidates — use search or enter a value."
            return result
        values = dict(request.get("values") or {})
        multi = field_id == OPTIONS_FIELD or (field is not None and field["type"] in ("list", "set"))
        current = list(values.get(field_id) or ()) if multi else None
        def failing(selection: list) -> set[str]:
            key = tuple(selection)
            if key not in known:
                known[key] = {c["id"] for c in self.evaluate(
                    {**request, "values": {**values, field_id: selection}}, price=False, focus=field_id)["checks"]
                    if c["outcome"] == "failed" and c["effect"] == "block"}
            return known[key]

        known: dict[tuple, set[str]] = {}
        for candidate in candidates:
            if multi:
                trial_value = current if candidate["id"] in current else current + [candidate["id"]]
                # A member of a selection is judged by what it adds: a check
                # that fails with and without it is not a reason against it.
                unrelated = failing([v for v in current if v != candidate["id"]])
            else:
                trial_value = candidate["id"]
                unrelated = set()
            trial = self.evaluate({**request, "values": {**values, field_id: trial_value}}, price=False, focus=field_id)
            reasons, undetermined, approval = [], [], False
            for check in trial["checks"]:
                named = _concerns(check["paths"], field_id)
                if not named and check["source"] not in ("rule",):
                    continue
                if check["id"] in unrelated:
                    continue
                if check["outcome"] == "failed" and check["effect"] == "block":
                    if not named and check["paths"]:
                        # A rule that names its paths states what it is a
                        # requirement on; a field it merely reads stays free.
                        continue
                    reasons.append({"code": check["code"], "message": check["message"], "check": check["id"],
                                    "suggestions": check.get("suggestions") or []})
                elif check["outcome"] == "requires_approval":
                    approval = True
                elif check["outcome"] == "needs_input":
                    undetermined.extend(m["path"] for m in check.get("missing") or () if not _concerns([m["path"]], field_id))
            result["choices"].append({
                **{k: v for k, v in candidate.items() if k != "undetermined"},
                "available": not reasons, "reasons": reasons, "approval_required": approval and not reasons,
                # Paths whose missing input leaves this choice undecided ("*" = its own selection source).
                "undetermined": sorted(set(undetermined) | ({"*"} if candidate.get("undetermined") else set())),
            })
        return result

    def domain(self, request: Mapping[str, Any], field: Mapping[str, Any]) -> dict:
        """The field's domain with evaluated bounds — intervals stay intervals."""
        run = _Run(self, request)
        if not run.resolve_product():
            return {}
        run.normalize()
        run.build_runner()
        assert run.runner is not None
        try:
            intervals, _gap = resolve_intervals(run.runner, field["domain"], field.get("unit"), {})
        except EvalError:
            intervals = []
        return {**describe_domain(field["domain"], intervals), "unit": field.get("unit")}

    # -- forms ------------------------------------------------------------------

    def find_form(self, product: Mapping[str, Any], operation_id: str | None) -> Mapping[str, Any] | None:
        if product.get("form"):
            return self.catalog.get("forms", product["form"])
        for form in self.catalog.section("forms").values():
            applies = form.get("applies_to") or {}
            if "products" in applies and str(product["id"]) not in map(str, applies["products"]):
                continue
            if "operations" in applies and (operation_id is None or operation_id not in map(str, applies["operations"])):
                continue
            return form
        return None

    def form(self, request: Mapping[str, Any], *, with_choices: bool = True) -> dict:
        """The resolved form for the current input: layout, field states, choices, messages.

        Everything a client needs to render and nothing it has to decide —
        visibility, editability, requiredness and availability are evaluated here.
        """
        evaluation = self.evaluate(request)
        product = self.catalog.get("products", request.get("product"))
        if product is None or product.get("abstract"):
            return {"form": None, "steps": [], "evaluation": evaluation}
        fields = {str(f["id"]): f for f in product.get("fields") or ()}
        form = self.find_form(product, request.get("operation"))
        if form is None:
            names = list(fields) + ([OPTIONS_FIELD] if product.get("options") else [])
            form = {"id": "auto", "steps": [{"id": "configuration", "label": "Configuration",
                                             "groups": [{"id": "fields", "fields": names}]}]}
        run = _Run(self, request)
        run.resolve_product()
        run.resolve_operation()     # layout conditions may depend on the operation
        run.normalize()
        run.build_runner()
        run.values = dict(run.values)
        assert run.runner is not None
        runner = run.runner
        by_path: dict[str, list[dict]] = {}
        # A rule or derivation that waits for input is not a second message at
        # every field it reads: an empty required field already says so itself.
        # Such a check is shown only at a missing field that has no message of
        # its own; the review lists all open points in any case.
        asked = {p for c in evaluation["checks"] if c["source"] == "field" and c["outcome"] == "needs_input"
                 for p in c["paths"]}
        for check in evaluation["checks"]:
            if check["outcome"] in ("passed", "not_applicable"):
                continue
            paths = check["paths"]
            if check["outcome"] == "needs_input" and check["source"] in ("rule", "derivation"):
                missing = {m["path"] for m in check.get("missing") or ()}
                paths = [p for p in paths if not p.startswith("input.") or (p in missing and p not in asked)]
            for path in paths:
                by_path.setdefault(path, []).append(
                    {k: check[k] for k in ("id", "outcome", "severity", "effect", "code", "message")})

        def flag(spec: Any, fallback: bool) -> bool:
            if spec is None:
                return fallback
            if isinstance(spec, bool):
                return spec
            try:
                verdict = runner.condition(spec, {})
            except EvalError:
                return fallback
            return fallback if is_gap(verdict) else bool(verdict)

        def describe(field: Mapping[str, Any], path: str, layout: Mapping[str, Any], top: bool) -> dict:
            field_id = str(field.get("id", path))
            state = evaluation["field_states"].get(path, {})
            out: dict[str, Any] = {
                "id": field_id, "path": path, "type": field["type"],
                "label": text_of(layout.get("label") or field.get("label"), self.locale) or field_id,
                "help": text_of(layout.get("help") or field.get("help"), self.locale),
                "widget": layout.get("widget") or field.get("widget") or self._default_widget(field),
                "span": layout.get("span"), "unit": field.get("unit"), "icon": layout.get("icon") or field.get("icon"),
                "placeholder": text_of(layout.get("placeholder") or field.get("placeholder"), self.locale),
                "presets": to_plain(list(layout.get("presets") or field.get("presets") or ())),
                "classification": field.get("classification"),
                "visible": state.get("visible", True) and flag(layout.get("visible"), True),
                "editable": state.get("editable", True) and flag(layout.get("editable"), True)
                            and field["type"] != "computed",
                "required": state.get("required", field.get("required") is True),
                "messages": [m for p, ms in by_path.items() if _concerns([p], path) for m in ms],
            }
            if top:
                out["value"] = evaluation["values"].get(field_id)
                out["defaulted"] = field_id in evaluation["defaults_applied"]
            if field.get("domain"):
                out["domain"] = self.domain(request, field)
            for key in ("min_items", "max_items", "min_length", "max_length"):
                if key in field:
                    out[key] = field[key]
            if field["type"] == "object":
                out["fields"] = [describe(f, f"{path}.{f['id']}", {}, False) for f in object_fields(self.catalog, field)]
            elif field["type"] in ("list", "set"):
                inner = field["items"]
                out["item"] = describe({**inner, "id": inner.get("id", "item")}, f"{path}[]", {}, False)
            if field["type"] in ("enum", "ref", "boolean") or (
                    field["type"] in ("list", "set") and field["items"]["type"] in ("enum", "ref")):
                if top and with_choices:
                    out["choices"] = self.choices(request, field_id)["choices"]
                else:
                    target = field["items"] if field["type"] in ("list", "set") else field
                    out["choices"] = [{**c, "available": True, "reasons": []} for c in self._field_candidates(request, target)]
            elif top and with_choices and out["presets"]:
                out["choices"] = self.choices(request, field_id)["choices"]
            return out

        steps = []
        for step in form["steps"]:
            groups = []
            for group in step["groups"]:
                entries = []
                for entry in group["fields"]:
                    layout = entry if isinstance(entry, Mapping) else {"field": entry}
                    name = str(layout["field"])
                    if name == OPTIONS_FIELD and product.get("options"):
                        entries.append({
                            "id": OPTIONS_FIELD, "path": OPTIONS_FIELD, "type": "set",
                            "label": text_of(layout.get("label"), self.locale) or "Options",
                            "help": text_of(layout.get("help"), self.locale),
                            "widget": layout.get("widget") or "checkboxes", "span": layout.get("span"),
                            "visible": flag(layout.get("visible"), True), "editable": flag(layout.get("editable"), True),
                            "required": False, "value": evaluation["derived"]["options"]["selected"],
                            "effective": evaluation["derived"]["options"]["effective"],
                            "messages": by_path.get(f"input.{OPTIONS_FIELD}", []),
                            "choices": self.choices(request, OPTIONS_FIELD)["choices"] if with_choices else [],
                            "groups": [{"id": str(g), "label": text_of(self.catalog.get("option_groups", g).get("label"), self.locale) or str(g),
                                        "select": self.catalog.get("option_groups", g)["select"],
                                        "options": [str(o) for o in self.catalog.get("option_groups", g)["options"]]}
                                       for g in product["options"].get("groups") or ()],
                        })
                    elif name in fields:
                        entries.append(describe(fields[name], name, layout, True))
                groups.append({"id": str(group["id"]), "label": text_of(group.get("label"), self.locale),
                               "help": text_of(group.get("help"), self.locale), "icon": group.get("icon"),
                               "columns": group.get("columns", 1), "visible": flag(group.get("visible"), True),
                               "fields": entries})
            steps.append({"id": str(step["id"]), "label": text_of(step.get("label"), self.locale) or str(step["id"]),
                          "help": text_of(step.get("help"), self.locale), "icon": step.get("icon"),
                          "visible": flag(step.get("visible"), True), "groups": groups})
        confirmations = []
        for spec in form.get("confirmations") or ():
            if flag(spec.get("when"), True):
                confirmations.append({"id": str(spec["id"]), "message": text_of(spec["message"], self.locale),
                                      "required": bool(spec.get("required", True))})
        sections = list((form.get("result") or {}).get("sections") or ("checks", "derived", "items", "price", "approvals"))
        return {"form": str(form["id"]), "product": str(product["id"]), "operation": request.get("operation"),
                "steps": steps, "confirmations": confirmations + evaluation["derived"]["confirmations"],
                "result_sections": sections, "evaluation": evaluation}

    def _default_widget(self, field: Mapping[str, Any]) -> str:
        kind = field["type"]
        if kind in ("list", "set"):
            return "repeater" if field["items"]["type"] == "object" else "checkboxes"
        return DEFAULT_WIDGETS.get(kind, "text")

    # -- comparison ---------------------------------------------------------------

    @staticmethod
    def diff(before: Any, after: Any, path: str = "") -> list[dict]:
        """Field-level differences between two plain documents."""
        if isinstance(before, Mapping) and isinstance(after, Mapping):
            changes: list[dict] = []
            for key in sorted(set(before) | set(after), key=str):
                sub = f"{path}.{key}" if path else str(key)
                if key not in before:
                    changes.append({"path": sub, "change": "added", "after": after[key]})
                elif key not in after:
                    changes.append({"path": sub, "change": "removed", "before": before[key]})
                else:
                    changes.extend(Engine.diff(before[key], after[key], sub))
            return changes
        if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
            return [c for i, (a, b) in enumerate(zip(before, after)) for c in Engine.diff(a, b, f"{path}[{i}]")]
        if before != after:
            return [{"path": path, "change": "changed", "before": before, "after": after}]
        return []

    def compare(self, other: "Engine", request: Mapping[str, Any]) -> dict:
        """Evaluate one configuration against two catalog states and show what differs."""
        mine, theirs = self.evaluate(request), other.evaluate(request)

        def digest(result: Mapping[str, Any]) -> dict:
            return {
                "orderable": result["orderable"], "completeness": result["completeness"],
                "variant": result["variant"],
                "checks": {c["id"]: {"outcome": c["outcome"], "code": c["code"]} for c in result["checks"]},
                "items": {i["key"]: i["quantity"] for i in result["items"]},
                "price": {t["charge"] + ":" + str(t["period"]): t["amount"] for t in (result["price"] or {}).get("totals", [])},
                "derived": result["derived"]["values"],
            }

        return {"from": mine["catalog"], "to": theirs["catalog"],
                "differences": Engine.diff(digest(mine), digest(theirs)),
                "before": {"orderable": mine["orderable"], "completeness": mine["completeness"]},
                "after": {"orderable": theirs["orderable"], "completeness": theirs["completeness"]}}

    # -- catalog projections --------------------------------------------------------

    def describe_products(self) -> list[dict]:
        out = []
        for product in self.catalog.section("products").values():
            if product.get("abstract"):
                continue
            out.append({
                "id": str(product["id"]), "label": text_of(product.get("label"), self.locale) or str(product["id"]),
                "description": text_of(product.get("description"), self.locale),
                "tags": list(product.get("tags") or ()), "ui": dict(product.get("ui") or {}),
                "operations": [str(o) for o in product.get("operations") or ()],
                "variants": [{"id": str(v["id"]), "label": text_of(v.get("label"), self.locale) or str(v["id"])}
                             for v in product.get("variants") or ()],
                "workflow": product.get("workflow"),
            })
        return sorted(out, key=lambda p: (p["ui"].get("order", 1000), p["label"]))
