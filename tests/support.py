"""Shared helpers for the test-suite: tiny synthetic catalogs and a service on SQLite."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

import yaml
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"

MANIFEST = {"schema_version": 3, "catalog": {"id": "test", "version": "1", "mode": "demo"}}


class _PlainDumper(yaml.SafeDumper):
    """No anchors/aliases for repeated Python objects — the strict reader rejects them."""

    def ignore_aliases(self, data):
        return True


def write_catalog(directory: Path, sections: Mapping[str, Any], **manifest: Any) -> Path:
    """Write a one-file catalog with the given sections and return its directory."""
    directory.mkdir(parents=True, exist_ok=True)
    document = {**MANIFEST, **manifest, "files": [{"path": "all.yml", "sections": sorted(sections)}]}
    (directory / "catalog.yml").write_text(yaml.dump(document, Dumper=_PlainDumper, sort_keys=False), encoding="utf-8")
    (directory / "all.yml").write_text(yaml.dump(dict(sections), Dumper=_PlainDumper, sort_keys=False), encoding="utf-8")
    return directory


def load(directory: Path, sections: Mapping[str, Any], **manifest: Any):
    from app.engine import load_catalog

    return load_catalog(write_catalog(directory, sections, **manifest))


def error_codes(excinfo) -> set[str]:
    return {d.code for d in excinfo.value.diagnostics if d.severity == "error"}


class FakeCtx:
    """Just enough of ModuleContext for the service: records events and secrets."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict, bool]] = []
        self.secrets: dict[str, str] = {}

    def emit(self, topic, payload, cluster=False):
        self.events.append((topic, payload, cluster))

    def set_secret(self, key, value):
        self.secrets[key] = value
        return True

    def get_secret(self, key):
        return self.secrets.get(key)

    def topics(self) -> list[str]:
        return [topic for topic, _payload, _cluster in self.events]


class Clock:
    """The service clock, frozen for a test (the demo catalog's tests never run on "today")."""

    def __init__(self) -> None:
        self.now = dt.datetime(2026, 6, 1, 10, 0, 0)

    def __call__(self) -> dt.datetime:
        return self.now


def make_service(monkeypatch, catalog_dir: Path = EXAMPLES):
    """A ServerManagerService on in-memory SQLite with ``catalog_dir`` active."""
    from app.controller import configuration
    from app.controller.service import ServerManagerService
    from app.model import database

    clock = Clock()
    monkeypatch.setattr(configuration, "utcnow", clock)

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    fake_db = SimpleNamespace(engine=engine, SessionLocal=sessionmaker(bind=engine), is_connected=True)
    monkeypatch.setattr(database, "db_instance", fake_db)
    service = ServerManagerService()
    service.set_context(FakeCtx())
    service.on_db_connected()
    service.catalog.set_dir(catalog_dir)
    service.load_active_catalog()
    assert service.catalog.is_loaded(), service.catalog.last_error
    service.clock = clock
    return service


PERMISSION_PREFIX = "plugin:lyndrix.plugin.server_manager:"
ROLE_PERMISSIONS = {
    "requester": PERMISSION_PREFIX + "api:write",
    "reviewer": PERMISSION_PREFIX + "server_manager:review",
    "capacity-manager": PERMISSION_PREFIX + "server_manager:approve",
    "order-desk": PERMISSION_PREFIX + "server_manager:order",
}


def actor(name: str, *roles: str, admin: bool = False):
    """An Actor holding exactly the platform permissions behind the given demo-catalog roles."""
    from app.controller.configuration import Actor

    granted = {ROLE_PERMISSIONS[role] for role in roles}
    return Actor(id=name, allows=lambda permission: permission in granted, is_admin=admin)


VALID_SERVER = {
    "name": "p-web-01", "environment": "nimbus:prod", "os_family": "tux", "service_class": "silver",
    "vcpu": 4, "ram": "16 GiB",
    "disks": [{"id": "sys", "tier": "standard", "size": "40 GiB", "role": "system"}],
}
