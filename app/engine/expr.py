"""The declarative expression language.

An expression is YAML data:

* a scalar literal (``4``, ``"text"``, ``true``, ``null``);
* a reference ``$namespace.path`` (``$input.cpu.count``; ``$$`` escapes a
  literal dollar sign);
* a list of expressions;
* a mapping with exactly one key — the operator — e.g. ``{le: [$input.ram, 64]}``;
* ``{expr: "input.ram <= 64 and input.cpu.count in [1, 2]"}`` — an infix short
  form that is parsed into the very same node tree (no host-language code runs).

Every operator lives in :data:`OPS`. That table drives validation (an unknown
operator is a catalog error), evaluation and the generated operator reference.

Evaluation is side-effect free and bounded: node count, nesting depth,
collection size, step budget and wall-clock time are all capped.

Unavailable operands (:class:`~.values.Gap`) propagate through ordinary
operators; ``all``/``any``/``not`` use three-valued logic, so a missing input
is neither "true" nor "false".
"""
from __future__ import annotations

import ast
import datetime as dt
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
from typing import Any, Callable, Iterable, Mapping, Sequence

from .diagnostics import EvalError
from .timecalc import (
    Calendar, add_duration, compare as compare_instants, diff_duration, event_instant,
    parse_instant, window_contains,
)
from .values import (
    Gap, Quantity, Units, is_gap, is_number, plain_number, round_decimal, to_decimal, to_plain,
)

# ── Limits ────────────────────────────────────────────────────────────────────

MAX_EXPR_DEPTH = 40
MAX_EVAL_DEPTH = 120          # run-time nesting across chained definitions
MAX_EXPR_NODES = 2_000
MAX_INFIX_LENGTH = 600
MAX_COLLECTION = 10_000
MAX_STRING = 10_000
DEFAULT_STEP_BUDGET = 400_000
DEFAULT_TIME_BUDGET_S = 3.0
MAX_PATTERN_LENGTH = 200

NAMESPACES = ("input", "existing", "derived", "catalog", "context", "product", "variant",
              "result", "record", "records", "exported")


class Budget:
    """Step and wall-clock budget shared by one evaluation."""

    def __init__(self, steps: int = DEFAULT_STEP_BUDGET, seconds: float = DEFAULT_TIME_BUDGET_S) -> None:
        self.steps_left = steps
        self.deadline = time.monotonic() + seconds

    def tick(self, cost: int = 1) -> None:
        self.steps_left -= cost
        if self.steps_left < 0:
            raise EvalError("LIMIT_STEPS", "evaluation exceeded its step budget")
        if self.steps_left % 512 == 0 and time.monotonic() > self.deadline:
            raise EvalError("LIMIT_TIME", "evaluation exceeded its time budget")


class Services:
    """Catalog facts an expression may consult. The engine subclasses this."""

    units: Units = Units()
    calendars: Mapping[str, Calendar] = {}
    events: Mapping[str, Any] | None = None
    evaluation_date: dt.date | dt.datetime | None = None

    def parameter(self, name: str) -> Any:
        raise EvalError("UNKNOWN_PARAMETER", f"unknown parameter '{name}'")

    def definition(self, name: str) -> Any:
        raise EvalError("UNKNOWN_DEFINITION", f"unknown definition '{name}'")

    def lookup(self, section: str, item_id: str) -> Any:
        raise EvalError("UNKNOWN_SECTION", f"unknown catalog section '{section}'")

    def format(self, name: str) -> Mapping[str, Any]:
        raise EvalError("UNKNOWN_FORMAT", f"unknown format '{name}'")

    def window(self, name: str) -> Mapping[str, Any]:
        raise EvalError("UNKNOWN_WINDOW", f"unknown window '{name}'")

    def table(self, name: str) -> Mapping[str, Any]:
        raise EvalError("UNKNOWN_TABLE", f"unknown table '{name}'")

    def members(self, group: str, role: str | None) -> Any:
        return Gap("missing", f"context.groups.{group}")


# ── Operator registry ─────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Op:
    """One operator: shape of its argument, behaviour and documentation."""

    name: str
    category: str
    doc: str
    fn: Callable[..., Any]
    form: str = "list"            # list | unary | named | flex (unary or named with `over`)
    min_args: int = 0
    max_args: int | None = None
    params: Mapping[str, str] = field(default_factory=dict)  # named: name → expr|bound|name|const, "?" = optional
    lazy: bool = False            # fn receives raw nodes and evaluates itself
    gap_aware: bool = False       # fn receives gaps instead of having them propagated
    example: str = ""


OPS: dict[str, Op] = {}


def op(name: str, category: str, doc: str, *, form: str = "list", min_args: int = 0,
       max_args: int | None = None, params: Mapping[str, str] | None = None,
       lazy: bool = False, gap_aware: bool = False, example: str = ""):
    def register(fn: Callable[..., Any]) -> Callable[..., Any]:
        OPS[name] = Op(name, category, doc, fn, form, min_args, max_args, dict(params or {}),
                       lazy, gap_aware, example)
        return fn
    return register


# ── Evaluator ─────────────────────────────────────────────────────────────────

_SEGMENT = re.compile(r"([^.\[\]]+)|\[(\d+)\]")


def split_path(path: str) -> list[str | int]:
    parts: list[str | int] = []
    for name, index in _SEGMENT.findall(path):
        if index:
            parts.append(int(index))
        elif name.isdigit():
            parts.append(int(name))
        else:
            parts.append(name)
    return parts


class Evaluator:
    """Evaluates expression nodes against root namespaces and local bindings."""

    def __init__(self, roots: Mapping[str, Any], services: Services | None = None,
                 budget: Budget | None = None) -> None:
        self.roots = roots
        self.services = services or Services()
        self.budget = budget or Budget()
        self._defs_in_progress: list[str] = []
        self._depth = 0

    # -- core -----------------------------------------------------------------

    def eval(self, node: Any, loc: Mapping[str, Any] | None = None) -> Any:
        loc = loc or {}
        self.budget.tick()
        if isinstance(node, (Mapping, list, tuple)):
            # Nesting is bounded at run time as well: definitions chain, and
            # data handed in as an expression is not always checked statically.
            if self._depth >= MAX_EVAL_DEPTH:
                raise EvalError("LIMIT_DEPTH", f"expression nested deeper than {MAX_EVAL_DEPTH}")
            self._depth += 1
            try:
                return self._eval_node(node, loc)
            finally:
                self._depth -= 1
        return self._eval_node(node, loc)

    def _eval_node(self, node: Any, loc: Mapping[str, Any]) -> Any:
        if isinstance(node, str):
            if node.startswith("$$"):
                return node[1:]
            if node.startswith("$"):
                return self.ref(node[1:], loc)
            return node
        if isinstance(node, Mapping):
            if len(node) != 1:
                raise EvalError("INVALID_EXPRESSION", "an operator mapping needs exactly one key")
            (name, arg), = node.items()
            if name == "expr":
                return self.eval(parse_infix(arg), loc)
            spec = OPS.get(name)
            if spec is None:
                raise EvalError("UNKNOWN_OPERATOR", f"unknown operator '{name}'")
            return self._run(spec, arg, loc)
        if isinstance(node, (list, tuple)):
            self.check_size(node)
            return [self.eval(item, loc) for item in node]
        if isinstance(node, float):
            return to_decimal(node)
        return node

    def _run(self, spec: Op, arg: Any, loc: Mapping[str, Any]) -> Any:
        try:
            if spec.lazy:
                return spec.fn(self, arg, loc)
            if spec.form == "named" or (spec.form == "flex" and _is_named(arg)):
                return spec.fn(self, arg, loc)
            if spec.form in ("unary", "flex"):
                args = [self.eval(arg, loc)]
            else:
                items = arg if isinstance(arg, (list, tuple)) else [arg]
                args = [self.eval(item, loc) for item in items]
            if not spec.gap_aware:
                gaps = [a for a in args if is_gap(a)]
                if gaps:
                    return Gap.merge(gaps)
            return spec.fn(self, *args)
        except EvalError:
            raise
        except (TypeError, ValueError, ArithmeticError, KeyError, IndexError) as exc:
            raise EvalError("TYPE_MISMATCH", f"operator '{spec.name}': {exc.__class__.__name__}: {exc}") from exc

    def check_size(self, collection: Any) -> None:
        if len(collection) > MAX_COLLECTION:
            raise EvalError("LIMIT_COLLECTION", f"collection larger than {MAX_COLLECTION} entries")
        self.budget.tick(len(collection))

    # -- references -----------------------------------------------------------

    def ref(self, path: str, loc: Mapping[str, Any]) -> Any:
        parts = split_path(path)
        if not parts:
            raise EvalError("INVALID_REFERENCE", "empty reference")
        root = parts[0]
        origins = loc.get("$origins") or {}
        if root in loc and root != "$origins":
            value: Any = loc[root]
            shown = origins.get(root, str(root))
        elif root in self.roots:
            value = self.roots[root]
            shown = str(root)
        elif root in NAMESPACES:
            return Gap("missing", str(root))
        else:
            raise EvalError("INVALID_REFERENCE", f"unknown namespace or variable '{root}' in '${path}'")
        for part in parts[1:]:
            shown = f"{shown}[{part}]" if isinstance(part, int) else f"{shown}.{part}"
            value = self.step(value, part, shown)
            if is_gap(value):
                return value
        return value

    @staticmethod
    def step(value: Any, part: str | int, shown: str) -> Any:
        if is_gap(value):
            return value
        if value is None:
            return Gap("empty", shown)
        if isinstance(value, Mapping):
            if part in value:
                return value[part]
            if isinstance(part, int) and str(part) in value:
                return value[str(part)]
            return Gap("missing", shown)
        if isinstance(value, (list, tuple)):
            if isinstance(part, int):
                return value[part] if -len(value) <= part < len(value) else Gap("missing", shown)
            raise EvalError("INVALID_REFERENCE", f"'{shown}': a list has no field '{part}' (use map/filter)")
        if isinstance(value, Quantity) and part in ("value", "unit"):
            return getattr(value, part)
        if isinstance(value, (dt.date, dt.datetime)) and part in ("year", "month", "day"):
            return getattr(value, part)
        raise EvalError("INVALID_REFERENCE", f"'{shown}': cannot read '{part}' of a {type(value).__name__}")

    # -- helpers for operators --------------------------------------------------

    def bind(self, loc: Mapping[str, Any], name: str, item: Any, index: int, origin: str | None) -> dict:
        inner = dict(loc)
        inner[name] = item
        inner[f"{name}_index"] = index
        if origin:
            origins = dict(loc.get("$origins") or {})
            origins[name] = f"{origin}[{index}]"
            inner["$origins"] = origins
        return inner

    def collection(self, node: Any, loc: Mapping[str, Any]) -> tuple[Any, str | None]:
        """Evaluate an ``over`` operand; also returns its origin path if it is a reference."""
        value = self.eval(node, loc)
        origin = None
        if isinstance(node, str) and node.startswith("$") and not node.startswith("$$"):
            parts = split_path(node[1:])
            origins = loc.get("$origins") or {}
            head = origins.get(parts[0], str(parts[0]))
            origin = head
            for part in parts[1:]:
                origin = f"{origin}[{part}]" if isinstance(part, int) else f"{origin}.{part}"
        if is_gap(value):
            return value, origin
        if value is None:
            return Gap("empty", origin or ""), origin
        if isinstance(value, Mapping):
            raise EvalError("TYPE_MISMATCH", "expected a list, got a mapping (use `entries`)")
        if not isinstance(value, (list, tuple, set, frozenset)):
            raise EvalError("TYPE_MISMATCH", f"expected a list, got {type(value).__name__}")
        self.check_size(value)
        return list(value), origin

    def truth(self, value: Any) -> bool | Gap:
        if is_gap(value):
            return value
        if value is None:
            return Gap("empty")
        if isinstance(value, bool):
            return value
        raise EvalError("TYPE_MISMATCH", f"expected a boolean, got {type(value).__name__}")

    # -- number / quantity arithmetic -------------------------------------------

    def operand(self, value: Any) -> Any:
        """Arithmetic operand: numbers become Decimal, ``null`` becomes a gap."""
        if value is None:
            return Gap("empty")
        if isinstance(value, Quantity):
            return value
        if is_number(value):
            return to_decimal(value)
        if isinstance(value, (dt.date, dt.datetime)):
            raise EvalError("TYPE_MISMATCH", "dates take no part in arithmetic — use date_add / date_diff")
        raise EvalError("TYPE_MISMATCH", f"expected a number or quantity, got {type(value).__name__}")

    def same_unit(self, left: Any, right: Any) -> tuple[Any, Any]:
        if isinstance(left, Quantity) and isinstance(right, Quantity):
            return left, self.services.units.convert(right, left.unit)
        if isinstance(left, Quantity) or isinstance(right, Quantity):
            raise EvalError("UNIT_MISMATCH", "cannot combine a quantity with a plain number")
        return left, right

    def order(self, left: Any, right: Any) -> int | Gap:
        """Three-way comparison of two orderable operands."""
        for value in (left, right):
            if value is None:
                return Gap("empty")
        if isinstance(left, (dt.date, dt.datetime)) or isinstance(right, (dt.date, dt.datetime)):
            return compare_instants(parse_instant(left), parse_instant(right))
        if isinstance(left, str) and isinstance(right, str):
            return (left > right) - (left < right)
        a, b = self.same_unit(self.operand(left), self.operand(right))
        if isinstance(a, Quantity):
            a, b = a.value, b.value
        return (a > b) - (a < b)

    def equal(self, left: Any, right: Any) -> bool:
        if left is None or right is None:
            return left is None and right is None
        if isinstance(left, bool) or isinstance(right, bool):
            return isinstance(left, bool) and isinstance(right, bool) and left == right
        if isinstance(left, Quantity) or isinstance(right, Quantity):
            if not (isinstance(left, Quantity) and isinstance(right, Quantity)):
                raise EvalError("UNIT_MISMATCH", "cannot compare a quantity with a plain value")
            a, b = self.same_unit(left, right)
            return a.value == b.value
        if is_number(left) and is_number(right):
            return to_decimal(left) == to_decimal(right)
        if isinstance(left, (dt.date, dt.datetime)) and isinstance(right, (dt.date, dt.datetime, str)):
            return compare_instants(left, parse_instant(right)) == 0
        if isinstance(right, (dt.date, dt.datetime)) and isinstance(left, str):
            return compare_instants(parse_instant(left), right) == 0
        if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
            return len(left) == len(right) and all(self.equal(a, b) for a, b in zip(left, right))
        return type(left) is type(right) and left == right

    def contains(self, collection: Any, item: Any) -> bool:
        if isinstance(collection, Mapping):
            return item in collection
        if isinstance(collection, str):
            return isinstance(item, str) and item in collection
        return any(self.equal(member, item) for member in collection)


def _is_named(arg: Any) -> bool:
    return isinstance(arg, Mapping) and "over" in arg


def evaluate(node: Any, roots: Mapping[str, Any], services: Services | None = None,
             budget: Budget | None = None, loc: Mapping[str, Any] | None = None) -> Any:
    """Convenience wrapper: evaluate one expression."""
    return Evaluator(roots, services, budget).eval(node, loc)


# ── Logic (three-valued) ──────────────────────────────────────────────────────

def _args(arg: Any) -> list:
    return list(arg) if isinstance(arg, (list, tuple)) else [arg]


@op("all", "logic", "True when every operand is true. False wins over unavailable operands.",
    lazy=True, min_args=1, example="{all: [{ge: [$input.cpu, 2]}, {le: [$input.cpu, 64]}]}")
def _all(ev: Evaluator, arg: Any, loc: Mapping) -> Any:
    gaps = []
    for node in _args(arg):
        value = ev.truth(ev.eval(node, loc))
        if is_gap(value):
            gaps.append(value)
        elif not value:
            return False
    return Gap.merge(gaps) if gaps else True


@op("any", "logic", "True when at least one operand is true. True wins over unavailable operands.",
    lazy=True, min_args=1, example="{any: [{eq: [$input.os, linux]}, {eq: [$input.os, bsd]}]}")
def _any(ev: Evaluator, arg: Any, loc: Mapping) -> Any:
    gaps = []
    for node in _args(arg):
        value = ev.truth(ev.eval(node, loc))
        if is_gap(value):
            gaps.append(value)
        elif value:
            return True
    return Gap.merge(gaps) if gaps else False


@op("not", "logic", "Negation; an unavailable operand stays unavailable.", form="unary",
    gap_aware=True, example="{not: {eq: [$input.tier, basic]}}")
def _not(ev: Evaluator, value: Any) -> Any:
    truth = ev.truth(value)
    return truth if is_gap(truth) else not truth


@op("implies", "logic", "`a implies b`: true unless a is true and b is false.", lazy=True,
    min_args=2, max_args=2, example="{implies: [$input.encrypted, {is_set: $input.key_id}]}")
def _implies(ev: Evaluator, arg: Any, loc: Mapping) -> Any:
    premise, conclusion = _args(arg)
    left = ev.truth(ev.eval(premise, loc))
    if not is_gap(left) and not left:
        return True
    right = ev.truth(ev.eval(conclusion, loc))
    if not is_gap(right) and right:
        return True
    gaps = [g for g in (left, right) if is_gap(g)]
    return Gap.merge(gaps) if gaps else False


@op("if", "logic", "Conditional value. An unavailable condition makes the result unavailable.",
    form="named", lazy=True, params={"when": "expr", "then": "expr", "else": "expr?"},
    example="{if: {when: {gt: [$input.cpu, 8]}, then: large, else: small}}")
def _if(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    condition = ev.truth(ev.eval(arg["when"], loc))
    if is_gap(condition):
        return condition
    if condition:
        return ev.eval(arg["then"], loc)
    return ev.eval(arg.get("else"), loc)


@op("coalesce", "logic", "First operand that is available and not null.", lazy=True, min_args=1,
    example="{coalesce: [$input.ram, $product.defaults.ram]}")
def _coalesce(ev: Evaluator, arg: Any, loc: Mapping) -> Any:
    last: Any = None
    for node in _args(arg):
        last = ev.eval(node, loc)
        if not is_gap(last) and last is not None:
            return last
    return last


@op("let", "logic", "Bind names for the body. Later bindings may use earlier ones.", form="named",
    lazy=True, params={"vars": "bindings", "in": "bound"},
    example="{let: {vars: {total: {mul: [$input.count, $input.size]}}, in: {le: [$total, 512]}}}")
def _let(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    inner = dict(loc)
    for name, node in arg["vars"].items():
        inner[name] = ev.eval(node, inner)
    return ev.eval(arg["in"], inner)


# ── State probes ──────────────────────────────────────────────────────────────

def _probe(name: str, doc: str, test: Callable[[Any], bool]) -> None:
    @op(name, "state", doc, form="unary", gap_aware=True, example=f"{{{name}: $input.note}}")
    def _fn(ev: Evaluator, value: Any) -> bool:
        return test(value)


_probe("is_set", "True when the value is available and not null.",
       lambda v: not is_gap(v) and v is not None)
_probe("is_missing", "True when the value was never given (key absent).",
       lambda v: is_gap(v) and "missing" in v.kinds)
_probe("is_empty", "True when the value is explicitly null or an empty string/list.",
       lambda v: v is None or (not is_gap(v) and isinstance(v, (str, list, tuple, Mapping)) and len(v) == 0)
       or (is_gap(v) and v.kinds == {"empty"}))
_probe("is_unknown", "True when the value was declared unknown.",
       lambda v: is_gap(v) and bool(v.kinds & {"unknown", "ambiguous"}))
_probe("is_not_applicable", "True when the value was declared not applicable.",
       lambda v: is_gap(v) and v.kinds == {"not_applicable"})


# ── Comparison ────────────────────────────────────────────────────────────────

@op("eq", "comparison", "Equality. Quantities are compared after unit conversion.", min_args=2,
    max_args=2, example="{eq: [$input.os, linux]}")
def _eq(ev: Evaluator, a: Any, b: Any) -> bool:
    return ev.equal(a, b)


@op("ne", "comparison", "Inequality.", min_args=2, max_args=2, example="{ne: [$input.tier, basic]}")
def _ne(ev: Evaluator, a: Any, b: Any) -> bool:
    return not ev.equal(a, b)


def _ordering(name: str, doc: str, test: Callable[[int], bool]) -> None:
    @op(name, "comparison", doc, min_args=2, max_args=2, example=f"{{{name}: [$input.ram, 64]}}")
    def _fn(ev: Evaluator, a: Any, b: Any) -> Any:
        result = ev.order(a, b)
        return result if is_gap(result) else test(result)


_ordering("lt", "Strictly less than.", lambda c: c < 0)
_ordering("le", "Less than or equal (inclusive bound).", lambda c: c <= 0)
_ordering("gt", "Strictly greater than.", lambda c: c > 0)
_ordering("ge", "Greater than or equal (inclusive bound).", lambda c: c >= 0)


@op("between", "comparison",
    "Range test with explicit bound semantics. Bounds are inclusive unless stated; a null bound is open.",
    form="named", lazy=True,
    params={"value": "expr", "min": "expr?", "max": "expr?", "min_inclusive": "const?", "max_inclusive": "const?"},
    example="{between: {value: $input.ram, min: 4, max: 64, max_inclusive: false}}")
def _between(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    value = ev.eval(arg["value"], loc)
    low = ev.eval(arg.get("min"), loc)
    high = ev.eval(arg.get("max"), loc)
    gaps = [g for g in (value, low, high) if is_gap(g)]
    if gaps:
        return Gap.merge(gaps)
    if value is None:
        return Gap("empty")
    if low is not None:
        cmp = ev.order(value, low)
        if cmp < 0 or (cmp == 0 and not arg.get("min_inclusive", True)):
            return False
    if high is not None:
        cmp = ev.order(value, high)
        if cmp > 0 or (cmp == 0 and not arg.get("max_inclusive", True)):
            return False
    return True


# ── Sets ──────────────────────────────────────────────────────────────────────

def _listy(value: Any) -> list:
    if value is None:
        raise EvalError("TYPE_MISMATCH", "expected a list, got null")
    if isinstance(value, (str, Mapping)) or not isinstance(value, (list, tuple, set, frozenset)):
        raise EvalError("TYPE_MISMATCH", f"expected a list, got {type(value).__name__}")
    return list(value)


def _dedupe(ev: Evaluator, items: Iterable[Any]) -> list:
    out: list = []
    for item in items:
        if not ev.contains(out, item):
            out.append(item)
    return out


@op("in", "sets", "Membership: is the first operand an element of the second?", min_args=2,
    max_args=2, example="{in: [$input.os, [linux, bsd]]}")
def _in(ev: Evaluator, item: Any, collection: Any) -> bool:
    return ev.contains(_listy(collection) if not isinstance(collection, (str, Mapping)) else collection, item)


@op("not_in", "sets", "Negated membership.", min_args=2, max_args=2,
    example="{not_in: [$input.region, [north, south]]}")
def _not_in(ev: Evaluator, item: Any, collection: Any) -> bool:
    return not _in(ev, item, collection)


@op("subset", "sets", "True when every element of the first list is in the second.", min_args=2,
    max_args=2, example="{subset: [$input.protocols, [nfs, smb]]}")
def _subset(ev: Evaluator, a: Any, b: Any) -> bool:
    other = _listy(b)
    return all(ev.contains(other, item) for item in _listy(a))


@op("intersects", "sets", "True when both lists share at least one element.", min_args=2,
    max_args=2, example="{intersects: [$input.tags, [restricted, legacy]]}")
def _intersects(ev: Evaluator, a: Any, b: Any) -> bool:
    other = _listy(b)
    return any(ev.contains(other, item) for item in _listy(a))


@op("intersection", "sets", "Elements present in both lists (order of the first).", min_args=2,
    max_args=2, example="{intersection: [$input.protocols, $product.protocols]}")
def _intersection(ev: Evaluator, a: Any, b: Any) -> list:
    other = _listy(b)
    return _dedupe(ev, [item for item in _listy(a) if ev.contains(other, item)])


@op("union", "sets", "Distinct elements of all lists.", min_args=1,
    example="{union: [$input.tags, [managed]]}")
def _union(ev: Evaluator, *lists: Any) -> list:
    return _dedupe(ev, [item for values in lists for item in _listy(values)])


@op("difference", "sets", "Elements of the first list that are not in the second.", min_args=2,
    max_args=2, example="{difference: [$input.options, $product.included]}")
def _difference(ev: Evaluator, a: Any, b: Any) -> list:
    other = _listy(b)
    return _dedupe(ev, [item for item in _listy(a) if not ev.contains(other, item)])


@op("unique", "sets", "True when the list has no duplicate elements.", form="unary",
    example="{unique: {map: {over: $input.disks, as: d, value: $d.mount}}}")
def _unique(ev: Evaluator, values: Any) -> bool:
    items = _listy(values)
    return len(_dedupe(ev, items)) == len(items)


@op("distinct", "sets", "The list without duplicates.", form="unary",
    example="{distinct: {map: {over: $input.disks, as: d, value: $d.product}}}")
def _distinct(ev: Evaluator, values: Any) -> list:
    return _dedupe(ev, _listy(values))


# ── Data access ───────────────────────────────────────────────────────────────

@op("ref", "data", "Reference by path (same as the `$path` short form).", form="unary", lazy=True,
    example="{ref: input.cpu.count}")
def _ref(ev: Evaluator, arg: Any, loc: Mapping) -> Any:
    return ev.ref(str(arg), loc)


@op("param", "data", "A catalog parameter. An unresolved conflict between candidate values is unavailable.",
    form="unary", lazy=True, example="{param: max_disks_per_server}")
def _param(ev: Evaluator, arg: Any, loc: Mapping) -> Any:
    return ev.services.parameter(str(arg))


@op("def", "data", "A named, reusable expression from the `definitions` section.", form="unary",
    lazy=True, example="{def: total_disk_capacity}")
def _def(ev: Evaluator, arg: Any, loc: Mapping) -> Any:
    name = str(arg)
    if name in ev._defs_in_progress:
        raise EvalError("DEFINITION_CYCLE", f"definition '{name}' refers to itself")
    if len(ev._defs_in_progress) >= 16:
        raise EvalError("LIMIT_DEPTH", "definitions nested too deeply")
    ev._defs_in_progress.append(name)
    try:
        return ev.eval(ev.services.definition(name), {})
    finally:
        ev._defs_in_progress.pop()


@op("lookup", "data", "A catalog object by section and id (optionally one field of it). Unknown id → missing.",
    form="named", lazy=True, params={"section": "const", "id": "expr", "field": "const?"},
    example="{lookup: {section: options, id: $input.backup, field: retention_days}}")
def _lookup(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    item_id = ev.eval(arg["id"], loc)
    if is_gap(item_id):
        return item_id
    if item_id is None:
        return Gap("empty")
    section = str(arg["section"])
    shown = f"catalog.{section}.{item_id}"
    item = ev.services.lookup(section, str(item_id))
    if item is None:
        return Gap("missing", shown, f"'{item_id}' does not exist in '{section}'")
    if arg.get("field") is None:
        return item
    for part in split_path(str(arg["field"])):
        shown = f"{shown}.{part}"
        item = ev.step(item, part, shown)
    return item


@op("dimension", "data",
    "A value of a declared dimension (its label, attrs, …), or one field of it. Unknown value → missing.",
    form="named", lazy=True, params={"dimension": "const", "value": "expr", "field": "const?"},
    example="{dimension: {dimension: os-family, value: $input.os_family, field: attrs.kernel}}")
def _dimension(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    wanted = ev.eval(arg["value"], loc)
    if is_gap(wanted):
        return wanted
    if wanted is None:
        return Gap("empty")
    name = str(arg["dimension"])
    spec = ev.services.lookup("dimensions", name)
    shown = f"catalog.dimensions.{name}.{wanted}"
    entry = next((v for v in (spec or {}).get("values") or () if ev.equal(v["id"], wanted)), None)
    if entry is None:
        return Gap("missing", shown, f"'{wanted}' is not a value of the dimension '{name}'")
    if arg.get("field") is None:
        return entry
    for part in split_path(str(arg["field"])):
        shown = f"{shown}.{part}"
        entry = ev.step(entry, part, shown)
    return entry


@op("get", "data", "Field of a mapping or element of a list, with an optional default.",
    min_args=2, max_args=3, gap_aware=True, example="{get: [$row.limits, $input.os, null]}")
def _get(ev: Evaluator, container: Any, key: Any, *default: Any) -> Any:
    if is_gap(key):
        return key
    if is_gap(container):
        return default[0] if default else container
    value = ev.step(container, key if isinstance(key, int) else str(key), "value")
    if is_gap(value) and default:
        return default[0]
    return value


@op("has", "data", "True when a mapping has the key.", min_args=2, max_args=2,
    example="{has: [$row.limits, $input.os]}")
def _has(ev: Evaluator, container: Any, key: Any) -> bool:
    if not isinstance(container, Mapping):
        raise EvalError("TYPE_MISMATCH", "`has` needs a mapping")
    return key in container or str(key) in container


@op("entries", "data", "A mapping as a list of `{key, value}` objects (sorted by key).",
    form="unary", example="{entries: $product.limits}")
def _entries(ev: Evaluator, mapping: Any) -> list:
    if not isinstance(mapping, Mapping):
        raise EvalError("TYPE_MISMATCH", "`entries` needs a mapping")
    return [{"key": k, "value": mapping[k]} for k in sorted(mapping, key=str)]


@op("literal", "data", "The operand as plain data, without evaluating it.", form="unary", lazy=True,
    example="{literal: {note: \"$ not a reference\"}}")
def _literal(ev: Evaluator, arg: Any, loc: Mapping) -> Any:
    return arg


@op("object", "data", "Build a mapping; every value is an expression.", form="unary", lazy=True,
    example="{object: {name: $input.name, cores: $input.cpu.count}}")
def _object(ev: Evaluator, arg: Any, loc: Mapping) -> Any:
    if not isinstance(arg, Mapping):
        raise EvalError("TYPE_MISMATCH", "`object` needs a mapping")
    return {str(key): ev.eval(node, loc) for key, node in arg.items()}


# ── Collections ───────────────────────────────────────────────────────────────

_BINDER = {"over": "expr", "as": "name?"}


def _iterate(ev: Evaluator, arg: Mapping, loc: Mapping):
    """Yield ``(item, inner scope)`` for a binder; a gap collection is returned as-is."""
    items, origin = ev.collection(arg["over"], loc)
    if is_gap(items):
        return items
    name = str(arg.get("as") or "item")
    return [(item, ev.bind(loc, name, item, index, origin)) for index, item in enumerate(items)]


def _where(ev: Evaluator, arg: Mapping, scope: Mapping) -> Any:
    return True if "where" not in arg else ev.truth(ev.eval(arg["where"], scope))


@op("filter", "collections", "Elements for which `where` is true.", form="named", lazy=True,
    params={**_BINDER, "where": "bound"},
    example="{filter: {over: $input.disks, as: d, where: {eq: [$d.tier, fast]}}}")
def _filter(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    pairs = _iterate(ev, arg, loc)
    if is_gap(pairs):
        return pairs
    out, gaps = [], []
    for item, scope in pairs:
        keep = _where(ev, arg, scope)
        if is_gap(keep):
            gaps.append(keep)
        elif keep:
            out.append(item)
    return Gap.merge(gaps) if gaps else out


@op("map", "collections", "One value per element.", form="named", lazy=True,
    params={**_BINDER, "value": "bound", "where": "bound?"},
    example="{map: {over: $input.disks, as: d, value: $d.size}}")
def _map(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    pairs = _iterate(ev, arg, loc)
    if is_gap(pairs):
        return pairs
    out, gaps = [], []
    for _item, scope in pairs:
        keep = _where(ev, arg, scope)
        if is_gap(keep):
            gaps.append(keep)
        elif keep:
            out.append(ev.eval(arg["value"], scope))
    return Gap.merge(gaps) if gaps else out


@op("group_by", "collections", "Group elements by a key → list of `{key, items}` in first-seen order.",
    form="named", lazy=True, params={**_BINDER, "key": "bound"},
    example="{group_by: {over: $input.disks, as: d, key: $d.product}}")
def _group_by(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    pairs = _iterate(ev, arg, loc)
    if is_gap(pairs):
        return pairs
    groups: list[dict] = []
    for item, scope in pairs:
        key = ev.eval(arg["key"], scope)
        if is_gap(key):
            return key
        for group in groups:
            if ev.equal(group["key"], key):
                group["items"].append(item)
                break
        else:
            groups.append({"key": key, "items": [item]})
    return groups


@op("count", "collections", "Number of elements (optionally only those matching `where`).",
    form="flex", lazy=False, params={**_BINDER, "where": "bound?"},
    example="{count: {over: $input.disks, as: d, where: {eq: [$d.tier, fast]}}}")
def _count(ev: Evaluator, arg: Any, loc: Mapping | None = None) -> Any:
    if loc is None:  # unary form: the evaluated list
        return len(_listy(arg))
    kept = _filter(ev, arg, loc)
    return kept if is_gap(kept) else len(kept)


@op("count_distinct", "collections", "Number of different values.", form="flex",
    params={**_BINDER, "value": "bound", "where": "bound?"},
    example="{count_distinct: {over: $input.disks, as: d, value: $d.product}}")
def _count_distinct(ev: Evaluator, arg: Any, loc: Mapping | None = None) -> Any:
    values = _listy(arg) if loc is None else _map(ev, arg, loc)
    if is_gap(values):
        return values
    gaps = [v for v in values if is_gap(v)]
    return Gap.merge(gaps) if gaps else len(_dedupe(ev, values))


@op("first", "collections", "First element (matching `where`), or null when there is none.",
    form="flex", params={**_BINDER, "where": "bound?"},
    example="{first: {over: $input.disks, as: d, where: {eq: [$d.role, system]}}}")
def _first(ev: Evaluator, arg: Any, loc: Mapping | None = None) -> Any:
    items = _listy(arg) if loc is None else _filter(ev, arg, loc)
    if is_gap(items):
        return items
    return items[0] if items else None


@op("sort", "collections", "Elements ordered by a key (stable; `desc: true` reverses).", form="named",
    lazy=True, params={**_BINDER, "by": "bound", "desc": "const?"},
    example="{sort: {over: $input.disks, as: d, by: $d.size, desc: true}}")
def _sort(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    pairs = _iterate(ev, arg, loc)
    if is_gap(pairs):
        return pairs
    keyed = []
    for item, scope in pairs:
        key = ev.eval(arg["by"], scope)
        if is_gap(key):
            return key
        if isinstance(key, Quantity):
            base = keyed[0][0] if keyed and isinstance(keyed[0][0], Quantity) else key
            key = ev.services.units.convert(key, base.unit)
        keyed.append((key, item))
    def sort_key(pair):
        key = pair[0]
        if isinstance(key, Quantity):
            return key.value
        return to_decimal(key) if is_number(key) else key
    keyed.sort(key=sort_key, reverse=bool(arg.get("desc", False)))
    return [item for _key, item in keyed]


@op("flatten", "collections", "One list out of a list of lists.", form="unary",
    example="{flatten: {map: {over: $input.nodes, as: n, value: $n.disks}}}")
def _flatten(ev: Evaluator, values: Any) -> list:
    out: list = []
    for value in _listy(values):
        out.extend(_listy(value))
    ev.check_size(out)
    return out


@op("len", "collections", "Length of a list, mapping or string.", form="unary",
    example="{len: $input.disks}")
def _len(ev: Evaluator, value: Any) -> int:
    if value is None:
        raise EvalError("TYPE_MISMATCH", "`len` of null")
    return len(value)


@op("list", "collections", "A list literal (same as writing a YAML list).", example="{list: [1, 2, 3]}")
def _list(ev: Evaluator, *values: Any) -> list:
    return list(values)


# ── Quantifiers ───────────────────────────────────────────────────────────────

def _quantify(ev: Evaluator, arg: Mapping, loc: Mapping) -> tuple[int, int, list[Gap]] | Gap:
    """Count elements that satisfy / fail the condition; undecided ones are gaps."""
    pairs = _iterate(ev, arg, loc)
    if is_gap(pairs):
        return pairs
    hits, misses, gaps = 0, 0, []
    for _item, scope in pairs:
        keep = _where(ev, arg, scope)
        if is_gap(keep):
            gaps.append(keep)
            continue
        if not keep:
            continue
        verdict = ev.truth(ev.eval(arg["satisfy"], scope))
        if is_gap(verdict):
            gaps.append(verdict)
        elif verdict:
            hits += 1
        else:
            misses += 1
    return hits, misses, gaps


_QUANT = {**_BINDER, "satisfy": "bound", "where": "bound?"}


@op("every", "quantifiers", "True when all elements satisfy the condition (true for an empty list).",
    form="named", lazy=True, params=_QUANT,
    example="{every: {over: $input.disks, as: d, satisfy: {le: [$d.size, 2048]}}}")
def _every(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    result = _quantify(ev, arg, loc)
    if is_gap(result):
        return result
    _hits, misses, gaps = result
    if misses:
        return False
    return Gap.merge(gaps) if gaps else True


@op("some", "quantifiers", "True when at least one element satisfies the condition.", form="named",
    lazy=True, params=_QUANT,
    example="{some: {over: $input.disks, as: d, satisfy: {eq: [$d.role, boot]}}}")
def _some(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    result = _quantify(ev, arg, loc)
    if is_gap(result):
        return result
    hits, _misses, gaps = result
    if hits:
        return True
    return Gap.merge(gaps) if gaps else False


@op("none", "quantifiers", "True when no element satisfies the condition.", form="named", lazy=True,
    params=_QUANT, example="{none: {over: $input.disks, as: d, satisfy: {eq: [$d.tier, retired]}}}")
def _none(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    result = _some(ev, arg, loc)
    return result if is_gap(result) else not result


@op("exactly", "quantifiers", "True when exactly `count` elements (default 1) satisfy the condition.",
    form="named", lazy=True, params={**_QUANT, "count": "expr?"},
    example="{exactly: {over: $input.disks, as: d, satisfy: {eq: [$d.role, boot]}, count: 1}}")
def _exactly(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    result = _quantify(ev, arg, loc)
    if is_gap(result):
        return result
    hits, _misses, gaps = result
    wanted = ev.eval(arg.get("count", 1), loc)
    if is_gap(wanted):
        return wanted
    wanted = int(to_decimal(wanted))
    if hits > wanted:
        return False
    if gaps:
        return Gap.merge(gaps)
    return hits == wanted


# ── Arithmetic and aggregation ────────────────────────────────────────────────

def _add2(ev: Evaluator, a: Any, b: Any) -> Any:
    a, b = ev.same_unit(a, b)
    if isinstance(a, Quantity):
        return Quantity(a.value + b.value, a.unit)
    return a + b


def _operands(ev: Evaluator, values: Sequence[Any]) -> list | Gap:
    out = [ev.operand(v) for v in values]
    gaps = [v for v in out if is_gap(v)]
    return Gap.merge(gaps) if gaps else out


@op("add", "math", "Sum of the operands. Quantities must share a dimension.", min_args=1,
    example="{add: [$input.system_disk, $input.data_disk]}")
def _add(ev: Evaluator, *values: Any) -> Any:
    numbers = _operands(ev, values)
    if is_gap(numbers):
        return numbers
    total = numbers[0]
    for number in numbers[1:]:
        total = _add2(ev, total, number)
    return total


@op("sub", "math", "Difference `a - b`.", min_args=2, max_args=2,
    example="{sub: [$input.ram, $existing.ram]}")
def _sub(ev: Evaluator, a: Any, b: Any) -> Any:
    numbers = _operands(ev, (a, b))
    if is_gap(numbers):
        return numbers
    left, right = ev.same_unit(*numbers)
    if isinstance(left, Quantity):
        return Quantity(left.value - right.value, left.unit)
    return left - right


@op("mul", "math", "Product. At most one operand may be a quantity.", min_args=1,
    example="{mul: [$input.sockets, $input.cores_per_socket]}")
def _mul(ev: Evaluator, *values: Any) -> Any:
    numbers = _operands(ev, values)
    if is_gap(numbers):
        return numbers
    unit, total = None, Decimal(1)
    for number in numbers:
        if isinstance(number, Quantity):
            if unit is not None:
                raise EvalError("UNIT_MISMATCH", "cannot multiply two quantities")
            unit, number = number.unit, number.value
        total *= number
    return Quantity(total, unit) if unit else total


@op("div", "math", "Quotient `a / b` (exact decimal). Two quantities of one dimension give a plain ratio.",
    min_args=2, max_args=2, example="{div: [$input.ram, $input.cpu]}")
def _div(ev: Evaluator, a: Any, b: Any) -> Any:
    numbers = _operands(ev, (a, b))
    if is_gap(numbers):
        return numbers
    left, right = numbers
    if isinstance(left, Quantity) and isinstance(right, Quantity):
        left, right = ev.same_unit(left, right)
        left, right, unit = left.value, right.value, None
    elif isinstance(right, Quantity):
        raise EvalError("UNIT_MISMATCH", "cannot divide a number by a quantity")
    elif isinstance(left, Quantity):
        left, unit = left.value, left.unit
    else:
        unit = None
    if right == 0:
        raise EvalError("DIVISION_BY_ZERO", "division by zero")
    result = left / right
    return Quantity(result, unit) if unit else result


OPS["ratio"] = Op("ratio", "math", "Ratio of two values (alias of `div`).", _div, "list", 2, 2,
                  example="{ratio: [$input.ram, $input.cpu]}")


@op("mod", "math", "Remainder of `a / b` (sign of the dividend).", min_args=2, max_args=2,
    example="{eq: [{mod: [$input.ram, 4]}, 0]}")
def _mod(ev: Evaluator, a: Any, b: Any) -> Any:
    numbers = _operands(ev, (a, b))
    if is_gap(numbers):
        return numbers
    left, right = ev.same_unit(*numbers)
    unit = left.unit if isinstance(left, Quantity) else None
    if unit:
        left, right = left.value, right.value
    if right == 0:
        raise EvalError("DIVISION_BY_ZERO", "modulo by zero")
    result = left % right
    return Quantity(result, unit) if unit else result


@op("neg", "math", "Negation.", form="unary", example="{neg: $input.offset}")
def _neg(ev: Evaluator, value: Any) -> Any:
    number = ev.operand(value)
    if is_gap(number):
        return number
    return Quantity(-number.value, number.unit) if isinstance(number, Quantity) else -number


@op("abs", "math", "Absolute value.", form="unary", example="{abs: {sub: [$input.ram, $existing.ram]}}")
def _abs(ev: Evaluator, value: Any) -> Any:
    number = ev.operand(value)
    if is_gap(number):
        return number
    return Quantity(abs(number.value), number.unit) if isinstance(number, Quantity) else abs(number)


@op("round", "math",
    "Rounding with an explicit mode (half_up, half_even, half_down, up, down, ceiling, floor) to `digits` or to a multiple of `step`.",
    form="named", lazy=True,
    params={"value": "expr", "digits": "const?", "step": "expr?", "mode": "const?"},
    example="{round: {value: $input.size, step: 10, mode: ceiling}}")
def _round(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    value = ev.eval(arg["value"], loc)
    step = ev.eval(arg.get("step"), loc)
    gaps = [g for g in (value, step) if is_gap(g)]
    if gaps:
        return Gap.merge(gaps)
    number = ev.operand(value)
    if is_gap(number):
        return number
    mode = str(arg.get("mode", "half_up"))
    unit = number.unit if isinstance(number, Quantity) else None
    raw = number.value if unit else number
    if step is not None:
        step_value = ev.operand(step)
        if isinstance(step_value, Quantity):
            if not unit:
                raise EvalError("UNIT_MISMATCH", "a quantity step needs a quantity value")
            step_value = ev.services.units.convert(step_value, unit).value
        result = round_decimal(raw, step=step_value, mode=mode)
    else:
        result = round_decimal(raw, digits=int(arg.get("digits", 0)), mode=mode)
    return Quantity(result, unit) if unit else result


def _numbers_of(ev: Evaluator, arg: Any, loc: Mapping | None) -> list | Gap:
    values = _listy(arg) if loc is None else _map(ev, {**arg, "value": arg.get("value", f"${arg.get('as') or 'item'}")}, loc)
    if is_gap(values):
        return values
    gaps = [v for v in values if is_gap(v)]
    if gaps:
        return Gap.merge(gaps)
    return _operands(ev, values)


_AGG = {**_BINDER, "value": "bound?", "where": "bound?"}


@op("sum", "aggregation", "Sum of a list (0 for an empty list). One unavailable element makes the sum unavailable.",
    form="flex", params=_AGG, example="{sum: {over: $input.disks, as: d, value: $d.size}}")
def _sum(ev: Evaluator, arg: Any, loc: Mapping | None = None) -> Any:
    numbers = _numbers_of(ev, arg, loc)
    if is_gap(numbers):
        return numbers
    if not numbers:
        return Decimal(0)
    total = numbers[0]
    for number in numbers[1:]:
        total = _add2(ev, total, number)
    return total


def _extreme(name: str, doc: str, pick_max: bool) -> None:
    @op(name, "aggregation", doc, form="flex", params=_AGG,
        example=f"{{{name}: {{over: $input.disks, as: d, value: $d.size}}}}")
    def _fn(ev: Evaluator, arg: Any, loc: Mapping | None = None) -> Any:
        numbers = _numbers_of(ev, arg, loc)
        if is_gap(numbers):
            return numbers
        if not numbers:
            return None
        best = numbers[0]
        for number in numbers[1:]:
            cmp = ev.order(number, best)
            if (cmp > 0) if pick_max else (cmp < 0):
                best = number
        return best


_extreme("min", "Smallest element of a list (null for an empty list).", False)
_extreme("max", "Largest element of a list (null for an empty list).", True)


@op("avg", "aggregation",
    "Average with declared semantics: `weight` for a weighted mean and a mandatory `empty` policy (`null` or `zero`).",
    form="named", lazy=True, params={**_AGG, "weight": "bound?", "empty": "const"},
    example="{avg: {over: $input.nodes, as: n, value: $n.load, empty: \"null\"}}")
def _avg(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    numbers = _numbers_of(ev, arg, loc)
    if is_gap(numbers):
        return numbers
    if not numbers:
        return Decimal(0) if arg["empty"] == "zero" else None
    if "weight" in arg:
        weights = _numbers_of(ev, {**arg, "value": arg["weight"]}, loc)
        if is_gap(weights):
            return weights
        total_weight = sum(weights, Decimal(0))
        if total_weight == 0:
            raise EvalError("DIVISION_BY_ZERO", "weighted average with total weight 0")
        unit = numbers[0].unit if isinstance(numbers[0], Quantity) else None
        raw = [ev.services.units.convert(n, unit).value if unit else n for n in numbers]
        result = sum((v * w for v, w in zip(raw, weights)), Decimal(0)) / total_weight
        return Quantity(result, unit) if unit else result
    total = _sum(ev, numbers)
    if isinstance(total, Quantity):
        return Quantity(total.value / len(numbers), total.unit)
    return total / len(numbers)


# ── Strings ───────────────────────────────────────────────────────────────────

def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise EvalError("TYPE_MISMATCH", f"expected a string, got {type(value).__name__}")
    return value


def check_pattern(pattern: str) -> str | None:
    """Why a format pattern is refused, or ``None`` when it is acceptable.

    Only a bounded subset is allowed: no back-references, no look-around and
    no quantifier nested inside another quantifier (the classic source of
    catastrophic backtracking).
    """
    if len(pattern) > MAX_PATTERN_LENGTH:
        return f"pattern longer than {MAX_PATTERN_LENGTH} characters"
    try:
        from re import _parser as sre_parser  # Python >= 3.11
    except ImportError:  # pragma: no cover - older interpreters
        import sre_parse as sre_parser  # type: ignore[no-redef]
    try:
        tree = sre_parser.parse(pattern)
    except re.error as exc:
        return f"invalid pattern: {exc}"

    def walk(items: Any, in_repeat: bool) -> str | None:
        for opcode, argument in items:
            name = str(opcode)
            if name in ("GROUPREF", "GROUPREF_EXISTS", "ASSERT", "ASSERT_NOT"):
                return "back-references and look-around are not allowed"
            if name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
                low, high, body = argument
                unbounded = str(high) == "MAXREPEAT" or (isinstance(high, int) and high > 64)
                if in_repeat and unbounded:
                    return "nested unbounded repetition is not allowed"
                problem = walk(body, in_repeat or unbounded)
            elif name == "SUBPATTERN":
                problem = walk(argument[-1], in_repeat)
            elif name == "ATOMIC_GROUP":
                problem = walk(argument, in_repeat)
            elif name == "BRANCH":
                problem = next((p for p in (walk(branch, in_repeat) for branch in argument[1]) if p), None)
            else:
                problem = None
            if problem:
                return problem
        return None

    return walk(tree, False)


@lru_cache(maxsize=256)
def _compiled(pattern: str) -> re.Pattern:
    return re.compile(pattern)


@op("matches_format", "strings", "True when the string matches a format declared in the catalog (`formats`).",
    form="named", lazy=True, params={"value": "expr", "format": "const"},
    example="{matches_format: {value: $input.hostname, format: hostname}}")
def _matches_format(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    value = ev.eval(arg["value"], loc)
    if is_gap(value):
        return value
    if value is None:
        return Gap("empty")
    return text_matches_format(_text(value), ev.services.format(str(arg["format"])))


def text_matches_format(text: str, spec: Mapping[str, Any]) -> bool:
    if len(text) > int(spec.get("max_length", 1000)) or len(text) < int(spec.get("min_length", 0)):
        return False
    pattern = spec.get("pattern")
    return True if pattern is None else _compiled(str(pattern)).fullmatch(text) is not None


@op("starts_with", "strings", "Prefix test.", min_args=2, max_args=2,
    example="{starts_with: [$input.name, app-]}")
def _starts_with(ev: Evaluator, text: Any, prefix: Any) -> bool:
    return _text(text).startswith(_text(prefix))


@op("ends_with", "strings", "Suffix test.", min_args=2, max_args=2,
    example="{ends_with: [$input.fqdn, .example.test]}")
def _ends_with(ev: Evaluator, text: Any, suffix: Any) -> bool:
    return _text(text).endswith(_text(suffix))


@op("contains", "strings", "Substring test (for lists use `in`).", min_args=2, max_args=2,
    example="{contains: [$input.name, test]}")
def _contains(ev: Evaluator, text: Any, part: Any) -> bool:
    return _text(part) in _text(text)


@op("lower", "strings", "Lower-case form.", form="unary", example="{lower: $input.os}")
def _lower(ev: Evaluator, text: Any) -> str:
    return _text(text).lower()


@op("upper", "strings", "Upper-case form.", form="unary", example="{upper: $input.code}")
def _upper(ev: Evaluator, text: Any) -> str:
    return _text(text).upper()


@op("concat", "strings", "Join values into one string (bounded length).", min_args=1,
    example="{concat: [$input.prefix, \"-\", $input.index]}")
def _concat(ev: Evaluator, *values: Any) -> str:
    text = "".join(display(v) for v in values)
    if len(text) > MAX_STRING:
        raise EvalError("LIMIT_STRING", f"string longer than {MAX_STRING} characters")
    return text


def display(value: Any) -> str:
    """Human-readable text of a value for messages and string building."""
    if value is None:
        return ""
    if is_gap(value):
        return "?"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return str(plain_number(value))
    if isinstance(value, Quantity):
        return str(value)
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return ", ".join(display(v) for v in value)
    if isinstance(value, Mapping):
        if set(value) == {"value", "unit"}:   # a stored quantity
            return f"{display(value['value'])} {value['unit']}"
        return str(to_plain(value))
    return str(value)


# ── Units ─────────────────────────────────────────────────────────────────────

@op("qty", "units", "A quantity literal: `[amount, unit]`.", min_args=2, max_args=2,
    example="{qty: [16, GiB]}")
def _qty(ev: Evaluator, amount: Any, unit: Any) -> Quantity:
    ev.services.units.dimension(str(unit))
    return Quantity(to_decimal(amount), str(unit))


@op("convert", "units", "Convert a quantity to another unit of the same dimension.", form="named",
    lazy=True, params={"value": "expr", "to": "const"},
    example="{convert: {value: $input.disk, to: GiB}}")
def _convert(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    value = ev.eval(arg["value"], loc)
    if is_gap(value):
        return value
    if not isinstance(value, Quantity):
        raise EvalError("UNIT_MISMATCH", "`convert` needs a quantity")
    return ev.services.units.convert(value, str(arg["to"]))


@op("magnitude", "units", "The plain number of a quantity expressed in the given unit.", form="named",
    lazy=True, params={"value": "expr", "unit": "const"},
    example="{magnitude: {value: $input.ram, unit: GiB}}")
def _magnitude(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    converted = _convert(ev, {"value": arg["value"], "to": arg["unit"]}, loc)
    return converted if is_gap(converted) else converted.value


# ── Dates and windows ─────────────────────────────────────────────────────────

def _calendar(ev: Evaluator, name: Any) -> Calendar | None:
    if name is None:
        return None
    if name not in ev.services.calendars:
        raise EvalError("UNKNOWN_CALENDAR", f"unknown calendar '{name}'")
    return ev.services.calendars[name]


@op("date", "dates", "Parse an ISO date or date-time.", form="unary", example="{date: \"2031-01-01\"}")
def _date(ev: Evaluator, value: Any) -> Any:
    return parse_instant(value)


@op("evaluation_date", "dates", "The frozen date of this evaluation (never the system clock).",
    form="unary", lazy=True, example="{evaluation_date: null}")
def _evaluation_date(ev: Evaluator, arg: Any, loc: Mapping) -> Any:
    at = ev.services.evaluation_date
    return at if at is not None else Gap("missing", "context.evaluation_date")


@op("event_date", "dates", "Confirmed date of a lifecycle event; unavailable while it is missing or unconfirmed.",
    form="unary", lazy=True, example="{event_date: provisioning_completed}")
def _event_date(ev: Evaluator, arg: Any, loc: Mapping) -> Any:
    return event_instant(ev.services.events, str(arg))


@op("date_add", "dates",
    "Add a duration. Units: minutes, hours (elapsed), days, weeks, calendar_months, years, business_days (needs `calendar`).",
    form="named", lazy=True,
    params={"date": "expr", "amount": "expr", "unit": "const", "calendar": "const?"},
    example="{date_add: {date: {event_date: order_confirmed}, amount: 10, unit: business_days, calendar: standard}}")
def _date_add(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    start = ev.eval(arg["date"], loc)
    amount = ev.eval(arg["amount"], loc)
    gaps = [g for g in (start, amount) if is_gap(g)]
    if gaps:
        return Gap.merge(gaps)
    if start is None or amount is None:
        return Gap("empty")
    return add_duration(parse_instant(start), amount, str(arg["unit"]), _calendar(ev, arg.get("calendar")))


@op("date_diff", "dates", "Duration from `from` to `to` in the given unit (whole units; hours/minutes exact).",
    form="named", lazy=True,
    params={"from": "expr", "to": "expr", "unit": "const", "calendar": "const?"},
    example="{date_diff: {from: {event_date: go_live}, to: {evaluation_date: null}, unit: calendar_months}}")
def _date_diff(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    start = ev.eval(arg["from"], loc)
    end = ev.eval(arg["to"], loc)
    gaps = [g for g in (start, end) if is_gap(g)]
    if gaps:
        return Gap.merge(gaps)
    if start is None or end is None:
        return Gap("empty")
    return diff_duration(parse_instant(start), parse_instant(end), str(arg["unit"]),
                         _calendar(ev, arg.get("calendar")))


@op("in_window", "dates",
    "Is an instant (default: the evaluation date) inside a declared window? Unavailable when a bound depends on a missing event.",
    form="named", lazy=True, params={"window": "const", "at": "expr?"},
    example="{in_window: {window: order_window_gen2}}")
def _in_window(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    at = ev.eval(arg["at"], loc) if "at" in arg else ev.services.evaluation_date
    if is_gap(at):
        return at
    if at is None:
        return Gap("missing", "context.evaluation_date")
    return window_contains(ev.services.window(str(arg["window"])), parse_instant(at),
                           ev.services.events, ev.services.calendars)


# ── Tables ────────────────────────────────────────────────────────────────────

def _key_matches(ev: Evaluator, cell: Any, value: Any) -> bool:
    if isinstance(cell, Mapping) and ("min" in cell or "max" in cell):
        low, high = cell.get("min"), cell.get("max")
        if low is not None:
            cmp = ev.order(value, low)
            if cmp < 0 or (cmp == 0 and not cell.get("min_inclusive", True)):
                return False
        if high is not None:
            cmp = ev.order(value, high)
            if cmp > 0 or (cmp == 0 and not cell.get("max_inclusive", True)):
                return False
        return True
    if isinstance(cell, (list, tuple)):
        return ev.contains(cell, value)
    if cell == "*":
        return True
    return ev.equal(cell, value)


def table_rows(ev: Evaluator, table: Mapping[str, Any], keys: Mapping[str, Any]) -> list:
    """Rows of a table matching the given key values (all of them)."""
    rows = []
    for row in table.get("rows") or ():
        ev.budget.tick()
        if all(name in row and _key_matches(ev, row[name], value) for name, value in keys.items()):
            rows.append(row)
    return rows


def pick_row(rows: list, table_id: str) -> Any:
    """The one matching row; null for none; ambiguous unless priorities decide."""
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0]
    priorities = [row.get("priority") for row in rows]
    if all(p is not None for p in priorities):
        best = max(priorities)
        winners = [row for row in rows if row.get("priority") == best]
        if len(winners) == 1:
            return winners[0]
    return Gap("ambiguous", f"catalog.tables.{table_id}",
               f"{len(rows)} rows of table '{table_id}' match and no priority decides")


@op("table_lookup", "tables",
    "The single table row matching the keys. No row → null; several rows without a deciding priority → ambiguous (never first match).",
    form="named", lazy=True, params={"table": "const", "keys": "exprmap", "field": "const?"},
    example="{table_lookup: {table: sizing, keys: {cpu: $input.cpu, os: $input.os}, field: ram_max}}")
def _table_lookup(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    table_id = str(arg["table"])
    keys = {name: ev.eval(node, loc) for name, node in arg["keys"].items()}
    gaps = [v for v in keys.values() if is_gap(v)]
    if gaps:
        return Gap.merge(gaps)
    if any(v is None for v in keys.values()):
        return Gap("empty")
    row = pick_row(table_rows(ev, ev.services.table(table_id), keys), table_id)
    if row is None or is_gap(row) or arg.get("field") is None:
        return row
    return ev.step(row, str(arg["field"]), f"catalog.tables.{table_id}.{arg['field']}")


@op("table_rows", "tables", "All table rows matching the given keys (keys may be partial).",
    form="named", lazy=True, params={"table": "const", "keys": "exprmap?"},
    example="{table_rows: {table: sizing, keys: {os: $input.os}}}")
def _table_rows(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    keys = {name: ev.eval(node, loc) for name, node in (arg.get("keys") or {}).items()}
    gaps = [v for v in keys.values() if is_gap(v)]
    if gaps:
        return Gap.merge(gaps)
    return table_rows(ev, ev.services.table(str(arg["table"])), keys)


# ── Relations and history ─────────────────────────────────────────────────────

@op("members", "relations",
    "Members of a group this configuration belongs to (trusted context), optionally only one role.",
    form="named", lazy=True, params={"group": "expr", "role": "const?"},
    example="{members: {group: $input.cluster, role: node}}")
def _members(ev: Evaluator, arg: Mapping, loc: Mapping) -> Any:
    group = ev.eval(arg["group"], loc)
    if is_gap(group):
        return group
    if group is None:
        return Gap("empty")
    return ev.services.members(str(group), arg.get("role"))


@op("changed", "history", "True when a field differs between the existing and the requested configuration.",
    form="unary", lazy=True, example="{changed: ram}")
def _changed(ev: Evaluator, arg: Any, loc: Mapping) -> Any:
    before = ev.ref(f"existing.{arg}", loc)
    after = ev.ref(f"input.{arg}", loc)
    if is_gap(before) and "missing" in before.kinds and ev.roots.get("existing") is None:
        return Gap("not_applicable", "existing", "there is no existing configuration")
    if is_gap(before) or is_gap(after):
        if is_gap(before) and is_gap(after):
            return before.kinds != after.kinds
        return True
    return not ev.equal(before, after)


@op("delta", "history", "Requested value minus existing value of a numeric field.", form="unary",
    lazy=True, example="{delta: ram}")
def _delta(ev: Evaluator, arg: Any, loc: Mapping) -> Any:
    if ev.roots.get("existing") is None:
        return Gap("not_applicable", "existing", "there is no existing configuration")
    after = ev.ref(f"input.{arg}", loc)
    before = ev.ref(f"existing.{arg}", loc)
    gaps = [g for g in (after, before) if is_gap(g)]
    return Gap.merge(gaps) if gaps else _sub(ev, after, before)


# ── Validation ────────────────────────────────────────────────────────────────

Problem = tuple[str, str, tuple]          # (code, message, path inside the expression)
Reference = tuple[str, str, tuple]        # (kind, id, path) — checked against the catalog later

_REF_OPS = {"param": "parameters", "def": "definitions"}
_CONST_REFS = {("in_window", "window"): "windows", ("matches_format", "format"): "formats",
               ("table_lookup", "table"): "tables", ("table_rows", "table"): "tables",
               ("date_add", "calendar"): "calendars", ("date_diff", "calendar"): "calendars",
               ("convert", "to"): "units", ("magnitude", "unit"): "units",
               ("dimension", "dimension"): "dimensions"}


def check_expr(node: Any, known_vars: Iterable[str] = (), path: tuple = ()) -> tuple[list[Problem], list[Reference]]:
    """Statically validate an expression. Returns problems and catalog references."""
    problems: list[Problem] = []
    references: list[Reference] = []
    counter = [0]

    def visit(item: Any, where: tuple, names: frozenset, depth: int) -> None:
        counter[0] += 1
        if counter[0] > MAX_EXPR_NODES:
            if counter[0] == MAX_EXPR_NODES + 1:
                problems.append(("EXPR_TOO_LARGE", f"expression has more than {MAX_EXPR_NODES} nodes", where))
            return
        if depth > MAX_EXPR_DEPTH:
            problems.append(("EXPR_TOO_DEEP", f"expression nested deeper than {MAX_EXPR_DEPTH}", where))
            return
        if isinstance(item, str):
            if item.startswith("$") and not item.startswith("$$"):
                check_ref(item[1:], where, names)
            return
        if isinstance(item, (list, tuple)):
            for index, child in enumerate(item):
                visit(child, where + (index,), names, depth + 1)
            return
        if not isinstance(item, Mapping):
            return
        if len(item) != 1:
            problems.append(("INVALID_EXPRESSION",
                             "a mapping inside an expression must have exactly one key, the operator "
                             f"(found {sorted(map(str, item))}); wrap plain data in `literal`", where))
            return
        (name, arg), = item.items()
        if name == "expr":
            try:
                visit(parse_infix(arg), where + ("expr",), names, depth + 1)
            except EvalError as exc:
                problems.append((exc.code, exc.message, where + ("expr",)))
            return
        spec = OPS.get(name)
        if spec is None:
            problems.append(("UNKNOWN_OPERATOR", f"unknown operator '{name}'", where + (name,)))
            return
        here = where + (name,)
        if name in ("ref",):
            check_ref(str(arg), here, names)
        elif name in _REF_OPS:
            references.append((_REF_OPS[name], str(arg), here))
        elif name in ("literal", "evaluation_date"):
            pass
        elif name in ("event_date",):
            references.append(("events", str(arg), here))
        elif name in ("changed", "delta"):
            if not isinstance(arg, str):
                problems.append(("INVALID_ARGUMENT", f"`{name}` needs a field path", here))
        elif name == "object":
            if not isinstance(arg, Mapping):
                problems.append(("INVALID_ARGUMENT", "`object` needs a mapping", here))
            else:
                for key, child in arg.items():
                    visit(child, here + (key,), names, depth + 1)
        elif spec.form == "named" or (spec.form == "flex" and _is_named(arg)):
            check_named(spec, arg, here, names, depth)
        elif spec.form in ("unary", "flex"):
            visit(arg, here, names, depth + 1)
        else:
            items = list(arg) if isinstance(arg, (list, tuple)) else [arg]
            if len(items) < spec.min_args or (spec.max_args is not None and len(items) > spec.max_args):
                want = (f"{spec.min_args}" if spec.max_args == spec.min_args
                        else f"{spec.min_args}..{spec.max_args if spec.max_args is not None else 'n'}")
                problems.append(("INVALID_ARGUMENT", f"`{name}` takes {want} operands, got {len(items)}", here))
            for index, child in enumerate(items):
                visit(child, here + (index,), names, depth + 1)

    def check_named(spec: Op, arg: Any, here: tuple, names: frozenset, depth: int) -> None:
        if not isinstance(arg, Mapping):
            problems.append(("INVALID_ARGUMENT", f"`{spec.name}` needs a mapping of named arguments", here))
            return
        for key in arg:
            if key not in spec.params:
                problems.append(("INVALID_ARGUMENT",
                                 f"`{spec.name}` has no argument '{key}' (known: {', '.join(spec.params)})",
                                 here + (key,)))
        inner = names
        if "as" in spec.params or spec.name in ("filter", "map"):
            bound = str(arg.get("as") or "item")
            inner = names | {bound, f"{bound}_index"}
        if spec.name == "let" and isinstance(arg.get("vars"), Mapping):
            for var, child in arg["vars"].items():
                visit(child, here + ("vars", var), inner, depth + 1)
                inner = inner | {str(var)}
        for key, kind in spec.params.items():
            optional = kind.endswith("?")
            kind = kind.rstrip("?")
            if key not in arg:
                if not optional:
                    problems.append(("INVALID_ARGUMENT", f"`{spec.name}` needs the argument '{key}'", here))
                continue
            value = arg[key]
            if kind == "expr":
                visit(value, here + (key,), names, depth + 1)
            elif kind == "bound":
                visit(value, here + (key,), inner, depth + 1)
            elif kind == "exprmap":
                if not isinstance(value, Mapping):
                    problems.append(("INVALID_ARGUMENT", f"'{key}' must be a mapping", here + (key,)))
                else:
                    for sub, child in value.items():
                        visit(child, here + (key, sub), names, depth + 1)
            elif kind == "name":
                if not isinstance(value, str) or not value.isidentifier() or value in NAMESPACES:
                    problems.append(("INVALID_ARGUMENT", f"'{key}' must be a variable name", here + (key,)))
            elif kind == "const":
                if isinstance(value, (Mapping, list)):
                    problems.append(("INVALID_ARGUMENT", f"'{key}' must be a constant", here + (key,)))
                elif (spec.name, key) in _CONST_REFS:
                    references.append((_CONST_REFS[(spec.name, key)], str(value), here + (key,)))
        if spec.name == "avg" and arg.get("empty") not in ("null", "zero"):
            problems.append(("INVALID_ARGUMENT", "`avg` needs `empty: \"null\"` or `empty: zero`", here))
        if spec.name == "round" and "mode" in arg:
            from .values import ROUNDING_MODES
            if arg["mode"] not in ROUNDING_MODES:
                problems.append(("INVALID_ARGUMENT", f"unknown rounding mode '{arg['mode']}'", here + ("mode",)))
        if spec.name in ("date_add", "date_diff"):
            from .timecalc import DURATION_UNITS
            if arg.get("unit") not in DURATION_UNITS:
                problems.append(("INVALID_ARGUMENT", f"unknown duration unit '{arg.get('unit')}'", here + ("unit",)))
        if spec.name == "lookup" and isinstance(arg.get("section"), str):
            references.append(("section", arg["section"], here + ("section",)))

    def check_ref(text: str, where: tuple, names: frozenset) -> None:
        parts = split_path(text)
        if not parts:
            problems.append(("INVALID_REFERENCE", "empty reference", where))
        elif parts[0] not in names and parts[0] not in NAMESPACES:
            problems.append(("INVALID_REFERENCE",
                             f"'${text}': unknown namespace or variable '{parts[0]}' "
                             f"(namespaces: {', '.join(NAMESPACES)})", where))

    visit(node, tuple(path), frozenset(known_vars), 0)
    return problems, references


def collect_refs(node: Any) -> set[str]:
    """Every ``$path`` an expression reads (binder variables included)."""
    found: set[str] = set()

    def visit(item: Any) -> None:
        if isinstance(item, str):
            if item.startswith("$") and not item.startswith("$$"):
                found.add(item[1:])
        elif isinstance(item, Mapping):
            for key, child in item.items():
                if key == "ref" and isinstance(child, str):
                    found.add(child)
                elif key in ("changed", "delta") and isinstance(child, str):
                    found.add(f"input.{child}")
                    found.add(f"existing.{child}")
                elif key == "expr" and isinstance(child, str):
                    try:
                        visit(parse_infix(child))
                    except EvalError:
                        pass
                elif key == "literal":
                    continue
                else:
                    visit(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                visit(child)

    visit(node)
    return found


def collect_ops(node: Any, name: str) -> list[Any]:
    """Arguments of every use of operator ``name`` inside an expression."""
    found: list[Any] = []

    def visit(item: Any) -> None:
        if isinstance(item, Mapping):
            for key, child in item.items():
                if key == name:
                    found.append(child)
                if key == "expr" and isinstance(child, str):
                    try:
                        visit(parse_infix(child))
                    except EvalError:
                        pass
                elif key != "literal":
                    visit(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                visit(child)

    visit(node)
    return found


# ── Infix short form ──────────────────────────────────────────────────────────

_BIN = {ast.Add: "add", ast.Sub: "sub", ast.Mult: "mul", ast.Div: "div", ast.Mod: "mod"}
_CMP = {ast.Eq: "eq", ast.NotEq: "ne", ast.Lt: "lt", ast.LtE: "le", ast.Gt: "gt", ast.GtE: "ge",
        ast.In: "in", ast.NotIn: "not_in"}
_CONSTANTS = {"true": True, "false": False, "null": None, "True": True, "False": False, "None": None}


@lru_cache(maxsize=1024)
def parse_infix(text: Any) -> Any:
    """Translate ``"input.ram <= 4 * input.cpu"`` into an expression node tree.

    Python's parser is used for the grammar only; the result is plain operator
    data that goes through the same validation and evaluation as YAML nodes.
    Names are references (``input.ram`` ≡ ``$input.ram``), calls are operators
    (``sum(input.sizes)``), ``and``/``or``/``not`` map to ``all``/``any``/``not``.
    """
    if not isinstance(text, str):
        raise EvalError("INVALID_EXPRESSION", "`expr` needs a string")
    if len(text) > MAX_INFIX_LENGTH:
        raise EvalError("EXPR_TOO_LARGE", f"infix expression longer than {MAX_INFIX_LENGTH} characters")
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except SyntaxError as exc:
        raise EvalError("INVALID_EXPRESSION", f"cannot parse the infix expression: {exc.msg}") from exc
    except (ValueError, RecursionError, MemoryError) as exc:   # NUL bytes, absurd nesting
        raise EvalError("INVALID_EXPRESSION", "cannot parse the infix expression") from exc
    try:
        return _from_ast(tree.body)
    except RecursionError as exc:
        raise EvalError("EXPR_TOO_DEEP", "infix expression nested too deeply") from exc


def _ref_path(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _ref_path(node.value)
        return f"{base}.{node.attr}" if base else None
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        base = _ref_path(node.value)
        key = node.slice.value
        if base and isinstance(key, int):
            return f"{base}[{key}]"
        if base and isinstance(key, str):
            return f"{base}.{key}"
    return None


def _from_ast(node: ast.AST) -> Any:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, float):
            return to_decimal(node.value)
        if isinstance(node.value, str) and node.value.startswith("$"):
            return "$" + node.value
        if node.value is None or isinstance(node.value, (bool, int, str)):
            return node.value
        raise EvalError("INVALID_EXPRESSION", f"unsupported literal {node.value!r}")
    if isinstance(node, ast.Name) and node.id in _CONSTANTS:
        return _CONSTANTS[node.id]
    path = _ref_path(node)
    if path is not None:
        return f"${path}"
    if isinstance(node, ast.BoolOp):
        return {"all" if isinstance(node.op, ast.And) else "any": [_from_ast(v) for v in node.values]}
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            return {"not": _from_ast(node.operand)}
        if isinstance(node.op, ast.USub):
            inner = _from_ast(node.operand)
            return -inner if is_number(inner) else {"neg": inner}
        if isinstance(node.op, ast.UAdd):
            return _from_ast(node.operand)
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        return {_BIN[type(node.op)]: [_from_ast(node.left), _from_ast(node.right)]}
    if isinstance(node, ast.Compare):
        parts, left = [], _from_ast(node.left)
        for operator, comparator in zip(node.ops, node.comparators):
            if type(operator) not in _CMP:
                raise EvalError("INVALID_EXPRESSION", f"operator {type(operator).__name__} is not supported")
            right = _from_ast(comparator)
            parts.append({_CMP[type(operator)]: [left, right]})
            left = right
        return parts[0] if len(parts) == 1 else {"all": parts}
    if isinstance(node, ast.IfExp):
        return {"if": {"when": _from_ast(node.test), "then": _from_ast(node.body),
                       "else": _from_ast(node.orelse)}}
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_from_ast(e) for e in node.elts]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        name = node.func.id
        if name not in OPS:
            raise EvalError("UNKNOWN_OPERATOR", f"unknown operator '{name}'")
        if any(kw.arg is None for kw in node.keywords) or any(isinstance(a, ast.Starred) for a in node.args):
            raise EvalError("INVALID_EXPRESSION", f"`{name}`: argument unpacking is not supported")
        if node.keywords:
            if node.args:
                raise EvalError("INVALID_EXPRESSION", f"`{name}`: mix of positional and named arguments")
            return {name: {kw.arg: _from_ast(kw.value) for kw in node.keywords if kw.arg}}
        args = [_from_ast(a) for a in node.args]
        spec = OPS[name]
        if spec.form in ("unary", "flex") or (spec.lazy and spec.form == "unary"):
            return {name: args[0] if len(args) == 1 else args}
        return {name: args}
    raise EvalError("INVALID_EXPRESSION", f"'{type(node).__name__}' is not part of the expression language")


def expand_infix(node: Any) -> Any:
    """Replace every ``{expr: "..."}`` by its parsed node tree (deep)."""
    if isinstance(node, Mapping):
        if len(node) == 1 and "expr" in node:
            return expand_infix(parse_infix(node["expr"]))
        return {key: (child if key == "literal" else expand_infix(child)) for key, child in node.items()}
    if isinstance(node, (list, tuple)):
        return [expand_infix(child) for child in node]
    return node


# ── Message templates ─────────────────────────────────────────────────────────

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_.\[\]]*)(?::([^{}]{0,12}))?\}")
_FORMAT_SPEC = re.compile(r"^(?:[<>^]?\d{0,3})?(?:\.\d{1,2})?[dfs]?$")


def check_message(template: str) -> str | None:
    """Reject format specs outside the small supported subset."""
    for match in _PLACEHOLDER.finditer(template):
        spec = match.group(2)
        if spec and not _FORMAT_SPEC.match(spec):
            return f"unsupported format '{spec}' in placeholder '{match.group(0)}'"
    return None


def render_message(template: str, ev: Evaluator, loc: Mapping[str, Any]) -> str:
    """Fill ``{name}`` / ``{input.path:.1f}`` placeholders from the rule scope.

    A placeholder that cannot be resolved is rendered as ``?`` — a message can
    never fail an evaluation.
    """
    def replace(match: re.Match) -> str:
        name, spec = match.group(1), match.group(2)
        try:
            value = ev.ref(name, loc)
        except EvalError:
            return "?"
        if is_gap(value):
            return "?"
        if spec:
            try:
                if isinstance(value, Quantity):
                    return f"{format(value.value, spec)} {value.unit}"
                if is_number(value):
                    number = to_decimal(value)
                    return format(int(number) if spec.endswith("d") else number, spec)
                return format(display(value), spec)
            except (ValueError, TypeError):
                return display(value)
        return display(value)

    return _PLACEHOLDER.sub(replace, template)[:MAX_STRING]
