"""Catalog engine — a pure library (PyYAML + standard library only).

Nothing in this package imports the Lyndrix core, so the local check tool and
the YAML test runner (``python -m app.engine``) work on a bare checkout and on
private operator catalogs without a running platform.

Public entry points:

* :func:`load_catalog` — read, validate and freeze a catalog directory.
* :class:`Engine` — the one evaluation service every access path uses.
* :func:`run_catalog_tests` — the declarative test runner.
"""
from __future__ import annotations

from .diagnostics import CatalogError, Diagnostic
from .loader import ENGINE_CAPABILITIES, SCHEMA_VERSION, load_catalog
from .evaluate import Engine
from .testing import run_catalog_tests

__all__ = [
    "CatalogError",
    "Diagnostic",
    "ENGINE_CAPABILITIES",
    "Engine",
    "SCHEMA_VERSION",
    "load_catalog",
    "run_catalog_tests",
]
