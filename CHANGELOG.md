# Changelog

## 0.1.0

First release.

- 11 rules: join fan-out (WN101), `SUM(DISTINCT)` (WN102), `COUNT(*)` after LEFT JOIN (WN104),
  filtered LEFT JOIN (WN201), `NOT IN` with NULLs (WN202), `= NULL` (WN203), `<>` dropping NULLs (WN204),
  integer division (WN301), timestamp upper bound (WN401), ungrouped column (WN501), LIMIT without ORDER BY (WN601).
- `--db duckdb:...` / `sqlite:...` reads keys and measures each problem on real data.
- Schemas from `CREATE TABLE`, JSON or YAML.
- Text, JSON and GitHub-annotation output; inline `-- wrongnumber: ignore` comments.
- MCP server (`wrongnumber mcp`) and `wrongnumber.feedback()` for text-to-SQL loops.
- BIRD dev gold SQL audit in `bench/`.
