"""Local catalog tool: ``python -m app.engine <command>``.

    check <dir>                      validate a catalog (exit 1 on errors)
    test <dir> [--file F]... [--id T]...   run the YAML catalog tests
    evaluate <dir> <request.yml>     evaluate one request and print the result
    compare <dirA> <dirB> <request.yml>    same request against two catalog states
    operators                        print the operator reference (Markdown)
    schema <outdir>                  write the JSON Schema files

Works offline and without the Lyndrix core; nothing is sent anywhere.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .diagnostics import CatalogError
from .evaluate import Engine
from .loader import load_catalog
from .reference import operator_reference, write_schemas
from .testing import run_catalog_tests
from .yamlio import read_document
from .values import to_plain


def _load(directory: str, as_json: bool, run_tests: bool | None = False):
    try:
        catalog = load_catalog(directory, run_tests=run_tests)
    except CatalogError as exc:
        if as_json:
            print(json.dumps({"ok": False, "diagnostics": [d.to_dict() for d in exc.diagnostics]}, indent=2))
        else:
            for diagnostic in exc.diagnostics:
                print(diagnostic)
            errors = sum(1 for d in exc.diagnostics if d.severity == "error")
            print(f"\ncatalog rejected: {errors} error(s)")
        return None
    return catalog


def main(argv: list[str] | None = None) -> int:
    """Run a command. Problems with input files are reported, never raised."""
    try:
        return _main(argv)
    except CatalogError as exc:
        for diagnostic in exc.diagnostics:
            print(diagnostic)
        return 1
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        print(f"error: {exc.__class__.__name__}: {exc}")
        return 1


def _request(path: str) -> dict:
    data = read_document(Path(path)).data
    if not isinstance(data, dict):
        raise ValueError(f"'{path}' must contain a mapping (product, operation, values, context)")
    return data


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.engine", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check")
    check.add_argument("directory")
    check.add_argument("--tests", action="store_true", help="also run the catalog tests")
    test = sub.add_parser("test")
    test.add_argument("directory")
    test.add_argument("--file", action="append", default=[], help="additional test file (may be private)")
    test.add_argument("--id", action="append", default=[], help="run only this test id")
    evaluate = sub.add_parser("evaluate")
    evaluate.add_argument("directory")
    evaluate.add_argument("request")
    compare = sub.add_parser("compare")
    compare.add_argument("before")
    compare.add_argument("after")
    compare.add_argument("request")
    sub.add_parser("operators")
    schema = sub.add_parser("schema")
    schema.add_argument("outdir")
    args = parser.parse_args(argv)

    if args.command == "operators":
        print(operator_reference())
        return 0
    if args.command == "schema":
        for path in write_schemas(Path(args.outdir)):
            print(path)
        return 0
    if args.command == "compare":
        before, after = _load(args.before, args.json), _load(args.after, args.json)
        if before is None or after is None:
            return 1
        request = _request(args.request)
        print(json.dumps(to_plain(Engine(before).compare(Engine(after), request)), indent=2, default=str))
        return 0
    catalog = _load(args.directory, args.json)
    if catalog is None:
        return 1
    if args.command == "check":
        warnings = catalog.warnings()
        report = run_catalog_tests(catalog) if args.tests else None
        if args.json:
            print(json.dumps({"ok": report is None or report["ok"], "catalog": catalog.describe(),
                              "diagnostics": [d.to_dict() for d in warnings], "tests": report}, indent=2))
        else:
            for diagnostic in warnings:
                print(diagnostic)
            print(f"catalog '{catalog.id}' version {catalog.version} is valid "
                  f"({len(warnings)} warning(s), hash {catalog.content_hash[:12]})")
            if report is not None:
                _print_report(report)
        return 0 if report is None or report["ok"] else 1
    if args.command == "test":
        report = run_catalog_tests(catalog, extra_files=args.file, only=args.id or None)
        unknown = sorted(set(args.id) - {r["id"] for r in report["results"]})
        if unknown:
            print(f"error: no test with id {', '.join(unknown)}")
            return 1
        if args.json:
            print(json.dumps(report, indent=2, default=str))
        else:
            _print_report(report)
        return 0 if report["ok"] else 1
    request = _request(args.request)
    print(json.dumps(to_plain(Engine(catalog).evaluate(request)), indent=2, default=str))
    return 0


def _print_report(report: dict) -> None:
    for result in report["results"]:
        print(f"{'PASS' if result['ok'] else 'FAIL'}  {result['id']}")
        for failure in result["failures"]:
            print(f"      {failure}")
    print(f"\n{report['passed']}/{report['total']} tests passed")


if __name__ == "__main__":
    sys.exit(main())
