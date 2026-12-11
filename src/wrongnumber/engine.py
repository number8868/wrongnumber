"""Parse SQL, build per-statement context, and run every rule over it."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

from .db import Database
from .findings import Finding, Report
from .schema import Schema, guess_unique, norm

# ---------------------------------------------------------------------- rules


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    summary: str
    func: Callable[[Context], Iterable[Finding]]


RULES: dict[str, Rule] = {}


def rule(id: str, name: str, summary: str):
    """Register a rule. ``summary`` is one line for ``wrongnumber rules``."""

    def deco(func: Callable[[Context], Iterable[Finding]]):
        RULES[id] = Rule(id, name, summary, func)
        return func

    return deco


# -------------------------------------------------------------------- context


@dataclass
class Context:
    """Everything a rule may look at for one statement."""

    sql: str
    tree: exp.Expression
    dialect: str | None
    schema: Schema
    db: Database | None
    statement: int = 0
    scopes: list[Scope] = field(default_factory=list)
    qualified: bool = False

    # ---- reporting helpers

    def finding(self, rule_id: str, severity: str, node: exp.Expression | None, message: str, **kw) -> Finding:
        line, col = position(node, self.sql)
        return Finding(
            rule=rule_id,
            name=RULES[rule_id].name if rule_id in RULES else rule_id,
            severity=severity,
            message=message,
            line=line,
            col=col,
            snippet=self.render(node) if node is not None else "",
            statement=self.statement,
            **kw,
        )

    def render(self, node: exp.Expression, limit: int = 120) -> str:
        text = node.sql(dialect=self.dialect, identify=False)
        return text if len(text) <= limit else text[: limit - 1] + "…"

    # ---- schema helpers

    def base_table(self, scope: Scope, alias: str) -> str | None:
        """The real table name behind ``alias`` in ``scope``, if it is a table."""
        src = scope.sources.get(alias)
        if isinstance(src, exp.Table):
            return ".".join(p.name for p in src.parts[:-1] + [src.this]) if src.args.get("db") else src.name
        return None

    def column_nullable(self, scope: Scope, column: exp.Column) -> bool | None:
        table = self.base_table(scope, column.table)
        if table is None:
            return None
        col = self.schema.column(table, column.name)
        return col.nullable if col else None

    def column_type(self, scope: Scope, column: exp.Column) -> str:
        table = self.base_table(scope, column.table)
        if table is not None:
            col = self.schema.column(table, column.name)
            if col and col.type:
                return col.type.upper()
        t = column.type
        if t is not None and t.this != exp.DataType.Type.UNKNOWN:
            return t.sql().upper()
        return ""

    def unique(self, scope: Scope, alias: str, cols: set[str]) -> tuple[bool | None, str]:
        """Is ``alias`` (a table or derived table) unique on ``cols``?

        Returns ``(verdict, how)``. ``how`` is one of ``schema``, ``database``,
        ``derived``, ``guess`` or ``unknown`` and lets rules lower severity
        when the answer came from a naming heuristic.
        """
        cols = {norm(c) for c in cols}
        src = scope.sources.get(alias)
        if isinstance(src, Scope):
            verdict = derived_unique(src, cols)
            if verdict is None:
                passthrough = self._passthrough(src, cols)
                if passthrough is not None:
                    return passthrough
            return verdict, "derived"
        table = self.base_table(scope, alias)
        if table is None:
            return None, "unknown"
        t = self.schema.table(table)
        if t is not None:
            verdict = t.is_unique_on(cols)
            if verdict is True:
                return True, "schema"
            if self.schema.complete_keys:
                return False, "schema"  # the schema lists every key and none covers these columns
        if self.db is not None:
            verdict = self.db.is_unique(table, cols)
            if verdict is not None:
                return verdict, "database"
        if t is not None and t.unique_keys and self.schema.complete_keys:
            return False, "schema"
        if guess_unique(table, cols):
            return True, "guess"
        return None, "unknown"

    def _passthrough(self, src: Scope, cols: set[str]) -> tuple[bool | None, str] | None:
        """A CTE like ``SELECT id, name FROM customers WHERE ...`` keeps the keys of its one table."""
        select = src.expression
        if not isinstance(select, exp.Select) or select.args.get("joins") or select.args.get("group"):
            return None
        if len(src.selected_sources) != 1 or any(e.find(exp.AggFunc, exp.Window) for e in select.expressions):
            return None
        mapped = set()
        for e in select.expressions:
            inner = e.this if isinstance(e, exp.Alias) else e
            if isinstance(inner, exp.Column) and norm(e.alias_or_name) in cols:
                mapped.add(norm(inner.name))
        if not mapped:
            return None
        (inner_alias,) = src.selected_sources
        verdict, how = self.unique(src, inner_alias, mapped)
        return (verdict, how) if verdict is not None else None


def derived_unique(scope: Scope, cols: set[str]) -> bool | None:
    """Uniqueness of a subquery/CTE's output on output column names ``cols``."""
    select = scope.expression
    if not isinstance(select, exp.Select):
        return None
    outputs = {norm(e.alias_or_name): e for e in select.expressions}
    group = select.args.get("group")
    if group is None and any(e.find(exp.AggFunc) for e in select.expressions) and not select.find(exp.Window):
        return True  # one row
    if select.args.get("distinct") and not select.args["distinct"].args.get("on"):
        return set(outputs) <= cols or None
    if group is not None:
        keys = set()
        for g in group.expressions:
            for name, e in outputs.items():
                inner = e.this if isinstance(e, exp.Alias) else e
                if inner == g or (isinstance(g, exp.Literal) and g.is_int and list(outputs).index(name) == int(g.name) - 1):
                    keys.add(name)
                    break
            else:
                return None  # grouped by something not in the output
        return keys <= cols
    return None


def position(node: exp.Expression | None, sql: str = "") -> tuple[int | None, int | None]:
    """1-based line and column where ``node`` starts in ``sql``.

    sqlglot records each token's character offsets in ``meta``; the leftmost
    token under ``node`` is where the snippet starts.
    """
    if node is None:
        return None, None
    start = None
    for n in [node, *node.walk()]:
        meta = getattr(n, "_meta", None) or {}
        if "start" in meta:
            start = meta["start"] if start is None else min(start, meta["start"])
    if start is None:
        return None, None
    # The function name of e.g. SUM(...) is not a token of its own node: back up over it.
    head = sql[:start]
    stripped = head.rstrip()
    if stripped.endswith("(") and not isinstance(node, (exp.Paren, exp.Subquery)):
        i = len(stripped) - 1
        j = i
        while j > 0 and (sql[j - 1].isalnum() or sql[j - 1] == "_"):
            j -= 1
        if j < i and isinstance(node, exp.Func):
            start = j
    line = sql.count("\n", 0, start) + 1
    col = start - (sql.rfind("\n", 0, start) + 1) + 1
    return line, col


# ---------------------------------------------------------------------- check


def check(
    sql: str,
    *,
    dialect: str | None = None,
    schema: Schema | None = None,
    db: Database | None = None,
    rules: Iterable[str] | None = None,
    source: str = "<sql>",
) -> Report:
    """Run the rules over every statement in ``sql``."""
    from . import rules as _rules  # noqa: F401  (registers rules)

    if db is not None:
        dialect = dialect or db.dialect
        live = db.schema()
        schema = live.merge(schema) if schema else live
    schema = schema or Schema()
    selected = [RULES[r] for r in (rules or RULES)]
    report = Report(source, sql)
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except SqlglotError as e:
        report.errors.append("could not parse SQL: " + re.sub(r"\x1b\[[0-9;]*m", "", str(e)))
        return report
    for i, stmt in enumerate(s for s in statements if s is not None):
        ctx = build_context(sql, stmt, dialect, schema, db, i)
        for r in selected:
            try:
                report.findings.extend(r.func(ctx))
            except Exception as e:  # a buggy rule must not hide the others
                report.errors.append(f"rule {r.id} crashed on statement {i + 1}: {type(e).__name__}: {e}")
    report.findings = [f for f in report.findings if not suppressed(sql, f)]
    report.findings.sort(key=lambda f: (f.statement, f.line or 0, f.col or 0, f.rule))
    return report


_IGNORE = re.compile(r"wrongnumber:\s*ignore(?:\s+([A-Za-z0-9_,\s-]+))?", re.I)


def suppressed(sql: str, f: Finding) -> bool:
    """``-- wrongnumber: ignore`` (all rules) or ``-- wrongnumber: ignore WN101`` on the
    finding's line or the line above it."""
    if not f.line:
        return False
    lines = sql.splitlines()
    for ln in (f.line - 1, f.line - 2):
        if 0 <= ln < len(lines):
            m = _IGNORE.search(lines[ln])
            if m:
                ids = {x.strip().upper() for x in re.split(r"[,\s]+", m.group(1) or "") if x.strip()}
                if not ids or f.rule in ids or f.name.upper() in ids:
                    return True
    return False


def build_context(sql, stmt, dialect, schema, db, index) -> Context:
    tree, qualified = stmt, False
    try:
        tree = qualify(
            stmt.copy(),
            schema=schema.mapping() or None,
            dialect=dialect,
            validate_qualify_columns=False,
            identify=False,
        )
        qualified = True
    except Exception:
        tree = stmt
    try:
        tree = annotate_types(tree, schema=schema.mapping() or None, dialect=dialect)
    except Exception:
        pass
    try:
        scopes = traverse_scope(tree)
    except Exception:
        scopes = []
    return Context(sql, tree, dialect, schema, db, index, scopes, qualified)
