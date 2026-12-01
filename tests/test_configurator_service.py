"""The plugin service on top of the engine: saving with revisions, workflow,
approvals, catalog releases, redaction and the data migration."""
from __future__ import annotations

import pytest

from support import EXAMPLES, VALID_SERVER, actor, make_service


@pytest.fixture()
def svc(monkeypatch):
    return make_service(monkeypatch)


def _save(svc, who, values=None, **extra):
    return svc.save_configuration({"product": "virtual-server", "operation": "create",
                                   "values": values or VALID_SERVER, **extra}, who)


def test_save_binds_columns_and_records_the_catalog_state(svc):
    saved = _save(svc, actor("alice", "requester"))
    server = saved["server"]
    assert server["name"] == "p-web-01" and server["environment_id"] == "nimbus:prod"
    assert server["os_family_id"] == "tux" and server["service_class_id"] == "silver"
    assert server["product_id"] == "virtual-server" and server["revision"] == 1
    assert server["workflow_state"] == "draft" and server["created_by"] == "alice"
    assert server["catalog_hash"] == svc.catalog.active.content_hash
    assert server["config"]["ram"] == {"value": 16, "unit": "GiB"}
    assert saved["evaluation"]["orderable"] is True
    assert "server_manager:server_created" in svc._ctx.topics()


def test_a_draft_may_be_incomplete_but_needs_a_name(svc):
    alice = actor("alice", "requester")
    saved = svc.save_configuration({"product": "virtual-server", "values": {"name": "p-draft"}}, alice)
    assert saved["evaluation"]["orderable"] is False and saved["evaluation"]["completeness"] == "incomplete"
    with pytest.raises(ValueError):
        svc.save_configuration({"product": "virtual-server", "values": {}}, alice)
    with pytest.raises(ValueError):
        svc.save_configuration({"product": "no-such-product", "values": {"name": "x"}}, alice)


def test_concurrent_edit_is_detected_by_the_revision(svc):
    from app.controller.configuration import ConflictError

    alice, bob = actor("alice", "requester"), actor("bob", "requester")
    server = _save(svc, alice)["server"]
    first = svc.save_configuration({"values": {**VALID_SERVER, "vcpu": 8, "ram": "32 GiB"},
                                    "expected_revision": server["revision"]}, alice, server["id"])
    assert first["server"]["revision"] == 2
    # Bob still works on revision 1.
    with pytest.raises(ConflictError) as stale:
        svc.save_configuration({"values": {**VALID_SERVER, "vcpu": 2}, "expected_revision": 1}, bob, server["id"])
    assert stale.value.details["code"] == "STALE_REVISION"
    with pytest.raises(ConflictError):  # an update without a revision is refused as well
        svc.save_configuration({"values": VALID_SERVER}, bob, server["id"])
    assert svc.get_server(server["id"])["config"]["vcpu"] == 8


def test_workflow_roles_locks_and_stale_claims(svc):
    from app.controller.configuration import ConflictError, DeniedError

    alice, rita, olga = actor("alice", "requester"), actor("rita", "reviewer"), actor("olga", "order-desk")
    server = _save(svc, alice)["server"]
    view = svc.workflow_view(server["id"], rita)
    assert view["state"]["id"] == "draft"
    assert [t["allowed"] for t in view["transitions"] if t["id"] == "submit"] == [False]

    with pytest.raises(DeniedError) as denied:
        svc.run_transition(server["id"], "submit", rita)
    assert denied.value.forbidden and denied.value.reasons[0]["code"] == "ROLE_REQUIRED"
    with pytest.raises(ConflictError):
        svc.run_transition(server["id"], "submit", alice, {"revision": 99})
    with pytest.raises(DeniedError) as stale:
        svc.run_transition(server["id"], "submit", alice, {"catalog_hash": "0" * 64})
    assert "STALE_CATALOG" in [r["code"] for r in stale.value.reasons]

    assert svc.run_transition(server["id"], "submit", alice, {"revision": 1})["state"] == "review"
    # In review the configuration is not editable.
    with pytest.raises(ConflictError) as locked:
        svc.save_configuration({"values": {**VALID_SERVER, "vcpu": 8, "ram": "32 GiB"}, "expected_revision": 1},
                               alice, server["id"])
    assert locked.value.details["code"] == "NOT_EDITABLE"
    # ... and the plain inventory route is not a way around it either.
    from app.controller.service import ServerReadOnlyError
    with pytest.raises(ServerReadOnlyError):
        svc.update_server(server["id"], {"hardware_profile": {"vcpu": 64}})
    assert svc.update_server(server["id"], {"notes": "rack 3"})["notes"] == "rack 3"

    current = svc.get_server(server["id"])
    assert svc.run_transition(server["id"], "reserve", rita, {"revision": current["revision"]})["state"] == "reserved"
    with pytest.raises(DeniedError) as evidence:
        svc.run_transition(server["id"], "order", olga)
    assert "EVIDENCE_REQUIRED" in [r["code"] for r in evidence.value.reasons]
    svc.add_evidence(server["id"], "budget-release", "DOC-2031-0042", olga)
    ordered = svc.run_transition(server["id"], "order", olga)
    assert ordered["state"] == "ordered" and ordered["server"]["status"] == "ordered"
    assert ordered["server"]["ordered_by"] == "olga"
    assert [o["type"] for o in ordered["outputs"]] == ["emit_event", "export"]
    assert "NB-CPU" in ordered["outputs"][1]["content"]
    assert {"server_manager:workflow_event", "server_manager:export_created",
            "server_manager:status_changed"} <= set(svc._ctx.topics())
    view = svc.workflow_view(server["id"], olga)
    assert view["events"]["order_confirmed"]["confirmed"] is True
    assert {d["id"]: d["status"] for d in view["deadlines"]} == {"delivery": "running", "data-deletion": "not_started"}
    actions = [h["action"] for h in svc.history(server["id"])]
    assert actions.count("transition") == 3 and "evidence_recorded" in actions and "created" in actions


def test_evidence_for_an_external_decision_needs_the_right_role(svc):
    from app.controller.configuration import DeniedError

    server = _save(svc, actor("alice", "requester"))["server"]
    with pytest.raises(DeniedError):
        svc.add_evidence(server["id"], "budget-release", "DOC-1", actor("alice", "requester"))
    with pytest.raises(ValueError):
        svc.add_evidence(server["id"], "budget-release", "  ", actor("olga", "order-desk"))


# Gold needs redundancy: the server is a member of an application cluster.
OVERSIZE = {**VALID_SERVER, "service_class": "gold", "vcpu": 32, "ram": "384 GiB", "cluster": "blue"}


def test_approval_is_bound_to_the_approved_configuration(svc):
    from app.controller.configuration import DeniedError

    alice, carla = actor("alice", "requester"), actor("carla", "capacity-manager")
    server = _save(svc, alice, OVERSIZE)["server"]
    view = svc.workflow_view(server["id"], carla)
    need = view["approvals"][0]
    assert need["type"] == "oversize-approval" and need["status"] == "none" and need["can_decide"] is True
    assert svc.workflow_view(server["id"], alice)["approvals"][0]["can_decide"] is False

    with pytest.raises(DeniedError) as wrong_role:
        svc.decide_approval(server["id"], {"type": "oversize-approval"}, actor("rita", "reviewer"))
    assert wrong_role.value.forbidden
    with pytest.raises(DeniedError):  # the requester cannot approve their own request
        svc.decide_approval(server["id"], {"type": "oversize-approval"},
                            actor("alice", "requester", "capacity-manager"))
    with pytest.raises(DeniedError):  # nothing to approve of that type
        svc.decide_approval(server["id"], {"type": "budget-release", "evidence": "DOC"}, actor("olga", "order-desk"))

    decided = svc.decide_approval(server["id"], {"type": "oversize-approval", "reason": "capacity confirmed"}, carla)
    stored = decided["approval"]
    assert stored["decision"] == "granted" and stored["decided_by"] == "carla"
    assert stored["decided_role"] == "capacity-manager" and stored["decision_kind"] == "internal_decision"
    assert stored["config_revision"] == 1 and stored["valid_until"] is not None
    assert [a["status"] for a in decided["workflow"]["approvals"]] == ["granted"]
    assert decided["workflow"]["evaluation"]["orderable"] is True

    # Changing a covered field makes the approval stale — it is not carried over.
    changed = svc.save_configuration({"values": {**OVERSIZE, "ram": "512 GiB"}, "expected_revision": 1},
                                     alice, server["id"])
    assert changed["evaluation"]["orderable"] is False
    assert svc.workflow_view(server["id"], carla)["approvals"][0]["status"] == "stale"
    # Changing an uncovered field keeps it.
    back = svc.save_configuration({"values": {**OVERSIZE, "notes": "hello"}, "expected_revision": 2},
                                  alice, server["id"])
    assert back["evaluation"]["orderable"] is True

    svc.revoke_approval(server["id"], stored["id"], carla)
    assert svc.workflow_view(server["id"], carla)["approvals"][0]["status"] == "none"


def test_a_request_cannot_claim_trusted_context(svc):
    """Approvals, event dates and group members come from the database only."""
    from pydantic import ValidationError

    from app.api import ConfiguratorPayload

    with pytest.raises(ValidationError):
        ConfiguratorPayload.model_validate({"product": "virtual-server", "values": {},
                                            "context": {"approvals": [{"type": "oversize-approval"}]}})
    result = svc.configurator_evaluate({"product": "virtual-server", "operation": "create", "values": {
        **OVERSIZE, "approvals": [{"type": "oversize-approval", "decision": "granted"}]}}, actor("mallory", "requester"))
    assert result["orderable"] is False
    assert "UNDECLARED_FIELD" in {c["code"] for c in result["checks"]}
    assert [a["status"] for a in result["approvals"]] == ["none"]


def test_group_members_and_shared_resources_come_from_stored_servers(svc):
    alice = actor("alice", "requester")
    first = _save(svc, alice, {**VALID_SERVER, "name": "p-node-1", "cluster": "blue"})
    assert first["evaluation"]["orderable"] is True
    assert [i["status"] for i in first["evaluation"]["items"] if i["scope"] == "shared"] == ["new"]

    second = svc.configurator_evaluate({"product": "virtual-server", "operation": "create",
                                        "values": {**VALID_SERVER, "name": "p-node-2", "cluster": "blue"}}, alice)
    assert [i["status"] for i in second["items"] if i["scope"] == "shared"] == ["existing"]
    line = next(l for l in second["price"]["lines"] if l["id"] == "cluster-volume")
    assert line["status"] == "included" and line["amount"] == 0

    other_os = svc.configurator_evaluate({"product": "virtual-server", "operation": "create", "values": {
        **VALID_SERVER, "name": "p-node-3", "cluster": "blue", "os_family": "pane"}}, alice)
    assert "CLUSTER_OS_MISMATCH" in {c["code"] for c in other_os["checks"] if c["outcome"] == "failed"}

    # A later change of a partner is seen by the next evaluation of the other member.
    partner = first["server"]
    svc.save_configuration({"values": {**VALID_SERVER, "name": "p-node-1", "cluster": "blue", "os_family": "pane"},
                            "expected_revision": partner["revision"]}, alice, partner["id"])
    again = svc.configurator_evaluate({"product": "virtual-server", "operation": "create",
                                       "values": {**VALID_SERVER, "name": "p-node-2", "cluster": "blue"}}, alice)
    assert "CLUSTER_OS_MISMATCH" in {c["code"] for c in again["checks"] if c["outcome"] == "failed"}


def test_form_is_resolved_on_the_server(svc):
    form = svc.configurator_form({"product": "virtual-server", "operation": "create",
                                  "values": {"os_family": "reef", "ram": "16 GiB", "encrypted": False}},
                                 actor("alice", "requester"))
    assert [s["id"] for s in form["steps"]] == ["basics", "resources", "services"]
    fields = {f["id"]: f for s in form["steps"] for g in s["groups"] for f in g["fields"]}
    assert fields["vcpu"]["widget"] == "tiles" and fields["environment"]["widget"] == "cards"
    vcpu = {c["id"]: c for c in fields["vcpu"]["choices"]}
    assert vcpu[8]["available"] is True and vcpu[16]["available"] is False
    assert vcpu[16]["reasons"][0]["code"] == "NO_MATCHING_ROW" and vcpu[16]["reasons"][0]["message"]
    assert fields["key_reference"]["visible"] is False and fields["name"]["required"] is True
    assert fields["ram"]["domain"]["intervals"][0]["max"] == 256
    assert fields["disks"]["item"]["fields"][1]["choices"]
    assert form["evaluation"]["completeness"] == "incomplete"
    assert [o["id"] for o in form["operations"] if o["available"]] == ["create"]


def test_classified_fields_are_hidden_from_other_roles(svc, tmp_path, monkeypatch):
    import shutil

    import yaml

    target = tmp_path / "catalog"
    shutil.copytree(EXAMPLES, target)
    manifest = yaml.safe_load((target / "catalog.yml").read_text())
    manifest["classifications"] = {"confidential": ["order-desk"]}
    (target / "catalog.yml").write_text(yaml.safe_dump(manifest, sort_keys=False))
    service = make_service(monkeypatch, target)
    alice, olga = actor("alice", "requester"), actor("olga", "order-desk")
    saved = service.save_configuration({"product": "virtual-server", "values": {**VALID_SERVER, "cost_center": "CC-4711"}}, olga)
    stored = service.get_server(saved["server"]["id"])
    assert stored["config"]["cost_center"] == "CC-4711"
    assert "cost_center" not in service.redact(stored, alice)["config"]
    assert service.redact(stored, olga)["config"]["cost_center"] == "CC-4711"
    assert "cost_center" not in service.configurator_evaluate({"server_id": stored["id"]}, alice)["values"]
    # Alice saves without seeing the field: the stored value is kept, not blanked.
    service.save_configuration({"values": {**VALID_SERVER, "notes": "x"}, "expected_revision": 1}, alice, stored["id"])
    assert service.get_server(stored["id"])["config"]["cost_center"] == "CC-4711"
    document = service.export_server(stored["id"], "configuration-document", olga)
    assert "CC-4711" not in document["content"]   # the profile excludes the classification for everyone


def test_exports_respect_roles(svc):
    from app.controller.configuration import DeniedError

    server = _save(svc, actor("alice", "requester"))["server"]
    with pytest.raises(DeniedError):
        svc.export_server(server["id"], "order-sheet", actor("alice", "requester"))
    sheet = svc.export_server(server["id"], "order-sheet", actor("rita", "reviewer"))
    assert sheet["format"] == "csv" and sheet["content"].splitlines()[0] == "server,sku,position,quantity,unit,scope"
    listing = svc.export_list("inventory-list", actor("alice", "requester"))
    assert "p-web-01" in listing["content"]
    with pytest.raises(LookupError):
        svc.export_server(server["id"], "nope", actor("root", admin=True))


def test_catalog_release_is_stored_activated_and_compared(svc, tmp_path):
    from app.model.catalog import read_directory

    root = actor("root", admin=True)
    server = _save(svc, actor("alice", "requester"), {**VALID_SERVER, "vcpu": 8, "ram": "64 GiB"})["server"]
    first_hash = svc.catalog.active.content_hash
    files = read_directory(EXAMPLES)
    stored = svc.store_release(files, root, activate=True, note="initial")
    assert stored["stored"] and stored["tests"]["ok"] and svc.catalog.source["kind"] == "release"
    assert svc.catalog.active.content_hash == first_hash        # same content, same hash — file split is irrelevant

    # A new catalog version lowers a limit: 64 GiB at 8 vCPU is no longer allowed.
    changed = dict(files)
    changed["model.yml"] = changed["model.yml"].replace("ram_min: 8, ram_max: 64", "ram_min: 8, ram_max: 48")
    changed["catalog.yml"] = changed["catalog.yml"].replace('"2026.2"', '"2026.3"')
    changed["tests/evaluation.yml"] = "tests: []\n"
    preview = svc.check_catalog(changed)
    assert preview["valid"] and preview["impact"]["checked"] == 1
    assert preview["impact"]["changed"][0]["server_id"] == server["id"]
    assert preview["impact"]["changed"][0]["after"]["orderable"] is False
    assert svc.catalog.active.content_hash == first_hash        # a dry run activates nothing

    activated = svc.store_release(changed, root, activate=True)
    assert activated["activation"]["catalog"]["version"] == "2026.3"
    # The stored server is not modified by the catalog update ...
    untouched = svc.get_server(server["id"])
    assert untouched["config"]["ram"] == {"value": 64, "unit": "GiB"} and untouched["catalog_hash"] == first_hash
    # ... it can be evaluated against the new state and compared with the one it was checked with.
    result = svc.evaluate_stored(server["id"], root, against="stored")
    assert result["evaluation"]["orderable"] is False
    assert result["comparison"]["available"] and result["comparison"]["before"]["orderable"] is True
    assert any(d["path"].startswith("checks.vs-memory-matrix") for d in result["comparison"]["differences"])
    assert [r["active"] for r in svc.list_releases()] == [True, False]
    assert "catalog_activated" in [h["action"] for h in svc.history(None)]
    assert svc._ctx.events[-1][0] == "server_manager:catalog_changed" and svc._ctx.events[-1][2] is True


def test_invalid_release_is_not_stored_and_failed_reload_keeps_the_catalog(svc, tmp_path):
    from app.engine import CatalogError
    from app.model.catalog import read_directory

    root = actor("root", admin=True)
    before = svc.catalog.active.content_hash
    broken = read_directory(EXAMPLES)
    broken["rules.yml"] = broken["rules.yml"].replace(
        "\nrules:\n", "\nrules:\n  - id: broken\n    assert: {roughly: [1, 2]}\n")
    report = svc.store_release(broken, root, activate=True)
    assert report["stored"] is False and "UNKNOWN_OPERATOR" in {d["code"] for d in report["diagnostics"]}
    assert svc.list_releases() == [] and svc.catalog.active.content_hash == before
    with pytest.raises(ValueError):
        svc.store_release({"../evil.yml": "x: 1", "catalog.yml": "{}"}, root)

    # A directory that becomes invalid: the reload is rejected as a whole.
    import shutil
    target = tmp_path / "catalog"
    shutil.copytree(EXAMPLES, target)
    svc.catalog.set_dir(target)
    svc.load_active_catalog()
    (target / "prices.yml").write_text("price_lists: [{id: x}]\n")
    with pytest.raises(CatalogError):
        svc.reload_catalog()
    assert svc.catalog.active.content_hash == before and svc.catalog.last_error
    assert svc.catalog_status()["rejected"] is True
    result = svc.configurator_evaluate({"product": "virtual-server", "operation": "create", "values": VALID_SERVER},
                                       actor("alice", "requester"))
    assert result["orderable"] is True and result["price"]["lines"]   # the old price list still answers


def test_records_from_before_2_0_get_a_configuration(monkeypatch):
    """Upgrade path: existing rows keep every column and receive ``config``."""
    from sqlalchemy import text

    from app.model import database
    from app.model.models import ServerRecord

    svc = make_service(monkeypatch)
    old = svc.create_server({"name": "legacy-vm", "environment_id": "onprem:prod", "server_type": "vm",
                             "os_family_id": "tux", "service_class_id": "silver",
                             "hardware_profile": {"vcpu_count": 4, "ram_gb": 16}})
    with database.get_session() as s:   # simulate a row written by 1.x
        s.execute(text("UPDATE server_manager_servers SET config = NULL, config_schema = NULL"))
        s.commit()
    assert database.migrate_legacy_configs() == 1
    assert database.migrate_legacy_configs() == 0          # idempotent
    migrated = svc.get_server(old["id"])
    assert migrated["config"] == {"vcpu_count": 4, "ram_gb": 16, "server_type": "vm", "os_family": "tux",
                                  "service_class": "silver"}
    assert migrated["hardware_profile"] == {"vcpu_count": 4, "ram_gb": 16} and migrated["revision"] == 1
    assert migrated["workflow_state"] is None
    with database.get_session() as s:
        assert s.get(ServerRecord, old["id"]).config_schema == database.CONFIG_SCHEMA


def test_bundle_product_round_trips(svc):
    """What was stored evaluates the same when read back (no stray keys)."""
    alice = actor("alice", "requester")
    saved = svc.save_configuration({"product": "atlas-server", "values": {
        "name": "p-rack-01", "environment": "campus:prod", "platform": "atlas-1"}}, alice)
    assert saved["evaluation"]["orderable"] is True and saved["server"]["config"].get("options", []) == []
    assert saved["server"]["config"]["total_cores"] == 48
    again = svc.evaluate_stored(saved["server"]["id"], alice)["evaluation"]
    assert again["orderable"] is True and again["revision"] == saved["evaluation"]["revision"]


def test_stored_selection_does_not_freeze_derived_options(svc):
    alice = actor("alice", "requester")
    gold = {**VALID_SERVER, "service_class": "gold", "options": ["backup-basic"]}
    saved = _save(svc, alice, gold)
    assert saved["evaluation"]["derived"]["options"]["effective"] == ["backup-basic", "monitoring", "patch-service"]
    assert saved["server"]["config"]["options"] == ["backup-basic"]
    silver = svc.save_configuration({"values": {**gold, "service_class": "silver"}, "expected_revision": 1},
                                    alice, saved["server"]["id"])
    assert silver["evaluation"]["derived"]["options"]["effective"] == ["backup-basic", "monitoring"]


def test_change_of_a_server_in_operation_restarts_the_workflow(svc):
    from app.controller.configuration import ConflictError

    alice, rita, olga = actor("alice", "requester"), actor("rita", "reviewer"), actor("olga", "order-desk")
    sid = _save(svc, alice)["server"]["id"]
    svc.run_transition(sid, "submit", alice)
    svc.run_transition(sid, "reserve", rita)
    svc.add_evidence(sid, "budget-release", "DOC-1", olga)
    svc.run_transition(sid, "order", olga)
    ordered = svc.get_server(sid)
    # Ordered but not yet in operation: no operation starts here, nothing can be edited.
    with pytest.raises(ConflictError) as closed:
        svc.save_configuration({"values": VALID_SERVER, "expected_revision": ordered["revision"]}, alice, sid)
    assert closed.value.details["code"] == "NOT_EDITABLE"
    svc.run_transition(sid, "go-live", olga)
    active = svc.get_server(sid)
    assert active["status"] == "active" and active["lifecycle"]["baseline"]["vcpu"] == 4
    form = svc.configurator_form({"server_id": sid}, alice)
    assert [o["id"] for o in form["operations"] if o["available"]] == ["change", "decommission"]

    bigger = {**VALID_SERVER, "vcpu": 8, "ram": "32 GiB",
              "disks": [{"id": "sys", "tier": "standard", "size": "80 GiB", "role": "system"}]}
    changed = svc.save_configuration({"operation": "change", "values": bigger,
                                      "expected_revision": active["revision"]}, alice, sid)
    assert changed["server"]["workflow_state"] == "draft" and changed["evaluation"]["operation"] == "change"
    assert changed["evaluation"]["orderable"] is True
    assert "vs-no-downsize-disks" in {c["id"] for c in changed["evaluation"]["checks"] if c["outcome"] == "passed"}
    # Compared with the configuration in operation, shrinking the disk is refused.
    smaller = {**bigger, "disks": [{"id": "sys", "tier": "standard", "size": "20 GiB", "role": "system"}]}
    shrunk = svc.configurator_evaluate({"server_id": sid, "operation": "change", "values": smaller}, alice)
    assert "DECREASE_NOT_ALLOWED" in {c["code"] for c in shrunk["checks"] if c["outcome"] == "failed"}
    # The operating system was locked by the first order; the change workflow starts with fresh locks
    # but the catalog rule still forbids changing it.
    other_os = svc.configurator_evaluate({"server_id": sid, "operation": "change",
                                          "values": {**bigger, "os_family": "pane"}}, alice)
    assert "CHANGE_NOT_ALLOWED" in {c["code"] for c in other_os["checks"] if c["outcome"] == "failed"}
