"""Strict YAML reader with source positions.

Differences from ``yaml.safe_load``:

* duplicate mapping keys are an error (PyYAML keeps the last one silently);
* anchors, aliases and merge keys are rejected (no hidden sharing, no
  alias expansion bombs);
* non-integer numbers become :class:`~decimal.Decimal`, never ``float``;
* every node's line is recorded so diagnostics can name file and position;
* size, depth and node count are capped.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml

from .diagnostics import CatalogError, Diagnostic, format_path

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_NODES = 200_000
MAX_DEPTH = 48

# libyaml (when installed) parses an order of magnitude faster; the node tree
# and its marks are the same, so strictness and positions do not depend on it.
_Composer = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

_FLOAT_TAG = "tag:yaml.org,2002:float"
_MERGE_TAG = "tag:yaml.org,2002:merge"


@dataclass
class Document:
    """Parsed file: plain data plus ``path tuple → line`` for diagnostics."""

    file: str
    data: Any
    lines: dict[tuple, int] = field(default_factory=dict)

    def line(self, path: tuple) -> int | None:
        """Line of ``path`` or of its nearest recorded ancestor."""
        probe = tuple(path)
        while True:
            if probe in self.lines:
                return self.lines[probe]
            if not probe:
                return None
            probe = probe[:-1]

    def diagnostic(self, code: str, message: str, path: tuple = (), severity: str = "error") -> Diagnostic:
        return Diagnostic(code, message, severity, self.file, format_path(path), self.line(path))


class _Reader:
    def __init__(self, file: str, loader: yaml.SafeLoader) -> None:
        self.file = file
        self.loader = loader
        self.lines: dict[tuple, int] = {}
        self.count = 0
        self.seen: set[int] = set()

    def fail(self, code: str, message: str, node: yaml.Node, path: tuple) -> CatalogError:
        return CatalogError([
            Diagnostic(code, message, "error", self.file, format_path(path), node.start_mark.line + 1)
        ])

    def build(self, node: yaml.Node, path: tuple, depth: int) -> Any:
        self.count += 1
        if self.count > MAX_NODES:
            raise self.fail("YAML_TOO_LARGE", f"more than {MAX_NODES} nodes", node, path)
        if depth > MAX_DEPTH:
            raise self.fail("YAML_TOO_DEEP", f"nesting deeper than {MAX_DEPTH}", node, path)
        self.lines[path] = node.start_mark.line + 1
        if not isinstance(node, yaml.ScalarNode):
            # An alias makes the composer hand out the same node twice.
            if id(node) in self.seen:
                raise self.fail("YAML_ALIAS", "anchors and aliases are not supported", node, path)
            self.seen.add(id(node))
        if isinstance(node, yaml.MappingNode):
            result: dict = {}
            for key_node, value_node in node.value:
                if key_node.tag == _MERGE_TAG:
                    raise self.fail("YAML_MERGE_KEY", "merge keys (<<) are not supported", key_node, path)
                if not isinstance(key_node, yaml.ScalarNode):
                    raise self.fail("YAML_KEY_TYPE", "mapping keys must be scalars", key_node, path)
                key = self.scalar(key_node, path)
                if isinstance(key, bool) or not isinstance(key, (str, int)):
                    key = key_node.value  # keep odd keys (null, floats) as their text
                if key in result:
                    raise self.fail("DUPLICATE_KEY", f"duplicate mapping key '{key}'", key_node, path + (key,))
                result[key] = self.build(value_node, path + (key,), depth + 1)
            return result
        if isinstance(node, yaml.SequenceNode):
            return [self.build(child, path + (i,), depth + 1) for i, child in enumerate(node.value)]
        return self.scalar(node, path)

    def scalar(self, node: yaml.ScalarNode, path: tuple) -> Any:
        if node.tag == _FLOAT_TAG:
            text = node.value.replace("_", "")
            try:
                number = Decimal(text)
            except InvalidOperation:
                number = None
            if number is None or not number.is_finite():
                raise self.fail("YAML_NUMBER", f"unsupported number '{node.value}'", node, path)
            return number
        try:
            return self.loader.construct_object(node, deep=True)
        except yaml.YAMLError as exc:
            raise self.fail("YAML_VALUE", str(exc), node, path) from exc


def parse_yaml(text: str, file: str = "<string>") -> Document:
    """Parse one YAML document strictly. Raises :class:`CatalogError`."""
    if len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise CatalogError([Diagnostic("YAML_TOO_LARGE", f"file larger than {MAX_FILE_BYTES} bytes", file=file)])
    if "&" in text or "*" in text:
        # Only texts that can contain an anchor or alias pay for the token scan.
        try:
            for token in yaml.scan(text, Loader=_Composer):
                if isinstance(token, (yaml.AnchorToken, yaml.AliasToken)):
                    raise CatalogError([Diagnostic(
                        "YAML_ALIAS", "anchors and aliases are not supported", "error", file,
                        line=token.start_mark.line + 1,
                    )])
        except yaml.YAMLError:
            pass  # reported with its position by the composer below
    loader = _Composer(text)
    try:
        node = loader.get_single_node()
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        raise CatalogError([Diagnostic(
            "YAML_SYNTAX", str(getattr(exc, "problem", None) or exc), "error", file,
            line=mark.line + 1 if mark else None,
        )]) from exc
    finally:
        loader.dispose()
    if node is None:
        return Document(file, {}, {(): 1})
    reader = _Reader(file, yaml.SafeLoader(""))
    try:
        data = reader.build(node, (), 0)
    finally:
        reader.loader.dispose()
    return Document(file, data, reader.lines)


def _json_pairs(file: str):
    def hook(pairs: list[tuple[str, Any]]) -> dict:
        result: dict = {}
        for key, value in pairs:
            if key in result:
                raise CatalogError([Diagnostic("DUPLICATE_KEY", f"duplicate mapping key '{key}'", file=file)])
            result[key] = value
        return result
    return hook


def read_document(path: Path, display_name: str | None = None) -> Document:
    """Read a ``.yml``/``.yaml``/``.json`` file strictly."""
    name = display_name or path.name
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise CatalogError([Diagnostic("YAML_TOO_LARGE", f"file larger than {MAX_FILE_BYTES} bytes", file=name)])
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CatalogError([Diagnostic("FILE_UNREADABLE", f"cannot read file: {exc.__class__.__name__}", file=name)]) from exc
    if path.suffix == ".json":
        try:
            data = json.loads(text, object_pairs_hook=_json_pairs(name), parse_float=Decimal)
        except json.JSONDecodeError as exc:
            raise CatalogError([Diagnostic("JSON_SYNTAX", exc.msg, file=name, line=exc.lineno)]) from exc
        return Document(name, data if data is not None else {}, {(): 1})
    return parse_yaml(text, name)
