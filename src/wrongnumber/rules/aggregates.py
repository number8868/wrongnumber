"""Aggregates that run but answer a different question.

* WN102 ``sum-distinct``: ``SUM(DISTINCT amount)`` adds each *value* once, so
  two orders of 20.00 count as one. It is a common "fix" for join fan-out.
* WN104 ``count-star-left-join``: ``COUNT(*)`` after a LEFT JOIN counts 1 for
  rows with no match, so "orders per customer" is never 0.
* WN501 ``ungrouped-column``: a selected column that is neither grouped nor
  aggregated. SQLite and MySQL return a value from an arbitrary row.
"""

from __future__ import annotations

from sqlglot import exp

from ..engine import Context, rule
from .util import conjuncts, in_aggregate, own_columns, own_nodes, select_scopes


@rule("WN102", "sum-distinct", "SUM/AVG(DISTINCT x) collapses equal values from different rows.")
def sum_distinct(ctx: Context):
    for scope in select_scopes(ctx.scopes):
        for agg in own_nodes(scope.expression, (exp.Sum, exp.Avg)):
            if not isinstance(agg.this, exp.Distinct):
                continue
            inner = agg.this.expressions[0] if agg.this.expressions else agg.this
            fn = "SUM" if isinstance(agg, exp.Sum) else "AVG"
            yield ctx.finding(
                "WN102",
                "warning",
                agg,
                f"{ctx.render(agg)} uses each distinct value of {ctx.render(inner)} once: two different rows "
                f"with the same value count as one.",
                hint=f"If DISTINCT is there to undo a join that repeats rows, aggregate before the join instead "
                f"and use plain {fn}(...).",
            )


def _counts_rows(agg: exp.Count) -> bool:
    arg = agg.this
    return isinstance(arg, exp.Star) or (isinstance(arg, exp.Literal) and not arg.is_string)


@rule("WN104", "count-star-left-join", "COUNT(*) after a LEFT JOIN counts 1 for groups with no match.")
def count_star_left_join(ctx: Context):
    for scope in select_scopes(ctx.scopes):
        select = scope.expression
        group = select.args.get("group")
        if group is None:
            continue
        optional = [j.this.alias_or_name for j in select.args.get("joins") or [] if (j.side or "").upper() == "LEFT"]
        if not optional:
            continue
        group_tables = {c.table for g in group.expressions for c in own_columns(g, select)}
        if not group_tables or group_tables & set(optional):
            continue
        counts = [
            a for a in own_nodes(select, exp.Count) if _counts_rows(a) and not isinstance(a.parent, (exp.Window, exp.Filter))
        ]
        for agg in counts:
            right = optional[0]
            name = ctx.base_table(scope, right) or right
            yield ctx.finding(
                "WN104",
                "warning",
                agg,
                f"{ctx.render(agg)} counts the row the LEFT JOIN adds when {name} has no match, so groups "
                f"without any {name} row get 1 instead of 0.",
                hint=f"Count a column of {name} that is never NULL in a real match, e.g. COUNT({right}.<key>).",
            )


def _equal_columns(select: exp.Select, cols: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Columns equal to ``cols`` through ``a.x = b.y`` conditions in JOIN ... ON and WHERE."""
    pairs = []
    conds = [j.args["on"] for j in select.args.get("joins") or [] if j.args.get("on") is not None]
    if select.args.get("where") is not None:
        conds.append(select.args["where"].this)
    for cond in conds:
        for c in conjuncts(cond):
            if isinstance(c, exp.EQ) and isinstance(c.this, exp.Column) and isinstance(c.expression, exp.Column):
                pairs.append(((c.this.table, c.this.name.lower()), (c.expression.table, c.expression.name.lower())))
    out = set(cols)
    changed = True
    while changed:
        changed = False
        for a, b in pairs:
            for x, y in ((a, b), (b, a)):
                if x in out and y not in out:
                    out.add(y)
                    changed = True
    return out - cols


ARBITRARY_DIALECTS = {"sqlite", "mysql", "doris", "starrocks"}


@rule("WN501", "ungrouped-column", "A selected column is neither grouped nor aggregated.")
def ungrouped_column(ctx: Context):
    dialect = (ctx.dialect or "").lower()
    if dialect and dialect not in ARBITRARY_DIALECTS:
        return  # Postgres, DuckDB, Snowflake... reject the query outright
    for scope in select_scopes(ctx.scopes):
        select = scope.expression
        group = select.args.get("group")
        if group is None:
            continue
        aggs = list(own_nodes(select, exp.AggFunc))
        if dialect == "sqlite" and len(aggs) == 1 and isinstance(aggs[0], (exp.Max, exp.Min)):
            continue  # SQLite defines bare columns with a single MIN()/MAX(): the row holding the extreme
        grouped = {(g.table, g.name.lower()) for g in group.expressions if isinstance(g, exp.Column)}
        grouped |= _equal_columns(select, grouped)  # GROUP BY m.team_id with JOIN t ON t.id = m.team_id
        grouped_exprs = {g.sql().lower() for g in group.expressions}
        by_table: dict[str, set[str]] = {}
        for t, n in grouped:
            by_table.setdefault(t, set()).add(n)
        reported: set[tuple[str, str]] = set()
        for proj in select.expressions:
            inner = proj.this if isinstance(proj, exp.Alias) else proj
            if inner.sql().lower() in grouped_exprs:
                continue
            for col in own_columns(inner, select):
                key = (col.table, col.name.lower())
                if key in grouped or key in reported or in_aggregate(col, inner.parent):
                    continue
                if col.table and by_table.get(col.table):
                    unique, _ = ctx.unique(scope, col.table, by_table[col.table])
                    if unique:
                        continue  # grouped by a key of this table: the value is determined
                reported.add(key)
                yield ctx.finding(
                    "WN501",
                    "warning" if dialect else "info",
                    col,
                    f"{ctx.render(col)} is not in GROUP BY and not aggregated, so each group shows the value "
                    f"from an arbitrary row.",
                    hint=f"Add {ctx.render(col)} to GROUP BY, or wrap it in an aggregate such as MAX(...).",
                )
