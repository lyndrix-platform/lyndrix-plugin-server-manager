"""Unit tests of the value model (gaps, decimals, quantities, units) and the time model."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from app.engine.diagnostics import EvalError
from app.engine.timecalc import (
    Calendar, add_duration, add_months, as_datetime, compare, diff_duration, event_instant, parse_instant,
    resolve_bound, window_contains,
)
from app.engine.values import (
    Gap, Quantity, Units, is_gap, is_number, plain_number, round_decimal, to_decimal, to_plain,
)

D = Decimal
d = dt.date
UTC_NOON = dt.datetime(2031, 6, 1, 12, 0, 0)


def raises_code(code, fn, *args, **kwargs):
    with pytest.raises(EvalError) as exc:
        fn(*args, **kwargs)
    assert exc.value.code == code


# ── values: gaps ──────────────────────────────────────────────────────────────


class TestGap:
    def test_merge_keeps_every_part(self):
        merged = Gap.merge([Gap("missing", "input.a", "no a"), Gap("unknown", "input.b")])
        assert merged.kinds == {"missing", "unknown"}
        assert merged.paths() == ["input.a", "input.b"]
        assert merged.notes() == ["no a"]

    def test_paths_can_be_filtered_by_kind(self):
        merged = Gap.merge([Gap("missing", "input.a"), Gap("unknown", "input.b")])
        assert merged.paths("missing") == ["input.a"]
        assert merged.paths("empty") == []

    def test_merge_of_the_same_gap_is_deduplicated(self):
        gap = Gap("missing", "input.a")
        assert len(Gap.merge([gap, gap]).parts) == 1

    def test_gap_without_path_is_not_listed(self):
        assert Gap("empty").paths() == []

    def test_a_gap_is_never_a_boolean(self):
        with pytest.raises(EvalError) as exc:
            if Gap("missing"):
                pass
        assert exc.value.code == "GAP_AS_BOOLEAN"

    def test_is_gap(self):
        assert is_gap(Gap("missing")) and not is_gap(None) and not is_gap(0) and not is_gap("")


# ── values: decimals and rounding ─────────────────────────────────────────────


class TestToDecimal:
    @pytest.mark.parametrize("raw, expected", [
        (1, D(1)), (D("1.50"), D("1.50")), (0.1, D("0.1")), (-2.5, D("-2.5")), ("  3.25 ", D("3.25")),
        ("1e3", D("1E+3")),
    ])
    def test_exact_conversions(self, raw, expected):
        assert to_decimal(raw) == expected

    def test_float_goes_through_repr_not_binary_expansion(self):
        assert to_decimal(0.1) + to_decimal(0.2) == to_decimal(0.3)
        assert str(to_decimal(0.1)) == "0.1"

    @pytest.mark.parametrize("raw", [True, False, "abc", "", "1 2", None, [1], {"a": 1}, "NaN", "Infinity", "-inf",
                                     float("nan"), float("inf"), D("NaN")])
    def test_non_numbers_are_type_mismatches(self, raw):
        raises_code("TYPE_MISMATCH", to_decimal, raw)

    def test_is_number_excludes_booleans(self):
        assert is_number(1) and is_number(D(1)) and is_number(1.5)
        assert not is_number(True) and not is_number("1") and not is_number(None)


class TestPlainNumber:
    @pytest.mark.parametrize("raw, expected", [
        (D("2.0"), 2), (D("1E+3"), 1000), (D("0.10"), "0.1"), (D("-3.500"), "-3.5"), (D("-0"), 0), (7, 7),
        (D("0.0000001"), "0.0000001"), (D("100"), 100), (D("12345678901234567890.5"), "12345678901234567890.5"),
    ])
    def test_integral_as_int_everything_else_exact_text(self, raw, expected):
        assert plain_number(raw) == expected
        assert type(plain_number(raw)) is type(expected)


class TestRoundDecimal:
    @pytest.mark.parametrize("mode, value, expected", [
        ("half_up", "0.5", 1), ("half_up", "-0.5", -1), ("half_even", "0.5", 0), ("half_even", "1.5", 2),
        ("half_even", "2.5", 2), ("half_down", "0.5", 0), ("half_down", "0.51", 1), ("up", "0.1", 1),
        ("up", "-0.1", -1), ("down", "0.9", 0), ("down", "-0.9", 0), ("ceiling", "0.1", 1), ("ceiling", "-0.9", 0),
        ("floor", "0.9", 0), ("floor", "-0.1", -1),
    ])
    def test_modes(self, mode, value, expected):
        assert round_decimal(D(value), mode=mode) == expected

    def test_digits_positive_and_negative(self):
        assert round_decimal(D("3.14159"), digits=2) == D("3.14")
        assert round_decimal(D("3.145"), digits=2) == D("3.15")
        assert round_decimal(D("1250"), digits=-2, mode="half_even") == D("1.2E+3")
        assert round_decimal(D("1250"), digits=-2) == D("1.3E+3")

    def test_step_rounding_and_exact_multiples(self):
        assert round_decimal(D("13"), step=D(5), mode="ceiling") == 15
        assert round_decimal(D("13"), step=D(5), mode="floor") == 10
        assert round_decimal(D("10"), step=D(5), mode="ceiling") == 10
        assert round_decimal(D("0.30"), step=D("0.25"), mode="half_up") == D("0.25")

    def test_invalid_mode_and_step(self):
        raises_code("UNKNOWN_ROUNDING", round_decimal, D(1), mode="nearest")
        raises_code("INVALID_STEP", round_decimal, D(1), step=D(0))
        raises_code("INVALID_STEP", round_decimal, D(1), step=D(-5))


# ── values: units and quantities ──────────────────────────────────────────────

UNITS = Units({
    "GiB": {"dimension": "data", "factor": 1073741824},
    "MiB": {"dimension": "data", "factor": 1048576},
    "GB": {"dimension": "data", "factor": 1000000000},
    "vcpu": {"dimension": "virtual-cpu"},
    "core": {"dimension": "physical-core", "factor": 1},
})


class TestUnitsParse:
    @pytest.mark.parametrize("raw, expected", [
        ("16 GiB", Quantity(D(16), "GiB")),
        ("  16   GiB  ", Quantity(D(16), "GiB")),
        ("1.5 GiB", Quantity(D("1.5"), "GiB")),
        ("-4 GiB", Quantity(D(-4), "GiB")),
        ("1e3 MiB", Quantity(D("1E+3"), "MiB")),
        ({"value": 16, "unit": "GiB"}, Quantity(D(16), "GiB")),
        ({"value": "2.5", "unit": "MiB"}, Quantity(D("2.5"), "MiB")),
        (Quantity(D(3), "GB"), Quantity(D(3), "GB")),
    ])
    def test_accepted_forms(self, raw, expected):
        assert UNITS.parse(raw) == expected

    def test_bare_number_needs_a_default_unit(self):
        assert UNITS.parse(8, "GiB") == Quantity(D(8), "GiB")
        assert UNITS.parse("8", "GiB") == Quantity(D(8), "GiB")
        assert UNITS.parse(D("0.5"), "vcpu") == Quantity(D("0.5"), "vcpu")
        raises_code("TYPE_MISMATCH", UNITS.parse, 8)

    def test_explicit_unit_wins_over_default(self):
        assert UNITS.parse("512 MiB", "GiB") == Quantity(D(512), "MiB")

    @pytest.mark.parametrize("raw", ["16GiB", "GiB", "16 GiB extra", True, None, [16, "GiB"], {"value": 16}, {"unit": "GiB"}])
    def test_rejected_forms(self, raw):
        with pytest.raises(EvalError) as exc:
            UNITS.parse(raw, "GiB" if raw in ({"value": 16}, True, None) else None)
        assert exc.value.code in {"TYPE_MISMATCH", "UNKNOWN_UNIT"}

    def test_undeclared_unit(self):
        raises_code("UNKNOWN_UNIT", UNITS.parse, "5 parsec")
        raises_code("UNKNOWN_UNIT", UNITS.parse, {"value": 5, "unit": "parsec"})
        raises_code("UNKNOWN_UNIT", UNITS.parse, 5, "parsec")


class TestUnitsConversion:
    def test_conversion_is_exact(self):
        assert UNITS.convert(Quantity(D(1), "GiB"), "MiB") == Quantity(D(1024), "MiB")
        assert UNITS.convert(Quantity(D(1), "MiB"), "GiB") == Quantity(D("0.0009765625"), "GiB")
        there = UNITS.convert(Quantity(D(7), "GiB"), "GB")
        assert UNITS.convert(there, "GiB") == Quantity(D(7), "GiB")

    def test_same_unit_is_returned_unchanged(self):
        quantity = Quantity(D("1.50"), "GiB")
        assert UNITS.convert(quantity, "GiB") is quantity

    def test_dimension_mismatch(self):
        raises_code("UNIT_MISMATCH", UNITS.convert, Quantity(D(1), "GiB"), "vcpu")
        raises_code("UNIT_MISMATCH", UNITS.convert, Quantity(D(1), "vcpu"), "core")

    def test_unknown_units_in_conversion(self):
        raises_code("UNKNOWN_UNIT", UNITS.convert, Quantity(D(1), "GiB"), "parsec")
        raises_code("UNKNOWN_UNIT", UNITS.convert, Quantity(D(1), "parsec"), "GiB")

    def test_known_and_dimension(self):
        assert UNITS.known("GiB") and not UNITS.known("parsec")
        assert UNITS.dimension("vcpu") == "virtual-cpu"
        raises_code("UNKNOWN_UNIT", UNITS.dimension, "parsec")

    def test_factor_defaults_to_one(self):
        assert UNITS.convert(Quantity(D(3), "core"), "core").value == 3

    def test_quantity_is_immutable_and_prints_plainly(self):
        quantity = Quantity(D("2.0"), "GiB")
        with pytest.raises(Exception):
            quantity.unit = "MiB"  # type: ignore[misc]
        assert str(quantity) == "2 GiB"
        assert str(Quantity(D("0.50"), "GiB")) == "0.5 GiB"


class TestToPlain:
    def test_quantity_keeps_its_original_unit(self):
        parsed = UNITS.parse("1024 MiB")
        assert to_plain(parsed) == {"value": 1024, "unit": "MiB"}       # not silently converted to 1 GiB
        assert to_plain(Quantity(D("1.50"), "GiB")) == {"value": "1.5", "unit": "GiB"}
        assert to_plain(Quantity(D("2.0"), "GiB")) == {"value": 2, "unit": "GiB"}

    def test_quantity_survives_a_parse_round_trip(self):
        original = Quantity(D("0.25"), "MiB")
        assert UNITS.parse(to_plain(original)) == original

    def test_scalars_dates_and_containers(self):
        assert to_plain(D("3.0")) == 3
        assert to_plain(0.1) == "0.1"
        assert to_plain(d(2031, 1, 2)) == "2031-01-02"
        assert to_plain(dt.datetime(2031, 1, 2, 3, 4, 5)) == "2031-01-02T03:04:05"
        assert to_plain({"a": (D("1.5"), {1, 2} and [3]), 5: None}) == {"a": ["1.5", [3]], "5": None}
        assert to_plain(frozenset({1})) == [1]
        assert to_plain("text") == "text" and to_plain(None) is None and to_plain(True) is True

    @pytest.mark.parametrize("kinds, expected", [
        (("missing",), "missing"), (("empty",), "empty"), (("unknown",), "unknown"),
        (("not_applicable",), "not_applicable"), (("missing", "unknown"), "unknown"),
        (("missing", "ambiguous"), "ambiguous"), (("empty", "not_applicable"), "empty"),
        (("unknown", "ambiguous"), "ambiguous"),
    ])
    def test_gap_state_marker_and_precedence(self, kinds, expected):
        gap = Gap.merge([Gap(kind, f"p.{kind}") for kind in kinds])
        assert to_plain(gap) == {"$state": expected}

    def test_gap_inside_structures(self):
        assert to_plain({"x": [Gap("unknown", "x")]}) == {"x": [{"$state": "unknown"}]}


# ── time: parsing, comparison ─────────────────────────────────────────────────


class TestParseInstant:
    def test_date_and_datetime_strings(self):
        assert parse_instant("2031-06-01") == d(2031, 6, 1)
        assert parse_instant("2031-06-01T10:30:00") == dt.datetime(2031, 6, 1, 10, 30)
        assert parse_instant(d(2031, 6, 1)) == d(2031, 6, 1)

    def test_timezone_aware_values_become_naive_utc(self):
        assert parse_instant("2031-06-01T12:00:00Z") == UTC_NOON
        assert parse_instant("2031-06-01T14:00:00+02:00") == UTC_NOON
        aware = dt.datetime(2031, 6, 1, 7, 0, tzinfo=dt.timezone(dt.timedelta(hours=-5)))
        assert parse_instant(aware) == UTC_NOON

    @pytest.mark.parametrize("raw", ["", "yesterday", "2031-13-01", "2031-02-30", "31.01.2031", 5, None, 1.5])
    def test_invalid_values(self, raw):
        raises_code("INVALID_DATE", parse_instant, raw)

    def test_compare_treats_a_date_as_start_of_day(self):
        assert compare(d(2031, 1, 1), dt.datetime(2031, 1, 1, 0, 0)) == 0
        assert compare(d(2031, 1, 1), dt.datetime(2031, 1, 1, 0, 0, 1)) == -1
        assert compare(dt.datetime(2031, 1, 2), d(2031, 1, 1)) == 1
        assert as_datetime(d(2031, 1, 1)) == dt.datetime(2031, 1, 1)


# ── time: windows ─────────────────────────────────────────────────────────────

WINDOW = {"from": d(2031, 1, 1), "until": d(2032, 1, 1)}


def inside(window, at, events=None, calendars=None):
    return window_contains(window, at, events, calendars or {})


class TestWindowBounds:
    def test_from_is_inclusive_and_until_exclusive_by_default(self):
        assert inside(WINDOW, d(2031, 1, 1)) is True
        assert inside(WINDOW, d(2030, 12, 31)) is False
        assert inside(WINDOW, d(2031, 12, 31)) is True
        assert inside(WINDOW, d(2032, 1, 1)) is False

    def test_flags_flip_the_boundary(self):
        assert inside({**WINDOW, "from_inclusive": False}, d(2031, 1, 1)) is False
        assert inside({**WINDOW, "from_inclusive": False}, d(2031, 1, 2)) is True
        assert inside({**WINDOW, "until_inclusive": True}, d(2032, 1, 1)) is True
        assert inside({**WINDOW, "until_inclusive": True}, d(2032, 1, 2)) is False

    def test_datetime_instants_on_the_exact_boundary(self):
        assert inside(WINDOW, dt.datetime(2031, 1, 1, 0, 0, 0)) is True
        assert inside(WINDOW, dt.datetime(2030, 12, 31, 23, 59, 59)) is False
        assert inside(WINDOW, dt.datetime(2031, 12, 31, 23, 59, 59)) is True
        assert inside(WINDOW, dt.datetime(2032, 1, 1, 0, 0, 0)) is False
        assert inside({**WINDOW, "until_inclusive": True}, dt.datetime(2032, 1, 1, 0, 0, 0)) is True
        assert inside({**WINDOW, "until_inclusive": True}, dt.datetime(2032, 1, 1, 0, 0, 1)) is False

    def test_datetime_bound_with_a_date_instant(self):
        window = {"from": "2031-06-01T12:00:00", "until": "2031-06-02T12:00:00"}
        assert inside(window, d(2031, 6, 1)) is False        # midnight is before noon
        assert inside(window, d(2031, 6, 2)) is True
        assert inside(window, d(2031, 6, 3)) is False
        assert inside(window, UTC_NOON) is True               # exactly on the inclusive start
        assert inside(window, UTC_NOON + dt.timedelta(days=1)) is False

    def test_string_bounds_are_parsed(self):
        assert inside({"from": "2031-01-01", "until": "2031-01-03"}, d(2031, 1, 2)) is True

    def test_open_ends(self):
        assert inside({"from": None, "until": d(2031, 1, 1)}, d(1999, 1, 1)) is True
        assert inside({"from": d(2031, 1, 1), "until": None}, d(2999, 1, 1)) is True
        assert inside({"from": d(2031, 1, 1)}, d(2030, 1, 1)) is False
        assert inside({}, d(2031, 1, 1)) is True

    def test_empty_window_contains_nothing(self):
        same = {"from": d(2031, 1, 1), "until": d(2031, 1, 1)}
        assert inside(same, d(2031, 1, 1)) is False
        assert inside({**same, "until_inclusive": True}, d(2031, 1, 1)) is True


class TestEventRelativeBounds:
    EVENT_WINDOW = {"from": {"event": "live"}, "until": {"event": "live", "offset": {"amount": 3, "unit": "calendar_months"}}}

    def test_event_record_forms(self):
        assert event_instant({"live": "2031-03-01"}, "live") == d(2031, 3, 1)
        assert event_instant({"live": {"at": "2031-03-01", "confirmed": True}}, "live") == d(2031, 3, 1)

    def test_missing_event_is_a_missing_gap(self):
        gap = event_instant({}, "live")
        assert gap.kinds == {"missing"} and gap.paths() == ["context.events.live"]
        assert event_instant(None, "live").kinds == {"missing"}

    def test_event_without_date_is_missing(self):
        assert event_instant({"live": {"confirmed": True}}, "live").kinds == {"missing"}
        assert event_instant({"live": {"at": None, "confirmed": True}}, "live").kinds == {"missing"}

    def test_unconfirmed_event_is_unknown_not_a_guessed_date(self):
        gap = event_instant({"live": {"at": "2031-03-01"}}, "live")
        assert gap.kinds == {"unknown"}
        assert event_instant({"live": {"at": "2031-03-01", "confirmed": False}}, "live").kinds == {"unknown"}

    def test_window_is_a_gap_while_the_event_is_missing_or_unconfirmed(self):
        at = d(2031, 4, 1)
        assert is_gap(inside(self.EVENT_WINDOW, at, {}))
        assert is_gap(inside(self.EVENT_WINDOW, at, {"live": {"at": "2031-03-01", "confirmed": False}}))
        assert inside(self.EVENT_WINDOW, at, {}).kinds == {"missing"}

    def test_confirmed_event_decides_with_offset(self):
        events = {"live": {"at": "2031-03-01", "confirmed": True}}
        assert inside(self.EVENT_WINDOW, d(2031, 2, 28), events) is False
        assert inside(self.EVENT_WINDOW, d(2031, 3, 1), events) is True        # inclusive start
        assert inside(self.EVENT_WINDOW, d(2031, 5, 31), events) is True
        assert inside(self.EVENT_WINDOW, d(2031, 6, 1), events) is False       # exclusive end at +3 months

    def test_one_known_bound_decides_even_if_the_other_is_unavailable(self):
        window = {"from": {"event": "live"}, "until": d(2031, 1, 1)}
        assert inside(window, d(2031, 6, 1), {}) is False                      # after the fixed end: surely outside
        assert is_gap(inside(window, d(2030, 6, 1), {}))                        # before it: depends on the event
        reverse = {"from": d(2031, 1, 1), "until": {"event": "live"}}
        assert inside(reverse, d(2030, 6, 1), {}) is False
        assert is_gap(inside(reverse, d(2031, 6, 1), {}))

    def test_offset_with_business_days_uses_the_named_calendar(self):
        calendars = {"std": Calendar({"working_days": ["mon", "tue", "wed", "thu", "fri"]})}
        window = {"from": {"event": "live", "offset": {"amount": 1, "unit": "business_days", "calendar": "std"}}}
        events = {"live": "2031-01-03"}     # a Friday
        assert inside(window, d(2031, 1, 5), events, calendars) is False         # Sunday
        assert inside(window, d(2031, 1, 6), events, calendars) is True          # Monday

    def test_business_day_offset_without_calendar_is_an_error(self):
        window = {"from": {"event": "live", "offset": {"amount": 1, "unit": "business_days"}}}
        raises_code("CALENDAR_REQUIRED", inside, window, d(2031, 1, 6), {"live": "2031-01-03"})

    def test_resolve_bound_forms(self):
        assert resolve_bound(None, {}, {}) is None
        assert resolve_bound("2031-01-01", {}, {}) == d(2031, 1, 1)
        assert resolve_bound({"event": "live"}, {"live": "2031-01-01"}, {}) == d(2031, 1, 1)
        assert resolve_bound({"event": "live", "offset": None}, {"live": "2031-01-01"}, {}) == d(2031, 1, 1)


# ── time: calendars and durations ─────────────────────────────────────────────


class TestCalendarMonths:
    @pytest.mark.parametrize("start, months, expected", [
        (d(2031, 1, 31), 1, d(2031, 2, 28)), (d(2032, 1, 31), 1, d(2032, 2, 29)), (d(2031, 3, 31), 1, d(2031, 4, 30)),
        (d(2031, 1, 31), 2, d(2031, 3, 31)), (d(2031, 1, 31), 13, d(2032, 2, 29)), (d(2031, 3, 31), -1, d(2031, 2, 28)),
        (d(2031, 1, 15), -1, d(2030, 12, 15)), (d(2031, 12, 31), 2, d(2032, 2, 29)), (d(2031, 5, 15), 0, d(2031, 5, 15)),
        (d(2031, 1, 31), -12, d(2030, 1, 31)), (d(2032, 2, 29), 12, d(2033, 2, 28)), (d(2031, 8, 31), 6, d(2032, 2, 29)),
        (d(2031, 1, 1), 24, d(2033, 1, 1)),
    ])
    def test_day_of_month_is_clamped_to_the_target_month(self, start, months, expected):
        assert add_months(start, months) == expected

    def test_datetime_keeps_its_time_of_day(self):
        assert add_months(dt.datetime(2031, 1, 31, 13, 45), 1) == dt.datetime(2031, 2, 28, 13, 45)

    def test_years_are_twelve_calendar_months(self):
        assert add_duration(d(2032, 2, 29), 1, "years") == d(2033, 2, 28)
        assert add_duration(d(2031, 6, 15), 2, "years") == d(2033, 6, 15)

    def test_calendar_months_through_add_duration(self):
        assert add_duration(d(2031, 1, 31), 1, "calendar_months") == d(2031, 2, 28)
        assert add_duration(d(2031, 1, 31), -2, "calendar_months") == d(2030, 11, 30)


class TestAddDuration:
    def test_days_weeks_and_elapsed_time(self):
        assert add_duration(d(2031, 1, 30), 3, "days") == d(2031, 2, 2)
        assert add_duration(d(2031, 1, 1), 2, "weeks") == d(2031, 1, 15)
        assert add_duration(d(2031, 1, 1), 36, "hours") == dt.datetime(2031, 1, 2, 12)
        assert add_duration(dt.datetime(2031, 1, 1, 23, 30), 45, "minutes") == dt.datetime(2031, 1, 2, 0, 15)
        assert add_duration(d(2031, 1, 1), "1.5", "hours") == dt.datetime(2031, 1, 1, 1, 30)
        assert add_duration(d(2031, 1, 1), D("0.5"), "minutes") == dt.datetime(2031, 1, 1, 0, 0, 30)

    def test_whole_unit_amounts_may_be_integral_decimals(self):
        assert add_duration(d(2031, 1, 1), D("3.0"), "days") == d(2031, 1, 4)

    @pytest.mark.parametrize("unit", ["days", "weeks", "calendar_months", "years", "business_days"])
    def test_fractional_amount_of_whole_units_is_refused(self, unit):
        raises_code("INVALID_DURATION", add_duration, d(2031, 1, 1), D("1.5"), unit,
                    Calendar({"working_days": ["mon"]}))

    def test_unknown_unit_and_non_number(self):
        raises_code("UNKNOWN_DURATION_UNIT", add_duration, d(2031, 1, 1), 1, "fortnights")
        raises_code("TYPE_MISMATCH", add_duration, d(2031, 1, 1), "soon", "days")

    def test_negative_durations(self):
        assert add_duration(d(2031, 1, 1), -1, "days") == d(2030, 12, 31)
        assert add_duration(d(2031, 1, 1), -1, "weeks") == d(2030, 12, 25)


class TestBusinessDays:
    CAL = Calendar({"working_days": ["mon", "tue", "wed", "thu", "fri"], "holidays": ["2031-01-01", "2031-01-02"]})
    # 2031-01-01 is a Wednesday, 2031-01-03 a Friday, 2031-01-04/05 the weekend.

    @pytest.mark.parametrize("start, amount, expected", [
        (d(2031, 1, 3), 1, d(2031, 1, 6)),          # Friday + 1 -> Monday
        (d(2031, 1, 3), 5, d(2031, 1, 10)),
        (d(2030, 12, 31), 1, d(2031, 1, 3)),        # Tuesday + 1: Wed and Thu are holidays
        (d(2031, 1, 6), -1, d(2031, 1, 3)),         # Monday - 1 -> Friday
        (d(2031, 1, 4), 1, d(2031, 1, 6)),          # from a Saturday
        (d(2031, 1, 4), 0, d(2031, 1, 4)),          # zero keeps the start even on a non-working day
        (d(2031, 1, 6), -3, d(2030, 12, 30)),       # Mon -> Fri(3rd) is -1, Thu(2nd) and Wed(1st) are holidays, Tue(31st) -2, Mon(30th) -3
        (d(2031, 1, 10), 10, d(2031, 1, 24)),
    ])
    def test_add_business_days(self, start, amount, expected):
        assert self.CAL.add_business_days(start, amount) == expected
        assert add_duration(start, amount, "business_days", self.CAL) == expected

    def test_datetime_start_uses_its_date(self):
        assert add_duration(dt.datetime(2031, 1, 3, 15, 0), 1, "business_days", self.CAL) == d(2031, 1, 6)

    def test_holiday_on_a_weekend_does_not_count_twice(self):
        cal = Calendar({"holidays": ["2031-01-04"]})       # a Saturday
        assert cal.add_business_days(d(2031, 1, 3), 1) == d(2031, 1, 6)

    def test_custom_working_days(self):
        cal = Calendar({"working_days": ["mon", "wed"]})
        assert cal.add_business_days(d(2031, 1, 6), 1) == d(2031, 1, 8)     # Mon -> Wed
        assert cal.add_business_days(d(2031, 1, 8), 1) == d(2031, 1, 13)    # Wed -> next Mon
        assert cal.is_working_day(d(2031, 1, 6)) and not cal.is_working_day(d(2031, 1, 7))

    def test_default_working_days_are_monday_to_friday(self):
        cal = Calendar({})
        assert [cal.is_working_day(d(2031, 1, 6) + dt.timedelta(days=i)) for i in range(7)] == [True] * 5 + [False] * 2

    def test_range_guard(self):
        raises_code("LIMIT_CALENDAR", self.CAL.add_business_days, d(2031, 1, 1), 100_000)
        raises_code("LIMIT_CALENDAR", self.CAL.business_days_between, d(2031, 1, 1), d(2200, 1, 1))

    def test_explicitly_empty_working_days_raise_invalid_calendar(self):
        with pytest.raises(EvalError) as exc:
            Calendar({"working_days": []})
        assert exc.value.code == "INVALID_CALENDAR"

    def test_business_days_between_counts_the_half_open_interval(self):
        assert self.CAL.business_days_between(d(2031, 1, 3), d(2031, 1, 6)) == 1     # Fri -> Mon
        assert self.CAL.business_days_between(d(2031, 1, 6), d(2031, 1, 10)) == 4    # Mon -> Fri
        assert self.CAL.business_days_between(d(2031, 1, 6), d(2031, 1, 6)) == 0
        assert self.CAL.business_days_between(d(2030, 12, 31), d(2031, 1, 3)) == 1   # holidays skipped
        assert self.CAL.business_days_between(d(2031, 1, 10), d(2031, 1, 6)) == -4

    def test_between_and_add_are_inverse_for_working_ends(self):
        for amount in (1, 3, 8, 20):
            end = self.CAL.add_business_days(d(2031, 1, 6), amount)
            assert self.CAL.business_days_between(d(2031, 1, 6), end) == amount


class TestDiffDuration:
    def test_days_and_weeks(self):
        assert diff_duration(d(2031, 1, 1), d(2031, 1, 31), "days") == 30
        assert diff_duration(d(2031, 1, 31), d(2031, 1, 1), "days") == -30
        assert diff_duration(d(2031, 1, 1), d(2031, 1, 15), "weeks") == 2
        assert diff_duration(d(2031, 1, 1), d(2031, 1, 14), "weeks") == 1

    def test_datetimes_use_their_date_for_calendar_units(self):
        assert diff_duration(dt.datetime(2031, 1, 1, 23), dt.datetime(2031, 1, 2, 1), "days") == 1

    def test_hours_and_minutes_are_exact_elapsed_time(self):
        start = dt.datetime(2031, 1, 1, 10, 0)
        assert diff_duration(start, dt.datetime(2031, 1, 1, 11, 30), "minutes") == 90
        assert diff_duration(start, dt.datetime(2031, 1, 1, 11, 30), "hours") == D("1.5")
        assert diff_duration(start, dt.datetime(2031, 1, 1, 9, 0), "hours") == -1
        assert diff_duration(d(2031, 1, 1), d(2031, 1, 2), "hours") == 24

    @pytest.mark.parametrize("start, end, months", [
        (d(2031, 1, 15), d(2031, 3, 14), 1), (d(2031, 1, 15), d(2031, 3, 15), 2), (d(2031, 1, 31), d(2031, 2, 28), 1),
        (d(2031, 1, 31), d(2031, 2, 27), 0), (d(2031, 1, 1), d(2031, 1, 31), 0), (d(2031, 12, 15), d(2032, 1, 15), 1),
        (d(2031, 3, 15), d(2031, 1, 15), -2), (d(2031, 3, 14), d(2031, 1, 15), -1), (d(2031, 3, 15), d(2031, 3, 15), 0),
    ])
    def test_whole_calendar_months(self, start, end, months):
        assert diff_duration(start, end, "calendar_months") == months

    @pytest.mark.parametrize("start, end, years", [
        (d(2031, 6, 1), d(2033, 5, 31), 1), (d(2031, 6, 1), d(2033, 6, 1), 2), (d(2032, 2, 29), d(2033, 2, 28), 1),
        (d(2033, 6, 1), d(2031, 6, 1), -2),
    ])
    def test_whole_years(self, start, end, years):
        assert diff_duration(start, end, "years") == years

    @pytest.mark.parametrize("start", [d(2031, 1, 31), d(2031, 3, 31), d(2031, 8, 31), d(2032, 2, 29), d(2031, 5, 15)])
    @pytest.mark.parametrize("months", range(-14, 15))
    def test_diff_inverts_add_months(self, start, months):
        assert diff_duration(start, add_months(start, months), "calendar_months") == months

    def test_business_days(self):
        cal = Calendar({"working_days": ["mon", "tue", "wed", "thu", "fri"]})
        assert diff_duration(d(2031, 1, 3), d(2031, 1, 6), "business_days", cal) == 1
        raises_code("CALENDAR_REQUIRED", diff_duration, d(2031, 1, 3), d(2031, 1, 6), "business_days")

    def test_unknown_unit(self):
        raises_code("UNKNOWN_DURATION_UNIT", diff_duration, d(2031, 1, 1), d(2031, 1, 2), "fortnights")

    def test_whole_weeks_are_antisymmetric(self):
        a, b = d(2031, 1, 2), d(2031, 1, 8)            # six days apart: zero whole weeks either way
        assert diff_duration(a, b, "weeks") == 0
        assert diff_duration(b, a, "weeks") == 0

    def test_days_diff_is_antisymmetric(self):
        a, b = d(2031, 1, 2), d(2031, 1, 8)
        assert diff_duration(a, b, "days") == -diff_duration(b, a, "days")
