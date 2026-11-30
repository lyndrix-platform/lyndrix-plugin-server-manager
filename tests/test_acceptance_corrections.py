"""Acceptance tests for the corrections of the former catalog module.

One test per row of the acceptance table in requirement chapter B12, in the
same order. Each runs against a small synthetic catalog, so the behaviour is
shown independently of the demo catalog.
"""
from __future__ import annotations

import pytest

from support import VALID_SERVER, actor, error_codes, load, make_service

CONTEXT = {"evaluation_date": "2031-06-01"}


def product(*fields, **extra):
    return {"id": "node", "fields": list(fields), **extra}


def evaluate(catalog, values, **request):
    from app.engine import Engine

    return Engine(catalog).evaluate({"product": "node", "values": values, "context": CONTEXT, **request})


def outcome(result, check_id):
    return next(c["outcome"] for c in result["checks"] if c["id"] == check_id)


def codes(result, *outcomes):
    wanted = outcomes or ("failed", "needs_input", "unresolved", "requires_approval")
    return {c["code"] for c in result["checks"] if c["outcome"] in wanted}


# 1 ─ explicitly empty component allow-list ────────────────────────────────────

def test_explicitly_empty_allow_list_allows_nothing(tmp_path):
    """An empty list is not reinterpreted as "unrestricted"; no domain at all is."""
    catalog = load(tmp_path, {"products": [product(
        {"id": "closed", "type": "string", "domain": {"values": []}},
        {"id": "open", "type": "string"},
        {"id": "listed", "type": "string", "domain": {"values": ["a"]}},
    )]})
    result = evaluate(catalog, {"closed": "a", "open": "anything", "listed": "a"})
    assert outcome(result, "field:closed:domain") == "failed"
    assert outcome(result, "field:listed:domain") == "passed"
    assert not [c for c in result["checks"] if c["id"].startswith("field:open")]
    assert result["orderable"] is False


# 2 ─ unknown product id ───────────────────────────────────────────────────────

def test_unknown_product_is_an_explicit_error(tmp_path):
    from app.engine import Engine

    catalog = load(tmp_path, {"products": [product({"id": "size", "type": "integer"})]})
    engine = Engine(catalog)
    unknown = engine.evaluate({"product": "nope", "values": {"size": 1}, "context": CONTEXT})
    missing = engine.evaluate({"values": {"size": 1}, "context": CONTEXT})
    assert (outcome(unknown, "product"), codes(unknown)) == ("failed", {"UNKNOWN_PRODUCT"})
    assert (outcome(missing, "product"), codes(missing)) == ("needs_input", {"PRODUCT_REQUIRED"})
    assert unknown["orderable"] is False and missing["orderable"] is False


# 3 ─ duplicate product id ─────────────────────────────────────────────────────

def test_duplicate_product_id_fails_activation(tmp_path):
    from app.engine import CatalogError

    with pytest.raises(CatalogError) as rejected:
        load(tmp_path, {"products": [product(), product()]})
    assert "DUPLICATE_ID" in error_codes(rejected)
    diagnostic = next(d for d in rejected.value.diagnostics if d.code == "DUPLICATE_ID")
    assert diagnostic.file == "all.yml" and diagnostic.line and "products[1]" in diagnostic.path


# 4 ─ contradicting global OS mapping ──────────────────────────────────────────

def test_contradicting_os_mapping_is_a_catalog_error(tmp_path):
    """An OS family is one dimension value with one set of attributes; a second
    definition of the same family is rejected instead of resolved by order."""
    from app.engine import CatalogError

    with pytest.raises(CatalogError) as rejected:
        load(tmp_path, {"dimensions": [{"id": "os", "values": [
            {"id": "tux", "attrs": {"kernel": "linux"}}, {"id": "tux", "attrs": {"kernel": "other"}}]}]})
    assert "DUPLICATE_VALUE" in error_codes(rejected)


# 5 ─ API sends contradicting OS information ───────────────────────────────────

def test_contradicting_os_information_is_not_accepted(monkeypatch):
    """There is no separate caller-supplied OS type any more: an extra key is
    rejected, and the inventory columns are derived from the evaluated field."""
    svc = make_service(monkeypatch)
    alice = actor("alice", "requester")
    forged = svc.configurator_evaluate({"product": "virtual-server", "operation": "create",
                                        "values": {**VALID_SERVER, "os_family": "pane", "os_type": "linux"}}, alice)
    assert "UNDECLARED_FIELD" in codes(forged) and forged["orderable"] is False
    saved = svc.save_configuration({"product": "virtual-server", "values": {**VALID_SERVER, "os_family": "pane"}},
                                   alice)["server"]
    assert saved["os_family_id"] == "pane" and saved["config"]["os_family"] == "pane"
    from app.controller.service import ServerReadOnlyError
    with pytest.raises(ServerReadOnlyError):     # the plain route cannot make the columns disagree
        svc.update_server(saved["id"], {"os_family_id": "tux"})


# 6 ─ overlapping matrix ranges without a precedence rule ──────────────────────

SIZING = {"id": "sizing", "keys": [{"id": "cpu", "match": "range"}],
          "rows": [{"cpu": {"min": 1, "max": 8}, "ram_max": 32}, {"cpu": {"min": 8, "max": 16}, "ram_max": 64}]}


def test_overlapping_matrix_rows_are_reported(tmp_path):
    from app.engine import CatalogError

    with pytest.raises(CatalogError) as rejected:
        load(tmp_path / "a", {"tables": [SIZING]})
    assert "AMBIGUOUS_TABLE" in error_codes(rejected)
    # With a declared precedence the same rows are fine and the higher priority wins.
    rows = [{**SIZING["rows"][0], "priority": 1}, {**SIZING["rows"][1], "priority": 2}]
    catalog = load(tmp_path / "b", {
        "tables": [{**SIZING, "on_overlap": "priority", "rows": rows}],
        "products": [product({"id": "cpu", "type": "integer"}, {"id": "ram", "type": "integer"}, rules=[{
            "id": "limit", "assert": {"le": ["$input.ram", {"table_lookup": {
                "table": "sizing", "keys": {"cpu": "$input.cpu"}, "field": "ram_max"}}]}}])]})
    assert outcome(evaluate(catalog, {"cpu": 8, "ram": 64}), "limit") == "passed"
    assert outcome(evaluate(catalog, {"cpu": 7, "ram": 64}), "limit") == "failed"


# 7 ─ resource value outside every tier ────────────────────────────────────────

def test_value_outside_all_tiers_is_an_explicit_result(tmp_path):
    catalog = load(tmp_path, {
        "tables": [{"id": "tiers", "keys": [{"id": "cpu", "match": "range"}],
                    "rows": [{"cpu": {"min": 1, "max": 8}, "ram_min": 2, "ram_max": 32}]}],
        "products": [product({"id": "cpu", "type": "integer"}, {"id": "ram", "type": "integer"}, rules=[{
            "id": "tier", "use": "std.matrix",
            "with": {"table": "tiers", "keys": {"cpu": "$input.cpu"}, "value": "$input.ram",
                     "min_field": "ram_min", "max_field": "ram_max"}}])]})
    inside = evaluate(catalog, {"cpu": 4, "ram": 16})
    outside = evaluate(catalog, {"cpu": 64, "ram": 16})
    assert outcome(inside, "tier") == "passed" and inside["orderable"] is True
    assert outcome(outside, "tier") == "failed" and codes(outside) == {"NO_MATCHING_ROW"}
    assert outside["orderable"] is False


# 8 ─ unknown rule type ────────────────────────────────────────────────────────

def test_unknown_rule_type_prevents_activation(tmp_path):
    from app.engine import CatalogError

    for number, rule in enumerate(({"id": "r", "use": "storage_count_limitt"},
                                   {"id": "r", "assert": {"at_most": ["$input.n", 3]}},
                                   {"id": "r", "type": "ram_total_maximum", "ram_gb_max": 64})):
        with pytest.raises(CatalogError) as rejected:
            load(tmp_path / str(number), {"rules": [rule]})
        assert error_codes(rejected) & {"UNKNOWN_REFERENCE", "UNKNOWN_OPERATOR", "UNKNOWN_KEY", "MISSING_KEY"}


# 9 ─ rule without the required id ─────────────────────────────────────────────

def test_rule_without_id_is_a_readable_catalog_error(tmp_path):
    from app.engine import CatalogError

    with pytest.raises(CatalogError) as rejected:
        load(tmp_path, {"products": [product({"id": "n", "type": "integer"},
                                             rules=[{"assert": {"le": ["$input.n", 3]}}])]})
    diagnostic = next(d for d in rejected.value.diagnostics if d.code == "MISSING_KEY")
    assert "'id'" in diagnostic.message and "rules[0]" in diagnostic.path and diagnostic.line


# 10 ─ the same rule in profile and product context ────────────────────────────

def test_same_rule_has_identical_filter_semantics_everywhere(tmp_path):
    """Declared globally or inside a product, a rule is filtered by the one
    ``applies_to`` mechanism and gives the same result for the same input."""
    body = {"applies_to": {"when": {"in": ["$input.os", ["pane"]]}},
            "assert": {"le": [{"len": "$input.disks"}, 1]}, "code": "TOO_MANY"}
    fields = [{"id": "os", "type": "string"}, {"id": "disks", "type": "list", "items": {"type": "string"}}]
    catalog = load(tmp_path, {
        "rules": [{"id": "global-rule", "applies_to": {**body["applies_to"], "products": ["node"]},
                   **{k: v for k, v in body.items() if k != "applies_to"}}],
        "products": [product(*fields, rules=[{"id": "product-rule", **body}])]})
    for values, expected in (({"os": "pane", "disks": ["a", "b"]}, "failed"),
                             ({"os": "pane", "disks": ["a"]}, "passed"),
                             ({"os": "tux", "disks": ["a", "b"]}, "not_applicable"),
                             ({"disks": ["a", "b"]}, "needs_input")):      # OS unknown: neither skipped nor passed
        result = evaluate(catalog, values)
        assert outcome(result, "global-rule") == outcome(result, "product-rule") == expected, values


# 11 ─ storage entry without the required reference ────────────────────────────

def test_storage_entry_without_reference_is_an_input_error(tmp_path):
    catalog = load(tmp_path, {
        "types": [{"id": "tier", "fields": [{"id": "speed", "type": "string"}]}],
        "objects": [{"id": "fast", "type": "tier"}],
        "products": [product({"id": "disks", "type": "list", "items": {"type": "object", "fields": [
            {"id": "tier", "type": "ref", "required": True, "source": {"section": "objects", "type": "tier"}},
            {"id": "size", "type": "integer", "required": True}]}},
            rules=[{"id": "total", "assert": {"le": [{"sum": {"over": "$input.disks", "as": "d", "value": "$d.size"}}, 100]}},
                   {"id": "tiers", "use": "std.count_distinct", "with": {"over": "$input.disks", "field": "tier", "max": 1}}])]})
    result = evaluate(catalog, {"disks": [{"tier": "fast", "size": 60}, {"size": 60}, {"tier": "slow", "size": 1}]})
    assert {n["path"] for n in result["needs_input"]} >= {"input.disks[1].tier"}
    assert "INVALID_REFERENCE" in codes(result, "failed")             # 'slow' does not exist
    assert outcome(result, "total") == "failed"                         # 121 > 100: no entry vanished from the sum
    assert outcome(result, "tiers") == "needs_input"                    # the count is not silently reduced
    assert result["orderable"] is False


# 12 ─ changing a returned catalog object ──────────────────────────────────────

def test_returned_catalog_objects_cannot_change_the_active_catalog(monkeypatch):
    svc = make_service(monkeypatch)
    catalog = svc.catalog.active
    before = catalog.content_hash
    found = catalog.get("products", "virtual-server")
    with pytest.raises(TypeError):
        found["label"] = "changed"
    with pytest.raises(TypeError):
        found["fields"][0]["required"] = False
    with pytest.raises((TypeError, AttributeError)):
        found["fields"].append({})
    with pytest.raises(TypeError):
        catalog.section("parameters")["max_disks_per_server"]["value"] = 99
    # What the API hands out are private copies: changing them changes nothing.
    overview = svc.catalog_overview(actor("root", admin=True))
    overview["products"][0]["label"] = "changed"
    overview["statuses"].clear()
    assert svc.catalog_overview(actor("root", admin=True))["statuses"]
    assert svc.catalog.active.content_hash == before
    assert svc.catalog.active.get("parameters", "max_disks_per_server")["value"] == 6


# 13 ─ very large matrix range ─────────────────────────────────────────────────

def test_very_large_range_is_processed_as_an_interval(tmp_path):
    import time

    from app.engine import CatalogError, Engine

    huge = 10 ** 12
    catalog = load(tmp_path / "ok", {
        "tables": [{"id": "wide", "keys": [{"id": "n", "match": "range"}],
                    "rows": [{"n": {"min": 1, "max": huge}, "ok": True}]}],
        "products": [product({"id": "n", "type": "integer", "domain": {"intervals": [{"min": 1, "max": huge}]}},
                             rules=[{"id": "row", "assert": {"is_set": {"table_lookup": {
                                 "table": "wide", "keys": {"n": "$input.n"}}}}}])]})
    engine = Engine(catalog)
    started = time.monotonic()
    result = engine.evaluate({"product": "node", "values": {"n": huge - 1}, "context": CONTEXT})
    choices = engine.choices({"product": "node", "values": {}, "context": CONTEXT}, "n")
    assert time.monotonic() - started < 1.0
    assert result["orderable"] is True
    assert choices["choices"] == [] and choices["domain"]["intervals"] == [{
        "min": 1, "max": huge, "min_inclusive": True, "max_inclusive": True}]
    # A table that tries to enumerate instead is refused with a readable limit.
    with pytest.raises(CatalogError) as rejected:
        load(tmp_path / "big", {"tables": [{"id": "rows", "keys": [{"id": "n", "match": "exact"}],
                                            "rows": [{"n": i} for i in range(1600)]}]})
    assert "TABLE_TOO_LARGE" in error_codes(rejected)


# 14 ─ configuration changed in parallel ───────────────────────────────────────

def test_parallel_change_is_detected_on_save_and_on_approval(monkeypatch):
    from app.controller.configuration import ConflictError

    svc = make_service(monkeypatch)
    alice, bob = actor("alice", "requester"), actor("bob", "requester")
    big = {**VALID_SERVER, "service_class": "gold", "vcpu": 32, "ram": "384 GiB", "options": ["backup-basic"]}
    server = svc.save_configuration({"product": "virtual-server", "values": big}, alice)["server"]
    svc.save_configuration({"values": {**big, "notes": "second editor"}, "expected_revision": 1}, bob, server["id"])
    with pytest.raises(ConflictError) as stale_save:
        svc.save_configuration({"values": {**big, "notes": "first editor"}, "expected_revision": 1}, alice, server["id"])
    assert stale_save.value.details == {"code": "STALE_REVISION", "current_revision": 2}
    with pytest.raises(ConflictError):       # an approval for the state the approver looked at
        svc.decide_approval(server["id"], {"type": "oversize-approval", "expected_revision": 1},
                            actor("carla", "capacity-manager"))
    with pytest.raises(ConflictError):       # ... and a transition
        svc.run_transition(server["id"], "submit", alice, {"revision": 1})
    assert svc.get_server(server["id"])["config"]["notes"] == "second editor"


# 15 ─ dependent resource changed afterwards ───────────────────────────────────

def test_changed_dependent_resource_requires_a_new_evaluation(monkeypatch):
    from app.controller.configuration import DeniedError

    svc = make_service(monkeypatch)
    alice, rita = actor("alice", "requester"), actor("rita", "reviewer")
    node1 = svc.save_configuration({"product": "virtual-server", "values": {
        **VALID_SERVER, "name": "p-node-1", "cluster": "blue"}}, alice)["server"]
    node2 = svc.save_configuration({"product": "virtual-server", "values": {
        **VALID_SERVER, "name": "p-node-2", "cluster": "blue"}}, alice)
    assert node2["evaluation"]["orderable"] is True
    svc.run_transition(node2["server"]["id"], "submit", alice)
    # The partner changes its operating system after node 2 was checked and submitted.
    svc.save_configuration({"values": {**VALID_SERVER, "name": "p-node-1", "cluster": "blue", "os_family": "pane"},
                            "expected_revision": node1["revision"]}, alice, node1["id"])
    view = svc.workflow_view(node2["server"]["id"], rita)
    assert view["evaluation"]["orderable"] is False
    with pytest.raises(DeniedError) as denied:      # the stored "orderable" of node 2 is not trusted
        svc.run_transition(node2["server"]["id"], "reserve", rita)
    assert "NOT_ORDERABLE" in [r["code"] for r in denied.value.reasons]


# 16 ─ missing date of a triggering event ──────────────────────────────────────

def test_missing_event_date_starts_no_price_or_service_period(tmp_path):
    from app.engine import Engine

    catalog = load(tmp_path, {
        "events": [{"id": "go_live"}],
        "windows": [{"id": "intro", "purpose": "price", "from": {"event": "go_live"},
                     "until": {"event": "go_live", "offset": {"amount": 1, "unit": "calendar_months"}}}],
        "products": [product({"id": "n", "type": "integer"}, rules=[
            {"id": "in-service-period", "assert": {"in_window": {"window": "intro"}}}])],
        "price_lists": [{"id": "list", "currency": "NBC", "rounding": {"mode": "half_up", "digits": 2, "level": "line"},
                         "items": [{"id": "base", "charge": "recurring", "period": "month", "model": "flat", "amount": 100},
                                   {"id": "intro-rate", "charge": "recurring", "period": "month", "model": "flat",
                                    "amount": -20, "when": {"in_window": {"window": "intro"}}}]}]})
    engine = Engine(catalog)

    def run(events):
        return engine.evaluate({"product": "node", "values": {"n": 1},
                                "context": {"evaluation_date": "2031-06-10", "events": events}})

    for events in ({}, {"go_live": {"at": None}}, {"go_live": {"at": "2031-06-01", "confirmed": False}}):
        result = run(events)
        assert outcome(result, "in-service-period") == "unresolved" and result["orderable"] is False
        line = next(l for l in result["price"]["lines"] if l["id"] == "intro-rate")
        assert line["status"] == "unknown" and line["amount"] is None       # not zero, not guessed
        assert result["price"]["completeness"] == "partial"
        assert result["price"]["totals"][0]["status"] == "incomplete"
    confirmed = run({"go_live": {"at": "2031-06-01", "confirmed": True}})
    assert outcome(confirmed, "in-service-period") == "passed"
    assert confirmed["price"]["completeness"] == "complete" and confirmed["price"]["totals"][0]["amount"] == 80
    over = run({"go_live": {"at": "2031-04-01", "confirmed": True}})
    assert outcome(over, "in-service-period") == "failed" and over["price"]["totals"][0]["amount"] == 100
