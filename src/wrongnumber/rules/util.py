"""Small AST helpers shared by rules."""

from __future__ import annotations

import re
from collections.abc import Iterator

from sqlglot import exp
from sqlglot.optimizer.scope import Scope


def conjuncts(node: exp.Expression) -> Iterator[exp.Expression]:
    """Split ``a AND (b AND c)`` into ``a, b, c`` (parentheses removed)."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.And):
        yield from conjuncts(node.this)
        yield from conjuncts(node.expression)
    else:
        yield node


def unparen(node: exp.Expression) -> exp.Expression:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def owner(node: exp.Expression) -> exp.Expression | None:
    """The closest enclosing query (SELECT/UNION...) of ``node``."""
    p = node.parent
    while p is not None and not isinstance(p, exp.Query):
        p = p.parent
    return p


def own_nodes(select: exp.Expression, types) -> Iterator[exp.Expression]:
    """Nodes of ``types`` that belong to ``select`` itself, not to nested subqueries."""
    for node in select.find_all(types):
        if owner(node) is select:
            yield node


def own_columns(node: exp.Expression, select: exp.Expression) -> list[exp.Column]:
    """Columns under ``node`` that belong to ``select`` (not to subqueries inside it)."""
    return [c for c in node.find_all(exp.Column) if owner(c) is select]


def select_scopes(scopes: list[Scope]) -> Iterator[Scope]:
    for s in scopes:
        if isinstance(s.expression, exp.Select):
            yield s


def scope_of(scopes: list[Scope], select: exp.Expression) -> Scope | None:
    return next((s for s in scopes if s.expression is select), None)


def in_aggregate(node: exp.Expression, stop: exp.Expression) -> bool:
    """True if ``node`` sits inside an aggregate (or window) below ``stop``."""
    p = node.parent
    while p is not None and p is not stop:
        if isinstance(p, (exp.AggFunc, exp.Window)):
            return True
        p = p.parent
    return False


def is_null(node: exp.Expression | None) -> bool:
    return isinstance(node, exp.Null)


def is_null_check(node: exp.Expression, column: exp.Column | None = None) -> bool:
    """``x IS NULL`` (optionally for a specific column)."""
    node = unparen(node)
    if not (isinstance(node, exp.Is) and is_null(node.expression)):
        return False
    return column is None or (isinstance(node.this, exp.Column) and same_column(node.this, column))


def same_column(a: exp.Column, b: exp.Column) -> bool:
    return a.name.lower() == b.name.lower() and (a.table or "").lower() == (b.table or "").lower()


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def date_literal(node: exp.Expression | None) -> str | None:
    """The ``YYYY-MM-DD`` text of a date-only literal, a ``DATE '...'`` or a CAST of one."""
    if node is None:
        return None
    node = unparen(node)
    if isinstance(node, (exp.Cast, exp.TryCast)) and node.to.is_type(exp.DataType.Type.DATE):
        node = node.this
    elif isinstance(node, (exp.Date, exp.DateStrToDate, exp.TsOrDsToDate)) and isinstance(node.this, exp.Literal):
        node = node.this
    if isinstance(node, exp.Literal) and node.is_string and DATE_RE.match(node.this):
        return node.this
    return None
