"""Catalog-driven configuration, workflow and approval logic of the service.

Everything here goes through the one engine (``app/engine``). The service adds
what the engine deliberately does not have: persistence, identity and the
*trusted* part of an evaluation context — the frozen evaluation date, event
dates, recorded approvals and the other members of a group all come from the
database, never from the request body.

All methods are blocking (SQLAlchemy, evaluation) and are called through
``asyncio.to_thread`` by the API.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping

from sqlalchemy import select, update

from core.api import get_logger

from ..engine import CatalogError
from ..engine import workflow as wf
from ..engine.diagnostics import EvalError
from ..engine.evaluate import redact_result
from ..engine.export import filter_classified
from ..engine.expr import display
from ..engine.loader import Catalog
from ..engine.rules import RuleRunner, approval_expiry, text_of
from ..engine.timecalc import parse_instant
from ..engine.values import is_gap, to_plain
from ..model.catalog import load_files, read_directory, resolve_catalog_dir
from ..model.database import CONFIG_SCHEMA, get_session, retry_write
from ..model.models import ApprovalRecord, CatalogRelease, HistoryRecord, ServerRecord

log = get_logger("Plugin:ServerManager:Configuration")

GROUP_SCAN_LIMIT = 2000
DEFAULT_SERVER_TYPE = "server"


class ConflictError(Exception):
    """The stored state is not the one the caller worked on (HTTP 409)."""

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.details = details


class DeniedError(Exception):
    """A transition or decision is not allowed; ``reasons`` say why (HTTP 409/403)."""

    def __init__(self, message: str, reasons: list[dict], forbidden: bool = False) -> None:
        super().__init__(message)
        self.reasons = reasons
        self.forbidden = forbidden


@dataclass
class Actor:
    """The calling identity as the service sees it."""

    id: str
    allows: Callable[[str], bool] = lambda _permission: False
    core_roles: tuple[str, ...] = ()
    is_admin: bool = False
    locale: str | None = None
    roles: list[str] = field(default_factory=list)   # catalog roles, resolved per catalog

    def resolve(self, catalog: Catalog) -> "Actor":
        self.roles = wf.roles_of(catalog, self.allows, self.core_roles)
        return self


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, microsecond=0)


def _bound_columns(catalog: Catalog, product: Mapping[str, Any], values: Mapping[str, Any]) -> dict[str, Any]:
    """Inventory columns fed by fields that declare ``bind``."""
    columns: dict[str, Any] = {}
    for spec in product.get("fields") or ():
        column = spec.get("bind")
        if not column or str(spec["id"]) not in values:
            continue   # not part of this configuration: the column keeps its value
        value = values.get(str(spec["id"]))
        if isinstance(value, Mapping) and "$state" in value:
            value = None
        columns[str(column)] = value
    return columns


class ConfigurationMixin:
    """Mixed into ``ServerManagerService`` (needs ``catalog``, ``_emit``, ``_require_ready``)."""

    # ── Catalog activation ───────────────────────────────────────────────────

    def load_active_catalog(self) -> dict:
        """Activate the catalog this instance should serve (boot, peer change).

        The active database release wins; without one the configured directory
        (or the bundled demo catalog) is loaded. A failure keeps the previous
        snapshot — there is never a half-loaded catalog.
        """
        release = self._active_release() if self.is_ready else None
        try:
            if release is not None:
                self.catalog.activate_files(release["files"], {
                    "kind": "release", "hash": release["content_hash"], "version": release["version"]})
            else:
                self.catalog.activate_directory()
        except CatalogError:
            pass  # recorded in catalog.last_error; health() reports it
        return self.catalog.status()

    def _active_release(self) -> dict | None:
        try:
            with get_session() as s:
                row = s.execute(
                    select(CatalogRelease).where(CatalogRelease.active.is_(True))
                    .order_by(CatalogRelease.activated_at.desc()).limit(1)
                ).scalar_one_or_none()
                if row is None:
                    return None
                return {"files": dict(row.files or {}), "content_hash": row.content_hash, "version": row.version}
        except Exception as exc:
            log.warning(f"ServerManager: catalog releases unavailable — {exc.__class__.__name__}")
            return None

    def list_releases(self) -> list[dict]:
        self._require_ready()
        with get_session() as s:
            rows = s.execute(select(CatalogRelease).order_by(CatalogRelease.id.desc()).limit(50)).scalars().all()
            return [{"hash": r.content_hash, "catalog_id": r.catalog_id, "version": r.version, "mode": r.mode,
                     "active": bool(r.active), "note": r.note, "created_by": r.created_by,
                     "created_at": r.created_at.isoformat() if r.created_at else None,
                     "activated_at": r.activated_at.isoformat() if r.activated_at else None,
                     "files": sorted((r.files or {}).keys())} for r in rows]

    def check_catalog(self, files: Mapping[str, str] | None = None, directory: str | None = None,
                      *, run_tests: bool = True, impact: bool = True) -> dict:
        """Dry run: validate a candidate catalog, run its tests and preview the
        effect on stored configurations. Nothing is activated."""
        if files is None:
            files = read_directory(resolve_catalog_dir(directory) if directory else self.catalog.effective_dir)
        try:
            candidate = load_files(files, run_tests=False)
        except CatalogError as exc:
            return {"valid": False, "diagnostics": [d.to_dict() for d in exc.diagnostics], "tests": None, "impact": None}
        from ..engine.testing import run_catalog_tests

        report: dict[str, Any] = {
            "valid": True, "catalog": candidate.describe(),
            "diagnostics": [d.to_dict() for d in candidate.warnings()],
            "tests": run_catalog_tests(candidate) if run_tests and candidate.section("tests") else None,
            "impact": None,
        }
        if impact and self.catalog.is_loaded() and self.is_ready:
            report["impact"] = self._impact(candidate)
        return report

    def _impact(self, candidate: Catalog, limit: int = 200) -> dict:
        """What a new catalog state would change for stored configurations."""
        current = self.catalog.engine()
        future = self.catalog.engine(catalog=candidate)
        changed = []
        with get_session() as s:
            rows = s.execute(select(ServerRecord).where(ServerRecord.product_id.is_not(None))
                             .order_by(ServerRecord.id).limit(limit)).scalars().all()
            records = [r.to_dict() for r in rows]
        for record in records:
            if not current.catalog.get("products", record["product_id"]) and \
                    not candidate.get("products", record["product_id"]):
                continue
            request = self._request_for(record, None, utcnow(), catalog=current.catalog)
            comparison = current.compare(future, request)
            if comparison["differences"]:
                changed.append({"server_id": record["id"], "name": record["name"],
                                "before": comparison["before"], "after": comparison["after"],
                                "differences": comparison["differences"][:50]})
        return {"checked": len(records), "changed": changed}

    def store_release(self, files: Mapping[str, str], actor: Actor, *, activate: bool = False,
                      note: str | None = None, run_tests: bool = True) -> dict:
        """Validate a catalog and store it as an immutable release (optionally activate it)."""
        self._require_ready()
        report = self.check_catalog(files, run_tests=run_tests, impact=False)
        if not report["valid"] or (report["tests"] and not report["tests"]["ok"]):
            report["stored"] = False
            return report
        described = report["catalog"]

        def _tx() -> None:
            with get_session() as s:
                row = s.execute(select(CatalogRelease).where(
                    CatalogRelease.content_hash == described["hash"])).scalar_one_or_none()
                if row is None:
                    s.add(CatalogRelease(
                        catalog_id=described["id"], version=described["version"], mode=described["mode"],
                        content_hash=described["hash"], files=dict(files), note=note, created_by=actor.id,
                        created_at=utcnow(), active=False))
                    s.commit()

        retry_write(_tx)
        self._history(None, actor, "catalog_stored", catalog_hash=described["hash"],
                      detail={"version": described["version"], "files": sorted(files)})
        report["stored"] = True
        if activate:
            report["activation"] = self.activate_release(described["hash"], actor)
        return report

    def activate_release(self, content_hash: str, actor: Actor) -> dict:
        """Make a stored release the active catalog of every instance."""
        self._require_ready()
        with get_session() as s:
            row = s.execute(select(CatalogRelease).where(
                CatalogRelease.content_hash == content_hash)).scalar_one_or_none()
            if row is None:
                raise LookupError(f"Unknown catalog release: {content_hash}")
            files, version = dict(row.files or {}), row.version
        # Validate first, then switch the flag: a release that does not load
        # with this engine version must not become "active" in the database.
        self.catalog.activate_files(files, {"kind": "release", "hash": content_hash, "version": version})

        def _tx() -> None:
            with get_session() as s:
                s.execute(update(CatalogRelease).values(active=False))
                s.execute(update(CatalogRelease).where(CatalogRelease.content_hash == content_hash)
                          .values(active=True, activated_at=utcnow()))
                s.commit()

        retry_write(_tx)
        self._history(None, actor, "catalog_activated", catalog_hash=content_hash, detail={"version": version})
        self._emit_catalog_changed("release")
        return self.catalog.status()

    def deactivate_releases(self, actor: Actor) -> dict:
        """Return to the directory / bundled catalog (stored releases are kept)."""
        self._require_ready()

        def _tx() -> None:
            with get_session() as s:
                s.execute(update(CatalogRelease).values(active=False))
                s.commit()

        retry_write(_tx)
        self._history(None, actor, "catalog_releases_deactivated")
        status = self.load_active_catalog()
        self._emit_catalog_changed("release")
        return status

    def diagnostic_package(self) -> dict:
        """A support bundle with a declared, checkable scope.

        It contains identities, counts, hashes and diagnostics — never catalog
        values, rules, prices or stored configurations. ``contents`` lists
        exactly what is inside so the scope can be verified before sharing.
        """
        import hashlib

        from ..engine import ENGINE_CAPABILITIES, SCHEMA_VERSION

        status = self.catalog.status()
        catalog = self.catalog.active
        package: dict[str, Any] = {
            "contents": ["engine", "catalog identity", "catalog source", "section item counts",
                         "file names with content hashes", "catalog diagnostics", "catalog test summary"],
            "excluded": ["catalog values, rules and prices", "provenance and source references",
                         "stored configurations", "user names"],
            "engine": {"schema_version": SCHEMA_VERSION, "capabilities": sorted(ENGINE_CAPABILITIES)},
            "catalog": status["catalog"], "source": {"kind": status["source"].get("kind")},
            "diagnostics": [{k: d.get(k) for k in ("code", "severity", "file", "path", "line")}
                            for d in status["warnings"] + status["last_error"]],
            "sections": {}, "files": [], "tests": None,
        }
        if catalog is not None:
            package["sections"] = {name: len(items) for name, items in sorted(catalog.sections.items())
                                   if not name.startswith("_")}
            package["requires"] = list(catalog.manifest.get("requires") or ())
            try:
                files = self._active_release() if self.is_ready else None
                texts = files["files"] if files else read_directory(self.catalog.effective_dir)
                package["files"] = [{"path": name, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}
                                    for name, text in sorted(texts.items())]
            except (OSError, ValueError):
                package["files"] = []
            if catalog.section("tests"):
                report = self.catalog.run_tests()
                package["tests"] = {"total": report["total"], "passed": report["passed"],
                                    "failed": [r["id"] for r in report["results"] if not r["ok"]]}
        return package

    # ── Catalog projection for clients ───────────────────────────────────────

    def catalog_overview(self, actor: Actor) -> dict:
        """What a client needs to start: products, environments, statuses, views.

        Deliberately not the catalog itself — rules, prices, provenance and
        parameters stay on the server; forms are fetched per request.
        """
        status = self.catalog.status()
        catalog = self.catalog.active
        if catalog is None:
            return {**status, "products": [], "environments": [], "statuses": [], "views": [], "operations": [],
                    "exports": [], "roles": []}
        engine = self.catalog.engine(actor.locale)
        actor.resolve(catalog)

        def plain(section: str, keys: Iterable[str]) -> list[dict]:
            out = []
            for item in catalog.section(section).values():
                entry = {"id": str(item["id"]), "label": text_of(item.get("label"), actor.locale) or str(item["id"])}
                entry.update({k: to_plain(item[k]) for k in keys if k in item})
                out.append(entry)
            return out

        environments = []
        for env in catalog.section("environments").values():
            environments.append({"id": str(env["id"]), "label": text_of(env.get("label"), actor.locale) or str(env["id"]),
                                 "group": env.get("group"), "group_label": text_of(env.get("group_label"), actor.locale),
                                 "icon": env.get("icon"), "color": env.get("color")})
        exports = [e for e in plain("exports", ("format",))
                   if self._may_export(catalog, e["id"], actor)]
        return {
            **status,
            "products": engine.describe_products(),
            "environments": environments,
            "statuses": plain("statuses", ("color", "terminal", "initial")),
            "operations": plain("operations", ("from_states",)),
            "views": [self._view_layout(v, actor) for v in catalog.section("views").values()],
            "exports": exports,
            "roles": actor.roles,
        }

    def _view_layout(self, view: Mapping[str, Any], actor: Actor) -> dict:
        """The presentation part of a view: ids, labels, widgets — no expressions."""
        def label(item: Mapping[str, Any]) -> str:
            return text_of(item.get("label"), actor.locale) or str(item["id"])

        return {
            "id": str(view["id"]), "kind": view["kind"], "label": label(view),
            "columns": [{"id": str(c["id"]), "label": label(c), "widget": c.get("widget", "text"),
                         "width": c.get("width")} for c in view.get("columns") or ()],
            "filters": [{"id": str(f["id"]), "label": label(f)} for f in view.get("filters") or ()],
            "sections": [{"id": str(s["id"]), "label": label(s), "icon": s.get("icon")}
                         for s in view.get("sections") or ()],
        }

    def render_detail(self, server: Mapping[str, Any], actor: Actor) -> dict | None:
        """The catalog's detail view for one record: sections of label/value rows."""
        catalog = self.catalog.active
        view = next((v for v in (catalog.section("views").values() if catalog else ()) if v["kind"] == "detail"), None)
        if catalog is None or view is None:
            return None
        runner = RuleRunner(catalog, {}, {"evaluation_date": utcnow()}, locale=actor.locale)
        loc = {"row": server}
        sections = []
        for section in view.get("sections") or ():
            rows = []
            for row in section["rows"]:
                try:
                    shown = runner.condition(row.get("visible"), loc)
                    value = runner.eval(row["value"], loc)
                except EvalError:
                    continue
                if is_gap(shown) or not shown:
                    continue
                rows.append({"label": text_of(row["label"], actor.locale),
                             "value": None if is_gap(value) else display(value)})
            sections.append({"id": str(section["id"]), "icon": section.get("icon"), "rows": rows,
                             "label": text_of(section.get("label"), actor.locale) or str(section["id"])})
        return {"view": str(view["id"]), "sections": sections}

    def render_view_rows(self, servers: list[dict], actor: Actor) -> dict:
        """Evaluate the catalog's list view for stored records (columns, filters, search text)."""
        catalog = self.catalog.active
        view = next((v for v in (catalog.section("views").values() if catalog else ()) if v["kind"] == "list"), None)
        if catalog is None or view is None:
            return {"view": None, "rows": []}
        runner = RuleRunner(catalog, {}, {"evaluation_date": utcnow()}, locale=actor.locale)
        rows = []
        for server in servers:
            loc = {"row": server}

            def cell(node: Any) -> Any:
                try:
                    value = runner.eval(node, loc)
                except EvalError:
                    return None
                return None if is_gap(value) else to_plain(value)

            rows.append({
                "id": server["id"],
                "cells": {str(c["id"]): cell(c["value"]) for c in view.get("columns") or ()},
                "colors": {str(c["id"]): cell(c["color"]) for c in view.get("columns") or () if "color" in c},
                "filters": {str(f["id"]): cell(f["value"]) for f in view.get("filters") or ()},
                "search": " ".join(str(v) for v in (cell(n) for n in view.get("search") or ()) if v is not None).lower(),
            })
        return {"view": str(view["id"]), "rows": rows}

    # ── Requests and trusted context ─────────────────────────────────────────

    def _hidden_classifications(self, catalog: Catalog, actor: Actor) -> set[str]:
        """Classifications the actor may not read (declared in the manifest)."""
        if actor.is_admin:
            return set()
        mapping = catalog.manifest.get("classifications") or {}
        return {str(name) for name, roles in mapping.items() if not set(map(str, roles)) & set(actor.roles)}

    def redact(self, record: dict, actor: Actor) -> dict:
        """A record as this actor may see it: classified configuration fields removed."""
        catalog = self.catalog.active
        if catalog is None or not record.get("config") or not record.get("product_id"):
            return record
        actor.resolve(catalog)
        hidden = self._hidden_classifications(catalog, actor)
        product = catalog.get("products", record["product_id"])
        if not hidden or product is None:
            return record
        config = filter_classified(catalog, product.get("fields") or (), record["config"], hidden)
        redacted = {**record, "config": config}
        if record.get("hardware_profile") == record.get("config"):
            redacted["hardware_profile"] = config
        return redacted

    def _lifecycle_state(self, record: Mapping[str, Any] | None) -> str:
        if record is None:
            return "none"
        lifecycle = record.get("lifecycle") or {}
        if lifecycle.get("state"):
            return str(lifecycle["state"])
        if record.get("workflow_state"):
            return "none"   # still inside an order workflow, nothing is in operation yet
        return str(record.get("status") or "none")

    def _context(self, record: Mapping[str, Any] | None, actor: Actor | None, now: dt.datetime,
                 values: Mapping[str, Any], product: Mapping[str, Any] | None) -> dict:
        """The trusted evaluation context, assembled from stored data only."""
        lifecycle = (record or {}).get("lifecycle") or {}
        context: dict[str, Any] = {
            "evaluation_date": now,
            "lifecycle_state": self._lifecycle_state(record),
            "events": dict(lifecycle.get("events") or {}),
            "evidence": {name: True for name in (lifecycle.get("evidence") or {})},
            "actor": {"id": actor.id, "roles": list(actor.roles)} if actor else {},
            "approvals": self._approvals(record["id"]) if record and record.get("id") and self.is_ready else [],
        }
        groups, shared = self._groups(record, values, product)
        context["groups"] = groups
        context["shared_existing"] = shared
        return context

    def _approvals(self, server_id: int) -> list[dict]:
        with get_session() as s:
            rows = s.execute(select(ApprovalRecord).where(
                ApprovalRecord.server_id == server_id, ApprovalRecord.decision.in_(("granted", "rejected"))
            ).order_by(ApprovalRecord.id)).scalars().all()
            return [r.to_dict() for r in rows]

    def _groups(self, record: Mapping[str, Any] | None, values: Mapping[str, Any],
                product: Mapping[str, Any] | None) -> tuple[dict, list]:
        """Other configurations sharing a group value, and the shared resources they already own."""
        keys = {str(f["id"]): values.get(str(f["id"])) for f in (product or {}).get("fields") or ()
                if f.get("group_key")}
        keys = {k: v for k, v in keys.items() if isinstance(v, (str, int)) and v != ""}
        if not keys or not self.is_ready:
            return {}, []
        groups: dict[str, dict] = {str(v): {"members": []} for v in keys.values()}
        shared: list = []
        own_id = (record or {}).get("id")
        with get_session() as s:
            rows = s.execute(select(ServerRecord).where(ServerRecord.config.is_not(None))
                             .order_by(ServerRecord.id).limit(GROUP_SCAN_LIMIT)).scalars().all()
            for row in rows:
                if row.id == own_id or not isinstance(row.config, dict):
                    continue
                for field_id, group in keys.items():
                    if row.config.get(field_id) == group:
                        groups[str(group)]["members"].append({
                            "id": row.id, "name": row.name, "role": row.config.get("role"),
                            "revision": int(row.revision or 1), "values": row.config})
                        shared.extend((row.evaluation or {}).get("shared_keys") or ())
        return groups, sorted(set(shared))

    def _request_for(self, record: Mapping[str, Any], actor: Actor | None, now: dt.datetime, *,
                     values: Mapping[str, Any] | None = None, operation: str | None = None,
                     product_id: str | None = None, confirmations: Iterable[str] = (),
                     catalog: Catalog | None = None) -> dict:
        catalog = catalog or self.catalog.require()
        lifecycle = record.get("lifecycle") or {}
        product_id = product_id or record.get("product_id")
        product = catalog.get("products", product_id)
        if values is None:
            # Stored state: the inventory columns are the truth for the fields
            # bound to them (records migrated from 1.x or pushed by a source
            # have them only there).
            values = dict(record.get("config") or {})
            for spec in (product or {}).get("fields") or ():
                column, field_id = spec.get("bind"), str(spec["id"])
                if column and field_id not in values and record.get(column) not in (None, "", []):
                    values[field_id] = record[column]
        values = dict(values)
        operation = operation or self._stored_operation(catalog, record)
        return {
            "product": product_id, "operation": operation, "values": values,
            "existing": lifecycle.get("baseline"),
            "confirmations": list(confirmations or lifecycle.get("confirmations") or ()),
            "context": self._context(record, actor, now, values, product),
        }

    def _stored_operation(self, catalog: Catalog, record: Mapping[str, Any] | None) -> str | None:
        """The operation a stored configuration is in — or the next one once that operation is finished.

        An operation is finished when its path through the workflow has no step
        left (a new server that went live, an applied change, a withdrawn
        decommissioning). Opening such a server starts the first operation its
        lifecycle state allows instead of repeating the finished one.
        """
        stored = ((record or {}).get("lifecycle") or {}).get("operation")
        default = self._default_operation(catalog, record)
        if not stored:
            return default
        if record is None or default is None or str(stored) == default:
            return str(stored)
        workflow = wf.workflow_for(catalog, record.get("product_id"))
        state = record.get("workflow_state")
        if workflow is None or state is None or str(state) == str(workflow["initial"]):
            return str(stored)
        for spec in workflow.get("transitions") or ():
            if str(state) in map(str, spec["from"]) and (
                    not spec.get("operations") or str(stored) in map(str, spec["operations"])):
                return str(stored)      # the operation still has a step to take
        return default

    @staticmethod
    def _initial_status(catalog: Catalog, workflow: Mapping[str, Any] | None, statuses: list[str]) -> str:
        """Status of a new configuration: a request is not "in operation" before its workflow says so."""
        if workflow is not None:
            for status_id, status in catalog.section("statuses").items():
                if status.get("initial"):
                    return str(status_id)
        return statuses[0] if statuses else "active"

    def _default_operation(self, catalog: Catalog, record: Mapping[str, Any] | None) -> str | None:
        """The first operation that may start from the record's lifecycle state."""
        state = self._lifecycle_state(record)
        for operation in catalog.section("operations").values():
            if "from_states" not in operation or state in map(str, operation["from_states"]):
                return str(operation["id"])
        return None

    def _draft_record(self, product_id: str | None) -> dict:
        return {"id": None, "product_id": product_id, "config": {}, "lifecycle": {}, "workflow_state": None,
                "status": None}

    # ── Configurator (form / evaluate / choices) ─────────────────────────────

    def _prepare(self, payload: Mapping[str, Any], actor: Actor) -> tuple[Any, dict, dict | None]:
        catalog = self.catalog.require()
        actor.resolve(catalog)
        record = None
        if payload.get("server_id") is not None:
            self._require_ready()
            record = self._load(int(payload["server_id"]))
            if record is None:
                raise LookupError(f"Unknown server id: {payload['server_id']}")
        base = record or self._draft_record(payload.get("product"))
        request = self._request_for(
            base, actor, utcnow(), values=payload.get("values") if "values" in payload else None,
            operation=payload.get("operation"), product_id=payload.get("product") or base.get("product_id"),
            confirmations=payload.get("confirmations") or ())
        return self.catalog.engine(actor.locale, catalog), request, record

    def configurator_form(self, payload: Mapping[str, Any], actor: Actor) -> dict:
        """Resolved form + evaluation for the given (possibly partial) input."""
        engine, request, record = self._prepare(payload, actor)
        form = engine.form(request)
        form["server"] = self._summary(record)
        form["operations"] = self._operations(engine.catalog, record, request["product"], actor)
        form["evaluation"] = self._public(form["evaluation"], engine.catalog, actor)
        return form

    def configurator_evaluate(self, payload: Mapping[str, Any], actor: Actor) -> dict:
        engine, request, _record = self._prepare(payload, actor)
        return self._public(engine.evaluate(request), engine.catalog, actor)

    def configurator_normalize(self, payload: Mapping[str, Any], actor: Actor) -> dict:
        """Typed, canonical values of an input plus its structural findings."""
        engine, request, _record = self._prepare(payload, actor)
        result = engine.normalize(request)
        hidden = self._hidden_classifications(engine.catalog, actor)
        product = engine.catalog.get("products", result.get("product"))
        if hidden and product is not None:
            result["values"] = filter_classified(engine.catalog, product.get("fields") or (), result["values"], hidden)
        return result

    def configurator_diff(self, payload: Mapping[str, Any], actor: Actor) -> dict:
        """What a requested input would change compared with the stored configuration."""
        engine, request, record = self._prepare(payload, actor)
        if record is None:
            raise ValueError("A stored server (server_id) is needed to compare with.")
        after = engine.evaluate(request)
        before = engine.evaluate(self._request_for(record, actor, utcnow()))
        hidden = self._hidden_classifications(engine.catalog, actor)
        product = engine.catalog.get("products", request["product"]) or {}

        def visible(values: Any) -> Any:
            return filter_classified(engine.catalog, product.get("fields") or (), values, hidden)

        return {
            "server": self._summary(record),
            "values": engine.diff(visible(before["values"]), visible(after["values"])),
            "evaluation": engine.diff(
                {"orderable": before["orderable"], "completeness": before["completeness"],
                 "checks": {c["id"]: c["outcome"] for c in before["checks"]},
                 "items": {i["key"]: i["quantity"] for i in before["items"]},
                 "price": (before["price"] or {}).get("totals")},
                {"orderable": after["orderable"], "completeness": after["completeness"],
                 "checks": {c["id"]: c["outcome"] for c in after["checks"]},
                 "items": {i["key"]: i["quantity"] for i in after["items"]},
                 "price": (after["price"] or {}).get("totals")}),
        }

    def configurator_choices(self, payload: Mapping[str, Any], field_id: str, actor: Actor) -> dict:
        engine, request, _record = self._prepare(payload, actor)
        return engine.choices(request, field_id)

    def _public(self, evaluation: dict, catalog: Catalog, actor: Actor) -> dict:
        """An evaluation result as this actor may see it."""
        return redact_result(catalog, evaluation, self._hidden_classifications(catalog, actor))

    def _summary(self, record: Mapping[str, Any] | None) -> dict | None:
        if record is None:
            return None
        return {key: record.get(key) for key in (
            "id", "name", "revision", "workflow_state", "catalog_hash", "catalog_version", "read_only", "status")}

    def _operations(self, catalog: Catalog, record: Mapping[str, Any] | None, product_id: Any, actor: Actor) -> list[dict]:
        product = catalog.get("products", product_id) or {}
        state = self._lifecycle_state(record)
        out = []
        for operation_id in product.get("operations") or list(catalog.section("operations")):
            operation = catalog.get("operations", operation_id)
            if operation is None:
                continue
            allowed = "from_states" not in operation or state in map(str, operation["from_states"])
            out.append({"id": str(operation["id"]), "available": allowed,
                        "label": text_of(operation.get("label"), actor.locale) or str(operation["id"])})
        return out

    # ── Saving ───────────────────────────────────────────────────────────────

    def _load(self, server_id: int) -> dict | None:
        with get_session() as s:
            row = s.get(ServerRecord, server_id)
            return row.to_dict() if row else None

    def save_configuration(self, payload: Mapping[str, Any], actor: Actor, server_id: int | None = None) -> dict:
        """Create or update a configured server.

        A draft may be incomplete — the evaluation travels with the answer —
        but it is always written against the revision the caller read
        (``expected_revision``) and never past a lock of the workflow.
        """
        self._require_ready()
        catalog = self.catalog.require()
        actor.resolve(catalog)
        engine = self.catalog.engine(actor.locale, catalog)
        now = utcnow()
        record = self._load(server_id) if server_id is not None else None
        if server_id is not None and record is None:
            raise LookupError(f"Unknown server id: {server_id}")
        if record is not None:
            if record["read_only"]:
                raise ConflictError(f"'{record['name']}' is managed by '{record['source']}' and is read-only")
            expected = payload.get("expected_revision")
            if expected is None or int(expected) != record["revision"]:
                raise ConflictError(
                    "The configuration was changed by someone else since it was loaded.",
                    code="STALE_REVISION", current_revision=record["revision"])
        product_id = payload.get("product") or (record or {}).get("product_id")
        product = catalog.get("products", product_id)
        if product is None or product.get("abstract"):
            raise ValueError(f"Unknown product: {product_id}")
        base = record or self._draft_record(product_id)
        workflow = wf.workflow_for(catalog, product_id)
        lifecycle = dict(base.get("lifecycle") or {})
        operation = payload.get("operation") or self._stored_operation(catalog, record)
        restart = False
        if record is not None and workflow is not None:
            state = wf.current_state(catalog, workflow, self._instance(record), now)["state"]
            spec = wf.state_of(workflow, state) or {}
            # A new operation (for example a change of a server in operation)
            # starts the workflow again — but only an operation the catalog
            # allows from the server's lifecycle state.
            lifecycle_state = self._lifecycle_state(record)
            wanted = catalog.get("operations", operation) or {}
            starts_new = (lifecycle_state != "none" and state != str(workflow["initial"])
                          and lifecycle_state in map(str, wanted.get("from_states") or ()))
            if spec.get("editable", True) is False and not starts_new:
                raise ConflictError(f"The configuration cannot be edited in the state '{state}'.",
                                    code="NOT_EDITABLE", state=state)
            restart = starts_new
        request = self._request_for(base, actor, now, values=payload.get("values") or {}, operation=operation,
                                    product_id=product_id, confirmations=payload.get("confirmations") or ())
        if record is not None and record.get("config") and not actor.is_admin:
            # Fields the caller may not read are kept as stored, never blanked.
            hidden = self._hidden_classifications(catalog, actor)
            for spec in product.get("fields") or ():
                if str(spec.get("classification", "")) in hidden and str(spec["id"]) in record["config"]:
                    request["values"][str(spec["id"])] = record["config"][str(spec["id"])]
        evaluation = engine.evaluate(request)
        if evaluation["errors"]:
            raise ValueError("The configuration could not be evaluated: "
                             + "; ".join(e["message"] for e in evaluation["errors"][:3]))
        values = evaluation["values"]
        if record is not None:
            changed = wf.locked_changes(lifecycle.get("locked") or (), record.get("config") or {}, values)
            if changed and not restart:
                raise ConflictError("Locked fields cannot be changed: " + ", ".join(changed),
                                    code="LOCKED_FIELDS", fields=changed)
        columns = _bound_columns(catalog, product, values)
        name = columns.get("name") or (record or {}).get("name") or payload.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("A server needs a name before it can be saved.")
        lifecycle.update(operation=operation, confirmations=list(request["confirmations"]))
        if restart and workflow is not None:
            lifecycle.update(locked=[], evidence={})
        summary = self._evaluation_summary(evaluation, now)
        statuses = self.get_all_statuses()
        fields: dict[str, Any] = {
            "name": name.strip(), "product_id": str(product_id), "config": values, "config_schema": CONFIG_SCHEMA,
            "hardware_profile": values, "catalog_version": catalog.version, "catalog_hash": catalog.content_hash,
            "evaluation": summary, "lifecycle": lifecycle,
        }
        for column in ("hostname", "environment_id", "server_type", "notes", "os_type", "os_family_id",
                       "os_version_id", "service_class_id"):
            if column in columns:
                fields[column] = None if columns[column] in (None, "") else str(columns[column])
        if "tags" in columns and isinstance(columns["tags"], list):
            fields["tags"] = columns["tags"]
        if "status" in columns and columns["status"] in statuses:
            fields["status"] = columns["status"]
        if workflow is not None and (record is None or restart or not record.get("workflow_state")):
            fields["workflow_state"] = str(workflow["initial"])
            fields["workflow_entered_at"] = now

        if record is None:
            fields.setdefault("environment_id", "")
            fields.setdefault("server_type", str((product.get("attrs") or {}).get("server_type") or DEFAULT_SERVER_TYPE))
            fields["environment_id"] = fields["environment_id"] or ""
            fields["server_type"] = fields["server_type"] or DEFAULT_SERVER_TYPE
            with get_session() as s:
                row = ServerRecord(status=fields.pop("status", None) or self._initial_status(catalog, workflow, statuses),
                                   tags=fields.pop("tags", []), revision=1, created_by=actor.id, **fields)
                s.add(row)
                s.commit()
                s.refresh(row)
                saved = row.to_dict()
            self._history(saved["id"], actor, "created", revision=1, catalog_hash=catalog.content_hash,
                          detail={"product": str(product_id), "operation": operation})
            self._emit("server_manager:server_created", saved)
            self._emit_hardware(saved, None, "created")
        else:
            for column in ("environment_id", "server_type"):
                if column in fields and not fields[column]:
                    del fields[column]   # NOT NULL columns keep their value while a draft has none

            def _tx() -> bool:
                with get_session() as s:
                    result = s.execute(
                        update(ServerRecord)
                        .where(ServerRecord.id == server_id, ServerRecord.revision == record["revision"])
                        .values(revision=record["revision"] + 1, **fields))
                    s.commit()
                    return result.rowcount == 1

            if not retry_write(_tx):
                raise ConflictError("The configuration was changed by someone else since it was loaded.",
                                    code="STALE_REVISION")
            saved = self._load(server_id) or {}
            self._history(server_id, actor, "configuration_changed", revision=saved.get("revision"),
                          catalog_hash=catalog.content_hash,
                          detail={"operation": operation,
                                  "changes": [c["path"] for c in engine.diff(record.get("config") or {}, values)][:100]})
            self._after_update(record, saved, bool(record.get("writeback")))
        return {"server": self.redact(saved, actor), "evaluation": self._public(evaluation, catalog, actor)}

    def _evaluation_summary(self, evaluation: Mapping[str, Any], now: dt.datetime) -> dict:
        return {
            "at": now.isoformat(), "orderable": evaluation["orderable"], "completeness": evaluation["completeness"],
            "fingerprint": evaluation["revision"], "variant": evaluation["variant"],
            "blockers": len(evaluation["blockers"]), "summary": evaluation["summary"],
            "approvals": [{"type": a["type"], "status": a["status"]} for a in evaluation["approvals"]],
            "shared_keys": [i["share_key"] for i in evaluation["items"] if i.get("share_key")],
            "price": {"completeness": (evaluation["price"] or {}).get("completeness"),
                      "currency": (evaluation["price"] or {}).get("currency"),
                      "totals": (evaluation["price"] or {}).get("totals", [])},
        }

    def _emit_hardware(self, server: Mapping[str, Any], old: Any, action: str) -> None:
        self._emit("server_manager:hardware_changed", {
            "server_id": server["id"], "server_name": server["name"], "action": action,
            "old_profile": old, "new_profile": server.get("hardware_profile") or {},
            "environment_id": server["environment_id"], "server_type": server["server_type"],
        })

    def evaluate_stored(self, server_id: int, actor: Actor, against: str | None = None) -> dict:
        """Evaluate a stored configuration against the active catalog, or — with
        ``against`` — against the catalog state it was last checked with and
        show the differences."""
        self._require_ready()
        record = self._load(server_id)
        if record is None:
            raise LookupError(f"Unknown server id: {server_id}")
        catalog = self.catalog.require()
        actor.resolve(catalog)
        engine = self.catalog.engine(actor.locale, catalog)
        request = self._request_for(record, actor, utcnow())
        result: dict[str, Any] = {"evaluation": self._public(engine.evaluate(request), catalog, actor)}
        wanted = record.get("catalog_hash") if against == "stored" else against
        if wanted and wanted != catalog.content_hash:
            earlier = self._snapshot(wanted)
            if earlier is None:
                result["comparison"] = {"available": False, "reason": "The earlier catalog state is no longer stored."}
            else:
                result["comparison"] = {"available": True,
                                        **self.catalog.engine(actor.locale, earlier).compare(engine, request)}
        return result

    def _snapshot(self, content_hash: str) -> Catalog | None:
        cached = self.catalog.snapshot(content_hash)
        if cached is not None:
            return cached
        with get_session() as s:
            row = s.execute(select(CatalogRelease).where(
                CatalogRelease.content_hash == content_hash)).scalar_one_or_none()
            files = dict(row.files or {}) if row else None
        if files is None:
            return None
        try:
            return self.catalog.remember(load_files(files))
        except CatalogError:
            return None

    # ── Workflow ─────────────────────────────────────────────────────────────

    def _instance(self, record: Mapping[str, Any]) -> dict:
        lifecycle = record.get("lifecycle") or {}
        return {"state": record.get("workflow_state"), "entered_at": record.get("workflow_entered_at"),
                "events": dict(lifecycle.get("events") or {}), "locked": list(lifecycle.get("locked") or ()),
                "evidence": dict(lifecycle.get("evidence") or {})}

    @staticmethod
    def _evidence_names(catalog: Catalog, workflow: Mapping[str, Any], operation: Any, actor: Actor) -> list[dict]:
        """Evidence the steps of the current operation ask for, so that nobody has to guess a name."""
        names: dict[str, str] = {}
        for spec in workflow.get("transitions") or ():
            if spec.get("operations") and str(operation) not in map(str, spec["operations"]):
                continue
            for name in (spec.get("requires") or {}).get("evidence") or ():
                kind = catalog.get("approval_types", name) or {}
                names.setdefault(str(name), text_of(kind.get("label"), actor.locale) or str(name))
        return [{"name": name, "label": label} for name, label in names.items()]

    def workflow_view(self, server_id: int, actor: Actor) -> dict:
        """State, offered transitions (with reasons), approvals, deadlines and evidence of a server."""
        self._require_ready()
        record = self._load(server_id)
        if record is None:
            raise LookupError(f"Unknown server id: {server_id}")
        catalog = self.catalog.require()
        actor.resolve(catalog)
        now = utcnow()
        workflow = wf.workflow_for(catalog, record.get("product_id"))
        engine = self.catalog.engine(actor.locale, catalog)
        request = self._request_for(record, actor, now)
        evaluation = engine.evaluate(request)
        view: dict[str, Any] = {
            "server": self._summary(record), "workflow": None, "state": None, "transitions": [], "deadlines": [],
            "approvals": self._approval_view(catalog, evaluation, record, actor),
            "evidence": (record.get("lifecycle") or {}).get("evidence") or {},
            "events": (record.get("lifecycle") or {}).get("events") or {},
            "evaluation": {k: evaluation[k] for k in ("orderable", "completeness", "blockers", "revision", "catalog")},
            "roles": actor.roles,
        }
        if workflow is None:
            return view
        instance = self._instance(record)
        current = wf.current_state(catalog, workflow, instance, now)
        spec = wf.state_of(workflow, current["state"]) or {}
        view.update(
            workflow=str(workflow["id"]),
            state={"id": current["state"], "label": text_of(spec.get("label"), actor.locale) or current["state"],
                   "entered_at": current["entered_at"], "expires_at": current["expires_at"],
                   "editable": spec.get("editable", True), "final": bool(spec.get("final")),
                   "expired_from": current["expired_from"]},
            states=[{"id": str(s["id"]), "label": text_of(s.get("label"), actor.locale) or str(s["id"])}
                    for s in workflow["states"]],
            evidence_names=self._evidence_names(catalog, workflow, request.get("operation"), actor),
            transitions=wf.transitions(catalog, workflow, state=current["state"], actor_roles=actor.roles,
                                       evaluation=evaluation, instance=instance, context=request["context"],
                                       locale=actor.locale, operation=request.get("operation")),
            deadlines=wf.deadlines(catalog, workflow, instance, evaluation, request["context"], now),
            locked=instance["locked"],
        )
        return view

    def _approval_view(self, catalog: Catalog, evaluation: Mapping[str, Any], record: Mapping[str, Any],
                       actor: Actor) -> list[dict]:
        out = []
        for need in evaluation["approvals"]:
            reasons = wf.check_grant(catalog, need["type"], actor_id=actor.id, actor_roles=actor.roles,
                                     requester_id=record.get("created_by"), evidence="given")
            out.append({**need, "can_decide": not reasons,
                        "evidence_required": need["evidence"] == "required" or need["decision"] == "external_evidence"})
        return out

    def run_transition(self, server_id: int, transition_id: str, actor: Actor,
                       claimed: Mapping[str, Any] | None = None) -> dict:
        """Perform a workflow transition.

        The configuration is re-evaluated with the current catalog and the
        current stored revision immediately before the state changes, and the
        write only succeeds if neither the revision nor the state moved in
        between — check and commit cannot refer to different states.
        """
        self._require_ready()
        record = self._load(server_id)
        if record is None:
            raise LookupError(f"Unknown server id: {server_id}")
        catalog = self.catalog.require()
        actor.resolve(catalog)
        workflow = wf.workflow_for(catalog, record.get("product_id"))
        if workflow is None:
            raise DeniedError("This product has no workflow.", [{"code": "NO_WORKFLOW", "message": "No workflow."}])
        claimed = dict(claimed or {})
        if claimed.get("revision") is not None and int(claimed["revision"]) != record["revision"]:
            raise ConflictError("The configuration changed since it was checked.", code="STALE_REVISION",
                                current_revision=record["revision"])
        now = utcnow()
        instance = self._instance(record)
        current = wf.current_state(catalog, workflow, instance, now)
        if current["state"] != (record.get("workflow_state") or str(workflow["initial"])):
            instance.update(state=current["state"], entered_at=current["entered_at"])
        request = self._request_for(record, actor, now)
        evaluation = self.catalog.engine(actor.locale, catalog).evaluate(request)
        offered = wf.transitions(
            catalog, workflow, state=current["state"], actor_roles=actor.roles, evaluation=evaluation,
            instance=instance, context=request["context"], locale=actor.locale,
            claimed={"catalog_hash": claimed.get("catalog_hash")}, operation=request.get("operation"))
        chosen = next((t for t in offered if t["id"] == str(transition_id)), None)
        if chosen is None:
            raise DeniedError(f"'{transition_id}' is not available in the state '{current['state']}'.",
                              [{"code": "TRANSITION_NOT_AVAILABLE", "message": "Not available in this state."}])
        if not chosen["allowed"]:
            forbidden = [r["code"] for r in chosen["reasons"]] == ["ROLE_REQUIRED"]
            raise DeniedError(f"'{transition_id}' is not possible.", chosen["reasons"], forbidden=forbidden)
        applied = wf.apply_transition(workflow, chosen["id"], instance, now)
        lifecycle = dict(record.get("lifecycle") or {})
        lifecycle.update(events=applied["events"], locked=applied["locked"])
        fields: dict[str, Any] = {"workflow_state": applied["state"], "workflow_entered_at": now, "lifecycle": lifecycle,
                                  "evaluation": self._evaluation_summary(evaluation, now),
                                  "catalog_version": catalog.version, "catalog_hash": catalog.content_hash}
        target = applied.get("lifecycle_state")
        if target:
            lifecycle["state"] = str(target)
            if str(target) in self.get_all_statuses():
                fields["status"] = str(target)
            operation = catalog.get("operations", lifecycle.get("operation")) or {}
            if not operation.get("to_state") or str(operation.get("to_state")) != "decommissioned":
                lifecycle["baseline"] = record.get("config")
        if any(str(e) == "order_confirmed" for e in applied["events"]) and not record.get("ordered_at"):
            fields.update(ordered_by=actor.id, ordered_at=now)

        def _tx() -> bool:
            with get_session() as s:
                condition = [ServerRecord.id == server_id, ServerRecord.revision == record["revision"]]
                if record.get("workflow_state") is None:
                    condition.append(ServerRecord.workflow_state.is_(None))
                else:
                    condition.append(ServerRecord.workflow_state == record["workflow_state"])
                result = s.execute(update(ServerRecord).where(*condition).values(**fields))
                s.commit()
                return result.rowcount == 1

        if not retry_write(_tx):
            raise ConflictError("The server was changed by someone else during the transition.",
                                code="STALE_REVISION")
        saved = self._load(server_id) or {}
        self._history(server_id, actor, "transition", revision=record["revision"], catalog_hash=catalog.content_hash,
                      detail={"transition": chosen["id"], "from": current["state"], "to": applied["state"],
                              "evaluation": evaluation["revision"]})
        outputs = self._run_actions(applied["actions"], saved, actor, chosen["id"], request)
        if record.get("status") != saved.get("status"):
            self._emit("server_manager:status_changed", {
                "server_id": saved["id"], "server_name": saved["name"],
                "old_status": record.get("status"), "new_status": saved.get("status")})
        return {"server": self.redact(saved, actor), "transition": chosen["id"], "state": applied["state"],
                "outputs": outputs}

    def _run_actions(self, actions: Iterable[Mapping[str, Any]], server: Mapping[str, Any], actor: Actor,
                     transition_id: str, request: Mapping[str, Any]) -> list[dict]:
        """Execute the predefined safe actions of a transition. A failing action
        is reported; it never undoes the transition."""
        outputs = []
        for action in actions:
            kind = action["type"]
            try:
                if kind == "emit_event":
                    self._emit("server_manager:workflow_event", {
                        "name": str(action["name"]), "transition": transition_id, "server_id": server["id"],
                        "server_name": server["name"], "state": server.get("workflow_state"), "actor": actor.id})
                    outputs.append({"type": kind, "name": str(action["name"]), "ok": True})
                elif kind == "export":
                    rendered = self._render_export(str(action["export"]), server, actor, request, enforce_roles=False)
                    self._emit("server_manager:export_created", {
                        "export": rendered["export"], "format": rendered["format"], "server_id": server["id"],
                        "filename": rendered["filename"], "content": rendered["content"]})
                    outputs.append({"type": kind, "ok": True, **{k: rendered[k] for k in ("export", "format", "filename", "content")}})
                elif kind == "notify":
                    self._emit("server_manager:workflow_notification", {
                        "server_id": server["id"], "server_name": server["name"], "transition": transition_id,
                        "message": text_of(action.get("message"), actor.locale)})
                    outputs.append({"type": kind, "ok": True})
            except Exception as exc:
                log.warning(f"ServerManager: workflow action '{kind}' failed — {exc.__class__.__name__}")
                outputs.append({"type": kind, "ok": False, "error": exc.__class__.__name__})
        return outputs

    def add_evidence(self, server_id: int, name: str, reference: str, actor: Actor) -> dict:
        """Put a reference to an external proof on file (the proof itself stays outside)."""
        self._require_ready()
        record = self._load(server_id)
        if record is None:
            raise LookupError(f"Unknown server id: {server_id}")
        catalog = self.catalog.require()
        actor.resolve(catalog)
        reference = (reference or "").strip()
        if not reference:
            raise ValueError("An evidence reference is required.")
        if catalog.get("approval_types", name) is not None:
            reasons = wf.check_grant(catalog, name, actor_id=actor.id, actor_roles=actor.roles,
                                     requester_id=None, evidence=reference)
            if reasons:
                raise DeniedError("This evidence cannot be recorded by you.", reasons, forbidden=True)
        lifecycle = dict(record.get("lifecycle") or {})
        evidence = dict(lifecycle.get("evidence") or {})
        evidence[str(name)] = {"reference": reference[:500], "recorded_by": actor.id, "recorded_at": utcnow().isoformat()}
        lifecycle["evidence"] = evidence
        self._write_lifecycle(server_id, record, lifecycle)
        self._history(server_id, actor, "evidence_recorded", revision=record["revision"], detail={"evidence": str(name)})
        return self.workflow_view(server_id, actor)

    def confirm_event(self, server_id: int, event_id: str, at: Any, actor: Actor) -> dict:
        """Record the confirmed date of a lifecycle event (administrators only — the API enforces it)."""
        self._require_ready()
        record = self._load(server_id)
        if record is None:
            raise LookupError(f"Unknown server id: {server_id}")
        catalog = self.catalog.require()
        if catalog.get("events", event_id) is None:
            raise ValueError(f"Unknown event: {event_id}")
        lifecycle = dict(record.get("lifecycle") or {})
        events = dict(lifecycle.get("events") or {})
        events[str(event_id)] = {"at": to_plain(parse_instant(at)), "confirmed": True}
        lifecycle["events"] = events
        self._write_lifecycle(server_id, record, lifecycle)
        self._history(server_id, actor, "event_confirmed", revision=record["revision"], detail={"event": str(event_id)})
        return self.workflow_view(server_id, actor)

    def _write_lifecycle(self, server_id: int, record: Mapping[str, Any], lifecycle: dict) -> None:
        def _tx() -> bool:
            with get_session() as s:
                result = s.execute(update(ServerRecord).where(
                    ServerRecord.id == server_id, ServerRecord.revision == record["revision"]
                ).values(lifecycle=lifecycle))
                s.commit()
                return result.rowcount == 1

        if not retry_write(_tx):
            raise ConflictError("The server was changed by someone else.", code="STALE_REVISION")

    # ── Approvals ────────────────────────────────────────────────────────────

    def decide_approval(self, server_id: int, payload: Mapping[str, Any], actor: Actor) -> dict:
        """Record a decision for an approval the current configuration needs.

        The decision is bound to the configuration as evaluated right now: its
        fingerprint, the stored revision and the catalog state are saved with it.
        """
        self._require_ready()
        record = self._load(server_id)
        if record is None:
            raise LookupError(f"Unknown server id: {server_id}")
        catalog = self.catalog.require()
        actor.resolve(catalog)
        if payload.get("expected_revision") is not None and int(payload["expected_revision"]) != record["revision"]:
            raise ConflictError("The configuration changed since it was reviewed.", code="STALE_REVISION",
                                current_revision=record["revision"])
        decision = str(payload.get("decision") or "granted")
        if decision not in ("granted", "rejected"):
            raise ValueError("decision must be 'granted' or 'rejected'")
        now = utcnow()
        request = self._request_for(record, actor, now)
        evaluation = self.catalog.engine(actor.locale, catalog).evaluate(request)
        need = next((a for a in evaluation["approvals"] if a["type"] == str(payload.get("type"))
                     and a["subject"] == str(payload.get("subject") or a["subject"])), None)
        if need is None:
            raise DeniedError("The current configuration does not need this approval.",
                              [{"code": "APPROVAL_NOT_REQUIRED", "message": "No such open approval."}])
        reasons = wf.check_grant(catalog, need["type"], actor_id=actor.id, actor_roles=actor.roles,
                                 requester_id=record.get("created_by"), evidence=payload.get("evidence"),
                                 decision=decision)
        if reasons:
            raise DeniedError("You cannot record this decision.", reasons,
                              forbidden=any(r["code"] in ("ROLE_REQUIRED", "SELF_APPROVAL") for r in reasons))
        spec = catalog.get("approval_types", need["type"])
        expires = approval_expiry(spec, now, catalog.calendars) if decision == "granted" else None
        if expires is not None and not isinstance(expires, dt.datetime):
            expires = dt.datetime(expires.year, expires.month, expires.day)
        role = next((r for r in map(str, spec["roles"]) if r in actor.roles), None)
        with get_session() as s:
            row = ApprovalRecord(
                server_id=server_id, approval_type=need["type"], decision_kind=str(spec["decision"]),
                subject=need["subject"], fingerprint=need["fingerprint"], decision=decision, decided_by=actor.id,
                decided_role=role, decided_at=now, valid_until=expires,
                reason=(str(payload.get("reason") or "")[:2000] or None),
                evidence=(str(payload.get("evidence") or "")[:500] or None),
                config_revision=record["revision"], catalog_hash=catalog.content_hash)
            s.add(row)
            s.commit()
            s.refresh(row)
            stored = row.to_dict()
        self._history(server_id, actor, f"approval_{decision}", revision=record["revision"],
                      catalog_hash=catalog.content_hash,
                      detail={"type": need["type"], "subject": need["subject"], "approval_id": stored["id"]})
        return {"approval": stored, "workflow": self.workflow_view(server_id, actor)}

    def revoke_approval(self, server_id: int, approval_id: int, actor: Actor) -> dict:
        self._require_ready()
        catalog = self.catalog.require()
        actor.resolve(catalog)
        with get_session() as s:
            row = s.get(ApprovalRecord, approval_id)
            if row is None or row.server_id != server_id:
                raise LookupError(f"Unknown approval: {approval_id}")
            spec = catalog.get("approval_types", row.approval_type) or {"roles": ()}
            if not actor.is_admin and not set(map(str, spec["roles"])) & set(actor.roles):
                raise DeniedError("You cannot revoke this approval.",
                                  [{"code": "ROLE_REQUIRED", "message": "Missing role."}], forbidden=True)
            row.decision = "revoked"
            s.commit()
        self._history(server_id, actor, "approval_revoked", detail={"approval_id": approval_id})
        return self.workflow_view(server_id, actor)

    def list_approvals(self, server_id: int) -> list[dict]:
        self._require_ready()
        with get_session() as s:
            rows = s.execute(select(ApprovalRecord).where(ApprovalRecord.server_id == server_id)
                             .order_by(ApprovalRecord.id.desc())).scalars().all()
            return [r.to_dict() for r in rows]

    # ── History ──────────────────────────────────────────────────────────────

    def _history(self, server_id: int | None, actor: Actor | None, action: str, *, revision: int | None = None,
                 catalog_hash: str | None = None, detail: Mapping[str, Any] | None = None) -> None:
        """Append an audit entry. Details name fields and ids, never field values."""
        try:
            with get_session() as s:
                s.add(HistoryRecord(server_id=server_id, at=utcnow(), actor=actor.id if actor else None,
                                    action=action, revision=revision, catalog_hash=catalog_hash,
                                    detail=dict(detail or {})))
                s.commit()
        except Exception as exc:  # the audit trail must not break the operation it records
            log.error(f"ServerManager: could not write history entry '{action}' — {exc.__class__.__name__}")

    def history(self, server_id: int | None, limit: int = 200) -> list[dict]:
        self._require_ready()
        with get_session() as s:
            query = select(HistoryRecord).order_by(HistoryRecord.id.desc()).limit(min(int(limit), 500))
            query = query.where(HistoryRecord.server_id.is_(None) if server_id is None
                                else HistoryRecord.server_id == server_id)
            return [r.to_dict() for r in s.execute(query).scalars().all()]

    # ── Exports ──────────────────────────────────────────────────────────────

    def _may_export(self, catalog: Catalog, export_id: str, actor: Actor) -> bool:
        profile = catalog.get("exports", export_id)
        if profile is None:
            return False
        roles = set(map(str, profile.get("roles") or ()))
        return actor.is_admin or not roles or bool(roles & set(actor.roles))

    def _render_export(self, export_id: str, record: Mapping[str, Any], actor: Actor,
                       request: Mapping[str, Any] | None = None, *, enforce_roles: bool = True) -> dict:
        catalog = self.catalog.require()
        if catalog.get("exports", export_id) is None:
            raise LookupError(f"Unknown export: {export_id}")
        if enforce_roles and not self._may_export(catalog, export_id, actor):
            raise DeniedError("You may not use this export.",
                              [{"code": "ROLE_REQUIRED", "message": "Missing role."}], forbidden=True)
        engine = self.catalog.engine(actor.locale, catalog)
        request = request or self._request_for(record, actor, utcnow())
        return engine.export(export_id, request, record=self.redact(dict(record), actor),
                             excluded_classifications=self._hidden_classifications(catalog, actor))

    def export_server(self, server_id: int, export_id: str, actor: Actor) -> dict:
        self._require_ready()
        record = self._load(server_id)
        if record is None:
            raise LookupError(f"Unknown server id: {server_id}")
        self.catalog.require()
        actor.resolve(self.catalog.require())
        rendered = self._render_export(export_id, record, actor)
        self._history(server_id, actor, "exported", revision=record["revision"], detail={"export": export_id})
        return rendered

    def export_list(self, export_id: str, actor: Actor) -> dict:
        """A list export over every stored record the actor may read."""
        self._require_ready()
        catalog = self.catalog.require()
        actor.resolve(catalog)
        if catalog.get("exports", export_id) is None:
            raise LookupError(f"Unknown export: {export_id}")
        if not self._may_export(catalog, export_id, actor):
            raise DeniedError("You may not use this export.",
                              [{"code": "ROLE_REQUIRED", "message": "Missing role."}], forbidden=True)
        records = [self.redact(r, actor) for r in self.get_all_servers()]
        engine = self.catalog.engine(actor.locale, catalog)
        rendered = engine.export(export_id, {"product": None, "values": {}, "context": {"evaluation_date": utcnow()}},
                                 records=records, excluded_classifications=self._hidden_classifications(catalog, actor))
        self._history(None, actor, "exported", detail={"export": export_id, "records": len(records)})
        return rendered
