<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg">
    <img alt="wrongnumber: your SQL ran, the number is still wrong" src="docs/assets/banner-light.svg" width="860">
  </picture>
</p>

<p align="center">
  <b>A linter for SQL that runs fine and returns the wrong number.</b><br>
  For analysts, data engineers, and the LLM agents that now write half of their queries.
</p>

<p align="center">
  <a href="https://pypi.org/project/wrongnumber/"><img alt="PyPI" src="https://img.shields.io/pypi/v/wrongnumber?color=cf222e"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-3776ab">
  <a href="https://github.com/number8868/wrongnumber/actions"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/number8868/wrongnumber/ci.yml?label=tests"></a>
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-1a7f37"></a>
  <img alt="rules" src="https://img.shields.io/badge/rules-10-9a6700">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#what-it-catches">Rules</a> ·
  <a href="#it-measures-the-damage">Measuring</a> ·
  <a href="#use-it-with-llm-agents">LLM agents</a> ·
  <a href="#bird-benchmark">BIRD results</a> ·
  <a href="README.zh-CN.md">中文</a>
</p>

---

A syntax error stops a query. A wrong join does not. It returns a number that
looks reasonable, it goes into a dashboard, and nobody finds out.

This query asks for March revenue from orders that contained a mug. It runs
without an error and it is **78% too high**:

```sql
SELECT SUM(o.amount) AS revenue
FROM orders o
JOIN order_items i ON i.order_id = o.id          -- an order with 3 mugs is counted 3 times
WHERE i.sku LIKE 'MUG%'
  AND o.created_at BETWEEN '2025-03-01' AND '2025-03-31';   -- misses Mar 31 after 00:00
```

`wrongnumber` reads the query, works out which joins repeat rows and which
predicates quietly drop them, and, if you point it at the database, **measures
how far off the answer is**:

<p align="center">
  <img alt="wrongnumber output: join fan-out inflates SUM(o.amount) from 6,437.50 to 11,730.38, and a timestamp BETWEEN misses the last day" src="docs/assets/demo.svg" width="860">
</p>

## Quick start

```bash
pipx install wrongnumber          # or: uv tool install wrongnumber
wrongnumber queries/ --schema schema.sql
```

No database needed: give it your `CREATE TABLE` statements (or a JSON/YAML
schema) so it knows the primary and unique keys. With a database it reads keys
itself and measures each problem on real data:

```bash
wrongnumber report.sql --db duckdb:warehouse.duckdb
wrongnumber report.sql --db sqlite:app.db
```

It parses 30+ dialects through [sqlglot](https://github.com/tobymao/sqlglot):
`--dialect postgres | snowflake | bigquery | duckdb | sqlite | tsql | mysql | ...`

## What it catches

Each rule targets one way a query can return a confident wrong answer.

| Rule | Name | What goes wrong |
|---|---|---|
| WN101 | `join-fanout` | `SUM`/`COUNT`/`AVG` after a one-to-many join counts the same row several times. Checks every join path, CTEs, subqueries and implicit joins. |
| WN102 | `sum-distinct` | `SUM(DISTINCT amount)`: two different orders of 20.00 count once. Often a wrong fix for fan-out. |
| WN104 | `count-star-left-join` | `COUNT(*)` after a LEFT JOIN gives 1, not 0, for groups with no match. |
| WN201 | `left-join-filtered` | A `WHERE` on the optional side of a LEFT JOIN removes the rows the LEFT JOIN kept. |
| WN202 | `not-in-null` | `x NOT IN (SELECT y ...)` returns nothing once `y` has a NULL. |
| WN203 | `compare-null` | `x = NULL` is never true. |
| WN204 | `not-equal-drops-null` | `status <> 'refunded'` also drops every row whose status is NULL. |
| WN301 | `integer-division` | `paid * 100 / total` truncates on Postgres, SQLite, SQL Server, Redshift and Trino. |
| WN401 | `date-upper-bound` | `ts BETWEEN '…' AND '2025-03-31'` stops at midnight and loses the last day. |
| WN501 | `ungrouped-column` | A selected column outside `GROUP BY` shows an arbitrary row's value (SQLite, MySQL). |
| WN601 | `limit-without-order` | `LIMIT` without `ORDER BY` picks arbitrary rows. |

`wrongnumber rules` lists them, `wrongnumber explain join-fanout` explains one.

<details>
<summary><b>How does it know a join repeats rows?</b></summary>

<br>

For every `SELECT` it builds the join graph from `ON`, `USING` and `WHERE`
equalities, then asks, for each aggregate, whether any join on the way out from
the aggregated table lands on columns that are not a unique key. Keys come from
(in order) your schema, a uniqueness check on the live database, the output of a
`GROUP BY`/`DISTINCT` subquery, and a naming convention (`id`, `<table>_id`,
`<table>_key`) as a last resort. A key pinned by a constant
(`AND line_no = 1`) or included in `GROUP BY` counts as unique. When it cannot
tell, the finding is a **warning** instead of an **error** and says so.

It stays quiet on the correct patterns: many-to-one lookups, counting the many
side, pre-aggregated CTEs, `EXISTS`, `COUNT(DISTINCT ...)`, `MIN`/`MAX` and
window functions.
</details>

## It measures the damage

A warning is easy to ignore. A number is not. With `--db`, rules run read-only
`SELECT`s derived from your query and attach what they find:

| Rule | Measured on your data |
|---|---|
| `join-fanout` | rows per original row, and the aggregate as written vs. counting each row once |
| `not-in-null` | how many NULLs the subquery returns (one is enough to empty the result) |
| `not-equal-drops-null` | how many rows the predicate drops because the column is NULL |
| `date-upper-bound` | how many rows fall on the last day after midnight |

Problems that cannot happen on the current data (a nullable column without any
NULLs, a timestamp column that only holds midnights) are not reported.

## Use it with LLM agents

Text-to-SQL models fail in two ways. Queries that error out are easy: feed the
error back and retry. Queries that run and answer a slightly different question
survive every retry. `wrongnumber` turns the second kind into the first.

**In a text-to-SQL loop**

```python
import wrongnumber

schema = wrongnumber.Schema.load("schema.sql")
report = wrongnumber.check(sql, schema=schema, dialect="postgres")
if note := wrongnumber.feedback(report):      # "" when nothing is wrong
    sql = llm(f"{question}\n\nYour SQL:\n{sql}\n\n{note}")
```

**As an MCP server** for Claude Code, Codex, Cursor and other agents, so they
check their own SQL before reporting a number:

```bash
claude mcp add wrongnumber -- uvx --from 'wrongnumber[mcp]' wrongnumber mcp --db duckdb:./warehouse.duckdb
```

The server exposes one tool, `check_sql`, which returns the findings and a
ready-made repair prompt.

## In CI

```yaml
# .github/workflows/sql.yml
- run: pipx run wrongnumber models/ --schema schema.sql --dialect snowflake --format github
```

`--format github` turns findings into inline PR annotations, `--format json`
is for everything else. Exit code is 1 when anything at `--fail-on` (default
`warning`) or worse is found.

Silence a finding you have checked with a comment on the line or the line above:

```sql
SELECT SUM(o.amount)  -- wrongnumber: ignore WN101 (one item per order by contract)
```

## BIRD benchmark

<!-- filled in from bench/results -->

## What it is not

- **Not a style linter.** [SQLFluff](https://github.com/sqlfluff/sqlfluff)
  formats and enforces conventions; `wrongnumber` only reports queries whose
  result is wrong. They work well together.
- **Not a proof of correctness.** It knows common failure patterns, not what
  you meant. A clean report means none of these patterns were found.
- **Never writes.** With `--db` it only runs `SELECT`s and opens SQLite and
  DuckDB files read-only.

## Development

```bash
git clone https://github.com/number8868/wrongnumber && cd wrongnumber
uv venv && uv pip install -e '.[dev]'
pytest && ruff check .
```

A rule is one function in `src/wrongnumber/rules/` that receives the parsed,
qualified statement and yields findings. New rules need positive *and*
negative tests: a false positive costs more trust than a missed bug.

## License

MIT
