"""Time model: frozen evaluation time, calendars, durations and windows.

Rules never ask the system clock. Every evaluation carries one explicit
``evaluation_date``; windows are compared against it (or against another
explicitly named instant).

Semantics (documented in ``docs/catalog/units-and-time.md``):

* A plain date as a bound means the start of that day (00:00, naive UTC).
* ``from`` is inclusive and ``until`` exclusive unless the window says otherwise.
* ``days`` are calendar days, ``calendar_months`` keep the day of month and
  clamp to the last day of a shorter month, ``business_days`` need a calendar,
  ``hours``/``minutes`` are elapsed time.
* A bound relative to an event is unavailable while the event has no date or
  the date is not confirmed — the engine never guesses a start.
"""
from __future__ import annotations

import calendar as _calendar
import datetime as dt
from decimal import Decimal
from typing import Any, Mapping

from .diagnostics import EvalError
from .values import Gap, is_gap, to_decimal

DURATION_UNITS = (
    "minutes", "hours", "days", "weeks", "calendar_months", "years", "business_days",
)
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
WINDOW_PURPOSES = (
    "marketing", "new_order", "change", "support", "operation", "price", "service", "other",
)


def parse_instant(value: Any) -> dt.date | dt.datetime:
    """Accept ``date``/``datetime`` objects and ISO-8601 strings."""
    if isinstance(value, dt.datetime):
        return _naive(value)
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            if len(text) <= 10:
                return dt.date.fromisoformat(text)
            return _naive(dt.datetime.fromisoformat(text.replace("Z", "+00:00")))
        except ValueError as exc:
            raise EvalError("INVALID_DATE", f"'{value}' is not an ISO date") from exc
    raise EvalError("INVALID_DATE", f"{type(value).__name__} is not a date")


def _naive(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is not None:
        value = value.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return value


def as_datetime(value: dt.date | dt.datetime) -> dt.datetime:
    if isinstance(value, dt.datetime):
        return value
    return dt.datetime(value.year, value.month, value.day)


def compare(left: dt.date | dt.datetime, right: dt.date | dt.datetime) -> int:
    a, b = as_datetime(left), as_datetime(right)
    return (a > b) - (a < b)


class Calendar:
    """Working-day calendar: weekdays plus explicit non-working dates."""

    def __init__(self, spec: Mapping[str, Any]) -> None:
        days = spec["working_days"] if "working_days" in spec else WEEKDAYS[:5]
        self._weekdays = {WEEKDAYS.index(d) for d in days}
        self._holidays = {parse_instant(h) for h in spec.get("holidays") or ()}
        if not self._weekdays:
            raise EvalError("INVALID_CALENDAR", "a calendar needs at least one working day")

    def is_working_day(self, day: dt.date) -> bool:
        return day.weekday() in self._weekdays and day not in self._holidays

    def add_business_days(self, start: dt.date, amount: int) -> dt.date:
        step = 1 if amount >= 0 else -1
        day, left = start, abs(amount)
        guard = 0
        while left:
            day += dt.timedelta(days=step)
            guard += 1
            if guard > 40000:
                raise EvalError("LIMIT_CALENDAR", "business-day calculation exceeds the supported range")
            if self.is_working_day(day):
                left -= 1
        return day

    def business_days_between(self, start: dt.date, end: dt.date) -> int:
        """Working days in ``(start, end]`` (negative when ``end`` is earlier)."""
        if end < start:
            return -self.business_days_between(end, start)
        if (end - start).days > 40000:
            raise EvalError("LIMIT_CALENDAR", "business-day calculation exceeds the supported range")
        count, day = 0, start
        while day < end:
            day += dt.timedelta(days=1)
            count += self.is_working_day(day)
        return count


def add_months(day: dt.date | dt.datetime, months: int) -> dt.date | dt.datetime:
    index = day.year * 12 + (day.month - 1) + months
    year, month = divmod(index, 12)
    last = _calendar.monthrange(year, month + 1)[1]
    return day.replace(year=year, month=month + 1, day=min(day.day, last))


def add_duration(start: dt.date | dt.datetime, amount: Any, unit: str,
                 calendar: Calendar | None = None) -> dt.date | dt.datetime:
    number = to_decimal(amount)
    if unit in ("minutes", "hours"):
        seconds = number * (60 if unit == "minutes" else 3600)
        return as_datetime(start) + dt.timedelta(seconds=float(seconds))
    if number != number.to_integral_value():
        raise EvalError("INVALID_DURATION", f"'{unit}' needs a whole number, got {number}")
    whole = int(number)
    if unit == "days":
        return start + dt.timedelta(days=whole)
    if unit == "weeks":
        return start + dt.timedelta(weeks=whole)
    if unit == "calendar_months":
        return add_months(start, whole)
    if unit == "years":
        return add_months(start, whole * 12)
    if unit == "business_days":
        if calendar is None:
            raise EvalError("CALENDAR_REQUIRED", "business_days need a calendar")
        day = start.date() if isinstance(start, dt.datetime) else start
        return calendar.add_business_days(day, whole)
    raise EvalError("UNKNOWN_DURATION_UNIT", f"unknown duration unit '{unit}'")


def diff_duration(start: dt.date | dt.datetime, end: dt.date | dt.datetime, unit: str,
                  calendar: Calendar | None = None) -> Decimal | int:
    if unit in ("minutes", "hours"):
        seconds = Decimal(int((as_datetime(end) - as_datetime(start)).total_seconds()))
        return seconds / (60 if unit == "minutes" else 3600)
    a = start.date() if isinstance(start, dt.datetime) else start
    b = end.date() if isinstance(end, dt.datetime) else end
    if unit == "days":
        return (b - a).days
    if unit == "weeks":
        return int((b - a).days / 7)   # whole weeks, truncated towards zero like months
    if unit in ("calendar_months", "years"):
        months = (b.year - a.year) * 12 + (b.month - a.month)
        if months > 0 and add_months(a, months) > b:
            months -= 1
        elif months < 0 and add_months(a, months) < b:
            months += 1
        return months if unit == "calendar_months" else int(months / 12)
    if unit == "business_days":
        if calendar is None:
            raise EvalError("CALENDAR_REQUIRED", "business_days need a calendar")
        return calendar.business_days_between(a, b)
    raise EvalError("UNKNOWN_DURATION_UNIT", f"unknown duration unit '{unit}'")


def event_instant(events: Mapping[str, Any] | None, event_id: str) -> dt.date | dt.datetime | Gap:
    """Confirmed date of an event, or a gap that names the missing basis."""
    path = f"context.events.{event_id}"
    record = (events or {}).get(event_id)
    if record is None:
        return Gap("missing", path, f"event '{event_id}' has not happened")
    if isinstance(record, Mapping):
        at = record.get("at")
        if at is None:
            return Gap("missing", path, f"event '{event_id}' has no date")
        if not record.get("confirmed", False):
            return Gap("unknown", path, f"the date of event '{event_id}' is not confirmed")
        return parse_instant(at)
    return parse_instant(record)  # shorthand: a bare date is a confirmed date


def resolve_bound(bound: Any, events: Mapping[str, Any] | None,
                  calendars: Mapping[str, Calendar]) -> dt.date | dt.datetime | Gap | None:
    """A window bound: ``None`` (open), a date, or ``{event, offset}``."""
    if bound is None:
        return None
    if isinstance(bound, Mapping):
        base = event_instant(events, str(bound["event"]))
        if is_gap(base):
            return base
        offset = bound.get("offset")
        if not offset:
            return base
        calendar = calendars.get(offset["calendar"]) if offset.get("calendar") else None
        return add_duration(base, offset["amount"], offset["unit"], calendar)
    return parse_instant(bound)


def window_contains(window: Mapping[str, Any], at: dt.date | dt.datetime,
                    events: Mapping[str, Any] | None,
                    calendars: Mapping[str, Calendar]) -> bool | Gap:
    """Is ``at`` inside the window? A gap when a bound has no basis."""
    start = resolve_bound(window.get("from"), events, calendars)
    end = resolve_bound(window.get("until"), events, calendars)
    gaps = [b for b in (start, end) if is_gap(b)]
    inside = True
    if start is not None and not is_gap(start):
        cmp = compare(at, start)
        inside = cmp > 0 or (cmp == 0 and window.get("from_inclusive", True))
    if inside and end is not None and not is_gap(end):
        cmp = compare(at, end)
        inside = cmp < 0 or (cmp == 0 and window.get("until_inclusive", False))
    if not inside:
        return False  # one known bound already excludes the instant
    if gaps:
        return Gap.merge(gaps)
    return True
