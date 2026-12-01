"""Catalog schema, version 3 — every section an operator can write.

The definitions below are the single source of truth for validation and for
the JSON Schema files under ``schemas/v3`` (``python -m app.engine schema``).
Unknown keys are rejected everywhere except in the explicitly open places
(``attrs`` and object data).
"""
from __future__ import annotations

from typing import Any, Mapping

from .spec import (
    Any_, Bool, Checker, Date, Expr, Ident, Lazy, List, Map, Message, Null, Num, Obj, OneOf, Ref,
    Spec, Str, optional,
)
from .timecalc import DURATION_UNITS, WEEKDAYS, WINDOW_PURPOSES
from .values import ROUNDING_MODES

SCHEMA_VERSION = 3

OUTCOMES = ("passed", "failed", "needs_input", "requires_approval", "not_applicable", "unresolved")
SEVERITIES = ("error", "warning", "info")
EFFECTS = ("block", "warn", "none")
SCOPES = ("resource", "server", "node", "socket", "group", "selection", "order")
FIELD_TYPES = (
    "string", "identifier", "boolean", "integer", "decimal", "quantity", "date", "datetime",
    "duration", "enum", "ref", "object", "list", "set", "computed",
)
WIDGETS = (
    "text", "textarea", "number", "quantity", "select", "tiles", "cards", "toggle", "checkboxes",
    "chips", "date", "repeater", "readonly",
)
RECORD_COLUMNS = (
    "name", "hostname", "environment_id", "server_type", "status", "notes", "tags", "os_type",
    "os_family_id", "os_version_id", "service_class_id",
)
ITEM_SCOPES = ("instance", "member", "shared", "order")
QUANTITY_BASES = ("ordered", "provisioned", "measured", "billable", "forecast")
DECISION_KINDS = ("internal_decision", "external_evidence", "technical_confirmation", "acknowledgement")
REVIEW_STATES = ("draft", "verified", "disputed", "open")

Text = Message()
Scalar = OneOf(Str(), Num(), Bool())

PROVENANCE = Obj({
    "source": Ref("sources").doc("Internal source reference (never resolved or fetched)."),
    "locator": Str().doc("Position inside the source."),
    "original": Any_().doc("The statement as found."),
    "normalized": Any_().doc("The value as used by the catalog."),
    "interpretation": Str().doc("Interpretation or conversion applied."),
    "status": Str(REVIEW_STATES).doc("Review status. `disputed` and `open` make dependent checks unresolved."),
    "checked_by_role": Str(),
    "checked_at": Date(),
    "open_question": Str(),
    "supersedes": List(Str()),
    "conflicts_with": List(Str()),
}).doc("Origin and review status of a single catalog value.")

DURATION = Obj({
    "amount": Num(),
    "unit": Str(DURATION_UNITS),
    "calendar": Ref("calendars"),
}, required=("amount", "unit"))

BOUND = OneOf(
    Null(), Date(),
    Obj({"event": Ref("events"), "offset": DURATION}, required=("event",)),
).doc("A fixed date, a point relative to an event, or null for an open end.")

APPLIES_TO = Obj({
    "products": List(Ref("products")),
    "variants": List(Ident()),
    "operations": List(Ref("operations")),
    "when": Expr(),
}).doc("Uniform applicability filter — the same for every rule, derivation and price item.")

ON_FAIL = Obj({
    "outcome": Str(("failed", "requires_approval", "unresolved")),
    "severity": Str(SEVERITIES),
    "effect": Str(EFFECTS),
    "approval": Ref("approval_types"),
}).doc("What a violated assertion means: outcome, severity and effect are independent.")

INTERVAL = Obj({
    "min": Expr(), "max": Expr(),
    "min_inclusive": Bool(), "max_inclusive": Bool(),
    "step": Num(), "step_base": Num(),
}).doc("An interval; bounds are inclusive unless stated, a missing bound is open.")

DOMAIN = Obj({
    "values": List(Scalar).doc("Discrete allowed values. Never widened to a range."),
    "intervals": List(INTERVAL),
    "exceptions": List(Obj({
        "id": Ident(),
        "when": Expr(),
        "values": List(Scalar),
        "intervals": List(INTERVAL),
        "approval": Ref("approval_types"),
        "message": Text,
    }, required=("id",))).doc("Conditional exception ranges, each limited by its own `when`."),
}).doc("Allowed values: discrete values, intervals with steps, and conditional exceptions.")

CHECK = Obj({
    "id": Ident(), "when": Expr("value"), "assert": Expr("value"), "message": Text, "code": Str(),
    "on_fail": ON_FAIL, "kind": Str(("limit", "recommendation", "exception")),
}, required=("assert",), validate=lambda value, path, checker: _check_approval(value, path, checker, None))

_FIELD: Spec


def _field() -> Spec:
    return _FIELD


def _check_field(value: Mapping, path: tuple, checker: Checker) -> None:
    kind = value.get("type")
    if kind == "computed" and "expr" not in value:
        checker.error("MISSING_KEY", "a computed field needs `expr`", path)
    if kind in ("list", "set") and "items" not in value:
        checker.error("MISSING_KEY", f"a {kind} field needs `items`", path)
    if kind == "ref" and "source" not in value:
        checker.error("MISSING_KEY", "a ref field needs `source`", path)
    if kind == "enum" and not ("values" in value or "dimension" in value):
        checker.error("MISSING_KEY", "an enum field needs `values` or `dimension`", path)
    if kind == "quantity" and "unit" not in value:
        checker.error("MISSING_KEY", "a quantity field needs its canonical `unit`", path)
    if kind == "object" and not ("object" in value or "fields" in value):
        checker.error("MISSING_KEY", "an object field needs `object` (a type id) or inline `fields`", path)
    if "default" in value and "default_expr" in value:
        checker.error("AMBIGUOUS_DEFINITION", "give `default` or `default_expr`, not both", path)


_FIELD_KEYS: dict[str, Spec] = {
    "type": Str(FIELD_TYPES),
    "label": Text, "help": Text,
    "classification": Ident().doc("Business classification, e.g. `public`, `internal`, `confidential`."),
    "required": OneOf(Bool(), Expr()),
    "default": Any_(), "default_expr": Expr(),
    "visible": OneOf(Bool(), Expr()), "editable": OneOf(Bool(), Expr()),
    "when_hidden": Str(("keep", "clear", "reject")).doc("What happens to a stored value while the field is hidden."),
    "format": Ref("formats"), "min_length": Num(integer=True, minimum=0), "max_length": Num(integer=True, minimum=0),
    "unit": Ref("units"),
    "domain": DOMAIN,
    "values": List(OneOf(Scalar, Obj({"id": Scalar, "label": Text, "description": Text, "icon": Str(),
                                      "color": Str()}, required=("id",)))),
    "dimension": Ref("dimensions"),
    "source": OneOf(
        Obj({"section": Str(), "where": Expr("candidate"), "type": Ref("types")}, required=("section",)),
        Obj({"path": Str(), "key": Str()}, required=("path",)),
    ).doc("Where the choices of a ref field come from: a catalog section or a list inside the configuration."),
    "object": Ref("types"), "fields": List(Lazy(_field, "field")),
    "items": Lazy(_field, "field"),
    "min_items": Num(integer=True, minimum=0), "max_items": Num(integer=True, minimum=0),
    "unique_by": Str(),
    "expr": Expr(),
    "checks": List(CHECK),
    "export": Obj({"include": Bool(), "name": Str()}),
    "widget": Str(WIDGETS),
    "presets": List(Scalar).doc("Suggested values shown as tiles next to a free input."),
    "placeholder": Text, "icon": Str(),
    "bind": Str(RECORD_COLUMNS).doc("Inventory record column that receives this value on save."),
    "group_key": Bool().doc("The value names a group; rules reach the other members with `members`."),
    "provenance": PROVENANCE,
}

_FIELD = Obj({"id": Ident(), **_FIELD_KEYS}, required=("type",), validate=_check_field)
FIELD = Obj({"id": Ident(), **_FIELD_KEYS}, required=("id", "type"), validate=_check_field)


def item(fields: Mapping[str, Spec], required: tuple = (), **kwargs: Any) -> Obj:
    """A catalog object with the common keys every section shares."""
    common: dict[str, Spec] = {
        "id": Ident(), "label": Text, "description": Text,
        "tags": List(Ident()), "provenance": PROVENANCE,
        "attrs": Map(Any_()).doc("Free, operator-defined attributes (readable by expressions)."),
    }
    return Obj({**common, **fields}, required=("id",) + tuple(required), **kwargs)


RULE_VARS = ("item", "item_index", "value", "args")


def _check_approval(level: Mapping, path: tuple, checker: Checker, parent: Mapping | None) -> None:
    """An outcome `requires_approval` (explicit or through `kind: exception`) must name the approval type."""
    def setting(key: str) -> Any:
        for source in (level, parent or {}):
            on_fail = source.get("on_fail") if isinstance(source.get("on_fail"), Mapping) else {}
            if key in on_fail:
                return on_fail[key]
        return None

    outcome = setting("outcome")
    kind = level.get("kind") or (parent or {}).get("kind")
    declared_here = "kind" in level or "outcome" in (level.get("on_fail") or {} if isinstance(level.get("on_fail"), Mapping) else {})
    needs = outcome == "requires_approval" or (outcome is None and kind == "exception")
    if needs and declared_here and setting("approval") is None:
        checker.error("MISSING_KEY", "an approvable exception needs `on_fail.approval` (an approval type)",
                      path + ("on_fail",))


def _check_rule(value: Mapping, path: tuple, checker: Checker) -> None:
    bodies = [key for key in ("assert", "steps", "use") if key in value]
    if not bodies:
        checker.error("MISSING_KEY", "a rule needs `assert`, `steps` or `use`", path)
    if "assert" in value and "steps" in value:
        checker.error("AMBIGUOUS_DEFINITION", "a rule has either `assert` or `steps`", path)
    _check_approval(value, path, checker, None)
    for index, step in enumerate(value.get("steps") or ()):
        if isinstance(step, Mapping):
            _check_approval(step, path + ("steps", index), checker, value)
    # Expressions are checked here because the names they may use grow with
    # `for_each` and every `let` binding.
    names = list(RULE_VARS)
    loop = value.get("for_each")
    if isinstance(loop, Mapping) and "over" in loop:
        checker.expression(loop["over"], path + ("for_each", "over"), names)
        bound = str(loop.get("as") or "item")
        names += [bound, f"{bound}_index"]
    if isinstance(value.get("let"), Mapping):
        for name, node in value["let"].items():
            checker.expression(node, path + ("let", name), names)
            names.append(str(name))
    if "when" in value:      # may read `let` values and the loop variable
        checker.expression(value["when"], path + ("when",), names)
    if "assert" in value:
        checker.expression(value["assert"], path + ("assert",), names)
    for index, step in enumerate(value.get("steps") or ()):
        if isinstance(step, Mapping):
            for key in ("when", "assert"):
                if key in step:
                    checker.expression(step[key], path + ("steps", index, key), names)
    for index, suggestion in enumerate(value.get("suggest") or ()):
        if isinstance(suggestion, Mapping) and "value" in suggestion:
            checker.expression(suggestion["value"], path + ("suggest", index, "value"), names)


_E = Expr(deferred=True)

STEP = Obj({
    "id": Ident(), "when": _E, "assert": _E, "message": Text,
    "code": Str(), "on_fail": ON_FAIL, "kind": Str(("limit", "recommendation", "exception")),
    "paths": List(Str()),
}, required=("assert",))

RULE = item({
    "title": Text,
    "scope": Str(SCOPES).doc("What the rule judges: one resource, the server, a node, a socket, a group, a selection or the whole order."),
    "counts": Str().doc("The counted quantity in words (entries, distinct products, drives, …)."),
    "applies_to": APPLIES_TO,
    "when": _E.doc("Extra applicability condition (combined with `applies_to`); false → not applicable."),
    "for_each": Obj({"over": _E, "as": Ident()}, required=("over",)),
    "let": Map(_E).doc("Named intermediate values, evaluated in order."),
    "assert": _E,
    "steps": List(STEP, min_items=1).doc("Ordered assertions; the first one that does not pass decides."),
    "kind": Str(("limit", "recommendation", "exception")),
    "on_fail": ON_FAIL,
    "message": Text, "code": Str(),
    "paths": List(Str()).doc("Input field paths the result refers to."),
    "suggest": List(Obj({"set": Str(), "value": _E, "message": Text}, required=("set", "value"))),
    "expose": List(Ident()).doc("`let` names copied into the result details."),
    "use": Ref("templates"), "with": Map(Any_()),
    "enabled": Bool(),
}, validate=_check_rule)

VARIANT = item({
    "match": Map(OneOf(Scalar, List(Scalar))).doc("Field values that select this variant."),
    "priority": Num(integer=True),
    "external_refs": Map(Str()),
    "defaults": Map(Any_()),
    "fixed": Map(Any_()).doc("Values a fixed bundle prescribes."),
    "availability": List(Obj({"purpose": Str(WINDOW_PURPOSES), "window": Ref("windows")}, required=("purpose", "window"))),
}, required=("match",))

PRODUCT = item({
    "abstract": Bool(),
    "extends": Ref("products"),
    "external_refs": Map(Str()).doc("Article numbers and other external references — never used as ids."),
    "composition": Str(("free", "bundle")),
    "fields": List(FIELD),
    "options": Obj({
        "groups": List(Ref("option_groups")),
        "included": List(Ref("options")),
        "optional": List(Ref("options")),
        "excluded": List(Ref("options")),
    }),
    "compatibility": List(Obj({
        "id": Ident(),
        "allow": Map(List(Scalar)), "deny": Map(List(Scalar)),
        "message": Text,
    }, required=("id",))).doc("Compatibility matrix over several fields."),
    "variants": List(VARIANT),
    "variant_selection": Str(("unique", "priority")),
    "availability": List(Obj({"purpose": Str(WINDOW_PURPOSES), "window": Ref("windows")}, required=("purpose", "window"))),
    "rules": List(RULE),
    "operations": List(Ref("operations")),
    "objects": Map(List(OneOf(Ident(), Obj({"id": Ident(), "when": Expr()}, required=("id",))))).doc(
        "Assigned catalog objects by role, e.g. `service_level: [gold]`; an entry `{id, when}` is assigned "
        "only while its condition holds."),
    "workflow": Ref("workflows"),
    "form": Ref("forms"),
    "ui": Obj({"icon": Str(), "color": Str(), "order": Num(integer=True)}),
})

PRICE_ITEM = item({
    "when": Expr(),
    "charge": Str(("one_time", "recurring", "usage")),
    "period": Str(),
    "scope": Str(ITEM_SCOPES),
    "share_key": Expr(),
    "quantity": Obj({
        "basis": Str(QUANTITY_BASES),
        "value": Expr(), "unit": Ref("units"),
        "per": Num(minimum=0),
        "rounding": Obj({"step": Num(), "mode": Str(tuple(ROUNDING_MODES))}, required=("step",)),
        "minimum": Num(), "included": Num(),
    }, required=("basis", "value")),
    "model": Str(("flat", "per_unit", "graduated", "volume")),
    "amount": Expr(), "unit_price": Expr(),
    "tiers": List(Obj({"up_to": optional(Num()), "unit_price": Num(), "flat": Num()}, required=("up_to", "unit_price"))),
    "minimum_charge": Num(),
    "estimate": Bool(),
}, required=("charge", "model"))

ADJUSTMENT = item({
    "kind": Str(("surcharge", "discount")),
    "percent": Expr(), "amount": Expr(),
    "base": Str(("subtotal", "running", "items")),
    "items": List(Ident()),
    "charge": Str(("one_time", "recurring", "usage", "all")),
    "order": Num(integer=True),
    "when": Expr(),
}, required=("kind", "base", "order"))

FORM_FIELD = OneOf(Ident(), Obj({
    "field": Str(), "label": Text, "help": Text, "widget": Str(WIDGETS),
    "span": Num(integer=True, minimum=1).doc("Width in grid columns of the group."),
    "presets": List(Scalar), "placeholder": Text, "icon": Str(),
    "visible": OneOf(Bool(), Expr()), "editable": OneOf(Bool(), Expr()),
}, required=("field",)))

TRANSITION = Obj({
    "id": Ident(), "label": Text,
    "from": List(Ident(), min_items=1), "to": Ident(),
    "roles": List(Ref("roles")),
    "operations": List(Ref("operations")).doc(
        "Operations whose path this transition belongs to; omit for every operation."),
    "requires": Obj({
        "evaluation": Str(("none", "complete", "orderable")),
        "when": Expr(),
        "approvals": Str(("none", "resolved")),
        "evidence": List(Ident()),
        "events": List(Ref("events")),
    }),
    "recheck": Bool().doc("Re-evaluate against the current catalog and revisions right before the transition."),
    "record_events": List(Ref("events")),
    "lock": List(Str()).doc("Field paths that become immutable after this transition."),
    "actions": List(Obj({
        "type": Str(("emit_event", "export", "notify")),
        "name": Ident(), "export": Ref("exports"), "message": Text,
    }, required=("type",))),
    "confirm": Text,
}, required=("id", "from", "to"))

def _check_export(value: Mapping, path: tuple, checker: Checker) -> None:
    rows = value.get("rows") if isinstance(value.get("rows"), Mapping) else {}
    names = ["row", "row_index", str(rows.get("as") or "row")]
    if "where" in rows:
        checker.expression(rows["where"], path + ("rows", "where"), names)
    for index, column in enumerate(value.get("columns") or ()):
        if isinstance(column, Mapping) and "value" in column:
            checker.expression(column["value"], path + ("columns", index, "value"), names)
    for index, sort in enumerate(value.get("sort_by") or ()):
        if isinstance(sort, Mapping) and "value" in sort:
            checker.expression(sort["value"], path + ("sort_by", index, "value"), names)
    if "group_by" in value:
        checker.expression(value["group_by"], path + ("group_by",), names)


SECTIONS: dict[str, Spec] = {
    "units": item({"dimension": Ident(), "factor": Num(minimum=0)}, required=("dimension",)),
    "formats": item({"pattern": Str(max_length=200), "min_length": Num(integer=True, minimum=0),
                     "max_length": Num(integer=True, minimum=0)}),
    "calendars": item({"working_days": List(Str(WEEKDAYS), min_items=1), "holidays": List(Date())}),
    "sources": item({"title": Str(), "kind": Str(), "note": Str()}),
    "events": item({}),
    "parameters": item({
        "value": Any_(), "unit": Ref("units"),
        "candidates": List(Obj({"id": Ident(), "value": Any_(), "provenance": PROVENANCE}, required=("id", "value"))),
        "resolution": Obj({"choose": Ident(), "reason": Str()}, required=("choose", "reason")),
    }),
    "definitions": item({"expr": Expr()}, required=("expr",)),
    "windows": item({
        "purpose": Str(WINDOW_PURPOSES),
        "from": BOUND, "until": BOUND, "from_inclusive": Bool(), "until_inclusive": Bool(),
    }, required=("purpose",)),
    "dimensions": item({
        "values": List(Obj({"id": Scalar, "label": Text, "description": Text, "icon": Str(), "color": Str(),
                            "attrs": Map(Any_())}, required=("id",)), min_items=1),
    }, required=("values",)),
    "types": item({"fields": List(FIELD)}, required=("fields",)),
    "objects": item({"type": Ref("types"), "data": Map(Any_())}, required=("type",)),
    "tables": item({
        "keys": List(Obj({"id": Ident(), "match": Str(("exact", "range", "set"))}, required=("id", "match")), min_items=1),
        "on_overlap": Str(("reject", "priority")),
        "rows": List(Map(Any_())),
    }, required=("keys", "rows")),
    "options": item({
        "requires": List(Ref("options")), "excludes": List(Ref("options")),
        "coupled_with": List(Ref("options")), "replaces": List(Ref("options")),
        "available": Expr(), "external_refs": Map(Str()),
    }),
    "option_groups": item({
        "options": List(Ref("options"), min_items=1),
        "select": Str(("exactly_one", "at_least_one", "at_most_one", "any")),
    }, required=("options", "select")),
    "products": PRODUCT,
    "templates": item({
        "params": Map(Obj({"required": Bool(), "default": Any_(), "description": Str()})),
        "rule": Map(Any_()),
    }, required=("rule",)),
    "rules": RULE,
    "derivations": item({
        "applies_to": APPLIES_TO, "when": Expr(),
        "set": Map(Expr()).doc("Derived values by name (readable as `$derived.<name>`)."),
        "items": List(Obj({
            "key": Str(), "sku": Str(), "label": Text,
            "quantity": Expr(), "unit": Ref("units"),
            "scope": Str(ITEM_SCOPES), "share_key": Expr(),
            "attrs": Map(Expr()),
        }, required=("key", "quantity"))),
        "options": Obj({"add": List(Ref("options")), "remove": List(Ref("options"))}),
        "confirm": Obj({"message": Text, "required": Bool()}, required=("message",)),
        "relevance": List(Str(("cost", "performance", "service"))),
    }),
    "operations": item({
        "from_states": List(Ident()).doc("Lifecycle states the operation may start from; omit for 'any', use `none` for a new configuration."),
        "required": List(Str()), "purposes": List(Str(WINDOW_PURPOSES)),
        "approvals": List(Ref("approval_types")),
        "to_state": Ident(), "exports": List(Ref("exports")),
        "requires_existing": Bool(),
    }),
    "price_lists": item({
        "currency": Str(), "window": Ref("windows"), "priority": Num(integer=True),
        "applies_to": APPLIES_TO,
        "rounding": Obj({"mode": Str(tuple(ROUNDING_MODES)), "digits": Num(integer=True, minimum=0),
                         "level": Str(("line", "total"))}, required=("mode", "digits", "level")),
        "items": List(PRICE_ITEM), "adjustments": List(ADJUSTMENT),
    }, required=("currency", "rounding", "items")),
    "forms": item({
        "applies_to": Obj({"products": List(Ref("products")), "operations": List(Ref("operations"))}),
        "steps": List(Obj({
            "id": Ident(), "label": Text, "help": Text, "icon": Str(),
            "visible": OneOf(Bool(), Expr()),
            "groups": List(Obj({"id": Ident(), "label": Text, "help": Text, "icon": Str(),
                                "columns": Num(integer=True, minimum=1),
                                "visible": OneOf(Bool(), Expr()),
                                "fields": List(FORM_FIELD)},
                               required=("id", "fields"))),
        }, required=("id", "groups")), min_items=1),
        "confirmations": List(Obj({"id": Ident(), "when": Expr(), "message": Text, "required": Bool()},
                                  required=("id", "message"))),
        "result": Obj({"sections": List(Str(("checks", "derived", "items", "price", "approvals", "objects")))}),
    }, required=("steps",)),
    "environments": item({"group": Str(), "group_label": Text, "icon": Str(), "color": Str()}),
    "statuses": item({
        "color": Str(), "terminal": Bool(),
        "initial": Bool().doc("Status of a new configuration while it is still a request, i.e. until its "
                              "workflow reaches a state with a `lifecycle_state`."),
    }),
    "views": item({
        "kind": Str(("list", "detail")),
        "columns": List(Obj({"id": Ident(), "label": Text, "value": Expr("row"),
                             "widget": Str(("text", "badge", "chips", "status", "mono")),
                             "color": Expr("row"), "width": Str()}, required=("id", "value"))),
        "search": List(Expr("row")).doc("Values the free-text search matches against."),
        "filters": List(Obj({"id": Ident(), "label": Text, "value": Expr("row")}, required=("id", "value"))),
        "sections": List(Obj({"id": Ident(), "label": Text, "icon": Str(),
                              "rows": List(Obj({"label": Text, "value": Expr("row"), "visible": Expr("row")},
                                               required=("label", "value")))},
                             required=("id", "rows"))),
    }, required=("kind",)),
    "roles": item({
        "grants": Obj({"permissions": List(Str()), "roles": List(Str())}),
    }, required=("grants",)),
    "approval_types": item({
        "decision": Str(DECISION_KINDS),
        "roles": List(Ref("roles"), min_items=1),
        "evidence": Str(("required", "optional", "none")),
        "scope": Obj({"fields": List(Str())}).doc("Fields the approval covers; a change to any of them invalidates it."),
        "validity": DURATION,
        "recheck_when": Expr(),
        "self_approval": Bool(),
    }, required=("decision", "roles")),
    "workflows": item({
        "initial": Ident(),
        "states": List(Obj({
            "id": Ident(), "label": Text, "final": Bool(),
            "lifecycle_state": Ident(),
            "editable": Bool(),
            "expires": Obj({"after": DURATION, "to": Ident()}, required=("after", "to")),
        }, required=("id",)), min_items=1),
        "transitions": List(TRANSITION),
        "deadlines": List(Obj({
            "id": Ident(), "label": Text,
            "starts_on": Ref("events"), "ends_on": Ref("events"), "requires": Expr(),
            "duration": DURATION,
            "pause_when": Expr(), "restart_on": List(Ref("events")),
        }, required=("id", "starts_on", "duration"))),
    }, required=("initial", "states")),
    "exports": item({
        "format": Str(("json", "yaml", "csv")),
        "roles": List(Ref("roles")),
        "exclude_classifications": List(Ident()),
        "rows": Obj({"over": Expr(), "as": Ident(), "where": _E}, required=("over",)),
        "columns": List(Obj({
            "name": Str(), "value": _E,
            "format": Obj({"digits": Num(integer=True, minimum=0), "unit": Ref("units"),
                           "mode": Str(tuple(ROUNDING_MODES))}),
        }, required=("name", "value"))),
        "sort_by": List(Obj({"value": _E, "desc": Bool()}, required=("value",))),
        "group_by": _E,
        "document": Any_().doc("Object template for json/yaml: every leaf is an expression."),
        "delimiter": Str(max_length=1),
    }, required=("format",), validate=lambda value, path, checker: _check_export(value, path, checker)),
    "tests": item({
        "kind": Str(("evaluate", "catalog", "workflow", "export", "choices")),
        "product": Ident(), "operation": Ident(),
        "input": Map(Any_()), "existing": optional(Map(Any_())), "context": Map(Any_()),
        "state": Map(Any_()),
        "patch": List(Obj({"op": Str(("add", "replace", "remove")), "section": Str(), "id": Ident(),
                           "value": Any_()}, required=("op", "section"))),
        "steps": List(Map(Any_())),
        "export": Ident(), "field": Str(),
        "expect": Map(Any_()),
        "requester": Str(),
    }, validate=lambda value, path, checker: None if ("expect" in value or "steps" in value) else checker.error(
        "MISSING_KEY", "a test needs `expect` (or `steps` for a workflow test)", path)),
}

MANIFEST = Obj({
    "schema_version": Num(integer=True),
    "catalog": Obj({
        "id": Ident(), "version": OneOf(Str(), Num()), "label": Text,
        "mode": Str(("demo", "production")),
        "valid_from": Date(), "valid_until": Date(),
    }, required=("id", "version", "mode")),
    "requires": List(Str()).doc("Engine capabilities this catalog needs, e.g. `pricing/1`."),
    "files": List(Obj({
        "path": Str(), "sections": List(Str(), min_items=1), "required": Bool(),
    }, required=("path", "sections")), min_items=1),
    "limits": Obj({
        "max_steps": Num(integer=True, minimum=1000),
        "max_seconds": Num(minimum=0),
        "max_choices": Num(integer=True, minimum=1),
    }),
    "activation": Obj({"run_tests": Bool()}),
    "classifications": Map(List(Ident())).doc(
        "Field classification → catalog roles that may read it. Unlisted classifications are "
        "readable by everyone with read access."),
}, required=("schema_version", "catalog", "files"))
