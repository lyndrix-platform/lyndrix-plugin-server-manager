"""Diagnostics — every catalog problem is a coded, located message."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

SEVERITIES = ("error", "warning", "info")


def format_path(path: Sequence[object]) -> str:
    """``("products", 2, "variants", 0)`` → ``products[2].variants[0]``."""
    out = ""
    for part in path:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else str(part)
    return out


@dataclass(frozen=True)
class Diagnostic:
    """One finding of the catalog checks, with file and field position."""

    code: str
    message: str
    severity: str = "error"
    file: str | None = None
    path: str = ""
    line: int | None = None

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "file": self.file,
            "path": self.path,
            "line": self.line,
        }

    def __str__(self) -> str:
        where = self.file or "<catalog>"
        if self.line:
            where += f":{self.line}"
        if self.path:
            where += f" ({self.path})"
        return f"{self.severity.upper()} {self.code} {where}: {self.message}"


class CatalogError(Exception):
    """A catalog cannot be activated. Carries every diagnostic found."""

    def __init__(self, diagnostics: Iterable[Diagnostic]) -> None:
        self.diagnostics = tuple(diagnostics)
        errors = [d for d in self.diagnostics if d.severity == "error"]
        head = str(errors[0]) if errors else "catalog rejected"
        more = f" (+{len(errors) - 1} more)" if len(errors) > 1 else ""
        super().__init__(head + more)


class EvalError(Exception):
    """A technical evaluation error — never a business outcome.

    Raised for type and unit mismatches, exceeded limits and similar. The
    evaluation reports it separately from the six check outcomes.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
