"""Catalog-driven price estimation.

This is a configuration and estimation function, not invoicing. Its guiding
rule: a price or quantity that is not known is reported as *unknown* — it is
never replaced by zero.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Mapping

from .diagnostics import EvalError
from .rules import RuleRunner, text_of
from .timecalc import parse_instant, window_contains
from .values import Gap, Quantity, is_gap, round_decimal, to_decimal, to_plain

ZERO = Decimal(0)


def _number(runner: RuleRunner, node: Any, loc: Mapping[str, Any]) -> Decimal | Gap:
    value = runner.eval(node, loc)
    if is_gap(value):
        return value
    if value is None:
        return Gap("empty", "", "no price is set")
    if isinstance(value, Quantity):
        raise EvalError("UNIT_MISMATCH", "a price must be a plain number")
    return to_decimal(value)


def select_price_list(runner: RuleRunner, product_id: str | None, variant_id: str | None,
                      operation_id: str | None) -> tuple[Mapping[str, Any] | None, dict | None]:
    """The one price list valid for this request, or the reason there is none."""
    catalog, services = runner.catalog, runner.services
    at = runner.context.get("pricing_date") or runner.context.get("evaluation_date")
    valid, undetermined, applicable = [], [], 0
    for price_list in catalog.section("price_lists").values():
        applies = runner.applies(price_list.get("applies_to"), product_id, variant_id, operation_id)
        if applies is False:
            continue
        applicable += 1
        if is_gap(applies):
            undetermined.append(str(price_list["id"]))
            continue
        if price_list.get("window"):
            if at is None:
                undetermined.append(str(price_list["id"]))
                continue
            inside = window_contains(services.window(str(price_list["window"])), parse_instant(at),
                                     services.events, services.calendars)
            if is_gap(inside):
                undetermined.append(str(price_list["id"]))
                continue
            if not inside:
                continue
        valid.append(price_list)
    if not applicable:
        return None, None
    if undetermined:
        return None, {"code": "PRICE_LIST_UNDETERMINED",
                      "message": f"The validity of the price list(s) {', '.join(undetermined)} cannot be decided."}
    if not valid:
        return None, {"code": "NO_VALID_PRICE_LIST", "message": "No price list is valid on the pricing date."}
    if len(valid) > 1:
        priorities = [p.get("priority") for p in valid]
        top = [p for p in valid if p.get("priority") is not None and p["priority"] == max(
            x for x in priorities if x is not None)] if any(x is not None for x in priorities) else []
        if len(top) != 1 or any(x is None for x in priorities):
            return None, {"code": "AMBIGUOUS_PRICE_LIST",
                          "message": "Several price lists are valid and no priority decides: "
                                     + ", ".join(str(p["id"]) for p in valid)}
        return top[0], None
    return valid[0], None


def _tiered(model: str, units: Decimal, tiers: Any) -> tuple[Decimal | None, list[dict]]:
    """Amount for a tiered model plus the breakdown; ``None`` when no tier covers the quantity."""
    breakdown, total, lower = [], ZERO, ZERO
    if model == "volume":
        for tier in tiers:
            limit = tier["up_to"]
            if limit is None or units <= to_decimal(limit):
                price = to_decimal(tier["unit_price"])
                total = units * price + to_decimal(tier.get("flat", 0))
                return total, [{"up_to": to_plain(limit), "units": to_plain(units), "unit_price": to_plain(price),
                                "amount": to_plain(total)}]
        return None, []
    for tier in tiers:
        limit = tier["up_to"]
        upper = units if limit is None else min(units, to_decimal(limit))
        portion = max(upper - lower, ZERO)
        if portion > 0:
            price = to_decimal(tier["unit_price"])
            amount = portion * price + to_decimal(tier.get("flat", 0))
            total += amount
            breakdown.append({"up_to": to_plain(limit), "units": to_plain(portion), "unit_price": to_plain(price),
                              "amount": to_plain(amount)})
        if limit is None or units <= to_decimal(limit):
            return total, breakdown
        lower = to_decimal(limit)
    return None, breakdown


def _line(runner: RuleRunner, entry: Mapping[str, Any], rounding: Mapping[str, Any]) -> dict | None:
    loc: dict[str, Any] = {}
    line: dict[str, Any] = {
        "id": str(entry["id"]), "label": text_of(entry.get("label"), runner.locale) or str(entry["id"]),
        "charge": entry["charge"], "period": entry.get("period"), "scope": entry.get("scope", "instance"),
        "model": entry["model"], "status": "calculated", "assumptions": [],
    }

    def unknown(gap: Gap | None, what: str) -> dict:
        line.update(status="unknown", amount=None,
                    reason=f"{what} is not available" + (f" ({', '.join(gap.paths())})" if gap is not None and gap.paths() else ""),
                    missing=sorted(gap.paths()) if gap is not None else [])
        return line

    applies = runner.condition(entry.get("when"), loc)
    if is_gap(applies):
        return unknown(applies, "Whether this position applies")
    if not applies:
        return None
    if line["scope"] == "shared" and "share_key" in entry:
        key = runner.eval(entry["share_key"], loc)
        if is_gap(key):
            return unknown(key, "The shared resource")
        line["share_key"] = to_plain(key)
        if key in (runner.context.get("shared_existing") or ()):
            line.update(status="included", amount=ZERO, quantity=None)
            line["assumptions"].append("The shared resource already exists and is not charged again.")
            return line
    units = Decimal(1)
    if "quantity" in entry:
        spec = entry["quantity"]
        line["basis"] = spec["basis"]
        value = runner.eval(spec["value"], loc)
        if is_gap(value) or value is None:
            return unknown(value if is_gap(value) else None, f"The {spec['basis']} quantity")
        if isinstance(value, Quantity):
            target = str(spec.get("unit") or value.unit)
            quantity = runner.services.units.convert(value, target).value
            line["unit"] = target
        else:
            quantity = to_decimal(value)
            line["unit"] = spec.get("unit")
        if "rounding" in spec:
            quantity = round_decimal(quantity, step=to_decimal(spec["rounding"]["step"]),
                                     mode=spec["rounding"].get("mode", "ceiling"))
        line["quantity"] = quantity
        billable = quantity
        if "minimum" in spec and billable < to_decimal(spec["minimum"]):
            billable = to_decimal(spec["minimum"])
            line["assumptions"].append(f"Minimum quantity {to_plain(billable)} applied.")
        if "included" in spec:
            included = min(billable, to_decimal(spec["included"]))
            billable -= included
            line["included_quantity"] = included
        line["billable_quantity"] = billable
        units = billable / to_decimal(spec.get("per", 1)) if to_decimal(spec.get("per", 1)) else billable
        if spec["basis"] in ("measured", "forecast"):
            line["status"] = "estimate"
            line["assumptions"].append(f"Based on the {spec['basis']} quantity.")
    model = entry["model"]
    if model == "flat":
        amount = _number(runner, entry["amount"], loc)
    elif model == "per_unit":
        price = _number(runner, entry["unit_price"], loc)
        if not is_gap(price):
            line["unit_price"] = price
        amount = price if is_gap(price) else units * price
    else:
        amount, breakdown = _tiered(model, units, entry["tiers"])
        line["tiers"] = breakdown
        if amount is None:
            line.update(status="unknown", amount=None, missing=[],
                        reason=f"No price tier covers the quantity {to_plain(units)}")
            return line
    if is_gap(amount):
        return unknown(amount, "The price")
    if "minimum_charge" in entry and amount < to_decimal(entry["minimum_charge"]) and units > 0:
        amount = to_decimal(entry["minimum_charge"])
        line["assumptions"].append("Minimum charge applied.")
    if entry["charge"] == "usage" or entry.get("estimate"):
        line["status"] = "estimate"
    if line["status"] == "calculated" and "quantity" in entry and line.get("billable_quantity") == 0 \
            and line.get("included_quantity", ZERO) > 0:
        line["status"] = "included"
    if rounding["level"] == "line":
        amount = round_decimal(amount, digits=int(rounding["digits"]), mode=rounding["mode"])
    line["amount"] = amount
    return line


def _bucket(line: Mapping[str, Any]) -> tuple[str, str]:
    return str(line["charge"]), str(line.get("period") or "")


def calculate_price(runner: RuleRunner, product_id: str | None, variant_id: str | None,
                    operation_id: str | None) -> dict:
    """Price estimate for the evaluated configuration."""
    try:
        price_list, problem = select_price_list(runner, product_id, variant_id, operation_id)
    except EvalError as exc:
        runner.error("price", exc)
        return {"completeness": "unknown", "lines": [], "adjustments": [], "totals": [],
                "unknown": [{"code": exc.code, "message": exc.message}], "assumptions": []}
    if price_list is None:
        return {"completeness": "unknown" if problem else "not_priced", "lines": [], "adjustments": [],
                "totals": [], "unknown": [problem] if problem else [], "assumptions": []}
    rounding = price_list["rounding"]
    lines: list[dict] = []
    for entry in price_list["items"]:
        try:
            line = _line(runner, entry, rounding)
        except EvalError as exc:
            runner.error(f"price:{entry['id']}", exc)
            line = {"id": str(entry["id"]), "label": str(entry["id"]), "charge": entry["charge"],
                    "period": entry.get("period"), "status": "unknown", "amount": None,
                    "reason": "The position could not be calculated.", "assumptions": []}
        if line is not None:
            lines.append(line)
    buckets: dict[tuple[str, str], dict[str, Any]] = {}
    for line in lines:
        bucket = buckets.setdefault(_bucket(line), {"subtotal": ZERO, "running": ZERO, "incomplete": False,
                                                    "estimate": False})
        if line["status"] == "unknown":
            bucket["incomplete"] = True
            continue
        bucket["subtotal"] += line["amount"]
        bucket["running"] += line["amount"]
        bucket["estimate"] = bucket["estimate"] or line["status"] == "estimate"
    adjustments: list[dict] = []
    for spec in sorted(price_list.get("adjustments") or (), key=lambda a: a["order"]):
        try:
            applies = runner.condition(spec.get("when"), {})
            if applies is False:
                continue
            for key, bucket in buckets.items():
                if spec.get("charge", "all") not in ("all", key[0]):
                    continue
                record = {"id": str(spec["id"]), "label": text_of(spec.get("label"), runner.locale) or str(spec["id"]),
                          "kind": spec["kind"], "charge": key[0], "period": key[1] or None, "base": spec["base"],
                          "order": spec["order"]}
                if spec["base"] == "items":
                    members = [l for l in lines if l["id"] in map(str, spec.get("items") or ()) and _bucket(l) == key]
                    if not members:
                        continue
                    incomplete = any(l["status"] == "unknown" for l in members)
                    base = sum((l["amount"] for l in members if l["amount"] is not None), ZERO)
                else:
                    incomplete = bucket["incomplete"]
                    base = bucket[spec["base"]]
                value = _number(runner, spec.get("percent", spec.get("amount")), {}) if not is_gap(applies) else applies
                if is_gap(value) or incomplete:
                    record.update(status="unknown", amount=None,
                                  reason="The base or the rate of this adjustment is not available.")
                    bucket["incomplete"] = True
                else:
                    amount = base * value / 100 if "percent" in spec else value
                    if spec["kind"] == "discount":
                        amount = -amount
                    if rounding["level"] == "line":
                        amount = round_decimal(amount, digits=int(rounding["digits"]), mode=rounding["mode"])
                    record.update(status="calculated", amount=amount, base_amount=base)
                    bucket["running"] += amount
                adjustments.append(record)
        except EvalError as exc:
            runner.error(f"price:adjustment:{spec['id']}", exc)
    totals = []
    for (charge, period), bucket in sorted(buckets.items()):
        amount = round_decimal(bucket["running"], digits=int(rounding["digits"]), mode=rounding["mode"])
        totals.append({"charge": charge, "period": period or None, "amount": amount,
                       "status": "incomplete" if bucket["incomplete"] else ("estimate" if bucket["estimate"] else "calculated")})
    unknown = [{"code": "UNKNOWN_POSITION", "id": l["id"], "message": l.get("reason", "")}
               for l in lines + adjustments if l["status"] == "unknown"]
    known = [l for l in lines if l["status"] != "unknown"]
    completeness = "complete" if not unknown else ("partial" if known else "unknown")
    assumptions = sorted({a for l in lines for a in l.get("assumptions") or ()})
    return to_plain({
        "price_list": str(price_list["id"]), "currency": price_list["currency"],
        "rounding": dict(rounding), "lines": lines, "adjustments": adjustments, "totals": totals,
        "completeness": completeness, "unknown": unknown, "assumptions": assumptions,
    })
