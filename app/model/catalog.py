"""Active catalog of the plugin — a thin, thread-safe holder around the engine.

The engine (``app/engine``) does all reading, validation and evaluation. This
module decides *which* catalog is active and swaps it atomically:

1. the active release stored in the shared database (cluster-wide, backed up
   with the platform);
2. otherwise a catalog directory inside the plugin root (development);
3. otherwise the bundled synthetic demo catalog under ``examples/``.

A catalog is activated as a whole or not at all: a failed reload keeps the
previous snapshot and records the diagnostics. Callers hold a reference to the
snapshot they started with, so an evaluation in flight is never affected by a
concurrent activation.
"""
from __future__ import annotations

import shutil
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Mapping

from core.api import get_logger

from ..engine import CatalogError, Diagnostic, Engine, load_catalog
from ..engine.loader import CATALOG_SUFFIXES, MANIFEST_NAMES, Catalog, find_manifest
from ..engine.testing import run_catalog_tests

log = get_logger("Plugin:ServerManager:Catalog")

_PLUGIN_ROOT = Path(__file__).parent.parent.parent
_DEFAULT_CATALOG_DIR = _PLUGIN_ROOT / "catalog"
# The operator's catalog is site-specific and never part of the repository.
# The synthetic demo catalog under examples/ IS shipped and serves a fresh
# installation until the operator activates their own.
_BUNDLED_CATALOG_DIR = _PLUGIN_ROOT / "examples"
# Directory catalogs are confined to the plugin install root: no arbitrary
# host file reads, no path traversal into attacker controlled YAML.
_CATALOG_ALLOWED_ROOT = _PLUGIN_ROOT.resolve()

MAX_RELEASE_FILES = 200
MAX_RELEASE_BYTES = 8 * 1024 * 1024
_SNAPSHOT_CACHE = 4


def has_catalog_files(directory: Path) -> bool:
    """True when ``directory`` holds a catalog manifest."""
    try:
        return find_manifest(directory) is not None
    except OSError:
        return False


def resolve_catalog_dir(raw: str | None) -> Path:
    """Validate an operator-supplied catalog path against the allowlisted root.

    Empty/None means the default ``catalog/`` directory. Raises ValueError for
    a path outside the plugin install root or a directory that does not exist.
    """
    path = (raw or "").strip()
    if not path:
        return _DEFAULT_CATALOG_DIR.resolve()
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = _PLUGIN_ROOT / candidate
    candidate = candidate.resolve()
    if candidate != _CATALOG_ALLOWED_ROOT and _CATALOG_ALLOWED_ROOT not in candidate.parents:
        raise ValueError("Catalog directory must be inside the plugin install root.")
    if not candidate.is_dir():
        raise ValueError("Catalog directory not found.")
    return candidate


def read_directory(directory: Path) -> dict[str, str]:
    """All catalog files of a directory as ``{relative path: text}``."""
    files: dict[str, str] = {}
    total = 0
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.suffix not in CATALOG_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8")
        total += len(text.encode("utf-8"))
        files[path.relative_to(directory).as_posix()] = text
        if len(files) > MAX_RELEASE_FILES or total > MAX_RELEASE_BYTES:
            raise ValueError("Catalog directory is too large to be stored as a release.")
    return files


def check_release_files(files: Mapping[str, Any]) -> None:
    """Shape and size limits of an uploaded file set. Raises ValueError."""
    if not isinstance(files, Mapping) or not files:
        raise ValueError("A release needs at least the manifest file.")
    if len(files) > MAX_RELEASE_FILES:
        raise ValueError(f"A release has at most {MAX_RELEASE_FILES} files.")
    total = 0
    for name, text in files.items():
        candidate = Path(str(name))
        if candidate.is_absolute() or ".." in candidate.parts or candidate.suffix not in CATALOG_SUFFIXES:
            raise ValueError(f"'{name}' is not an acceptable catalog file name.")
        if not isinstance(text, str):
            raise ValueError(f"'{name}' must be text.")
        total += len(text.encode("utf-8"))
    if total > MAX_RELEASE_BYTES:
        raise ValueError("The release is larger than the allowed size.")
    if not any(name in MANIFEST_NAMES for name in files):
        raise ValueError("The release has no catalog.yml manifest.")


def load_files(files: Mapping[str, str], *, run_tests: bool | None = None) -> Catalog:
    """Validate a file set in a private temporary directory. Raises CatalogError."""
    check_release_files(files)
    root = Path(tempfile.mkdtemp(prefix="sm-catalog-"))
    try:
        for name, text in files.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        return load_catalog(root, run_tests=run_tests)
    finally:
        shutil.rmtree(root, ignore_errors=True)


class CatalogStore:
    """Holds the active snapshot and a few earlier ones by content hash."""

    def __init__(self, catalog_dir: Path | None = None) -> None:
        self._dir = Path(catalog_dir) if catalog_dir else _DEFAULT_CATALOG_DIR
        self._lock = threading.Lock()
        self._active: Catalog | None = None
        self._engines: dict[tuple[str, str | None], Engine] = {}
        self._snapshots: OrderedDict[str, Catalog] = OrderedDict()
        self.source: dict[str, Any] = {"kind": "none"}
        self.last_error: list[dict] = []
        self.previous_hash: str | None = None

    # -- configuration ------------------------------------------------------------

    @property
    def catalog_dir(self) -> Path:
        return self._dir

    def set_dir(self, path: Path | str) -> None:
        self._dir = Path(path)

    @property
    def effective_dir(self) -> Path:
        """The directory a directory-based load reads: the configured one when
        it holds a manifest, the bundled demo catalog otherwise — as a whole,
        never mixed file by file."""
        return self._dir if has_catalog_files(self._dir) else _BUNDLED_CATALOG_DIR

    @property
    def using_bundled_fallback(self) -> bool:
        return self.source.get("kind") == "bundled"

    # -- activation ---------------------------------------------------------------

    def _activate(self, catalog: Catalog, source: dict[str, Any]) -> Catalog:
        with self._lock:
            if self._active is not None and self._active.content_hash != catalog.content_hash:
                self.previous_hash = self._active.content_hash
            self._active = catalog
            self._engines.clear()
            self.source = source
            self.last_error = []
            self._remember(catalog)
        log.info(f"Catalog: activated '{catalog.id}' version {catalog.version} "
                 f"(hash {catalog.content_hash[:12]}, source {source.get('kind')})")
        return catalog

    def _remember(self, catalog: Catalog) -> None:
        self._snapshots[catalog.content_hash] = catalog
        self._snapshots.move_to_end(catalog.content_hash)
        while len(self._snapshots) > _SNAPSHOT_CACHE:
            self._snapshots.popitem(last=False)

    def _failed(self, exc: CatalogError, source: dict[str, Any]) -> None:
        # Diagnostics name files, positions and codes; they are kept for the
        # administrator but catalog *content* is not written to the log.
        self.last_error = [d.to_dict() for d in exc.diagnostics]
        errors = sum(1 for d in exc.diagnostics if d.severity == "error")
        log.error(f"Catalog: activation from {source.get('kind')} rejected with {errors} error(s); "
                  "the previous catalog stays active")

    def activate_directory(self) -> Catalog:
        """(Re)load from the effective directory. Raises CatalogError; the previous snapshot stays."""
        directory = self.effective_dir
        kind = "directory" if directory == self._dir else "bundled"
        source = {"kind": kind, "dir": str(directory)}
        try:
            return self._activate(load_catalog(directory), source)
        except CatalogError as exc:
            self._failed(exc, source)
            raise

    def activate_files(self, files: Mapping[str, str], source: dict[str, Any]) -> Catalog:
        """Activate a stored release. Raises CatalogError; the previous snapshot stays."""
        try:
            return self._activate(load_files(files), source)
        except CatalogError as exc:
            self._failed(exc, source)
            raise

    # -- access -------------------------------------------------------------------

    @property
    def active(self) -> Catalog | None:
        return self._active

    def require(self) -> Catalog:
        catalog = self._active
        if catalog is None:
            raise CatalogError([Diagnostic("NO_ACTIVE_CATALOG", "no catalog is active")])
        return catalog

    def engine(self, locale: str | None = None, catalog: Catalog | None = None) -> Engine:
        """Engine for the active (or a given) snapshot; one instance per locale."""
        target = catalog or self.require()
        key = (target.content_hash, locale)
        engine = self._engines.get(key)
        if engine is None:
            engine = Engine(target, locale)
            if len(self._engines) > 16:
                self._engines.clear()
            self._engines[key] = engine
        return engine

    def snapshot(self, content_hash: str | None) -> Catalog | None:
        return self._snapshots.get(content_hash or "")

    def remember(self, catalog: Catalog) -> Catalog:
        with self._lock:
            self._remember(catalog)
        return catalog

    def is_loaded(self) -> bool:
        return self._active is not None

    def status(self) -> dict:
        catalog = self._active
        return {
            "loaded": catalog is not None,
            "source": dict(self.source),
            "catalog": catalog.describe() if catalog else None,
            "warnings": [d.to_dict() for d in catalog.warnings()] if catalog else [],
            "last_error": list(self.last_error),
            "previous_hash": self.previous_hash,
        }

    def run_tests(self) -> dict:
        return run_catalog_tests(self.require())
