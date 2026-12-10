# Task: implement nine more rules for wrongnumber

wrongnumber is a linter for SQL that *runs fine but returns the wrong number*.
Read these files first, they are the API you build on:

- `src/wrongnumber/engine.py`: `Context`, the `@rule(id, name, summary)` decorator,
  `ctx.finding(rule_id, severity, node, message, hint=..., evidence=..., data=...)`,
  `ctx.unique(scope, alias, cols)`, `ctx.column_nullable(scope, column)`,
  `ctx.column_type(scope, column)`, `ctx.base_table(scope, alias)`, `ctx.render(node)`.
  `ctx.tree` is already qualified by sqlglot (every column has a table alias when a
  schema is given; tables get aliases) and type-annotated (`node.type`).
  `ctx.scopes` is `sqlglot.optimizer.scope.traverse_scope(ctx.tree)`.
- `src/wrongnumber/rules/fanout.py`: a complete rule (WN101) to copy the style from.
- `src/wrongnumber/rules/util.py`: `conjuncts()` and `own_nodes(select, types)` (nodes of a
  SELECT that are not inside a nested subquery). Add helpers here if several rules need them.

Severity meaning: `error` = certainly wrong given the schema/db; `warning` = likely wrong;
`info` = depends on intent. Prefer silence over noise: when unsure whether a column is
nullable or a type is integer, either skip or use a lower severity. False positives are
the thing that kills linters.

Messages: one or two plain sentences that say what the query computes versus what the
author probably meant, naming the column/table. `hint`: the concrete rewrite.
Use `ctx.render(node)` for SQL snippets inside messages.

## Rules (one file each under src/wrongnumber/rules/, import it in rules/__init__.py)

1. **WN102 `sum-distinct`** (warning) — `SUM(DISTINCT x)` / `AVG(DISTINCT x)`: equal values
   from different rows are collapsed (two orders of $20 count once). Often a wrong "fix" for
   fan-out. Not for COUNT(DISTINCT).
2. **WN104 `count-star-left-join`** (warning) — `COUNT(*)` (or `COUNT(1)`) in a grouped query
   where the group-by columns all come from the preserved side of a LEFT JOIN: groups with no
   match count 1 instead of 0. Hint: `COUNT(<right>.<key>)`.
3. **WN201 `left-join-filtered`** (warning) — `LEFT JOIN b` (or RIGHT JOIN, mirrored), and a
   top-level WHERE conjunct is a null-rejecting predicate on a column of `b` (comparison, IN,
   LIKE, BETWEEN, IS NOT NULL, function of b's column...). This silently turns it into an
   INNER JOIN. Not null-rejecting: `b.x IS NULL`, an OR branch that contains `b.<col> IS NULL`,
   COALESCE/IFNULL/NVL/`IS DISTINCT FROM` around b's columns. Hint: move the predicate into ON.
4. **WN202 `not-in-null`** — `x NOT IN (SELECT y FROM ...)`: if `y` can be NULL the whole
   predicate is never true and the query returns no rows. error if `y` is known nullable
   (`ctx.column_nullable` is True) and the subquery does not filter `y IS NOT NULL`; warning if
   nullability is unknown; nothing if known NOT NULL. Hint: `NOT EXISTS`.
5. **WN203 `compare-null`** (error) — `= NULL`, `<> NULL`, `!= NULL` (either side). Always
   unknown, never true. Hint: `IS NULL` / `IS NOT NULL`.
6. **WN204 `not-equal-drops-null`** — in WHERE: `col <> lit`, `col != lit`, `NOT (col = lit)`,
   `col NOT IN (literals)`, `col NOT LIKE lit` on a column that is known nullable (skip when
   unknown). Rows where col IS NULL are dropped too, which is rarely intended. Skip if the same
   column has an `IS NULL` check OR-ed in. warning. If `ctx.db` is set, put the number of NULL
   rows of that column in `evidence` (one cheap `SELECT COUNT(*) ... WHERE col IS NULL` on the
   base table; ignore failures).
7. **WN301 `integer-division`** — `a / b` where both operands are integers (integer literals,
   integer-typed columns via `ctx.column_type` or `node.type`, COUNT(...), SUM/MIN/MAX of
   integers, LENGTH). Truncates in postgres, sqlite, tsql, redshift, trino, presto: warning
   there. In duckdb, mysql, bigquery, snowflake, spark, databricks, clickhouse, oracle `/` is
   real division: no finding. Dialect None: info saying it truncates on Postgres/SQLite/SQL
   Server. Ignore divisions where either side is already CAST to a non-integer or multiplied by
   a decimal literal (e.g. `1.0 * a / b`). Hint: `a * 1.0 / b` or CAST.
8. **WN401 `date-upper-bound`** (warning) — a TIMESTAMP/DATETIME column compared with a
   date-only literal (`'YYYY-MM-DD'`, `DATE 'YYYY-MM-DD'`, `CAST('YYYY-MM-DD' AS DATE)`) as
   an inclusive upper bound: `col <= lit`, `col BETWEEN x AND lit`. Rows after 00:00:00 on the
   last day are excluded. Only when the column type is known to be a timestamp. Hint:
   `col < '<next day>'` (compute the next day).
9. **WN501 `ungrouped-column`** — in a grouped SELECT, a selected bare column that is not in
   GROUP BY, not inside an aggregate, and not functionally dependent on the GROUP BY (i.e. the
   GROUP BY does not contain a unique key of that column's table: use `ctx.unique`). SQLite and
   MySQL return an arbitrary row's value; Postgres/DuckDB raise an error so skip those
   dialects. warning for sqlite/mysql, info when dialect is None.
10. **WN601 `limit-without-order`** (info) — LIMIT/TOP/FETCH on a SELECT without ORDER BY,
    except `LIMIT 1` inside EXISTS or a scalar subquery comparison. Returns arbitrary rows.

## Tests

Add `tests/test_rules.py` (or one file per rule) with pytest. For every rule: at least two
positive cases and at least three negative cases (correct SQL that must stay silent),
including tricky ones. Use `wrongnumber.check(sql, schema=Schema.from_ddl(...), dialect=...)`
and assert on `[f.rule for f in report.findings]`. Assert `report.errors == []`.
Add a duckdb-backed test for WN204 evidence (create an in-memory duckdb, wrap it with
`wrongnumber.db.DuckDB(conn)`).

## Rules for you

- Do not change `engine.py`, `schema.py`, `db.py`, `findings.py` or `fanout.py`. If you need an
  engine change, write it in `docs/CODEX_NOTES.md` instead and work around it.
- Do not add dependencies. Python 3.10+.
- When done: `.venv/bin/python -m pytest -q` and `.venv/bin/ruff check src tests` must pass.
  Run `.venv/bin/ruff format src/wrongnumber/rules tests` on your files only.
- Do not commit. Summarize what you built and any rule you had to weaken, in your final message.
