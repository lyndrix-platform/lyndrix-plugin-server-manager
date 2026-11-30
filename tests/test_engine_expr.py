"""Unit tests of the expression language: operators, value states, units, limits, safety."""
from __future__ import annotations

import datetime as dt
import time
from decimal import Decimal

import pytest
import yaml

from app.engine.diagnostics import EvalError
from app.engine.expr import (
    MAX_COLLECTION, MAX_EXPR_DEPTH, MAX_EXPR_NODES, MAX_INFIX_LENGTH, MAX_PATTERN_LENGTH, MAX_STRING,
    OPS, Budget, Evaluator, Services, check_expr, check_message, check_pattern, evaluate, parse_infix,
    render_message,
)
from app.engine.timecalc import Calendar
from app.engine.values import Gap, Quantity, Units, is_gap

D = Decimal

UNITS = Units({
    "GiB": {"dimension": "data", "factor": 1073741824},
    "MiB": {"dimension": "data", "factor": 1048576},
    "vcpu": {"dimension": "virtual-cpu"},
    "core": {"dimension": "physical-core"},
})


class Svc(Services):
    """Services of a tiny synthetic catalog."""

    units = UNITS
    calendars = {"std": Calendar({"working_days": ["mon", "tue", "wed", "thu", "fri"],
                                  "holidays": ["2031-01-01"]})}
    evaluation_date = dt.date(2031, 6, 2)
    events = {"opened": "2031-03-01", "unconfirmed": {"at": "2031-04-01", "confirmed": False}}
    TABLES = {
        "sizing": {"rows": [
            {"cpu": {"min": 1, "max": 4}, "os": "tux", "ram_max": 16},
            {"cpu": {"min": 5, "max": 8}, "os": "tux", "ram_max": 64},
            {"cpu": {"min": 1, "max": 8}, "os": "*", "ram_max": 8},
        ]},
        "dup": {"rows": [{"k": 1, "v": "a"}, {"k": 1, "v": "b"}]},
        "prio": {"rows": [{"k": 1, "v": "a", "priority": 1}, {"k": 1, "v": "b", "priority": 5}]},
    }
    WINDOWS = {
        "launch": {"from": "2031-01-01", "until": "2032-01-01"},
        "after-open": {"from": {"event": "opened"}, "until": None},
        "after-unconfirmed": {"from": {"event": "unconfirmed"}, "until": None},
    }
    PARAMS = {"limit": D(10), "contested": Gap("ambiguous", "catalog.parameters.contested", "two sources")}
    DEFS = {"double": {"mul": ["$input.n", 2]}, "loop": {"def": "loop"}}

    def parameter(self, name):
        if name not in self.PARAMS:
            raise EvalError("UNKNOWN_PARAMETER", name)
        return self.PARAMS[name]

    def definition(self, name):
        if name not in self.DEFS:
            raise EvalError("UNKNOWN_DEFINITION", name)
        return self.DEFS[name]

    def lookup(self, section, item_id):
        return {"options": {"backup": {"id": "backup", "retention": 14}}}.get(section, {}).get(item_id)

    def format(self, name):
        return {"host": {"pattern": "[a-z]{2,5}-[0-9]{1,3}", "max_length": 10}}[name]

    def window(self, name):
        return self.WINDOWS[name]

    def table(self, name):
        return self.TABLES[name]

    def members(self, group, role):
        if group != "cluster-a":
            return super().members(group, role)
        nodes = [{"id": "n1", "role": "node"}, {"id": "n2", "role": "node"}, {"id": "q1", "role": "quorum"}]
        return [n for n in nodes if role is None or n["role"] == role]


def run(node, roots=None, **kwargs):
    return evaluate(node, roots or {}, Svc(), **kwargs)


def q(value, unit):
    return Quantity(D(str(value)), unit)


ROOTS = {
    "input": {
        "a": 1, "b": 2, "ram": q(16, "GiB"), "cpu": 4, "n": 5, "name": "Alpha-1", "flag": True, "no": False,
        "nothing": None, "empty_list": [], "empty_text": "", "tags": ["x", "y", "x"],
        "disks": [{"id": "d1", "size": q(100, "GiB"), "tier": "fast"},
                  {"id": "d2", "size": q(1024, "MiB"), "tier": "slow"},
                  {"id": "d3", "size": q(50, "GiB"), "tier": "fast"}],
        "unknown": Gap("unknown", "input.unknown"), "na": Gap("not_applicable", "input.na"),
        "ambiguous": Gap("ambiguous", "input.ambiguous"), "limits": {"tux": 4, "bsd": 8},
    },
    "existing": {"ram": q(8, "GiB"), "cpu": 4},
}


def gap_kinds(value):
    assert is_gap(value), f"expected a gap, got {value!r}"
    return value.kinds


# ── logic ─────────────────────────────────────────────────────────────────────


class TestThreeValuedLogic:
    def test_all_false_wins_over_missing_input(self):
        assert run({"all": [False, "$input.absent"]}, ROOTS) is False
        assert run({"all": ["$input.absent", False]}, ROOTS) is False

    def test_all_true_with_missing_is_neither_true_nor_false(self):
        assert gap_kinds(run({"all": [True, "$input.absent"]}, ROOTS)) == {"missing"}

    def test_any_true_wins_over_missing_input(self):
        assert run({"any": [True, "$input.absent"]}, ROOTS) is True
        assert run({"any": ["$input.absent", True]}, ROOTS) is True

    def test_any_false_with_missing_is_neither(self):
        assert gap_kinds(run({"any": [False, "$input.absent"]}, ROOTS)) == {"missing"}

    def test_not_of_gap_stays_gap(self):
        assert gap_kinds(run({"not": "$input.absent"}, ROOTS)) == {"missing"}
        assert run({"not": False}) is True

    def test_gap_in_boolean_context_never_collapses_to_python_truth(self):
        with pytest.raises(EvalError) as exc:
            bool(Gap("missing", "x"))
        assert exc.value.code == "GAP_AS_BOOLEAN"

    def test_all_merges_the_kinds_of_every_gap(self):
        result = run({"all": ["$input.absent", "$input.unknown"]}, ROOTS)
        assert gap_kinds(result) == {"missing", "unknown"}

    def test_null_operand_in_logic_is_an_empty_gap_not_false(self):
        assert gap_kinds(run({"all": [True, "$input.nothing"]}, ROOTS)) == {"empty"}

    def test_non_boolean_operand_is_a_type_error(self):
        with pytest.raises(EvalError) as exc:
            run({"all": [1, True]})
        assert exc.value.code == "TYPE_MISMATCH"

    @pytest.mark.parametrize("premise, conclusion, expected", [
        (False, "$input.absent", True), (True, False, False), (True, True, True), (False, False, True),
    ])
    def test_implies_decided_cases(self, premise, conclusion, expected):
        assert run({"implies": [premise, conclusion]}, ROOTS) is expected

    def test_implies_undecided_cases_are_gaps(self):
        assert is_gap(run({"implies": [True, "$input.absent"]}, ROOTS))
        assert is_gap(run({"implies": ["$input.absent", False]}, ROOTS))
        assert run({"implies": ["$input.absent", True]}, ROOTS) is True

    def test_if_picks_branch_and_defaults_else_to_null(self):
        assert run({"if": {"when": True, "then": "yes", "else": "no"}}) == "yes"
        assert run({"if": {"when": False, "then": "yes", "else": "no"}}) == "no"
        assert run({"if": {"when": False, "then": "yes"}}) is None

    def test_if_with_unavailable_condition_is_unavailable(self):
        assert is_gap(run({"if": {"when": "$input.absent", "then": 1, "else": 2}}, ROOTS))

    def test_if_evaluates_only_the_taken_branch(self):
        assert run({"if": {"when": True, "then": 1, "else": {"div": [1, 0]}}}) == 1

    def test_coalesce_skips_gaps_and_null(self):
        assert run({"coalesce": ["$input.absent", "$input.nothing", "$input.a"]}, ROOTS) == 1

    def test_coalesce_without_candidate_returns_the_last_value(self):
        assert run({"coalesce": ["$input.nothing"]}, ROOTS) is None

    def test_let_binds_in_order_and_scopes_to_body(self):
        node = {"let": {"vars": {"total": {"mul": ["$input.a", 10]}, "double": {"mul": ["$total", 2]}},
                        "in": {"add": ["$total", "$double"]}}}
        assert run(node, ROOTS) == 30

    def test_let_binding_does_not_leak(self):
        evaluator = Evaluator(ROOTS, Svc())
        evaluator.eval({"let": {"vars": {"t": 1}, "in": "$t"}})
        with pytest.raises(EvalError) as exc:
            evaluator.eval("$t")
        assert exc.value.code == "INVALID_REFERENCE"


# ── value states ──────────────────────────────────────────────────────────────

STATES = ["a", "nothing", "absent", "unknown", "ambiguous", "na", "empty_list", "empty_text"]


class TestValueStates:
    @pytest.mark.parametrize("probe, expected_true", [
        ("is_missing", {"absent"}),
        ("is_empty", {"nothing", "empty_list", "empty_text"}),
        ("is_unknown", {"unknown", "ambiguous"}),
        ("is_not_applicable", {"na"}),
        ("is_set", {"a", "empty_list", "empty_text"}),
    ])
    def test_probe_matrix(self, probe, expected_true):
        actual = {name for name in STATES if run({probe: f"$input.{name}"}, ROOTS) is True}
        assert actual == expected_true

    def test_probes_always_return_a_boolean_never_a_gap(self):
        for probe in ("is_missing", "is_empty", "is_unknown", "is_not_applicable", "is_set"):
            for name in STATES:
                assert isinstance(run({probe: f"$input.{name}"}, ROOTS), bool)

    def test_empty_gap_from_navigating_through_null_counts_as_empty(self):
        roots = {"input": {"obj": None}}
        assert run({"is_empty": "$input.obj.child"}, roots) is True
        assert run({"is_missing": "$input.obj.child"}, roots) is False

    def test_zero_and_false_are_values(self):
        roots = {"input": {"zero": 0, "off": False}}
        for name in ("zero", "off"):
            assert run({"is_set": f"$input.{name}"}, roots) is True
            assert run({"is_empty": f"$input.{name}"}, roots) is False

    def test_arithmetic_on_null_yields_empty_gap(self):
        assert gap_kinds(run({"add": [1, "$input.nothing"]}, ROOTS)) == {"empty"}

    def test_gap_kinds_are_preserved_through_operators(self):
        assert gap_kinds(run({"add": [1, "$input.na"]}, ROOTS)) == {"not_applicable"}
        assert gap_kinds(run({"lt": ["$input.unknown", 3]}, ROOTS)) == {"unknown"}
        assert gap_kinds(run({"eq": ["$input.absent", "$input.unknown"]}, ROOTS)) == {"missing", "unknown"}

    def test_reference_navigation_reports_the_path_of_the_gap(self):
        gap = run("$input.disks[0].colour", ROOTS)
        assert gap.paths() == ["input.disks[0].colour"]

    def test_unknown_root_namespace_variable_is_an_error_not_a_gap(self):
        with pytest.raises(EvalError) as exc:
            run("$nothing_like_this.x", ROOTS)
        assert exc.value.code == "INVALID_REFERENCE"

    def test_known_namespace_without_root_is_missing(self):
        assert gap_kinds(run("$existing.ram")) == {"missing"}

    def test_dollar_escape_gives_literal_dollar(self):
        assert run("$$input.a", ROOTS) == "$input.a"


# ── comparison ────────────────────────────────────────────────────────────────


class TestComparison:
    @pytest.mark.parametrize("node, expected", [
        ({"eq": [1, 1.0]}, True), ({"eq": ["a", "a"]}, True), ({"eq": ["a", "A"]}, False),
        ({"eq": [1, "1"]}, False), ({"eq": [True, 1]}, False), ({"eq": [None, None]}, True),
        ({"eq": [None, 0]}, False), ({"eq": [[1, 2], [1, 2]]}, True), ({"eq": [[1, 2], [2, 1]]}, False),
        ({"ne": [1, 2]}, True), ({"ne": ["a", "a"]}, False),
        ({"lt": [1, 2]}, True), ({"lt": [2, 2]}, False), ({"le": [2, 2]}, True),
        ({"gt": [3, 2]}, True), ({"gt": [2, 2]}, False), ({"ge": [2, 2]}, True),
        ({"lt": ["a", "b"]}, True), ({"ge": ["b", "b"]}, True),
        ({"lt": [{"date": "2031-01-01"}, {"date": "2031-01-02"}]}, True),
        ({"eq": [{"date": "2031-01-01"}, "2031-01-01"]}, True),
    ])
    def test_scalar_cases(self, node, expected):
        assert run(node) is expected

    def test_order_against_null_is_an_empty_gap(self):
        assert gap_kinds(run({"lt": [1, None]})) == {"empty"}

    def test_ordering_text_against_number_is_a_type_error(self):
        with pytest.raises(EvalError) as exc:
            run({"lt": ["a", 1]})
        assert exc.value.code == "TYPE_MISMATCH"

    @pytest.mark.parametrize("value, low, high, expected", [
        (4, 4, 64, True), (64, 4, 64, True), (3, 4, 64, False), (65, 4, 64, False), (10, None, 64, True),
        (10, 4, None, True),
    ])
    def test_between_is_inclusive_by_default(self, value, low, high, expected):
        assert run({"between": {"value": value, "min": low, "max": high}}) is expected

    def test_between_exclusive_bounds_on_the_exact_boundary(self):
        assert run({"between": {"value": 4, "min": 4, "max": 64, "min_inclusive": False}}) is False
        assert run({"between": {"value": 64, "min": 4, "max": 64, "max_inclusive": False}}) is False
        assert run({"between": {"value": 5, "min": 4, "max": 64, "min_inclusive": False}}) is True

    def test_between_with_gap_bound_is_a_gap(self):
        assert is_gap(run({"between": {"value": 5, "min": "$input.absent", "max": 9}}, ROOTS))


# ── sets ──────────────────────────────────────────────────────────────────────


class TestSets:
    @pytest.mark.parametrize("node, expected", [
        ({"in": [1, [1, 2]]}, True), ({"in": [3, [1, 2]]}, False), ({"in": [1.0, [1, 2]]}, True),
        ({"in": ["b", "abc"]}, True), ({"in": ["k", {"literal": {"k": 1}}]}, True), ({"not_in": [3, [1, 2]]}, True),
        ({"not_in": [1, [1, 2]]}, False),
        ({"subset": [[1], [1, 2]]}, True), ({"subset": [[3], [1, 2]]}, False), ({"subset": [[], [1]]}, True),
        ({"intersects": [[1, 5], [5, 6]]}, True), ({"intersects": [[1], [2]]}, False),
        ({"intersection": [[1, 2, 2, 3], [2, 3, 4]]}, [2, 3]),
        ({"union": [[1, 2], [2, 3]]}, [1, 2, 3]), ({"union": [[1, 1]]}, [1]),
        ({"difference": [[1, 2, 3, 2], [2]]}, [1, 3]),
        ({"unique": [1, 2, 3]}, True), ({"unique": [1, 2, 1]}, False), ({"distinct": [1, 2, 1, 3, 2]}, [1, 2, 3]),
    ])
    def test_set_operators(self, node, expected):
        # list operands are evaluated expressions, so literal lists are passed as lists
        assert run(node) == expected

    def test_set_membership_uses_decimal_equality(self):
        assert run({"in": [{"add": [0.1, 0.2]}, [0.3]]}) is True

    def test_non_list_operand_is_a_type_error(self):
        with pytest.raises(EvalError):
            run({"subset": [1, [1]]})
        with pytest.raises(EvalError):
            run({"in": [1, None]})


# ── data access ───────────────────────────────────────────────────────────────


class TestDataAccess:
    def test_ref_operator_equals_dollar_shorthand(self):
        assert run({"ref": "input.disks[1].id"}, ROOTS) == run("$input.disks[1].id", ROOTS) == "d2"

    def test_list_index_out_of_range_is_missing(self):
        assert gap_kinds(run("$input.disks[9]", ROOTS)) == {"missing"}

    def test_field_of_list_is_an_error(self):
        with pytest.raises(EvalError) as exc:
            run("$input.tags.length", ROOTS)
        assert exc.value.code == "INVALID_REFERENCE"

    def test_param_value_and_contested_parameter(self):
        assert run({"param": "limit"}) == 10
        assert gap_kinds(run({"param": "contested"})) == {"ambiguous"}

    def test_unknown_parameter_is_an_error(self):
        with pytest.raises(EvalError) as exc:
            run({"param": "nope"})
        assert exc.value.code == "UNKNOWN_PARAMETER"

    def test_def_evaluates_named_expression_in_current_roots(self):
        assert run({"def": "double"}, ROOTS) == 10

    def test_self_referencing_definition_is_detected(self):
        with pytest.raises(EvalError) as exc:
            run({"def": "loop"})
        assert exc.value.code == "DEFINITION_CYCLE"

    def test_lookup_item_field_and_missing_item(self):
        assert run({"lookup": {"section": "options", "id": "backup", "field": "retention"}}) == 14
        assert run({"lookup": {"section": "options", "id": "backup"}})["id"] == "backup"
        missing = run({"lookup": {"section": "options", "id": "ghost"}})
        assert gap_kinds(missing) == {"missing"}

    def test_lookup_of_gap_or_null_id(self):
        assert is_gap(run({"lookup": {"section": "options", "id": "$input.absent"}}, ROOTS))
        assert gap_kinds(run({"lookup": {"section": "options", "id": None}})) == {"empty"}

    def test_get_with_default_and_without(self):
        assert run({"get": ["$input.limits", "tux"]}, ROOTS) == 4
        assert run({"get": ["$input.limits", "plan9", 0]}, ROOTS) == 0
        assert gap_kinds(run({"get": ["$input.limits", "plan9"]}, ROOTS)) == {"missing"}
        assert run({"get": [["a", "b"], 1]}) == "b"

    def test_has(self):
        assert run({"has": ["$input.limits", "tux"]}, ROOTS) is True
        assert run({"has": ["$input.limits", "plan9"]}, ROOTS) is False

    def test_entries_sorted_by_key(self):
        assert run({"entries": "$input.limits"}, ROOTS) == [{"key": "bsd", "value": 8}, {"key": "tux", "value": 4}]

    def test_literal_is_not_evaluated(self):
        assert run({"literal": {"note": "$input.a", "x": [1, {"y": 2}]}}, ROOTS) == {"note": "$input.a", "x": [1, {"y": 2}]}

    def test_object_builds_mapping_of_evaluated_values(self):
        assert run({"object": {"cores": "$input.cpu", "twice": {"mul": ["$input.cpu", 2]}}}, ROOTS) == {
            "cores": 4, "twice": 8}


# ── collections and quantifiers ───────────────────────────────────────────────


DISKS = "$input.disks"


class TestCollections:
    def test_filter_map_count(self):
        fast = {"filter": {"over": DISKS, "as": "d", "where": {"eq": ["$d.tier", "fast"]}}}
        assert [d["id"] for d in run(fast, ROOTS)] == ["d1", "d3"]
        assert run({"map": {"over": DISKS, "as": "d", "value": "$d.id"}}, ROOTS) == ["d1", "d2", "d3"]
        assert run({"count": {"over": DISKS, "as": "d", "where": {"eq": ["$d.tier", "fast"]}}}, ROOTS) == 2
        assert run({"count": DISKS}, ROOTS) == 3

    def test_item_index_binding(self):
        node = {"map": {"over": DISKS, "as": "d", "value": {"concat": ["$d.id", "@", "$d_index"]}}}
        assert run(node, ROOTS) == ["d1@0", "d2@1", "d3@2"]

    def test_default_binding_name_is_item(self):
        assert run({"map": {"over": DISKS, "value": "$item.id"}}, ROOTS) == ["d1", "d2", "d3"]

    def test_gap_collection_propagates(self):
        assert is_gap(run({"map": {"over": "$input.absent", "value": "$item"}}, ROOTS))

    def test_null_collection_is_an_empty_gap(self):
        assert gap_kinds(run({"count": {"over": "$input.nothing"}}, ROOTS)) == {"empty"}

    def test_mapping_as_collection_is_refused(self):
        with pytest.raises(EvalError):
            run({"map": {"over": "$input.limits", "value": "$item"}}, ROOTS)

    def test_where_gap_makes_filter_unavailable(self):
        roots = {"input": {"l": [{"x": 1}, {}]}}
        assert is_gap(run({"filter": {"over": "$input.l", "as": "e", "where": {"gt": ["$e.x", 0]}}}, roots))

    def test_group_by_first_seen_order(self):
        groups = run({"group_by": {"over": DISKS, "as": "d", "key": "$d.tier"}}, ROOTS)
        assert [g["key"] for g in groups] == ["fast", "slow"]
        assert [len(g["items"]) for g in groups] == [2, 1]

    def test_count_distinct_and_first(self):
        assert run({"count_distinct": {"over": DISKS, "as": "d", "value": "$d.tier"}}, ROOTS) == 2
        assert run({"count_distinct": "$input.tags"}, ROOTS) == 2
        assert run({"first": {"over": DISKS, "as": "d", "where": {"eq": ["$d.tier", "slow"]}}}, ROOTS)["id"] == "d2"
        assert run({"first": {"over": DISKS, "as": "d", "where": {"eq": ["$d.tier", "none"]}}}, ROOTS) is None

    def test_sort_converts_units_and_supports_descending(self):
        asc = run({"sort": {"over": DISKS, "as": "d", "by": "$d.size"}}, ROOTS)
        assert [d["id"] for d in asc] == ["d2", "d3", "d1"]       # 1 GiB, 50 GiB, 100 GiB
        desc = run({"sort": {"over": DISKS, "as": "d", "by": "$d.size", "desc": True}}, ROOTS)
        assert [d["id"] for d in desc] == ["d1", "d3", "d2"]

    def test_sort_is_stable_for_equal_keys(self):
        roots = {"input": {"l": [{"id": i, "k": 1} for i in "abcd"]}}
        for desc in (False, True):
            ordered = run({"sort": {"over": "$input.l", "as": "e", "by": "$e.k", "desc": desc}}, roots)
            assert [e["id"] for e in ordered] == list("abcd")

    def test_flatten_len_list(self):
        assert run({"flatten": [[1], [2, 3]]}) == [1, 2, 3]
        assert run({"len": "$input.name"}, ROOTS) == 7
        assert run({"len": "$input.disks"}, ROOTS) == 3
        assert run({"list": [1, {"add": [1, 1]}]}) == [1, 2]

    def test_len_of_null_is_a_type_error(self):
        with pytest.raises(EvalError):
            run({"len": "$input.nothing"}, ROOTS)


class TestQuantifiers:
    def sat(self, op_name, condition, **extra):
        return run({op_name: {"over": DISKS, "as": "d", "satisfy": condition, **extra}}, ROOTS)

    def test_every_some_none(self):
        assert self.sat("every", {"gt": ["$d.size", {"qty": [0, "GiB"]}]}) is True
        assert self.sat("every", {"eq": ["$d.tier", "fast"]}) is False
        assert self.sat("some", {"eq": ["$d.tier", "slow"]}) is True
        assert self.sat("none", {"eq": ["$d.tier", "retired"]}) is True
        assert self.sat("none", {"eq": ["$d.tier", "slow"]}) is False

    def test_every_over_empty_list_is_true_and_some_is_false(self):
        roots = {"input": {"l": []}}
        assert run({"every": {"over": "$input.l", "satisfy": False}}, roots) is True
        assert run({"some": {"over": "$input.l", "satisfy": True}}, roots) is False

    def test_exactly_default_one_and_explicit_count(self):
        assert self.sat("exactly", {"eq": ["$d.tier", "slow"]}) is True
        assert self.sat("exactly", {"eq": ["$d.tier", "fast"]}, count=2) is True
        assert self.sat("exactly", {"eq": ["$d.tier", "fast"]}) is False

    def test_where_filters_before_quantifying(self):
        assert self.sat("every", {"eq": ["$d.tier", "fast"]}, where={"eq": ["$d.tier", "fast"]}) is True

    def test_undecided_elements_follow_three_valued_semantics(self):
        roots = {"input": {"l": [{"x": 1}, {}]}}
        spec = {"over": "$input.l", "as": "e", "satisfy": {"gt": ["$e.x", 0]}}
        assert is_gap(run({"every": spec}, roots))        # one element undecided, none failing
        assert run({"some": spec}, roots) is True         # a hit decides
        assert is_gap(run({"none": spec}, roots)) is False
        failing = {"input": {"l": [{"x": 0}, {}]}}
        assert run({"every": spec}, failing) is False     # a miss decides
        assert is_gap(run({"some": spec}, failing))


# ── arithmetic, rounding, aggregation ─────────────────────────────────────────


class TestArithmetic:
    def test_decimal_exactness(self):
        assert run({"eq": [{"add": [0.1, 0.2]}, 0.3]}) is True
        assert run({"eq": [{"mul": [0.1, 3]}, 0.3]}) is True
        assert run({"eq": [{"sub": [0.3, 0.1]}, 0.2]}) is True
        assert run({"add": [0.1, 0.2]}) == D("0.3")

    @pytest.mark.parametrize("node, expected", [
        ({"add": [1, 2, 3]}, 6), ({"sub": [10, 4]}, 6), ({"mul": [2, 3, 4]}, 24), ({"div": [1, 4]}, D("0.25")),
        ({"ratio": [9, 3]}, 3), ({"mod": [7, 3]}, 1), ({"mod": [-7, 3]}, -1), ({"mod": [7, -3]}, 1),
        ({"neg": 5}, -5), ({"neg": -5}, 5), ({"abs": -5}, 5), ({"abs": 5}, 5), ({"add": [5]}, 5),
    ])
    def test_plain_numbers(self, node, expected):
        assert run(node) == expected

    @pytest.mark.parametrize("node, code", [
        ({"div": [1, 0]}, "DIVISION_BY_ZERO"), ({"ratio": [1, 0]}, "DIVISION_BY_ZERO"),
        ({"mod": [1, 0]}, "DIVISION_BY_ZERO"),
        ({"div": [{"qty": [1, "GiB"]}, {"qty": [0, "GiB"]}]}, "DIVISION_BY_ZERO"),
        ({"avg": {"over": [1, 2], "value": "$item", "weight": 0, "empty": "null"}}, "DIVISION_BY_ZERO"),
    ])
    def test_division_by_zero_is_an_eval_error(self, node, code):
        with pytest.raises(EvalError) as exc:
            run(node)
        assert exc.value.code == code

    def test_non_numeric_operand_is_a_type_error(self):
        with pytest.raises(EvalError) as exc:
            run({"add": [1, "text"]})
        assert exc.value.code == "TYPE_MISMATCH"
        with pytest.raises(EvalError):
            run({"add": [1, True]})

    @pytest.mark.parametrize("mode, positive, negative", [
        ("half_up", 3, -3), ("half_even", 2, -2), ("half_down", 2, -2),
        ("up", 3, -3), ("down", 2, -2), ("ceiling", 3, -2), ("floor", 2, -3),
    ])
    def test_rounding_modes_on_a_tie(self, mode, positive, negative):
        assert run({"round": {"value": 2.5, "mode": mode}}) == positive
        assert run({"round": {"value": -2.5, "mode": mode}}) == negative

    @pytest.mark.parametrize("mode, expected", [
        ("half_up", "1.01"), ("half_even", "1.00"), ("half_down", "1.00"), ("up", "1.01"),
        ("down", "1.00"), ("ceiling", "1.01"), ("floor", "1.00"),
    ])
    def test_rounding_to_digits_uses_the_exact_decimal(self, mode, expected):
        # 1.005 is exactly 1.005 here; binary floating point would give 1.00499...
        assert run({"round": {"value": 1.005, "digits": 2, "mode": mode}}) == D(expected)

    @pytest.mark.parametrize("value, step, mode, expected", [
        (13, 5, "ceiling", 15), (13, 5, "floor", 10), (12.5, 5, "half_up", 15), (12.5, 5, "half_even", 10),
        (10, 5, "ceiling", 10), (0, 5, "ceiling", 0),
    ])
    def test_rounding_to_a_step(self, value, step, mode, expected):
        assert run({"round": {"value": value, "step": step, "mode": mode}}) == expected

    def test_rounding_default_mode_is_half_up_and_digits_zero(self):
        assert run({"round": {"value": 0.5}}) == 1
        assert run({"round": {"value": 1.5}}) == 2

    def test_round_keeps_the_unit_and_converts_a_quantity_step(self):
        result = run({"round": {"value": {"qty": [1000, "MiB"]}, "step": {"qty": [1, "GiB"]}, "mode": "ceiling"}})
        assert result == Quantity(D(1024), "MiB")

    def test_round_unknown_mode_and_non_positive_step(self):
        with pytest.raises(EvalError) as exc:
            run({"round": {"value": 1, "mode": "banker"}})
        assert exc.value.code == "UNKNOWN_ROUNDING"
        with pytest.raises(EvalError) as exc:
            run({"round": {"value": 1, "step": 0}})
        assert exc.value.code == "INVALID_STEP"

    def test_round_of_gap_is_gap(self):
        assert is_gap(run({"round": {"value": "$input.absent"}}, ROOTS))


class TestUnitsInExpressions:
    def test_conversion_in_comparison_and_equality(self):
        assert run({"eq": [{"qty": [1, "GiB"]}, {"qty": [1024, "MiB"]}]}) is True
        assert run({"gt": [{"qty": [1, "GiB"]}, {"qty": [1000, "MiB"]}]}) is True
        assert run({"lt": [{"qty": [1, "GiB"]}, {"qty": [1000, "MiB"]}]}) is False

    def test_addition_takes_unit_of_the_first_operand(self):
        result = run({"add": [{"qty": [1, "GiB"]}, {"qty": [512, "MiB"]}]})
        assert result == Quantity(D("1.5"), "GiB")

    def test_subtraction_and_scalar_multiplication_keep_the_unit(self):
        assert run({"sub": [{"qty": [2, "GiB"]}, {"qty": [512, "MiB"]}]}) == Quantity(D("1.5"), "GiB")
        assert run({"mul": [{"qty": [2, "GiB"]}, 3]}) == Quantity(D(6), "GiB")
        assert run({"mul": [3, {"qty": [2, "GiB"]}]}) == Quantity(D(6), "GiB")
        assert run({"div": [{"qty": [6, "GiB"]}, 3]}) == Quantity(D(2), "GiB")

    def test_two_quantities_of_one_dimension_divide_to_a_plain_ratio(self):
        assert run({"div": [{"qty": [1, "GiB"]}, {"qty": [512, "MiB"]}]}) == 2

    def test_convert_and_magnitude(self):
        assert run({"convert": {"value": {"qty": [1, "GiB"]}, "to": "MiB"}}) == Quantity(D(1024), "MiB")
        assert run({"magnitude": {"value": {"qty": [2048, "MiB"]}, "unit": "GiB"}}) == 2

    @pytest.mark.parametrize("node", [
        {"add": [{"qty": [1, "GiB"]}, {"qty": [1, "vcpu"]}]},
        {"add": [{"qty": [1, "GiB"]}, 1]},
        {"sub": [1, {"qty": [1, "GiB"]}]},
        {"lt": [{"qty": [1, "vcpu"]}, {"qty": [1, "core"]}]},
        {"eq": [{"qty": [1, "GiB"]}, 1]},
        {"mul": [{"qty": [1, "GiB"]}, {"qty": [1, "GiB"]}]},
        {"div": [1, {"qty": [1, "GiB"]}]},
        {"mod": [{"qty": [5, "GiB"]}, 2]},
        {"convert": {"value": {"qty": [1, "GiB"]}, "to": "vcpu"}},
        {"convert": {"value": 5, "to": "GiB"}},
        {"sum": [{"qty": [1, "GiB"]}, {"qty": [1, "vcpu"]}]},
    ])
    def test_incompatible_units_raise_unit_mismatch(self, node):
        with pytest.raises(EvalError) as exc:
            run(node)
        assert exc.value.code == "UNIT_MISMATCH"

    def test_undeclared_unit(self):
        with pytest.raises(EvalError) as exc:
            run({"qty": [1, "parsec"]})
        assert exc.value.code == "UNKNOWN_UNIT"
        with pytest.raises(EvalError) as exc:
            run({"convert": {"value": {"qty": [1, "GiB"]}, "to": "parsec"}})
        assert exc.value.code == "UNKNOWN_UNIT"

    def test_virtual_cpu_and_physical_core_are_never_comparable(self):
        with pytest.raises(EvalError) as exc:
            run({"ge": [{"qty": [8, "vcpu"]}, {"qty": [4, "core"]}]})
        assert exc.value.code == "UNIT_MISMATCH"

    def test_quantity_fields_are_readable_in_references(self):
        assert run("$input.ram.value", ROOTS) == 16
        assert run("$input.ram.unit", ROOTS) == "GiB"


class TestAggregation:
    def test_sum_variants(self):
        assert run({"sum": [1, 2, 3]}) == 6
        assert run({"sum": []}) == 0
        assert run({"sum": {"over": DISKS, "as": "d", "value": "$d.size"}}, ROOTS) == Quantity(D(151), "GiB")
        assert run({"sum": {"over": DISKS, "as": "d", "value": "$d.size", "where": {"eq": ["$d.tier", "fast"]}}},
                   ROOTS) == Quantity(D(150), "GiB")

    def test_sum_of_decimals_is_exact(self):
        assert run({"sum": [0.1, 0.2, 0.3]}) == D("0.6")

    def test_one_gap_makes_the_sum_unavailable(self):
        assert is_gap(run({"sum": [1, "$input.absent"]}, ROOTS))
        assert gap_kinds(run({"sum": [1, None]})) == {"empty"}

    def test_min_max_with_units_and_empty(self):
        smallest = run({"min": {"over": DISKS, "as": "d", "value": "$d.size"}}, ROOTS)
        assert smallest == Quantity(D(1024), "MiB")
        assert run({"max": {"over": DISKS, "as": "d", "value": "$d.size"}}, ROOTS) == Quantity(D(100), "GiB")
        assert run({"min": []}) is None and run({"max": []}) is None
        assert run({"max": [1, 7, 3]}) == 7

    def test_avg_plain_weighted_and_empty_policy(self):
        assert run({"avg": {"over": [1, 2, 6], "value": "$item", "empty": "null"}}) == 3
        roots = {"input": {"l": [{"v": 1, "w": 1}, {"v": 3, "w": 3}]}}
        weighted = run({"avg": {"over": "$input.l", "as": "e",
                                "value": "$e.v", "weight": "$e.w", "empty": "null"}}, roots)
        assert weighted == D("2.5")
        assert run({"avg": {"over": [], "value": "$item", "empty": "null"}}) is None
        assert run({"avg": {"over": [], "value": "$item", "empty": "zero"}}) == 0

    def test_avg_without_empty_policy_is_a_catalog_error(self):
        problems, _ = check_expr({"avg": {"over": "$input.l", "value": "$item"}}, [])
        assert any(code == "INVALID_ARGUMENT" and "empty" in message for code, message, _ in problems)


# ── strings ───────────────────────────────────────────────────────────────────


class TestStrings:
    @pytest.mark.parametrize("node, expected", [
        ({"starts_with": ["app-01", "app-"]}, True), ({"starts_with": ["db-01", "app-"]}, False),
        ({"ends_with": ["a.example.test", ".example.test"]}, True), ({"ends_with": ["x", "y"]}, False),
        ({"contains": ["abcdef", "cd"]}, True), ({"contains": ["abcdef", "zz"]}, False), ({"contains": ["a", ""]}, True),
        ({"lower": "AbC"}, "abc"), ({"upper": "AbC"}, "ABC"),
        ({"concat": ["a", 1, True, None, 2.50]}, "a1true2.5"),
    ])
    def test_string_operators(self, node, expected):
        assert run(node) == expected

    def test_string_operator_on_a_number_is_a_type_error(self):
        with pytest.raises(EvalError):
            run({"lower": 5})

    def test_concat_of_gap_is_gap(self):
        assert is_gap(run({"concat": ["a", "$input.absent"]}, ROOTS))

    def test_matches_format_full_match_and_length(self):
        def check(text):
            return run({"matches_format": {"value": text, "format": "host"}})
        assert check("ab-1") is True
        assert check("ab-1x") is False
        assert check("a-1") is False                 # needs 2..5 letters
        assert check("abcde-9999") is False          # length 10 allowed, but 4 digits do not match {1,3}
        assert check("abcde-999999") is False        # above max_length
        assert gap_kinds(run({"matches_format": {"value": None, "format": "host"}})) == {"empty"}

    def test_concat_length_is_limited(self):
        with pytest.raises(EvalError) as exc:
            run({"concat": ["x" * (MAX_STRING // 2 + 1), "y" * (MAX_STRING // 2 + 1)]})
        assert exc.value.code == "LIMIT_STRING"
        assert len(run({"concat": ["x" * MAX_STRING]})) == MAX_STRING


# ── dates, tables, relations, history ────────────────────────────────────────


class TestDatesTablesRelationsHistory:
    def test_date_operators(self):
        assert run({"date": "2031-02-03"}) == dt.date(2031, 2, 3)
        assert run({"evaluation_date": None}) == dt.date(2031, 6, 2)
        assert run({"event_date": "opened"}) == dt.date(2031, 3, 1)
        assert run({"date_add": {"date": {"date": "2031-01-31"}, "amount": 1, "unit": "calendar_months"}}) == dt.date(2031, 2, 28)
        assert run({"date_diff": {"from": {"date": "2031-01-01"}, "to": {"date": "2031-01-31"}, "unit": "days"}}) == 30

    def test_evaluation_date_is_gap_when_not_frozen(self):
        class NoDate(Svc):
            evaluation_date = None
        assert gap_kinds(evaluate({"evaluation_date": None}, {}, NoDate())) == {"missing"}

    def test_unconfirmed_event_date_is_unavailable(self):
        assert gap_kinds(run({"event_date": "unconfirmed"})) == {"unknown"}
        assert gap_kinds(run({"event_date": "never"})) == {"missing"}

    def test_business_days_need_a_known_calendar(self):
        node = {"date_add": {"date": {"date": "2031-01-03"}, "amount": 1, "unit": "business_days"}}
        with pytest.raises(EvalError) as exc:
            run(node)
        assert exc.value.code == "CALENDAR_REQUIRED"
        with pytest.raises(EvalError) as exc:
            run({"date_add": {**node["date_add"], "calendar": "nope"}})
        assert exc.value.code == "UNKNOWN_CALENDAR"
        result = run({"date_add": {**node["date_add"], "calendar": "std"}})
        assert result == dt.date(2031, 1, 6)       # Friday -> Monday

    def test_in_window(self):
        assert run({"in_window": {"window": "launch"}}) is True
        assert run({"in_window": {"window": "launch", "at": {"date": "2032-01-01"}}}) is False   # until is exclusive
        assert run({"in_window": {"window": "after-open"}}) is True
        assert gap_kinds(run({"in_window": {"window": "after-unconfirmed"}})) == {"unknown"}

    def test_table_lookup_unique_none_and_field(self):
        node = {"table_lookup": {"table": "sizing", "keys": {"cpu": 2, "os": "tux"}, "field": "ram_max"}}
        # cpu 2 / os tux matches the tux row (16) AND the wildcard row (8): ambiguous, never "first match"
        assert gap_kinds(run(node)) == {"ambiguous"}
        only = {"table_lookup": {"table": "sizing", "keys": {"cpu": 2, "os": "bsd"}, "field": "ram_max"}}
        assert run(only) == 8
        assert run({"table_lookup": {"table": "sizing", "keys": {"cpu": 99, "os": "bsd"}}}) is None

    def test_table_lookup_priority_decides_and_ties_stay_ambiguous(self):
        assert run({"table_lookup": {"table": "prio", "keys": {"k": 1}, "field": "v"}}) == "b"
        assert gap_kinds(run({"table_lookup": {"table": "dup", "keys": {"k": 1}}})) == {"ambiguous"}

    def test_table_lookup_key_gap_and_null(self):
        assert is_gap(run({"table_lookup": {"table": "prio", "keys": {"k": "$input.absent"}}}, ROOTS))
        assert gap_kinds(run({"table_lookup": {"table": "prio", "keys": {"k": None}}})) == {"empty"}

    def test_table_rows_partial_keys(self):
        rows = run({"table_rows": {"table": "sizing", "keys": {"os": "tux"}}})
        assert [r["ram_max"] for r in rows] == [16, 64, 8]    # the "*" row matches every key value
        assert len(run({"table_rows": {"table": "sizing"}})) == 3

    def test_range_cells_are_inclusive(self):
        node = {"table_rows": {"table": "sizing", "keys": {"cpu": 4}}}
        assert [r["ram_max"] for r in run(node)] == [16, 8]
        node = {"table_rows": {"table": "sizing", "keys": {"cpu": 5}}}
        assert [r["ram_max"] for r in run(node)] == [64, 8]

    def test_members_known_group_role_and_unknown_group(self):
        assert [m["id"] for m in run({"members": {"group": "cluster-a"}})] == ["n1", "n2", "q1"]
        assert [m["id"] for m in run({"members": {"group": "cluster-a", "role": "quorum"}})] == ["q1"]
        assert gap_kinds(run({"members": {"group": "ghost"}})) == {"missing"}
        assert is_gap(run({"members": {"group": "$input.absent"}}, ROOTS))

    def test_changed_and_delta(self):
        assert run({"changed": "ram"}, ROOTS) is True
        assert run({"changed": "cpu"}, ROOTS) is False
        assert run({"delta": "ram"}, ROOTS) == Quantity(D(8), "GiB")
        assert run({"delta": "cpu"}, ROOTS) == 0

    def test_changed_without_existing_configuration_is_not_applicable(self):
        roots = {"input": ROOTS["input"]}
        assert gap_kinds(run({"changed": "ram"}, roots)) == {"not_applicable"}
        assert gap_kinds(run({"delta": "ram"}, roots)) == {"not_applicable"}

    def test_sub_of_two_dates_is_not_a_python_object(self):
        """Dates take no part in arithmetic; `date_diff` is the way to subtract them."""
        with pytest.raises(EvalError) as refused:
            run({"sub": [{"date": "2031-01-02"}, {"date": "2031-01-01"}]})
        assert refused.value.code == "TYPE_MISMATCH"


# ── infix short form ──────────────────────────────────────────────────────────

INFIX_PAIRS = [
    ("input.a + input.b * 2", {"add": ["$input.a", {"mul": ["$input.b", 2]}]}),
    ("(input.a + input.b) * 2", {"mul": [{"add": ["$input.a", "$input.b"]}, 2]}),
    ("input.n - 1 - 1", {"sub": [{"sub": ["$input.n", 1]}, 1]}),
    ("input.n / 2", {"div": ["$input.n", 2]}),
    ("input.n % 3", {"mod": ["$input.n", 3]}),
    ("input.n <= 4 * input.cpu", {"le": ["$input.n", {"mul": [4, "$input.cpu"]}]}),
    ("input.a == 1 and input.b == 2", {"all": [{"eq": ["$input.a", 1]}, {"eq": ["$input.b", 2]}]}),
    ("input.a == 9 or input.b == 2", {"any": [{"eq": ["$input.a", 9]}, {"eq": ["$input.b", 2]}]}),
    ("not input.no", {"not": "$input.no"}),
    ("1 < input.n < 9", {"all": [{"lt": [1, "$input.n"]}, {"lt": ["$input.n", 9]}]}),
    ("input.a in [1, 2]", {"in": ["$input.a", [1, 2]]}),
    ("input.a not in [3, 4]", {"not_in": ["$input.a", [3, 4]]}),
    ("input.a != 3", {"ne": ["$input.a", 3]}),
    ("'yes' if input.flag else 'no'", {"if": {"when": "$input.flag", "then": "yes", "else": "no"}}),
    ("-input.n", {"neg": "$input.n"}),
    ("sum(input.tags_n)", {"sum": "$input.tags_n"}),
    ("lower(input.name) == 'alpha-1'", {"eq": [{"lower": "$input.name"}, "alpha-1"]}),
    ("round(value=input.n, step=2, mode='ceiling')", {"round": {"value": "$input.n", "step": 2, "mode": "ceiling"}}),
    ("input.disks[1].id", "$input.disks[1].id"),
    ("input['name']", "$input.name"),
    ("true", True), ("false", False), ("None", None), ("null", None), ("7", 7), ("'text'", "text"),
]


class TestInfixShortForm:
    @pytest.mark.parametrize("infix, node", INFIX_PAIRS)
    def test_parses_to_the_yaml_form(self, infix, node):
        assert parse_infix(infix) == node

    @pytest.mark.parametrize("infix, node", INFIX_PAIRS)
    def test_evaluates_like_the_yaml_form(self, infix, node):
        roots = {"input": {**ROOTS["input"], "tags_n": [1, 2, 3]}}
        assert run({"expr": infix}, roots) == run(node, roots)

    def test_float_literal_becomes_exact_decimal(self):
        assert run({"expr": "0.1 + 0.2 == 0.3"}) is True

    def test_string_literal_starting_with_dollar_is_not_a_reference(self):
        assert run({"expr": "'$input.a'"}, ROOTS) == "$input.a"

    def test_expr_nested_inside_yaml_nodes_and_check_expr(self):
        node = {"all": [{"expr": "input.a < input.b"}, {"ge": ["$input.cpu", 2]}]}
        assert run(node, ROOTS) is True
        problems, _ = check_expr(node, [])
        assert problems == []

    def test_unsupported_syntax_is_a_clean_eval_error(self):
        for text in ("input.a +", "1 +* 2", "", "input.a is None", "~1", "1 << 2", "input.a // 2"):
            with pytest.raises(EvalError):
                parse_infix(text)

    def test_non_string_expr_is_rejected(self):
        with pytest.raises(EvalError) as exc:
            parse_infix(5)
        assert exc.value.code == "INVALID_EXPRESSION"

    def test_positional_and_named_arguments_cannot_be_mixed(self):
        with pytest.raises(EvalError):
            parse_infix("round(input.a, mode='up')")

    def test_keyword_splat_is_rejected(self):
        with pytest.raises(EvalError):
            parse_infix("round(value=1, **x)")

    def test_nul_byte_is_a_clean_eval_error(self):
        with pytest.raises(EvalError):
            parse_infix("input.a\x00")


# ── static validation ─────────────────────────────────────────────────────────


def codes(node, known=()):
    return [code for code, _message, _path in check_expr(node, known)[0]]


class TestCheckExpr:
    def test_valid_expression_has_no_problems(self):
        node = {"all": [{"ge": ["$input.a", 1]}, {"filter": {"over": "$input.l", "as": "d", "where": "$d.ok"}}]}
        assert check_expr(node)[0] == []

    def test_unknown_operator(self):
        assert codes({"frobnicate": [1]}) == ["UNKNOWN_OPERATOR"]
        assert codes({"expr": "frobnicate(1)"}) == ["UNKNOWN_OPERATOR"]

    def test_unknown_namespace_or_variable(self):
        assert codes("$bogus.x") == ["INVALID_REFERENCE"]
        assert codes({"ref": "bogus.x"}) == ["INVALID_REFERENCE"]
        assert codes({"map": {"over": "$input.l", "as": "d", "value": "$e.x"}}) == ["INVALID_REFERENCE"]

    def test_bound_variable_is_known_only_inside_its_operator(self):
        assert codes({"map": {"over": "$input.l", "as": "d", "value": "$d.x"}}) == []
        assert codes({"all": [{"map": {"over": "$input.l", "as": "d", "value": "$d.x"}}, "$d.x"]}) == ["INVALID_REFERENCE"]

    def test_let_variable_scoping(self):
        assert codes({"let": {"vars": {"t": 1}, "in": "$t"}}) == []
        assert codes({"all": [{"let": {"vars": {"t": 1}, "in": "$t"}}, "$t"]}) == ["INVALID_REFERENCE"]

    @pytest.mark.parametrize("node", [
        {"eq": [1, 2, 3]}, {"eq": [1]}, {"sub": [1]}, {"all": []}, {"implies": [True]}, {"get": [1]},
        {"get": [1, 2, 3, 4]},
    ])
    def test_wrong_arity(self, node):
        assert codes(node) == ["INVALID_ARGUMENT"]

    @pytest.mark.parametrize("node", [
        {"if": {"then": 1}},                                   # missing required named argument
        {"between": {"min": 1}},
        {"between": {"value": 1, "bogus": 2}},                 # unknown named argument
        {"filter": {"over": "$input.l", "as": "d", "where": True, "extra": 1}},
        {"round": {"value": 1, "mode": "banker"}},
        {"date_add": {"date": "x", "amount": 1, "unit": "fortnights"}},
        {"avg": {"over": "$input.l", "value": "$item"}},
        {"between": 5},                                        # named operator without a mapping
    ])
    def test_named_argument_problems(self, node):
        assert "INVALID_ARGUMENT" in codes(node, ["item"])

    def test_operator_mapping_must_have_exactly_one_key(self):
        assert codes({"eq": [1, 1], "ne": [1, 2]}) == ["INVALID_EXPRESSION"]
        assert codes({}) == ["INVALID_EXPRESSION"]

    def test_catalog_references_are_collected_not_resolved(self):
        node = {"all": [{"param": "p1"}, {"def": "d1"}, {"in_window": {"window": "w1"}},
                        {"matches_format": {"value": "x", "format": "f1"}},
                        {"table_lookup": {"table": "t1", "keys": {"k": 1}}},
                        {"lookup": {"section": "options", "id": "o"}}, {"event_date": "e1"}]}
        _problems, references = check_expr(node)
        assert {(kind, name) for kind, name, _ in references} == {
            ("parameters", "p1"), ("definitions", "d1"), ("windows", "w1"), ("formats", "f1"),
            ("tables", "t1"), ("section", "options"), ("events", "e1")}

    def test_literal_content_is_not_validated(self):
        assert codes({"literal": {"frobnicate": 1, "x": "$bogus.y"}}) == []

    def test_infix_problems_are_reported_with_position(self):
        problems, _ = check_expr({"all": [True, {"expr": "1 +"}]})
        assert [(c, p) for c, _m, p in problems] == [("INVALID_EXPRESSION", (("all", 1, "expr")))]

    @pytest.mark.parametrize("name", sorted(n for n in OPS if n != "first"))
    def test_every_documented_example_is_valid(self, name):
        spec = OPS[name]
        assert spec.doc and spec.example and spec.category
        node = yaml.safe_load(spec.example)
        problems, _ = check_expr(node, ["row", "r", "d", "n", "item"])
        assert problems == []

    def test_example_of_first_is_valid(self):
        problems, _ = check_expr(yaml.safe_load(OPS["first"].example), ["row", "r", "d", "n", "item"])
        assert problems == []


# ── limits ────────────────────────────────────────────────────────────────────


def nested_not(depth, leaf=True):
    node = leaf
    for _ in range(depth):
        node = {"not": node}
    return node


class TestLimits:
    def test_depth_boundary(self):
        assert codes(nested_not(MAX_EXPR_DEPTH)) == []
        assert codes(nested_not(MAX_EXPR_DEPTH + 1)) == ["EXPR_TOO_DEEP"]

    def test_node_count_boundary(self):
        assert codes(list(range(MAX_EXPR_NODES - 1))) == []
        assert codes(list(range(MAX_EXPR_NODES))) == ["EXPR_TOO_LARGE"]

    def test_node_count_problem_is_reported_once(self):
        assert codes(list(range(MAX_EXPR_NODES * 3))) == ["EXPR_TOO_LARGE"]

    def test_infix_length(self):
        within = "[" + ",".join(["1"] * 250) + "]"
        assert len(within) <= MAX_INFIX_LENGTH and codes({"expr": within}) == []
        too_long = "[" + ",".join(["1"] * 301) + "]"
        assert len(too_long) > MAX_INFIX_LENGTH
        assert codes({"expr": too_long}) == ["EXPR_TOO_LARGE"]
        with pytest.raises(EvalError) as exc:
            parse_infix("x" * (MAX_INFIX_LENGTH + 1))
        assert exc.value.code == "EXPR_TOO_LARGE"

    def test_collection_size_limit_at_runtime(self):
        ok = {"input": {"l": list(range(MAX_COLLECTION))}}
        assert run({"count": {"over": "$input.l"}}, ok) == MAX_COLLECTION
        too_big = {"input": {"l": list(range(MAX_COLLECTION + 1))}}
        with pytest.raises(EvalError) as exc:
            run({"count": {"over": "$input.l"}}, too_big)
        assert exc.value.code == "LIMIT_COLLECTION"

    def test_flatten_cannot_build_an_oversized_collection(self):
        chunk = list(range(MAX_COLLECTION // 2 + 1))
        with pytest.raises(EvalError) as exc:
            run({"flatten": [chunk, chunk]})
        assert exc.value.code == "LIMIT_COLLECTION"

    def test_step_budget(self):
        node = {"add": list(range(1, 200))}
        assert run(node, budget=Budget(steps=10_000)) == sum(range(1, 200))
        with pytest.raises(EvalError) as exc:
            run(node, budget=Budget(steps=100))
        assert exc.value.code == "LIMIT_STEPS"

    def test_step_budget_is_shared_by_one_evaluator(self):
        evaluator = Evaluator({}, Svc(), Budget(steps=50))
        evaluator.eval({"add": list(range(1, 20))})
        with pytest.raises(EvalError) as exc:
            for _ in range(5):
                evaluator.eval({"add": list(range(1, 20))})
        assert exc.value.code == "LIMIT_STEPS"

    def test_time_budget(self):
        node = {"add": list(range(1, 2000))}
        with pytest.raises(EvalError) as exc:
            run(node, budget=Budget(steps=10 ** 9, seconds=-1))
        assert exc.value.code == "LIMIT_TIME"

    def test_time_budget_is_not_hit_by_a_normal_evaluation(self):
        assert run({"add": list(range(1, 2000))}, budget=Budget(steps=10 ** 9, seconds=30)) == sum(range(1, 2000))

    def test_budget_object_counts_down(self):
        budget = Budget(steps=3)
        budget.tick()
        budget.tick(2)
        with pytest.raises(EvalError) as exc:
            budget.tick()
        assert exc.value.code == "LIMIT_STEPS"

    def test_definition_nesting_is_limited(self):
        class Chain(Svc):
            def definition(self, name):
                return {"def": f"d{int(name[1:]) + 1}"}
        with pytest.raises(EvalError) as exc:
            evaluate({"def": "d0"}, {}, Chain())
        assert exc.value.code == "LIMIT_DEPTH"

    def test_evaluator_enforces_its_own_depth_limit(self):
        with pytest.raises(EvalError):
            run(nested_not(5000))

    def test_evaluation_cost_is_bounded_for_nested_iteration(self):
        roots = {"input": {"l": list(range(300))}}
        node = {"count": {"over": "$input.l", "as": "a", "where": {"some": {
            "over": "$input.l", "as": "b", "satisfy": {"eq": ["$a", "$b"]}}}}}
        with pytest.raises(EvalError) as exc:
            run(node, roots, budget=Budget(steps=20_000))
        assert exc.value.code == "LIMIT_STEPS"


class TestPatterns:
    @pytest.mark.parametrize("pattern", [
        r"[a-z][a-z0-9-]{1,30}[a-z0-9]", r"CC-[0-9]{4}", r"^(?:ab|cd)+$", r"(a{1,3}){1,3}", r"\d+(\.\d+)?", r"a*b*",
    ])
    def test_accepts_bounded_patterns(self, pattern):
        assert check_pattern(pattern) is None

    @pytest.mark.parametrize("pattern", [r"(a+)+", r"(a*)*", r"(a+)*b", r"(?:a+)+", r"(a|b+)+", r"((a+)b)+", r"(a++)+"])
    def test_rejects_nested_unbounded_repetition(self, pattern):
        assert "nested unbounded repetition" in check_pattern(pattern)

    @pytest.mark.parametrize("pattern", [r"(a)\1", r"(?P<x>a)(?P=x)", r"a(?=b)", r"a(?!b)", r"(?<=a)b", r"(?<!a)b",
                                         r"(a)?(?(1)b|c)"])
    def test_rejects_backreferences_and_lookaround(self, pattern):
        assert "back-references and look-around" in check_pattern(pattern)

    def test_rejects_unparsable_and_oversized_patterns(self):
        assert "invalid pattern" in check_pattern("(")
        assert "longer than" in check_pattern("a" * (MAX_PATTERN_LENGTH + 1))
        assert check_pattern("a" * MAX_PATTERN_LENGTH) is None

    def test_accepted_pattern_does_not_backtrack_catastrophically(self):
        import re
        pattern = r"(?:ab|cd)+$"
        assert check_pattern(pattern) is None
        started = time.monotonic()
        re.compile(pattern).fullmatch("ab" * 5000 + "x")
        assert time.monotonic() - started < 2

    def test_nested_repetition_inside_an_atomic_group_is_rejected(self):
        assert check_pattern(r"(?>(a+)+$)") is not None


# ── safety: no way to reach the host language ─────────────────────────────────


class Secret:
    hidden = "must never be readable"

    def method(self):  # pragma: no cover - must never run
        raise AssertionError("a Python method was called from an expression")


HOSTILE_INFIX = [
    "__class__", "().__class__", "(1).__class__", "[].__class__.__mro__", "input.a.__class__", "input.__dict__",
    "lambda x: x", "(lambda: 1)()", "[x for x in input.tags]", "{x: 1 for x in input.tags}", "(x for x in [1])",
    "input.name.upper()", "input.tags.append(1)", "2 ** 8", "input.a ** 2", "f'{input.a}'", "f'{__import__(\"os\")}'",
    "__import__('os')", "__import__('os').system('true')", "exec('1')", "eval('1')", "open('/etc/hostname')",
    "getattr(input, 'a')", "type(input)", "print(1)", "input.a if True else open('x')",
    "(x := 1)", "input.tags[0:2]", "input.tags[::-1]", "{1: 2}", "{1, 2}", "b'bytes'", "1j", "...", "not_a_call()",
    "input.a @ input.b", "input.a & 1", "input.a | 1", "input.a ^ 1", "input.a >> 1", "input.a // 2", "~input.a",
    "input.a is None", "input.a is not None", "[*input.tags]", "sum(*input.tags)", "sum(**{})", "input.a.b.c.__globals__",
]


class TestNoHostLanguageEscape:
    @pytest.mark.parametrize("text", HOSTILE_INFIX)
    def test_hostile_infix_never_executes_or_leaks_python_objects(self, text):
        roots = {"input": {**ROOTS["input"], "secret": Secret()}}
        try:
            result = run({"expr": text}, roots)
        except EvalError:
            return                                      # rejected: the expected outcome
        # Tolerated: it parsed as a plain reference and resolved to an unavailable value.
        assert is_gap(result), f"{text!r} evaluated to {result!r}"

    @pytest.mark.parametrize("text", HOSTILE_INFIX)
    def test_hostile_infix_is_also_visible_to_static_validation(self, text):
        try:
            problems, _ = check_expr({"expr": text}, [])
        except EvalError:                                # pragma: no cover - would be a regression
            pytest.fail("check_expr must report, not raise")
        parsed_ok = True
        try:
            parse_infix(text)
        except EvalError:
            parsed_ok = False
        # Either a catalog problem is reported, or the text is a harmless reference-only expression.
        assert problems or parsed_ok

    def test_only_documented_operators_are_callable_from_infix(self):
        for name in ("exec", "eval", "open", "getattr", "__import__", "compile", "globals", "vars", "input"):
            assert name not in OPS
            with pytest.raises(EvalError) as exc:
                parse_infix(f"{name}(1)")
            assert exc.value.code == "UNKNOWN_OPERATOR"

    def test_attributes_of_arbitrary_python_objects_are_not_readable(self):
        roots = {"input": {"secret": Secret()}}
        for path in ("$input.secret.hidden", "$input.secret.method", "$input.secret.__class__"):
            with pytest.raises(EvalError) as exc:
                run(path, roots)
            assert exc.value.code == "INVALID_REFERENCE"

    @pytest.mark.parametrize("path", ["$input.ram.__class__", "$input.ram.__dict__", "$input.ram.__init__",
                                      "$input.name.__class__"])
    def test_dunder_paths_on_engine_values_are_refused(self, path):
        with pytest.raises(EvalError):
            run(path, ROOTS)

    def test_dunder_keys_of_a_mapping_are_plain_missing_keys(self):
        assert gap_kinds(run("$input.__class__", ROOTS)) == {"missing"}
        assert gap_kinds(run({"get": ["$input", "__class__"]}, ROOTS)) == {"missing"}

    @pytest.mark.parametrize("node", [
        {"__class__": 1}, {"__import__": "os"}, {"exec": "1"}, {"lambda": 1}, {"getattr": ["$input", "a"]},
    ])
    def test_unknown_yaml_operators_do_not_resolve_to_python_callables(self, node):
        with pytest.raises(EvalError) as exc:
            run(node, ROOTS)
        assert exc.value.code == "UNKNOWN_OPERATOR"
        assert codes(node) == ["UNKNOWN_OPERATOR"]

    def test_ref_operator_cannot_escape_through_path_syntax(self):
        for path in ("input.__class__.__mro__", "input[0]", "__builtins__", "input.a.__class__"):
            try:
                result = run({"ref": path}, ROOTS)
            except EvalError:
                continue
            assert is_gap(result)


# ── message rendering ─────────────────────────────────────────────────────────


class TestMessages:
    def render(self, template, roots=None):
        evaluator = Evaluator(roots or ROOTS, Svc())
        return render_message(template, evaluator, {})

    def test_placeholders_and_quantities(self):
        assert self.render("{input.cpu} vCPU, {input.ram} RAM") == "4 vCPU, 16 GiB RAM"

    def test_unresolvable_placeholder_renders_question_mark(self):
        assert self.render("{input.absent} / {nothing.here} / {input.unknown}") == "? / ? / ?"

    def test_format_specs(self):
        assert self.render("{input.cpu:.2f}") == "4.00"
        assert self.render("{input.ram:.1f}") == "16.0 GiB"
        assert self.render("{input.name:>9}") == "  Alpha-1"
        roots = {"input": {"x": D("2.75")}}
        assert self.render("{input.x:d}", roots) == "2"

    def test_literal_braces_without_identifier_are_untouched(self):
        assert self.render("{} and { 1 }") == "{} and { 1 }"

    def test_message_cannot_fail_an_evaluation(self):
        assert self.render("{input.name:.2f}") == "Alpha-1"       # a number spec on text falls back to display

    def test_rendered_message_is_truncated(self):
        assert len(self.render("{input.name}" * 5000)) == MAX_STRING

    @pytest.mark.parametrize("template, ok", [
        ("{input.a:.2f}", True), ("{input.a:>10}", True), ("{input.a:d}", True), ("{input.a:s}", True),
        ("{input.a:x}", False), ("{input.a:%Y}", False), ("{input.a:,}", False), ("{input.a:.123f}", False),
        ("plain text", True),
    ])
    def test_check_message_allows_only_a_small_spec_subset(self, template, ok):
        assert (check_message(template) is None) is ok
