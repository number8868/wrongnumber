"""The result types every rule produces."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

SEVERITIES = ("error", "warning", "info")


@dataclass
class Finding:
    """One problem in one statement.

    ``severity`` is ``error`` when the rule is certain the number is wrong
    (for example, a fan-out proven by schema keys or by the database),
    ``warning`` when it is likely, and ``info`` when it depends on intent.
    """

    rule: str
    name: str
    severity: str
    message: str
    hint: str = ""
    line: int | None = None
    col: int | None = None
    snippet: str = ""
    evidence: str = ""
    statement: int = 0
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Report:
    """All findings for one SQL text (possibly several statements)."""

    source: str
    sql: str = ""
    findings: list[Finding] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # parse failures etc.

    @property
    def worst(self) -> str | None:
        for sev in SEVERITIES:
            if any(f.severity == sev for f in self.findings):
                return sev
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "findings": [f.to_dict() for f in self.findings],
            "errors": self.errors,
        }
