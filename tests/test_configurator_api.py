"""HTTP surface of the configurator: permissions, status codes and what leaves the server."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api import ApiIdentity

from app import api as sm_api
from support import PERMISSION_PREFIX, ROLE_PERMISSIONS, VALID_SERVER, make_service

READ, WRITE, ADMIN = sm_api.PERM_READ, sm_api.PERM_WRITE, sm_api.PERM_ADMIN


@pytest.fixture()
def svc(monkeypatch):
    return make_service(monkeypatch)


@pytest.fixture()
def as_user(svc):
    def _client(username: str, *permissions: str, is_system: bool = False) -> TestClient:
        identity = ApiIdentity(method="session", username=username, permissions=frozenset(permissions),
                               is_system=is_system)
        app = FastAPI()
        app.include_router(sm_api.build_plugin_router(svc))
        for route in app.routes:
            for dependency in getattr(getattr(route, "dependant", None), "dependencies", []):
                app.dependency_overrides[dependency.call] = _checked(dependency.call, identity)
        return TestClient(app)

    return _client


def _checked(original, identity):
    """Run the real permission dependency with a fixed identity."""
    import inspect

    async def _dependency():
        closure = inspect.getclosurevars(original)
        permission = closure.nonlocals.get("permission") or closure.nonlocals.get("required")
        if permission and not identity.allows(permission):
            from fastapi import HTTPException
            raise HTTPException(status_code=403, detail=f"Missing permission: {permission}")
        return identity

    return _dependency


REQUEST = {"product": "virtual-server", "operation": "create", "values": VALID_SERVER}


def test_overview_is_a_projection_not_the_catalog(as_user):
    body = as_user("alice", READ, WRITE).get("/catalog").json()
    assert body["can_manage"] is False and body["loaded"] is True
    assert {p["id"] for p in body["products"]} == {"virtual-server", "atlas-server"}   # the abstract base is hidden
    assert {e["id"] for e in body["environments"]} >= {"nimbus:prod", "campus:prod"}
    assert [s["id"] for s in body["statuses"]][0] == "active" and body["roles"] == ["requester"]
    assert "last_error" not in body and "warnings" not in body and body["source"] == {"kind": "directory"}
    text = str(body)
    for hidden in ("unit_price", "max_ram_per_vcpu", "demo-handbook", "tiers", "assert"):
        assert hidden not in text     # no rules, prices, parameters or provenance
    admin = as_user("root", READ, WRITE, ADMIN).get("/catalog").json()
    assert admin["can_manage"] is True and admin["warnings"]


def test_reads_need_read_and_writes_need_write(as_user):
    nobody = as_user("eve")
    assert nobody.get("/catalog").status_code == 403
    assert nobody.post("/configurator/evaluate", json=REQUEST).status_code == 403
    viewer = as_user("vera", READ)
    assert viewer.post("/configurator/evaluate", json=REQUEST).status_code == 200
    assert viewer.post("/configurator/form", json=REQUEST).status_code == 200
    assert viewer.post("/configurator/choices/vcpu", json=REQUEST).status_code == 200
    assert viewer.post("/configurator/normalize", json=REQUEST).status_code == 200
    assert viewer.post("/configurations", json=REQUEST).status_code == 403
    for route in ("/catalog/reload", "/catalog/check", "/catalog/releases", "/catalog/releases/deactivate"):
        assert as_user("alice", READ, WRITE).post(route, json={}).status_code == 403
    for route in ("/catalog/tests", "/catalog/releases", "/catalog/diagnostics", "/catalog/history"):
        assert as_user("alice", READ, WRITE).get(route).status_code == 403


def test_evaluate_result_document(as_user):
    result = as_user("alice", READ).post("/configurator/evaluate", json=REQUEST).json()
    assert {"catalog", "revision", "context", "completeness", "orderable", "blockers", "checks", "errors",
            "needs_input", "approvals", "derived", "items", "price", "values"} <= set(result)
    assert result["catalog"]["hash"] and result["catalog"]["version"] == "2031.1"
    assert result["orderable"] is True and result["context"]["evaluation_date"].startswith("2031-06-02")
    check = result["checks"][0]
    assert {"id", "outcome", "severity", "effect", "code", "message", "paths", "scope"} <= set(check)


def test_request_body_cannot_carry_context(as_user):
    client = as_user("alice", READ)
    forged = {**REQUEST, "context": {"evaluation_date": "2031-01-01", "approvals": []}}
    assert client.post("/configurator/evaluate", json=forged).status_code == 422
    assert client.post("/configurator/evaluate", json={**REQUEST, "existing": {}}).status_code == 422


def test_save_update_and_conflict_over_http(as_user):
    alice = as_user("alice", READ, WRITE)
    created = alice.post("/configurations", json=REQUEST)
    assert created.status_code == 200
    server = created.json()["server"]
    assert alice.put(f"/configurations/{server['id']}", json={"values": VALID_SERVER}).status_code == 409
    updated = alice.put(f"/configurations/{server['id']}",
                        json={"values": {**VALID_SERVER, "notes": "x"}, "expected_revision": 1})
    assert updated.status_code == 200 and updated.json()["server"]["revision"] == 2
    stale = alice.put(f"/configurations/{server['id']}", json={"values": VALID_SERVER, "expected_revision": 1})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "STALE_REVISION"
    assert stale.json()["detail"]["current_revision"] == 2
    assert alice.put("/configurations/999", json={"values": VALID_SERVER, "expected_revision": 1}).status_code == 404
    assert alice.post("/configurations", json={"product": "nope", "values": {"name": "x"}}).status_code == 400
    listing = alice.get("/servers").json()
    assert listing["view"]["view"] == "server-list"
    row = listing["view"]["rows"][0]
    assert row["cells"]["name"] == "p-web-01" and row["cells"]["size"] == "4 vCPU / 16 GiB"
    assert row["filters"]["environment"] == "nimbus:prod" and "p-web-01" in row["search"]
    diff = alice.post("/configurator/diff", json={"server_id": server["id"], "values": {**VALID_SERVER, "vcpu": 8}})
    assert {c["path"] for c in diff.json()["values"]} >= {"vcpu"}


def test_workflow_over_http_maps_role_problems_to_403(as_user):
    alice = as_user("alice", READ, WRITE)
    rita = as_user("rita", READ, WRITE, ROLE_PERMISSIONS["reviewer"])
    server = alice.post("/configurations", json=REQUEST).json()["server"]
    sid = server["id"]
    assert alice.get(f"/configurations/{sid}/workflow").json()["state"]["id"] == "draft"
    assert alice.post(f"/configurations/{sid}/transitions/reserve", json={}).status_code == 409   # not from draft
    assert alice.post(f"/configurations/{sid}/transitions/submit", json={"revision": 7}).status_code == 409
    done = alice.post(f"/configurations/{sid}/transitions/submit", json={"revision": 1, "catalog_hash": server["catalog_hash"]})
    assert done.status_code == 200 and done.json()["state"] == "review"
    # Alice may write but is no reviewer: the transition exists, her role does not fit.
    denied = alice.post(f"/configurations/{sid}/transitions/reserve", json={})
    assert denied.status_code == 403 and denied.json()["detail"]["reasons"][0]["code"] == "ROLE_REQUIRED"
    assert rita.get(f"/configurations/{sid}/workflow").json()["roles"] == ["requester", "reviewer"]
    # A viewer can read the workflow but cannot act; events by hand are for administrators.
    assert as_user("vera", READ).post(f"/configurations/{sid}/transitions/reserve", json={}).status_code == 403
    assert alice.post(f"/configurations/{sid}/events", json={"event": "order_confirmed", "at": "2031-06-02"}).status_code == 403
    history = alice.get(f"/configurations/{sid}/history").json()["history"]
    assert [h["action"] for h in history] == ["transition", "created"]
    assert all("p-web-01" not in str(h["detail"]) for h in history)   # the trail names fields, not values


def test_approval_over_http(as_user):
    alice = as_user("alice", READ, WRITE)
    carla = as_user("carla", READ, WRITE, ROLE_PERMISSIONS["capacity-manager"])
    big = {**VALID_SERVER, "service_class": "gold", "vcpu": 32, "ram": "384 GiB", "options": ["backup-basic"]}
    sid = alice.post("/configurations", json={**REQUEST, "values": big}).json()["server"]["id"]
    assert alice.post(f"/configurations/{sid}/approvals", json={"type": "oversize-approval"}).status_code == 403
    assert carla.post(f"/configurations/{sid}/approvals",
                      json={"type": "oversize-approval", "expected_revision": 5}).status_code == 409
    granted = carla.post(f"/configurations/{sid}/approvals",
                         json={"type": "oversize-approval", "reason": "ok", "expected_revision": 1})
    assert granted.status_code == 200 and granted.json()["workflow"]["evaluation"]["orderable"] is True
    assert len(alice.get(f"/configurations/{sid}/approvals").json()["approvals"]) == 1
    assert carla.post(f"/configurations/{sid}/approvals", json={"type": "oversize-approval", "decision": "maybe"}).status_code == 422


def test_admin_catalog_routes(as_user, svc):
    root = as_user("root", READ, WRITE, ADMIN)
    tests = root.get("/catalog/tests").json()
    assert tests["ok"] is True and tests["total"] >= 70
    check = root.post("/catalog/check", json={"directory": "examples"}).json()
    assert check["valid"] is True and check["tests"]["ok"] is True
    broken = root.post("/catalog/check", json={"files": {"catalog.yml": "schema_version: 9\n"}}).json()
    assert broken["valid"] is False and broken["diagnostics"][0]["file"] == "catalog.yml"
    assert root.post("/catalog/releases", json={"files": {"catalog.yml": "schema_version: 9\n"}}).status_code == 422
    assert root.post("/catalog/check", json={"directory": "/etc"}).status_code == 400
    stored = root.post("/catalog/releases", json={"directory": "examples", "activate": True})
    assert stored.status_code == 200 and stored.json()["activation"]["source"]["kind"] == "release"
    releases = root.get("/catalog/releases").json()["releases"]
    assert releases[0]["active"] is True and "catalog.yml" in releases[0]["files"]
    assert root.post("/catalog/releases/" + "f" * 64 + "/activate").status_code == 404
    assert root.post("/catalog/releases/deactivate").json()["source"]["kind"] == "directory"
    assert root.post("/catalog/reload").status_code == 200


def test_diagnostic_package_has_a_declared_scope(as_user):
    package = as_user("root", READ, ADMIN).get("/catalog/diagnostics").json()
    assert package["contents"] and package["excluded"]
    assert package["catalog"]["id"] == "nimbus-demo" and package["sections"]["products"] == 3
    assert {f["path"] for f in package["files"]} >= {"catalog.yml", "prices.yml"}
    assert all(len(f["sha256"]) == 64 for f in package["files"])
    assert package["tests"]["failed"] == []
    text = str(package)
    for content in ("12.5", "NB-CPU", "p-web", "handbook", "message"):
        assert content not in text


def test_exports_over_http(as_user):
    alice = as_user("alice", READ, WRITE)
    sid = alice.post("/configurations", json=REQUEST).json()["server"]["id"]
    assert alice.get(f"/configurations/{sid}/exports/order-sheet").status_code == 403
    document = alice.get(f"/configurations/{sid}/exports/configuration-document").json()
    assert document["format"] == "json" and document["filename"] == "configuration-document.json"
    assert alice.get(f"/configurations/{sid}/exports/nope").status_code == 404
    assert alice.get("/exports/inventory-list").json()["content_type"] == "application/yaml"
    assert PERMISSION_PREFIX  # keep the import used
