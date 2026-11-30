"""The shipped demo catalog, its YAML tests and the generated reference files."""
from __future__ import annotations

import json
import re
from pathlib import Path

from support import EXAMPLES

ROOT = EXAMPLES.parent


def test_demo_catalog_loads_and_its_yaml_tests_pass():
    from app.engine import load_catalog, run_catalog_tests

    catalog = load_catalog(EXAMPLES)
    assert catalog.schema_version == 3 and catalog.mode == "demo"
    report = run_catalog_tests(catalog)
    failed = {r["id"]: r["failures"] for r in report["results"] if not r["ok"]}
    assert not failed, failed
    assert report["total"] >= 70
    kinds = {r["kind"] for r in report["results"]}
    assert kinds == {"evaluate", "choices", "catalog", "workflow", "export"}


def test_demo_catalog_can_be_an_activation_gate():
    """``run_tests=True`` runs the catalog's own tests before it is activated."""
    from app.engine import load_catalog

    assert load_catalog(EXAMPLES, run_tests=True).section("tests")


def test_schema_files_are_generated_from_the_code():
    from app.engine.reference import schemas

    for name, schema in schemas().items():
        stored = json.loads((ROOT / "schemas" / "v3" / name).read_text(encoding="utf-8"))
        assert stored == json.loads(json.dumps(schema)), (
            f"{name} is stale — run: python -m app.engine schema schemas/v3")


def test_operator_reference_is_generated_from_the_registry():
    from app.engine.expr import OPS
    from app.engine.reference import operator_reference

    stored = (ROOT / "docs" / "catalog" / "operators.md").read_text(encoding="utf-8")
    assert stored.strip() == operator_reference().strip(), (
        "operators.md is stale — run: python -m app.engine operators > docs/catalog/operators.md")
    documented = set(re.findall(r"^\| `([a-z_]+)` \|", stored, flags=re.M))
    assert documented == set(OPS)
    assert all(spec.doc and spec.example for spec in OPS.values())


def test_every_operator_example_is_a_valid_expression():
    import yaml

    from app.engine.expr import OPS, check_expr

    for spec in OPS.values():
        node = yaml.safe_load(spec.example)
        problems, _references = check_expr(node, known_vars=(
            "d", "r", "n", "row", "table", "total", "item", "member", "hit", "entry"))
        assert not problems, (spec.name, problems)


def test_engine_has_no_dependency_on_the_platform():
    """The check tool and the test runner must work offline on a bare checkout."""
    for path in (ROOT / "app" / "engine").glob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(from|import)\s+(core|nicegui|fastapi|sqlalchemy|requests|httpx|urllib|socket)\b",
                             source, flags=re.M), path.name
        assert "eval(" not in source.replace("self.eval(", "").replace("runner.eval(", "").replace(
            "ev.eval(", "").replace("def eval(", "").replace(".eval(", ""), path.name
        assert "subprocess" not in source and "os.system" not in source, path.name


def test_public_files_carry_no_operator_content():
    """Examples, tests and docs are synthetic: none of the old site-specific terms."""
    forbidden = re.compile(r"\b(EDC|FCE|SK[1-4]|RHEL|CRHEL|Solaris|Xeon|VMware|Windows Server)\b")
    hits = []
    for folder in ("examples", "docs", "tests", "schemas", "app/engine"):
        for path in (ROOT / folder).rglob("*"):
            if path.suffix in (".yml", ".yaml", ".md", ".json", ".py") and path.name != "test_catalog_reference.py":
                for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                    if forbidden.search(line):
                        hits.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()[:80]}")
    assert not hits, hits
