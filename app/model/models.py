"""SQLAlchemy model for the Server Manager plugin."""
from __future__ import annotations

from sqlalchemy import (
    Boolean, Column, DateTime, Index, Integer, JSON, String, Text, UniqueConstraint, func,
)
from sqlalchemy.orm import DeclarativeBase


class _Base(DeclarativeBase):
    pass


class ServerRecord(_Base):
    __tablename__ = "server_manager_servers"
    # (source, external_id) is the idempotency key for servers pushed in by
    # other systems (REST ingest / event bus). Manual records keep both NULL,
    # and NULLs never collide in a unique index.
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_server_manager_source_ext"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), nullable=False)
    hostname = Column(String(255), nullable=True, index=True)
    environment_id = Column(String(64), nullable=False)
    server_type = Column(String(64), nullable=False)  # physical | vm | container
    product_id = Column(String(64), nullable=True)     # e.g. edc-standard, fce-mirrored
    service_class_id = Column(String(16), nullable=True)  # e.g. SK1..SK4
    os_family_id = Column(String(16), nullable=True)      # WIN | RHEL | CRHEL | SOL
    os_version_id = Column(String(32), nullable=True)     # e.g. win2022, rhel9
    os_type = Column(String(32), nullable=True)        # windows | linux | unix | unknown
    # active | decommissioned | ordered | provisioning
    status = Column(String(64), nullable=False, default="active")
    hardware_profile = Column(JSON, nullable=False, default=dict)
    tags = Column(JSON, nullable=False, default=list)
    notes = Column(Text, nullable=True)
    # Origin of the record: NULL = created by hand in the UI, otherwise the
    # id of the pushing system (e.g. "iac-orchestrator"). external_id is that
    # system's own stable key for the server.
    source = Column(String(64), nullable=True)
    external_id = Column(String(255), nullable=True)
    # Entity Registry UUID of the configuration item this server represents
    # (shared with monitoring, ITSM, ...). Set by the pushing source or by hand.
    ci_id = Column(String(36), nullable=True, index=True)
    # Declared by the source on push. False = the source can't persist edits,
    # so the record is read-only here. True = the source accepts edits via
    # server_manager:writeback_requested (e.g. commits them to its repo).
    writeback = Column(Boolean, nullable=False, default=False)
    # Write-back progress of the last local edit: NULL = in sync with the
    # source, "pending" = sent and awaiting the source's next push,
    # "failed" = the source reported an error (see sync_error).
    sync_state = Column(String(16), nullable=True)
    sync_error = Column(Text, nullable=True)
    # ── Catalog-driven configuration (schema 3) ──────────────────────────────
    # Typed field values as declared by the product in the catalog. This is the
    # versioned extension storage: a new catalog field never needs a new column.
    config = Column(JSON(none_as_null=True), nullable=True)
    config_schema = Column(Integer, nullable=True)   # layout version of `config`
    # Optimistic-locking counter of the configuration; every accepted write
    # increments it and must name the revision it was based on.
    revision = Column(Integer, nullable=False, default=1)
    # Catalog state the configuration was last evaluated against.
    catalog_version = Column(String(96), nullable=True)
    catalog_hash = Column(String(64), nullable=True)
    workflow_state = Column(String(64), nullable=True)
    workflow_entered_at = Column(DateTime, nullable=True)
    # {"events": {id: {at, confirmed}}, "locked": [...], "evidence": {...}}
    lifecycle = Column(JSON(none_as_null=True), nullable=True)
    # Summary of the last evaluation (orderable, completeness, shared keys, …).
    evaluation = Column(JSON(none_as_null=True), nullable=True)
    created_by = Column(String(255), nullable=True)

    @property
    def read_only(self) -> bool:
        return self.source is not None and not self.writeback
    ordered_by = Column(String(255), nullable=True)
    ordered_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=func.now())
    updated_at = Column(DateTime, nullable=False, default=func.now(), onupdate=func.now())

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "hostname": self.hostname,
            "environment_id": self.environment_id,
            "server_type": self.server_type,
            "product_id": self.product_id,
            "service_class_id": self.service_class_id,
            "os_family_id": self.os_family_id,
            "os_version_id": self.os_version_id,
            "os_type": self.os_type,
            "status": self.status,
            "hardware_profile": self.hardware_profile or {},
            "tags": self.tags or [],
            "notes": self.notes,
            "source": self.source,
            "external_id": self.external_id,
            "ci_id": self.ci_id,
            "writeback": bool(self.writeback),
            "read_only": self.read_only,
            "sync_state": self.sync_state,
            "sync_error": self.sync_error,
            "config": self.config,
            "config_schema": self.config_schema,
            "revision": int(self.revision or 1),
            "catalog_version": self.catalog_version,
            "catalog_hash": self.catalog_hash,
            "workflow_state": self.workflow_state,
            "workflow_entered_at": self.workflow_entered_at.isoformat() if self.workflow_entered_at else None,
            "lifecycle": self.lifecycle or {},
            "evaluation": self.evaluation,
            "created_by": self.created_by,
            "ordered_by": self.ordered_by,
            "ordered_at": self.ordered_at.isoformat() if self.ordered_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


# Row kinds of the maintenance read-model.
MAINT_KIND_WINDOW = "window"
MAINT_KIND_OVERRIDE = "override"
# Window rows have no override id; the unique key still needs a non-NULL value
# there (NULLs never collide in a unique index), so they carry "".
MAINT_NO_OVERRIDE = ""


class MaintenanceRecord(_Base):
    """Read-model of the maintenance-window bus contract (core API >= 1.13).

    One row per published window set ``(ci_id, source)`` and one row per
    ``(ci_id, override_id)``. Rows are keyed by the Entity-Registry ``ci_id``
    only — events for CIs that have no server record (yet) are stored too and
    joined to ``server_manager_servers.ci_id`` at read time. Nothing here is
    evaluated on write: whether a window is running is computed when read
    (``core.api.maintenance.effective_state``), so no timers are needed.
    """

    __tablename__ = "server_manager_maintenance"
    __table_args__ = (
        UniqueConstraint(
            "ci_id", "source", "kind", "override_id", name="uq_server_manager_maint_key"
        ),
        Index("ix_server_manager_maintenance_source", "source"),
        Index("ix_server_manager_maintenance_override_id", "override_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    ci_id = Column(String(36), nullable=False, index=True)
    kind = Column(String(16), nullable=False)  # window | override
    # Emitting plugin ("iac-orchestrator", "monitoring", ...). A publish with
    # replaces=true drops every window row of that source first.
    source = Column(String(64), nullable=False)
    override_id = Column(String(128), nullable=False, default=MAINT_NO_OVERRIDE)
    # kind=window: list of windows in the bus normal form ({"type": ...}).
    windows = Column(JSON, nullable=True)
    inherited_from = Column(String(32), nullable=True)  # host | stage_default | site_default
    # kind=override: active from started_at until `until`; after override_ended
    # it lingers until ended_at + linger_minutes. Naive UTC in the DB.
    until = Column(DateTime, nullable=True)
    started_at = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)
    linger_minutes = Column(Integer, nullable=True)
    reason = Column(Text, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=func.now(), onupdate=func.now())


class MaintenanceTombstone(_Base):
    """An ``override_ended`` for an override no row exists for (yet).

    Bus events are handled as concurrent tasks, so a quick deploy's "ended" can
    be committed before its "started" (also: re-delivery, an emitter on another
    instance). The tombstone carries the end time until ``expires_at``
    (= ``ended_at`` + linger); a "started" for the same ``(source, override_id)``
    arriving in that time is stored already ended. ``source`` is ``""`` when the
    "ended" named no source (matches any). Same contract as the Entity Registry.
    """

    __tablename__ = "server_manager_maintenance_tombstones"
    __table_args__ = (
        UniqueConstraint("source", "override_id", name="uq_server_manager_maint_tombstone"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    source = Column(String(64), nullable=False, default="")
    override_id = Column(String(128), nullable=False)
    ended_at = Column(DateTime, nullable=False)
    linger_minutes = Column(Integer, nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=func.now())


class CatalogRelease(_Base):
    """An immutable catalog state stored in the shared database.

    The files of a validated catalog are kept by content hash, so every cluster
    instance activates exactly the same state and an earlier state can still be
    loaded to evaluate a configuration against the catalog it was checked with.
    """

    __tablename__ = "server_manager_catalog_releases"
    __table_args__ = (
        UniqueConstraint("content_hash", name="uq_server_manager_catalog_hash"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    catalog_id = Column(String(96), nullable=False)
    version = Column(String(96), nullable=False)
    mode = Column(String(16), nullable=False)
    content_hash = Column(String(64), nullable=False)
    files = Column(JSON, nullable=False)          # {relative path: file text}
    active = Column(Boolean, nullable=False, default=False)
    note = Column(Text, nullable=True)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, nullable=False, default=func.now())
    activated_at = Column(DateTime, nullable=True)


class ApprovalRecord(_Base):
    """A recorded decision. It covers one subject of one configuration state:
    ``fingerprint`` hashes the covered field values, so a later change makes
    the approval stale instead of silently carrying it over."""

    __tablename__ = "server_manager_approvals"
    __table_args__ = (
        Index("ix_server_manager_approvals_server", "server_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    server_id = Column(Integer, nullable=False)
    approval_type = Column(String(96), nullable=False)
    decision_kind = Column(String(32), nullable=False)   # internal_decision | external_evidence | …
    subject = Column(String(255), nullable=False)        # rule / check the decision is about
    fingerprint = Column(String(64), nullable=False)     # approved scope
    decision = Column(String(16), nullable=False)        # granted | rejected | revoked
    decided_by = Column(String(255), nullable=False)
    decided_role = Column(String(96), nullable=True)
    decided_at = Column(DateTime, nullable=False)
    valid_until = Column(DateTime, nullable=True)
    reason = Column(Text, nullable=True)
    evidence = Column(Text, nullable=True)               # reference to the proof, never the proof itself
    config_revision = Column(Integer, nullable=False)
    catalog_hash = Column(String(64), nullable=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "server_id": self.server_id, "type": self.approval_type,
            "decision_kind": self.decision_kind, "subject": self.subject,
            "fingerprint": self.fingerprint, "decision": self.decision,
            "decided_by": self.decided_by, "decided_role": self.decided_role,
            "decided_at": self.decided_at.isoformat() if self.decided_at else None,
            "valid_until": self.valid_until.isoformat() if self.valid_until else None,
            "reason": self.reason, "evidence": self.evidence,
            "config_revision": self.config_revision, "catalog_hash": self.catalog_hash,
        }


class HistoryRecord(_Base):
    """Audit trail of configuration changes, transitions, approvals and catalog activations."""

    __tablename__ = "server_manager_history"
    __table_args__ = (
        Index("ix_server_manager_history_server", "server_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    server_id = Column(Integer, nullable=True)           # NULL = catalog level entry
    at = Column(DateTime, nullable=False, default=func.now())
    actor = Column(String(255), nullable=True)
    action = Column(String(64), nullable=False)
    revision = Column(Integer, nullable=True)
    catalog_hash = Column(String(64), nullable=True)
    detail = Column(JSON, nullable=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "server_id": self.server_id,
            "at": self.at.isoformat() if self.at else None, "actor": self.actor,
            "action": self.action, "revision": self.revision,
            "catalog_hash": self.catalog_hash, "detail": self.detail or {},
        }
