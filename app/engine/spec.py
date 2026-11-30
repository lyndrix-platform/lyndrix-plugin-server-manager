"""A small declarative schema kit.

One definition serves three purposes: strict validation of catalog files
(unknown keys are errors), collection of references and expressions for the
later checks, and export as JSON Schema (``schemas/v3/*.json``).
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from typing import Any, Callable, Mapping, Sequence

from .expr import check_expr, check_message
from .timecalc import parse_instant
from .diagnostics import EvalError

ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$"
_ID = re.compile(ID_PATTERN)


class Checker:
    """Collects problems, references and expressions while a spec is applied."""

    def __init__(self) -> None:
        self.problems: list[tuple[str, str, tuple]] = []
        self.references: list[tuple[str, str, tuple]] = []

    def error(self, code: str, message: str, path: tuple) -> None:
        self.problems.append((code, message, path))

    def reference(self, section: str, item_id: Any, path: tuple) -> None:
        self.references.append((section, str(item_id), path))

    def expression(self, node: Any, path: tuple, variables: Sequence[str]) -> None:
        problems, references = check_expr(node, variables, path)
        self.problems.extend(problems)
        self.references.extend(references)


class Spec:
    """Base class: ``check`` validates, ``schema`` renders JSON Schema."""

    description: str = ""

    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        raise NotImplementedError

    def schema(self) -> dict:
        raise NotImplementedError

    def doc(self, text: str) -> "Spec":
        self.description = text
        return self

    def _described(self, schema: dict) -> dict:
        if self.description:
            schema = {"description": self.description, **schema}
        return schema


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, Mapping):
        return "mapping"
    if isinstance(value, (list, tuple)):
        return "list"
    if isinstance(value, (int, Decimal, float)):
        return "number"
    return type(value).__name__


class Any_(Spec):
    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        return None

    def schema(self) -> dict:
        return self._described({})


class Str(Spec):
    def __init__(self, enum: Sequence[str] | None = None, max_length: int = 4000) -> None:
        self.enum = tuple(enum) if enum else None
        self.max_length = max_length

    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        if not isinstance(value, str):
            checker.error("INVALID_TYPE", f"expected text, got {_type_name(value)}", path)
        elif self.enum and value not in self.enum:
            checker.error("INVALID_VALUE", f"'{value}' is not one of: {', '.join(self.enum)}", path)
        elif len(value) > self.max_length:
            checker.error("INVALID_VALUE", f"text longer than {self.max_length} characters", path)

    def schema(self) -> dict:
        schema: dict = {"type": "string"}
        if self.enum:
            schema["enum"] = list(self.enum)
        return self._described(schema)


class Ident(Spec):
    """An identifier: letters, digits, ``_ . : -``; at most 96 characters."""

    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            checker.error("INVALID_TYPE", f"expected an identifier, got {_type_name(value)}", path)
        elif not _ID.match(str(value)):
            checker.error("INVALID_ID", f"'{value}' is not a valid identifier", path)

    def schema(self) -> dict:
        return self._described({"type": ["string", "integer"], "pattern": ID_PATTERN})


class Ref(Ident):
    """An identifier that must exist in another catalog section."""

    def __init__(self, section: str) -> None:
        self.section = section

    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        before = len(checker.problems)
        super().check(value, path, checker)
        if len(checker.problems) == before:
            checker.reference(self.section, value, path)

    def schema(self) -> dict:
        schema = super().schema()
        schema["x-ref-section"] = self.section
        return schema


class Bool(Spec):
    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        if not isinstance(value, bool):
            checker.error("INVALID_TYPE", f"expected true/false, got {_type_name(value)}", path)

    def schema(self) -> dict:
        return self._described({"type": "boolean"})


class Num(Spec):
    def __init__(self, integer: bool = False, minimum: Any = None) -> None:
        self.integer = integer
        self.minimum = minimum

    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, Decimal, float)):
            checker.error("INVALID_TYPE", f"expected a number, got {_type_name(value)}", path)
        elif self.integer and not isinstance(value, int):
            checker.error("INVALID_TYPE", "expected a whole number", path)
        elif self.minimum is not None and value < self.minimum:
            checker.error("INVALID_VALUE", f"must be at least {self.minimum}", path)

    def schema(self) -> dict:
        schema: dict = {"type": "integer" if self.integer else "number"}
        if self.minimum is not None:
            schema["minimum"] = self.minimum
        return self._described(schema)


class Date(Spec):
    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        if isinstance(value, (dt.date, dt.datetime)):
            return
        try:
            parse_instant(value)
        except EvalError:
            checker.error("INVALID_DATE", f"expected an ISO date, got '{value}'", path)

    def schema(self) -> dict:
        return self._described({"type": "string", "format": "date-time"})


class Expr(Spec):
    """An expression of the rule language; ``variables`` are extra bound names."""

    def __init__(self, *variables: str, deferred: bool = False) -> None:
        self.variables = variables
        # Deferred expressions are checked by the owning object's validator,
        # which knows the names bound by `let`, `for_each` and the like.
        self.deferred = deferred

    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        if not self.deferred:
            checker.expression(value, path, self.variables)

    def schema(self) -> dict:
        return self._described({"$ref": "expression.schema.json"})


class Message(Spec):
    """Display text with ``{placeholder}`` interpolation, or a locale mapping."""

    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        texts = value.values() if isinstance(value, Mapping) else [value]
        for text in texts:
            if not isinstance(text, str):
                checker.error("INVALID_TYPE", "expected text or a mapping locale → text", path)
                return
            problem = check_message(text)
            if problem:
                checker.error("INVALID_MESSAGE", problem, path)

    def schema(self) -> dict:
        return self._described({"oneOf": [{"type": "string"},
                                          {"type": "object", "additionalProperties": {"type": "string"}}]})


class List(Spec):
    def __init__(self, item: Spec, min_items: int = 0, max_items: int = 5000) -> None:
        self.item = item
        self.min_items = min_items
        self.max_items = max_items

    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        if not isinstance(value, (list, tuple)):
            checker.error("INVALID_TYPE", f"expected a list, got {_type_name(value)}", path)
            return
        if not self.min_items <= len(value) <= self.max_items:
            checker.error("INVALID_VALUE", f"expected {self.min_items}..{self.max_items} entries, got {len(value)}", path)
            return
        for index, item in enumerate(value):
            self.item.check(item, path + (index,), checker)

    def schema(self) -> dict:
        schema: dict = {"type": "array", "items": self.item.schema()}
        if self.min_items:
            schema["minItems"] = self.min_items
        return self._described(schema)


class Map(Spec):
    def __init__(self, value: Spec) -> None:
        self.value = value

    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        if not isinstance(value, Mapping):
            checker.error("INVALID_TYPE", f"expected a mapping, got {_type_name(value)}", path)
            return
        for key, item in value.items():
            self.value.check(item, path + (key,), checker)

    def schema(self) -> dict:
        return self._described({"type": "object", "additionalProperties": self.value.schema()})


class Obj(Spec):
    """A mapping with declared keys. Undeclared keys are errors unless ``extra`` is set."""

    def __init__(self, fields: Mapping[str, Spec], required: Sequence[str] = (),
                 extra: Spec | None = None,
                 validate: Callable[[Mapping, tuple, Checker], None] | None = None) -> None:
        self.fields = dict(fields)
        self.required = tuple(required)
        self.extra = extra
        self.validate = validate

    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        if not isinstance(value, Mapping):
            checker.error("INVALID_TYPE", f"expected a mapping, got {_type_name(value)}", path)
            return
        for key in self.required:
            if key not in value:
                checker.error("MISSING_KEY", f"required key '{key}' is missing", path)
        for key, item in value.items():
            spec = self.fields.get(key)
            if spec is not None:
                spec.check(item, path + (key,), checker)
            elif self.extra is not None:
                self.extra.check(item, path + (key,), checker)
            else:
                known = ", ".join(sorted(self.fields))
                checker.error("UNKNOWN_KEY", f"unknown key '{key}' (known keys: {known})", path + (key,))
        if self.validate is not None:
            self.validate(value, path, checker)

    def schema(self) -> dict:
        schema: dict = {
            "type": "object",
            "properties": {name: spec.schema() for name, spec in self.fields.items()},
            "additionalProperties": self.extra.schema() if self.extra is not None else False,
        }
        if self.required:
            schema["required"] = list(self.required)
        return self._described(schema)


class OneOf(Spec):
    """The first alternative that accepts the value; otherwise its closest errors."""

    def __init__(self, *alternatives: Spec) -> None:
        self.alternatives = alternatives

    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        best: Checker | None = None
        for spec in self.alternatives:
            trial = Checker()
            spec.check(value, path, trial)
            if not trial.problems:
                checker.references.extend(trial.references)
                return
            if best is None or len(trial.problems) < len(best.problems):
                best = trial
        assert best is not None
        checker.problems.extend(best.problems)

    def schema(self) -> dict:
        return self._described({"anyOf": [spec.schema() for spec in self.alternatives]})


class Null(Spec):
    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        if value is not None:
            checker.error("INVALID_TYPE", f"expected null, got {_type_name(value)}", path)

    def schema(self) -> dict:
        return self._described({"type": "null"})


class Lazy(Spec):
    """Forward reference for recursive structures (fields inside fields)."""

    def __init__(self, resolve: Callable[[], Spec], name: str) -> None:
        self._resolve = resolve
        self.name = name

    def check(self, value: Any, path: tuple, checker: Checker) -> None:
        self._resolve().check(value, path, checker)

    def schema(self) -> dict:
        return {"$ref": f"#/$defs/{self.name}"}


def optional(spec: Spec) -> Spec:
    return OneOf(Null(), spec)
