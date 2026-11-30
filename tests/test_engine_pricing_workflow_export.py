"""Unit tests of price calculation, workflow functions and exports on small synthetic catalogs."""
from __future__ import annotations

import csv
import io
import json
from decimal import Decimal
from typing import Any

import pytest
import yaml
from support import load

from app.engine import CatalogError, Engine
from app.engine import workflow as wf
from app.engine.diagnostics import EvalError

UNITS = [{"id": "GiB", "dimension": "data", "factor": 1073741824}, {"id": "MiB", "dimension": "data", "factor": 1048576}]
ROUND_LINE = {"mode": "half_up", "digits": 2, "level": "line"}
ROUND_TOTAL = {"mode": "half_up", "digits": 2, "level": "total"}
D = Decimal


def fld(field_id: str, kind: str = "integer", **extra: Any) -> dict:
    return {"id": field_id, "type": kind, **extra}


def qty(value: str = "$input.n", **extra: Any) -> dict:
    return {"basis": "ordered", "value": value, **extra}


def item(item_id: str, model: str = "per_unit", charge: str = "one_time", **extra: Any) -> dict:
    return {"id": item_id, "charge": charge, "model": model, **extra}


# ═══ pricing ═══════════════════════════════════════════════════════════════════


def price_engine(tmp_path, items, adjustments=(), rounding=ROUND_LINE, extra_lists=(), fields=None, **sections):
    price_list = {"id": "pl", "currency": "XTS", "rounding": rounding, "items": items}
    if adjustments:
        price_list["adjustments"] = list(adjustments)
    product = {"id": "p", "fields": fields if fields is not None else [fld("n"), fld("size", "quantity", unit="GiB")]}
    sections = {"units": UNITS, "products": [product, {"id": "other"}], "price_lists": [price_list, *extra_lists], **sections}
    return Engine(load(tmp_path, sections))


def price(engine, values=None, **request):
    result = engine.evaluate({"product": "p", "values": values or {}, **request})
    return result["price"]


def line(result, line_id):
    found = [entry for entry in result["lines"] if entry["id"] == line_id]
    assert len(found) == 1, f"{line_id!r} not in {[entry['id'] for entry in result['lines']]}"
    return found[0]


def n(value):
    """Plain results carry non-integral decimals as exact text; compare them as decimals."""
    return None if value is None else D(str(value))


def total(result, charge="one_time", period=None):
    found = [t for t in result["totals"] if t["charge"] == charge and t["period"] == period]
    assert len(found) == 1, result["totals"]
    return found[0]


class TestPriceModels:
    def test_flat(self, tmp_path):
        result = price(price_engine(tmp_path, [item("f", "flat", amount=100)]))
        assert (line(result, "f")["amount"], line(result, "f")["status"]) == (100, "calculated")
        assert total(result)["amount"] == 100 and result["completeness"] == "complete" and result["currency"] == "XTS"

    def test_flat_with_an_expression(self, tmp_path):
        result = price(price_engine(tmp_path, [item("f", "flat", amount={"mul": ["$input.n", 10]})]), {"n": 3})
        assert line(result, "f")["amount"] == 30

    def test_per_unit(self, tmp_path):
        result = price(price_engine(tmp_path, [item("u", quantity=qty(), unit_price="2.5")]), {"n": 4})
        entry = line(result, "u")
        assert (entry["amount"], entry["quantity"], entry["unit_price"], entry["billable_quantity"]) == (10, 4, "2.5", 4)

    def test_quantity_is_converted_to_the_billing_unit(self, tmp_path):
        engine = price_engine(tmp_path, [item("u", quantity=qty("$input.size", unit="GiB"), unit_price=3)])
        result = price(engine, {"size": "2048 MiB"})
        assert (line(result, "u")["quantity"], line(result, "u")["unit"], line(result, "u")["amount"]) == (2, "GiB", 6)

    def test_per_block_pricing(self, tmp_path):
        engine = price_engine(tmp_path, [item("u", quantity=qty(per=10), unit_price=4)])
        assert line(price(engine, {"n": 25}), "u")["amount"] == 10          # 2.5 blocks of 10 units, no silent rounding

    def test_quantity_rounding_step_defaults_to_ceiling(self, tmp_path):
        engine = price_engine(tmp_path, [item("u", quantity=qty(per=10, rounding={"step": 10}), unit_price=4)])
        result = price(engine, {"n": 25})
        assert (line(result, "u")["quantity"], line(result, "u")["amount"]) == (30, 12)
        assert line(price(engine, {"n": 30}), "u")["amount"] == 12

    @pytest.mark.parametrize("mode, expected_quantity", [("ceiling", 20), ("floor", 10), ("half_up", 10), ("up", 20), ("down", 10)])
    def test_quantity_rounding_modes(self, tmp_path, mode, expected_quantity):
        engine = price_engine(tmp_path, [item("u", quantity=qty(rounding={"step": 10, "mode": mode}), unit_price=1)])
        assert line(price(engine, {"n": 14}), "u")["quantity"] == expected_quantity

    def test_minimum_quantity(self, tmp_path):
        engine = price_engine(tmp_path, [item("u", quantity=qty(minimum=5), unit_price=2)])
        low, high = price(engine, {"n": 2}), price(engine, {"n": 8})
        assert (line(low, "u")["billable_quantity"], line(low, "u")["amount"]) == (5, 10)
        assert "Minimum quantity 5 applied." in line(low, "u")["assumptions"] and "Minimum quantity 5 applied." in low["assumptions"]
        assert (line(high, "u")["amount"], line(high, "u")["assumptions"]) == (16, [])

    def test_included_quantity(self, tmp_path):
        engine = price_engine(tmp_path, [item("u", quantity=qty(included=3), unit_price=2)])
        partly, fully = price(engine, {"n": 10}), price(engine, {"n": 2})
        assert (line(partly, "u")["included_quantity"], line(partly, "u")["billable_quantity"], line(partly, "u")["amount"]) == (3, 7, 14)
        assert (line(fully, "u")["billable_quantity"], line(fully, "u")["amount"], line(fully, "u")["status"]) == (0, 0, "included")

    def test_minimum_charge(self, tmp_path):
        engine = price_engine(tmp_path, [item("u", quantity=qty(), unit_price=2, minimum_charge=50)])
        small = price(engine, {"n": 5})
        assert line(small, "u")["amount"] == 50 and "Minimum charge applied." in line(small, "u")["assumptions"]
        assert line(price(engine, {"n": 30}), "u")["amount"] == 60
        assert line(price(engine, {"n": 0}), "u")["amount"] == 0             # nothing consumed, nothing charged

    def test_graduated_band_edges(self, tmp_path):
        tiers = [{"up_to": 10, "unit_price": 1}, {"up_to": 20, "unit_price": 0.5}, {"up_to": None, "unit_price": 0.25}]
        engine = price_engine(tmp_path, [item("g", "graduated", quantity=qty(), tiers=tiers)])
        expected = {0: 0, 1: 1, 10: 10, 11: D("10.5"), 20: 15, 21: D("15.25"), 40: 20}
        for units, amount in expected.items():
            assert n(line(price(engine, {"n": units}), "g")["amount"]) == D(str(amount)), units

    def test_graduated_breakdown_names_the_bands_used(self, tmp_path):
        tiers = [{"up_to": 10, "unit_price": 1}, {"up_to": None, "unit_price": 0.5}]
        engine = price_engine(tmp_path, [item("g", "graduated", quantity=qty(), tiers=tiers)])
        breakdown = line(price(engine, {"n": 14}), "g")["tiers"]
        assert [(b["up_to"], b["units"], b["amount"]) for b in breakdown] == [(10, 10, 10), (None, 4, 2)]

    def test_graduated_with_a_flat_component_per_band_used(self, tmp_path):
        tiers = [{"up_to": 10, "unit_price": 1, "flat": 5}, {"up_to": None, "unit_price": 1, "flat": 3}]
        engine = price_engine(tmp_path, [item("g", "graduated", quantity=qty(), tiers=tiers)])
        assert line(price(engine, {"n": 4}), "g")["amount"] == 9
        assert line(price(engine, {"n": 12}), "g")["amount"] == 12 + 5 + 3

    def test_volume_prices_every_unit_at_the_band_price(self, tmp_path):
        tiers = [{"up_to": 10, "unit_price": 1}, {"up_to": 20, "unit_price": 0.5}, {"up_to": None, "unit_price": 0.25}]
        engine = price_engine(tmp_path, [item("v", "volume", quantity=qty(), tiers=tiers)])
        expected = {1: 1, 10: 10, 11: D("5.5"), 20: 10, 21: D("5.25"), 40: 10}
        for units, amount in expected.items():
            assert n(line(price(engine, {"n": units}), "v")["amount"]) == D(str(amount)), units

    @pytest.mark.parametrize("model", ["graduated", "volume"])
    def test_quantity_beyond_the_last_closed_band_is_unknown_not_zero(self, tmp_path, model):
        tiers = [{"up_to": 10, "unit_price": 1}, {"up_to": 20, "unit_price": 1}]
        engine = price_engine(tmp_path, [item("t", model, quantity=qty(), tiers=tiers),
                                         item("anchor", "flat", amount=7)])
        covered = price(engine, {"n": 20})
        assert line(covered, "t")["status"] == "calculated" and line(covered, "t")["amount"] == 20
        beyond = price(engine, {"n": 21})
        entry = line(beyond, "t")
        assert (entry["status"], entry["amount"]) == ("unknown", None) and "No price tier covers" in entry["reason"]
        assert beyond["completeness"] == "partial" and total(beyond)["status"] == "incomplete"
        assert total(beyond)["amount"] == 7                                  # the known part, never a guessed zero
        assert [u["id"] for u in beyond["unknown"]] == ["t"]

    def test_unusable_quantity_makes_the_line_unknown(self, tmp_path):
        engine = price_engine(tmp_path, [item("u", quantity=qty(), unit_price=2)])
        result = price(engine, {})
        entry = line(result, "u")
        assert (entry["status"], entry["amount"], entry["missing"]) == ("unknown", None, ["input.n"])
        assert result["completeness"] == "unknown" and result["totals"][0]["status"] == "incomplete"

    def test_line_applicability_condition(self, tmp_path):
        engine = price_engine(tmp_path, [item("gold", "flat", amount=9, when={"eq": ["$input.n", 1]})])
        assert [entry["id"] for entry in price(engine, {"n": 1})["lines"]] == ["gold"]
        assert price(engine, {"n": 2})["lines"] == []
        assert line(price(engine, {}), "gold")["status"] == "unknown"       # undecidable: reported, not dropped

    def test_usage_estimate_and_measured_basis_are_estimates(self, tmp_path):
        items = [item("use", charge="usage", period="month", quantity=qty(), unit_price=1),
                 item("meas", quantity={"basis": "measured", "value": "$input.n"}, unit_price=1),
                 item("est", "flat", amount=5, estimate=True)]
        result = price(price_engine(tmp_path, items), {"n": 3})
        assert [line(result, i)["status"] for i in ("use", "meas", "est")] == ["estimate"] * 3
        assert total(result, "usage", "month")["status"] == "estimate" and total(result)["status"] == "estimate"
        assert any("measured" in a for a in result["assumptions"])

    def test_totals_are_kept_per_charge_and_period(self, tmp_path):
        items = [item("a", "flat", amount=10), item("b", "flat", charge="recurring", period="month", amount=5),
                 item("c", "flat", charge="recurring", period="year", amount=50), item("d", "flat", amount=1)]
        result = price(price_engine(tmp_path, items))
        assert [(t["charge"], t["period"], t["amount"]) for t in result["totals"]] == [
            ("one_time", None, 11), ("recurring", "month", 5), ("recurring", "year", 50)]

    def test_shared_resource_that_already_exists_is_not_charged_again(self, tmp_path):
        engine = price_engine(tmp_path, [item("s", "flat", amount=40, scope="shared", share_key="$input.n")])
        assert line(price(engine, {"n": 7}), "s")["amount"] == 40
        existing = price(engine, {"n": 7}, context={"shared_existing": [7]})
        assert (line(existing, "s")["status"], line(existing, "s")["amount"]) == ("included", 0)
        assert any("already exists" in a for a in existing["assumptions"])

    def test_price_is_absent_when_not_requested_or_focused(self, tmp_path):
        engine = price_engine(tmp_path, [item("f", "flat", amount=1)])
        assert engine.evaluate({"product": "p", "values": {}}, price=False)["price"] is None
        assert engine.evaluate({"product": "p", "values": {}}, focus="n")["price"] is None
        assert engine.evaluate({})["price"] is None

    def test_evaluation_with_a_missing_price_is_not_orderable_unaffected_but_reported(self, tmp_path):
        result = price_engine(tmp_path, [item("u", quantity=qty(), unit_price=2)]).evaluate({"product": "p", "values": {}})
        assert result["price"]["completeness"] == "unknown"


class TestMissingPrices:
    @pytest.fixture()
    def engine(self, tmp_path):
        parameters = [{"id": "contested", "candidates": [{"id": "a", "value": 1}, {"id": "b", "value": 2}]},
                      {"id": "firm", "value": 5}]
        tables = [{"id": "prices", "keys": [{"id": "k", "match": "exact"}], "rows": [{"k": "known", "p": 3}]}]
        items = [item("firm", "flat", amount={"param": "firm"}),
                 item("contested", "flat", amount={"param": "contested"}),
                 item("absent", "flat", amount={"table_lookup": {"table": "prices", "keys": {"k": "ghost"}, "field": "p"}}),
                 item("table", "flat", amount={"table_lookup": {"table": "prices", "keys": {"k": "known"}, "field": "p"}})]
        return price_engine(tmp_path, items, parameters=parameters, tables=tables)

    def test_missing_prices_are_unknown_and_never_zero(self, engine):
        result = price(engine)
        assert (line(result, "firm")["amount"], line(result, "table")["amount"]) == (5, 3)
        for line_id in ("contested", "absent"):
            assert (line(result, line_id)["status"], line(result, line_id)["amount"]) == ("unknown", None)
        assert line(result, "absent")["reason"].startswith("The price is not available")

    def test_completeness_is_partial_when_some_positions_are_known(self, engine):
        result = price(engine)
        assert result["completeness"] == "partial"
        assert sorted(u["id"] for u in result["unknown"]) == ["absent", "contested"]
        assert total(result)["status"] == "incomplete" and total(result)["amount"] == 8

    def test_completeness_is_unknown_when_nothing_is_known(self, tmp_path):
        parameters = [{"id": "contested", "candidates": [{"id": "a", "value": 1}, {"id": "b", "value": 2}]}]
        result = price(price_engine(tmp_path, [item("c", "flat", amount={"param": "contested"})], parameters=parameters))
        assert result["completeness"] == "unknown"

    def test_a_price_that_is_a_quantity_is_an_engine_error_for_that_line(self, tmp_path):
        engine = price_engine(tmp_path, [item("bad", "flat", amount={"qty": [1, "GiB"]}), item("ok", "flat", amount=1)])
        evaluation = engine.evaluate({"product": "p", "values": {}})
        assert [e["source"] for e in evaluation["errors"]] == ["price:bad"] and evaluation["errors"][0]["code"] == "UNIT_MISMATCH"
        assert line(evaluation["price"], "bad")["status"] == "unknown" and line(evaluation["price"], "ok")["amount"] == 1
        assert evaluation["orderable"] is False


class TestRounding:
    ITEMS = [item(name, "flat", amount="0.3333") for name in ("a", "b", "c")]

    def test_line_level_rounding_rounds_each_position_first(self, tmp_path):
        result = price(price_engine(tmp_path, self.ITEMS, rounding=ROUND_LINE))
        assert [n(line(result, i)["amount"]) for i in "abc"] == [D("0.33")] * 3
        assert n(total(result)["amount"]) == D("0.99")

    def test_total_level_rounding_sums_exact_values_first(self, tmp_path):
        result = price(price_engine(tmp_path, self.ITEMS, rounding=ROUND_TOTAL))
        assert [n(line(result, i)["amount"]) for i in "abc"] == [D("0.3333")] * 3
        assert n(total(result)["amount"]) == 1

    @pytest.mark.parametrize("mode, expected", [("half_up", "0.13"), ("half_even", "0.12"), ("half_down", "0.12"),
                                                ("up", "0.13"), ("down", "0.12"), ("ceiling", "0.13"), ("floor", "0.12")])
    def test_rounding_mode_applies_to_the_tie(self, tmp_path, mode, expected):
        rounding = {"mode": mode, "digits": 2, "level": "line"}
        result = price(price_engine(tmp_path, [item("a", "flat", amount="0.125")], rounding=rounding))
        assert n(line(result, "a")["amount"]) == D(expected)

    def test_digits(self, tmp_path):
        zero = price(price_engine(tmp_path, [item("a", "flat", amount="12.5")], rounding={**ROUND_LINE, "digits": 0}))
        assert line(zero, "a")["amount"] == 13
        three = price(price_engine(tmp_path / "t", [item("a", "flat", amount="1.23456")], rounding={**ROUND_LINE, "digits": 3}))
        assert n(line(three, "a")["amount"]) == D("1.235")


class TestAdjustments:
    ITEMS = [item("a", "flat", amount=100), item("b", "flat", amount=50), item("rent", "flat", charge="recurring",
                                                                          period="month", amount=20)]

    def adjust(self, tmp_path, adjustments, items=None, **kw):
        return price(price_engine(tmp_path, items or self.ITEMS, adjustments, **kw), kw.get("values"))

    def test_discount_on_the_subtotal(self, tmp_path):
        result = self.adjust(tmp_path, [{"id": "d", "kind": "discount", "percent": 10, "base": "subtotal", "order": 1,
                                         "charge": "one_time"}])
        record = result["adjustments"][0]
        assert (record["amount"], record["base_amount"], record["kind"], record["status"]) == (-15, 150, "discount", "calculated")
        assert total(result)["amount"] == 135 and total(result, "recurring", "month")["amount"] == 20

    def test_surcharge_and_fixed_amount(self, tmp_path):
        result = self.adjust(tmp_path, [{"id": "s", "kind": "surcharge", "percent": 10, "base": "subtotal", "order": 1,
                                         "charge": "one_time"},
                                        {"id": "f", "kind": "discount", "amount": 5, "base": "subtotal", "order": 2,
                                         "charge": "one_time"}])
        assert [r["amount"] for r in result["adjustments"]] == [15, -5] and total(result)["amount"] == 160

    def test_subtotal_base_ignores_earlier_adjustments_running_base_includes_them(self, tmp_path):
        base = {"charge": "one_time", "kind": "surcharge", "percent": 10}
        first = {"id": "first", "kind": "discount", "percent": 20, "base": "subtotal", "order": 1, "charge": "one_time"}
        on_subtotal = self.adjust(tmp_path / "s", [first, {**base, "id": "second", "base": "subtotal", "order": 2}])
        on_running = self.adjust(tmp_path / "r", [first, {**base, "id": "second", "base": "running", "order": 2}])
        assert on_subtotal["adjustments"][1]["amount"] == 15 and total(on_subtotal)["amount"] == 135
        assert on_running["adjustments"][1]["amount"] == 12 and on_running["adjustments"][1]["base_amount"] == 120
        assert total(on_running)["amount"] == 132

    def test_order_decides_not_the_declaration_sequence(self, tmp_path):
        discount = {"id": "d", "kind": "discount", "percent": 20, "base": "running", "order": 2, "charge": "one_time"}
        surcharge = {"id": "s", "kind": "surcharge", "amount": 30, "base": "running", "order": 1, "charge": "one_time"}
        result = self.adjust(tmp_path, [discount, surcharge])
        assert [r["id"] for r in result["adjustments"]] == ["s", "d"]
        assert result["adjustments"][1]["base_amount"] == 180 and total(result)["amount"] == 144

    def test_base_items_limits_the_base_to_the_named_positions(self, tmp_path):
        result = self.adjust(tmp_path, [{"id": "d", "kind": "discount", "percent": 10, "base": "items", "items": ["a"],
                                         "order": 1, "charge": "one_time"}])
        assert result["adjustments"][0]["base_amount"] == 100 and total(result)["amount"] == 140

    def test_charge_filter_and_all(self, tmp_path):
        everywhere = self.adjust(tmp_path / "all", [{"id": "d", "kind": "discount", "percent": 10, "base": "subtotal",
                                                      "order": 1}])
        assert {(r["charge"], r["period"]) for r in everywhere["adjustments"]} == {("one_time", None), ("recurring", "month")}
        assert total(everywhere)["amount"] == 135 and total(everywhere, "recurring", "month")["amount"] == 18
        only = self.adjust(tmp_path / "rec", [{"id": "d", "kind": "discount", "percent": 10, "base": "subtotal", "order": 1,
                                                "charge": "recurring"}])
        assert [(r["charge"]) for r in only["adjustments"]] == ["recurring"]

    def test_adjustment_condition(self, tmp_path):
        spec = {"id": "d", "kind": "discount", "percent": 10, "base": "subtotal", "order": 1, "charge": "one_time",
                "when": {"eq": ["$input.n", 1]}}
        engine = price_engine(tmp_path, self.ITEMS, [spec])
        assert price(engine, {"n": 1})["adjustments"][0]["amount"] == -15
        assert price(engine, {"n": 2})["adjustments"] == []
        undecided = price(engine, {})["adjustments"][0]
        assert undecided["status"] == "unknown"

    def test_adjustment_rounding_follows_the_price_list(self, tmp_path):
        items = [item("a", "flat", amount="33.33")]
        spec = [{"id": "d", "kind": "discount", "percent": "12.5", "base": "subtotal", "order": 1, "charge": "one_time"}]
        by_line = price(price_engine(tmp_path / "l", items, spec, rounding=ROUND_LINE))
        by_total = price(price_engine(tmp_path / "t", items, spec, rounding=ROUND_TOTAL))
        assert n(by_line["adjustments"][0]["amount"]) == D("-4.17") and n(total(by_line)["amount"]) == D("29.16")
        assert n(by_total["adjustments"][0]["amount"]) == D("-4.16625") and n(total(by_total)["amount"]) == D("29.16")

    def test_incomplete_base_makes_the_adjustment_unknown(self, tmp_path):
        items = [item("a", "flat", amount=100), item("u", quantity=qty(), unit_price=1)]
        spec = [{"id": "d", "kind": "discount", "percent": 10, "base": "subtotal", "order": 1, "charge": "one_time"}]
        result = price(price_engine(tmp_path, items, spec), {})
        assert (result["adjustments"][0]["status"], result["adjustments"][0]["amount"]) == ("unknown", None)
        assert total(result)["status"] == "incomplete" and result["completeness"] == "partial"
        assert sorted(u["id"] for u in result["unknown"]) == ["d", "u"]

    def test_unknown_rate_makes_the_adjustment_unknown(self, tmp_path):
        parameters = [{"id": "rate", "candidates": [{"id": "a", "value": 5}, {"id": "b", "value": 10}]}]
        spec = [{"id": "d", "kind": "discount", "percent": {"param": "rate"}, "base": "subtotal", "order": 1,
                 "charge": "one_time"}]
        result = price(price_engine(tmp_path, self.ITEMS, spec, parameters=parameters))
        assert result["adjustments"][0]["status"] == "unknown" and total(result)["amount"] == 150


class TestPriceListSelection:
    def lists(self, **overrides):
        def make(list_id, amount, **extra):
            return {"id": list_id, "currency": "XTS", "rounding": ROUND_LINE, "items": [item("f", "flat", amount=amount)], **extra}
        return make, overrides

    def engine(self, tmp_path, lists, windows=True):
        sections = {"units": UNITS, "products": [{"id": "p"}, {"id": "q"}], "price_lists": lists}
        if windows:
            sections["windows"] = [{"id": "y31", "purpose": "price", "from": "2031-01-01", "until": "2032-01-01"},
                                   {"id": "y32", "purpose": "price", "from": "2032-01-01", "until": "2033-01-01"}]
        return Engine(load(tmp_path, sections))

    def priced(self, engine, **context):
        return engine.evaluate({"product": "p", "context": context})["price"]

    def two_years(self, tmp_path):
        return self.engine(tmp_path, [
            {"id": "pl31", "currency": "XTS", "rounding": ROUND_LINE, "window": "y31", "items": [item("f", "flat", amount=31)]},
            {"id": "pl32", "currency": "XTS", "rounding": ROUND_LINE, "window": "y32", "items": [item("f", "flat", amount=32)]}])

    def test_window_selects_the_list(self, tmp_path):
        engine = self.two_years(tmp_path)
        assert self.priced(engine, evaluation_date="2031-06-01")["price_list"] == "pl31"
        assert self.priced(engine, evaluation_date="2032-06-01")["price_list"] == "pl32"

    def test_window_edges_belong_to_exactly_one_list(self, tmp_path):
        engine = self.two_years(tmp_path)
        assert self.priced(engine, evaluation_date="2031-12-31")["price_list"] == "pl31"
        assert self.priced(engine, evaluation_date="2032-01-01")["price_list"] == "pl32"
        assert self.priced(engine, evaluation_date="2031-01-01")["price_list"] == "pl31"

    def test_pricing_date_overrides_the_evaluation_date(self, tmp_path):
        engine = self.two_years(tmp_path)
        assert self.priced(engine, evaluation_date="2031-06-01", pricing_date="2032-06-01")["price_list"] == "pl32"

    def test_no_valid_list_and_undetermined_list(self, tmp_path):
        engine = self.two_years(tmp_path)
        outside = self.priced(engine, evaluation_date="2040-01-01")
        assert outside["completeness"] == "unknown" and outside["unknown"][0]["code"] == "NO_VALID_PRICE_LIST"
        assert outside["totals"] == [] and outside["lines"] == []
        no_date = self.priced(engine)
        assert no_date["unknown"][0]["code"] == "PRICE_LIST_UNDETERMINED"

    def test_two_valid_lists_without_priority_are_ambiguous(self, tmp_path):
        make, _ = self.lists()
        engine = self.engine(tmp_path, [make("a", 1), make("b", 2)], windows=False)
        result = self.priced(engine)
        assert result["completeness"] == "unknown" and result["unknown"][0]["code"] == "AMBIGUOUS_PRICE_LIST"
        assert "a, b" in result["unknown"][0]["message"] and result["lines"] == []

    def test_priority_decides_when_every_list_has_a_distinct_one(self, tmp_path):
        make, _ = self.lists()
        engine = self.engine(tmp_path, [make("a", 1, priority=1), make("b", 2, priority=7), make("c", 3, priority=3)], windows=False)
        assert self.priced(engine)["price_list"] == "b"

    @pytest.mark.parametrize("priorities", [(5, 5), (None, 5), (5, None)])
    def test_equal_or_partial_priorities_stay_ambiguous(self, tmp_path, priorities):
        make, _ = self.lists()
        lists = [make(name, 1, **({} if p is None else {"priority": p})) for name, p in zip("ab", priorities)]
        assert self.priced(self.engine(tmp_path, lists, windows=False))["unknown"][0]["code"] == "AMBIGUOUS_PRICE_LIST"

    def test_a_list_outside_its_window_does_not_take_part_in_the_ambiguity(self, tmp_path):
        engine = self.engine(tmp_path, [
            {"id": "a", "currency": "XTS", "rounding": ROUND_LINE, "window": "y31", "items": [item("f", "flat", amount=1)]},
            {"id": "b", "currency": "XTS", "rounding": ROUND_LINE, "items": [item("f", "flat", amount=2)]}])
        assert self.priced(engine, evaluation_date="2032-06-01")["price_list"] == "b"
        assert self.priced(engine, evaluation_date="2031-06-01")["unknown"][0]["code"] == "AMBIGUOUS_PRICE_LIST"

    def test_applies_to_filters_by_product(self, tmp_path):
        make, _ = self.lists()
        engine = self.engine(tmp_path, [make("only-q", 1, applies_to={"products": ["q"]}),
                                        make("only-p", 2, applies_to={"products": ["p"]})], windows=False)
        assert self.priced(engine)["price_list"] == "only-p"

    def test_a_product_without_any_applicable_list_is_not_priced(self, tmp_path):
        make, _ = self.lists()
        engine = self.engine(tmp_path, [make("only-q", 1, applies_to={"products": ["q"]})], windows=False)
        result = self.priced(engine)
        assert (result["completeness"], result["unknown"], result["lines"]) == ("not_priced", [], [])

    def test_undecidable_applicability_is_reported(self, tmp_path):
        make, _ = self.lists()
        engine = Engine(load(tmp_path, {"products": [{"id": "p", "fields": [fld("n")]}], "price_lists": [
            make("a", 1, applies_to={"when": {"eq": ["$input.n", 1]}})]}))
        result = engine.evaluate({"product": "p", "values": {}})["price"]
        assert result["unknown"][0]["code"] == "PRICE_LIST_UNDETERMINED"


# ═══ workflow ══════════════════════════════════════════════════════════════════

ROLES = [{"id": "requester", "grants": {"permissions": ["perm:request"]}},
         {"id": "reviewer", "grants": {"permissions": ["perm:review"], "roles": ["core-admin"]}},
         {"id": "boss", "grants": {"roles": ["core-boss"]}}]
APPROVAL_TYPES = [
    {"id": "ap-plain", "decision": "internal_decision", "roles": ["boss"]},
    {"id": "ap-evidence", "decision": "internal_decision", "roles": ["boss"], "evidence": "required"},
    {"id": "ap-external", "decision": "external_evidence", "roles": ["boss"]},
    {"id": "ap-ack", "decision": "acknowledgement", "roles": ["boss"]},
    {"id": "ap-self", "decision": "internal_decision", "roles": ["boss"], "self_approval": True},
]
CALENDARS = [{"id": "std", "working_days": ["mon", "tue", "wed", "thu", "fri"], "holidays": ["2031-01-01"]}]


def workflow_catalog(tmp_path):
    workflow = {
        "id": "flow", "initial": "draft",
        "states": [
            {"id": "draft", "label": "Draft", "lifecycle_state": "none"},
            {"id": "review", "expires": {"after": {"amount": 2, "unit": "days"}, "to": "stale"}},
            {"id": "stale", "expires": {"after": {"amount": 1, "unit": "days"}, "to": "dead"}},
            {"id": "dead", "final": True},
            {"id": "approved", "lifecycle_state": "approved"},
            {"id": "ordered", "final": True, "lifecycle_state": "active"},
            {"id": "slow", "expires": {"after": {"amount": 3, "unit": "business_days", "calendar": "std"}, "to": "draft"}},
        ],
        "transitions": [
            {"id": "submit", "label": "Submit", "from": ["draft"], "to": "review", "roles": ["requester"],
             "requires": {"evaluation": "complete"}},
            {"id": "approve", "from": ["review"], "to": "approved", "roles": ["reviewer"],
             "requires": {"approvals": "resolved", "evaluation": "orderable"}, "recheck": True},
            {"id": "order", "from": ["approved"], "to": "ordered", "roles": ["reviewer"],
             "requires": {"evaluation": "orderable", "evidence": ["po"], "events": ["delivered"],
                          "when": {"ge": ["$input.cpu", 2]}},
             "record_events": ["order_confirmed"], "lock": ["cpu", "tier"], "confirm": "Really order?",
             "actions": [{"type": "emit_event", "name": "ordered"}, {"type": "notify", "message": "done"}]},
            {"id": "reopen", "from": ["ordered", "approved"], "to": "draft"},
        ],
        "deadlines": [
            {"id": "delivery", "label": "Delivery", "starts_on": "order_confirmed", "requires": {"ge": ["$input.cpu", 1]},
             "duration": {"amount": 3, "unit": "business_days", "calendar": "std"},
             "pause_when": {"eq": ["$context.hold", True]}, "restart_on": ["reopened"]},
            {"id": "plain", "starts_on": "order_confirmed", "duration": {"amount": 2, "unit": "days"}},
        ],
    }
    products = [{"id": "p", "workflow": "flow", "fields": [fld("cpu", required=True), fld("tier", "string")]}, {"id": "no-flow"}]
    sections = {"units": UNITS, "roles": ROLES, "approval_types": APPROVAL_TYPES, "calendars": CALENDARS,
                "events": [{"id": "delivered"}, {"id": "order_confirmed"}, {"id": "reopened"}],
                "workflows": [workflow], "products": products,
                "exports": [{"id": "x", "format": "json", "document": {"a": 1}}],
                "rules": [{"id": "limit", "assert": {"le": ["$input.cpu", 8]}, "on_fail": {"outcome": "requires_approval",
                                                                                          "approval": "ap-plain"}}]}
    return Engine(load(tmp_path, sections))


@pytest.fixture()
def flow(tmp_path):
    engine = workflow_catalog(tmp_path)
    return engine, engine.catalog, engine.catalog.get("workflows", "flow")


def evaluation(engine, **values):
    return engine.evaluate({"product": "p", "values": values})


def verdict(offered, transition_id):
    (found,) = [t for t in offered if t["id"] == transition_id]
    return found


def reasons(offered, transition_id):
    return [r["code"] for r in verdict(offered, transition_id)["reasons"]]


class TestWorkflowBasics:
    def test_workflow_for_product(self, flow):
        _engine, catalog, workflow = flow
        assert wf.workflow_for(catalog, "p") is workflow
        assert wf.workflow_for(catalog, "no-flow") is None and wf.workflow_for(catalog, "ghost") is None

    def test_state_lookup(self, flow):
        _e, _c, workflow = flow
        assert wf.state_of(workflow, "draft")["label"] == "Draft" and wf.state_of(workflow, "nope") is None

    def test_holds_role_by_permission_or_core_role(self, flow):
        _e, catalog, _w = flow
        allows = lambda permission: permission == "perm:request"   # noqa: E731
        assert wf.holds_role(catalog, "requester", allows, []) is True
        assert wf.holds_role(catalog, "reviewer", allows, []) is False
        assert wf.holds_role(catalog, "reviewer", allows, ["core-admin"]) is True
        assert wf.holds_role(catalog, "boss", allows, ["core-boss", "x"]) is True
        assert wf.holds_role(catalog, "ghost", allows, ["core-admin"]) is False
        assert wf.holds_role(catalog, "boss", lambda p: True, None) is False      # boss grants only core roles
        assert wf.roles_of(catalog, allows, ["core-boss"]) == ["boss", "requester"]


class TestCurrentState:
    def test_without_expiry_the_state_stays(self, flow):
        _e, catalog, workflow = flow
        assert wf.current_state(catalog, workflow, {"state": "draft", "entered_at": "2031-01-01"}, "2031-09-09") == {
            "state": "draft", "entered_at": "2031-01-01", "expires_at": None, "expired_from": []}
        assert wf.current_state(catalog, workflow, {}, None)["state"] == "draft"       # initial state by default

    def test_before_expiry_reports_the_due_date(self, flow):
        _e, catalog, workflow = flow
        now = wf.current_state(catalog, workflow, {"state": "review", "entered_at": "2031-03-01"}, "2031-03-02")
        assert (now["state"], now["expires_at"], now["expired_from"]) == ("review", "2031-03-03", [])

    def test_expiry_is_exclusive_at_the_due_instant(self, flow):
        _e, catalog, workflow = flow
        inst = {"state": "review", "entered_at": "2031-03-01"}
        assert wf.current_state(catalog, workflow, inst, "2031-03-02T23:59:59")["state"] == "review"
        expired = wf.current_state(catalog, workflow, inst, "2031-03-03")
        assert (expired["state"], expired["expired_from"], expired["entered_at"]) == ("stale", ["review"], "2031-03-03")

    def test_expiry_chain_uses_the_due_dates_not_now(self, flow):
        _e, catalog, workflow = flow
        inst = {"state": "review", "entered_at": "2031-03-01"}
        two = wf.current_state(catalog, workflow, inst, "2031-03-04")
        assert (two["state"], two["expired_from"], two["entered_at"]) == ("dead", ["review", "stale"], "2031-03-04")
        later = wf.current_state(catalog, workflow, inst, "2035-01-01")
        assert later["state"] == "dead" and later["expired_from"] == ["review", "stale"]    # a final state does not expire

    def test_business_day_expiry_skips_weekends_and_holidays(self, flow):
        _e, catalog, workflow = flow
        inst = {"state": "slow", "entered_at": "2031-01-02"}       # Thursday; Fri, Mon, Tue -> due Tuesday 2031-01-07
        due = wf.current_state(catalog, workflow, inst, "2031-01-02")["expires_at"]
        assert due == "2031-01-07"

    def test_cyclic_expiries_terminate(self, tmp_path):
        workflow = {"id": "loop", "initial": "a", "states": [
            {"id": "a", "expires": {"after": {"amount": 1, "unit": "days"}, "to": "b"}},
            {"id": "b", "expires": {"after": {"amount": 1, "unit": "days"}, "to": "a"}}]}
        catalog = load(tmp_path, {"workflows": [workflow]})
        state = wf.current_state(catalog, catalog.get("workflows", "loop"), {"state": "a", "entered_at": "2031-01-01"},
                                 "2099-01-01")
        assert len(state["expired_from"]) <= 3

    def test_missing_entry_time_or_now_means_no_expiry(self, flow):
        _e, catalog, workflow = flow
        assert wf.current_state(catalog, workflow, {"state": "review"}, "2031-03-03")["state"] == "review"
        assert wf.current_state(catalog, workflow, {"state": "review", "entered_at": "2031-03-01"}, None)["state"] == "review"


class TestTransitions:
    def offered(self, flow, state="draft", roles=(), evaluation_result=None, instance=None, context=None, claimed=None):
        _e, catalog, workflow = flow
        return wf.transitions(catalog, workflow, state=state, actor_roles=roles, evaluation=evaluation_result,
                              instance=instance or {}, context=context or {}, claimed=claimed)

    def test_only_transitions_leaving_the_state_are_listed(self, flow):
        offered = self.offered(flow, "draft")
        assert [t["id"] for t in offered] == ["submit"]
        assert [t["id"] for t in self.offered(flow, "approved")] == ["order", "reopen"]
        assert self.offered(flow, "dead") == []

    def test_offered_entry_carries_label_target_and_flags(self, flow):
        engine = flow[0]
        found = verdict(self.offered(flow, "approved", ["reviewer"], evaluation(engine, cpu=2)), "order")
        assert (found["to"], found["confirm"], found["recheck"]) == ("ordered", "Really order?", False)
        assert verdict(self.offered(flow, "draft"), "submit")["label"] == "Submit"
        assert verdict(self.offered(flow, "review"), "approve")["recheck"] is True

    def test_role_required(self, flow):
        engine = flow[0]
        complete = evaluation(engine, cpu=2)
        assert reasons(self.offered(flow, "draft", [], complete), "submit") == ["ROLE_REQUIRED"]
        assert reasons(self.offered(flow, "draft", ["requester"], complete), "submit") == []
        assert verdict(self.offered(flow, "draft", ["requester"], complete), "submit")["allowed"] is True
        assert reasons(self.offered(flow, "draft", ["reviewer"], complete), "submit") == ["ROLE_REQUIRED"]

    def test_transition_without_roles_is_open_to_everyone(self, flow):
        assert verdict(self.offered(flow, "ordered"), "reopen")["allowed"] is True

    def test_evaluation_requirements(self, flow):
        engine = flow[0]
        assert reasons(self.offered(flow, "draft", ["requester"], None), "submit") == ["EVALUATION_REQUIRED"]
        incomplete = evaluation(engine)                                        # cpu missing
        assert reasons(self.offered(flow, "draft", ["requester"], incomplete), "submit") == ["EVALUATION_INCOMPLETE"]
        assert reasons(self.offered(flow, "draft", ["requester"], evaluation(engine, cpu=2)), "submit") == []

    def test_orderable_level_lists_the_blockers(self, flow):
        engine = flow[0]
        result = evaluation(engine, cpu=20)         # above the limit: a pending approval blocks
        found = verdict(self.offered(flow, "review", ["reviewer"], result), "approve")
        codes = [r["code"] for r in found["reasons"]]
        assert "NOT_ORDERABLE" in codes and "APPROVAL_PENDING" in codes
        assert [r for r in found["reasons"] if r["code"] == "NOT_ORDERABLE"][0]["blockers"] == result["blockers"]

    def test_technical_error_in_the_evaluation_blocks(self, flow):
        errored = {**evaluation(flow[0], cpu=2), "errors": [{"code": "X", "message": "m", "source": "s", "path": ""}]}
        assert reasons(self.offered(flow, "draft", ["requester"], errored), "submit") == ["EVALUATION_ERROR"]

    def test_stale_revision_and_catalog(self, flow):
        result = evaluation(flow[0], cpu=2)
        ok = {"revision": result["revision"], "catalog_hash": result["catalog"]["hash"]}
        assert reasons(self.offered(flow, "draft", ["requester"], result, claimed=ok), "submit") == []
        assert reasons(self.offered(flow, "draft", ["requester"], result, claimed={"revision": "old"}), "submit") == ["STALE_REVISION"]
        assert reasons(self.offered(flow, "draft", ["requester"], result, claimed={"catalog_hash": "old"}), "submit") == ["STALE_CATALOG"]
        both = self.offered(flow, "draft", ["requester"], result, claimed={"revision": "a", "catalog_hash": "b"})
        assert reasons(both, "submit") == ["STALE_REVISION", "STALE_CATALOG"]

    def test_approvals_must_be_resolved(self, flow):
        engine = flow[0]
        pending = evaluation(engine, cpu=20)
        assert "APPROVAL_PENDING" in reasons(self.offered(flow, "review", ["reviewer"], pending), "approve")
        need = pending["approvals"][0]
        grant = {"type": need["type"], "subject": need["subject"], "fingerprint": need["fingerprint"], "decision": "granted"}
        granted = engine.evaluate({"product": "p", "values": {"cpu": 20}, "context": {"approvals": [grant]}})
        assert reasons(self.offered(flow, "review", ["reviewer"], granted), "approve") == []

    def test_evidence_and_events(self, flow):
        engine = flow[0]
        result = evaluation(engine, cpu=2)
        bare = reasons(self.offered(flow, "approved", ["reviewer"], result), "order")
        assert bare == ["EVIDENCE_REQUIRED", "EVENT_REQUIRED"]
        unconfirmed = {"events": {"delivered": {"at": "2031-01-01", "confirmed": False}}, "evidence": {"po": ""}}
        assert reasons(self.offered(flow, "approved", ["reviewer"], result, instance=unconfirmed), "order") == [
            "EVIDENCE_REQUIRED", "EVENT_REQUIRED"]
        good = {"events": {"delivered": {"at": "2031-01-01", "confirmed": True}}, "evidence": {"po": "PO-1"}}
        assert reasons(self.offered(flow, "approved", ["reviewer"], result, instance=good), "order") == []

    def test_precondition_expression(self, flow):
        engine = flow[0]
        good = {"events": {"delivered": "2031-01-01"}, "evidence": {"po": "PO-1"}}
        small = evaluation(engine, cpu=1)
        assert "CONDITION_NOT_MET" in reasons(self.offered(flow, "approved", ["reviewer"], small, instance=good), "order")
        assert "CONDITION_UNDETERMINED" in reasons(self.offered(flow, "approved", ["reviewer"], evaluation(engine), instance=good), "order")

    def test_precondition_that_raises_reports_the_error_code(self, tmp_path):
        workflow = {"id": "w", "initial": "a", "states": [{"id": "a"}, {"id": "b"}],
                    "transitions": [{"id": "go", "from": ["a"], "to": "b", "requires": {"when": {"div": [1, 0]}}}]}
        catalog = load(tmp_path, {"workflows": [workflow]})
        offered = wf.transitions(catalog, catalog.get("workflows", "w"), state="a", actor_roles=[], evaluation=None,
                                 instance={}, context={})
        assert reasons(offered, "go") == ["DIVISION_BY_ZERO"] and verdict(offered, "go")["allowed"] is False


class TestApplyTransition:
    def test_new_state_events_locks_and_actions(self, flow):
        _e, _c, workflow = flow
        instance = {"state": "approved", "events": {"delivered": {"at": "2031-01-01", "confirmed": True}}, "locked": ["old"]}
        applied = wf.apply_transition(workflow, "order", instance, "2031-02-01T10:00:00")
        assert applied["state"] == "ordered" and applied["entered_at"] == "2031-02-01T10:00:00"
        assert applied["events"]["order_confirmed"] == {"at": "2031-02-01T10:00:00", "confirmed": True}
        assert applied["events"]["delivered"]["confirmed"] is True
        assert applied["locked"] == ["cpu", "old", "tier"] and applied["lifecycle_state"] == "active"
        assert [a["type"] for a in applied["actions"]] == ["emit_event", "notify"]

    def test_instance_is_not_modified_and_actions_are_copies(self, flow):
        _e, _c, workflow = flow
        instance = {"state": "approved", "events": {}, "locked": []}
        applied = wf.apply_transition(workflow, "order", instance, "2031-02-01")
        assert instance == {"state": "approved", "events": {}, "locked": []}
        applied["actions"][0]["type"] = "mutated"
        assert workflow["transitions"][2]["actions"][0]["type"] == "emit_event"

    def test_transition_without_lock_events_or_lifecycle(self, flow):
        _e, _c, workflow = flow
        applied = wf.apply_transition(workflow, "reopen", {"state": "ordered", "locked": ["cpu"]}, "2031-02-01")
        assert (applied["state"], applied["locked"], applied["actions"], applied["events"]) == ("draft", ["cpu"], [], {})
        assert applied["lifecycle_state"] == "none"


class TestLockedChanges:
    def test_changed_locked_fields_are_listed(self):
        before, after = {"cpu": 2, "tier": "a", "free": 1}, {"cpu": 4, "tier": "a", "free": 2}
        assert wf.locked_changes(["cpu", "tier"], before, after) == ["cpu"]
        assert wf.locked_changes([], before, after) == [] and wf.locked_changes(None, before, after) == []

    def test_added_and_removed_locked_fields(self):
        assert wf.locked_changes(["a", "b"], {"a": 1}, {"b": 2}) == ["a", "b"]
        assert wf.locked_changes(["a"], {}, {}) == []

    def test_numerically_equal_values_do_not_count_as_changes(self):
        assert wf.locked_changes(["a"], {"a": D("2.0")}, {"a": 2}) == []

    def test_lock_on_a_list_element_field(self):
        before, after = {"disks": [{"size": 1}]}, {"disks": [{"size": 2}]}
        assert wf.locked_changes(["disks[0].size"], before, after) == ["disks[0].size"]

    def test_lock_on_a_nested_field_ignores_its_siblings(self):
        before, after = {"limits": {"cpu": 1, "ram": 1}}, {"limits": {"cpu": 1, "ram": 2}}
        assert wf.locked_changes(["limits.cpu"], before, after) == []


class TestDeadlines:
    def instance(self, **events):
        return {"events": events}

    def run(self, flow, instance, now="2031-03-03", values=None, context=None):
        engine, catalog, workflow = flow
        result = evaluation(engine, **(values if values is not None else {"cpu": 2}))
        found = wf.deadlines(catalog, workflow, instance, result, {"hold": False, **(context or {})}, now)
        return {d["id"]: d for d in found}

    def test_a_deadline_does_not_start_without_its_event(self, flow):
        result = self.run(flow, {})
        assert (result["delivery"]["status"], result["plain"]["status"]) == ("not_started", "not_started")
        assert "has not happened" in result["plain"]["reason"] and "due_at" not in result["plain"]

    def test_an_unconfirmed_event_does_not_start_it_either(self, flow):
        result = self.run(flow, self.instance(order_confirmed={"at": "2031-03-01", "confirmed": False}))
        assert result["plain"]["status"] == "not_started" and "not confirmed" in result["plain"]["reason"]

    def test_running_deadline_with_business_day_duration(self, flow):
        confirmed = self.instance(order_confirmed={"at": "2031-03-03", "confirmed": True})       # a Monday
        result = self.run(flow, confirmed, now="2031-03-04")
        assert (result["delivery"]["status"], result["delivery"]["due_at"], result["delivery"]["started_at"]) == (
            "running", "2031-03-06", "2031-03-03")
        assert result["plain"]["due_at"] == "2031-03-05"

    def test_overdue_only_strictly_after_the_due_date(self, flow):
        confirmed = self.instance(order_confirmed="2031-03-03")
        assert self.run(flow, confirmed, now="2031-03-05")["plain"]["status"] == "running"        # exactly due
        assert self.run(flow, confirmed, now="2031-03-05T00:00:01")["plain"]["status"] == "overdue"
        assert self.run(flow, confirmed, now=None)["plain"]["status"] == "running"

    def test_pause_condition(self, flow):
        confirmed = self.instance(order_confirmed="2031-03-03")
        paused = self.run(flow, confirmed, now="2031-12-01", context={"hold": True})
        assert paused["delivery"]["status"] == "paused" and paused["delivery"]["due_at"] == "2031-03-06"
        assert self.run(flow, confirmed, now="2031-12-01", context={"hold": False})["delivery"]["status"] == "overdue"

    def test_restart_event_moves_the_start_but_only_forward(self, flow):
        later = self.run(flow, self.instance(order_confirmed="2031-03-03", reopened="2031-03-10"), now="2031-03-11")
        assert later["delivery"]["started_at"] == "2031-03-10" and later["delivery"]["restarted_by"] == "reopened"
        assert later["delivery"]["status"] == "running"
        earlier = self.run(flow, self.instance(order_confirmed="2031-03-03", reopened="2031-03-01"), now="2031-03-04")
        assert earlier["delivery"]["started_at"] == "2031-03-03" and "restarted_by" not in earlier["delivery"]
        unconfirmed = self.run(flow, self.instance(order_confirmed="2031-03-03",
                                                   reopened={"at": "2031-03-10", "confirmed": False}), now="2031-03-11")
        assert unconfirmed["delivery"]["started_at"] == "2031-03-03"

    def test_unmet_prerequisite_keeps_the_deadline_from_starting(self, flow):
        confirmed = self.instance(order_confirmed="2031-03-03")
        result = self.run(flow, confirmed, values={"cpu": 0})
        assert result["delivery"]["status"] == "not_started" and "prerequisites" in result["delivery"]["reason"]
        assert result["plain"]["status"] == "running"
        undecided = self.run(flow, confirmed, values={})
        assert undecided["delivery"]["status"] == "not_started"

    def test_labels_default_to_the_id(self, flow):
        result = self.run(flow, {})
        assert (result["delivery"]["label"], result["plain"]["label"]) == ("Delivery", "plain")


class TestCheckGrant:
    def grant(self, flow, type_id, **kw):
        _e, catalog, _w = flow
        args = {"actor_id": "alice", "actor_roles": ["boss"], "requester_id": "bob", "evidence": None}
        args.update(kw)
        return [r["code"] for r in wf.check_grant(catalog, type_id, **args)]

    def test_plain_grant(self, flow):
        assert self.grant(flow, "ap-plain") == []

    def test_role_required(self, flow):
        assert self.grant(flow, "ap-plain", actor_roles=["requester"]) == ["ROLE_REQUIRED"]
        assert self.grant(flow, "ap-plain", actor_roles=[]) == ["ROLE_REQUIRED"]

    @pytest.mark.parametrize("type_id", ["ap-evidence", "ap-external"])
    def test_evidence_is_required_for_documented_decisions(self, flow, type_id):
        assert self.grant(flow, type_id) == ["EVIDENCE_REQUIRED"]
        assert self.grant(flow, type_id, evidence="   ") == ["EVIDENCE_REQUIRED"]
        assert self.grant(flow, type_id, evidence="TICKET-1") == []
        assert self.grant(flow, type_id, decision="rejected") == []

    def test_self_approval_is_refused_unless_allowed(self, flow):
        assert self.grant(flow, "ap-plain", requester_id="alice") == ["SELF_APPROVAL"]
        assert self.grant(flow, "ap-self", requester_id="alice") == []
        assert self.grant(flow, "ap-ack", requester_id="alice") == []
        assert self.grant(flow, "ap-plain", requester_id=None) == []

    def test_all_reasons_are_reported_together(self, flow):
        assert self.grant(flow, "ap-evidence", actor_roles=[], requester_id="alice") == [
            "ROLE_REQUIRED", "EVIDENCE_REQUIRED", "SELF_APPROVAL"]

    def test_unknown_approval_type(self, flow):
        assert self.grant(flow, "ghost") == ["UNKNOWN_APPROVAL_TYPE"]


# ═══ export ════════════════════════════════════════════════════════════════════

DISK = {"type": "object", "fields": [fld("name", "string"), fld("size", "quantity", unit="GiB"), fld("tier", "string"),
                                     fld("note", "string", classification="confidential")]}
EXPORT_FIELDS = [
    fld("host", "string"), fld("owner", "string", classification="internal"), fld("secret", "string", classification="confidential"),
    fld("score", "decimal"), fld("flag", "boolean"), fld("tags", "list", items=fld("tag", "string")),
    fld("disks", "list", items=DISK),
    fld("contact", "object", fields=[fld("mail", "string"), fld("pin", "string", classification="confidential")]),
]
EXPORT_VALUES = {
    "host": "alpha", "owner": "olive", "secret": "s3cret-value", "score": "2.345", "flag": True, "tags": ["x", "y"],
    "disks": [{"name": "d-b", "size": "100 GiB", "tier": "fast", "note": "n1"},
              {"name": "d-a", "size": "2048 MiB", "tier": "slow", "note": "n2"},
              {"name": "d-c", "size": "50 GiB", "tier": "fast", "note": "n3"}],
    "contact": {"mail": "a@example.test", "pin": "1234"},
}


def export_engine(tmp_path, exports, fields=None, **sections):
    sections = {"units": UNITS, "products": [{"id": "p", "fields": fields or EXPORT_FIELDS}], "exports": exports, **sections}
    return Engine(load(tmp_path, sections))


def render(engine, export_id, values=None, **kwargs):
    return engine.export(export_id, {"product": "p", "values": EXPORT_VALUES if values is None else values}, **kwargs)


def csv_rows(rendered):
    return list(csv.reader(io.StringIO(rendered["content"])))


def column(name, value, **extra):
    return {"name": name, "value": value, **extra}


class TestCsvExport:
    def test_header_rows_and_envelope(self, tmp_path):
        engine = export_engine(tmp_path, [{"id": "e", "format": "csv", "columns": [column("Host", "$input.host"),
                                                                                    column("Score", "$input.score")]}])
        rendered = render(engine, "e")
        assert csv_rows(rendered) == [["Host", "Score"], ["alpha", "2.345"]]
        assert (rendered["export"], rendered["format"], rendered["content_type"], rendered["filename"], rendered["errors"]) == (
            "e", "csv", "text/csv", "e.csv", [])

    def test_rows_over_a_list_with_filter_and_binding(self, tmp_path):
        profile = {"id": "e", "format": "csv", "rows": {"over": "$input.disks", "as": "d", "where": {"eq": ["$d.tier", "fast"]}},
                   "columns": [column("Name", "$d.name"), column("Index", "$row_index")]}
        assert csv_rows(render(export_engine(tmp_path, [profile]), "e")) == [["Name", "Index"], ["d-b", "0"], ["d-c", "2"]]

    def test_sort_ascending_descending_and_multi_key_stability(self, tmp_path):
        profile = {"id": "e", "format": "csv", "rows": {"over": "$input.disks", "as": "d"},
                   "sort_by": [{"value": "$d.tier"}, {"value": "$d.name", "desc": True}],
                   "columns": [column("Name", "$d.name"), column("Tier", "$d.tier")]}
        rows = csv_rows(render(export_engine(tmp_path, [profile]), "e"))[1:]
        assert [r[0] for r in rows] == ["d-c", "d-b", "d-a"]                      # fast (d-c, d-b by name desc), then slow

    def test_sort_by_quantity_converts_units(self, tmp_path):
        profile = {"id": "e", "format": "csv", "rows": {"over": "$input.disks", "as": "d"}, "sort_by": [{"value": "$d.size"}],
                   "columns": [column("Name", "$d.name")]}
        assert [r[0] for r in csv_rows(render(export_engine(tmp_path, [profile]), "e"))[1:]] == ["d-a", "d-c", "d-b"]

    def test_unavailable_values_sort_last_and_render_empty(self, tmp_path):
        profile = {"id": "e", "format": "csv", "rows": {"over": "$input.disks", "as": "d"}, "sort_by": [{"value": "$d.size"}],
                   "columns": [column("Name", "$d.name"), column("Size", "$d.size")]}
        values = {"disks": [{"name": "nosize"}, {"name": "big", "size": "9 GiB"}, {"name": "small", "size": "1 GiB"}]}
        rows = csv_rows(render(export_engine(tmp_path, [profile]), "e", values))
        assert [r[0] for r in rows[1:]] == ["small", "big", "nosize"] and rows[3][1] == ""

    def test_value_formats(self, tmp_path):
        columns = [column("Fixed", "$input.score", format={"digits": 2}),
                   column("Truncated", "$input.score", format={"digits": 1, "mode": "down"}),
                   column("Whole", "$input.score", format={"digits": 0}),
                   column("Gib", {"first": "$input.disks"}, format={}),
                   column("Mem", {"map": {"over": "$input.disks", "as": "d", "value": "$d.size", "where": {"eq": ["$d.name", "d-a"]}}},
                          format={"unit": "GiB"})]
        rendered = render(export_engine(tmp_path, [{"id": "e", "format": "csv", "columns": columns[:3]}]), "e")
        assert csv_rows(rendered)[1] == ["2.35", "2.3", "2"]

    def test_unit_and_digits_on_a_quantity(self, tmp_path):
        profile = {"id": "e", "format": "csv", "rows": {"over": "$input.disks", "as": "d"},
                   "columns": [column("Name", "$d.name"), column("GiB", "$d.size", format={"unit": "GiB", "digits": 3})]}
        rows = csv_rows(render(export_engine(tmp_path, [profile]), "e"))
        assert rows[1:] == [["d-b", "100.000"], ["d-a", "2.000"], ["d-c", "50.000"]]

    def test_booleans_lists_mappings_and_gaps(self, tmp_path):
        columns = [column("Flag", "$input.flag"), column("Tags", "$input.tags"), column("Contact", "$input.contact.mail"),
                   column("Absent", "$input.nothing_here"), column("Obj", {"object": {"b": 2, "a": 1}})]
        rows = csv_rows(render(export_engine(tmp_path, [{"id": "e", "format": "csv", "columns": columns}]), "e"))
        assert rows[1] == ["true", "x; y", "a@example.test", "", '{"a": 1, "b": 2}']

    def test_custom_delimiter_and_quoting(self, tmp_path):
        profile = {"id": "e", "format": "csv", "delimiter": ";", "columns": [column("A", {"concat": ["a;b", " \"q\""]}),
                                                                           column("B", "$input.host")]}
        content = render(export_engine(tmp_path, [profile]), "e")["content"]
        assert content.splitlines()[0] == "A;B"
        assert list(csv.reader(io.StringIO(content), delimiter=";"))[1] == ['a;b "q"', "alpha"]

    @pytest.mark.parametrize("payload", ["=1+1", "+cmd", "-2+3", "@SUM(A1)", "\t=1"])
    def test_formula_like_text_is_neutralised(self, tmp_path, payload):
        engine = export_engine(tmp_path, [{"id": "e", "format": "csv", "columns": [column("A", "$input.host")]}])
        cell = csv_rows(render(engine, "e", {"host": payload}))[1][0]
        assert cell == "'" + payload

    def test_embedded_carriage_return_cannot_start_a_formula_row(self, tmp_path):
        engine = export_engine(tmp_path, [{"id": "e", "format": "csv", "columns": [column("A", "$input.host")]}])
        content = render(engine, "e", {"host": "ok\r=cmd()"})["content"]
        assert not any(row.startswith(("=", "+", "-", "@")) for row in content.splitlines())

    def test_formula_neutralisation_reaches_into_lists(self, tmp_path):
        engine = export_engine(tmp_path, [{"id": "e", "format": "csv", "columns": [column("A", "$input.tags")]}])
        cell = csv_rows(render(engine, "e", {"tags": ["ok", "=evil()"]}))[1][0]
        assert cell == "ok; '=evil()" and not cell.startswith("=")

    def test_harmless_text_is_not_altered(self, tmp_path):
        engine = export_engine(tmp_path, [{"id": "e", "format": "csv", "columns": [column("A", "$input.host")]}])
        for text in ("plain", "a=b", "1+1", "x-y", " =leading space is not a formula start for the check"):
            assert csv_rows(render(engine, "e", {"host": text}))[1][0] == text

    def test_negative_formatted_numbers_stay_numbers(self, tmp_path):
        engine = export_engine(tmp_path, [{"id": "e", "format": "csv",
                                           "columns": [column("N", "$input.score", format={"digits": 2})]}])
        assert csv_rows(render(engine, "e", {"score": "-5"}))[1][0] == "-5.00"

    def test_negative_plain_numbers_are_untouched(self, tmp_path):
        engine = export_engine(tmp_path, [{"id": "e", "format": "csv", "columns": [column("N", "$input.score")]}])
        assert csv_rows(render(engine, "e", {"score": "-5"}))[1][0] == "-5"


class TestStructuredExport:
    def test_json_rows_from_columns(self, tmp_path):
        profile = {"id": "e", "format": "json", "rows": {"over": "$input.disks", "as": "d"},
                   "columns": [column("name", "$d.name"), column("gib", "$d.size", format={"unit": "GiB"})]}
        data = json.loads(render(export_engine(tmp_path, [profile]), "e")["content"])
        assert data == [{"name": "d-b", "gib": 100}, {"name": "d-a", "gib": 2}, {"name": "d-c", "gib": 50}]

    def test_json_document_template(self, tmp_path):
        profile = {"id": "e", "format": "json", "document": {
            "host": "$input.host", "sizes": {"total": {"sum": {"over": "$input.disks", "as": "d", "value": "$d.size"}}},
            "list": ["$input.owner", {"add": [1, 2]}], "literal": 7, "state": {"object": {"flag": "$input.flag"}},
            "catalog": "$catalog.id", "when": {"is_set": "$input.nothing_here"}}}
        data = json.loads(render(export_engine(tmp_path, [profile]), "e")["content"])
        assert data == {"host": "alpha", "sizes": {"total": {"value": 152, "unit": "GiB"}}, "list": ["olive", 3], "literal": 7,
                        "state": {"flag": True}, "catalog": "test", "when": False}

    def test_document_can_read_the_evaluation_result(self, tmp_path):
        profile = {"id": "e", "format": "json", "document": {"ok": "$result.orderable", "complete": "$result.completeness",
                                                              "product": "$result.product", "checks": {"len": "$result.checks"}}}
        data = json.loads(render(export_engine(tmp_path, [profile]), "e")["content"])
        assert data == {"ok": True, "complete": "complete", "product": "p", "checks": 1}

    def test_yaml_output_round_trips(self, tmp_path):
        profile = {"id": "e", "format": "yaml", "document": {"host": "$input.host", "n": {"mul": [2, "$input.score"]}}}
        rendered = render(export_engine(tmp_path, [profile]), "e")
        assert yaml.safe_load(rendered["content"]) == {"host": "alpha", "n": "4.69"}      # exact decimals travel as text
        assert (rendered["content_type"], rendered["filename"]) == ("application/yaml", "e.yaml")

    def test_grouping(self, tmp_path):
        profile = {"id": "e", "format": "json", "rows": {"over": "$input.disks", "as": "d"}, "group_by": "$d.tier",
                   "columns": [column("name", "$d.name")]}
        data = json.loads(render(export_engine(tmp_path, [profile]), "e")["content"])
        assert data == [{"group": "fast", "rows": [{"name": "d-b"}, {"name": "d-c"}]}, {"group": "slow", "rows": [{"name": "d-a"}]}]

    def test_grouping_with_a_missing_key_forms_one_group(self, tmp_path):
        profile = {"id": "e", "format": "json", "rows": {"over": "$input.disks", "as": "d"}, "group_by": "$d.tier",
                   "columns": [column("name", "$d.name")]}
        values = {"disks": [{"name": "a"}, {"name": "b", "tier": "x"}, {"name": "c"}]}
        data = json.loads(render(export_engine(tmp_path, [profile]), "e", values)["content"])
        assert data == [{"group": None, "rows": [{"name": "a"}, {"name": "c"}]}, {"group": "x", "rows": [{"name": "b"}]}]

    def test_document_with_rows_keeps_them_next_to_it(self, tmp_path):
        profile = {"id": "e", "format": "json", "rows": {"over": "$input.disks", "as": "d"},
                   "columns": [column("name", "$d.name")], "document": {"host": "$input.host"}}
        data = json.loads(render(export_engine(tmp_path, [profile]), "e")["content"])
        assert data["host"] == "alpha" and [r["name"] for r in data["rows"]] == ["d-b", "d-a", "d-c"]

    def test_row_where_and_empty_result(self, tmp_path):
        profile = {"id": "e", "format": "json", "rows": {"over": "$input.disks", "as": "d", "where": False},
                   "columns": [column("name", "$d.name")]}
        assert json.loads(render(export_engine(tmp_path, [profile]), "e")["content"]) == []

    def test_records_and_record_roots(self, tmp_path):
        profile = {"id": "e", "format": "csv", "rows": {"over": "$records", "as": "r"},
                   "columns": [column("name", "$r.name"), column("who", "$record.owner")]}
        engine = export_engine(tmp_path, [profile])
        rendered = render(engine, "e", record={"owner": "me"}, records=[{"name": "r1"}, {"name": "r2"}])
        assert csv_rows(rendered) == [["name", "who"], ["r1", "me"], ["r2", "me"]]


class TestExportClassification:
    PROFILE = {"id": "e", "format": "json", "document": {
        "host": "$input.host", "secret": "$input.secret", "owner": "$input.owner", "pin": "$input.contact.pin",
        "mail": "$input.contact.mail", "notes": {"map": {"over": "$input.disks", "as": "d", "value": "$d.note"}},
        "names": {"map": {"over": "$input.disks", "as": "d", "value": "$d.name"}}, "values": "$result.values"}}

    def data(self, tmp_path, profile=None, **kwargs):
        engine = export_engine(tmp_path, [profile or self.PROFILE])
        rendered = render(engine, "e", **kwargs)
        return json.loads(rendered["content"]), rendered["content"]

    def test_everything_is_exported_without_an_exclusion(self, tmp_path):
        data, _ = self.data(tmp_path)
        assert data["secret"] == "s3cret-value" and data["pin"] == "1234" and data["notes"] == ["n1", "n2", "n3"]

    def test_profile_exclusion_removes_fields_before_expressions_run(self, tmp_path):
        data, content = self.data(tmp_path, {**self.PROFILE, "exclude_classifications": ["confidential"]})
        assert data["secret"] is None and data["pin"] is None and data["notes"] == [None, None, None]
        assert (data["host"], data["owner"], data["mail"]) == ("alpha", "olive", "a@example.test")
        for hidden in ("s3cret-value", "1234", "n1", "n2", "n3"):
            assert hidden not in content

    def test_caller_exclusion_adds_to_the_profile_exclusion(self, tmp_path):
        data, content = self.data(tmp_path, {**self.PROFILE, "exclude_classifications": ["confidential"]},
                                  excluded_classifications=["internal"])
        assert data["owner"] is None and data["secret"] is None and data["host"] == "alpha" and "olive" not in content

    def test_exclusion_of_nested_object_and_list_item_fields(self, tmp_path):
        data, _ = self.data(tmp_path, {**self.PROFILE, "exclude_classifications": ["confidential"]})
        assert data["mail"] == "a@example.test" and data["pin"] is None and data["names"] == ["d-b", "d-a", "d-c"]

    def test_result_values_are_filtered_too(self, tmp_path):
        data, _ = self.data(tmp_path, {**self.PROFILE, "exclude_classifications": ["confidential"]})
        values = data["values"]
        assert "secret" not in values and "pin" not in values["contact"] and all("note" not in d for d in values["disks"])
        assert values["host"] == "alpha"

    def test_unlisted_classification_stays_readable(self, tmp_path):
        data, _ = self.data(tmp_path, {**self.PROFILE, "exclude_classifications": ["something-else"]})
        assert data["secret"] == "s3cret-value"

    def test_excluded_value_does_not_leak_through_check_messages(self, tmp_path):
        fields = [fld("secret", "integer", classification="confidential", domain={"values": [1, 2]})]
        profile = {"id": "e", "format": "json", "exclude_classifications": ["confidential"],
                   "document": {"checks": "$result.checks"}}
        engine = export_engine(tmp_path, [profile], fields=fields)
        content = engine.export("e", {"product": "p", "values": {"secret": 424242}})["content"]
        assert "424242" not in content

    def test_unknown_export_profile(self, tmp_path):
        engine = export_engine(tmp_path, [{"id": "e", "format": "json", "document": {"a": 1}}])
        with pytest.raises(EvalError) as exc:
            engine.export("ghost", {"product": "p", "values": {}})
        assert exc.value.code == "UNKNOWN_EXPORT"

    def test_expression_failure_in_a_column_is_a_technical_error(self, tmp_path):
        engine = export_engine(tmp_path, [{"id": "e", "format": "csv", "columns": [column("A", {"div": [1, 0]})]}])
        with pytest.raises(EvalError) as exc:
            render(engine, "e")
        assert exc.value.code == "DIVISION_BY_ZERO"


class TestExportCatalogChecks:
    def test_csv_needs_columns_and_other_formats_need_a_document_or_columns(self, tmp_path):
        with pytest.raises(CatalogError):
            export_engine(tmp_path / "a", [{"id": "e", "format": "csv"}])
        with pytest.raises(CatalogError):
            export_engine(tmp_path / "b", [{"id": "e", "format": "json"}])

    def test_export_expressions_are_validated(self, tmp_path):
        with pytest.raises(CatalogError) as exc:
            export_engine(tmp_path, [{"id": "e", "format": "csv", "columns": [column("A", {"nonsense": 1})]}])
        assert "UNKNOWN_OPERATOR" in {d.code for d in exc.value.diagnostics}

    def test_unknown_unit_in_a_column_format(self, tmp_path):
        with pytest.raises(CatalogError):
            export_engine(tmp_path, [{"id": "e", "format": "csv", "columns": [column("A", 1, format={"unit": "ghost"})]}])
