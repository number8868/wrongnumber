"""WN601 LIMIT without ORDER BY.

"Which customer spent the most?" answered with ``... LIMIT 1`` and no ORDER BY
returns whichever row the engine reads first. It often looks right on a small
table and changes after the next vacuum or a parallel scan.
"""

from __future__ import annotations

from sqlglot import exp

from ..engine import Context, rule
from .util import select_scopes


@rule("WN601", "limit-without-order", "LIMIT without ORDER BY returns arbitrary rows.")
def limit_without_order(ctx: Context):
    for scope in select_scopes(ctx.scopes):
        select = scope.expression
        limit = select.args.get("limit") or select.args.get("fetch")
        if limit is None or select.args.get("order") is not None:
            continue
        parent = select.parent
        if isinstance(parent, exp.Subquery):
            parent = parent.parent
        if isinstance(parent, (exp.Exists, exp.In)):
            continue  # existence checks do not care which row
        if select.args.get("group") is None and any(isinstance(e.unalias(), exp.AggFunc) for e in select.expressions):
            continue  # a single aggregate row
        yield ctx.finding(
            "WN601",
            "info",
            limit,
            f"{ctx.render(limit)} without ORDER BY keeps whichever rows the database returns first; "
            f"the answer can change between runs.",
            hint="Add ORDER BY with a tie-breaker (for example ORDER BY total DESC, id).",
        )
