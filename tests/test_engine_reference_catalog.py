"""Engine behaviour introduced with 2.0.1, shown on the bundled reference catalog."""
import datetime as dt

import pytest

from app.engine import Engine, load_catalog
from app.engine import workflow as wf
from app.engine.values import to_plain
from support import EXAMPLES

VS = {"name": "p-web-01", "environment": "nimbus:prod", "os_family": "tux", "vcpu": 4, "ram": "16 GiB",
      "disks": [{"id": "sys", "tier": "standard", "size": 50, "role": "system"}]}


@pytest.fixture(scope="module")
def engine():
    return Engine(load_catalog(EXAMPLES))


def run(engine, values, *, product="virtual-server", operation="create", date="2026-06-01", **context):
    return to_plain(engine.evaluate({"product": product, "operation": operation, "values": values,
                                     "confirmations": context.pop("confirmations", []),
                                     "existing": context.pop("existing", None),
                                     "context": {"evaluation_date": date, **context}}))


def window_check(result):
    return next(c for c in result["checks"] if c["code"] == "OUTSIDE_WINDOW")


# -- availability windows ------------------------------------------------------

def test_demo_catalog_is_orderable_on_any_later_day(engine):
    for date in ("2026-12-01T04:01:48", "2028-02-29", "2035-07-01"):
        assert run(engine, VS, date=date)["orderable"] is True
        assert run(engine, {"name": "p-rack-01", "environment": "campus:prod", "platform": "atlas-1"},
                   product="atlas-server", date=date)["orderable"] is True


def test_closed_window_message_names_the_period(engine):
    late = window_check(run(engine, {**VS, "service_class": "bronze"}, date="2027-08-02T04:01:48"))
    assert late["id"] == "availability:variant:new_order:sales-bronze"
    assert late["message"] == ("Not available for 'new_order' on 2027-08-02 04:01:48: window 'sales-bronze' "
                               "(Bronze phase-out) — it ran from 2025-01-01 until 2027-07-01 (end exclusive).")
    assert late["window"] == {"id": "sales-bronze", "from": "2025-01-01", "until": "2027-07-01", "until_inclusive": False}
    early = window_check(run(engine, VS, date="2024-06-01"))
    assert early["message"].endswith("window 'sales-gen2' (Generation 2 sales) — it opens on 2025-01-01.")
    assert early["window"]["until"] is None


def test_window_end_is_exclusive(engine):
    bronze = {**VS, "service_class": "bronze"}
    assert run(engine, bronze, date="2027-06-30T23:59:59")["orderable"] is True
    assert run(engine, bronze, date="2027-07-01")["orderable"] is False


# -- service classes -----------------------------------------------------------

@pytest.mark.parametrize("service_class, level", [("bronze", "sl-bronze"), ("silver", "sl-silver"), ("gold", "sl-gold")])
def test_only_the_service_level_of_the_class_is_assigned(engine, service_class, level):
    result = run(engine, {**VS, "service_class": service_class})
    assert [o["id"] for o in result["objects"]["service_level"]] == [level]


def test_gold_stays_selectable_and_asks_for_redundancy_where_it_is_chosen(engine):
    request = {"product": "virtual-server", "operation": "create", "values": {**VS, "service_class": "silver"},
               "context": {"evaluation_date": "2026-06-01"}}
    classes = {c["id"]: c["available"] for c in engine.choices(request, "service_class")["choices"]}
    assert classes == {"bronze": True, "silver": True, "gold": True}
    gold = {**request, "values": {**VS, "service_class": "gold"}}
    options = {c["id"]: c for c in engine.choices(gold, "options")["choices"]}
    # The missing redundancy is no reason against an option that does not cause it.
    assert all(c["available"] for c in options.values())
    check = next(c for c in to_plain(engine.evaluate(gold))["checks"] if c["code"] == "REDUNDANCY_REQUIRED")
    assert check["paths"] == ["input.cluster", "input.options"]


def test_option_messages_use_labels(engine):
    result = run(engine, {**VS, "service_class": "bronze", "options": ["patch-service"]})
    message = next(c["message"] for c in result["checks"] if c["code"] == "OPTION_REQUIRES")
    assert message == "Managed patching requires the option 'Monitoring'."


def test_field_messages_do_not_repeat_rules_waiting_for_input(engine):
    form = engine.form({"product": "virtual-server", "operation": "create", "values": {},
                        "context": {"evaluation_date": "2026-06-01"}})
    fields = {f["id"]: f for s in form["steps"] for g in s["groups"] for f in g["fields"]}
    assert [m["code"] for m in fields["name"]["messages"]] == ["REQUIRED"]
    assert [m["code"] for m in fields["os_family"]["messages"]] == ["REQUIRED"]


def test_decommissioning_orders_and_prices_nothing(engine):
    result = run(engine, VS, operation="decommission", existing=VS, lifecycle_state="active")
    assert result["items"] == [] and not (result["price"] or {}).get("lines")
    message = next(c["message"] for c in result["checks"] if c["code"] == "OPERATION_APPROVAL")
    assert message == "This operation needs the approval 'Acknowledgement of data deletion'."


# -- workflow ------------------------------------------------------------------

def offered(engine, state, operation):
    catalog = engine.catalog
    workflow = wf.workflow_for(catalog, "virtual-server")
    instance = {"state": state, "entered_at": None, "events": {}, "locked": [], "evidence": {}}
    return sorted(t["id"] for t in wf.transitions(catalog, workflow, state=state, actor_roles=(), evaluation=None,
                                                  instance=instance, context={}, operation=operation))


def test_transitions_follow_the_operation(engine):
    assert offered(engine, "draft", "create") == ["cancel", "submit"]
    assert offered(engine, "draft", "change") == ["submit"]
    assert offered(engine, "draft", "decommission") == ["submit", "withdraw"]
    assert offered(engine, "review", "create") == ["cancel", "reject", "reserve"]
    assert offered(engine, "review", "change") == ["apply-change", "reject"]
    assert offered(engine, "review", "decommission") == ["confirm-decommission", "reject", "withdraw"]
    assert offered(engine, "active", "change") == [] and offered(engine, "decommissioned", "decommission") == []


def test_open_approval_is_named_in_words(engine):
    catalog = engine.catalog
    workflow = wf.workflow_for(catalog, "virtual-server")
    evaluation = engine.evaluate({"product": "virtual-server", "operation": "decommission", "values": VS, "existing": VS,
                                  "context": {"evaluation_date": "2026-06-01", "lifecycle_state": "active"}})
    instance = {"state": "review", "entered_at": None, "events": {}, "locked": [], "evidence": {}}
    confirm = next(t for t in wf.transitions(catalog, workflow, state="review", actor_roles=["reviewer"],
                                             evaluation=evaluation, instance=instance, context={},
                                             operation="decommission") if t["id"] == "confirm-decommission")
    assert confirm["allowed"] is False
    assert confirm["reasons"][0]["message"] == "Open approvals: Acknowledgement of data deletion (not decided)"


@pytest.mark.parametrize("provisioned, now, status", [
    (None, "2026-06-10", "running"), (None, "2026-06-16", "overdue"),
    ("2026-06-12", "2026-08-01", "met"), ("2026-06-20", "2026-08-01", "missed"),
])
def test_deadline_is_settled_by_its_end_event(engine, provisioned, now, status):
    catalog = engine.catalog
    workflow = wf.workflow_for(catalog, "virtual-server")
    events = {"order_confirmed": {"at": "2026-06-01", "confirmed": True}}
    if provisioned:
        events["provisioning_completed"] = {"at": provisioned, "confirmed": True}
    instance = {"state": "ordered", "entered_at": None, "events": events, "locked": [], "evidence": {}}
    delivery = next(d for d in wf.deadlines(catalog, workflow, instance, None, {}, dt.date.fromisoformat(now))
                    if d["id"] == "delivery")
    assert delivery["status"] == status
    assert ("ended_at" in delivery) is bool(provisioned)
