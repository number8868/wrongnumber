"""WN401 date upper bound on a timestamp.

``created_at BETWEEN '2025-01-01' AND '2025-01-31'`` compares a timestamp with
midnight of Jan 31, so everything that happened on Jan 31 after 00:00:00 is
left out: a month of revenue that is short by one day.
"""

from __future__ import annotations

import datetime as dt

from sqlglot import exp
from sqlglot.optimizer.scope import Scope

from ..engine import Context, rule
from .util import date_literal, own_nodes, select_scopes, unparen

TIMESTAMP_WORDS = ("TIMESTAMP", "DATETIME")


def _is_timestamp(ctx: Context, scope: Scope, node: exp.Expression) -> bool:
    node = unparen(node)
    return isinstance(node, exp.Column) and any(w in ctx.column_type(scope, node) for w in TIMESTAMP_WORDS)


def _excluded_rows(ctx: Context, scope: Scope, col: exp.Column, day: str) -> int | None:
    table = ctx.base_table(scope, col.table)
    if ctx.db is None or table is None or day >= "9999-12-31":
        return None
    nxt = (dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()
    c = exp.column(col.name)
    q = (
        exp.select("COUNT(*)")
        .from_(exp.to_table(table))
        .where(
            exp.and_(
                exp.GT(this=c.copy(), expression=exp.Literal.string(day)),
                exp.LT(this=c.copy(), expression=exp.Literal.string(nxt)),
            )
        )
    )
    try:
        return int(ctx.db.query(q.sql(dialect=ctx.db.dialect))[0][0])
    except Exception:
        return None


@rule("WN401", "date-upper-bound", "A timestamp compared with `<= 'YYYY-MM-DD'` loses most of the last day.")
def date_upper_bound(ctx: Context):
    for scope in select_scopes(ctx.scopes):
        candidates: list[tuple[exp.Expression, exp.Expression, str]] = []
        for node in own_nodes(scope.expression, (exp.LTE, exp.GTE, exp.Between)):
            if isinstance(node, exp.Between):
                day = date_literal(node.args.get("high"))
                if day:
                    candidates.append((node, node.this, day))
            elif isinstance(node, exp.LTE):
                day = date_literal(node.expression)
                if day:
                    candidates.append((node, node.this, day))
            else:  # 'YYYY-MM-DD' >= col
                day = date_literal(node.this)
                if day:
                    candidates.append((node, node.expression, day))
        for node, col, day in candidates:
            if not _is_timestamp(ctx, scope, col):
                continue
            col = unparen(col)
            if day >= "9999-12-31":
                continue  # an "open-ended" sentinel, nothing after it
            nxt = (dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()
            missed = _excluded_rows(ctx, scope, col, day)
            if missed == 0:
                continue  # every value on that day is at midnight: no row is lost today
            f = ctx.finding(
                "WN401",
                "warning",
                node,
                f"{ctx.render(col)} is a timestamp, so the upper bound '{day}' means {day} 00:00:00 and "
                f"everything later that day is excluded.",
                hint=f"Use a half-open range: {ctx.render(col)} < '{nxt}'.",
            )
            if missed:
                name = ctx.base_table(scope, col.table) or col.table
                f.evidence = f"{missed:,} {name} rows have {col.name} on {day} after midnight; this range leaves them out."
            yield f
