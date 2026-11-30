"""Tests of the local catalog tool ``python -m app.engine`` (called in-process through ``main``)."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from support import EXAMPLES, write_catalog

from app.engine import load_catalog
from app.engine.__main__ import main
from app.engine.expr import OPS
from app.engine.schema import SECTIONS

REPO = Path(__file__).resolve().parent.parent

PRODUCT = {"id": "p", "fields": [{"id": "cpu", "type": "integer", "required": True}]}


def mini_catalog(directory: Path, limit: int = 8, **sections) -> Path:
    sections = {"products": [PRODUCT], "rules": [{"id": "cap", "assert": {"le": ["$input.cpu", limit]},
                                                  "message": "too many"}], **sections}
    return write_catalog(directory, sections)


def put(path: Path, content) -> Path:
    path.write_text(content if isinstance(content, str) else yaml.safe_dump(content, sort_keys=False), encoding="utf-8")
    return path


@pytest.fixture()
def cli(capsys):
    def call(*argv: str):
        code = main(list(argv))
        captured = capsys.readouterr()
        return code, captured.out, captured.err
    return call


# ── check ─────────────────────────────────────────────────────────────────────


class TestCheck:
    def test_valid_catalog(self, cli):
        code, out, _ = cli("check", str(EXAMPLES))
        catalog = load_catalog(EXAMPLES)
        assert code == 0
        assert f"catalog '{catalog.id}' version {catalog.version} is valid" in out
        assert catalog.content_hash[:12] in out and "warning(s)" in out

    def test_json_output_of_a_valid_catalog(self, cli):
        code, out, _ = cli("--json", "check", str(EXAMPLES))
        data = json.loads(out)
        assert code == 0 and data["ok"] is True and data["tests"] is None
        assert data["catalog"]["id"] == load_catalog(EXAMPLES).id and len(data["catalog"]["hash"]) == 64

    def test_check_with_tests_runs_them(self, cli, tmp_path):
        tests = [{"id": "fine", "product": "p", "input": {"cpu": 2}, "expect": {"orderable": True}}]
        code, out, _ = cli("check", str(mini_catalog(tmp_path, tests=tests)), "--tests")
        assert code == 0 and "PASS  fine" in out and "FAIL" not in out and "1/1 tests passed" in out
        code, out, _ = cli("--json", "check", str(mini_catalog(tmp_path / "j", tests=tests)), "--tests")
        assert code == 0 and json.loads(out)["tests"]["passed"] == 1

    def test_check_with_failing_catalog_tests_exits_one(self, cli, tmp_path):
        tests = [{"id": "wrong-expectation", "product": "p", "input": {"cpu": 2}, "expect": {"orderable": False}}]
        directory = mini_catalog(tmp_path, tests=tests)
        code, out, _ = cli("check", str(directory), "--tests")
        assert code == 1 and "FAIL  wrong-expectation" in out and "0/1 tests passed" in out
        assert cli("check", str(directory))[0] == 0                     # without --tests the catalog itself is valid

    def test_warnings_are_listed_and_counted(self, cli, tmp_path):
        directory = mini_catalog(tmp_path)
        put(directory / "stray.yml", "units: []\n")
        code, out, _ = cli("check", str(directory))
        assert code == 0 and "WARNING UNREGISTERED_FILE stray.yml" in out and "(1 warning(s)" in out

    def test_broken_catalog_exits_one_with_readable_diagnostics(self, cli, tmp_path):
        directory = write_catalog(tmp_path, {"units": [{"id": "u", "dimension": "d"}, {"id": "u", "dimension": "d"}]})
        code, out, _ = cli("check", str(directory))
        assert code == 1
        assert re.search(r"ERROR DUPLICATE_ID all\.yml:\d+ \(units\[1\]\.id\): units id 'u' is defined twice", out)
        assert "catalog rejected: 1 error(s)" in out

    def test_broken_catalog_json(self, cli, tmp_path):
        directory = write_catalog(tmp_path, {"units": [{"id": "u"}]})
        code, out, _ = cli("--json", "check", str(directory))
        data = json.loads(out)
        assert code == 1 and data["ok"] is False
        (diag,) = data["diagnostics"]
        assert diag["code"] == "MISSING_KEY" and diag["severity"] == "error" and diag["file"] == "all.yml" and diag["line"]

    def test_all_errors_are_listed_not_just_the_first(self, cli, tmp_path):
        directory = write_catalog(tmp_path, {"units": [{"id": "u"}], "events": [{"id": "e", "bogus": 1}]})
        code, out, _ = cli("check", str(directory))
        assert code == 1 and "MISSING_KEY" in out and "UNKNOWN_KEY" in out and "2 error(s)" in out

    def test_missing_directory_and_missing_manifest(self, cli, tmp_path):
        code, out, _ = cli("check", str(tmp_path / "nowhere"))
        assert code == 1 and "DIRECTORY_MISSING" in out
        code, out, _ = cli("check", str(tmp_path))
        assert code == 1 and "MANIFEST_MISSING" in out

    def test_other_commands_refuse_a_broken_catalog_too(self, cli, tmp_path):
        directory = write_catalog(tmp_path / "bad", {"units": [{"id": "u"}]})
        request = put(tmp_path / "req.yml", {"product": "p"})
        assert cli("test", str(directory))[0] == 1
        assert cli("evaluate", str(directory), str(request))[0] == 1
        assert cli("compare", str(directory), str(directory), str(request))[0] == 1


# ── test ──────────────────────────────────────────────────────────────────────


def example_test_ids() -> list[str]:
    return sorted(load_catalog(EXAMPLES).section("tests"))


class TestTestCommand:
    def test_runs_the_catalog_tests(self, cli):
        code, out, _ = cli("test", str(EXAMPLES))
        total = len(example_test_ids())
        assert code == 0 and f"{total}/{total} tests passed" in out
        assert out.count("PASS  ") == total

    def test_json_report(self, cli):
        wanted = example_test_ids()[:3]
        code, out, _ = cli("--json", "test", str(EXAMPLES), *[a for t in wanted for a in ("--id", t)])
        report = json.loads(out)
        assert code == 0 and report["ok"] is True and report["failed"] == 0
        assert report["total"] == report["passed"] == len(report["results"]) == 3
        assert report["catalog"]["id"] == load_catalog(EXAMPLES).id
        assert {"id", "kind", "ok", "failures", "description"} <= set(report["results"][0])

    def test_id_selects_single_tests(self, cli):
        wanted = example_test_ids()[:2]
        code, out, _ = cli("test", str(EXAMPLES), "--id", wanted[0], "--id", wanted[1])
        assert code == 0 and "2/2 tests passed" in out and f"PASS  {wanted[0]}" in out and f"PASS  {wanted[1]}" in out
        assert out.count("PASS  ") == 2

    def test_unknown_test_id_is_an_error(self, cli):
        code, out, _ = cli("test", str(EXAMPLES), "--id", "no-such-test")
        assert code != 0

    def test_private_extra_test_file(self, cli, tmp_path):
        directory = mini_catalog(tmp_path / "cat")
        private = put(tmp_path / "private.yml", {"tests": [
            {"id": "private-ok", "product": "p", "input": {"cpu": 2}, "expect": {"orderable": True}},
            {"id": "private-limit", "product": "p", "input": {"cpu": 99},
             "expect": {"orderable": False, "outcomes": {"cap": "failed"}}}]})
        code, out, _ = cli("test", str(directory), "--file", str(private))
        assert code == 0 and "PASS  private-ok" in out and "PASS  private-limit" in out and "2/2 tests passed" in out

    def test_failing_private_test_exits_one_and_explains(self, cli, tmp_path):
        directory = mini_catalog(tmp_path / "cat")
        private = put(tmp_path / "private.yml", {"tests": [
            {"id": "private-wrong", "product": "p", "input": {"cpu": 2}, "expect": {"orderable": False}},
            {"id": "private-right", "product": "p", "input": {"cpu": 2}, "expect": {"orderable": True}}]})
        code, out, _ = cli("test", str(directory), "--file", str(private))
        assert code == 1 and "FAIL  private-wrong" in out and "PASS  private-right" in out
        assert "orderable: expected false, got true" in out and "1/2 tests passed" in out

    def test_id_and_file_combine(self, cli, tmp_path):
        directory = mini_catalog(tmp_path / "cat", tests=[
            {"id": "shipped", "product": "p", "input": {"cpu": 2}, "expect": {"orderable": True}}])
        private = put(tmp_path / "private.yml", {"tests": [
            {"id": "private-ok", "product": "p", "input": {"cpu": 2}, "expect": {"orderable": True}}]})
        code, out, _ = cli("test", str(directory), "--file", str(private), "--id", "private-ok")
        assert code == 0 and "1/1 tests passed" in out and "shipped" not in out

    def test_private_tests_do_not_change_the_catalog(self, cli, tmp_path):
        directory = mini_catalog(tmp_path / "cat")
        before = load_catalog(directory).content_hash
        private = put(tmp_path / "private.yml", {"tests": [
            {"id": "p1", "product": "p", "input": {"cpu": 2}, "expect": {"orderable": True}}]})
        cli("test", str(directory), "--file", str(private))
        assert load_catalog(directory).content_hash == before

    def test_a_crashing_test_is_a_failing_test_not_a_crashing_runner(self, cli, tmp_path):
        directory = mini_catalog(tmp_path / "cat")
        private = put(tmp_path / "private.yml", {"tests": [
            {"id": "weird", "kind": "workflow", "product": "p", "steps": [{"transition": "x"}], "expect": {}}]})
        code, out, _ = cli("test", str(directory), "--file", str(private))
        assert code == 1 and "FAIL  weird" in out

    def test_broken_private_test_file_is_reported_not_raised(self, cli, tmp_path):
        directory = mini_catalog(tmp_path / "cat")
        raised = {}
        for name, content in {"missing": None, "not-a-list": "tests: nope\n", "duplicate-key": "tests:\n  - id: a\n    id: b\n",
                              "no-expect": "tests:\n  - {id: t}\n"}.items():
            path = tmp_path / f"{name}.yml"
            if content is not None:
                path.write_text(content)
            try:
                code, out, _ = cli("test", str(directory), "--file", str(path))
                assert code == 1 and "ERROR" in out, name
            except Exception as exc:  # noqa: BLE001
                raised[name] = type(exc).__name__
        assert raised == {}


# ── evaluate / compare ────────────────────────────────────────────────────────


class TestEvaluateAndCompare:
    def test_evaluate_prints_the_result_as_json(self, cli, tmp_path):
        directory = mini_catalog(tmp_path / "cat")
        request = put(tmp_path / "req.yml", {"product": "p", "values": {"cpu": 4}})
        code, out, _ = cli("evaluate", str(directory), str(request))
        result = json.loads(out)
        assert code == 0 and result["orderable"] is True and result["product"] == "p" and result["values"] == {"cpu": 4}
        assert {c["id"]: c["outcome"] for c in result["checks"]}["cap"] == "passed"

    def test_evaluate_reports_problems_as_results_with_exit_code_zero(self, cli, tmp_path):
        directory = mini_catalog(tmp_path / "cat")
        request = put(tmp_path / "req.yml", {"product": "p", "values": {"cpu": 99}})
        code, out, _ = cli("evaluate", str(directory), str(request))
        result = json.loads(out)
        assert code == 0 and result["orderable"] is False and result["blockers"] == ["cap"]

    def test_evaluate_decimals_stay_exact_in_the_output(self, cli, tmp_path):
        directory = write_catalog(tmp_path / "cat", {"products": [{"id": "p", "fields": [
            {"id": "d", "type": "decimal"}]}]})
        request = put(tmp_path / "req.yml", "product: p\nvalues: {d: 0.10}\n")
        out = cli("evaluate", str(directory), str(request))[1]
        assert json.loads(out)["values"]["d"] == "0.1"

    def test_unusable_request_file_is_reported_not_raised(self, cli, tmp_path):
        directory = mini_catalog(tmp_path / "cat")
        raised = {}
        for name, content in {"missing": None, "duplicate-key": "a: 1\na: 2\n", "not-a-mapping": "- 1\n- 2\n"}.items():
            path = tmp_path / f"{name}.yml"
            if content is not None:
                path.write_text(content)
            try:
                assert cli("evaluate", str(directory), str(path))[0] == 1, name
            except Exception as exc:  # noqa: BLE001
                raised[name] = type(exc).__name__
        assert raised == {}

    def test_compare_shows_the_effect_of_a_catalog_change(self, cli, tmp_path):
        before, after = mini_catalog(tmp_path / "before", 8), mini_catalog(tmp_path / "after", 4)
        request = put(tmp_path / "req.yml", {"product": "p", "values": {"cpu": 6}})
        code, out, _ = cli("compare", str(before), str(after), str(request))
        report = json.loads(out)
        assert code == 0 and report["before"]["orderable"] is True and report["after"]["orderable"] is False
        assert report["from"]["hash"] != report["to"]["hash"]
        assert {"path": "checks.cap.outcome", "change": "changed", "before": "passed", "after": "failed"} in report["differences"]

    def test_compare_of_a_catalog_with_itself_has_no_differences(self, cli, tmp_path):
        directory = mini_catalog(tmp_path / "cat")
        request = put(tmp_path / "req.yml", {"product": "p", "values": {"cpu": 6}})
        assert json.loads(cli("compare", str(directory), str(directory), str(request))[1])["differences"] == []


# ── operators and schema ──────────────────────────────────────────────────────


class TestOperators:
    def test_reference_lists_every_registered_operator_exactly_once(self, cli):
        code, out, _ = cli("operators")
        assert code == 0 and out.startswith("# Operator reference")
        for name in OPS:
            assert len(re.findall(rf"^\| `{re.escape(name)}` \|", out, re.MULTILINE)) == 1, name

    def test_reference_is_grouped_and_tabular(self, cli):
        out = cli("operators")[1]
        for heading in ("## Logic", "## Comparison", "## Sets", "## Arithmetic", "## Dates and windows", "## Tables"):
            assert heading in out
        assert "| Operator | Arguments | Meaning | Example |" in out

    def test_reference_is_deterministic(self, cli):
        assert cli("operators")[1] == cli("operators")[1]

    def test_pipes_in_documentation_are_escaped(self, cli):
        for row in cli("operators")[1].splitlines():
            if row.startswith("| `"):
                assert len(re.split(r"(?<!\\)\|", row)) == 6, row           # 4 columns -> 5 separators


class TestSchemaCommand:
    def test_writes_json_schema_files(self, cli, tmp_path):
        target = tmp_path / "out" / "schemas"
        code, out, _ = cli("schema", str(target))
        written = [Path(line) for line in out.splitlines()]
        assert code == 0 and sorted(p.name for p in written) == [
            "catalog-file.schema.json", "expression.schema.json", "manifest.schema.json"]
        assert all(p.parent == target and p.is_file() for p in written)
        for path in written:
            document = json.loads(path.read_text(encoding="utf-8"))
            assert document["$schema"].startswith("https://json-schema.org/") and document["$id"].endswith(path.name)

    def test_expression_schema_allows_exactly_the_registered_operators(self, cli, tmp_path):
        cli("schema", str(tmp_path))
        schema = json.loads((tmp_path / "expression.schema.json").read_text(encoding="utf-8"))
        (operator_branch,) = [b for b in schema["anyOf"] if b.get("type") == "object"]
        assert set(operator_branch["propertyNames"]["enum"]) == set(OPS) | {"expr"}

    def test_catalog_file_schema_covers_every_section(self, cli, tmp_path):
        cli("schema", str(tmp_path))
        schema = json.loads((tmp_path / "catalog-file.schema.json").read_text(encoding="utf-8"))
        assert set(schema["properties"]) == set(SECTIONS) and schema["additionalProperties"] is False
        assert "field" in schema["$defs"]

    def test_manifest_schema_requires_the_essentials(self, cli, tmp_path):
        cli("schema", str(tmp_path))
        schema = json.loads((tmp_path / "manifest.schema.json").read_text(encoding="utf-8"))
        assert set(schema["required"]) == {"schema_version", "catalog", "files"}

    def test_output_is_stable_and_idempotent(self, cli, tmp_path):
        cli("schema", str(tmp_path / "a"))
        cli("schema", str(tmp_path / "b"))
        for name in ("catalog-file.schema.json", "expression.schema.json", "manifest.schema.json"):
            assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()


# ── argument handling and the module entry point ─────────────────────────────


class TestArguments:
    def test_a_command_is_required(self):
        with pytest.raises(SystemExit) as exc:
            main([])
        assert exc.value.code == 2

    def test_unknown_command(self):
        with pytest.raises(SystemExit) as exc:
            main(["frobnicate"])
        assert exc.value.code == 2

    @pytest.mark.parametrize("argv", [["check"], ["test"], ["evaluate", "x"], ["compare", "a", "b"], ["schema"]])
    def test_missing_arguments(self, argv):
        with pytest.raises(SystemExit) as exc:
            main(argv)
        assert exc.value.code == 2

    def test_python_dash_m_entry_point_sets_the_exit_code(self, tmp_path):
        env_cwd = str(REPO)
        ok = subprocess.run([sys.executable, "-m", "app.engine", "check", str(EXAMPLES)], cwd=env_cwd,
                            capture_output=True, text=True, timeout=60)
        assert ok.returncode == 0 and "is valid" in ok.stdout
        bad = subprocess.run([sys.executable, "-m", "app.engine", "check", str(tmp_path / "nothing")], cwd=env_cwd,
                             capture_output=True, text=True, timeout=60)
        assert bad.returncode == 1 and "DIRECTORY_MISSING" in bad.stdout
