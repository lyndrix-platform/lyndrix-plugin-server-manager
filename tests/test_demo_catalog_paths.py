"""Every product path of the demo catalog, played through the service the way the UI drives it:
form → save → workflow transitions, for a new server, a change in operation and the decommissioning."""
import datetime as dt

import pytest

from support import VALID_SERVER, actor, make_service


@pytest.fixture
def svc(monkeypatch):
    return make_service(monkeypatch)


ALICE, RITA, OLGA = actor("alice", "requester"), actor("rita", "reviewer"), actor("olga", "order-desk")


def offered(svc, server_id, who=RITA):
    return {t["id"]: t["allowed"] for t in svc.workflow_view(server_id, who)["transitions"]}


def order_until_active(svc, server_id):
    assert set(offered(svc, server_id)) == {"submit", "cancel"}
    assert svc.run_transition(server_id, "submit", ALICE)["state"] == "review"
    assert set(offered(svc, server_id)) == {"reject", "reserve", "cancel"}
    assert svc.run_transition(server_id, "reserve", RITA)["state"] == "reserved"
    svc.add_evidence(server_id, "budget-release", "DOC-2026-0101", OLGA)
    assert svc.run_transition(server_id, "order", OLGA)["state"] == "ordered"
    assert set(offered(svc, server_id)) == {"go-live"}
    live = svc.run_transition(server_id, "go-live", OLGA)
    assert live["state"] == "active" and live["server"]["status"] == "active"
    assert offered(svc, server_id) == {}          # in operation: the next step is a new operation


def change(svc, server_id, values, **extra):
    form = svc.configurator_form({"server_id": server_id}, ALICE)
    assert form["operation"] == "change"
    assert {o["id"]: o["available"] for o in form["operations"]} == {"create": False, "change": True, "decommission": True}
    revision = svc.get_server(server_id)["revision"]
    return svc.save_configuration({"operation": "change", "values": values, "expected_revision": revision, **extra},
                                  ALICE, server_id)


def decommission(svc, server_id, values):
    revision = svc.get_server(server_id)["revision"]
    saved = svc.save_configuration({"operation": "decommission", "values": values, "expected_revision": revision},
                                   ALICE, server_id)
    assert saved["server"]["workflow_state"] == "draft"
    assert set(offered(svc, server_id)) == {"submit", "withdraw"}
    assert svc.run_transition(server_id, "submit", ALICE)["state"] == "review"
    assert offered(svc, server_id) == {"reject": True, "withdraw": True, "confirm-decommission": False}
    svc.decide_approval(server_id, {"type": "decommission-ack"}, ALICE)
    done = svc.run_transition(server_id, "confirm-decommission", RITA)
    assert done["state"] == "decommissioned" and done["server"]["status"] == "decommissioned"
    view = svc.workflow_view(server_id, RITA)
    assert view["transitions"] == [] and view["state"]["final"] is True
    assert {d["id"]: d["status"] for d in view["deadlines"]}["data-deletion"] == "running"


def test_form_defaults_make_a_new_server_orderable_today(svc):
    """The defaults of the form plus the required fields give an orderable Silver server."""
    form = svc.configurator_form({"product": "virtual-server"}, ALICE)
    assert form["operation"] == "create" and [s["id"] for s in form["steps"]] == ["basics", "resources", "services"]
    assert form["evaluation"]["values"]["service_class"] == "silver"
    svc.clock.now = dt.datetime.now().replace(microsecond=0)      # the real "today", on purpose
    result = svc.configurator_evaluate({"product": "virtual-server", "operation": "create", "values": VALID_SERVER}, ALICE)
    assert result["orderable"] is True and result["price"]["completeness"] == "complete"
    atlas = svc.configurator_evaluate({"product": "atlas-server", "operation": "create", "values": {
        "name": "p-rack-01", "environment": "campus:prod", "platform": "atlas-1"}}, ALICE)
    assert atlas["orderable"] is True and atlas["price"]["completeness"] == "complete"


def test_virtual_server_from_order_to_decommissioning(svc):
    saved = svc.save_configuration({"product": "virtual-server", "operation": "create", "values": VALID_SERVER}, ALICE)
    sid = saved["server"]["id"]
    assert saved["evaluation"]["orderable"] is True
    assert saved["server"]["status"] == "planned" and saved["server"]["workflow_state"] == "draft"   # a request, not yet in operation
    order_until_active(svc, sid)

    svc.clock.now = dt.datetime(2026, 9, 1, 9, 0, 0)
    changed = change(svc, sid, {**VALID_SERVER, "ram": "32 GiB"})
    assert changed["evaluation"]["orderable"] is True and changed["server"]["workflow_state"] == "draft"
    assert changed["server"]["status"] == "active"                 # still in operation while the change is reviewed
    assert set(offered(svc, sid)) == {"submit"}
    assert svc.run_transition(sid, "submit", ALICE)["state"] == "review"
    assert set(offered(svc, sid)) == {"reject", "apply-change"}
    applied = svc.run_transition(sid, "apply-change", RITA)
    assert applied["state"] == "active" and applied["server"]["config"]["ram"] in ("32 GiB", {"value": 32, "unit": "GiB"})

    svc.clock.now = dt.datetime(2027, 3, 1, 9, 0, 0)
    decommission(svc, sid, {**VALID_SERVER, "ram": "32 GiB"})


def test_gold_with_ha_pair_from_order_to_downgrade(svc):
    gold = {**VALID_SERVER, "service_class": "gold", "options": ["ha-pair"]}
    draft = svc.save_configuration({"product": "virtual-server", "operation": "create", "values": gold}, ALICE)
    sid = draft["server"]["id"]
    assert draft["evaluation"]["orderable"] is False
    assert offered(svc, sid, ALICE)["submit"] is False             # the cost confirmation is missing
    confirmed = svc.save_configuration({"values": gold, "confirmations": ["derive-ha-partner"], "expected_revision": 1},
                                       ALICE, sid)
    assert confirmed["evaluation"]["orderable"] is True
    assert confirmed["evaluation"]["derived"]["options"]["effective"] == ["ha-pair", "monitoring", "backup-basic", "patch-service"]
    order_until_active(svc, sid)

    # Gold without redundancy is not a valid change; Silver without HA pair is.
    svc.clock.now = dt.datetime(2026, 10, 1, 9, 0, 0)
    assert change(svc, sid, {**gold, "options": []})["evaluation"]["orderable"] is False
    silver = change(svc, sid, {**gold, "service_class": "silver", "options": []})
    assert silver["evaluation"]["orderable"] is True
    assert svc.run_transition(sid, "submit", ALICE)["state"] == "review"
    assert svc.run_transition(sid, "apply-change", RITA)["state"] == "active"


def test_atlas_server_from_order_to_decommissioning(svc):
    atlas = {"name": "p-rack-01", "environment": "campus:prod", "platform": "atlas-1"}
    form = svc.configurator_form({"product": "atlas-server"}, ALICE)
    assert [s["id"] for s in form["steps"]] == ["basics", "hardware", "services"]
    saved = svc.save_configuration({"product": "atlas-server", "operation": "create", "values": atlas}, ALICE)
    sid = saved["server"]["id"]
    assert saved["evaluation"]["orderable"] is True and saved["server"]["config"]["dimm_count"] == 8
    order_until_active(svc, sid)

    svc.clock.now = dt.datetime(2026, 11, 2, 9, 0, 0)
    assert change(svc, sid, {**atlas, "dimm_count": 4})["evaluation"]["orderable"] is False
    more = change(svc, sid, {**atlas, "dimm_count": 16})
    assert more["evaluation"]["orderable"] is True
    lines = {line["id"]: line["amount"] for line in more["evaluation"]["price"]["lines"]}
    assert "chassis" not in lines and float(lines["modules"]) == 1440     # only the eight added modules
    assert svc.run_transition(sid, "submit", ALICE)["state"] == "review"
    assert svc.run_transition(sid, "apply-change", RITA)["state"] == "active"

    # A decommissioning that is withdrawn leaves the server in operation.
    svc.clock.now = dt.datetime(2027, 2, 1, 9, 0, 0)
    revision = svc.get_server(sid)["revision"]
    svc.save_configuration({"operation": "decommission", "values": {**atlas, "dimm_count": 16},
                            "expected_revision": revision}, ALICE, sid)
    kept = svc.run_transition(sid, "withdraw", ALICE)
    assert kept["state"] == "active" and kept["server"]["status"] == "active"

    svc.clock.now = dt.datetime(2027, 5, 3, 9, 0, 0)
    decommission(svc, sid, {**atlas, "dimm_count": 16})
