"""Small AST helpers shared by rules."""

from __future__ import annotations

from collections.abc import Iterator

from sqlglot import exp


def conjuncts(node: exp.Expression) -> Iterator[exp.Expression]:
    """Split ``a AND (b AND c)`` into ``a, b, c`` (parentheses removed)."""
    node = node.unnest() if isinstance(node, exp.Paren) else node
    if isinstance(node, exp.And):
        yield from conjuncts(node.this)
        yield from conjuncts(node.expression)
    else:
        yield node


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
