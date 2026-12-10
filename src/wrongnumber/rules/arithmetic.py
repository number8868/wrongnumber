"""WN301 integer division.

On Postgres, SQLite, SQL Server, Redshift and Trino, ``int / int`` is an
integer: ``COUNT(*) FILTER (...) / COUNT(*)`` is 0 for every share below 100%.
The classic victim is a percentage:
``SUM(CASE WHEN paid THEN 1 ELSE 0 END) * 100 / COUNT(*)`` silently rounds down.
"""

from __future__ import annotations

import re

from sqlglot import exp
from sqlglot.optimizer.scope import Scope

from ..engine import Context, rule
from .util import own_nodes, select_scopes, unparen

TRUNCATING = {"postgres", "sqlite", "tsql", "redshift", "trino", "presto", "athena", "materialize", "risingwave"}
INT_TYPE = re.compile(r"^(TINY|SMALL|MEDIUM|BIG|HUGE|U)?INT(EGER)?\d*\b|^(BIG|SMALL)?SERIAL\b|^INT\d|^LONG\b", re.I)


def is_integer(ctx: Context, scope: Scope, node: exp.Expression) -> bool:
    node = unparen(node)
    if isinstance(node, exp.Literal):
        return node.is_int
    if isinstance(node, exp.Column):
        return bool(INT_TYPE.match(ctx.column_type(scope, node).strip()))
    if isinstance(node, (exp.Cast, exp.TryCast)):
        return bool(INT_TYPE.match(node.to.sql().strip()))
    if isinstance(node, exp.Filter):  # COUNT(*) FILTER (WHERE ...)
        return is_integer(ctx, scope, node.this)
    if isinstance(node, (exp.Count, exp.Length)):
        return True
    if isinstance(node, exp.Sum) and (ctx.dialect or "").lower() in ("postgres", "redshift", "materialize"):
        # Postgres: SUM(smallint/int) is bigint, SUM(bigint) is numeric
        arg = unparen(node.this)
        if isinstance(arg, exp.Column) and re.match(r"^(BIGINT|INT8|BIGSERIAL)", ctx.column_type(scope, arg).strip(), re.I):
            return False
        return is_integer(ctx, scope, node.this)
    if isinstance(node, (exp.Sum, exp.Min, exp.Max, exp.Abs)):
        return is_integer(ctx, scope, node.this)
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Mod)):
        return is_integer(ctx, scope, node.this) and is_integer(ctx, scope, node.expression)
    if isinstance(node, exp.Neg):
        return is_integer(ctx, scope, node.this)
    if isinstance(node, exp.Case):
        branches = [i.args.get("true") for i in node.args.get("ifs") or []]
        if node.args.get("default") is not None:
            branches.append(node.args["default"])
        return bool(branches) and all(b is not None and is_integer(ctx, scope, b) for b in branches)
    if isinstance(node, exp.If):
        parts = [node.args.get("true"), node.args.get("false")]
        return all(p is not None and is_integer(ctx, scope, p) for p in parts)
    return False


@rule("WN301", "integer-division", "int / int truncates on Postgres, SQLite, SQL Server, Redshift and Trino.")
def integer_division(ctx: Context):
    dialect = (ctx.dialect or "").lower()
    if dialect and dialect not in TRUNCATING:
        return
    for scope in select_scopes(ctx.scopes):
        for div in own_nodes(scope.expression, exp.Div):
            if isinstance(div, exp.IntDiv):
                continue  # explicit DIV / // is intended
            if not (is_integer(ctx, scope, div.this) and is_integer(ctx, scope, div.expression)):
                continue
            where = f"on {dialect}" if dialect else "on Postgres, SQLite, SQL Server, Redshift and Trino"
            yield ctx.finding(
                "WN301",
                "warning" if dialect else "info",
                div,
                f"{ctx.render(div, 70)} divides two integers, which {where} drops the fraction "
                f"(7 / 2 = 3, and any share below 1 becomes 0).",
                hint=f"Make one side non-integer: {ctx.render(div.this, 40)} * 1.0 / {ctx.render(div.expression, 40)}, "
                f"or CAST(... AS DECIMAL).",
            )
