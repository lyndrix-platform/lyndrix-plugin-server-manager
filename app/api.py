"""REST API for Server Manager.

A single router is mounted by core under
``/api/plugins/lyndrix.plugin.server_manager/`` via ``ctx.register_routes()``.
The registry enforces authentication for every route automatically; we
additionally require ``api:read`` on reads and ``api:write`` on the manual CRUD.
The ingest routes (acting as a source system) and the catalog controls need the
custom ``server_manager:ingest`` / ``server_manager:admin`` permissions, because
the core hands ``api:write`` to every ordinary user.

Who may run a workflow transition or record an approval is decided per
*catalog role* inside the service; a catalog maps its roles to platform
permissions, it cannot invent access.

Every access path — the React UI, external callers, ingest and the catalog's
own YAML tests — goes through the same engine (``app/engine``) via the
``ServerManagerService`` singleton. ``ServerRecord.to_dict()`` is the JSON shape
returned for servers; ``config`` holds the catalog-declared field values
(fields of a classification the caller may not read are removed).
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, Query
from pydantic import BaseModel, ConfigDict, Field

from core.api import ApiIdentity, require_permission

from .controller.configuration import Actor, ConflictError, DeniedError
from .controller.service import ServerManagerService, ServerReadOnlyError
from .engine import CatalogError
from .engine.diagnostics import EvalError
from .model.catalog import read_directory, resolve_catalog_dir

# Plugin-scoped permission ids. Gating routes on the fully-qualified
# plugin:<id>:api:* (rather than bare api:read/api:write) makes the manifest's
# scoped viewer/operator roles actually unlock routes, while global api:read/
# api:write holders keep working via the core's one-directional fallback.
PLUGIN_ID = "lyndrix.plugin.server_manager"
PERM_READ = f"plugin:{PLUGIN_ID}:api:read"
PERM_WRITE = f"plugin:{PLUGIN_ID}:api:write"
# The core grants every plugin's api:read to INT_VIEWER and api:write to
# INT_USER with no opt-out, so "api:write" means "every ordinary user".
# Operator-level actions are therefore gated by custom permissions (declared in
# the manifest, mapped to INT_ADMIN) whose names do not end in :api:read/:api:write
# and are thus matched exactly — never satisfied by a baseline or global grant.
#   ingest — push/remove servers as a source system (REST ingest routes)
#   admin  — re-home / reload the cluster-wide catalog, ingest as ANY source
PERM_INGEST = f"plugin:{PLUGIN_ID}:server_manager:ingest"
PERM_ADMIN = f"plugin:{PLUGIN_ID}:server_manager:admin"

# ── Payloads ───────────────────────────────────────────────────────────────────

class ServerCreatePayload(BaseModel):
    name: str
    hostname: Optional[str] = None
    environment_id: str
    server_type: str
    product_id: Optional[str] = None
    service_class_id: Optional[str] = None
    os_type: Optional[str] = None
    os_family_id: Optional[str] = None
    os_version_id: Optional[str] = None
    status: Optional[str] = None
    hardware_profile: Dict[str, Any] = Field(default_factory=dict)
    tags: List[str] = Field(default_factory=list)
    notes: Optional[str] = None
    ci_id: Optional[str] = Field(default=None, min_length=36, max_length=36)


class ServerUpdatePayload(BaseModel):
    # Every field optional — only fields actually supplied are applied (PATCH).
    model_config = ConfigDict(extra="ignore")

    name: Optional[str] = None
    hostname: Optional[str] = None
    environment_id: Optional[str] = None
    server_type: Optional[str] = None
    product_id: Optional[str] = None
    service_class_id: Optional[str] = None
    os_type: Optional[str] = None
    os_family_id: Optional[str] = None
    os_version_id: Optional[str] = None
    status: Optional[str] = None
    hardware_profile: Optional[Dict[str, Any]] = None
    tags: Optional[List[str]] = None
    notes: Optional[str] = None
    ci_id: Optional[str] = Field(default=None, min_length=36, max_length=36)


class ExternalServerBody(ServerUpdatePayload):
    """Server fields a source system may push (key comes from elsewhere).

    ``writeback`` tells the Server Manager whether the source can persist
    edits made here (True → editable, changes go out as
    server_manager:writeback_requested; False/unset on create → read-only).
    """

    writeback: Optional[bool] = None


class ExternalServerPayload(ExternalServerBody):
    """A server pushed in by another system (IaC SSoT, CMDB, ...).

    Upsert semantics keyed by (source, external_id): name/environment_id/
    server_type are required only when the server does not exist yet; on
    later pushes only the supplied fields are applied.
    """

    source: str = Field(min_length=1, max_length=64)
    external_id: str = Field(min_length=1, max_length=255)


class ImportPayload(BaseModel):
    servers: List[ExternalServerPayload] = Field(max_length=1000)


class CatalogPathPayload(BaseModel):
    # Empty / null path resets to the default catalog directory.
    path: Optional[str] = None


class ConfiguratorPayload(BaseModel):
    """Input of the configurator endpoints.

    Only user input travels here. The evaluation date, event dates, approvals,
    group members and the actor are added by the service from stored data —
    a request cannot claim them.
    """

    model_config = ConfigDict(extra="forbid")

    product: Optional[str] = Field(default=None, max_length=96)
    operation: Optional[str] = Field(default=None, max_length=96)
    values: Dict[str, Any] = Field(default_factory=dict)
    confirmations: List[str] = Field(default_factory=list, max_length=100)
    server_id: Optional[int] = None


class SavePayload(ConfiguratorPayload):
    # Revision the edit is based on; mandatory when updating an existing server.
    expected_revision: Optional[int] = None


class TransitionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # What the caller looked at when deciding; a mismatch is refused.
    revision: Optional[int] = None
    catalog_hash: Optional[str] = Field(default=None, max_length=64)


class ApprovalPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(max_length=96)
    subject: Optional[str] = Field(default=None, max_length=255)
    decision: str = Field(default="granted", pattern="^(granted|rejected)$")
    reason: Optional[str] = Field(default=None, max_length=2000)
    evidence: Optional[str] = Field(default=None, max_length=500)
    expected_revision: Optional[int] = None


class EvidencePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=96)
    reference: str = Field(min_length=1, max_length=500)


class EventPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: str = Field(max_length=96)
    at: str = Field(max_length=40)


class ReleasePayload(BaseModel):
    """A catalog as files (relative path → text) to validate, store and optionally activate."""

    model_config = ConfigDict(extra="forbid")

    files: Optional[Dict[str, str]] = None
    directory: Optional[str] = None      # import a directory inside the plugin root instead
    activate: bool = False
    note: Optional[str] = Field(default=None, max_length=2000)
    run_tests: bool = True


def actor_of(identity: ApiIdentity, locale: Optional[str] = None) -> Actor:
    """The service-level view of the caller. Catalog roles are resolved by the
    service against the active catalog through ``identity.allows`` — a catalog
    can only map its roles to permissions the platform really granted."""
    return Actor(
        id=str(getattr(identity, "username", "") or "system"),
        allows=identity.allows,
        core_roles=tuple(getattr(identity, "roles", None) or ()),
        is_admin=bool(getattr(identity, "is_system", False)) or identity.allows(PERM_ADMIN),
        locale=locale,
    )


# ── Ingest ownership ───────────────────────────────────────────────────────────

def source_denied_reason(identity: ApiIdentity, source: str) -> Optional[str]:
    """Why ``identity`` may not act as ingest ``source`` — ``None`` when it may.

    A record's ``source`` is its owner: only the owner may update or delete it
    and decide about ``writeback`` (read-only vs. editable here). On the bus
    the emitting plugin states its source; over REST the source is derived from
    the caller instead of being freely choosable: a holder of the ingest
    permission can only act as the source named like its own account (a sync
    job runs under a service account / API key of that name). The master
    system key and holders of the admin permission may act for any source
    (migrations, cleaning up after a retired source).
    """
    if getattr(identity, "is_system", False) or identity.allows(PERM_ADMIN):
        return None
    own = (getattr(identity, "username", "") or "").strip()
    if own and own == (source or "").strip():
        return None
    return (
        f"'{own or 'this account'}' may only ingest as source '{own}' — records of "
        f"source '{source}' belong to that source (acting for another source "
        f"requires {PERM_ADMIN})"
    )


def _require_source(identity: ApiIdentity, source: str) -> None:
    reason = source_denied_reason(identity, source)
    if reason:
        raise HTTPException(status_code=403, detail=reason)


# ── Router ──────────────────────────────────────────────────────────────────────

def build_plugin_router(service: ServerManagerService) -> APIRouter:
    """The single Server Manager router — core mounts it at /api/plugins/<id>/.

    Every handler performs blocking work (synchronous SQLAlchemy sessions and
    YAML catalog file reads) off the event loop via ``asyncio.to_thread`` so the
    shared NiceGUI/FastAPI loop is never stalled under concurrent load.
    """
    router = APIRouter(tags=["Server Manager"])

    def _ensure_ready() -> None:
        """Short-circuit DB-backed routes to a retryable 503 during boot/reconnect."""
        if not service.is_ready:
            raise HTTPException(
                status_code=503,
                detail="Server Manager database not ready — retry shortly.",
            )

    # ── Servers (CRUD) ─────────────────────────────────────────────────────────
    @router.get("/servers")
    async def list_servers(
        in_maintenance: Optional[bool] = None,
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        """Every server carries ``maintenance`` (read-model for records with a
        ``ci_id``, ``null`` otherwise); ``?in_maintenance=true`` keeps only the
        servers whose maintenance state is active right now."""
        _ensure_ready()
        actor = actor_of(identity)

        def _run() -> dict:
            servers = [service.redact(s, actor) for s in service.get_all_servers(in_maintenance=in_maintenance)]
            # `view` carries the cells of the catalog's list view, evaluated here.
            return {"servers": servers, "view": service.render_view_rows(servers, actor)}

        return await asyncio.to_thread(_run)

    @router.get("/servers/{server_id}")
    async def get_server(
        server_id: int,
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        _ensure_ready()
        server = await asyncio.to_thread(service.get_server, server_id)
        if server is None:
            raise HTTPException(status_code=404, detail=f"Unknown server id: {server_id}")
        actor = actor_of(identity)

        def _run() -> dict:
            visible = service.redact(server, actor)
            return {"server": visible, "view": service.render_detail(visible, actor)}

        return await asyncio.to_thread(_run)

    @router.post("/servers")
    async def create_server(
        payload: ServerCreatePayload,
        identity: ApiIdentity = Depends(require_permission(PERM_WRITE)),
    ):
        _ensure_ready()
        try:
            server = await asyncio.to_thread(service.create_server, payload.model_dump())
            return {"server": server}
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=f"Missing field: {exc}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.patch("/servers/{server_id}")
    async def update_server(
        server_id: int,
        payload: ServerUpdatePayload,
        identity: ApiIdentity = Depends(require_permission(PERM_WRITE)),
    ):
        _ensure_ready()
        data = payload.model_dump(exclude_unset=True)
        try:
            server = await asyncio.to_thread(service.update_server, server_id, data)
        except ServerReadOnlyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if server is None:
            raise HTTPException(status_code=404, detail=f"Unknown server id: {server_id}")
        return {"server": server}

    @router.delete("/servers/{server_id}")
    async def delete_server(
        server_id: int,
        identity: ApiIdentity = Depends(require_permission(PERM_WRITE)),
    ):
        _ensure_ready()
        try:
            deleted = await asyncio.to_thread(service.delete_server, server_id)
        except ServerReadOnlyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Unknown server id: {server_id}")
        return {"ok": True}

    # ── Ingest (external systems) ──────────────────────────────────────────────
    # Idempotent push API for other systems; keyed by (source, external_id) so
    # a sync job can re-send its whole inventory every run without duplicates.
    # Gated by the custom ingest permission (not api:write — see PERM_INGEST)
    # and bound to the caller's own source (source_denied_reason): an ordinary
    # user can neither push as "iac-orchestrator" to make its read-only records
    # editable, nor re-point their ci_id, nor delete them.
    async def _upsert(data: Dict[str, Any]) -> Dict[str, Any]:
        try:
            server, created = await asyncio.to_thread(service.upsert_external_server, data)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"server": server, "created": created}

    @router.put("/servers/external/{source}/{external_id}")
    async def upsert_external_server(
        source: str,
        external_id: str,
        payload: ExternalServerBody,  # source/external_id come from the path
        identity: ApiIdentity = Depends(require_permission(PERM_INGEST)),
    ):
        _require_source(identity, source)
        _ensure_ready()
        data = payload.model_dump(exclude_unset=True)
        return await _upsert({**data, "source": source, "external_id": external_id})

    @router.delete("/servers/external/{source}/{external_id}")
    async def delete_external_server(
        source: str,
        external_id: str,
        identity: ApiIdentity = Depends(require_permission(PERM_INGEST)),
    ):
        _require_source(identity, source)
        _ensure_ready()
        if not await asyncio.to_thread(service.remove_external_server, source, external_id):
            raise HTTPException(
                status_code=404, detail=f"Unknown external server: {source}/{external_id}"
            )
        return {"ok": True}

    @router.post("/servers/import")
    async def import_servers(
        payload: ImportPayload,
        identity: ApiIdentity = Depends(require_permission(PERM_INGEST)),
    ):
        """Batch upsert. Each item is applied independently; failures are
        reported per item instead of aborting the whole import — including
        items whose ``source`` the caller may not act for."""
        _ensure_ready()
        results: List[Dict[str, Any]] = []
        for item in payload.servers:
            data = item.model_dump(exclude_unset=True)
            key = {"source": item.source, "external_id": item.external_id}
            denied = source_denied_reason(identity, item.source)
            if denied:
                results.append({**key, "ok": False, "error": denied})
                continue
            try:
                server, created = await asyncio.to_thread(service.upsert_external_server, data)
                results.append({**key, "ok": True, "created": created, "id": server["id"]})
            except (ValueError, LookupError) as exc:
                results.append({**key, "ok": False, "error": str(exc)})
        return {
            "results": results,
            "created": sum(1 for r in results if r.get("created")),
            "updated": sum(1 for r in results if r["ok"] and not r.get("created")),
            "failed": sum(1 for r in results if not r["ok"]),
        }

    # ── Maintenance windows (core API >= 1.13, read-model) ─────────────────────
    @router.get("/maintenance/{ci_id}")
    async def get_maintenance(
        ci_id: str = PathParam(min_length=1, max_length=36),
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        """Full maintenance read-model of one configuration item: effective state
        (``active``, ``until``, ``source``, ``next_start``, ``note``), the window
        sets per emitting source and the live overrides, plus ``server_ids`` of
        the records carrying this ``ci_id``. A CI nobody published anything for
        is simply "not in maintenance" (200, empty lists)."""
        _ensure_ready()
        return await asyncio.to_thread(service.get_maintenance, ci_id)

    # ── Statuses / Stats ───────────────────────────────────────────────────────
    @router.get("/statuses")
    async def list_statuses(identity: ApiIdentity = Depends(require_permission(PERM_READ))):
        return {"statuses": await asyncio.to_thread(service.get_all_statuses)}

    @router.get("/stats")
    async def stats(identity: ApiIdentity = Depends(require_permission(PERM_READ))):
        _ensure_ready()
        return await asyncio.to_thread(service.get_stats)

    # ── Catalog ────────────────────────────────────────────────────────────────
    # The overview is a projection for clients: products, environments,
    # statuses and views. Rules, prices and provenance stay on the server, and
    # the diagnostics of a rejected catalog are only shown to administrators.
    def _guard(exc: Exception) -> HTTPException:
        """Map service errors to HTTP — one place, one meaning per status code."""
        if isinstance(exc, CatalogError):
            return HTTPException(status_code=422, detail={
                "message": "The catalog is not valid.",
                "diagnostics": [d.to_dict() for d in exc.diagnostics]})
        if isinstance(exc, ConflictError):
            return HTTPException(status_code=409, detail={"message": str(exc), **exc.details})
        if isinstance(exc, DeniedError):
            return HTTPException(status_code=403 if exc.forbidden else 409,
                                 detail={"message": str(exc), "reasons": exc.reasons})
        if isinstance(exc, ServerReadOnlyError):
            return HTTPException(status_code=409, detail=str(exc))
        if isinstance(exc, LookupError):
            return HTTPException(status_code=404, detail=str(exc))
        if isinstance(exc, EvalError):
            return HTTPException(status_code=422, detail={"message": exc.message, "code": exc.code})
        if isinstance(exc, ValueError):
            return HTTPException(status_code=400, detail=str(exc))
        raise exc

    async def _call(fn, *args, **kwargs):
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        except (CatalogError, ConflictError, DeniedError, ServerReadOnlyError, LookupError, EvalError, ValueError) as exc:
            raise _guard(exc) from exc

    @router.get("/catalog")
    async def get_catalog(
        locale: Optional[str] = Query(default=None, max_length=16),
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        overview = await _call(service.catalog_overview, actor_of(identity, locale))
        manage = identity.allows(PERM_ADMIN)
        if not manage:
            overview.pop("last_error", None)
            overview.pop("warnings", None)
            overview["source"] = {"kind": (overview.get("source") or {}).get("kind")}
        return {**overview, "can_manage": manage}

    # Reload, re-homing and releases change the catalog of EVERY instance and
    # user (persisted, broadcast cluster-wide) → admin permission.
    @router.post("/catalog/reload")
    async def reload_catalog(identity: ApiIdentity = Depends(require_permission(PERM_ADMIN))):
        await _call(service.reload_catalog)
        return {**await _call(service.catalog_overview, actor_of(identity)), "can_manage": True}

    @router.post("/catalog/path")
    async def set_catalog_path(
        payload: CatalogPathPayload,
        identity: ApiIdentity = Depends(require_permission(PERM_ADMIN)),
    ):
        await _call(service.apply_catalog_dir, payload.path)
        return {**await _call(service.catalog_overview, actor_of(identity)), "can_manage": True}

    @router.post("/catalog/check")
    async def check_catalog(
        payload: ReleasePayload,
        identity: ApiIdentity = Depends(require_permission(PERM_ADMIN)),
    ):
        """Dry run: validate a candidate, run its tests, preview the effect on
        stored configurations. Nothing is stored or activated."""
        return await _call(service.check_catalog, payload.files, payload.directory, run_tests=payload.run_tests)

    @router.get("/catalog/tests")
    async def run_catalog_tests(identity: ApiIdentity = Depends(require_permission(PERM_ADMIN))):
        return await _call(service.catalog.run_tests)

    @router.get("/catalog/diagnostics")
    async def catalog_diagnostics(identity: ApiIdentity = Depends(require_permission(PERM_ADMIN))):
        """Support bundle with a declared scope: identities, counts, hashes and
        diagnostics — no catalog content (see ``contents`` / ``excluded``)."""
        return await _call(service.diagnostic_package)

    @router.get("/catalog/releases")
    async def list_releases(identity: ApiIdentity = Depends(require_permission(PERM_ADMIN))):
        _ensure_ready()
        return {"releases": await _call(service.list_releases)}

    @router.post("/catalog/releases")
    async def store_release(
        payload: ReleasePayload,
        identity: ApiIdentity = Depends(require_permission(PERM_ADMIN)),
    ):
        """Validate a catalog and store it as an immutable release in the shared
        database; ``activate`` makes it the catalog of every instance."""
        _ensure_ready()

        def _run() -> dict:
            files = payload.files
            if files is None:
                files = read_directory(resolve_catalog_dir(payload.directory))
            return service.store_release(files, actor_of(identity), activate=payload.activate,
                                         note=payload.note, run_tests=payload.run_tests)

        report = await _call(_run)
        if not report.get("stored"):
            raise HTTPException(status_code=422, detail={"message": "The catalog was not stored.", **report})
        return report

    @router.post("/catalog/releases/{content_hash}/activate")
    async def activate_release(
        content_hash: str = PathParam(min_length=8, max_length=64),
        identity: ApiIdentity = Depends(require_permission(PERM_ADMIN)),
    ):
        _ensure_ready()
        return await _call(service.activate_release, content_hash, actor_of(identity))

    @router.post("/catalog/releases/deactivate")
    async def deactivate_releases(identity: ApiIdentity = Depends(require_permission(PERM_ADMIN))):
        _ensure_ready()
        return await _call(service.deactivate_releases, actor_of(identity))

    @router.get("/catalog/history")
    async def catalog_history(identity: ApiIdentity = Depends(require_permission(PERM_ADMIN))):
        _ensure_ready()
        return {"history": await _call(service.history, None)}

    # ── Configurator ───────────────────────────────────────────────────────────
    # One engine behind all three: the form (layout + field states + choices),
    # the evaluation and the choices of a single field. They read only — a
    # draft does not exist until it is saved.
    @router.post("/configurator/form")
    async def configurator_form(
        payload: ConfiguratorPayload,
        locale: Optional[str] = Query(default=None, max_length=16),
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        return await _call(service.configurator_form, payload.model_dump(exclude_unset=True), actor_of(identity, locale))

    @router.post("/configurator/evaluate")
    async def configurator_evaluate(
        payload: ConfiguratorPayload,
        locale: Optional[str] = Query(default=None, max_length=16),
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        return await _call(service.configurator_evaluate, payload.model_dump(exclude_unset=True),
                           actor_of(identity, locale))

    @router.post("/configurator/normalize")
    async def configurator_normalize(
        payload: ConfiguratorPayload,
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        return await _call(service.configurator_normalize, payload.model_dump(exclude_unset=True), actor_of(identity))

    @router.post("/configurator/diff")
    async def configurator_diff(
        payload: ConfiguratorPayload,
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        """Compare the given input with the stored configuration of ``server_id``."""
        _ensure_ready()
        return await _call(service.configurator_diff, payload.model_dump(exclude_unset=True), actor_of(identity))

    @router.post("/configurator/choices/{field_id}")
    async def configurator_choices(
        payload: ConfiguratorPayload,
        field_id: str = PathParam(min_length=1, max_length=96),
        locale: Optional[str] = Query(default=None, max_length=16),
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        return await _call(service.configurator_choices, payload.model_dump(exclude_unset=True), field_id,
                           actor_of(identity, locale))

    @router.post("/configurations")
    async def create_configuration(
        payload: SavePayload,
        identity: ApiIdentity = Depends(require_permission(PERM_WRITE)),
    ):
        _ensure_ready()
        return await _call(service.save_configuration, payload.model_dump(exclude_unset=True), actor_of(identity))

    @router.put("/configurations/{server_id}")
    async def update_configuration(
        server_id: int,
        payload: SavePayload,
        identity: ApiIdentity = Depends(require_permission(PERM_WRITE)),
    ):
        _ensure_ready()
        return await _call(service.save_configuration, payload.model_dump(exclude_unset=True), actor_of(identity),
                           server_id)

    @router.get("/configurations/{server_id}/evaluation")
    async def stored_evaluation(
        server_id: int,
        against: Optional[str] = Query(default=None, max_length=64),
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        """Evaluate a stored configuration against the active catalog;
        ``against=stored`` also compares with the catalog state it was last
        checked with."""
        _ensure_ready()
        return await _call(service.evaluate_stored, server_id, actor_of(identity), against)

    # ── Workflow, approvals, evidence ──────────────────────────────────────────
    # api:write opens the routes; who may perform a transition or record a
    # decision is decided per catalog role inside the service.
    @router.get("/configurations/{server_id}/workflow")
    async def get_workflow(
        server_id: int,
        locale: Optional[str] = Query(default=None, max_length=16),
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        _ensure_ready()
        return await _call(service.workflow_view, server_id, actor_of(identity, locale))

    @router.post("/configurations/{server_id}/transitions/{transition_id}")
    async def run_transition(
        server_id: int,
        payload: TransitionPayload,
        transition_id: str = PathParam(min_length=1, max_length=96),
        identity: ApiIdentity = Depends(require_permission(PERM_WRITE)),
    ):
        _ensure_ready()
        return await _call(service.run_transition, server_id, transition_id, actor_of(identity),
                           payload.model_dump(exclude_unset=True))

    @router.get("/configurations/{server_id}/approvals")
    async def list_approvals(
        server_id: int,
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        _ensure_ready()
        return {"approvals": await _call(service.list_approvals, server_id)}

    @router.post("/configurations/{server_id}/approvals")
    async def decide_approval(
        server_id: int,
        payload: ApprovalPayload,
        identity: ApiIdentity = Depends(require_permission(PERM_WRITE)),
    ):
        _ensure_ready()
        return await _call(service.decide_approval, server_id, payload.model_dump(exclude_unset=True),
                           actor_of(identity))

    @router.delete("/configurations/{server_id}/approvals/{approval_id}")
    async def revoke_approval(
        server_id: int,
        approval_id: int,
        identity: ApiIdentity = Depends(require_permission(PERM_WRITE)),
    ):
        _ensure_ready()
        return await _call(service.revoke_approval, server_id, approval_id, actor_of(identity))

    @router.post("/configurations/{server_id}/evidence")
    async def add_evidence(
        server_id: int,
        payload: EvidencePayload,
        identity: ApiIdentity = Depends(require_permission(PERM_WRITE)),
    ):
        _ensure_ready()
        return await _call(service.add_evidence, server_id, payload.name, payload.reference, actor_of(identity))

    @router.post("/configurations/{server_id}/events")
    async def confirm_event(
        server_id: int,
        payload: EventPayload,
        identity: ApiIdentity = Depends(require_permission(PERM_ADMIN)),
    ):
        """Record the confirmed date of a lifecycle event by hand (normally a
        transition records it). Administrators only."""
        _ensure_ready()
        return await _call(service.confirm_event, server_id, payload.event, payload.at, actor_of(identity))

    @router.get("/configurations/{server_id}/history")
    async def get_history(
        server_id: int,
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        _ensure_ready()
        return {"history": await _call(service.history, server_id)}

    # ── Exports ────────────────────────────────────────────────────────────────
    @router.get("/configurations/{server_id}/exports/{export_id}")
    async def export_server(
        server_id: int,
        export_id: str = PathParam(min_length=1, max_length=96),
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        _ensure_ready()
        return await _call(service.export_server, server_id, export_id, actor_of(identity))

    @router.get("/exports/{export_id}")
    async def export_list(
        export_id: str = PathParam(min_length=1, max_length=96),
        identity: ApiIdentity = Depends(require_permission(PERM_READ)),
    ):
        _ensure_ready()
        return await _call(service.export_list, export_id, actor_of(identity))

    return router
