"""Unit tests of the strict YAML reader and the catalog loader (structure, semantics, immutability)."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Mapping

import pytest
import yaml
from support import MANIFEST, error_codes, load

from app.engine import ENGINE_CAPABILITIES, CatalogError, load_catalog
from app.engine.loader import FrozenDict, thaw
from app.engine.yamlio import (
    MAX_DEPTH, MAX_FILE_BYTES, MAX_NODES, parse_yaml, read_document,
)


# ── helpers ───────────────────────────────────────────────────────────────────


def put(directory: Path, relative: str, content: Any) -> None:
    path = directory / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else yaml.safe_dump(content, sort_keys=False),
                    encoding="utf-8")


def build(directory: Path, files: Mapping[str, Any], entries: list[dict] | None = None,
          manifest: Mapping[str, Any] | None = None) -> Path:
    """Write ``files`` (path -> mapping or raw text) plus a manifest registering them."""
    for relative, content in files.items():
        put(directory, relative, content)
    if entries is None:
        entries = [{"path": relative, "sections": sorted(content) if isinstance(content, Mapping) else []}
                   for relative, content in files.items()]
    put(directory, "catalog.yml", {**MANIFEST, **(manifest or {}), "files": entries})
    return directory


def diagnostics(directory: Path) -> list:
    with pytest.raises(CatalogError) as excinfo:
        load_catalog(directory)
    return list(excinfo.value.diagnostics)


def codes_of(directory: Path) -> set[str]:
    return {d.code for d in diagnostics(directory) if d.severity == "error"}


def product(pid: str = "p", **extra: Any) -> dict:
    return {"id": pid, "fields": [{"id": "x", "type": "integer"}], **extra}


# ── strict YAML ───────────────────────────────────────────────────────────────


class TestStrictYaml:
    def test_duplicate_key_is_an_error_with_its_line(self):
        with pytest.raises(CatalogError) as exc:
            parse_yaml("a: 1\nb: 2\na: 3\n", "f.yml")
        (diag,) = exc.value.diagnostics
        assert (diag.code, diag.file, diag.line, diag.path) == ("DUPLICATE_KEY", "f.yml", 3, "a")

    def test_duplicate_key_in_a_nested_mapping(self):
        with pytest.raises(CatalogError) as exc:
            parse_yaml("outer:\n  inner:\n    k: 1\n    k: 2\n")
        assert exc.value.diagnostics[0].path == "outer.inner.k" and exc.value.diagnostics[0].line == 4

    def test_duplicate_key_in_a_list_item(self):
        with pytest.raises(CatalogError) as exc:
            parse_yaml("items:\n  - id: a\n    id: b\n")
        assert exc.value.diagnostics[0].code == "DUPLICATE_KEY"

    @pytest.mark.parametrize("text", ["a: &x 1\nb: *x\n", "a: &x 1\n", "a: [*x]\n", "a: !!str &y z\n"])
    def test_anchors_and_aliases_are_rejected(self, text):
        with pytest.raises(CatalogError) as exc:
            parse_yaml(text)
        assert exc.value.diagnostics[0].code == "YAML_ALIAS" and exc.value.diagnostics[0].line == 1

    def test_ampersand_and_star_in_text_are_fine(self):
        assert parse_yaml("msg: 'a & b * c'\nz: x*y\nq: \"&x *y\"\n").data == {
            "msg": "a & b * c", "z": "x*y", "q": "&x *y"}

    def test_merge_key_is_rejected(self):
        with pytest.raises(CatalogError) as exc:
            parse_yaml("d:\n  <<: {x: 1}\n")
        assert exc.value.diagnostics[0].code == "YAML_MERGE_KEY" and exc.value.diagnostics[0].line == 2

    def test_non_scalar_keys_are_rejected(self):
        with pytest.raises(CatalogError) as exc:
            parse_yaml("? [1, 2]\n: x\n")
        assert exc.value.diagnostics[0].code == "YAML_KEY_TYPE"

    def test_non_integer_numbers_are_decimals_never_floats(self):
        data = parse_yaml("a: 1.10\nb: 2\nc: -0.5\nd: 1.5e3\n").data
        assert str(data["a"]) == "1.10" and type(data["b"]) is int
        assert data["c"].as_tuple().sign == 1
        assert not any(isinstance(v, float) for v in data.values())

    @pytest.mark.parametrize("literal", [".inf", "-.inf", ".nan"])
    def test_non_finite_numbers_are_rejected(self, literal):
        with pytest.raises(CatalogError) as exc:
            parse_yaml(f"a: {literal}\n")
        assert exc.value.diagnostics[0].code == "YAML_NUMBER"

    def test_syntax_error_reports_its_line(self):
        with pytest.raises(CatalogError) as exc:
            parse_yaml("a: [1,\nb: }")
        assert exc.value.diagnostics[0].code == "YAML_SYNTAX" and exc.value.diagnostics[0].line == 2

    def test_empty_document_is_an_empty_mapping(self):
        assert parse_yaml("").data == {} and parse_yaml("# only a comment\n").data == {}

    def test_size_limit_in_bytes(self):
        assert MAX_FILE_BYTES == 2 * 1024 * 1024
        with pytest.raises(CatalogError) as exc:
            parse_yaml("a: '" + "x" * MAX_FILE_BYTES + "'")
        assert exc.value.diagnostics[0].code == "YAML_TOO_LARGE"

    def test_size_limit_counts_encoded_bytes_not_characters(self):
        with pytest.raises(CatalogError) as exc:
            parse_yaml("a: '" + "\u00e4" * (MAX_FILE_BYTES // 2) + "'")      # 2 bytes each
        assert exc.value.diagnostics[0].code == "YAML_TOO_LARGE"

    def test_node_count_limit(self):
        with pytest.raises(CatalogError) as exc:
            parse_yaml("a: [" + ",".join(["1"] * (MAX_NODES + 1)) + "]")
        assert exc.value.diagnostics[0].code == "YAML_TOO_LARGE"

    def test_depth_limit_boundary(self):
        ok = "a: " + "[" * (MAX_DEPTH - 1) + "]" * (MAX_DEPTH - 1)
        assert parse_yaml(ok).data
        deep = "a: " + "[" * (MAX_DEPTH + 1) + "]" * (MAX_DEPTH + 1)
        with pytest.raises(CatalogError) as exc:
            parse_yaml(deep)
        assert exc.value.diagnostics[0].code == "YAML_TOO_DEEP"

    def test_deep_block_nesting_is_rejected_too(self):
        text = "".join("  " * i + f"k{i}:\n" for i in range(MAX_DEPTH + 2)) + "  " * (MAX_DEPTH + 2) + "v: 1\n"
        with pytest.raises(CatalogError) as exc:
            parse_yaml(text)
        assert exc.value.diagnostics[0].code == "YAML_TOO_DEEP"

    def test_positions_use_the_nearest_recorded_ancestor(self):
        doc = parse_yaml("x: 1\na:\n  - 1\n  - 2\n")
        # a nested value is positioned at its first line (the sequence starts under the key)
        assert doc.line(("x",)) == 1 and doc.line(("a",)) == 3 and doc.line(("a", 0)) == 3 and doc.line(("a", 1)) == 4
        assert doc.line(("a", "missing")) == 3          # unknown child -> nearest recorded ancestor
        assert doc.line(("nope",)) == 1 and doc.line(()) == 1

    def test_diagnostic_text_names_file_line_and_path(self):
        doc = parse_yaml("a:\n  b: 1\n", "cat.yml")
        text = str(doc.diagnostic("X_CODE", "went wrong", ("a", "b")))
        assert text == "ERROR X_CODE cat.yml:2 (a.b): went wrong"

    def test_json_files_are_strict_too(self, tmp_path):
        (tmp_path / "dup.json").write_text('{"a": 1, "a": 2}')
        with pytest.raises(CatalogError) as exc:
            read_document(tmp_path / "dup.json")
        assert exc.value.diagnostics[0].code == "DUPLICATE_KEY"
        (tmp_path / "num.json").write_text('{"a": 1.10}')
        assert str(read_document(tmp_path / "num.json").data["a"]) == "1.10"
        (tmp_path / "bad.json").write_text('{"a": ')
        with pytest.raises(CatalogError) as exc:
            read_document(tmp_path / "bad.json")
        assert exc.value.diagnostics[0].code == "JSON_SYNTAX"

    def test_unreadable_and_oversized_files(self, tmp_path):
        (tmp_path / "bin.yml").write_bytes(b"\xff\xfe\x00bad")
        with pytest.raises(CatalogError) as exc:
            read_document(tmp_path / "bin.yml")
        assert exc.value.diagnostics[0].code == "FILE_UNREADABLE"
        with pytest.raises(CatalogError) as exc:
            read_document(tmp_path / "missing.yml")
        assert exc.value.diagnostics[0].code == "FILE_UNREADABLE"
        big = tmp_path / "big.yml"
        big.write_bytes(b"#" * (MAX_FILE_BYTES + 1))
        with pytest.raises(CatalogError) as exc:
            read_document(big)
        assert exc.value.diagnostics[0].code == "YAML_TOO_LARGE"


# ── manifest and file problems ────────────────────────────────────────────────


class TestManifest:
    def test_missing_directory_and_manifest(self, tmp_path):
        with pytest.raises(CatalogError) as exc:
            load_catalog(tmp_path / "nope")
        assert exc.value.diagnostics[0].code == "DIRECTORY_MISSING"
        with pytest.raises(CatalogError) as exc:
            load_catalog(tmp_path)
        assert exc.value.diagnostics[0].code == "MANIFEST_MISSING"

    def test_minimal_valid_catalog(self, tmp_path):
        catalog = load(tmp_path, {"units": [{"id": "u", "dimension": "d"}]})
        assert catalog.id == "test" and catalog.version == "1" and catalog.mode == "demo"
        assert catalog.describe()["hash"] == catalog.content_hash and len(catalog.content_hash) == 64

    @pytest.mark.parametrize("version", [1, 2, 4, 99])
    def test_unsupported_schema_version(self, tmp_path, version):
        build(tmp_path, {"a.yml": {"units": [{"id": "u", "dimension": "d"}]}}, manifest={"schema_version": version})
        assert "UNSUPPORTED_SCHEMA_VERSION" in codes_of(tmp_path)

    def test_unknown_capability_in_requires(self, tmp_path):
        build(tmp_path, {"a.yml": {"units": []}}, manifest={"requires": ["core/1", "telepathy/9"]})
        found = [d for d in diagnostics(tmp_path) if d.code == "UNSUPPORTED_CAPABILITY"]
        assert len(found) == 1 and "telepathy/9" in found[0].message and found[0].path == "requires[1]"

    def test_known_capabilities_are_accepted(self, tmp_path):
        build(tmp_path, {"a.yml": {"units": []}}, manifest={"requires": sorted(ENGINE_CAPABILITIES)})
        assert load_catalog(tmp_path).id == "test"

    def test_manifest_shape_problems_are_reported_with_codes(self, tmp_path):
        put(tmp_path, "catalog.yml", {"schema_version": 3, "catalog": {"id": "x"}, "bogus": 1, "files": []})
        found = codes_of(tmp_path)
        assert {"MISSING_KEY", "UNKNOWN_KEY", "INVALID_VALUE"} <= found

    def test_manifest_can_be_json(self, tmp_path):
        put(tmp_path, "all.yml", {"units": [{"id": "u", "dimension": "d"}]})
        (tmp_path / "catalog.json").write_text(json.dumps(
            {**MANIFEST, "files": [{"path": "all.yml", "sections": ["units"]}]}))
        assert load_catalog(tmp_path).id == "test"

    def test_validity_window_must_be_ordered(self, tmp_path):
        build(tmp_path, {"a.yml": {"units": []}},
              manifest={"catalog": {**MANIFEST["catalog"], "valid_from": "2031-06-01", "valid_until": "2031-01-01"}})
        assert "INVALID_WINDOW" in codes_of(tmp_path)

    @pytest.mark.parametrize("relative", ["../outside.yml", "a/../../outside.yml", "sub/../../outside.yml"])
    def test_path_traversal_is_refused(self, tmp_path, relative):
        root = tmp_path / "cat"
        (tmp_path / "outside.yml").write_text("units: []\n")
        build(root, {}, entries=[{"path": relative, "sections": ["units"]}])
        found = diagnostics(root)
        assert [d.code for d in found if d.severity == "error"] == ["PATH_OUTSIDE_CATALOG"]
        assert found[0].line is not None

    def test_absolute_path_is_refused(self, tmp_path):
        root = tmp_path / "cat"
        (tmp_path / "outside.yml").write_text("units: []\n")
        build(root, {}, entries=[{"path": str(tmp_path / "outside.yml"), "sections": ["units"]}])
        assert codes_of(root) == {"PATH_OUTSIDE_CATALOG"}

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
    def test_symlink_leaving_the_directory_is_refused(self, tmp_path):
        root = tmp_path / "cat"
        root.mkdir()
        (tmp_path / "outside.yml").write_text("units: []\n")
        (root / "link.yml").symlink_to(tmp_path / "outside.yml")
        build(root, {}, entries=[{"path": "link.yml", "sections": ["units"]}])
        assert codes_of(root) == {"PATH_OUTSIDE_CATALOG"}

    def test_section_not_registered_for_the_file(self, tmp_path):
        build(tmp_path, {"a.yml": {"units": [], "formats": []}},
              entries=[{"path": "a.yml", "sections": ["units"]}])
        found = [d for d in diagnostics(tmp_path) if d.code == "SECTION_NOT_REGISTERED"]
        assert len(found) == 1 and found[0].path == "formats" and found[0].file == "a.yml"

    def test_unknown_section_in_a_file_and_in_the_manifest(self, tmp_path):
        build(tmp_path, {"a.yml": {"widgets": []}}, entries=[{"path": "a.yml", "sections": ["widgets"]}])
        found = diagnostics(tmp_path)
        assert [d.code for d in found].count("UNKNOWN_SECTION") == 2      # manifest entry and file content
        assert {d.file for d in found if d.code == "UNKNOWN_SECTION"} == {"catalog.yml", "a.yml"}

    def test_required_file_missing_and_optional_file_missing(self, tmp_path):
        build(tmp_path, {"a.yml": {"units": []}},
              entries=[{"path": "a.yml", "sections": ["units"]}, {"path": "gone.yml", "sections": ["units"]}])
        assert "FILE_MISSING" in codes_of(tmp_path)
        build(tmp_path, {"a.yml": {"units": []}},
              entries=[{"path": "a.yml", "sections": ["units"]},
                       {"path": "gone.yml", "sections": ["units"], "required": False}])
        catalog = load_catalog(tmp_path)
        info = [d for d in catalog.diagnostics if d.code == "OPTIONAL_FILE_MISSING"]
        assert len(info) == 1 and info[0].severity == "info"
        assert catalog.files == ("a.yml",)

    def test_unregistered_extra_file_is_a_warning_and_is_ignored(self, tmp_path):
        build(tmp_path, {"a.yml": {"units": [{"id": "u", "dimension": "d"}]},
                         "sub/extra.yml": "units:\n  - {id: hidden, dimension: d}\n"},
              entries=[{"path": "a.yml", "sections": ["units"]}])
        catalog = load_catalog(tmp_path)
        warnings = catalog.warnings()
        assert [(w.code, w.severity, w.file) for w in warnings] == [("UNREGISTERED_FILE", "warning", "sub/extra.yml")]
        assert catalog.get("units", "hidden") is None and catalog.get("units", "u") is not None

    def test_non_catalog_files_are_not_reported(self, tmp_path):
        build(tmp_path, {"a.yml": {"units": []}}, entries=[{"path": "a.yml", "sections": ["units"]}])
        (tmp_path / "notes.txt").write_text("hi")
        (tmp_path / "image.png").write_bytes(b"\x89PNG")
        assert load_catalog(tmp_path).warnings() == []

    def test_file_registered_twice(self, tmp_path):
        build(tmp_path, {"a.yml": {"units": []}},
              entries=[{"path": "a.yml", "sections": ["units"]}, {"path": "a.yml", "sections": ["units"]}])
        assert "DUPLICATE_FILE" in codes_of(tmp_path)

    def test_a_section_may_be_spread_over_several_files(self, tmp_path):
        build(tmp_path, {"one.yml": {"units": [{"id": "a", "dimension": "d"}]},
                         "two.yml": {"units": [{"id": "b", "dimension": "d"}]}})
        assert set(load_catalog(tmp_path).section("units")) == {"a", "b"}

    def test_file_content_must_be_a_mapping_of_sections(self, tmp_path):
        build(tmp_path, {"a.yml": "- 1\n- 2\n"}, entries=[{"path": "a.yml", "sections": ["units"]}])
        assert codes_of(tmp_path) == {"INVALID_TYPE"}

    def test_a_broken_file_is_reported_with_its_own_name_and_line(self, tmp_path):
        build(tmp_path, {"a.yml": "units:\n  - id: u\n    id: v\n"}, entries=[{"path": "a.yml", "sections": ["units"]}])
        (diag,) = [d for d in diagnostics(tmp_path) if d.severity == "error"]
        assert (diag.code, diag.file, diag.line) == ("DUPLICATE_KEY", "a.yml", 3)


RATE = {"mode": "half_up", "digits": 2, "level": "line"}
MALFORMED = {
    "fields string": {"products": [{"id": "p", "fields": "nope"}]},
    "fields item number": {"products": [{"id": "p", "fields": [1]}]},
    "fields item null": {"products": [{"id": "p", "fields": [None]}]},
    "rules string": {"products": [{"id": "p", "rules": "x"}]},
    "variants item number": {"products": [{"id": "p", "variants": [3]}]},
    "options list": {"products": [{"id": "p", "options": [1]}]},
    "table row number": {"tables": [{"id": "t", "keys": [{"id": "k", "match": "exact"}], "rows": [5]}]},
    "table keys strings": {"tables": [{"id": "t", "keys": ["k"], "rows": []}]},
    "derivation set list": {"derivations": [{"id": "d", "set": [1]}]},
    "derivation item number": {"derivations": [{"id": "d", "items": [1]}]},
    "workflow states strings": {"workflows": [{"id": "w", "initial": "a", "states": ["a"]}]},
    "price item number": {"price_lists": [{"id": "pl", "currency": "X", "rounding": RATE, "items": [1]}]},
    "price adjustment without order": {"price_lists": [{"id": "pl", "currency": "X", "rounding": RATE, "items": [],
                                                        "adjustments": [{"id": "a"}]}]},
    "dimension value number": {"dimensions": [{"id": "d", "values": [1]}]},
    "form step string": {"forms": [{"id": "f", "steps": ["s"]}]},
    "unit factor text": {"units": [{"id": "u", "dimension": "d", "factor": "fast"}]},
    "parameter candidate number": {"parameters": [{"id": "p", "candidates": [1]}]},
    "type fields string": {"types": [{"id": "t", "fields": "x"}]},
}
MALFORMED_OK = {
    "rules use number": {"rules": [{"id": "r", "assert": True, "use": 5}]},
    "variant match list": {"products": [{"id": "p", "variants": [{"id": "v", "match": [1]}]}]},
    "compat allow list": {"products": [{"id": "p", "compatibility": [{"id": "c", "allow": [1]}]}]},
    "workflow transition from string": {"workflows": [{"id": "w", "initial": "a", "states": [{"id": "a"}],
                                                       "transitions": [{"id": "t", "from": "a", "to": "a"}]}]},
    "export columns scalar": {"exports": [{"id": "e", "format": "csv", "columns": [1]}]},
    "object data list": {"types": [{"id": "t", "fields": []}], "objects": [{"id": "o", "type": "t", "data": []}]},
    "window event number": {"windows": [{"id": "w", "purpose": "price", "from": {"event": 1}}]},
    "calendar bad weekday": {"calendars": [{"id": "c", "working_days": ["xyz"]}]},
    "calendar bad holiday": {"calendars": [{"id": "c", "holidays": ["nodate"]}]},
    "format pattern number": {"formats": [{"id": "f", "pattern": 5}]},
    "template rule list": {"templates": [{"id": "t", "rule": [1]}]},
    "test expect list": {"tests": [{"id": "t", "expect": []}]},
    "role grants list": {"roles": [{"id": "r", "grants": []}]},
}


# ── structure: duplicates, unknown keys, references ───────────────────────────


class TestStructure:
    def test_duplicate_id_in_two_files_is_rejected_not_resolved_by_order(self, tmp_path):
        files = {"a.yml": {"units": [{"id": "u", "dimension": "d", "factor": 1}]},
                 "b.yml": {"units": [{"id": "u", "dimension": "d", "factor": 2}]}}
        for order in (list(files), list(reversed(files))):
            root = tmp_path / "-".join(order)
            build(root, files, entries=[{"path": name, "sections": ["units"]} for name in order])
            found = [d for d in diagnostics(root) if d.code == "DUPLICATE_ID"]
            assert len(found) == 1
            assert f"first at {order[0]}" in found[0].message and found[0].file == order[1]

    def test_duplicate_id_inside_one_file(self, tmp_path):
        build(tmp_path, {"a.yml": {"units": [{"id": "u", "dimension": "d"}, {"id": "u", "dimension": "d"}]}})
        assert codes_of(tmp_path) == {"DUPLICATE_ID"}

    def test_ids_are_unique_per_section_only(self, tmp_path):
        catalog = load(tmp_path, {"units": [{"id": "same", "dimension": "d"}], "events": [{"id": "same"}]})
        assert catalog.get("units", "same") and catalog.get("events", "same")

    def test_reserved_id_prefix(self, tmp_path):
        build(tmp_path, {"a.yml": {"definitions": [{"id": "std.mine", "expr": True}]}})
        assert "RESERVED_ID" in codes_of(tmp_path)

    @pytest.mark.parametrize("bad", ["has space", "-leading", "", "a" * 97, "x/y", "tab\there"])
    def test_invalid_identifiers(self, tmp_path, bad):
        build(tmp_path, {"a.yml": {"events": [{"id": bad}]}})
        assert codes_of(tmp_path) & {"INVALID_ID", "INVALID_TYPE"}

    def test_unknown_key_is_an_error_with_position(self, tmp_path):
        text = "products:\n  - id: p\n    bogus: 1\n    fields: []\n"
        build(tmp_path, {"a.yml": text}, entries=[{"path": "a.yml", "sections": ["products"]}])
        (diag,) = [d for d in diagnostics(tmp_path) if d.severity == "error"]
        assert (diag.code, diag.path, diag.line, diag.file) == ("UNKNOWN_KEY", "products[0].bogus", 3, "a.yml")
        assert "known keys" in diag.message

    def test_unknown_key_in_nested_structure(self, tmp_path):
        build(tmp_path, {"a.yml": {"products": [product(options={"included": [], "bogus": []})]}})
        assert codes_of(tmp_path) == {"UNKNOWN_KEY"}

    def test_wrong_section_shape_is_reported(self, tmp_path):
        build(tmp_path, {"a.yml": {"units": {"id": "u"}}})
        assert codes_of(tmp_path) == {"INVALID_TYPE"}

    def test_wrong_types_inside_items_are_reported_with_codes(self, tmp_path):
        build(tmp_path, {"a.yml": {"events": [{"id": "e", "label": 5}],
                                   "products": [{"id": "p", "variants": [{"id": "v", "match": [1]}]}]}})
        assert {"INVALID_TYPE"} <= codes_of(tmp_path)

    def test_structurally_invalid_items_are_rejected_without_crashing(self, tmp_path):
        crashed = {}
        for name, sections in MALFORMED.items():
            try:
                load(tmp_path / name.replace(" ", "-"), sections)
                crashed[name] = "loaded without error"
            except CatalogError as exc:
                assert exc.diagnostics and all(d.code for d in exc.diagnostics)
            except Exception as exc:  # noqa: BLE001 - this is exactly what must not happen
                crashed[name] = f"{type(exc).__name__}: {exc}"
        assert crashed == {}

    @pytest.mark.parametrize("name", ["rules use number", "variant match list", "compat allow list",
                                      "workflow transition from string", "export columns scalar", "object data list",
                                      "window event number", "calendar bad weekday", "calendar bad holiday",
                                      "format pattern number", "template rule list", "test expect list",
                                      "role grants list"])
    def test_structural_errors_that_are_reported_cleanly(self, tmp_path, name):
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, MALFORMED_OK[name])
        assert error_codes(exc)

    def test_missing_required_key(self, tmp_path):
        build(tmp_path, {"a.yml": {"units": [{"id": "u"}]}})
        assert codes_of(tmp_path) == {"MISSING_KEY"}

    def test_missing_references_are_found(self, tmp_path):
        build(tmp_path, {"a.yml": {"products": [
            product(options={"included": ["ghost"]}, extends="nobody",
                    fields=[{"id": "x", "type": "quantity", "unit": "ghost-unit"}],
                    rules=[{"id": "r", "applies_to": {"products": ["ghost-product"]}, "assert": True}])]}})
        found = [d for d in diagnostics(tmp_path) if d.code == "UNKNOWN_REFERENCE"]
        assert len(found) == 4
        assert any("ghost-unit" in d.message for d in found) and any("nobody" in d.message for d in found)

    def test_missing_reference_inside_an_expression(self, tmp_path):
        build(tmp_path, {"a.yml": {"definitions": [{"id": "d", "expr": {"param": "no-such-parameter"}}]}})
        found = [d for d in diagnostics(tmp_path) if d.code == "UNKNOWN_REFERENCE"]
        assert len(found) == 1 and found[0].file == "a.yml" and found[0].line is not None

    def test_expression_problems_surface_as_catalog_errors(self, tmp_path):
        build(tmp_path, {"a.yml": {"definitions": [
            {"id": "d1", "expr": {"nonsense": 1}}, {"id": "d2", "expr": "$bogus.x"},
            {"id": "d3", "expr": {"eq": [1, 2, 3]}}]}})
        assert codes_of(tmp_path) == {"UNKNOWN_OPERATOR", "INVALID_REFERENCE", "INVALID_ARGUMENT"}

    def test_errors_are_collected_not_first_only(self, tmp_path):
        build(tmp_path, {"a.yml": {"units": [{"id": "u"}], "events": [{"id": "e", "bogus": 1}]}})
        assert codes_of(tmp_path) == {"MISSING_KEY", "UNKNOWN_KEY"}

    def test_catalog_error_message_names_the_first_problem_and_the_rest(self, tmp_path):
        build(tmp_path, {"a.yml": {"units": [{"id": "u"}], "events": [{"id": "e", "bogus": 1}]}})
        with pytest.raises(CatalogError) as exc:
            load_catalog(tmp_path)
        assert "(+1 more)" in str(exc.value)


# ── templates ─────────────────────────────────────────────────────────────────

TEMPLATE = {
    "id": "t-max", "params": {"value": {"required": True}, "limit": {"default": 10}},
    "rule": {"assert": {"le": [{"arg": "value"}, {"arg": "limit"}]}, "code": "TOO_BIG",
             "on_fail": {"outcome": "failed", "severity": "error"}, "message": "{value} is above {args.limit}"},
}


def template_catalog(tmp_path, rules, templates=None):
    return build(tmp_path, {"a.yml": {"templates": templates or [TEMPLATE], "rules": rules}})


class TestTemplates:
    def test_arguments_and_defaults_are_substituted(self, tmp_path):
        template_catalog(tmp_path, [{"id": "r1", "use": "t-max", "with": {"value": "$input.x"}},
                                    {"id": "r2", "use": "t-max", "with": {"value": "$input.x", "limit": 3}}])
        catalog = load_catalog(tmp_path)
        assert thaw(catalog.get("rules", "r1")["assert"]) == {"le": ["$input.x", 10]}
        assert thaw(catalog.get("rules", "r2")["assert"]) == {"le": ["$input.x", 3]}
        assert thaw(catalog.get("rules", "r2")["args"]) == {"value": "$input.x", "limit": 3}
        assert catalog.get("rules", "r2")["template"] == "t-max"

    def test_template_is_not_modified_by_its_users(self, tmp_path):
        template_catalog(tmp_path, [{"id": "r1", "use": "t-max", "with": {"value": "$input.x", "limit": 3}}])
        template = load_catalog(tmp_path).get("templates", "t-max")
        assert thaw(template["rule"]["assert"]) == {"le": [{"arg": "value"}, {"arg": "limit"}]}

    def test_missing_required_argument(self, tmp_path):
        template_catalog(tmp_path, [{"id": "r1", "use": "t-max", "with": {"limit": 3}}])
        assert "MISSING_ARGUMENT" in codes_of(tmp_path)

    def test_unknown_argument(self, tmp_path):
        template_catalog(tmp_path, [{"id": "r1", "use": "t-max", "with": {"value": "$input.x", "bogus": 1}}])
        found = [d for d in diagnostics(tmp_path) if d.code == "UNKNOWN_ARGUMENT"]
        assert len(found) == 1 and "bogus" in found[0].message

    def test_unknown_template(self, tmp_path):
        template_catalog(tmp_path, [{"id": "r1", "use": "no-such-template"}])
        assert "UNKNOWN_REFERENCE" in codes_of(tmp_path)

    def test_rule_keys_replace_template_keys_without_deep_merge(self, tmp_path):
        template_catalog(tmp_path, [{"id": "r1", "use": "t-max", "with": {"value": "$input.x"},
                                     "message": "own text", "on_fail": {"severity": "warning"}, "code": "MINE"}])
        rule = load_catalog(tmp_path).get("rules", "r1")
        assert rule["message"] == "own text" and rule["code"] == "MINE"
        assert dict(rule["on_fail"]) == {"severity": "warning"}           # replaced as a whole, no deep merge

    def test_rule_keys_cannot_be_merged_into_lists(self, tmp_path):
        templates = [{"id": "t-p", "rule": {"assert": True, "paths": ["input.a"]}}]
        template_catalog(tmp_path, [{"id": "r1", "use": "t-p", "paths": ["input.b"]}], templates)
        assert list(load_catalog(tmp_path).get("rules", "r1")["paths"]) == ["input.b"]

    def test_nested_templates(self, tmp_path):
        templates = [TEMPLATE, {"id": "t-small", "params": {"v": {"required": True}},
                                "rule": {"use": "t-max", "with": {"value": {"arg": "v"}, "limit": 2}}}]
        template_catalog(tmp_path, [{"id": "r1", "use": "t-small", "with": {"v": "$input.x"}}], templates)
        rule = load_catalog(tmp_path).get("rules", "r1")
        assert thaw(rule["assert"]) == {"le": ["$input.x", 2]} and rule["code"] == "TOO_BIG"

    @pytest.mark.parametrize("names", [("t-a",), ("t-a", "t-b"), ("t-a", "t-b", "t-c")])
    def test_template_cycles_are_detected(self, tmp_path, names):
        templates = [{"id": name, "rule": {"use": names[(i + 1) % len(names)]}} for i, name in enumerate(names)]
        template_catalog(tmp_path, [{"id": "r1", "use": names[0]}], templates)
        assert "TEMPLATE_CYCLE" in codes_of(tmp_path)

    def test_template_nesting_depth_is_limited(self, tmp_path):
        templates = [{"id": f"t{i}", "rule": {"use": f"t{i + 1}"}} for i in range(12)]
        templates.append({"id": "t12", "rule": {"assert": True}})
        template_catalog(tmp_path, [{"id": "r1", "use": "t0"}], templates)
        assert "TEMPLATE_CYCLE" in codes_of(tmp_path)

    def test_expanded_rule_is_validated_like_a_hand_written_one(self, tmp_path):
        templates = [{"id": "t-bad", "params": {"v": {"default": 1}}, "rule": {"assert": {"nonsense": [{"arg": "v"}]}}}]
        template_catalog(tmp_path, [{"id": "r1", "use": "t-bad"}], templates)
        assert "UNKNOWN_OPERATOR" in codes_of(tmp_path)

    def test_template_in_an_inline_product_rule(self, tmp_path):
        build(tmp_path, {"a.yml": {"templates": [TEMPLATE], "products": [
            product(rules=[{"id": "pr", "use": "t-max", "with": {"value": "$input.x", "limit": 5}}])]}})
        rule = load_catalog(tmp_path).get("products", "p")["rules"][0]
        assert thaw(rule["assert"]) == {"le": ["$input.x", 5]} and rule["id"] == "pr"

    def test_inline_rule_id_may_not_collide_with_a_global_rule(self, tmp_path):
        build(tmp_path, {"a.yml": {"rules": [{"id": "dup", "assert": True}],
                                   "products": [product(rules=[{"id": "dup", "assert": True}])]}})
        assert "DUPLICATE_ID" in codes_of(tmp_path)

    def test_builtin_standard_templates_are_available(self, tmp_path):
        build(tmp_path, {"a.yml": {"rules": [{"id": "r", "use": "std.range",
                                              "with": {"value": "$input.x", "min": 1, "max": 5}}]}})
        catalog = load_catalog(tmp_path)
        assert catalog.get("templates", "std.range") is not None
        assert catalog.get("rules", "r")["template"] == "std.range"


# ── product inheritance ───────────────────────────────────────────────────────


class TestProductInheritance:
    def base(self):
        return {
            "id": "base", "abstract": True, "label": "Base", "ui": {"icon": "dns", "color": "blue"},
            "operations": [], "fields": [{"id": "a", "type": "integer", "default": 1}, {"id": "b", "type": "string"}],
            "options": {"included": ["o1"], "optional": ["o2"]},
            "variants": [{"id": "v1", "match": {"b": "x"}}],
            "rules": [{"id": "base-rule", "assert": True}],
            "compatibility": [{"id": "c1", "allow": {"b": ["x"]}}],
        }

    OPTIONS = [{"id": "o1"}, {"id": "o2"}, {"id": "o3"}]

    def sections(self, child):
        return {"options": self.OPTIONS, "products": [self.base(), child]}

    def test_merge_rules(self, tmp_path):
        child = {"id": "kid", "extends": "base", "label": "Kid", "ui": {"color": "red"},
                 "fields": [{"id": "a", "type": "integer", "default": 9}, {"id": "c", "type": "boolean"}],
                 "options": {"optional": ["o3"]}, "rules": [{"id": "kid-rule", "assert": True}]}
        kid = load(tmp_path, self.sections(child)).get("products", "kid")
        assert kid["id"] == "kid" and "abstract" not in kid and "extends" not in kid     # neither inherited
        assert kid["label"] == "Kid"
        assert dict(kid["ui"]) == {"icon": "dns", "color": "red"}                          # one-level mapping merge
        assert [f["id"] for f in kid["fields"]] == ["a", "b", "c"]                          # parent order, child appended
        assert kid["fields"][0]["default"] == 9                                             # entry replaced as a whole
        assert "type" in kid["fields"][0]
        assert dict(kid["options"]) == {"included": ("o1",), "optional": ("o3",)}          # lists replaced, not concatenated
        assert [r["id"] for r in kid["rules"]] == ["base-rule", "kid-rule"]
        assert [v["id"] for v in kid["variants"]] == ["v1"] and [c["id"] for c in kid["compatibility"]] == ["c1"]

    def test_child_entry_replaces_the_whole_parent_entry(self, tmp_path):
        child = {"id": "kid", "extends": "base", "fields": [{"id": "a", "type": "string"}]}
        field = load(tmp_path, self.sections(child)).get("products", "kid")["fields"][0]
        assert dict(field) == {"id": "a", "type": "string"}                                 # default of the parent is gone

    def test_plain_lists_are_replaced_as_a_whole(self, tmp_path):
        base = {**self.base(), "operations": [], "tags": ["t1", "t2"]}
        child = {"id": "kid", "extends": "base", "tags": ["t3"]}
        catalog = load(tmp_path, {"options": self.OPTIONS, "products": [base, child]})
        assert list(catalog.get("products", "kid")["tags"]) == ["t3"]

    def test_parent_is_not_changed_by_its_children(self, tmp_path):
        child = {"id": "kid", "extends": "base", "ui": {"color": "red"}, "fields": [{"id": "c", "type": "boolean"}]}
        catalog = load(tmp_path, self.sections(child))
        parent = catalog.get("products", "base")
        assert dict(parent["ui"]) == {"icon": "dns", "color": "blue"} and len(parent["fields"]) == 2

    def test_multi_level_chain(self, tmp_path):
        mid = {"id": "mid", "extends": "base", "abstract": True, "fields": [{"id": "m", "type": "string"}]}
        leaf = {"id": "leaf", "extends": "mid", "fields": [{"id": "l", "type": "string"}]}
        catalog = load(tmp_path, {"options": self.OPTIONS, "products": [self.base(), mid, leaf]})
        assert [f["id"] for f in catalog.get("products", "leaf")["fields"]] == ["a", "b", "m", "l"]
        assert not catalog.get("products", "leaf").get("abstract")
        assert catalog.get("products", "mid")["abstract"] is True

    def test_declaration_order_does_not_matter(self, tmp_path):
        leaf = {"id": "leaf", "extends": "mid", "fields": [{"id": "l", "type": "string"}]}
        mid = {"id": "mid", "extends": "base", "fields": [{"id": "m", "type": "string"}]}
        catalog = load(tmp_path, {"options": self.OPTIONS, "products": [leaf, mid, self.base()]})
        assert [f["id"] for f in catalog.get("products", "leaf")["fields"]] == ["a", "b", "m", "l"]

    @pytest.mark.parametrize("chain", [["a"], ["a", "b"], ["a", "b", "c"]])
    def test_inheritance_cycle(self, tmp_path, chain):
        products = [{"id": name, "extends": chain[(i + 1) % len(chain)]} for i, name in enumerate(chain)]
        build(tmp_path, {"a.yml": {"products": products}})
        assert "INHERITANCE_CYCLE" in codes_of(tmp_path)

    def test_unknown_parent(self, tmp_path):
        build(tmp_path, {"a.yml": {"products": [{"id": "kid", "extends": "nobody"}]}})
        assert "UNKNOWN_REFERENCE" in codes_of(tmp_path)

    def test_inherited_duplicate_field_ids_do_not_exist(self, tmp_path):
        child = {"id": "kid", "extends": "base", "fields": [{"id": "b", "type": "integer"}]}
        fields = load(tmp_path, self.sections(child)).get("products", "kid")["fields"]
        assert [f["id"] for f in fields].count("b") == 1


# ── tables ────────────────────────────────────────────────────────────────────


def table(rows, keys=None, **extra):
    keys = keys or [{"id": "n", "match": "range"}]
    return {"tables": [{"id": "t", "keys": keys, "rows": rows, **extra}]}


def rng(lo=None, hi=None, **extra):
    cell = {**({"min": lo} if lo is not None else {}), **({"max": hi} if hi is not None else {}), **extra}
    return {"n": cell, "v": 1}


class TestTables:
    def test_disjoint_ranges_are_accepted(self, tmp_path):
        load(tmp_path, table([rng(1, 4), rng(5, 8), rng(9)]))

    def test_overlapping_ranges_are_rejected(self, tmp_path):
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, table([rng(1, 5), rng(5, 8)]))
        assert error_codes(exc) == {"AMBIGUOUS_TABLE"}

    def test_touching_bounds_overlap_only_when_both_are_inclusive(self, tmp_path):
        load(tmp_path / "a", table([rng(1, 5, max_inclusive=False), rng(5, 8)]))
        load(tmp_path / "b", table([rng(1, 5), rng(5, 8, min_inclusive=False)]))
        with pytest.raises(CatalogError):
            load(tmp_path / "c", table([rng(1, 5), rng(5, 8)]))

    def test_open_ended_ranges(self, tmp_path):
        with pytest.raises(CatalogError):
            load(tmp_path / "a", table([rng(1), rng(100)]))
        with pytest.raises(CatalogError):
            load(tmp_path / "b", table([rng(None, 10), rng(None, 3)]))
        load(tmp_path / "c", table([rng(None, 10, max_inclusive=False), rng(10)]))

    def test_wildcard_overlaps_everything(self, tmp_path):
        keys = [{"id": "n", "match": "exact"}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, table([{"n": "*", "v": 1}, {"n": "x", "v": 2}], keys))
        assert error_codes(exc) == {"AMBIGUOUS_TABLE"}

    def test_set_and_exact_cells(self, tmp_path):
        keys = [{"id": "n", "match": "set"}]
        load(tmp_path / "ok", table([{"n": ["a", "b"], "v": 1}, {"n": ["c"], "v": 2}, {"n": "d", "v": 3}], keys))
        with pytest.raises(CatalogError):
            load(tmp_path / "bad", table([{"n": ["a", "b"], "v": 1}, {"n": ["b", "c"], "v": 2}], keys))
        with pytest.raises(CatalogError):
            load(tmp_path / "bad2", table([{"n": "a", "v": 1}, {"n": "a", "v": 2}], keys))

    def test_exact_value_inside_a_range_overlaps(self, tmp_path):
        keys = [{"id": "n", "match": "range"}]
        with pytest.raises(CatalogError):
            load(tmp_path, table([rng(1, 10), {"n": 5, "v": 2}], keys))

    def test_rows_overlap_only_when_every_key_overlaps(self, tmp_path):
        keys = [{"id": "n", "match": "range"}, {"id": "os", "match": "exact"}]
        rows = [{"n": {"min": 1, "max": 10}, "os": "a", "v": 1}, {"n": {"min": 5, "max": 20}, "os": "b", "v": 2}]
        load(tmp_path / "disjoint-second-key", table(rows, keys))
        rows[1]["os"] = "a"
        with pytest.raises(CatalogError):
            load(tmp_path / "overlap", table(rows, keys))

    def test_priority_policy(self, tmp_path):
        both = [{**rng(1, 10), "priority": 1}, {**rng(5, 20), "priority": 2}]
        load(tmp_path / "distinct", table(both, on_overlap="priority"))
        same = [{**rng(1, 10), "priority": 2}, {**rng(5, 20), "priority": 2}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path / "same", table(same, on_overlap="priority"))
        assert error_codes(exc) == {"AMBIGUOUS_TABLE"}
        with pytest.raises(CatalogError):
            load(tmp_path / "one-missing", table([{**rng(1, 10), "priority": 2}, rng(5, 20)], on_overlap="priority"))

    def test_priority_is_ignored_unless_the_table_asks_for_it(self, tmp_path):
        with pytest.raises(CatalogError):
            load(tmp_path, table([{**rng(1, 10), "priority": 1}, {**rng(5, 20), "priority": 2}]))

    def test_a_very_large_range_is_not_expanded(self, tmp_path):
        started = time.monotonic()
        load(tmp_path / "ok", table([rng(1, 10 ** 12), rng(10 ** 12 + 1, 10 ** 15)]))
        with pytest.raises(CatalogError) as exc:
            load(tmp_path / "bad", table([rng(1, 10 ** 12), rng(10 ** 11, 10 ** 15)]))
        assert error_codes(exc) == {"AMBIGUOUS_TABLE"}
        assert time.monotonic() - started < 5

    def test_decimal_bounds_are_compared_exactly(self, tmp_path):
        load(tmp_path, table([rng("0.1", "0.2", max_inclusive=False), rng("0.2", "0.3")]))

    def test_row_limit(self, tmp_path):
        rows = [{"n": f"k{i}", "v": i} for i in range(1501)]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, table(rows, [{"id": "n", "match": "exact"}]))
        assert error_codes(exc) == {"TABLE_TOO_LARGE"}

    def test_row_must_have_every_key_and_range_cells_need_bounds(self, tmp_path):
        keys = [{"id": "n", "match": "range"}, {"id": "os", "match": "exact"}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path / "a", table([{"n": {"min": 1}, "v": 1}], keys))
        assert "MISSING_KEY" in error_codes(exc)
        with pytest.raises(CatalogError) as exc:
            load(tmp_path / "b", table([{"n": {"label": "x"}, "os": "a", "v": 1}], keys))
        assert "INVALID_VALUE" in error_codes(exc)


# ── variants, options, parameters and other semantic checks ──────────────────


def with_fields(**extra):
    return {"id": "p", "fields": [{"id": "tier", "type": "string"}, {"id": "os", "type": "string"}], **extra}


class TestVariants:
    def test_overlapping_variants_are_ambiguous(self, tmp_path):
        variants = [{"id": "v1", "match": {"tier": "a"}}, {"id": "v2", "match": {"tier": ["a", "b"]}}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"products": [with_fields(variants=variants)]})
        assert error_codes(exc) == {"AMBIGUOUS_VARIANTS"}

    def test_disjoint_variants_are_fine(self, tmp_path):
        variants = [{"id": "v1", "match": {"tier": "a"}}, {"id": "v2", "match": {"tier": "b"}}]
        load(tmp_path, {"products": [with_fields(variants=variants)]})

    def test_variants_on_different_fields_can_match_together(self, tmp_path):
        variants = [{"id": "v1", "match": {"tier": "a"}}, {"id": "v2", "match": {"os": "x"}}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"products": [with_fields(variants=variants)]})
        assert error_codes(exc) == {"AMBIGUOUS_VARIANTS"}

    def test_variants_that_differ_in_one_of_two_fields_are_disjoint(self, tmp_path):
        variants = [{"id": "v1", "match": {"tier": "a", "os": "x"}}, {"id": "v2", "match": {"tier": "a", "os": "y"}}]
        load(tmp_path, {"products": [with_fields(variants=variants)]})

    def test_priority_selection_needs_distinct_priorities(self, tmp_path):
        variants = [{"id": "v1", "match": {"tier": "a"}, "priority": 1}, {"id": "v2", "match": {"tier": "a"}, "priority": 2}]
        load(tmp_path / "ok", {"products": [with_fields(variants=variants, variant_selection="priority")]})
        with pytest.raises(CatalogError):
            load(tmp_path / "unique", {"products": [with_fields(variants=variants)]})
        variants[1]["priority"] = 1
        with pytest.raises(CatalogError):
            load(tmp_path / "tie", {"products": [with_fields(variants=variants, variant_selection="priority")]})

    def test_variant_must_refer_to_declared_fields(self, tmp_path):
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"products": [with_fields(variants=[{"id": "v", "match": {"ghost": 1}}])]})
        assert error_codes(exc) == {"UNKNOWN_REFERENCE"}

    def test_duplicate_variant_ids(self, tmp_path):
        variants = [{"id": "v", "match": {"tier": "a"}}, {"id": "v", "match": {"tier": "b"}}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"products": [with_fields(variants=variants)]})
        assert "DUPLICATE_ID" in error_codes(exc)


class TestCycles:
    def test_derivation_cycle(self, tmp_path):
        derivations = [{"id": "d1", "set": {"x": "$derived.y"}}, {"id": "d2", "set": {"y": "$derived.x"}}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"derivations": derivations})
        assert error_codes(exc) == {"DERIVATION_CYCLE"}

    def test_derivation_reading_its_own_output(self, tmp_path):
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"derivations": [{"id": "d1", "set": {"x": {"add": ["$derived.x", 1]}}}]})
        assert error_codes(exc) == {"DERIVATION_CYCLE"}

    def test_cycle_through_a_condition_and_an_item_quantity(self, tmp_path):
        derivations = [
            {"id": "d1", "when": {"gt": ["$derived.y", 0]}, "set": {"x": 1}},
            {"id": "d2", "items": [{"key": "k", "quantity": "$derived.x"}], "set": {"y": 1}},
        ]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"derivations": derivations})
        assert error_codes(exc) == {"DERIVATION_CYCLE"}

    def test_acyclic_derivations_are_ordered_dependencies_first(self, tmp_path):
        derivations = [{"id": "d-c", "set": {"c": {"add": ["$derived.b", 1]}}},
                       {"id": "d-b", "set": {"b": {"add": ["$derived.a", 1]}}},
                       {"id": "d-a", "set": {"a": 1}}]
        catalog = load(tmp_path, {"derivations": derivations})
        assert list(catalog.section("_derivation_order")["order"]["ids"]) == ["d-a", "d-b", "d-c"]

    def test_computed_field_cycle(self, tmp_path):
        fields = [{"id": "a", "type": "computed", "expr": "$input.b"}, {"id": "b", "type": "computed", "expr": "$input.a"}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"products": [{"id": "p", "fields": fields}]})
        assert error_codes(exc) == {"COMPUTATION_CYCLE"}

    def test_computed_field_reading_itself(self, tmp_path):
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"products": [{"id": "p", "fields": [{"id": "a", "type": "computed", "expr": "$input.a"}]}]})
        assert error_codes(exc) == {"COMPUTATION_CYCLE"}

    def test_computed_chain_is_fine(self, tmp_path):
        fields = [{"id": "a", "type": "computed", "expr": 1}, {"id": "b", "type": "computed", "expr": "$input.a"},
                  {"id": "c", "type": "computed", "expr": {"add": ["$input.a", "$input.b"]}}]
        load(tmp_path, {"products": [{"id": "p", "fields": fields}]})

    @pytest.mark.parametrize("ring", [["d1"], ["d1", "d2"], ["d1", "d2", "d3"]])
    def test_definition_cycle(self, tmp_path, ring):
        definitions = [{"id": name, "expr": {"def": ring[(i + 1) % len(ring)]}} for i, name in enumerate(ring)]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"definitions": definitions})
        assert error_codes(exc) == {"DEFINITION_CYCLE"}

    def test_definition_chain_is_fine(self, tmp_path):
        load(tmp_path, {"definitions": [{"id": "d1", "expr": {"def": "d2"}}, {"id": "d2", "expr": 1}]})

    def test_cycle_hidden_in_an_infix_expression(self, tmp_path):
        derivations = [{"id": "d1", "set": {"x": {"expr": "derived.y + 1"}}},
                       {"id": "d2", "set": {"y": {"expr": "derived.x"}}}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"derivations": derivations})
        assert error_codes(exc) == {"DERIVATION_CYCLE"}


class TestSemanticChecks:
    def test_option_contradictions(self, tmp_path):
        direct = [{"id": "a", "requires": ["b"], "excludes": ["b"]}, {"id": "b"}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path / "direct", {"options": direct})
        assert error_codes(exc) == {"CONTRADICTION"}
        indirect = [{"id": "a", "requires": ["b"], "excludes": ["c"]}, {"id": "b", "requires": ["c"]}, {"id": "c"}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path / "indirect", {"options": indirect})
        assert error_codes(exc) == {"CONTRADICTION"}
        with pytest.raises(CatalogError) as exc:
            load(tmp_path / "self", {"options": [{"id": "a", "requires": ["a"]}]})
        assert error_codes(exc) == {"CONTRADICTION"}

    def test_product_offering_and_excluding_the_same_option(self, tmp_path):
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"options": [{"id": "o"}], "products": [
                {"id": "p", "options": {"optional": ["o"], "excluded": ["o"]}}]})
        assert error_codes(exc) == {"CONTRADICTION"}

    def test_parameter_with_value_and_candidates(self, tmp_path):
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"parameters": [{"id": "p", "value": 1, "candidates": [{"id": "c", "value": 2}]}]})
        assert error_codes(exc) == {"AMBIGUOUS_DEFINITION"}
        with pytest.raises(CatalogError):
            load(tmp_path / "none", {"parameters": [{"id": "p"}]})

    def test_contradicting_candidates_without_resolution_are_a_warning(self, tmp_path):
        catalog = load(tmp_path, {"parameters": [{"id": "p", "candidates": [
            {"id": "a", "value": 1}, {"id": "b", "value": 2}]}]})
        assert [w.code for w in catalog.warnings()] == ["UNRESOLVED_CONFLICT"]

    def test_resolution_must_name_a_candidate(self, tmp_path):
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"parameters": [{"id": "p", "candidates": [{"id": "a", "value": 1}, {"id": "b", "value": 2}],
                                            "resolution": {"choose": "z", "reason": "r"}}]})
        assert "UNKNOWN_REFERENCE" in error_codes(exc)

    def test_disputed_provenance_warns(self, tmp_path):
        catalog = load(tmp_path, {
            "sources": [{"id": "s"}],
            "parameters": [{"id": "p", "value": 1, "provenance": {"source": "s", "status": "disputed"}}],
            "rules": [{"id": "r", "assert": True, "provenance": {"source": "s", "status": "open"}}]})
        assert sorted(w.code for w in catalog.warnings()) == ["UNRESOLVED_BASIS", "UNRESOLVED_BASIS"]

    def test_window_bounds_must_be_ordered(self, tmp_path):
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"windows": [{"id": "w", "purpose": "price", "from": "2032-01-01", "until": "2031-01-01"}]})
        assert error_codes(exc) == {"INVALID_WINDOW"}

    def test_unit_factor_must_be_positive(self, tmp_path):
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"units": [{"id": "u", "dimension": "d", "factor": 0}]})
        assert error_codes(exc) == {"INVALID_VALUE"}

    @pytest.mark.parametrize("pattern", ["(a+)+", "(a*)*b", "(x)\\1", "a(?=b)"])
    def test_unsafe_format_patterns_are_rejected(self, tmp_path, pattern):
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"formats": [{"id": "f", "pattern": pattern}]})
        assert error_codes(exc) == {"INVALID_PATTERN"}

    def test_domain_interval_and_values_checks(self, tmp_path):
        bad_interval = {"id": "x", "type": "integer", "domain": {"intervals": [{"min": 9, "max": 1}]}}
        bad_step = {"id": "y", "type": "integer", "domain": {"intervals": [{"min": 0, "step": 0}]}}
        no_base = {"id": "z", "type": "integer", "domain": {"intervals": [{"step": 2}]}}
        dup = {"id": "w", "type": "integer", "domain": {"values": [1, 2, 1]}}
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"products": [{"id": "p", "fields": [bad_interval, bad_step, no_base, dup]}]})
        assert error_codes(exc) == {"INVALID_INTERVAL", "DUPLICATE_VALUE"}
        assert len([d for d in exc.value.diagnostics if d.code == "INVALID_INTERVAL"]) == 3

    def test_duplicate_field_and_enum_value(self, tmp_path):
        fields = [{"id": "a", "type": "string"}, {"id": "a", "type": "string"},
                  {"id": "e", "type": "enum", "values": ["x", "x"]}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"products": [{"id": "p", "fields": fields}]})
        assert error_codes(exc) == {"DUPLICATE_ID", "DUPLICATE_VALUE"}

    def test_field_type_specific_requirements(self, tmp_path):
        fields = [{"id": "c", "type": "computed"}, {"id": "l", "type": "list"}, {"id": "r", "type": "ref"},
                  {"id": "e", "type": "enum"}, {"id": "q", "type": "quantity"}, {"id": "o", "type": "object"},
                  {"id": "d", "type": "string", "default": "a", "default_expr": "b"}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"products": [{"id": "p", "fields": fields}]})
        assert len([d for d in exc.value.diagnostics if d.code == "MISSING_KEY"]) == 6
        assert "AMBIGUOUS_DEFINITION" in error_codes(exc)

    def test_workflow_structure(self, tmp_path):
        workflow = {"id": "w", "initial": "nowhere", "states": [{"id": "a"}, {"id": "a"}],
                    "transitions": [{"id": "t", "from": ["a"], "to": "ghost"}]}
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"workflows": [workflow]})
        assert {"DUPLICATE_ID", "UNKNOWN_REFERENCE"} <= error_codes(exc)

    def test_unreachable_workflow_state_is_a_warning(self, tmp_path):
        workflow = {"id": "w", "initial": "a", "states": [{"id": "a"}, {"id": "island"}], "transitions": []}
        catalog = load(tmp_path, {"workflows": [workflow]})
        assert [w.code for w in catalog.warnings()] == ["UNREACHABLE_STATE"]

    def test_price_list_structure(self, tmp_path):
        rounding = {"mode": "half_up", "digits": 2, "level": "line"}
        entries = [{"id": "g", "charge": "one_time", "model": "graduated", "quantity": {"basis": "ordered", "value": 1},
                    "tiers": [{"up_to": 10, "unit_price": 1}, {"up_to": 5, "unit_price": 1}]},
                   {"id": "o", "charge": "one_time", "model": "volume", "quantity": {"basis": "ordered", "value": 1},
                    "tiers": [{"up_to": None, "unit_price": 1}, {"up_to": 5, "unit_price": 1}]},
                   {"id": "f", "charge": "recurring", "model": "flat"}]
        adjustments = [{"id": "a1", "kind": "discount", "percent": 10, "base": "subtotal", "order": 1},
                       {"id": "a2", "kind": "discount", "percent": 5, "base": "subtotal", "order": 1}]
        with pytest.raises(CatalogError) as exc:
            load(tmp_path, {"price_lists": [{"id": "pl", "currency": "XTS", "rounding": rounding,
                                             "items": entries, "adjustments": adjustments}]})
        assert {"INVALID_TIERS", "MISSING_KEY", "AMBIGUOUS_ORDER"} <= error_codes(exc)


# ── immutability ──────────────────────────────────────────────────────────────


@pytest.fixture()
def frozen(tmp_path):
    return load(tmp_path, {
        "units": [{"id": "GiB", "dimension": "data", "factor": 1073741824}],
        "options": [{"id": "o"}],
        "products": [{"id": "p", "label": {"en": "P"}, "tags": ["t"], "ui": {"icon": "dns"}, "options": {"optional": ["o"]},
                      "fields": [{"id": "x", "type": "integer", "domain": {"values": [1, 2]}}]}],
    })


def snapshot(catalog):
    return json.dumps({"sections": thaw(catalog.sections), "manifest": thaw(catalog.manifest)}, sort_keys=True, default=str)


class TestImmutability:
    MUTATIONS = [
        lambda m: m.__setitem__("new", 1), lambda m: m.__delitem__(next(iter(m))), lambda m: m.update({"new": 1}),
        lambda m: m.pop(next(iter(m))), lambda m: m.popitem(), lambda m: m.clear(),
        lambda m: m.setdefault("new", 1), lambda m: m.__ior__({"new": 1}),
    ]

    @pytest.mark.parametrize("mutate", MUTATIONS)
    def test_section_mapping_cannot_be_mutated(self, frozen, mutate):
        before = snapshot(frozen)
        with pytest.raises(TypeError):
            mutate(frozen.section("products"))
        assert snapshot(frozen) == before

    @pytest.mark.parametrize("mutate", MUTATIONS)
    def test_item_mapping_cannot_be_mutated(self, frozen, mutate):
        before = snapshot(frozen)
        with pytest.raises(TypeError):
            mutate(frozen.get("products", "p"))
        assert snapshot(frozen) == before

    def test_nested_values_are_frozen_all_the_way_down(self, frozen):
        item = frozen.get("products", "p")
        before = snapshot(frozen)
        for container in (item["label"], item["ui"], item["options"], item["fields"][0], item["fields"][0]["domain"]):
            assert isinstance(container, FrozenDict)
            with pytest.raises(TypeError):
                container["x"] = 1
        for sequence in (item["tags"], item["fields"], item["fields"][0]["domain"]["values"], item["options"]["optional"]):
            assert isinstance(sequence, tuple)
            with pytest.raises(AttributeError):
                sequence.append("x")
            with pytest.raises(TypeError):
                sequence[0] = "x"
        assert snapshot(frozen) == before

    def test_top_level_containers_are_frozen(self, frozen):
        for container in (frozen.sections, frozen.manifest, frozen.raw, frozen.limits):
            with pytest.raises(TypeError):
                container["new"] = 1
        assert isinstance(frozen.diagnostics, tuple) and isinstance(frozen.files, tuple)

    def test_getters_return_the_same_frozen_objects(self, frozen):
        assert frozen.section("products") is frozen.section("products")
        assert frozen.get("units", "GiB") is frozen.section("units")["GiB"]
        assert frozen.get("units", "missing") is None and frozen.get("units", None) is None
        assert frozen.section("no-such-section") == {}
        with pytest.raises(TypeError):
            frozen.section("no-such-section")["x"] = 1

    def test_thaw_gives_an_independent_mutable_copy(self, frozen):
        before = snapshot(frozen)
        copy = thaw(frozen.get("products", "p"))
        copy["fields"].append({"id": "y"})
        copy["ui"]["icon"] = "changed"
        assert snapshot(frozen) == before

    def test_units_and_calendars_are_built_from_the_snapshot(self, frozen):
        assert frozen.units.known("GiB")


# ── content hash ──────────────────────────────────────────────────────────────

SECTIONS_ONE = {
    "units": [{"id": "GiB", "dimension": "data", "factor": 1073741824}, {"id": "MiB", "dimension": "data", "factor": 1048576}],
    "events": [{"id": "e1"}],
    "products": [{"id": "p", "fields": [{"id": "x", "type": "integer", "default": 1}]}],
}


def split_catalog(directory: Path, layout: list[tuple[str, dict]]) -> Path:
    return build(directory, {name: content for name, content in layout},
                 entries=[{"path": name, "sections": sorted(content)} for name, content in layout])


class TestContentHash:
    def hash(self, tmp_path, name, layout):
        return load_catalog(split_catalog(tmp_path / name, layout)).content_hash

    def test_same_content_split_differently_has_the_same_hash(self, tmp_path):
        one = self.hash(tmp_path, "one", [("all.yml", SECTIONS_ONE)])
        two = self.hash(tmp_path, "two", [
            ("units.yml", {"units": SECTIONS_ONE["units"]}),
            ("rest/more.yml", {"events": SECTIONS_ONE["events"], "products": SECTIONS_ONE["products"]})])
        three = self.hash(tmp_path, "three", [
            ("z.yml", {"products": SECTIONS_ONE["products"]}), ("m.yml", {"events": SECTIONS_ONE["events"]}),
            ("a.yml", {"units": [SECTIONS_ONE["units"][0]]}), ("b.yml", {"units": [SECTIONS_ONE["units"][1]]})])
        assert one == two == three

    def test_item_order_and_key_order_do_not_matter(self, tmp_path):
        reordered = {"products": SECTIONS_ONE["products"], "events": SECTIONS_ONE["events"],
                     "units": list(reversed(SECTIONS_ONE["units"]))}
        assert self.hash(tmp_path, "a", [("all.yml", SECTIONS_ONE)]) == self.hash(tmp_path, "b", [("x.yml", reordered)])

    def test_comments_and_whitespace_do_not_matter(self, tmp_path):
        entry = [{"path": "a.yml", "sections": ["units"]}]
        plain = build(tmp_path / "a", {"a.yml": "units:\n  - {id: u, dimension: d}\n"}, entries=entry)
        noisy = build(tmp_path / "b", {"a.yml": "# comment\nunits:\n\n  -   id: u   # trailing\n      dimension: d\n"},
                      entries=entry)
        assert load_catalog(plain).content_hash == load_catalog(noisy).content_hash

    def test_hash_is_stable_across_loads(self, tmp_path):
        directory = split_catalog(tmp_path / "c", [("all.yml", SECTIONS_ONE)])
        assert load_catalog(directory).content_hash == load_catalog(directory).content_hash

    @pytest.mark.parametrize("mutate", [
        lambda s: s["units"][0].update(factor=1073741825),
        lambda s: s["products"][0]["fields"][0].update(default=2),
        lambda s: s["products"][0]["fields"][0].update(default="1"),
        lambda s: s["products"][0]["fields"][0].update(default=True),
        lambda s: s["events"].append({"id": "e2"}),
        lambda s: s["products"][0].update(label="Renamed"),
        lambda s: s["products"][0]["fields"].append({"id": "y", "type": "string"}),
        lambda s: s["units"][1].update(id="MiB2"),
    ])
    def test_changing_any_value_changes_the_hash(self, tmp_path, mutate):
        import copy
        changed = copy.deepcopy(SECTIONS_ONE)
        mutate(changed)
        assert self.hash(tmp_path, "base", [("all.yml", SECTIONS_ONE)]) != self.hash(tmp_path, "changed", [("all.yml", changed)])

    def test_manifest_content_is_part_of_the_hash_but_file_layout_is_not(self, tmp_path):
        base = build(tmp_path / "a", {"all.yml": SECTIONS_ONE})
        other = build(tmp_path / "b", {"all.yml": SECTIONS_ONE},
                      manifest={"catalog": {**MANIFEST["catalog"], "version": "2"}})
        assert load_catalog(base).content_hash != load_catalog(other).content_hash

    def test_list_order_is_significant(self, tmp_path):
        import copy
        swapped = copy.deepcopy(SECTIONS_ONE)
        swapped["products"][0]["fields"] = [{"id": "y", "type": "string"}, *swapped["products"][0]["fields"]]
        reverse = copy.deepcopy(swapped)
        reverse["products"][0]["fields"].reverse()
        assert self.hash(tmp_path, "a", [("all.yml", swapped)]) != self.hash(tmp_path, "b", [("all.yml", reverse)])

    def test_numerically_equal_decimals_hash_alike(self, tmp_path):
        entry = [{"path": "a.yml", "sections": ["units"]}]
        a = build(tmp_path / "a", {"a.yml": "units:\n  - {id: u, dimension: d, factor: 2}\n"}, entries=entry)
        b = build(tmp_path / "b", {"a.yml": "units:\n  - {id: u, dimension: d, factor: 2.0}\n"}, entries=entry)
        assert load_catalog(a).content_hash == load_catalog(b).content_hash
