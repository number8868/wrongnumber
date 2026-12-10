"""WN101 join fan-out: aggregates that count the same row more than once.

``SUM(orders.amount)`` after ``JOIN order_items`` adds each order's amount
once per item. The query runs and returns a plausible, inflated number. This
is the most common silent error in hand-written and LLM-written SQL alike.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from sqlglot import exp
from sqlglot.optimizer.scope import Scope

from ..engine import Context, derived_unique, rule
from ..schema import norm
from .util import conjuncts, own_nodes

AGGS = (exp.Sum, exp.Avg, exp.Count)


@dataclass
class Edge:
    other: str
    my_cols: set[str]
    other_cols: set[str]


@dataclass
class Cause:
    via: str  # alias of the table that multiplies rows
    cols: set[str]
    definite: bool
    how: str


@dataclass
class JoinGraph:
    aliases: list[str]
    edges: dict[str, list[Edge]] = field(default_factory=dict)
    pinned: dict[str, set[str]] = field(default_factory=dict)
    grouped: dict[str, set[str]] = field(default_factory=dict)


def build_graph(scope: Scope) -> JoinGraph:
    select = scope.expression
    aliases = list(scope.selected_sources)
    g = JoinGraph(aliases, {a: [] for a in aliases}, {a: set() for a in aliases}, {a: set() for a in aliases})
    pairs: dict[tuple[str, str], tuple[set[str], set[str]]] = {}

    def add_eq(left: exp.Expression, right: exp.Expression) -> None:
        lc, rc = isinstance(left, exp.Column), isinstance(right, exp.Column)
        if lc and rc and left.table in g.edges and right.table in g.edges and left.table != right.table:
            a, b = left.table, right.table
            key = (a, b) if a < b else (b, a)
            cols = pairs.setdefault(key, (set(), set()))
            if a < b:
                cols[0].add(norm(left.name))
                cols[1].add(norm(right.name))
            else:
                cols[0].add(norm(right.name))
                cols[1].add(norm(left.name))
        elif lc and left.table in g.pinned and _constant(right):
            g.pinned[left.table].add(norm(left.name))
        elif rc and right.table in g.pinned and _constant(left):
            g.pinned[right.table].add(norm(right.name))

    conditions: list[exp.Expression] = []
    for join in select.args.get("joins") or []:
        if join.args.get("on") is not None:
            conditions.append(join.args["on"])
        using = join.args.get("using")
        if using:
            right = join.this.alias_or_name
            for ident in using:
                name = norm(ident.name)
                for other in aliases:
                    if other != right:
                        add_eq(exp.column(name, table=other), exp.column(name, table=right))
                        break
    if select.args.get("where") is not None:
        conditions.append(select.args["where"].this)
    for cond in conditions:
        for c in conjuncts(cond):
            if isinstance(c, exp.EQ):
                add_eq(c.this, c.expression)
    for (a, b), (ca, cb) in pairs.items():
        g.edges[a].append(Edge(b, ca, cb))
        g.edges[b].append(Edge(a, cb, ca))
    group = select.args.get("group")
    if group is not None:
        for e in group.expressions:
            if isinstance(e, exp.Column) and e.table in g.grouped:
                g.grouped[e.table].add(norm(e.name))
    return g


def _counts_a_key(ctx: Context, scope: Scope, agg: exp.Expression) -> bool:
    """COUNT(t.id) where id is a key of t: the author is counting t's rows."""
    arg = agg.this if isinstance(agg, exp.Count) else None
    if not isinstance(arg, exp.Column) or not arg.table:
        return False
    return ctx.unique(scope, arg.table, {arg.name})[0] is True


def _constant(node: exp.Expression) -> bool:
    return isinstance(node, (exp.Literal, exp.Null, exp.Boolean, exp.Placeholder, exp.Parameter)) or (
        isinstance(node, exp.Cast) and isinstance(node.this, exp.Literal)
    )


def multipliers(ctx: Context, scope: Scope, g: JoinGraph, start: str) -> list[Cause]:
    """Tables whose join repeats rows of ``start`` (within one output group)."""
    causes: list[Cause] = []
    seen = {start}
    queue = deque([start])
    while queue:
        u = queue.popleft()
        for edge in g.edges[u]:
            v = edge.other
            if v in seen:
                continue
            seen.add(v)
            queue.append(v)
            cols = edge.other_cols | g.pinned[v] | g.grouped[v]
            verdict, how = ctx.unique(scope, v, cols)
            if verdict is False:
                causes.append(Cause(v, edge.other_cols, True, how))
            elif verdict is None:
                causes.append(Cause(v, edge.other_cols, False, how))
    for other in g.aliases:  # not connected at all: a cross join
        if other in seen:
            continue
        src = scope.sources.get(other)
        if isinstance(src, Scope) and derived_unique(src, set()) is True:
            continue  # a one-row subquery, e.g. (SELECT max(x) ...)
        causes.append(Cause(other, set(), True, "cross"))
    return causes


@rule("WN101", "join-fanout", "An aggregate counts rows that a one-to-many join has repeated.")
def check_fanout(ctx: Context):
    for scope in ctx.scopes:
        select = scope.expression
        if not isinstance(select, exp.Select) or len(scope.selected_sources) < 2:
            continue
        g = build_graph(scope)
        cache: dict[str, list[Cause]] = {}
        seen_nodes: set[int] = set()
        for agg in own_nodes(select, AGGS):
            if isinstance(agg.parent, exp.Window) or id(agg) in seen_nodes:
                continue
            seen_nodes.add(id(agg))
            if isinstance(agg.this, exp.Distinct):
                continue
            refs = {c.table for c in agg.find_all(exp.Column) if c.table in g.edges}
            if is_row_count(agg) and not _counts_a_key(ctx, scope, agg):
                refs = set()  # counts joined rows: wrong only if no table keeps its grain
            star = not refs
            targets = refs or set(g.aliases)
            per_target = {}
            for t in targets:
                if t not in cache:
                    cache[t] = multipliers(ctx, scope, g, t)
                per_target[t] = cache[t]
            if not all(per_target.values()):
                continue  # some referenced table keeps its grain: the value is per-row correct
            target = sorted(targets)[0] if star else sorted(refs)[0]
            causes = per_target[target]
            definite = [c for c in causes if c.definite]
            cause = definite[0] if definite else causes[0]
            severity = "error" if definite else "warning"
            if is_row_count(agg) and not star:
                severity = "warning"  # counting joined rows may be exactly what was meant
            yield _finding(ctx, scope, agg, target, cause, severity, star)


def _constant(node: exp.Expression | None) -> bool:
    while isinstance(node, exp.Paren):
        node = node.this
    return node is None or isinstance(node, (exp.Literal, exp.Null, exp.Boolean))


def is_row_count(agg: exp.Expression) -> bool:
    """COUNT(x), and SUM of an indicator: SUM(CASE WHEN ... THEN 1 ELSE 0 END), SUM(IIF(c, 1, 0)), SUM(a = b).

    These count joined rows that satisfy a condition, which is often what the author meant.
    """
    if isinstance(agg, exp.Count):
        return True
    if not isinstance(agg, exp.Sum):
        return False
    arg = agg.this
    while isinstance(arg, exp.Paren):
        arg = arg.this
    if isinstance(arg, exp.Case):
        values = [i.args.get("true") for i in arg.args.get("ifs") or []] + [arg.args.get("default")]
        return all(_constant(v) for v in values)
    if isinstance(arg, exp.If):
        return _constant(arg.args.get("true")) and _constant(arg.args.get("false"))
    return isinstance(arg, (exp.Predicate, exp.Literal))


def _finding(ctx: Context, scope: Scope, agg: exp.Expression, target: str, cause: Cause, severity: str, star: bool):
    agg_sql = ctx.render(agg, 60)
    via_name = ctx.base_table(scope, cause.via) or cause.via
    target_name = ctx.base_table(scope, target) or target
    if cause.how == "cross":
        why = f"{via_name} is joined without a join condition"
    else:
        on = ", ".join(f"{via_name}.{c}" for c in sorted(cause.cols)) or "its join columns"
        why = f"{on} is not unique" if cause.definite else f"{on} may not be unique"
    if star:
        msg = (
            f"{agg_sql} counts joined rows, and every table in this join is repeated by another "
            f"({why}). The count is inflated."
        )
        hint = "Count what you mean with COUNT(DISTINCT <key>), or aggregate each one-to-many table in its own subquery."
    elif isinstance(agg, exp.Avg):
        msg = (
            f"{agg_sql} weights each {target_name} row by its number of matching {via_name} rows "
            f"({why}), so rows with more matches count more."
        )
        hint = f"Aggregate {via_name} in a subquery or CTE before joining it."
    elif is_row_count(agg):
        msg = f"{agg_sql} counts joined rows, one per matching {via_name} row ({why}), not distinct {target_name} rows."
        col = agg.this.sql(dialect=ctx.dialect) if isinstance(agg, exp.Count) and agg.this is not None else "<key>"
        hint = (
            f"If you mean the number of {target_name} rows, use COUNT(DISTINCT {col}) or move the "
            f"{via_name} condition into EXISTS (...). If you mean {via_name} rows, write COUNT(*)."
        )
    else:
        verb = "adds"
        msg = (
            f"{agg_sql} {verb} each {target_name} row once for every matching {via_name} row "
            f"({why}). The result is inflated."
        )
        hint = (
            f"Aggregate {via_name} in a subquery or CTE before joining it, or filter with "
            f"EXISTS (SELECT 1 FROM {via_name} ...) instead of a join."
        )
    if not cause.definite and cause.how == "unknown":
        hint += f" (Could not verify keys for {via_name}: pass --schema or --db to make this certain.)"
    f = ctx.finding("WN101", severity, agg, msg, hint=hint, data={"target": target, "via": cause.via})
    if ctx.db is not None and not star:
        measured = measure(ctx, scope, agg, target)
        if measured is not None:
            f.evidence, factor, unchanged = measured
            f.data["factor"] = round(factor, 4)
            if factor <= 1.0 or unchanged:
                f.severity = "info"  # possible by the schema, but it does not change the result on this data
    return f


def measure(ctx: Context, scope: Scope, agg: exp.Expression, target: str) -> tuple[str, float, bool] | None:
    """How often each ``target`` row is repeated in the real data.

    Returns ``(text, factor, unchanged)``; ``unchanged`` is True when the aggregate gives the
    same value with every row counted once (for example, a filter pins the many side to one row).
    """
    db = ctx.db
    rowid = db.rowid(target) if db else None
    if rowid is None or ctx.base_table(scope, target) is None:
        return None
    select = scope.expression
    probe = _with(ctx, _clone_from(select, exp.select("COUNT(*)", f"COUNT(DISTINCT {rowid})")))
    try:
        ((n, d),) = db.query(probe.sql(dialect=db.dialect))
    except Exception:
        return None
    name = ctx.base_table(scope, target) or target
    if not d:
        return None
    if n <= d:
        return f"in this data every {name} row matches at most one row, so the result is not inflated today.", 1.0, True
    text = f"the join returns {n:,} rows for {d:,} distinct {name} rows ({n / d:.2f}x)."
    unchanged = False
    if isinstance(agg, exp.Sum) and select.args.get("group") is None:
        once = _clone_from(
            select,
            exp.select(exp.alias_(exp.maybe_parse(rowid), "_wn_row"), exp.alias_(agg.this.copy(), "_wn_val")).distinct(),
        )
        once = exp.select("SUM(_wn_val)").from_(once.subquery("_wn"))
        full = _clone_from(select, exp.select(agg.copy()))
        try:
            ((as_written,),) = db.query(_with(ctx, full).sql(dialect=db.dialect))
            ((counted_once,),) = db.query(_with(ctx, once).sql(dialect=db.dialect))
            text += f" As written: {_fmt(as_written)}. Each {name} row counted once: {_fmt(counted_once)}."
            unchanged = as_written == counted_once
        except Exception:
            pass
    return text, n / d, unchanged


def _clone_from(select: exp.Select, into: exp.Select) -> exp.Select:
    """Copy FROM, JOINs and WHERE of ``select`` onto ``into``."""
    into.set("from_", select.args["from_"].copy())
    into.set("joins", [j.copy() for j in select.args.get("joins") or []])
    if select.args.get("where") is not None:
        into.set("where", select.args["where"].copy())
    return into


def _with(ctx: Context, query: exp.Select) -> exp.Select:
    with_ = ctx.tree.args.get("with_")
    if with_ is not None:
        query.set("with_", with_.copy())
    return query


def _fmt(v) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{int(f):,}" if f == int(f) else f"{f:,.2f}"
