"""Turn a report into text an LLM can act on (for text-to-SQL repair loops)."""

from __future__ import annotations

from .findings import Report


def feedback(report: Report, min_severity: str = "warning") -> str:
    """A short repair prompt, or ``""`` when nothing at ``min_severity`` or worse was found.

    Typical use in a text-to-SQL loop::

        report = wrongnumber.check(sql, schema=schema, dialect="postgres")
        note = wrongnumber.feedback(report)
        if note:
            sql = llm(f"{question}\\n\\nYour previous SQL:\\n{sql}\\n\\n{note}")
    """
    order = {"error": 0, "warning": 1, "info": 2}
    items = [f for f in report.findings if order[f.severity] <= order[min_severity]]
    if not items:
        return ""
    lines = [
        "The SQL runs, but a static check found problems that make the result wrong:",
    ]
    for i, f in enumerate(items, 1):
        where = f" (line {f.line})" if f.line else ""
        lines.append(f"{i}. [{f.rule} {f.name}]{where} {f.message}")
        if f.evidence:
            lines.append(f"   Measured on the data: {f.evidence}")
        if f.hint:
            lines.append(f"   Fix: {f.hint}")
    lines.append("Rewrite the query so that it answers the question without these problems.")
    return "\n".join(lines)
