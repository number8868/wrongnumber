"""Parse SQL, build per-statement context, and run every rule over it."""

from __future__ import annotations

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
        line, col = position(node)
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
            return ".".join(p.name for p in src.parts) if src.args.get("db") else src.name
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
            return derived_unique(src, cols), "derived"
        table = self.base_table(scope, alias)
        if table is None:
            return None, "unknown"
        t = self.schema.table(table)
        if t is not None:
            verdict = t.is_unique_on(cols)
            if verdict is True:
                return True, "schema"
            if verdict is False and self.schema.complete_keys:
                return False, "schema"
        if self.db is not None:
            verdict = self.db.is_unique(table, cols)
            if verdict is not None:
                return verdict, "database"
        if t is not None and t.unique_keys and self.schema.complete_keys:
            return False, "schema"
        if guess_unique(table, cols):
            return True, "guess"
        return None, "unknown"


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


def position(node: exp.Expression | None) -> tuple[int | None, int | None]:
    if node is None:
        return None, None
    best = None
    for n in [node, *node.find_all(exp.Identifier)]:
        meta = n.meta if hasattr(n, "meta") else None
        if meta and "line" in meta:
            key = (meta["line"], meta.get("col", 0))
            best = key if best is None or key < best else best
    return best if best else (None, None)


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
    report = Report(source)
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except SqlglotError as e:
        report.errors.append(f"could not parse SQL: {e}")
        return report
    for i, stmt in enumerate(s for s in statements if s is not None):
        ctx = build_context(sql, stmt, dialect, schema, db, i)
        for r in selected:
            try:
                report.findings.extend(r.func(ctx))
            except Exception as e:  # a buggy rule must not hide the others
                report.errors.append(f"rule {r.id} crashed on statement {i + 1}: {type(e).__name__}: {e}")
    report.findings.sort(key=lambda f: (f.statement, f.line or 0, f.col or 0, f.rule))
    return report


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
