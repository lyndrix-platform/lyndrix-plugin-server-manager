"""Declarative catalog tests — operators write test cases in YAML, not code.

Kinds:

* ``evaluate`` (default) — input, context and existing state → expected
  checks, derivations, order items, prices and approvals;
* ``choices`` — which values of a field are available and why not;
* ``catalog`` — apply a patch to the catalog and expect it to be (in)valid;
* ``workflow`` — walk through transitions and approvals;
* ``export`` — render an export profile and compare the output.

Tests run locally and offline (``python -m app.engine test <dir>``). Private
test files can be passed in addition to the tests shipped with a catalog.
"""
from __future__ import annotations

import json
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Mapping

import yaml

from .diagnostics import CatalogError, EvalError
from .loader import Catalog, load_catalog, thaw
from .rules import approval_expiry
from .schema import SECTIONS
from .spec import Checker
from .values import to_plain
from .yamlio import read_document
from . import workflow as wf


class _Dumper(getattr(yaml, "CSafeDumper", yaml.SafeDumper)):
    pass


_Dumper.add_representer(Decimal, lambda dumper, value: dumper.represent_scalar("tag:yaml.org,2002:float", str(value)))


def _same(expected: Any, actual: Any) -> bool:
    """Equality that treats ``12.5``, ``"12.5"`` and ``Decimal("12.50")`` alike."""
    if isinstance(expected, Mapping) and isinstance(actual, Mapping):
        return set(map(str, expected)) == set(map(str, actual)) and all(
            _same(v, actual.get(k, actual.get(str(k)))) for k, v in expected.items())
    if isinstance(expected, (list, tuple)) and isinstance(actual, (list, tuple)):
        return len(expected) == len(actual) and all(_same(e, a) for e, a in zip(expected, actual))
    if isinstance(expected, bool) or isinstance(actual, bool):
        return expected is actual
    try:
        if expected is not None and actual is not None and not isinstance(expected, (Mapping, list)):
            return Decimal(str(expected)) == Decimal(str(actual))
    except (InvalidOperation, ValueError):
        pass
    return to_plain(expected) == to_plain(actual) or str(to_plain(expected)) == str(to_plain(actual))


def _subset(expected: Any, actual: Any) -> bool:
    if isinstance(expected, Mapping):
        return isinstance(actual, Mapping) and all(
            k in actual and _subset(v, actual[k]) for k, v in expected.items())
    if isinstance(expected, (list, tuple)):
        return isinstance(actual, (list, tuple)) and len(expected) == len(actual) and all(
            _subset(e, a) for e, a in zip(expected, actual))
    return _same(expected, actual)


def _request(test: Mapping[str, Any]) -> dict:
    context = thaw(test.get("context") or {})
    return {"product": test.get("product"), "operation": test.get("operation"),
            "values": thaw(test.get("input") or {}), "existing": thaw(test.get("existing")),
            "confirmations": context.pop("confirmations", []), "context": context}


def _check_evaluation(expect: Mapping[str, Any], result: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []

    def fail(what: str, wanted: Any, got: Any) -> None:
        failures.append(f"{what}: expected {json.dumps(to_plain(wanted), default=str)}, "
                        f"got {json.dumps(to_plain(got), default=str)}")

    checks = {c["id"]: c for c in result["checks"]}
    for key in ("orderable", "completeness", "variant"):
        if key in expect and not _same(expect[key], result[key]):
            fail(key, expect[key], result[key])
    for check_id, outcome in (expect.get("outcomes") or {}).items():
        got = checks.get(str(check_id))
        if got is None:
            matching = sorted({c["outcome"] for c in result["checks"] if c.get("rule_id") == str(check_id)})
            if matching != [outcome]:
                fail(f"outcome of '{check_id}'", outcome, matching or "no such check")
        elif got["outcome"] != outcome:
            fail(f"outcome of '{check_id}'", outcome, f"{got['outcome']} ({got['code']}: {got['message']})")
    open_codes = {c["code"] for c in result["checks"] if c["outcome"] not in ("passed", "not_applicable")}
    codes = expect.get("codes") or {}
    for code in codes.get("present") or ():
        if code not in open_codes:
            fail("code present", code, sorted(open_codes))
    for code in codes.get("absent") or ():
        if code in open_codes:
            fail("code absent", code, sorted(open_codes))
    if "needs_input" in expect:
        got_paths = {n["path"] for n in result["needs_input"]}
        for path in expect["needs_input"]:
            if path not in got_paths and f"input.{path}" not in got_paths:
                fail("needs_input", path, sorted(got_paths))
    if "approvals" in expect:
        got_approvals = {a["type"]: a["status"] for a in result["approvals"]}
        if not _same(dict(expect["approvals"]), got_approvals):
            fail("approvals", expect["approvals"], got_approvals)
    for name, value in (expect.get("derived") or {}).items():
        if not _same(value, result["derived"]["values"].get(name)):
            fail(f"derived '{name}'", value, result["derived"]["values"].get(name))
    for name, value in (expect.get("values") or {}).items():
        if not _same(value, result["values"].get(name)):
            fail(f"value '{name}'", value, result["values"].get(name))
    if "options" in expect and sorted(map(str, expect["options"])) != sorted(result["derived"]["options"]["effective"]):
        fail("effective options", sorted(expect["options"]), sorted(result["derived"]["options"]["effective"]))
    if "items" in expect:
        got_items = {i["key"]: i for i in result["items"]}
        for key, wanted in expect["items"].items():
            got = got_items.get(str(key))
            if wanted is None:
                if got is not None:
                    fail(f"item '{key}'", "absent", got)
            elif got is None:
                fail(f"item '{key}'", wanted, "absent")
            elif isinstance(wanted, Mapping):
                if not _subset(wanted, got):
                    fail(f"item '{key}'", wanted, {k: got.get(k) for k in wanted})
            elif not _same(wanted, got["quantity"]):
                fail(f"quantity of item '{key}'", wanted, got["quantity"])
        if expect.get("items_exact") and set(map(str, expect["items"])) != set(got_items):
            fail("items", sorted(expect["items"]), sorted(got_items))
    if "price" in expect:
        price = result["price"] or {}
        wanted_price = expect["price"]
        if "completeness" in wanted_price and wanted_price["completeness"] != price.get("completeness"):
            fail("price completeness", wanted_price["completeness"], price.get("completeness"))
        if "price_list" in wanted_price and str(wanted_price["price_list"]) != str(price.get("price_list")):
            fail("price list", wanted_price["price_list"], price.get("price_list"))
        lines = {l["id"]: l for l in (price.get("lines") or []) + (price.get("adjustments") or [])}
        for line_id, wanted in (wanted_price.get("lines") or {}).items():
            got = lines.get(str(line_id))
            if wanted is None:
                if got is not None:
                    fail(f"price line '{line_id}'", "absent", got)
            elif got is None:
                fail(f"price line '{line_id}'", wanted, "absent")
            elif isinstance(wanted, Mapping):
                if not _subset(wanted, got):
                    fail(f"price line '{line_id}'", wanted, {k: got.get(k) for k in wanted})
            elif not _same(wanted, got.get("amount")):
                fail(f"amount of price line '{line_id}'", wanted, got.get("amount"))
        totals = {f"{t['charge']}:{t['period']}" if t["period"] else t["charge"]: t for t in price.get("totals") or []}
        for key, wanted in (wanted_price.get("totals") or {}).items():
            got = totals.get(str(key))
            if got is None or not _same(wanted, got["amount"]):
                fail(f"price total '{key}'", wanted, got["amount"] if got else "absent")
    if "errors" in expect:
        got_errors = sorted({e["code"] for e in result["errors"]})
        if sorted(expect["errors"]) != got_errors:
            fail("engine errors", sorted(expect["errors"]), got_errors)
    elif result["errors"]:
        failures.append("unexpected engine errors: " + "; ".join(f"{e['code']} {e['message']}" for e in result["errors"]))
    return failures


def patched_catalog(catalog: Catalog, patch: Iterable[Mapping[str, Any]]) -> Catalog:
    """Re-validate the catalog with a patch applied. Raises :class:`CatalogError`."""
    sections: dict[str, list] = {name: [thaw(i) for i in items] for name, items in catalog.raw.items()}
    for step in patch:
        items = sections.setdefault(str(step["section"]), [])
        target = str(step.get("id", (step.get("value") or {}).get("id")))
        index = next((i for i, item in enumerate(items) if str(item.get("id")) == target), None)
        if step["op"] == "remove":
            if index is not None:
                del items[index]
        elif step["op"] == "replace" and index is not None:
            items[index] = thaw(step["value"])
        else:
            items.append(thaw(step["value"]))
    manifest = thaw(catalog.manifest)
    manifest["files"] = [{"path": "catalog-data.yml", "sections": sorted(sections)}]
    manifest.pop("activation", None)
    with tempfile.TemporaryDirectory(prefix="catalog-test-") as tmp:
        root = Path(tmp)
        (root / "catalog.yml").write_text(yaml.dump(manifest, Dumper=_Dumper, sort_keys=False), encoding="utf-8")
        (root / "catalog-data.yml").write_text(yaml.dump(sections, Dumper=_Dumper, sort_keys=False), encoding="utf-8")
        return load_catalog(root, run_tests=False)


def _run_catalog_test(catalog: Catalog, test: Mapping[str, Any]) -> list[str]:
    expect = test["expect"]
    try:
        patched_catalog(catalog, test.get("patch") or ())
        valid, codes = True, []
    except CatalogError as exc:
        valid, codes = False, sorted({d.code for d in exc.diagnostics if d.severity == "error"})
    failures = []
    if "valid" in expect and bool(expect["valid"]) != valid:
        failures.append(f"catalog valid: expected {expect['valid']}, got {valid} ({', '.join(codes) or 'no errors'})")
    for code in expect.get("diagnostics") or ():
        if code not in codes:
            failures.append(f"diagnostic: expected {code}, got {codes or 'none'}")
    return failures


def _run_workflow_test(engine: Any, test: Mapping[str, Any]) -> list[str]:
    catalog: Catalog = engine.catalog
    workflow = wf.workflow_for(catalog, test.get("product"))
    if workflow is None:
        return [f"product '{test.get('product')}' has no workflow"]
    request = _request(test)
    instance: dict[str, Any] = {"state": str(workflow["initial"]), "entered_at": None, "events": {},
                                "locked": [], "evidence": {}, **thaw(test.get("state") or {})}
    approvals: list[dict] = list(request["context"].get("approvals") or [])
    failures: list[str] = []
    stored: dict | None = None
    for number, step in enumerate(test.get("steps") or (), start=1):
        at = step.get("at") or request["context"].get("evaluation_date")
        expect = step.get("expect") or {}
        label = f"step {number}"
        if "operation" in step:
            # A new operation on the stored configuration (for example a change
            # of a server in operation) starts the workflow again; the values
            # stored so far become the existing state the rules compare with.
            request["existing"] = dict(stored) if stored is not None else dict(request["values"])
            request["operation"] = str(step["operation"])
            instance.update(state=str(workflow["initial"]), entered_at=at, locked=[], evidence={})
        if "input" in step:
            before = request["values"]
            request["values"] = {**before, **thaw(step["input"])}
            changed = wf.locked_changes(instance["locked"], before, request["values"])
            if "locked" in expect and sorted(expect["locked"]) != sorted(changed):
                failures.append(f"{label}: locked fields changed: expected {sorted(expect['locked'])}, got {sorted(changed)}")
            if changed:
                request["values"] = before
        if "evidence" in step:
            instance["evidence"].update(thaw(step["evidence"]))
        if "events" in step:
            instance["events"].update(thaw(step["events"]))
        context = {**request["context"], "evaluation_date": at, "approvals": approvals,
                   "events": {**(request["context"].get("events") or {}), **instance["events"]}}
        now = wf.current_state(catalog, workflow, instance, at)
        if now["state"] != instance["state"]:
            instance.update(state=now["state"], entered_at=now["entered_at"])
        evaluation = engine.evaluate({**request, "context": context})
        stored = to_plain(evaluation["values"])   # what a save would store: defaults and bundle values included
        if "approve" in step:
            grant = step["approve"]
            need = next((a for a in evaluation["approvals"] if a["type"] == str(grant["type"])), None)
            reasons = wf.check_grant(catalog, str(grant["type"]), actor_id=str(grant.get("actor", "approver")),
                                     actor_roles=grant.get("roles") or (), requester_id=str(test.get("requester", "requester")),
                                     evidence=grant.get("evidence"), decision=grant.get("decision", "granted"))
            allowed = not reasons and need is not None
            if "granted" in expect and bool(expect["granted"]) != allowed:
                failures.append(f"{label}: approval granted: expected {expect['granted']}, got {allowed} "
                                f"({', '.join(r['code'] for r in reasons) or 'no open approval of this type'})")
            for code in expect.get("reasons") or ():
                if code not in [r["code"] for r in reasons]:
                    failures.append(f"{label}: expected reason {code}, got {[r['code'] for r in reasons]}")
            if allowed:
                spec = catalog.get("approval_types", grant["type"])
                approvals.append({"id": f"test-{number}", "type": need["type"], "subject": need["subject"],
                                  "fingerprint": need["fingerprint"], "decision": grant.get("decision", "granted"),
                                  "decided_by": grant.get("actor", "approver"), "decided_at": at,
                                  "valid_until": to_plain(approval_expiry(spec, at, catalog.calendars))})
            continue
        if "transition" not in step:
            if "state" in expect and str(expect["state"]) != instance["state"]:
                failures.append(f"{label}: state: expected {expect['state']}, got {instance['state']}")
            if "offered" in expect:
                offered_ids = sorted(t["id"] for t in wf.transitions(
                    catalog, workflow, state=instance["state"], actor_roles=step.get("roles") or (),
                    evaluation=evaluation, instance=instance, context=context, operation=request.get("operation")))
                if offered_ids != sorted(map(str, expect["offered"])):
                    failures.append(f"{label}: offered transitions: expected {sorted(map(str, expect['offered']))}, "
                                    f"got {offered_ids}")
            for key in ("orderable", "completeness"):
                if key in expect and expect[key] != evaluation[key]:
                    failures.append(f"{label}: {key}: expected {expect[key]}, got {evaluation[key]}")
            if "deadlines" in expect:
                got = {d["id"]: d["status"] for d in wf.deadlines(catalog, workflow, instance, evaluation, context, at)}
                if not _subset(dict(expect["deadlines"]), got):
                    failures.append(f"{label}: deadlines: expected {dict(expect['deadlines'])}, got {got}")
            continue
        offered = wf.transitions(catalog, workflow, state=instance["state"], actor_roles=step.get("roles") or (),
                                 evaluation=evaluation, instance=instance, context=context,
                                 claimed=step.get("claimed"), operation=request.get("operation"))
        chosen = next((t for t in offered if t["id"] == str(step["transition"])), None)
        allowed = bool(chosen and chosen["allowed"])
        reasons = [r["code"] for r in chosen["reasons"]] if chosen else ["TRANSITION_NOT_AVAILABLE"]
        if "allowed" in expect and bool(expect["allowed"]) != allowed:
            failures.append(f"{label}: transition '{step['transition']}' allowed: expected {expect['allowed']}, "
                            f"got {allowed} ({', '.join(reasons) or 'no reasons'})")
        for code in expect.get("reasons") or ():
            if code not in reasons:
                failures.append(f"{label}: expected reason {code}, got {reasons}")
        if allowed:
            applied = wf.apply_transition(workflow, chosen["id"], instance, at)
            instance.update({k: applied[k] for k in ("state", "entered_at", "events", "locked")})
            if applied.get("lifecycle_state"):
                request["context"]["lifecycle_state"] = applied["lifecycle_state"]
            if "actions" in expect and [a["type"] for a in applied["actions"]] != list(expect["actions"]):
                failures.append(f"{label}: actions: expected {list(expect['actions'])}, got {[a['type'] for a in applied['actions']]}")
        if "state" in expect and str(expect["state"]) != instance["state"]:
            failures.append(f"{label}: state: expected {expect['state']}, got {instance['state']}")
    return failures


def _run_export_test(engine: Any, test: Mapping[str, Any]) -> list[str]:
    expect = test["expect"]
    try:
        context = thaw(test.get("context") or {})
        rendered = engine.export(str(test["export"]), _request(test), record=context.get("record"),
                                 records=context.get("records"),
                                 excluded_classifications=context.get("excluded_classifications") or ())
    except EvalError as exc:
        return [] if expect.get("error") == exc.code else [f"export failed: {exc.code} {exc.message}"]
    failures = []
    content = rendered["content"]
    if "equals" in expect and content.strip() != str(expect["equals"]).strip():
        failures.append(f"export content differs:\n--- expected\n{str(expect['equals']).strip()}\n--- got\n{content.strip()}")
    for needle in expect.get("contains") or ():
        if str(needle) not in content:
            failures.append(f"export does not contain {needle!r}")
    for needle in expect.get("excludes") or ():
        if str(needle) in content:
            failures.append(f"export must not contain {needle!r}")
    if "data" in expect:
        data = json.loads(content) if rendered["format"] == "json" else yaml.safe_load(content)
        if not _subset(thaw(expect["data"]), data):
            failures.append(f"export data: expected (subset) {json.dumps(to_plain(expect['data']), default=str)}, "
                            f"got {json.dumps(data, default=str)}")
    return failures


def _run_choices_test(engine: Any, test: Mapping[str, Any]) -> list[str]:
    expect = test["expect"]
    result = engine.choices(_request(test), str(test["field"]))
    choices = {str(c["id"]): c for c in result["choices"]}
    failures = []
    if "available" in expect:
        got = sorted(k for k, c in choices.items() if c["available"])
        if sorted(map(str, expect["available"])) != got:
            failures.append(f"available choices: expected {sorted(map(str, expect['available']))}, got {got}")
    for choice_id, codes in (expect.get("unavailable") or {}).items():
        choice = choices.get(str(choice_id))
        if choice is None or choice["available"]:
            failures.append(f"choice '{choice_id}': expected unavailable")
            continue
        got_codes = [r["code"] for r in choice["reasons"]]
        for code in codes or ():
            if code not in got_codes:
                failures.append(f"choice '{choice_id}': expected reason {code}, got {got_codes}")
    for choice_id in expect.get("approval_required") or ():
        if not (choices.get(str(choice_id)) or {}).get("approval_required"):
            failures.append(f"choice '{choice_id}': expected approval_required")
    if "truncated" in expect and bool(result.get("truncated")) != bool(expect["truncated"]):
        failures.append(f"truncated: expected {expect['truncated']}, got {bool(result.get('truncated'))}")
    if "domain" in expect and not _subset(thaw(expect["domain"]), result.get("domain") or {}):
        failures.append(f"domain: expected {to_plain(expect['domain'])}, got {result.get('domain')}")
    return failures


def load_test_file(path: Path) -> list[dict]:
    """Read an additional (for example private) test file and validate its shape."""
    doc = read_document(path)
    tests = (doc.data or {}).get("tests") if isinstance(doc.data, dict) else None
    if not isinstance(tests, list):
        raise CatalogError([doc.diagnostic("INVALID_TYPE", "a test file needs a top-level `tests` list")])
    checker = Checker()
    for index, test in enumerate(tests):
        SECTIONS["tests"].check(test, ("tests", index), checker)
    if checker.problems:
        raise CatalogError([doc.diagnostic(code, message, where) for code, message, where in checker.problems])
    return tests


def run_catalog_tests(catalog: Catalog, extra_files: Iterable[str | Path] = (),
                      only: Iterable[str] | None = None) -> dict:
    """Run the catalog's YAML tests (plus extra files). Returns a report dict."""
    from .evaluate import Engine  # late import: avoids a cycle with the loader

    engine = Engine(catalog)
    tests: list[Mapping[str, Any]] = list(catalog.section("tests").values())
    for path in extra_files:
        tests.extend(load_test_file(Path(path)))
    wanted = set(map(str, only)) if only else None
    results = []
    for test in tests:
        test_id = str(test["id"])
        if wanted is not None and test_id not in wanted:
            continue
        kind = test.get("kind", "evaluate")
        try:
            if kind == "catalog":
                failures = _run_catalog_test(catalog, test)
            elif kind == "workflow":
                failures = _run_workflow_test(engine, test)
            elif kind == "export":
                failures = _run_export_test(engine, test)
            elif kind == "choices":
                failures = _run_choices_test(engine, test)
            else:
                failures = _check_evaluation(test["expect"], engine.evaluate(_request(test)))
        except Exception as exc:  # a crashing test is a failing test, never a crashing runner
            failures = [f"test raised {exc.__class__.__name__}: {exc}"]
        results.append({"id": test_id, "kind": kind, "ok": not failures, "failures": failures,
                        "description": str(test.get("description") or "")})
    passed = sum(1 for r in results if r["ok"])
    return {"ok": passed == len(results), "total": len(results), "passed": passed,
            "failed": len(results) - passed, "results": results, "catalog": catalog.describe()}
