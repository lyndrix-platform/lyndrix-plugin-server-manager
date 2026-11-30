"""Value model: the four "no value" states, decimals, quantities with units.

A catalog must tell apart a value that is **missing** (key absent), explicitly
**empty** (``null``), **unknown** and **not applicable**. Inside the engine all
of them except "empty" travel as a :class:`Gap`; an explicit ``null`` stays
``None`` (it is a value: "nothing") and only becomes a gap when an operation
needs an actual operand.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import (
    ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_DOWN, ROUND_HALF_EVEN,
    ROUND_HALF_UP, ROUND_UP, Decimal, InvalidOperation,
)
from typing import Any, Iterable, Mapping

from .diagnostics import EvalError

STATE_KEY = "$state"
GAP_KINDS = ("missing", "empty", "unknown", "not_applicable", "ambiguous")
# States an input document may declare for a field via {"$state": ...}.
INPUT_STATES = ("unknown", "not_applicable")

ROUNDING_MODES = {
    "half_up": ROUND_HALF_UP,
    "half_even": ROUND_HALF_EVEN,
    "half_down": ROUND_HALF_DOWN,
    "up": ROUND_UP,            # away from zero
    "down": ROUND_DOWN,        # towards zero
    "ceiling": ROUND_CEILING,
    "floor": ROUND_FLOOR,
}


class Gap:
    """One or more unavailable operands: ``(kind, path, note)`` parts."""

    __slots__ = ("parts",)

    def __init__(self, kind: str, path: str = "", note: str = "") -> None:
        self.parts: frozenset[tuple[str, str, str]] = frozenset({(kind, path, note)})

    @classmethod
    def merge(cls, gaps: Iterable["Gap"]) -> "Gap":
        merged = cls.__new__(cls)
        parts: set[tuple[str, str, str]] = set()
        for gap in gaps:
            parts |= gap.parts
        merged.parts = frozenset(parts)
        return merged

    @property
    def kinds(self) -> set[str]:
        return {kind for kind, _, _ in self.parts}

    def paths(self, *kinds: str) -> list[str]:
        return sorted({p for k, p, _ in self.parts if p and (not kinds or k in kinds)})

    def notes(self) -> list[str]:
        return sorted({n for _, _, n in self.parts if n})

    def __repr__(self) -> str:
        return f"Gap({sorted(self.parts)})"

    def __bool__(self) -> bool:  # a gap is never usable as a truth value
        raise EvalError("GAP_AS_BOOLEAN", "an unavailable value was used as a boolean")


def is_gap(value: Any) -> bool:
    return isinstance(value, Gap)


@dataclass(frozen=True)
class Quantity:
    """A decimal amount with its original unit (never silently converted)."""

    value: Decimal
    unit: str

    def __str__(self) -> str:
        return f"{plain_number(self.value)} {self.unit}"


def to_decimal(value: Any) -> Decimal:
    """Exact conversion; floats go through ``repr`` so ``0.1`` stays ``0.1``."""
    if isinstance(value, bool):
        raise EvalError("TYPE_MISMATCH", "a boolean is not a number")
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        number = Decimal(repr(value))
    elif isinstance(value, str):
        try:
            number = Decimal(value.strip())
        except InvalidOperation as exc:
            raise EvalError("TYPE_MISMATCH", f"'{value}' is not a number") from exc
    else:
        raise EvalError("TYPE_MISMATCH", f"{type(value).__name__} is not a number")
    if not number.is_finite():
        raise EvalError("TYPE_MISMATCH", "infinite and NaN numbers are not supported")
    return number


def is_number(value: Any) -> bool:
    return isinstance(value, (int, Decimal, float)) and not isinstance(value, bool)


def plain_number(value: Decimal | int) -> int | str:
    """Integral decimals as ``int``; everything else as an exact string."""
    if isinstance(value, int):
        return value
    if value == value.to_integral_value():
        return int(value)
    return format(value.normalize(), "f")


def round_decimal(value: Decimal, *, digits: int = 0, step: Decimal | None = None,
                  mode: str = "half_up") -> Decimal:
    if mode not in ROUNDING_MODES:
        raise EvalError("UNKNOWN_ROUNDING", f"unknown rounding mode '{mode}'")
    rounding = ROUNDING_MODES[mode]
    if step is not None:
        if step <= 0:
            raise EvalError("INVALID_STEP", "a rounding step must be positive")
        return (value / step).quantize(Decimal(1), rounding=rounding) * step
    return value.quantize(Decimal(1).scaleb(-int(digits)), rounding=rounding)


class Units:
    """Unit registry of one catalog: ``id → (dimension, factor to base)``.

    Conversion exists only inside one dimension. Two units of different
    dimensions (say a virtual CPU and a physical core) are never comparable
    unless the catalog models both in the same dimension on purpose.
    """

    def __init__(self, definitions: Mapping[str, Mapping[str, Any]] | None = None) -> None:
        self._units: dict[str, tuple[str, Decimal]] = {}
        for unit_id, spec in (definitions or {}).items():
            self._units[unit_id] = (str(spec["dimension"]), to_decimal(spec.get("factor", 1)))

    def known(self, unit: str) -> bool:
        return unit in self._units

    def dimension(self, unit: str) -> str:
        if unit not in self._units:
            raise EvalError("UNKNOWN_UNIT", f"unit '{unit}' is not declared in the catalog")
        return self._units[unit][0]

    def convert(self, quantity: Quantity, unit: str) -> Quantity:
        if quantity.unit == unit:
            return quantity
        src_dim, src_factor = self._lookup(quantity.unit)
        dst_dim, dst_factor = self._lookup(unit)
        if src_dim != dst_dim:
            raise EvalError(
                "UNIT_MISMATCH",
                f"cannot convert {quantity.unit} ({src_dim}) to {unit} ({dst_dim})",
            )
        return Quantity(quantity.value * src_factor / dst_factor, unit)

    def _lookup(self, unit: str) -> tuple[str, Decimal]:
        if unit not in self._units:
            raise EvalError("UNKNOWN_UNIT", f"unit '{unit}' is not declared in the catalog")
        return self._units[unit]

    def parse(self, raw: Any, default_unit: str | None = None) -> Quantity:
        """``"16 GiB"``, ``{"value": 16, "unit": "GiB"}`` or a bare number."""
        if isinstance(raw, Quantity):
            quantity = raw
        elif isinstance(raw, Mapping) and "value" in raw and "unit" in raw:
            quantity = Quantity(to_decimal(raw["value"]), str(raw["unit"]))
        elif isinstance(raw, str) and " " in raw.strip():
            number, unit = raw.strip().rsplit(None, 1)
            quantity = Quantity(to_decimal(number), unit)
        elif default_unit is not None:
            quantity = Quantity(to_decimal(raw), default_unit)
        else:
            raise EvalError("TYPE_MISMATCH", f"'{raw}' is not a quantity with a unit")
        self._lookup(quantity.unit)
        return quantity


def to_plain(value: Any) -> Any:
    """JSON-ready, canonical form of any engine value (also used for hashing)."""
    if isinstance(value, Gap):
        kinds = value.kinds
        kind = next(k for k in ("ambiguous", "unknown", "missing", "empty", "not_applicable") if k in kinds)
        return {STATE_KEY: kind}
    if isinstance(value, Quantity):
        return {"value": plain_number(value.value), "unit": value.unit}
    if isinstance(value, Decimal):
        return plain_number(value)
    if isinstance(value, float):
        return plain_number(Decimal(repr(value)))
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_plain(v) for v in value]
    return value
