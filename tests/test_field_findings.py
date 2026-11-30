"""Regression tests for findings from converting a real catalog to schema 3."""
from __future__ import annotations

import pytest

from support import VALID_SERVER, actor, error_codes, load, make_service

CONTEXT = {"evaluation_date": "2031-06-01"}
TABLE = {"id": "sizes", "keys": [{"id": "n", "match": "range"}, {"id": "os", "match": "exact"}],
         "rows": [{"n": {"min": 1, "max": 4}, "os": "tux", "lo": 2, "hi": 16}]}


def run(catalog, values):
    from app.engine import Engine

    return Engine(catalog).evaluate({"product": "node", "values": values, "context": CONTEXT})


def check(result, check_id):
    return next(c for c in result["checks"] if c["id"] == check_id)


def test_matrix_template_asks_for_a_missing_key_instead_of_failing(tmp_path):
    catalog = load(tmp_path, {"tables": [TABLE], "products": [{"id": "node", "fields": [
        {"id": "n", "type": "integer"}, {"id": "os", "type": "string"}, {"id": "ram", "type": "integer"}],
        "rules": [{"id": "m", "use": "std.matrix", "with": {
            "table": "sizes", "keys": {"n": "$input.n", "os": "$input.os"}, "value": "$input.ram",
            "min_field": "lo", "max_field": "hi"}}]}]})
    assert check(run(catalog, {"ram": 8}), "m")["outcome"] == "needs_input"
    assert check(run(catalog, {"ram": 8, "n": 2}), "m")["outcome"] == "needs_input"
    assert check(run(catalog, {"ram": 8, "n": 2, "os": "tux"}), "m")["outcome"] == "passed"
    no_row = check(run(catalog, {"ram": 8, "n": 9, "os": "tux"}), "m")
    assert (no_row["outcome"], no_row["code"]) == ("failed", "NO_MATCHING_ROW")


def test_rule_condition_can_use_let_values(tmp_path):
    catalog = load(tmp_path, {"tables": [TABLE], "products": [{"id": "node", "fields": [
        {"id": "n", "type": "integer"}, {"id": "ram", "type": "integer"},
        {"id": "disks", "type": "list", "items": {"type": "integer"}}],
        "rules": [
            {"id": "limited", "let": {"row": {"table_lookup": {"table": "sizes", "keys": {"n": "$input.n", "os": "tux"}}}},
             "when": {"ne": ["$row", None]}, "assert": {"le": ["$input.ram", "$row.hi"]}},
            {"id": "each", "for_each": {"over": "$input.disks", "as": "d"}, "let": {"double": {"mul": ["$d", 2]}},
             "when": {"gt": ["$double", 10]}, "assert": {"le": ["$double", 100]}}]}]})
    assert check(run(catalog, {"n": 2, "ram": 32}), "limited")["outcome"] == "failed"
    assert check(run(catalog, {"n": 9, "ram": 32}), "limited")["outcome"] == "not_applicable"
    looped = run(catalog, {"n": 2, "ram": 1, "disks": [1, 20, 80]})
    assert {c["id"]: c["outcome"] for c in looped["checks"] if c.get("rule_id") == "each"} == {
        "each[1]": "passed", "each[2]": "failed"}


def test_dimension_operator_reads_an_attribute(tmp_path):
    catalog = load(tmp_path, {
        "dimensions": [{"id": "os", "values": [{"id": "tux", "attrs": {"kernel": "linux"}}, {"id": "pane"}]}],
        "products": [{"id": "node", "fields": [{"id": "os", "type": "enum", "dimension": "os"}], "rules": [
            {"id": "kernel", "assert": {"eq": [{"dimension": {"dimension": "os", "value": "$input.os",
                                                             "field": "attrs.kernel"}}, "linux"]}}]}]})
    assert check(run(catalog, {"os": "tux"}), "kernel")["outcome"] == "passed"
    assert check(run(catalog, {"os": "pane"}), "kernel")["outcome"] == "unresolved"   # the attribute is not declared
    assert check(run(catalog, {}), "kernel")["outcome"] == "needs_input"
    from app.engine import CatalogError
    with pytest.raises(CatalogError) as rejected:
        load(tmp_path / "bad", {"rules": [{"id": "r", "assert": {"dimension": {"dimension": "nope", "value": 1}}}]})
    assert "UNKNOWN_REFERENCE" in error_codes(rejected)


def test_table_cells_must_fit_the_declared_match(tmp_path):
    from app.engine import CatalogError

    with pytest.raises(CatalogError) as rejected:
        load(tmp_path, {"tables": [{"id": "t", "keys": [{"id": "os", "match": "exact"}],
                                    "rows": [{"os": {"min": 1, "max": 2}}]}]})
    assert "INVALID_VALUE" in error_codes(rejected)


def test_bound_expression_without_a_value_is_not_an_open_end(tmp_path):
    """A written bound that evaluates to null leaves the range undecided — it does not open it."""
    catalog = load(tmp_path, {"tables": [TABLE], "products": [{"id": "node", "fields": [
        {"id": "n", "type": "integer"},
        {"id": "ram", "type": "integer", "domain": {"intervals": [{"min": 1, "max": {"table_lookup": {
            "table": "sizes", "keys": {"n": "$input.n", "os": "tux"}, "field": "hi"}}}]}},
        {"id": "free", "type": "integer", "domain": {"intervals": [{"min": 1}]}}]}]})
    assert check(run(catalog, {"n": 2, "ram": 16, "free": 10 ** 9}), "field:ram:domain")["outcome"] == "passed"
    assert check(run(catalog, {"n": 2, "ram": 17}), "field:ram:domain")["outcome"] == "failed"
    undecided = check(run(catalog, {"n": 9, "ram": 10 ** 6}), "field:ram:domain")
    assert undecided["outcome"] in ("needs_input", "unresolved")
    assert check(run(catalog, {"n": 9, "ram": 1, "free": 10 ** 9}), "field:free:domain")["outcome"] == "passed"


def test_object_keys_cannot_be_shadowed_by_data(tmp_path):
    from app.engine import CatalogError

    with pytest.raises(CatalogError) as rejected:
        load(tmp_path, {"types": [{"id": "tier", "fields": [{"id": "label", "type": "string"}]}],
                        "objects": [{"id": "fast", "type": "tier"}]})
    assert "RESERVED_KEY" in error_codes(rejected)


def test_reference_choices_carry_object_data_and_undetermined_state(tmp_path):
    from app.engine import Engine

    catalog = load(tmp_path, {
        "types": [{"id": "tier", "fields": [{"id": "media", "type": "string"}, {"id": "os", "type": "string"}]}],
        "objects": [{"id": "fast", "type": "tier", "label": "Fast", "data": {"media": "flash", "os": "tux"}}],
        "products": [{"id": "node", "fields": [
            {"id": "os", "type": "string"},
            {"id": "tier", "type": "ref", "source": {"section": "objects", "type": "tier",
                                                     "where": {"eq": ["$candidate.os", "$input.os"]}}},
            {"id": "disks", "type": "list", "items": {"type": "object", "fields": [
                {"id": "size", "type": "integer", "required": True}]}}]}]})
    engine = Engine(catalog)
    open_choice = engine.choices({"product": "node", "values": {}, "context": CONTEXT}, "tier")["choices"][0]
    assert open_choice["data"] == {"media": "flash", "os": "tux"} and open_choice["undetermined"] == ["*"]
    decided = engine.choices({"product": "node", "values": {"os": "tux"}, "context": CONTEXT}, "tier")["choices"][0]
    assert decided["available"] is True and decided["undetermined"] == []
    form = engine.form({"product": "node", "values": {}, "context": CONTEXT})
    disks = next(f for s in form["steps"] for g in s["groups"] for f in g["fields"] if f["id"] == "disks")
    assert disks["item"]["fields"][0]["required"] is True


def test_migrated_record_is_evaluated_and_saved_with_its_inventory_columns(monkeypatch):
    """A record from before 2.0 has name, environment and notes in its columns only."""
    from sqlalchemy import text

    from app.model import database

    svc = make_service(monkeypatch)
    alice = actor("alice", "requester")
    old = svc.create_server({"name": "p-old-01", "hostname": "p-old-01.example.test", "environment_id": "nimbus:prod",
                             "server_type": "vm", "notes": "keep me", "os_family_id": "tux",
                             "hardware_profile": {"vcpu": 4, "ram": "16 GiB", "disks": VALID_SERVER["disks"]}})
    with database.get_session() as s:
        s.execute(text("UPDATE server_manager_servers SET config = NULL, product_id = 'virtual-server'"))
        s.commit()
    database.migrate_legacy_configs()
    result = svc.evaluate_stored(old["id"], alice)["evaluation"]
    assert result["values"]["name"] == "p-old-01" and result["values"]["environment"] == "nimbus:prod"
    assert not [n for n in result["needs_input"] if n["path"] in ("input.name", "input.environment")]
    form = svc.configurator_form({"server_id": old["id"]}, alice)
    fields = {f["id"]: f for s in form["steps"] for g in s["groups"] for f in g["fields"]}
    assert fields["notes"]["value"] == "keep me" and fields["hostname"]["value"] == "p-old-01.example.test"
    # A save that does not carry a bound field leaves its column alone.
    values = {k: v for k, v in result["values"].items() if k not in ("notes", "hostname", "server_type", "os_type")}
    values.pop("total_storage", None)
    saved = svc.save_configuration({"product": "virtual-server", "operation": "create", "values": values,
                                    "expected_revision": 1}, alice, old["id"])["server"]
    assert saved["notes"] == "keep me" and saved["hostname"] == "p-old-01.example.test"
    assert saved["environment_id"] == "nimbus:prod" and saved["name"] == "p-old-01"
