"""Unit tests of the evaluation service on small, purpose-built synthetic catalogs."""
from __future__ import annotations

from typing import Any

import pytest
from support import load

from app.engine import CatalogError, Engine

# ── helpers ───────────────────────────────────────────────────────────────────

UNITS = [{"id": "GiB", "dimension": "data", "factor": 1073741824}, {"id": "MiB", "dimension": "data", "factor": 1048576},
         {"id": "vcpu", "dimension": "cpu"}]
ROLES = [{"id": "boss", "grants": {"permissions": ["perm:boss"]}}]
APPROVALS = [{"id": "ap", "decision": "internal_decision", "roles": ["boss"]}]


def fld(field_id: str, kind: str = "integer", **extra: Any) -> dict:
    return {"id": field_id, "type": kind, **extra}


def make(tmp_path, products=None, **sections) -> Engine:
    """An Engine on a one-file catalog. ``products`` defaults to one product ``p`` without fields."""
    base = {"units": UNITS, "roles": ROLES, "approval_types": APPROVALS}
    base.update(sections)
    base["products"] = products if products is not None else [{"id": "p"}]
    return Engine(load(tmp_path, base))


def run(engine: Engine, values: dict | None = None, product: str = "p", **request: Any) -> dict:
    return engine.evaluate({"product": product, "values": values or {}, **request})


def check(result: dict, check_id: str) -> dict:
    found = [c for c in result["checks"] if c["id"] == check_id]
    assert len(found) == 1, f"{check_id!r} not unique/present in {[c['id'] for c in result['checks']]}"
    return found[0]


def outcomes(result: dict) -> dict[str, str]:
    return {c["id"]: c["outcome"] for c in result["checks"]}


def open_codes(result: dict) -> set[str]:
    return {c["code"] for c in result["checks"] if c["outcome"] not in ("passed", "not_applicable")}


# ── product resolution ────────────────────────────────────────────────────────


class TestProductResolution:
    @pytest.fixture()
    def engine(self, tmp_path):
        return make(tmp_path, [{"id": "base", "abstract": True, "fields": [fld("x")]}, {"id": "p", "extends": "base"}])

    def test_required_unknown_and_abstract_product_are_three_different_results(self, engine):
        missing = engine.evaluate({})
        unknown = engine.evaluate({"product": "ghost"})
        abstract = engine.evaluate({"product": "base"})
        assert (check(missing, "product")["outcome"], check(missing, "product")["code"]) == ("needs_input", "PRODUCT_REQUIRED")
        assert (check(unknown, "product")["outcome"], check(unknown, "product")["code"]) == ("failed", "UNKNOWN_PRODUCT")
        assert (check(abstract, "product")["outcome"], check(abstract, "product")["code"]) == ("failed", "PRODUCT_NOT_ORDERABLE")
        assert missing["completeness"] == "incomplete"
        assert all(r["orderable"] is False for r in (missing, unknown, abstract))
        assert missing["needs_input"] == [{"path": "product", "reason": "missing", "checks": ["product"]}]

    def test_empty_string_counts_as_no_product(self, engine):
        assert check(engine.evaluate({"product": ""}), "product")["code"] == "PRODUCT_REQUIRED"

    def test_no_further_checks_run_without_a_product(self, engine):
        assert [c["id"] for c in engine.evaluate({"product": "ghost", "values": {"x": 1}})["checks"]] == ["product"]

    def test_inherited_concrete_product_evaluates(self, engine):
        result = engine.evaluate({"product": "p", "values": {"x": 1}})
        assert result["orderable"] is True and result["product"] == "p"

    def test_engine_never_raises_for_odd_requests(self, engine):
        for request in ({"product": 5}, {"product": ["p"]}, {"product": "p", "values": [1]}, {"product": "p", "values": "x"},
                        {"product": "p", "values": {"x": {"nested": 1}}}, {"product": "p", "existing": {"x": 1}},
                        {"product": "p", "context": {"evaluation_date": "2031-01-01"}}):
            result = engine.evaluate(request)
            assert result["orderable"] in (True, False) and "checks" in result

    def test_orderable_needs_at_least_one_passed_check(self, engine):
        for request in ({}, {"product": "ghost"}, {"product": "base"}, {"product": "p", "values": {"x": 1}},
                        {"product": "p"}, {"product": "p", "values": {"x": "bad"}}):
            result = engine.evaluate(request)
            if result["orderable"]:
                assert "passed" in result["summary"]
                assert result["blockers"] == [] and result["completeness"] == "complete"
        assert "passed" not in engine.evaluate({})["summary"]

    def test_revision_depends_on_product_and_values_only(self, engine):
        a = engine.evaluate({"product": "p", "values": {"x": 1}})
        b = engine.evaluate({"product": "p", "values": {"x": 1}, "context": {"actor": {"id": "someone"}}})
        c = engine.evaluate({"product": "p", "values": {"x": 2}})
        assert a["revision"] == b["revision"] != c["revision"]

    def test_catalog_identity_is_part_of_every_result(self, engine):
        assert engine.evaluate({})["catalog"] == engine.catalog.describe()


# ── fields: typing, domains, required ────────────────────────────────────────


class TestFieldTyping:
    @pytest.fixture()
    def engine(self, tmp_path):
        return make(tmp_path, [{"id": "p", "fields": [
            fld("n"), fld("dec", "decimal"), fld("flag", "boolean"), fld("text", "string", max_length=5),
            fld("when", "date"), fld("mem", "quantity", unit="GiB"), fld("mode", "enum", values=["a", "b", 3]),
            fld("ident", "identifier"),
        ]}])

    @pytest.mark.parametrize("field, value, ok", [
        ("n", 4, True), ("n", "4", False), ("n", 4.5, False), ("n", True, False), ("n", None, True),
        ("dec", "1.25", True), ("dec", 1.25, True), ("dec", "abc", False), ("dec", True, False),
        ("flag", True, True), ("flag", 1, False), ("flag", "true", False),
        ("text", "abcde", True), ("text", "abcdef", False), ("text", 5, False),
        ("when", "2031-01-02", True), ("when", "02.01.2031", False),
        ("mem", "8 GiB", True), ("mem", "8192 MiB", True), ("mem", 8, True), ("mem", "8 vcpu", False), ("mem", "8 parsec", False),
        ("mode", "a", True), ("mode", "c", False), ("mode", 3, True), ("mode", "3", False), ("mode", ["a"], False),
        ("ident", "ok-name_1", True), ("ident", "no spaces", False),
    ])
    def test_value_is_accepted_or_reported(self, engine, field, value, ok):
        result = run(engine, {field: value})
        problems = [c for c in result["checks"] if c["source"] == "field" and c["outcome"] == "failed"]
        assert (not problems) is ok, problems

    def test_decimal_values_stay_exact(self, engine):
        assert run(engine, {"dec": "0.1"})["values"]["dec"] == "0.1"
        assert run(engine, {"dec": 2.0})["values"]["dec"] == 2

    def test_quantity_keeps_its_original_unit_in_the_result(self, engine):
        assert run(engine, {"mem": "8192 MiB"})["values"]["mem"] == {"value": 8192, "unit": "MiB"}
        assert run(engine, {"mem": 8})["values"]["mem"] == {"value": 8, "unit": "GiB"}

    def test_undeclared_field_is_reported_and_blocks(self, engine):
        result = run(engine, {"ghost": 1, "n": 1})
        found = check(result, "field:ghost:undeclared_field")
        assert found["outcome"] == "failed" and found["effect"] == "block" and found["paths"] == ["input.ghost"]
        assert "ghost" not in result["values"] and result["orderable"] is False

    def test_wrong_shape_of_the_whole_input(self, engine):
        assert any(c["code"] == "FIELD_TYPE" for c in run(engine, [1])["checks"])  # type: ignore[arg-type]

    def test_input_states_unknown_and_not_applicable(self, engine):
        unknown = run(engine, {"n": {"$state": "unknown"}})
        assert unknown["values"]["n"] == {"$state": "unknown"}
        na = run(engine, {"n": {"$state": "not_applicable"}})
        assert na["values"]["n"] == {"$state": "not_applicable"}
        bad = run(engine, {"n": {"$state": "dunno"}})
        assert check(bad, "field:n:field_type")["outcome"] == "failed"

    def test_explicit_null_is_kept_as_a_value(self, engine):
        assert run(engine, {"n": None})["values"]["n"] is None
        assert "n" not in run(engine, {})["values"]


class TestRequiredAndDefaults:
    @pytest.fixture()
    def engine(self, tmp_path):
        return make(tmp_path, [{"id": "p", "fields": [
            fld("needed", required=True), fld("tier", "string"), fld("gold_only", required={"eq": ["$input.tier", "gold"]}),
            fld("label", "string", default="none"), fld("items", "list", items=fld("item", "string"), required=True),
        ]}])

    def test_required_field_missing_is_needs_input(self, engine):
        result = run(engine, {"items": ["a"]})
        found = check(result, "field:needed:required")
        assert (found["outcome"], found["code"], found["effect"]) == ("needs_input", "REQUIRED", "block")
        assert found["missing"] == [{"path": "input.needed", "reason": "missing"}]
        assert result["completeness"] == "incomplete" and result["orderable"] is False
        assert {"path": "input.needed", "reason": "missing", "checks": ["field:needed:required"]} in result["needs_input"]

    def test_required_null_and_empty_collection_need_input(self, engine):
        result = run(engine, {"needed": None, "items": []})
        assert check(result, "field:needed:required")["missing"][0]["reason"] == "empty"
        assert check(result, "field:items:required")["outcome"] == "needs_input"

    def test_required_field_declared_unknown_is_unresolved_not_missing(self, engine):
        result = run(engine, {"needed": {"$state": "unknown"}, "items": ["a"]})
        found = check(result, "field:needed:required")
        assert (found["outcome"], found["code"]) == ("unresolved", "VALUE_UNKNOWN")
        assert result["completeness"] == "unresolved"

    def test_conditionally_required(self, engine):
        base = {"needed": 1, "items": ["a"]}
        assert run(engine, {**base, "tier": "gold"}) ["field_states"]["gold_only"]["required"] is True
        assert check(run(engine, {**base, "tier": "gold"}), "field:gold_only:required")["outcome"] == "needs_input"
        silver = run(engine, {**base, "tier": "silver"})
        assert silver["field_states"]["gold_only"]["required"] is False
        assert "field:gold_only:required" not in outcomes(silver) and silver["orderable"] is True

    def test_condition_that_cannot_be_decided_is_not_silently_optional(self, engine):
        result = run(engine, {"needed": 1, "items": ["a"]})          # tier is missing: unknown whether required
        found = check(result, "field:gold_only:required")
        assert found["outcome"] == "needs_input" and result["orderable"] is False

    def test_default_is_applied_and_reported(self, engine):
        result = run(engine, {"needed": 1, "items": ["a"]})
        assert result["values"]["label"] == "none" and "label" in result["defaults_applied"]
        explicit = run(engine, {"needed": 1, "items": ["a"], "label": "mine"})
        assert explicit["values"]["label"] == "mine" and "label" not in explicit["defaults_applied"]

    def test_all_satisfied_is_orderable(self, engine):
        assert run(engine, {"needed": 1, "items": ["a"], "tier": "silver"})["orderable"] is True


class TestDomains:
    def engine(self, tmp_path, domain, **field):
        return make(tmp_path, [{"id": "p", "fields": [fld("x", domain=domain, **field), fld("tier", "string")]}])

    def verdict(self, engine, value, **extra):
        result = run(engine, {"x": value, **extra})
        return check(result, "field:x:domain")["outcome"]

    def test_field_without_domain_is_unrestricted(self, tmp_path):
        engine = make(tmp_path, [{"id": "p", "fields": [fld("x")]}])
        result = run(engine, {"x": 10 ** 9})
        assert "field:x:domain" not in outcomes(result) and result["orderable"] is True

    def test_explicitly_empty_domain_allows_nothing(self, tmp_path):
        engine = self.engine(tmp_path, {"values": []})
        for value in (0, 1, 5, -3):
            assert self.verdict(engine, value) == "failed"
        found = check(run(engine, {"x": 1}), "field:x:domain")
        assert found["code"] == "OUTSIDE_DOMAIN" and found["effect"] == "block"
        assert run(engine, {"x": 1})["orderable"] is False

    def test_discrete_values_are_not_a_range(self, tmp_path):
        engine = self.engine(tmp_path, {"values": [2, 4, 8]})
        assert [self.verdict(engine, v) for v in (2, 4, 8)] == ["passed"] * 3
        assert [self.verdict(engine, v) for v in (1, 3, 5, 6, 7, 9, 100)] == ["failed"] * 7

    def test_intervals_and_discrete_values_combine(self, tmp_path):
        engine = self.engine(tmp_path, {"values": [100], "intervals": [{"min": 1, "max": 8}]})
        assert [self.verdict(engine, v) for v in (1, 5, 8, 100)] == ["passed"] * 4
        assert [self.verdict(engine, v) for v in (0, 9, 99)] == ["failed"] * 3

    def test_interval_bounds_inclusive_by_default_and_exclusive_on_request(self, tmp_path):
        engine = self.engine(tmp_path, {"intervals": [{"min": 1, "max": 8, "min_inclusive": False, "max_inclusive": False}]})
        assert [self.verdict(engine, v) for v in (1, 2, 7, 8)] == ["failed", "passed", "passed", "failed"]
        closed = self.engine(tmp_path / "c", {"intervals": [{"min": 1, "max": 8}]})
        assert [self.verdict(closed, v) for v in (0, 1, 8, 9)] == ["failed", "passed", "passed", "failed"]

    def test_open_ended_intervals(self, tmp_path):
        engine = self.engine(tmp_path, {"intervals": [{"min": 10}]})
        assert [self.verdict(engine, v) for v in (9, 10, 10 ** 6)] == ["failed", "passed", "passed"]
        upper = self.engine(tmp_path / "u", {"intervals": [{"max": 10}]})
        assert [self.verdict(upper, v) for v in (-5, 10, 11)] == ["passed", "passed", "failed"]

    def test_interval_step_counts_from_min(self, tmp_path):
        engine = self.engine(tmp_path, {"intervals": [{"min": 10, "max": 50, "step": 10}]})
        assert [self.verdict(engine, v) for v in (10, 20, 50)] == ["passed"] * 3
        assert [self.verdict(engine, v) for v in (15, 11, 60, 0)] == ["failed"] * 4

    def test_interval_step_base_for_an_open_interval(self, tmp_path):
        engine = self.engine(tmp_path, {"intervals": [{"step": 4, "step_base": 1}]})
        assert [self.verdict(engine, v) for v in (1, 5, 9, -3)] == ["passed"] * 4
        assert [self.verdict(engine, v) for v in (2, 4, 6)] == ["failed"] * 3

    def test_decimal_step_is_exact(self, tmp_path):
        engine = make(tmp_path, [{"id": "p", "fields": [fld("x", "decimal", domain={"intervals": [
            {"min": 0, "max": 1, "step": 0.1}]})]}])
        assert [self.verdict(engine, v) for v in ("0.3", "0.7", "1")] == ["passed"] * 3
        assert self.verdict(engine, "0.35") == "failed"

    def test_interval_bounds_may_be_expressions(self, tmp_path):
        engine = make(tmp_path, [{"id": "p", "fields": [fld("cap"), fld("x", domain={"intervals": [{"min": 1, "max": "$input.cap"}]})]}])
        assert check(run(engine, {"cap": 5, "x": 5}), "field:x:domain")["outcome"] == "passed"
        assert check(run(engine, {"cap": 5, "x": 6}), "field:x:domain")["outcome"] == "failed"
        undecided = check(run(engine, {"x": 3}), "field:x:domain")
        assert undecided["outcome"] == "needs_input" and "input.cap" in undecided["paths"]

    def test_quantity_domain_compares_in_the_canonical_unit(self, tmp_path):
        engine = make(tmp_path, [{"id": "p", "fields": [fld("ram", "quantity", unit="GiB", domain={
            "intervals": [{"min": 4, "max": 64}], "values": [128]})]}])
        verdicts = [check(run(engine, {"ram": v}), "field:ram:domain")["outcome"]
                    for v in ("8 GiB", "8192 MiB", "2048 MiB", "4 GiB", "65 GiB", "131072 MiB")]
        assert verdicts == ["passed", "passed", "failed", "passed", "failed", "passed"]

    def test_failed_domain_describes_itself_without_expanding_a_range(self, tmp_path):
        engine = self.engine(tmp_path, {"intervals": [{"min": 1, "max": 10 ** 9}], "values": [0]})
        details = check(run(engine, {"x": -1}), "field:x:domain")["details"]["domain"]
        assert details["values"] == [0] and details["intervals"] == [{"min": 1, "max": 1000000000, "min_inclusive": True,
                                                                      "max_inclusive": True}]

    def test_conditional_exception_applies_only_when_its_condition_holds(self, tmp_path):
        domain = {"intervals": [{"min": 1, "max": 8}], "exceptions": [
            {"id": "big", "when": {"eq": ["$input.tier", "gold"]}, "intervals": [{"min": 9, "max": 16}]}]}
        engine = self.engine(tmp_path, domain)
        gold = check(run(engine, {"x": 12, "tier": "gold"}), "field:x:domain")
        assert (gold["outcome"], gold["code"], gold["exception"]) == ("passed", "DOMAIN_EXCEPTION", "big")
        assert check(run(engine, {"x": 12, "tier": "silver"}), "field:x:domain")["outcome"] == "failed"
        assert check(run(engine, {"x": 17, "tier": "gold"}), "field:x:domain")["outcome"] == "failed"
        assert check(run(engine, {"x": 5, "tier": "silver"}), "field:x:domain")["code"] == "DOMAIN"

    def test_exception_whose_condition_is_undecided_needs_input(self, tmp_path):
        domain = {"intervals": [{"min": 1, "max": 8}], "exceptions": [
            {"id": "big", "when": {"eq": ["$input.tier", "gold"]}, "values": [12]}]}
        found = check(run(self.engine(tmp_path, domain), {"x": 12}), "field:x:domain")
        assert found["outcome"] == "needs_input" and "input.tier" in found["paths"]

    def test_exception_with_approval_requires_it_and_a_matching_grant_releases_it(self, tmp_path):
        domain = {"intervals": [{"min": 1, "max": 8}], "exceptions": [
            {"id": "big", "when": True, "values": [12], "approval": "ap"}]}
        engine = self.engine(tmp_path, domain)
        first = run(engine, {"x": 12, "tier": "gold"})
        found = check(first, "field:x:domain")
        assert (found["outcome"], found["code"], found["effect"]) == ("requires_approval", "DOMAIN_EXCEPTION", "block")
        assert first["orderable"] is False and first["approvals"][0]["status"] == "none"
        need = first["approvals"][0]
        grant = {"id": "g1", "type": "ap", "subject": need["subject"], "fingerprint": need["fingerprint"],
                 "decision": "granted"}
        second = run(engine, {"x": 12, "tier": "gold"}, context={"approvals": [grant]})
        assert second["approvals"][0]["status"] == "granted"
        assert check(second, "field:x:domain")["outcome"] == "passed" and second["orderable"] is True

    def test_grant_for_another_value_is_stale(self, tmp_path):
        domain = {"values": [1], "exceptions": [{"id": "big", "when": True, "values": [12, 13], "approval": "ap"}]}
        engine = self.engine(tmp_path, domain)
        need = run(engine, {"x": 12})["approvals"][0]
        grant = {"id": "g1", "type": "ap", "subject": need["subject"], "fingerprint": need["fingerprint"], "decision": "granted"}
        other = run(engine, {"x": 13}, context={"approvals": [grant]})
        assert other["approvals"][0]["status"] == "stale" and other["orderable"] is False

    def test_rejected_and_expired_grants_do_not_release(self, tmp_path):
        domain = {"values": [1], "exceptions": [{"id": "big", "when": True, "values": [12], "approval": "ap"}]}
        engine = self.engine(tmp_path, domain)
        need = run(engine, {"x": 12})["approvals"][0]
        base = {"type": "ap", "subject": need["subject"], "fingerprint": need["fingerprint"]}
        rejected = run(engine, {"x": 12}, context={"approvals": [{**base, "decision": "rejected"}]})
        assert rejected["approvals"][0]["status"] == "rejected" and rejected["orderable"] is False
        expired = run(engine, {"x": 12}, context={"evaluation_date": "2031-06-01", "approvals": [
            {**base, "decision": "granted", "valid_until": "2031-05-01"}]})
        assert expired["approvals"][0]["status"] == "expired" and expired["orderable"] is False
        valid = run(engine, {"x": 12}, context={"evaluation_date": "2031-06-01", "approvals": [
            {**base, "decision": "granted", "valid_until": "2031-07-01"}]})
        assert valid["approvals"][0]["status"] == "granted" and valid["orderable"] is True
        at_end = run(engine, {"x": 12}, context={"evaluation_date": "2031-07-01", "approvals": [
            {**base, "decision": "granted", "valid_until": "2031-07-01"}]})
        assert at_end["approvals"][0]["status"] == "expired"           # the end of validity is exclusive

    def test_grant_without_evaluation_date_cannot_be_checked_for_expiry(self, tmp_path):
        domain = {"values": [1], "exceptions": [{"id": "big", "when": True, "values": [12], "approval": "ap"}]}
        engine = self.engine(tmp_path, domain)
        need = run(engine, {"x": 12})["approvals"][0]
        result = run(engine, {"x": 12}, context={"approvals": [
            {"type": "ap", "subject": need["subject"], "fingerprint": need["fingerprint"], "decision": "granted",
             "valid_until": "2031-07-01"}]})
        assert result["approvals"][0]["status"] == "expired"


class TestVisibility:
    def test_hidden_field_policies(self, tmp_path):
        fields = [fld("mode", "string"),
                  fld("keep", visible={"eq": ["$input.mode", "on"]}),
                  fld("clear", visible={"eq": ["$input.mode", "on"]}, when_hidden="clear"),
                  fld("reject", visible={"eq": ["$input.mode", "on"]}, when_hidden="reject")]
        engine = make(tmp_path, [{"id": "p", "fields": fields}])
        result = run(engine, {"mode": "off", "keep": 1, "clear": 2, "reject": 3})
        assert result["field_states"]["keep"]["visible"] is False
        assert check(result, "field:reject:hidden")["code"] == "FIELD_NOT_AVAILABLE"
        assert "field:keep:hidden" not in outcomes(result)
        assert result["values"]["clear"] == {"$state": "not_applicable"}
        assert any(change["kind"] == "cleared" and change["path"] == "input.clear" for change in result["derived"]["changes"])
        shown = run(engine, {"mode": "on", "keep": 1, "clear": 2, "reject": 3})
        assert shown["orderable"] is True and shown["values"]["clear"] == 2


# ── computed fields, references, lists ───────────────────────────────────────


class TestComputedFields:
    def engine(self, tmp_path):
        return make(tmp_path, [{"id": "p", "fields": [
            fld("a"), fld("b"),
            fld("total", "computed", expr={"add": ["$input.a", "$input.b"]}),
            fld("double", "computed", expr={"mul": ["$input.total", 2]}),
            fld("ratio", "computed", expr={"div": ["$input.a", "$input.b"]}),
        ]}])

    def test_computed_values_in_dependency_order(self, tmp_path):
        values = run(self.engine(tmp_path), {"a": 1, "b": 2})["values"]
        assert (values["total"], values["double"]) == (3, 6)

    def test_client_supplied_computed_value_is_replaced(self, tmp_path):
        engine = self.engine(tmp_path)
        values = run(engine, {"a": 1, "b": 2, "total": 999, "double": 999})["values"]
        assert (values["total"], values["double"]) == (3, 6)

    def test_missing_input_makes_the_computed_value_unavailable_not_zero(self, tmp_path):
        result = run(self.engine(tmp_path), {"a": 1})
        assert "total" not in result["values"] and "double" not in result["values"]

    def test_computation_error_is_an_engine_error_and_not_a_check(self, tmp_path):
        result = run(self.engine(tmp_path), {"a": 1, "b": 0})
        assert [e["code"] for e in result["errors"]] == ["DIVISION_BY_ZERO"]
        assert result["errors"][0]["source"] == "field:ratio"
        assert result["completeness"] == "error" and result["orderable"] is False
        assert all(c["code"] != "DIVISION_BY_ZERO" for c in result["checks"])
        assert result["values"]["ratio"] == {"$state": "unknown"}

    def test_default_expr_fills_an_absent_field_only(self, tmp_path):
        engine = make(tmp_path, [{"id": "p", "fields": [fld("a"), fld("b", default_expr={"mul": ["$input.a", 2]})]}])
        assert run(engine, {"a": 4})["values"]["b"] == 8
        assert run(engine, {"a": 4, "b": 1})["values"]["b"] == 1
        assert "b" not in run(engine, {})["values"]


class TestReferenceFields:
    @pytest.fixture()
    def engine(self, tmp_path):
        return make(tmp_path, [{"id": "p", "fields": [
            fld("backup", "ref", source={"section": "options"}),
            fld("gold_backup", "ref", source={"section": "options", "where": {"eq": ["$candidate.attrs.grade", "gold"]}}),
            fld("disks", "list", items={"type": "object", "fields": [fld("id", "string")]}),
            fld("boot", "ref", source={"path": "disks", "key": "id"}),
        ]}], options=[{"id": "daily", "attrs": {"grade": "silver"}}, {"id": "hourly", "attrs": {"grade": "gold"}}])

    def test_reference_to_a_catalog_section(self, engine):
        assert "field:backup:reference" not in outcomes(run(engine, {"backup": "daily"}))
        bad = run(engine, {"backup": "ghost"})
        found = check(bad, "field:backup:reference")
        assert (found["outcome"], found["code"]) == ("failed", "INVALID_REFERENCE") and bad["orderable"] is False

    def test_reference_filter_expression(self, engine):
        assert "field:gold_backup:reference" not in outcomes(run(engine, {"gold_backup": "hourly"}))
        assert check(run(engine, {"gold_backup": "daily"}), "field:gold_backup:reference")["code"] == "INVALID_REFERENCE"

    def test_reference_to_a_list_inside_the_configuration(self, engine):
        disks = [{"id": "d1"}, {"id": "d2"}]
        assert "field:boot:reference" not in outcomes(run(engine, {"disks": disks, "boot": "d2"}))

    def test_missing_target_in_the_configuration_list_is_invalid(self, engine):
        disks = [{"id": "d1"}]
        found = check(run(engine, {"disks": disks, "boot": "d9"}), "field:boot:reference")
        assert (found["outcome"], found["code"]) == ("failed", "INVALID_REFERENCE")
        assert check(run(engine, {"boot": "d1"}), "field:boot:reference")["code"] == "INVALID_REFERENCE"   # no list at all

    def test_reference_target_with_an_unset_optional_label(self, tmp_path):
        item = {"type": "object", "fields": [fld("id", "string"), fld("label", "string")]}
        engine = make(tmp_path, [{"id": "p", "fields": [
            fld("disks", "list", items=item), fld("boot", "ref", source={"path": "disks", "key": "id"})]}])
        result = run(engine, {"disks": [{"id": "d1"}], "boot": "d1"})
        assert result["errors"] == [] and result["orderable"] is True

    def test_reference_value_must_be_a_scalar_id(self, engine):
        assert any(c["code"] == "FIELD_TYPE" for c in run(engine, {"backup": {"id": "daily"}})["checks"])
        assert any(c["code"] == "FIELD_TYPE" for c in run(engine, {"backup": True})["checks"])


class TestLists:
    @pytest.fixture()
    def engine(self, tmp_path):
        disk = {"type": "object", "fields": [fld("id", "string"), fld("size", "quantity", unit="GiB", required=True)]}
        return make(tmp_path, [{"id": "p", "fields": [
            fld("disks", "list", items=disk, min_items=1, max_items=3, unique_by="id"),
            fld("total", "computed", expr={"sum": {"over": "$input.disks", "as": "d", "value": "$d.size"}}),
            fld("tags", "set", items=fld("tag", "string")),
        ]}], rules=[{"id": "min-capacity", "assert": {"ge": ["$input.total", {"qty": [10, "GiB"]}]},
                     "message": "need more", "paths": ["input.disks"]}])

    def test_list_item_missing_a_required_sub_field_is_reported(self, engine):
        result = run(engine, {"disks": [{"id": "a", "size": "20 GiB"}, {"id": "b"}]})
        found = check(result, "field:disks[1].size:required")
        assert found["outcome"] == "needs_input"
        assert found["missing"] == [{"path": "input.disks[1].size", "reason": "missing"}]
        assert "field:disks[0].size:required" not in outcomes(result)

    def test_incomplete_item_does_not_vanish_from_a_sum(self, engine):
        result = run(engine, {"disks": [{"id": "a", "size": "20 GiB"}, {"id": "b"}]})
        assert "total" not in result["values"]                  # unavailable, not 20 GiB
        rule = check(result, "min-capacity")
        assert rule["outcome"] == "needs_input" and result["orderable"] is False

    def test_complete_list_sums_across_units(self, engine):
        result = run(engine, {"disks": [{"id": "a", "size": "6 GiB"}, {"id": "b", "size": "5120 MiB"}]})
        assert result["values"]["total"] == {"value": 11, "unit": "GiB"}
        assert check(result, "min-capacity")["outcome"] == "passed" and result["orderable"] is True

    def test_failing_sum_assertion(self, engine):
        assert check(run(engine, {"disks": [{"id": "a", "size": "4 GiB"}]}), "min-capacity")["outcome"] == "failed"

    def test_item_count_limits_and_uniqueness(self, engine):
        too_few = run(engine, {"disks": []})
        assert check(too_few, "field:disks:min_items")["code"] == "TOO_FEW_ITEMS"
        too_many = run(engine, {"disks": [{"id": str(i), "size": "1 GiB"} for i in range(4)]})
        assert check(too_many, "field:disks:too_many_items")["outcome"] == "failed"
        twice = run(engine, {"disks": [{"id": "a", "size": "6 GiB"}, {"id": "a", "size": "6 GiB"}]})
        assert check(twice, "field:disks:duplicate_entry")["outcome"] == "failed" and twice["orderable"] is False

    def test_set_rejects_duplicates_and_list_must_be_a_list(self, engine):
        base = {"disks": [{"id": "a", "size": "20 GiB"}]}
        assert check(run(engine, {**base, "tags": ["x", "x"]}), "field:tags:duplicate_entry")["outcome"] == "failed"
        assert run(engine, {**base, "tags": ["x", "y"]})["orderable"] is True
        assert check(run(engine, {**base, "tags": "x"}), "field:tags:field_type")["outcome"] == "failed"

    def test_per_item_findings_name_the_item_path(self, engine):
        result = run(engine, {"disks": [{"id": "a", "size": "20 GiB"}, {"id": "b", "size": "lots"}]})
        bad = [c for c in result["checks"] if c["paths"] == ["input.disks[1].size"] and c["outcome"] == "failed"]
        assert len(bad) == 1


# ── variants and compatibility ───────────────────────────────────────────────


class TestVariants:
    def engine(self, tmp_path, with_default=False, **product):
        fields = [fld("tier", "string"), fld("os", "string"), fld("cpu", **({"default": 2} if with_default else {}))]
        return make(tmp_path, [{"id": "p", "fields": fields, **product}])

    def test_unique_match_selects_the_variant(self, tmp_path):
        engine = self.engine(tmp_path, variants=[{"id": "small", "match": {"tier": "s"}}, {"id": "large", "match": {"tier": "l"}}])
        result = run(engine, {"tier": "l"})
        assert result["variant"] == "large"
        assert check(result, "variant")["outcome"] == "passed" and check(result, "variant")["details"] == {"variant": "large"}

    def test_no_matching_variant_fails(self, tmp_path):
        engine = self.engine(tmp_path, variants=[{"id": "small", "match": {"tier": "s"}}])
        result = run(engine, {"tier": "x"})
        assert (check(result, "variant")["outcome"], check(result, "variant")["code"]) == ("failed", "NO_MATCHING_VARIANT")
        assert result["variant"] is None and result["orderable"] is False

    def test_undetermined_variant_needs_input_naming_the_missing_field(self, tmp_path):
        engine = self.engine(tmp_path, variants=[{"id": "small", "match": {"tier": "s"}}, {"id": "large", "match": {"tier": "l"}}])
        found = check(run(engine, {}), "variant")
        assert (found["outcome"], found["code"]) == ("needs_input", "VARIANT_UNDETERMINED")
        assert found["missing"] == [{"path": "input.tier", "reason": "missing"}]

    def test_two_key_variant_with_one_key_still_open_is_undetermined_not_a_guess(self, tmp_path):
        variants = [{"id": "a", "match": {"tier": "s", "os": "x"}}, {"id": "b", "match": {"tier": "s", "os": "y"}}]
        found = check(run(self.engine(tmp_path, variants=variants), {"tier": "s"}), "variant")
        assert found["outcome"] == "needs_input" and found["missing"][0]["path"] == "input.os"

    def test_a_known_mismatch_wins_over_an_unknown_second_key(self, tmp_path):
        variants = [{"id": "a", "match": {"tier": "s", "os": "x"}}, {"id": "b", "match": {"tier": "l", "os": "x"}}]
        result = run(self.engine(tmp_path, variants=variants), {"tier": "l"})
        # variant a is ruled out by tier, but b still depends on os
        assert check(result, "variant")["outcome"] == "needs_input"
        assert run(self.engine(tmp_path / "b", variants=variants), {"tier": "l", "os": "x"})["variant"] == "b"

    def test_list_valued_match(self, tmp_path):
        engine = self.engine(tmp_path, variants=[{"id": "multi", "match": {"tier": ["a", "b"]}}])
        assert run(engine, {"tier": "b"})["variant"] == "multi"
        assert run(engine, {"tier": "c"})["variant"] is None

    def test_priority_selection_picks_the_highest_priority(self, tmp_path):
        variants = [{"id": "low", "match": {"tier": "a"}, "priority": 1}, {"id": "high", "match": {"os": "x"}, "priority": 5}]
        engine = self.engine(tmp_path, variants=variants, variant_selection="priority")
        assert run(engine, {"tier": "a", "os": "x"})["variant"] == "high"
        assert run(engine, {"tier": "a", "os": "y"})["variant"] == "low"

    def test_variant_defaults_fill_absent_fields_only(self, tmp_path):
        variants = [{"id": "s", "match": {"tier": "s"}, "defaults": {"cpu": 4}}]
        engine = self.engine(tmp_path, variants=variants)
        assert run(engine, {"tier": "s"})["values"]["cpu"] == 4
        assert run(engine, {"tier": "s", "cpu": 8})["values"]["cpu"] == 8

    def test_fixed_bundle_value_wins_over_the_generic_field_default(self, tmp_path):
        variants = [{"id": "s", "match": {"tier": "s"}, "fixed": {"cpu": 4}}]
        result = run(self.engine(tmp_path, with_default=True, variants=variants), {"tier": "s"})
        assert result["values"]["cpu"] == 4 and result["orderable"] is True

    def test_fixed_bundle_values(self, tmp_path):
        variants = [{"id": "s", "match": {"tier": "s"}, "fixed": {"cpu": 4}}]
        engine = self.engine(tmp_path, variants=variants)
        assert run(engine, {"tier": "s"})["values"]["cpu"] == 4
        broken = run(engine, {"tier": "s", "cpu": 8})
        assert check(broken, "variant:s:fixed:cpu")["code"] == "BUNDLE_FIXED_VALUE" and broken["orderable"] is False

    def test_variant_is_visible_to_rules(self, tmp_path):
        variants = [{"id": "s", "match": {"tier": "s"}, "attrs": {"limit": 4}}]
        engine = make(tmp_path, [{"id": "p", "fields": [fld("tier", "string"), fld("cpu")], "variants": variants}],
                      rules=[{"id": "cap", "assert": {"le": ["$input.cpu", "$variant.attrs.limit"]}}])
        assert check(run(engine, {"tier": "s", "cpu": 4}), "cap")["outcome"] == "passed"
        assert check(run(engine, {"tier": "s", "cpu": 5}), "cap")["outcome"] == "failed"


class TestCompatibility:
    @pytest.fixture()
    def engine(self, tmp_path):
        compat = [{"id": "c1", "allow": {"os": ["linux"], "arch": ["x86", "arm"]}},
                  {"id": "c2", "allow": {"os": ["bsd"], "arch": ["x86"]}},
                  {"id": "c3", "deny": {"os": ["bsd"], "tier": ["basic"]}, "message": "bsd is not sold as basic"}]
        return make(tmp_path, [{"id": "p", "fields": [fld("os", "string"), fld("arch", "string"), fld("tier", "string")],
                                "compatibility": compat}])

    def test_allowed_combination(self, engine):
        result = run(engine, {"os": "linux", "arch": "arm", "tier": "gold"})
        assert check(result, "compatibility")["code"] == "COMPATIBLE" and result["orderable"] is True

    def test_combination_outside_every_allow_row_fails(self, engine):
        result = run(engine, {"os": "bsd", "arch": "arm", "tier": "gold"})
        assert (check(result, "compatibility")["outcome"], check(result, "compatibility")["code"]) == (
            "failed", "INCOMPATIBLE_COMBINATION")
        assert result["orderable"] is False

    def test_open_selection_is_needs_input_not_a_failure(self, engine):
        found = check(run(engine, {"os": "bsd", "tier": "gold"}), "compatibility")
        assert found["outcome"] == "needs_input" and {"path": "input.arch", "reason": "missing"} in found["missing"]

    def test_a_decided_row_wins_over_an_undecided_one(self, engine):
        assert check(run(engine, {"os": "linux", "arch": "x86", "tier": None}), "compatibility")["outcome"] == "passed"

    def test_deny_row_with_message(self, engine):
        result = run(engine, {"os": "bsd", "arch": "x86", "tier": "basic"})
        found = check(result, "compatibility:c3")
        assert (found["outcome"], found["code"], found["message"]) == ("failed", "INCOMPATIBLE_COMBINATION",
                                                                       "bsd is not sold as basic")
        assert check(result, "compatibility")["outcome"] == "passed"      # allowed by c2, yet denied by c3
        assert result["orderable"] is False

    def test_deny_row_with_unknown_field_is_not_triggered(self, engine):
        assert "compatibility:c3" not in outcomes(run(engine, {"os": "bsd", "arch": "x86"}))


# ── options ───────────────────────────────────────────────────────────────────

OPTION_CATALOG = {
    "options": [
        {"id": "base"}, {"id": "a", "requires": ["b"]}, {"id": "b"}, {"id": "c", "excludes": ["d"]}, {"id": "d"},
        {"id": "p1", "coupled_with": ["p2"]}, {"id": "p2"}, {"id": "gold-only", "available": {"eq": ["$input.tier", "gold"]}},
        {"id": "new", "replaces": ["old"]}, {"id": "old"}, {"id": "g1"}, {"id": "g2"}, {"id": "foreign"},
    ],
    "option_groups": [{"id": "grp-one", "options": ["g1", "g2"], "select": "exactly_one"},
                      {"id": "grp-most", "options": ["m1", "m2"], "select": "at_most_one"},
                      {"id": "grp-least", "options": ["l1", "l2"], "select": "at_least_one"},
                      {"id": "grp-any", "options": ["n1", "n2"], "select": "any"}],
}


class TestOptions:
    def engine(self, tmp_path, groups=(), **options):
        extra_options = [{"id": o} for o in ("m1", "m2", "l1", "l2", "n1", "n2")]
        catalog = {**OPTION_CATALOG, "options": OPTION_CATALOG["options"] + extra_options}
        product = {"id": "p", "fields": [fld("tier", "string")],
                   "options": {"included": ["base"], "optional": ["a", "b", "c", "d", "p1", "p2", "gold-only", "new", "old"],
                               "groups": list(groups), "excluded": [], **options}}
        return make(tmp_path, [product], **catalog)

    def opts(self, engine, selected, **values):
        return run(engine, {"tier": "gold", **values, "options": selected})

    def test_included_option_is_effective_without_being_selected(self, tmp_path):
        result = self.opts(self.engine(tmp_path), [])
        assert result["derived"]["options"]["effective"] == ["base"] and result["orderable"] is True
        assert check(result, "options")["outcome"] == "passed"

    def test_selected_options_are_added_and_deduplicated(self, tmp_path):
        result = self.opts(self.engine(tmp_path), ["b", "base", "b"])
        assert result["derived"]["options"]["effective"] == ["base", "b"]

    def test_requires(self, tmp_path):
        engine = self.engine(tmp_path)
        result = self.opts(engine, ["a"])
        found = check(result, "option:a:requires:b")
        assert (found["outcome"], found["code"]) == ("failed", "OPTION_REQUIRES")
        assert found["suggestions"][0]["add"] == "b" and result["orderable"] is False
        assert self.opts(engine, ["a", "b"])["orderable"] is True

    def test_excludes(self, tmp_path):
        engine = self.engine(tmp_path)
        found = check(self.opts(engine, ["c", "d"]), "option:c:excludes:d")
        assert found["code"] == "OPTION_EXCLUDES" and found["suggestions"][0]["remove"] == "d"
        assert self.opts(engine, ["c"])["orderable"] is True and self.opts(engine, ["d"])["orderable"] is True

    def test_coupled_options_are_selected_together(self, tmp_path):
        engine = self.engine(tmp_path)
        found = check(self.opts(engine, ["p1"]), "option:p1:coupled:p2")
        assert found["code"] == "OPTION_COUPLED" and found["suggestions"][0]["add"] == "p2"
        assert self.opts(engine, ["p1", "p2"])["orderable"] is True
        assert self.opts(engine, ["p2"])["orderable"] is True            # coupling is declared on p1 only

    def test_availability_expression(self, tmp_path):
        engine = self.engine(tmp_path)
        assert self.opts(engine, ["gold-only"])["orderable"] is True
        silver = self.opts(engine, ["gold-only"], tier="silver")
        assert check(silver, "option:gold-only:available")["code"] == "OPTION_UNAVAILABLE" and silver["orderable"] is False

    def test_availability_that_cannot_be_decided_is_not_available(self, tmp_path):
        result = run(self.engine(tmp_path), {"options": ["gold-only"]})
        found = check(result, "option:gold-only:available")
        assert found["outcome"] == "needs_input" and result["orderable"] is False

    def test_unknown_and_not_offered_options(self, tmp_path):
        engine = self.engine(tmp_path)
        assert check(self.opts(engine, ["ghost"]), "option:ghost")["code"] == "UNKNOWN_OPTION"
        assert check(self.opts(engine, ["foreign"]), "option:foreign")["code"] == "OPTION_NOT_OFFERED"

    def test_option_both_offered_and_excluded_is_a_catalog_error(self, tmp_path):
        with pytest.raises(CatalogError):
            self.engine(tmp_path, excluded=["b"])

    def test_excluded_option_is_not_offered(self, tmp_path):
        product = {"id": "p", "fields": [], "options": {"optional": ["a"], "excluded": ["b"]}}
        engine = make(tmp_path, [product], options=[{"id": "a"}, {"id": "b"}])
        assert check(run(engine, {"options": ["b"]}), "option:b")["code"] == "OPTION_NOT_OFFERED"

    def test_options_value_must_be_a_list_of_ids(self, tmp_path):
        result = self.opts(self.engine(tmp_path), "base")
        assert [c["code"] for c in result["checks"] if c["outcome"] == "failed"] == ["FIELD_TYPE"]
        assert result["orderable"] is False
        other = self.opts(self.engine(tmp_path / "x"), [{"id": "a"}])
        assert other["orderable"] is False

    def test_check_ids_stay_unique_for_an_invalid_options_value(self, tmp_path):
        result = self.opts(self.engine(tmp_path), "base")
        ids = [c["id"] for c in result["checks"]]
        assert len(ids) == len(set(ids))

    def test_exactly_one_group(self, tmp_path):
        engine = self.engine(tmp_path, groups=["grp-one"])
        none = self.opts(engine, [])
        assert (check(none, "option_group:grp-one")["outcome"], check(none, "option_group:grp-one")["code"]) == (
            "needs_input", "OPTION_GROUP_REQUIRED")
        assert none["completeness"] == "incomplete"
        assert self.opts(engine, ["g1"])["orderable"] is True
        two = self.opts(engine, ["g1", "g2"])
        assert check(two, "option_group:grp-one")["code"] == "OPTION_GROUP_EXCLUSIVE" and two["orderable"] is False

    def test_at_most_one_at_least_one_and_any(self, tmp_path):
        engine = self.engine(tmp_path, groups=["grp-most", "grp-least", "grp-any"])
        ok = self.opts(engine, ["l1"])
        assert ok["orderable"] is True                                   # at_most_one tolerates zero, any tolerates all
        assert self.opts(engine, ["l1", "l2", "m1", "n1", "n2"])["orderable"] is True
        assert check(self.opts(engine, ["l1", "m1", "m2"]), "option_group:grp-most")["code"] == "OPTION_GROUP_EXCLUSIVE"
        missing = self.opts(engine, [])
        assert check(missing, "option_group:grp-least")["code"] == "OPTION_GROUP_REQUIRED"

    def test_replaces_reports_the_change_against_the_existing_configuration(self, tmp_path):
        engine = self.engine(tmp_path)
        result = run(engine, {"tier": "gold", "options": ["new"]}, existing={"tier": "gold", "options": ["old"]})
        assert {"kind": "option_replaced", "option": "old", "by": "new", "relevance": ["service"]} in result["derived"]["changes"]
        both = run(engine, {"tier": "gold", "options": ["new", "old"]}, existing={"tier": "gold", "options": ["old"]})
        assert check(both, "option:new:replaces:old")["code"] == "OPTION_REPLACES"
        assert both["orderable"] is False

    def test_choices_for_options_explain_unavailability(self, tmp_path):
        engine = self.engine(tmp_path)
        result = engine.choices({"product": "p", "values": {"tier": "gold", "options": []}}, "options")
        by_id = {c["id"]: c for c in result["choices"]}
        assert by_id["a"]["available"] is False and by_id["a"]["reasons"][0]["code"] == "OPTION_REQUIRES"
        assert by_id["a"]["reasons"][0]["suggestions"][0]["add"] == "b"
        assert by_id["b"]["available"] is True and by_id["base"]["included"] is True
        assert by_id["c"]["available"] is True and by_id["c"]["reasons"] == []
        after_c = engine.choices({"product": "p", "values": {"tier": "gold", "options": ["c"]}}, "options")
        assert {c["id"]: c["available"] for c in after_c["choices"]}["d"] is False


# ── derivations ───────────────────────────────────────────────────────────────


class TestDerivations:
    def engine(self, tmp_path, derivations, fields=None, **sections):
        fields = fields if fields is not None else [fld("cpu"), fld("tier", "string")]
        return make(tmp_path, [{"id": "p", "fields": fields, "options": {"optional": ["x", "y"]}}, {"id": "other"}],
                    derivations=derivations, options=[{"id": "x"}, {"id": "y"}], **sections)

    def test_derivations_run_dependencies_first_regardless_of_declaration_order(self, tmp_path):
        derivations = [{"id": "z-last", "set": {"c": {"add": ["$derived.b", 1]}}},
                       {"id": "m-mid", "set": {"b": {"add": ["$derived.a", 1]}}},
                       {"id": "a-first", "set": {"a": "$input.cpu"}}]
        result = run(self.engine(tmp_path, derivations), {"cpu": 1, "tier": "t"})
        assert result["derived"]["values"] == {"a": 1, "b": 2, "c": 3}
        assert [c["derivation"] for c in result["derived"]["changes"]] == ["a-first", "m-mid", "z-last"]

    def test_derived_value_with_missing_input_is_unavailable(self, tmp_path):
        result = run(self.engine(tmp_path, [{"id": "d", "set": {"a": "$input.cpu"}}]), {})
        assert "a" not in result["derived"]["values"] or result["derived"]["values"]["a"] == {"$state": "missing"}

    def test_condition_selects_derivations(self, tmp_path):
        derivations = [{"id": "d", "when": {"eq": ["$input.tier", "gold"]}, "set": {"x": 1}}]
        engine = self.engine(tmp_path, derivations)
        assert run(engine, {"cpu": 1, "tier": "gold"})["derived"]["values"] == {"x": 1}
        assert run(engine, {"cpu": 1, "tier": "silver"})["derived"]["values"] == {}

    def test_undecidable_condition_is_reported_not_skipped(self, tmp_path):
        derivations = [{"id": "d", "when": {"eq": ["$input.tier", "gold"]}, "set": {"x": 1}}]
        result = run(self.engine(tmp_path, derivations), {"cpu": 1})
        found = check(result, "derivation:d")
        assert found["outcome"] == "needs_input" and result["orderable"] is False

    def test_applies_to_filter(self, tmp_path):
        derivations = [{"id": "d1", "applies_to": {"products": ["p"]}, "set": {"x": 1}},
                       {"id": "d2", "applies_to": {"products": ["other"]}, "set": {"y": 2}}]
        engine = self.engine(tmp_path, derivations)
        assert run(engine, {"cpu": 1, "tier": "t"})["derived"]["values"] == {"x": 1}

    def test_contradicting_derivations_are_unresolved_not_last_wins(self, tmp_path):
        derivations = [{"id": "d1", "set": {"limit": 4}}, {"id": "d2", "set": {"limit": 8}}]
        result = run(self.engine(tmp_path, derivations), {"cpu": 1, "tier": "t"})
        found = check(result, "derivation:limit:conflict")
        assert (found["outcome"], found["code"]) == ("unresolved", "DERIVATION_CONFLICT")
        assert result["completeness"] == "unresolved" and result["orderable"] is False
        assert result["derived"]["values"]["limit"] == {"$state": "ambiguous"}

    def test_agreeing_derivations_are_not_a_conflict(self, tmp_path):
        derivations = [{"id": "d1", "set": {"limit": 4}}, {"id": "d2", "set": {"limit": {"add": [2, 2]}}}]
        result = run(self.engine(tmp_path, derivations), {"cpu": 1, "tier": "t"})
        assert result["derived"]["values"] == {"limit": 4} and result["orderable"] is True

    def test_identical_item_from_two_derivations_is_one_position(self, tmp_path):
        item = {"key": "licence", "quantity": 1, "unit": "vcpu", "label": "Licence"}
        result = run(self.engine(tmp_path, [{"id": "d1", "items": [item]}, {"id": "d2", "items": [item]}]),
                     {"cpu": 1, "tier": "t"})
        assert [i["key"] for i in result["items"]] == ["licence"] and result["orderable"] is True

    def test_different_quantities_of_one_item_conflict(self, tmp_path):
        derivations = [{"id": "d1", "items": [{"key": "licence", "quantity": 1}]},
                       {"id": "d2", "items": [{"key": "licence", "quantity": 2}]}]
        result = run(self.engine(tmp_path, derivations), {"cpu": 1, "tier": "t"})
        assert check(result, "item:licence:conflict")["outcome"] == "unresolved"
        assert [i["quantity"] for i in result["items"]] == [1]            # the first position is kept, never merged

    def test_item_quantity_comes_from_the_configuration_and_keys_are_rendered(self, tmp_path):
        derivations = [{"id": "d", "items": [{"key": "core-{input.tier}", "quantity": {"mul": ["$input.cpu", 2]},
                                              "attrs": {"owner": "$input.tier"}}]}]
        result = run(self.engine(tmp_path, derivations), {"cpu": 3, "tier": "gold"})
        (item,) = result["items"]
        assert (item["key"], item["quantity"], item["status"], item["attrs"]) == ("core-gold", 6, "new", {"owner": "gold"})

    def test_item_with_unavailable_quantity_is_unknown_never_zero(self, tmp_path):
        result = run(self.engine(tmp_path, [{"id": "d", "items": [{"key": "k", "quantity": "$input.cpu"}]}]), {"tier": "t"})
        (item,) = result["items"]
        assert item["quantity"] is None and item["status"] == "unknown"
        assert check(result, "item:k")["outcome"] == "needs_input" and result["orderable"] is False

    def test_shared_item_already_existing_is_not_ordered_again(self, tmp_path):
        spec = {"key": "cluster-licence", "quantity": 1, "scope": "shared", "share_key": "$input.tier"}
        engine = self.engine(tmp_path, [{"id": "d", "items": [spec]}])
        new = run(engine, {"cpu": 1, "tier": "t"})
        assert new["items"][0]["status"] == "new" and new["items"][0]["share_key"] == "t"
        existing = run(engine, {"cpu": 1, "tier": "t"}, context={"shared_existing": ["t"]})
        assert existing["items"][0]["status"] == "existing"

    def test_derivation_adds_and_removes_effective_options(self, tmp_path):
        derivations = [{"id": "add", "options": {"add": ["x"]}}, {"id": "drop", "when": {"eq": ["$input.tier", "gold"]},
                                                                  "options": {"remove": ["y"]}}]
        engine = self.engine(tmp_path, derivations)
        result = run(engine, {"cpu": 1, "tier": "gold", "options": ["y"]})
        options = result["derived"]["options"]
        assert options["effective"] == ["x"] and options["added"] == ["x"] and options["removed"] == ["y"]
        assert options["selected"] == ["y"]
        assert result["orderable"] is True

    def test_required_confirmation_blocks_until_acknowledged(self, tmp_path):
        derivations = [{"id": "d", "set": {"x": 1}, "confirm": {"message": "Are you sure?"}}]
        engine = self.engine(tmp_path, derivations)
        pending = run(engine, {"cpu": 1, "tier": "t"})
        assert check(pending, "confirmation:d")["code"] == "CONFIRMATION_REQUIRED" and pending["orderable"] is False
        assert pending["derived"]["confirmations"] == [{"id": "d", "message": "Are you sure?", "required": True, "confirmed": False}]
        done = run(engine, {"cpu": 1, "tier": "t"}, confirmations=["d"])
        assert done["orderable"] is True and done["derived"]["confirmations"][0]["confirmed"] is True

    def test_optional_confirmation_does_not_block(self, tmp_path):
        derivations = [{"id": "d", "set": {"x": 1}, "confirm": {"message": "FYI", "required": False}}]
        assert run(self.engine(tmp_path, derivations), {"cpu": 1, "tier": "t"})["orderable"] is True

    def test_derived_values_are_visible_to_rules(self, tmp_path):
        engine = self.engine(tmp_path, [{"id": "d", "set": {"cap": {"mul": ["$input.cpu", 4]}}}],
                             rules=[{"id": "r", "assert": {"le": [8, "$derived.cap"]}}])
        assert check(run(engine, {"cpu": 2, "tier": "t"}), "r")["outcome"] == "passed"
        assert check(run(engine, {"cpu": 1, "tier": "t"}), "r")["outcome"] == "failed"

    def test_derivation_error_is_an_engine_error(self, tmp_path):
        result = run(self.engine(tmp_path, [{"id": "d", "set": {"x": {"div": [1, 0]}}}]), {"cpu": 1, "tier": "t"})
        assert [e["code"] for e in result["errors"]] == ["DIVISION_BY_ZERO"] and result["orderable"] is False


# ── rules ─────────────────────────────────────────────────────────────────────

CPU_FIELDS = [fld("cpu"), fld("tier", "string"), fld("disks", "list", items=fld("disk", "integer"))]


class TestRuleOutcomes:
    def engine(self, tmp_path, rules, products=None, **sections):
        products = products or [{"id": "p", "fields": CPU_FIELDS}]
        return make(tmp_path, products, rules=rules, **sections)

    def one(self, tmp_path, rule, values=None, **request):
        engine = self.engine(tmp_path, [{"id": "r", **rule}])
        result = run(engine, {"cpu": 4, "tier": "gold", **(values or {})}, **request)
        return result, outcomes(result).get("r")

    def test_pass_and_fail(self, tmp_path):
        assert self.one(tmp_path / "a", {"assert": {"le": ["$input.cpu", 8]}})[1] == "passed"
        result, outcome = self.one(tmp_path / "b", {"assert": {"le": ["$input.cpu", 2]}, "message": "{input.cpu} is too many",
                                                    "code": "TOO_MANY"})
        found = check(result, "r")
        assert (outcome, found["severity"], found["effect"], found["code"], found["message"]) == (
            "failed", "error", "block", "TOO_MANY", "4 is too many")
        assert result["orderable"] is False and "r" in result["blockers"]

    def test_default_failure_message_and_code(self, tmp_path):
        result, _ = self.one(tmp_path, {"title": "CPU limit", "assert": False})
        found = check(result, "r")
        assert (found["code"], found["message"]) == ("RULE_FAILED", "CPU limit is not satisfied.")

    def test_when_false_is_not_applicable_and_never_blocks(self, tmp_path):
        result, outcome = self.one(tmp_path, {"when": {"eq": ["$input.tier", "silver"]}, "assert": False})
        assert outcome == "not_applicable" and result["orderable"] is True
        assert check(result, "r")["effect"] == "none" and check(result, "r")["severity"] == "info"

    def test_undecidable_condition_is_not_treated_as_not_applicable(self, tmp_path):
        result, outcome = self.one(tmp_path, {"when": {"eq": ["$input.tier", "silver"]}, "assert": False},
                                   {"tier": {"$state": "unknown"}})
        assert outcome == "unresolved" and result["orderable"] is False

    def test_comparison_with_an_explicit_null_is_decided_not_undecided(self, tmp_path):
        result, outcome = self.one(tmp_path, {"when": {"eq": ["$input.tier", "silver"]}, "assert": False}, {"tier": None})
        assert outcome == "not_applicable"

    def test_missing_input_in_assertion_is_needs_input(self, tmp_path):
        engine = self.engine(tmp_path, [{"id": "r", "assert": {"le": ["$input.cpu", 8]}}])
        result = run(engine, {})
        found = check(result, "r")
        assert found["outcome"] == "needs_input" and found["missing"] == [{"path": "input.cpu", "reason": "missing"}]
        assert result["completeness"] == "incomplete"

    def test_unknown_input_is_unresolved(self, tmp_path):
        result, outcome = self.one(tmp_path, {"assert": {"le": ["$input.cpu", 8]}}, {"cpu": {"$state": "unknown"}})
        assert outcome == "unresolved" and result["completeness"] == "unresolved" and result["orderable"] is False

    def test_not_applicable_input_makes_the_rule_not_applicable(self, tmp_path):
        result, outcome = self.one(tmp_path, {"assert": {"le": ["$input.cpu", 8]}}, {"cpu": {"$state": "not_applicable"}})
        assert outcome == "not_applicable" and result["orderable"] is True

    def test_missing_catalog_side_basis_is_unresolved_not_needs_input(self, tmp_path):
        result, outcome = self.one(tmp_path, {"assert": {"le": ["$input.cpu", {"lookup": {"section": "options", "id": "ghost",
                                                                                         "field": "x"}}]}})
        assert outcome == "unresolved" and check(result, "r")["code"] == "UNRESOLVED_BASIS"

    def test_recommendation_does_not_block(self, tmp_path):
        result, outcome = self.one(tmp_path, {"kind": "recommendation", "assert": False, "message": "consider more"})
        found = check(result, "r")
        assert (outcome, found["severity"], found["effect"]) == ("failed", "warning", "warn")
        assert result["orderable"] is True and result["blockers"] == [] and result["completeness"] == "complete"

    def test_independent_severity_and_effect(self, tmp_path):
        result, _ = self.one(tmp_path, {"assert": False, "on_fail": {"severity": "info", "effect": "none"}})
        assert (check(result, "r")["severity"], check(result, "r")["effect"]) == ("info", "none")
        assert result["orderable"] is True
        blocking_warning, _ = self.one(tmp_path / "w", {"kind": "recommendation", "assert": False, "on_fail": {"effect": "block"}})
        assert blocking_warning["orderable"] is False

    def test_on_fail_unresolved_is_never_good_enough(self, tmp_path):
        result, outcome = self.one(tmp_path, {"assert": False, "on_fail": {"outcome": "unresolved", "effect": "none"}})
        found = check(result, "r")
        assert outcome == "unresolved" and found["effect"] == "block"
        assert result["completeness"] == "unresolved" and result["orderable"] is False

    def test_on_fail_requires_approval(self, tmp_path):
        rule = {"assert": {"le": ["$input.cpu", 2]}, "on_fail": {"outcome": "requires_approval", "approval": "ap"}}
        result, outcome = self.one(tmp_path, rule)
        assert outcome == "requires_approval" and check(result, "r")["approval"]["type"] == "ap"
        assert result["approvals"][0]["subject"] == "r" and result["orderable"] is False
        need = result["approvals"][0]
        grant = {"type": "ap", "subject": "r", "fingerprint": need["fingerprint"], "decision": "granted"}
        granted, outcome = self.one(tmp_path / "g", rule, context={"approvals": [grant]})
        assert outcome == "passed" and granted["orderable"] is True

    def test_exception_kind_without_an_approval_type(self, tmp_path):
        """An approvable exception that names no approval type is refused when the catalog is loaded."""
        from app.engine import CatalogError

        with pytest.raises(CatalogError) as rejected:
            self.engine(tmp_path, [{"id": "r", "kind": "exception", "assert": False}])
        assert "MISSING_KEY" in {d.code for d in rejected.value.diagnostics}

    def test_disputed_or_open_provenance_makes_the_rule_unresolved(self, tmp_path):
        sources = [{"id": "doc"}]
        for status in ("disputed", "open"):
            engine = self.engine(tmp_path / status, [{"id": "r", "assert": True, "provenance": {"source": "doc", "status": status}}],
                                 sources=sources)
            result = run(engine, {"cpu": 1})
            found = check(result, "r")
            assert (found["outcome"], found["code"]) == ("unresolved", "UNRESOLVED_BASIS") and result["orderable"] is False
        verified = self.engine(tmp_path / "ok", [{"id": "r", "assert": True, "provenance": {"source": "doc", "status": "verified"}}],
                               sources=sources)
        assert check(run(verified, {"cpu": 1}), "r")["outcome"] == "passed"

    def test_disabled_rule_is_not_run(self, tmp_path):
        engine = self.engine(tmp_path, [{"id": "r", "assert": False, "enabled": False}])
        assert "r" not in outcomes(run(engine, {"cpu": 1}))

    def test_rule_error_is_an_engine_error_not_an_outcome(self, tmp_path):
        engine = self.engine(tmp_path, [{"id": "boom", "assert": {"gt": [{"div": [1, "$input.cpu"]}, 0]}}])
        result = run(engine, {"cpu": 0})
        assert "boom" not in outcomes(result)
        assert result["errors"] == [{"source": "rule:boom", "code": "DIVISION_BY_ZERO", "message": "division by zero", "path": ""}]
        assert result["completeness"] == "error" and result["orderable"] is False
        assert "boom" not in result["summary"] and set(result["summary"]) <= {
            "passed", "failed", "needs_input", "requires_approval", "not_applicable", "unresolved"}

    def test_error_in_one_rule_does_not_hide_the_other_results(self, tmp_path):
        rules = [{"id": "boom", "assert": {"gt": [{"div": [1, 0]}, 0]}}, {"id": "fine", "assert": {"le": ["$input.cpu", 8]}}]
        result = run(self.engine(tmp_path, rules), {"cpu": 1})
        assert outcomes(result)["fine"] == "passed" and result["completeness"] == "error"

    def test_non_boolean_assertion_is_an_engine_error(self, tmp_path):
        engine = self.engine(tmp_path, [{"id": "r", "assert": "$input.tier"}])
        result = run(engine, {"cpu": 1, "tier": "gold"})
        assert [e["code"] for e in result["errors"]] == ["TYPE_MISMATCH"] and result["orderable"] is False

    def test_step_budget_exhaustion_is_reported_as_an_error(self, tmp_path):
        engine = Engine(load(tmp_path, {"products": [{"id": "p", "fields": [fld("cpu")]}],
                                        "rules": [{"id": "heavy", "assert": {"le": [{"sum": list(range(1, 1500))}, 10 ** 9]}}]},
                                limits={"max_steps": 1000}))
        result = run(engine, {"cpu": 1})
        assert [e["code"] for e in result["errors"]] == ["LIMIT_STEPS"] and result["orderable"] is False

    def test_suggestions_for_a_failed_rule(self, tmp_path):
        rule = {"assert": {"le": ["$input.cpu", 2]}, "suggest": [{"set": "cpu", "value": 2, "message": "use {input.cpu}"}]}
        result, _ = self.one(tmp_path, rule)
        assert check(result, "r")["suggestions"] == [{"path": "cpu", "value": 2, "message": "use 4"}]

    def test_expose_copies_let_values_into_the_result(self, tmp_path):
        rule = {"let": {"twice": {"mul": ["$input.cpu", 2]}}, "assert": {"le": ["$twice", 100]}, "expose": ["twice"]}
        result, _ = self.one(tmp_path, rule)
        assert check(result, "r")["details"] == {"twice": 8}

    def test_let_bindings_chain(self, tmp_path):
        rule = {"let": {"a": {"mul": ["$input.cpu", 2]}, "b": {"add": ["$a", 1]}}, "assert": {"eq": ["$b", 9]}}
        assert self.one(tmp_path, rule)[1] == "passed"


class TestRuleStructure:
    def engine(self, tmp_path, rule, **sections):
        return make(tmp_path, [{"id": "p", "fields": [fld("cpu"), fld("tier", "string"),
                                                      fld("disks", "list", items=fld("disk", "integer"))]}, {"id": "other"}],
                    rules=[{"id": "r", **rule}], **sections)

    def test_for_each_reports_one_result_per_element(self, tmp_path):
        rule = {"for_each": {"over": "$input.disks", "as": "d"}, "assert": {"ge": ["$d", 10]}, "message": "disk {d_index} is small"}
        result = run(self.engine(tmp_path, rule), {"disks": [20, 5, 30, 1]})
        assert {k: v for k, v in outcomes(result).items() if k.startswith("r[")} == {
            "r[0]": "passed", "r[1]": "failed", "r[2]": "passed", "r[3]": "failed"}
        failed = check(result, "r[1]")
        assert (failed["rule_id"], failed["index"], failed["paths"], failed["message"]) == (
            "r", 1, ["input.disks[1]"], "disk 1 is small")
        assert result["orderable"] is False

    def test_for_each_where_filters_elements(self, tmp_path):
        rule = {"for_each": {"over": "$input.disks", "as": "d"}, "when": {"gt": ["$d", 0]}, "assert": {"ge": ["$d", 10]}}
        result = run(self.engine(tmp_path, rule), {"disks": [20, 0, 5]})
        assert sorted(k for k in outcomes(result) if k.startswith("r")) == ["r[0]", "r[2]"]

    def test_for_each_over_nothing_is_not_applicable(self, tmp_path):
        result = run(self.engine(tmp_path, {"for_each": {"over": "$input.disks"}, "assert": False}), {"disks": []})
        assert outcomes(result)["r"] == "not_applicable" and result["orderable"] is True

    def test_for_each_over_a_missing_list_needs_input(self, tmp_path):
        result = run(self.engine(tmp_path, {"for_each": {"over": "$input.disks"}, "assert": True}), {})
        assert outcomes(result)["r"] == "needs_input"

    def test_for_each_element_with_gap_is_judged_individually(self, tmp_path):
        rule = {"for_each": {"over": "$input.disks", "as": "d"}, "assert": {"ge": ["$d", 10]}}
        result = run(self.engine(tmp_path, rule), {"disks": [20, {"$state": "unknown"}]})
        assert (outcomes(result)["r[0]"], outcomes(result)["r[1]"]) == ("passed", "unresolved")

    def test_steps_first_failing_step_decides(self, tmp_path):
        rule = {"steps": [
            {"assert": {"ge": ["$input.cpu", 2]}, "code": "LOW", "message": "too low"},
            {"assert": {"le": ["$input.cpu", 8]}, "code": "HIGH", "message": "too high"},
            {"assert": {"div": [1, 0]}, "code": "NEVER"}]}
        engine = self.engine(tmp_path, rule)
        low, high = run(engine, {"cpu": 1}), run(engine, {"cpu": 9})
        assert (check(low, "r")["code"], check(low, "r")["message"]) == ("LOW", "too low")
        assert check(high, "r")["code"] == "HIGH"
        assert low["errors"] == [] and high["errors"] == []              # later steps are never evaluated
        assert [e["code"] for e in run(engine, {"cpu": 4})["errors"]] != []   # all passed -> the last step runs

    def test_step_when_skips_a_step(self, tmp_path):
        rule = {"steps": [{"when": {"eq": ["$input.tier", "gold"]}, "assert": False, "code": "GOLD"},
                          {"assert": True}]}
        engine = self.engine(tmp_path, rule)
        assert outcomes(run(engine, {"tier": "silver"}))["r"] == "passed"
        assert check(run(engine, {"tier": "gold"}), "r")["code"] == "GOLD"

    def test_step_with_its_own_on_fail(self, tmp_path):
        rule = {"steps": [{"assert": False, "kind": "recommendation", "message": "soft"},
                          {"assert": True}]}
        result = run(self.engine(tmp_path, rule), {})
        assert check(result, "r")["effect"] == "warn" and result["orderable"] is True

    def test_applies_to_products_variants_operations(self, tmp_path):
        rule = {"assert": False, "applies_to": {"products": ["other"]}}
        assert "r" not in outcomes(run(self.engine(tmp_path, rule), {}))
        rule = {"assert": False, "applies_to": {"products": ["p"], "when": {"eq": ["$input.tier", "gold"]}}}
        engine = self.engine(tmp_path / "w", rule)
        assert outcomes(run(engine, {"tier": "gold"}))["r"] == "failed"
        assert outcomes(run(engine, {"tier": "silver"}))["r"] == "not_applicable"
        assert outcomes(run(engine, {}))["r"] == "needs_input"


class TestGlobalAndInlineRulesAreEquivalent:
    """The same rule declared globally or inline in the product must behave identically."""

    RULES = [
        {"id": "plain", "assert": {"le": ["$input.cpu", 4]}},
        {"id": "conditional", "when": {"eq": ["$input.tier", "gold"]}, "assert": {"le": ["$input.cpu", 2]}},
        {"id": "only-this-product", "applies_to": {"products": ["p"]}, "assert": {"le": ["$input.cpu", 3]}},
        {"id": "other-product", "applies_to": {"products": ["q"]}, "assert": False},
        {"id": "other-variant", "applies_to": {"variants": ["nope"]}, "assert": False},
        {"id": "this-variant", "applies_to": {"variants": ["v1"]}, "assert": {"le": ["$input.cpu", 1]}},
        {"id": "other-operation", "applies_to": {"operations": ["nope"]}, "assert": False},
        {"id": "applies-when", "applies_to": {"when": {"eq": ["$input.tier", "gold"]}}, "assert": False},
        {"id": "soft", "kind": "recommendation", "assert": {"le": ["$input.cpu", 1]}},
        {"id": "each", "for_each": {"over": "$input.disks", "as": "d"}, "assert": {"ge": ["$d", 10]}},
        {"id": "unresolved", "assert": False, "on_fail": {"outcome": "unresolved"}},
        {"id": "steps", "steps": [{"assert": {"ge": ["$input.cpu", 2]}}, {"assert": {"le": ["$input.cpu", 3]}}]},
    ]
    FIELDS = [fld("cpu"), fld("tier", "string"), fld("disks", "list", items=fld("disk", "integer"))]
    VARIANTS = [{"id": "v1", "match": {"tier": "gold"}}, {"id": "v2", "match": {"tier": "silver"}}]
    REQUESTS = [{"cpu": 1, "tier": "gold", "disks": [10, 5]}, {"cpu": 9, "tier": "silver", "disks": []},
                {"cpu": 3, "tier": "gold"}, {"tier": "gold"}, {}]

    def engines(self, tmp_path):
        product = {"id": "p", "fields": self.FIELDS, "variants": self.VARIANTS, "operations": ["op1", "nope"]}
        other = {"id": "q", "fields": self.FIELDS, "operations": ["op1"]}
        operations = [{"id": "op1"}, {"id": "nope"}]
        global_engine = make(tmp_path / "global", [product, other], rules=self.RULES, operations=operations)
        inline_engine = make(tmp_path / "inline", [{**product, "rules": self.RULES}, other], operations=operations)
        return global_engine, inline_engine

    @staticmethod
    def rule_view(result):
        return [(c["id"], c["outcome"], c["severity"], c["effect"], c["code"]) for c in result["checks"] if c["source"] == "rule"]

    @pytest.mark.parametrize("values", REQUESTS)
    def test_identical_checks(self, tmp_path, values):
        global_engine, inline_engine = self.engines(tmp_path)
        a, b = run(global_engine, values, operation="op1"), run(inline_engine, values, operation="op1")
        assert self.rule_view(a) == self.rule_view(b)
        assert (a["orderable"], a["completeness"], a["blockers"]) == (b["orderable"], b["completeness"], b["blockers"])

    def test_the_filter_actually_filters_in_both_places(self, tmp_path):
        for engine in self.engines(tmp_path):
            result = run(engine, {"cpu": 1, "tier": "gold", "disks": [10]}, operation="op1")
            seen = {c["id"] for c in result["checks"]}
            assert "other-product" not in seen and "other-variant" not in seen and "other-operation" not in seen
            assert {"plain", "only-this-product", "this-variant"} <= seen

    def test_inline_rule_does_not_leak_into_other_products(self, tmp_path):
        _global, inline = self.engines(tmp_path)
        assert "plain" not in outcomes(run(inline, {"cpu": 99}, product="q", operation="op1"))
        assert outcomes(run(_global, {"cpu": 99}, product="q", operation="op1"))["plain"] == "failed"


# ── parameters ────────────────────────────────────────────────────────────────


class TestParameters:
    def engine(self, tmp_path, parameters):
        return make(tmp_path, [{"id": "p", "fields": [fld("cpu")]}], parameters=parameters, sources=[{"id": "doc"}],
                    rules=[{"id": "cap", "assert": {"le": ["$input.cpu", {"param": "limit"}]}}])

    def test_plain_parameter(self, tmp_path):
        engine = self.engine(tmp_path, [{"id": "limit", "value": 8}])
        assert check(run(engine, {"cpu": 8}), "cap")["outcome"] == "passed"
        assert check(run(engine, {"cpu": 9}), "cap")["outcome"] == "failed"

    def test_unresolved_candidates_make_dependent_checks_unresolved(self, tmp_path):
        engine = self.engine(tmp_path, [{"id": "limit", "candidates": [{"id": "a", "value": 8}, {"id": "b", "value": 16}]}])
        for cpu in (1, 100):                        # neither a passing nor a failing input is decided by a guess
            result = run(engine, {"cpu": cpu})
            found = check(result, "cap")
            assert (found["outcome"], found["code"]) == ("unresolved", "UNRESOLVED_BASIS")
            assert result["completeness"] == "unresolved" and result["orderable"] is False

    def test_resolution_picks_the_named_candidate(self, tmp_path):
        engine = self.engine(tmp_path, [{"id": "limit", "candidates": [{"id": "a", "value": 8}, {"id": "b", "value": 16}],
                                         "resolution": {"choose": "b", "reason": "reviewed"}}])
        assert check(run(engine, {"cpu": 12}), "cap")["outcome"] == "passed"

    def test_single_candidate_needs_no_resolution(self, tmp_path):
        engine = self.engine(tmp_path, [{"id": "limit", "candidates": [{"id": "a", "value": 8}]}])
        assert check(run(engine, {"cpu": 12}), "cap")["outcome"] == "failed"

    def test_disputed_parameter_is_unresolved_even_with_a_value(self, tmp_path):
        engine = self.engine(tmp_path, [{"id": "limit", "value": 8, "provenance": {"source": "doc", "status": "disputed"}}])
        assert check(run(engine, {"cpu": 1}), "cap")["outcome"] == "unresolved"

    def test_parameter_with_a_unit_is_a_quantity(self, tmp_path):
        engine = make(tmp_path, [{"id": "p", "fields": [fld("ram", "quantity", unit="GiB")]}],
                      parameters=[{"id": "limit", "value": 16, "unit": "GiB"}],
                      rules=[{"id": "cap", "assert": {"le": ["$input.ram", {"param": "limit"}]}}])
        assert check(run(engine, {"ram": "16384 MiB"}), "cap")["outcome"] == "passed"
        assert check(run(engine, {"ram": "17 GiB"}), "cap")["outcome"] == "failed"


# ── operations, windows, workflow-independent process checks ─────────────────


class TestOperations:
    def engine(self, tmp_path, **product):
        operations = [
            {"id": "order", "from_states": ["none"], "purposes": ["new_order"], "required": ["owner"]},
            {"id": "change", "from_states": ["active"], "requires_existing": True, "purposes": ["change"]},
            {"id": "approve-me", "approvals": ["ap"]},
        ]
        windows = [{"id": "sales", "purpose": "new_order", "from": "2031-01-01", "until": "2032-01-01"},
                   {"id": "changes", "purpose": "change", "from": "2031-01-01", "until": None}]
        product = {"id": "p", "fields": [fld("owner", "string")], "operations": ["order", "change", "approve-me"],
                   "availability": [{"purpose": "new_order", "window": "sales"}, {"purpose": "change", "window": "changes"}],
                   **product}
        return make(tmp_path, [product], operations=operations, windows=windows)

    def test_operation_is_required_when_the_catalog_defines_operations(self, tmp_path):
        found = check(run(self.engine(tmp_path), {"owner": "x"}), "operation")
        assert (found["outcome"], found["code"]) == ("needs_input", "OPERATION_REQUIRED")

    def test_unknown_and_not_offered_operation(self, tmp_path):
        engine = self.engine(tmp_path, operations=["order"])
        assert check(run(engine, {}, operation="ghost"), "operation")["code"] == "UNKNOWN_OPERATION"
        assert check(run(engine, {}, operation="change"), "operation")["code"] == "OPERATION_NOT_OFFERED"

    def test_operation_depends_on_the_lifecycle_state(self, tmp_path):
        engine = self.engine(tmp_path)
        ok = run(engine, {"owner": "x"}, operation="order", context={"evaluation_date": "2031-06-01"})
        assert check(ok, "operation")["outcome"] == "passed"
        wrong = run(engine, {"owner": "x"}, operation="order", context={"lifecycle_state": "active"})
        assert check(wrong, "operation")["code"] == "OPERATION_NOT_ALLOWED_IN_STATE" and wrong["orderable"] is False

    def test_operation_that_needs_an_existing_configuration(self, tmp_path):
        engine = self.engine(tmp_path)
        ctx = {"lifecycle_state": "active", "evaluation_date": "2031-06-01"}
        missing = run(engine, {"owner": "x"}, operation="change", context=ctx)
        assert (check(missing, "operation")["outcome"], check(missing, "operation")["code"]) == (
            "unresolved", "EXISTING_CONFIGURATION_MISSING")
        present = run(engine, {"owner": "x"}, operation="change", context=ctx, existing={"owner": "x"})
        assert check(present, "operation")["outcome"] == "passed"

    def test_operation_required_inputs(self, tmp_path):
        result = run(self.engine(tmp_path), {}, operation="order", context={"evaluation_date": "2031-06-01"})
        found = check(result, "operation:order:required:owner")
        assert found["outcome"] == "needs_input" and found["paths"] == ["input.owner"]

    @pytest.mark.parametrize("date, outcome, code", [
        ("2031-01-01", "passed", "WITHIN_WINDOW"), ("2031-12-31", "passed", "WITHIN_WINDOW"),
        ("2030-12-31", "failed", "OUTSIDE_WINDOW"), ("2032-01-01", "failed", "OUTSIDE_WINDOW"),
    ])
    def test_availability_window_boundaries(self, tmp_path, date, outcome, code):
        result = run(self.engine(tmp_path), {"owner": "x"}, operation="order", context={"evaluation_date": date})
        found = check(result, "availability:product:new_order:sales")
        assert (found["outcome"], found["code"], found["scope"]) == (outcome, code, "order")
        assert result["orderable"] is (outcome == "passed")

    def test_availability_without_an_evaluation_date_is_unresolved(self, tmp_path):
        result = run(self.engine(tmp_path), {"owner": "x"}, operation="order")
        found = check(result, "availability:product:new_order:sales")
        assert (found["outcome"], found["code"]) == ("unresolved", "EVALUATION_DATE_MISSING")
        assert result["orderable"] is False

    def test_only_windows_of_the_operations_purposes_are_checked(self, tmp_path):
        result = run(self.engine(tmp_path), {"owner": "x"}, operation="order", context={"evaluation_date": "2031-06-01"})
        assert not any(c["id"].startswith("availability:product:change") for c in result["checks"])

    def test_operation_approval_is_pending_until_granted(self, tmp_path):
        result = run(self.engine(tmp_path), {"owner": "x"}, operation="approve-me")
        found = check(result, "operation:approve-me:approval:ap")
        assert (found["outcome"], found["scope"]) == ("requires_approval", "order")
        assert result["approvals"][0]["status"] == "none" and result["orderable"] is False
        need = result["approvals"][0]
        grant = {"type": "ap", "subject": need["subject"], "fingerprint": need["fingerprint"], "decision": "granted"}
        done = run(self.engine(tmp_path), {"owner": "x"}, operation="approve-me", context={"approvals": [grant]})
        assert done["approvals"][0]["status"] == "granted" and done["orderable"] is True

    def test_relative_window_depends_on_a_confirmed_event(self, tmp_path):
        windows = [{"id": "intro", "purpose": "price", "from": {"event": "live"},
                    "until": {"event": "live", "offset": {"amount": 1, "unit": "calendar_months"}}}]
        engine = make(tmp_path, [{"id": "p", "availability": [{"purpose": "price", "window": "intro"}]}],
                      operations=[{"id": "o", "purposes": ["price"]}], windows=windows, events=[{"id": "live"}])
        base = {"evaluation_date": "2031-03-15"}
        missing = check(run(engine, {}, operation="o", context=base), "availability:product:price:intro")
        assert (missing["outcome"], missing["code"]) == ("unresolved", "WINDOW_UNDETERMINED")
        unconfirmed = check(run(engine, {}, operation="o", context={**base, "events": {"live": {"at": "2031-03-01"}}}),
                            "availability:product:price:intro")
        assert unconfirmed["outcome"] == "unresolved"
        confirmed = check(run(engine, {}, operation="o", context={**base, "events": {"live": {"at": "2031-03-01", "confirmed": True}}}),
                          "availability:product:price:intro")
        assert confirmed["outcome"] == "passed"
        late = check(run(engine, {}, operation="o", context={"evaluation_date": "2031-04-01",
                                                             "events": {"live": {"at": "2031-03-01", "confirmed": True}}}),
                     "availability:product:price:intro")
        assert late["outcome"] == "failed"


# ── choices, diff, compare ────────────────────────────────────────────────────


def make_small(tmp_path) -> Engine:
    return make(tmp_path, [{"id": "p", "fields": [fld("os", "enum", values=["a", "b"])]}])


class TestChoices:
    def engine(self, tmp_path, **manifest):
        fields = [fld("tier", "string"), fld("os", "enum", values=[{"id": "tux", "label": "Tux"}, "bsd", "plan9", "haiku"]),
                  fld("cpu", domain={"values": [1, 2], "exceptions": [{"id": "big", "when": True, "values": [4], "approval": "ap"}]},
                      presets=[1, 2, 3, 4]),
                  fld("shield", "boolean")]
        rules = [{"id": "no-plan9", "assert": {"ne": ["$input.os", "plan9"]}, "code": "NOT_SOLD", "message": "plan9 is retired"},
                 {"id": "haiku-needs-gold", "when": {"eq": ["$input.os", "haiku"]}, "assert": {"eq": ["$input.tier", "gold"]},
                  "code": "GOLD_ONLY"}]
        catalog = make(tmp_path, [{"id": "p", "fields": fields}], rules=rules, **{}) if not manifest else None
        if catalog is not None:
            return catalog
        sections = {"units": UNITS, "roles": ROLES, "approval_types": APPROVALS,
                    "products": [{"id": "p", "fields": fields}], "rules": rules}
        return Engine(load(tmp_path, sections, **manifest))

    def request(self, **values):
        return {"product": "p", "values": values}

    def test_enum_choices_with_reasons(self, tmp_path):
        result = self.engine(tmp_path).choices(self.request(tier="silver"), "os")
        by_id = {c["id"]: c for c in result["choices"]}
        assert set(by_id) == {"tux", "bsd", "plan9", "haiku"} and by_id["tux"]["label"] == "Tux"
        assert [by_id[k]["available"] for k in ("tux", "bsd", "plan9", "haiku")] == [True, True, False, False]
        assert by_id["plan9"]["reasons"][0]["code"] == "NOT_SOLD" and by_id["plan9"]["reasons"][0]["message"] == "plan9 is retired"
        assert by_id["plan9"]["reasons"][0]["check"] == "no-plan9"
        assert by_id["haiku"]["reasons"][0]["code"] == "GOLD_ONLY"

    def test_choice_becomes_available_when_its_condition_is_met(self, tmp_path):
        result = self.engine(tmp_path).choices(self.request(tier="gold"), "os")
        assert {c["id"]: c["available"] for c in result["choices"]}["haiku"] is True

    def test_undecided_dependencies_are_listed_not_counted_as_a_veto(self, tmp_path):
        result = self.engine(tmp_path).choices(self.request(), "os")
        haiku = {c["id"]: c for c in result["choices"]}["haiku"]
        assert haiku["available"] is True and haiku["undetermined"] == ["input.tier"]

    def test_choices_do_not_change_the_callers_request(self, tmp_path):
        request = self.request(tier="silver")
        before = repr(request)
        self.engine(tmp_path).choices(request, "os")
        assert repr(request) == before

    def test_boolean_and_preset_choices(self, tmp_path):
        engine = self.engine(tmp_path)
        assert [c["id"] for c in engine.choices(self.request(), "shield")["choices"]] == [True, False]
        presets = engine.choices(self.request(), "cpu")
        assert [c["id"] for c in presets["choices"]] == [1, 2, 3, 4]

    def test_domain_exception_marks_a_choice_as_needing_approval(self, tmp_path):
        by_id = {c["id"]: c for c in self.engine(tmp_path).choices(self.request(), "cpu")["choices"]}
        assert [by_id[k]["available"] for k in (1, 2, 3, 4)] == [True, True, False, True]
        assert by_id[4]["approval_required"] is True and by_id[1]["approval_required"] is False
        assert by_id[3]["reasons"][0]["code"] == "OUTSIDE_DOMAIN"

    def test_domain_is_described_not_expanded(self, tmp_path):
        domain = self.engine(tmp_path).choices(self.request(), "cpu")["domain"]
        assert domain["values"] == [1, 2] and domain["exceptions"] == ["big"] and domain["unit"] is None

    def test_too_many_candidates_are_truncated_not_enumerated(self, tmp_path):
        engine = self.engine(tmp_path, limits={"max_choices": 3})
        result = engine.choices(self.request(), "os")
        assert result["truncated"] is True and result["choices"] == [] and "More than 3" in result["message"]
        assert "truncated" not in make_small(tmp_path / "small").choices(self.request(), "os")

    def test_unknown_field_has_no_choices(self, tmp_path):
        assert self.engine(tmp_path).choices(self.request(), "ghost")["choices"] == []

    def test_reference_choices_come_from_the_catalog_section(self, tmp_path):
        engine = make(tmp_path, [{"id": "p", "fields": [fld("backup", "ref", source={"section": "options"})]}],
                      options=[{"id": "daily", "label": "Daily"}, {"id": "hourly"}])
        result = engine.choices(self.request(), "backup")
        assert [(c["id"], c["label"]) for c in result["choices"]] == [("daily", "Daily"), ("hourly", "hourly")]


class TestDiffAndCompare:
    def test_diff_reports_added_removed_and_changed_sorted_by_path(self):
        before = {"a": 1, "b": {"x": 1, "y": [1, 2]}, "gone": True}
        after = {"a": 2, "b": {"x": 1, "y": [1, 3]}, "new": "n"}
        assert Engine.diff(before, after) == [
            {"path": "a", "change": "changed", "before": 1, "after": 2},
            {"path": "b.y[1]", "change": "changed", "before": 2, "after": 3},
            {"path": "gone", "change": "removed", "before": True},
            {"path": "new", "change": "added", "after": "n"},
        ]

    def test_diff_of_equal_documents_is_empty(self):
        document = {"a": [1, {"b": None}], "c": "x"}
        assert Engine.diff(document, {"a": [1, {"b": None}], "c": "x"}) == []

    def test_lists_of_different_length_are_one_change(self):
        assert Engine.diff({"l": [1, 2]}, {"l": [1, 2, 3]}) == [
            {"path": "l", "change": "changed", "before": [1, 2], "after": [1, 2, 3]}]

    def test_type_change_and_none(self):
        assert Engine.diff({"a": None}, {"a": 0}) == [{"path": "a", "change": "changed", "before": None, "after": 0}]
        assert Engine.diff({"a": {"x": 1}}, {"a": [1]}) == [{"path": "a", "change": "changed", "before": {"x": 1}, "after": [1]}]
        assert Engine.diff(1, 2) == [{"path": "", "change": "changed", "before": 1, "after": 2}]

    def test_diff_treats_numerically_equal_values_as_equal(self):
        from decimal import Decimal
        assert Engine.diff({"a": Decimal("1.0")}, {"a": 1}) == []

    def engines(self, tmp_path, limit_before=8, limit_after=4):
        def build(name, limit):
            return make(tmp_path / name, [{"id": "p", "fields": [fld("cpu")]}],
                        rules=[{"id": "cap", "assert": {"le": ["$input.cpu", limit]}}],
                        derivations=[{"id": "d", "set": {"cap": limit}}])
        return build("before", limit_before), build("after", limit_after)

    def test_compare_shows_what_a_catalog_change_does_to_one_request(self, tmp_path):
        before, after = self.engines(tmp_path)
        report = before.compare(after, {"product": "p", "values": {"cpu": 6}})
        assert report["from"]["hash"] != report["to"]["hash"]
        assert report["before"] == {"orderable": True, "completeness": "complete"}
        assert report["after"] == {"orderable": False, "completeness": "complete"}
        paths = {d["path"]: d for d in report["differences"]}
        assert paths["checks.cap.outcome"] == {"path": "checks.cap.outcome", "change": "changed", "before": "passed",
                                               "after": "failed"}
        assert paths["derived.cap"]["after"] == 4 and paths["orderable"]["after"] is False

    def test_compare_of_identical_catalogs_has_no_differences(self, tmp_path):
        before, again = self.engines(tmp_path, 8, 8)
        assert before.compare(again, {"product": "p", "values": {"cpu": 6}})["differences"] == []

    def test_compare_does_not_mutate_either_engine(self, tmp_path):
        before, after = self.engines(tmp_path)
        hashes = (before.catalog.content_hash, after.catalog.content_hash)
        before.compare(after, {"product": "p", "values": {"cpu": 6}})
        assert (before.catalog.content_hash, after.catalog.content_hash) == hashes


class TestEngineRobustness:
    def test_deep_definition_chain_is_an_engine_error_not_a_crash(self, tmp_path):
        count = 38
        definitions = []
        for index in range(count):
            node: Any = {"def": f"d{index + 1}"} if index < count - 1 else True
            for _ in range(30):
                node = {"not": node}
            definitions.append({"id": f"d{index}", "expr": node})
        engine = Engine(load(tmp_path, {"definitions": definitions, "products": [{"id": "p", "fields": [fld("x")]}],
                                        "rules": [{"id": "r", "assert": {"def": "d0"}}]}))
        result = run(engine, {"x": 1})
        assert result["orderable"] is False

    def test_normalize_returns_typed_values_and_only_field_findings(self, tmp_path):
        engine = make(tmp_path, [{"id": "p", "fields": [fld("n"), fld("dec", "decimal", default="1.50")]}],
                      rules=[{"id": "r", "assert": False}])
        result = engine.normalize({"product": "p", "values": {"n": "bad", "ghost": 1}})
        assert result["values"]["dec"] == "1.5" and result["defaults_applied"] == ["dec"]
        assert {f["code"] for f in result["findings"]} == {"FIELD_TYPE", "UNDECLARED_FIELD"}

    def test_describe_products_hides_abstract_ones_and_sorts(self, tmp_path):
        engine = make(tmp_path, [{"id": "b", "label": "B", "ui": {"order": 2}}, {"id": "a", "label": "A", "ui": {"order": 1}},
                                 {"id": "base", "abstract": True}])
        assert [p["id"] for p in engine.describe_products()] == ["a", "b"]
