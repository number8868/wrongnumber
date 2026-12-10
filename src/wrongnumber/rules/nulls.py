"""NULL traps: predicates that quietly drop or keep the wrong rows.

* WN201 ``left-join-filtered``: a WHERE condition on the optional side of an
  outer join throws away the unmatched rows the outer join was written to keep.
* WN202 ``not-in-null``: ``x NOT IN (SELECT y ...)`` is never true once ``y``
  contains a NULL, so the query returns no rows.
* WN203 ``compare-null``: ``x = NULL`` is never true; ``IS NULL`` was meant.
* WN204 ``not-equal-drops-null``: ``status <> 'refunded'`` also drops rows
  whose status is NULL.
"""

from __future__ import annotations

import sqlite3

from sqlglot import exp
from sqlglot.optimizer.scope import Scope

from ..engine import Context, rule
from .util import conjuncts, is_null, is_null_check, own_columns, own_nodes, scope_of, select_scopes, unparen

COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Like, exp.ILike, exp.In, exp.Between)
NULL_SAFE = (exp.Coalesce, exp.Case, exp.If, exp.NullSafeEQ, exp.NullSafeNEQ, exp.Is, exp.Nullif)


# --------------------------------------------------------------------- WN201


def _nullable_sides(select: exp.Select) -> dict[str, str]:
    """alias -> the outer join that can fill it with NULLs."""
    out: dict[str, str] = {}
    from_ = select.args.get("from_")
    seen = [from_.this.alias_or_name] if from_ is not None else []
    for join in select.args.get("joins") or []:
        side = (join.side or "").upper()
        alias = join.this.alias_or_name
        if side in ("LEFT", "FULL"):
            out.setdefault(alias, f"{side} JOIN {alias}")
        if side in ("RIGHT", "FULL"):
            for a in seen:
                out.setdefault(a, f"{side} JOIN {alias}")
        seen.append(alias)
    return out


_SQLITE = sqlite3.connect(":memory:")


def _evaluate_with_nulls(node: exp.Expression, alias: str, select: exp.Select) -> bool | None:
    """Replace ``alias``'s columns by NULL and evaluate the predicate.

    Returns True when it cannot be true (the row is rejected), False when it can,
    None when the predicate still depends on other columns or cannot be evaluated.
    """
    if node.find(exp.Subquery, exp.Exists, exp.Query) is not None:
        return None
    mine = own_columns(node, select)
    if not mine or any(c.table != alias for c in mine):
        return None
    probe = node.copy().transform(lambda n: exp.Null() if isinstance(n, exp.Column) else n)
    try:
        (value,) = _SQLITE.execute(f"SELECT ({probe.sql(dialect='sqlite')}) IS TRUE").fetchone()
    except sqlite3.Error:
        return None
    return not value


def _rejects_nulls(node: exp.Expression, alias: str, select: exp.Select) -> bool:
    """Is ``node`` false/unknown whenever every column of ``alias`` is NULL?"""
    node = unparen(node)
    if isinstance(node, exp.Not) and isinstance(unparen(node.this), exp.Is):
        return False  # `b.id IS NOT NULL` is an explicit, intended inner join
    exact = _evaluate_with_nulls(node, alias, select)
    if exact is not None:
        return exact
    if isinstance(node, exp.Or):
        return _rejects_nulls(node.this, alias, select) and _rejects_nulls(node.expression, alias, select)
    if isinstance(node, exp.And):
        return _rejects_nulls(node.this, alias, select) or _rejects_nulls(node.expression, alias, select)
    if isinstance(node, exp.Not):
        inner = unparen(node.this)
        if isinstance(inner, exp.Is):  # IS NOT NULL: equivalent to an inner join, usually on purpose
            return False
        node = inner
    if not isinstance(node, COMPARISONS):
        return False
    if any(isinstance(n, NULL_SAFE) for n in node.walk()):
        return False
    return any(c.table == alias for c in own_columns(node, select))


@rule(
    "WN201",
    "left-join-filtered",
    "A WHERE condition on the optional side of an outer join turns it into an inner join.",
)
def left_join_filtered(ctx: Context):
    for scope in select_scopes(ctx.scopes):
        select = scope.expression
        where = select.args.get("where")
        if where is None:
            continue
        sides = _nullable_sides(select)
        if not sides:
            continue
        for cond in conjuncts(where.this):
            for alias, join in sides.items():
                if _rejects_nulls(cond, alias, select):
                    name = ctx.base_table(scope, alias) or alias
                    yield ctx.finding(
                        "WN201",
                        "warning",
                        cond,
                        f"WHERE {ctx.render(cond, 60)} is never true for rows the {join} added without a match, "
                        f"so those rows are dropped and the {join.split()[0]} JOIN behaves like an inner join.",
                        hint=f"Move the condition on {name} into the JOIN's ON clause, or write INNER JOIN if "
                        f"unmatched rows should be excluded.",
                    )
                    break


# --------------------------------------------------------------------- WN202


def _null_count(ctx: Context, scope: Scope, column: exp.Column) -> int | None:
    table = ctx.base_table(scope, column.table)
    if ctx.db is None or table is None:
        return None
    try:
        q = exp.select("COUNT(*)").from_(exp.to_table(table)).where(exp.column(column.name).is_(exp.null()))
        return int(ctx.db.query(q.sql(dialect=ctx.db.dialect))[0][0])
    except Exception:
        return None


@rule("WN202", "not-in-null", "NOT IN over a subquery that can return NULL matches nothing.")
def not_in_null(ctx: Context):
    for scope in select_scopes(ctx.scopes):
        for node in own_nodes(scope.expression, exp.Not):
            pred = unparen(node.this)
            if not isinstance(pred, exp.In):
                continue
            sub = pred.args.get("query")
            inner = sub.this if isinstance(sub, exp.Subquery) else sub
            if not isinstance(inner, exp.Select) or not inner.expressions:
                continue
            out = inner.expressions[0]
            out = out.this if isinstance(out, exp.Alias) else out
            while isinstance(out, (exp.Cast, exp.TryCast, exp.Paren)):  # CAST(NULL AS ...) is still NULL
                out = out.this
            if not isinstance(out, exp.Column):
                continue
            inner_scope = scope_of(ctx.scopes, inner) or scope
            where = inner.args.get("where")
            if where is not None and any(
                (isinstance(c, exp.Not) and is_null_check(c.this, out)) or _rejects_nulls(c, out.table, inner)
                for c in conjuncts(where.this)
                if any(x.table == out.table and x.name.lower() == out.name.lower() for x in own_columns(c, inner))
            ):
                continue
            nullable = ctx.column_nullable(inner_scope, out)
            if out.table in _nullable_sides(inner):
                nullable = True  # an outer join fills this column with NULL for unmatched rows
            if nullable is False:
                continue
            nulls = _null_count(ctx, inner_scope, out)
            severity = "error" if nullable or (nulls or 0) > 0 else "warning"
            f = ctx.finding(
                "WN202",
                severity,
                node,
                f"If {ctx.render(out)} contains a NULL, `{ctx.render(pred.this)} NOT IN (...)` is never true "
                f"and the query returns no rows.",
                hint="Use NOT EXISTS (SELECT 1 FROM ... WHERE ... = outer.col), or add "
                f"WHERE {ctx.render(out)} IS NOT NULL inside the subquery.",
            )
            if nulls is not None:
                f.evidence = f"{ctx.render(out)} has {nulls:,} NULL value{'s' * (nulls != 1)} in this database."
                if nulls == 0:
                    f.severity = "info"  # a latent trap: correct today, wrong after the first NULL
            yield f


# --------------------------------------------------------------------- WN203


@rule("WN203", "compare-null", "`= NULL` and `<> NULL` are never true.")
def compare_null(ctx: Context):
    for node in ctx.tree.find_all(exp.EQ, exp.NEQ):
        if not (is_null(node.this) or is_null(node.expression)):
            continue
        if isinstance(node.parent, (exp.Update, exp.OnConflict)) or node.find_ancestor(exp.Set) is not None:
            continue  # SET col = NULL is an assignment
        op = "IS NULL" if isinstance(node, exp.EQ) else "IS NOT NULL"
        other = node.expression if is_null(node.this) else node.this
        yield ctx.finding(
            "WN203",
            "error",
            node,
            f"{ctx.render(node)} is never true: comparing anything with NULL gives NULL.",
            hint=f"Write {ctx.render(other)} {op}.",
        )


# --------------------------------------------------------------------- WN204


def _not_equal_column(node: exp.Expression) -> exp.Column | None:
    node = unparen(node)
    if isinstance(node, (exp.Like, exp.ILike, exp.In)) and node.args.get("negate"):
        inner = node.copy()
        inner.set("negate", None)
        node = exp.Not(this=inner)
    if isinstance(node, exp.NEQ):
        for a, b in ((node.this, node.expression), (node.expression, node.this)):
            if isinstance(a, exp.Column) and isinstance(b, exp.Literal):
                return a
    if isinstance(node, exp.Not):
        inner = unparen(node.this)
        if isinstance(inner, exp.EQ) and isinstance(inner.this, exp.Column) and isinstance(inner.expression, exp.Literal):
            return inner.this
        if isinstance(inner, exp.In) and isinstance(inner.this, exp.Column) and not inner.args.get("query"):
            if inner.expressions and all(isinstance(e, exp.Literal) for e in inner.expressions):
                return inner.this
        if isinstance(inner, (exp.Like, exp.ILike)) and isinstance(inner.this, exp.Column):
            return inner.this
    return None


@rule("WN204", "not-equal-drops-null", "`col <> 'x'` also drops rows where col is NULL.")
def not_equal_drops_null(ctx: Context):
    for scope in select_scopes(ctx.scopes):
        where = scope.expression.args.get("where")
        if where is None:
            continue
        for cond in conjuncts(where.this):
            col = _not_equal_column(cond)
            if col is None or ctx.column_nullable(scope, col) is not True:
                continue
            nulls = _null_count(ctx, scope, col)
            if nulls == 0:
                continue  # nullable on paper, but nothing is dropped today
            f = ctx.finding(
                "WN204",
                "warning",
                cond,
                f"{ctx.render(cond, 60)} also removes every row where {ctx.render(col)} is NULL, "
                f"because NULL <> anything is not true.",
                hint=f"If those rows should stay, write ({ctx.render(cond, 60)} OR {ctx.render(col)} IS NULL).",
            )
            if nulls:
                name = ctx.base_table(scope, col.table) or col.table
                f.evidence = f"{nulls:,} rows of {name} have {col.name} NULL and are dropped."
            yield f
