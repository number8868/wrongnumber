<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/number8868/wrongnumber/main/docs/assets/banner-dark.svg">
    <img alt="wrongnumber" src="https://raw.githubusercontent.com/number8868/wrongnumber/main/docs/assets/banner-light.svg" width="860">
  </picture>
</p>

<p align="center">
  <b>专抓"能跑通、但数字算错"的 SQL。</b><br>
  写给数据分析师、数据工程师，以及替他们写 SQL 的 LLM agent。
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#能抓什么">规则</a> ·
  <a href="#接入-llm-agent">LLM agent</a> ·
  <a href="#bird-基准">BIRD 结果</a>
</p>

---

语法错误会直接报错，连错表不会。它会给你一个看起来很合理的数字，这个数字进了看板，没有人发现。

下面这条 SQL 想算"3 月份含马克杯的订单收入"。它不报任何错，返回 **11,992.70**，正确答案是 **6,568.66**：

```sql
SELECT SUM(o.amount) AS revenue
FROM orders o
JOIN order_items i ON i.order_id = o.id          -- 一单买了 3 个杯子，金额被算 3 次
WHERE i.sku LIKE 'MUG%'
  AND o.created_at >= '2025-03-01' AND o.created_at < '2025-04-01';
```

`wrongnumber` 会分析出哪些 JOIN 会重复行、哪些条件会悄悄丢行。连上数据库时，它还会**实测这个数字偏了多少**：

<p align="center">
  <img alt="wrongnumber 输出示例" src="https://raw.githubusercontent.com/number8868/wrongnumber/main/docs/assets/demo.svg" width="860">
</p>

## 快速开始

```bash
pipx install wrongnumber          # 或 uv tool install wrongnumber
wrongnumber queries/ --schema schema.sql
```

不连数据库也能用，提供 `CREATE TABLE` 语句（或 JSON/YAML）就行，它需要从中知道主键和唯一键。连上数据库时，它会自己读取主键和唯一键，并在真实数据上实测每个问题的影响：

```bash
wrongnumber report.sql --db duckdb:warehouse.duckdb
wrongnumber report.sql --db sqlite:app.db
```

通过 [sqlglot](https://github.com/tobymao/sqlglot) 支持 30 多种方言：`--dialect postgres | snowflake | bigquery | duckdb | sqlite | tsql | mysql | ...`

## 能抓什么

| 规则 | 名称 | 问题 |
|---|---|---|
| WN101 | `join-fanout` | 一对多 JOIN 之后做 `SUM`/`COUNT`/`AVG`，同一行被算了多次。会检查每条连接路径，包括 CTE、子查询和隐式 JOIN |
| WN102 | `sum-distinct` | `SUM(DISTINCT amount)` 会把两笔都是 20 元的不同订单算成一笔，常见于用错方法修 fan-out |
| WN104 | `count-star-left-join` | LEFT JOIN 之后用 `COUNT(*)`，没有匹配的分组会得到 1 而不是 0 |
| WN201 | `left-join-filtered` | 在 WHERE 里过滤 LEFT JOIN 右表的列，等于把 LEFT JOIN 变成了 INNER JOIN |
| WN202 | `not-in-null` | `x NOT IN (SELECT y ...)`，只要 `y` 里有一个 NULL，结果就是空集 |
| WN203 | `compare-null` | `x = NULL` 永远不成立 |
| WN204 | `not-equal-drops-null` | `status <> 'refunded'` 会连带丢掉所有 status 为 NULL 的行 |
| WN301 | `integer-division` | `paid * 100 / total` 在 Postgres、SQLite、SQL Server、Redshift、Trino 上会截断 |
| WN401 | `date-upper-bound` | `ts BETWEEN '…' AND '2025-03-31'` 只到 0 点，最后一天的数据都丢了 |
| WN501 | `ungrouped-column` | 选了不在 GROUP BY 里的列，SQLite 和 MySQL 会随便返回一行的值 |
| WN601 | `limit-without-order` | 有 `LIMIT` 却没有 `ORDER BY`，返回哪几行没有保证 |

## 接入 LLM agent

text-to-SQL 的重试循环只能修好会报错的 SQL。能跑通、但悄悄重复计数的 SQL，重试多少次都还在。`wrongnumber` 给这类 SQL 一条模型看得懂的"报错"。

它是一道防线，不是裁判：它只认识结构上的错误，不知道用户真正想问什么。在一个小测试里（本地 7B 模型的 90 个回答），40 个正确回答它一个都没误报，但 50 个错误回答它只抓到 1 个。那些错误大多是指标口径或过滤条件用错了，结构检查看不出来。

```python
import wrongnumber

report = wrongnumber.check(sql, schema=wrongnumber.Schema.load("schema.sql"), dialect="postgres")
if note := wrongnumber.feedback(report):   # 没问题时返回 ""
    sql = llm(f"{question}\n\n你的 SQL:\n{sql}\n\n{note}")
```

也可以作为 **MCP 服务器**接入 Claude Code、Codex、Cursor，让 agent 在报数之前先自查：

```bash
claude mcp add wrongnumber -- uvx --from 'wrongnumber[mcp]' wrongnumber mcp --db duckdb:./warehouse.duckdb
```

## BIRD 基准

[BIRD](https://bird-bench.github.io) 是常用的 text-to-SQL 基准，模型的答案都和它的"标准答案 SQL"比对。我们用 `wrongnumber --db` 跑了 dev 集全部 1,534 条标准答案（耗时 2.5 分钟），然后逐条对照题目人工复核：

> **有 40 条标准答案没有回答题目本身的问题。** 18 条 `error` 里 15 条属实，每条的判定见 [`bench/bird_review.csv`](bench/bird_review.csv)。

| # | 题目 | 标准答案的问题 |
|---|---|---|
| 1529 | 客户 38508 在加油站花了多少钱？ | 连了一张每个客户有 20 行的月度表：算出 **68,740.20**，实际是 **3,437.01** |
| 963 | 有多少法国车手单圈进过 2 分钟？ | 对圈速表做 `COUNT(drivers.driverId)`：算出 **24,465**，实际是 **9** |
| 1033 | 1990–1995 年出生球员的平均身高？ | `SUM(height) / COUNT(id)` 是整数除法，小数被截掉 |

方法、各规则的准确率和局限见 [`bench/README.md`](bench/README.md)。

## 它不是什么

- **不是代码风格检查。** 格式和规范请用 [SQLFluff](https://github.com/sqlfluff/sqlfluff)，两者可以一起用。
- **不能证明 SQL 正确。** 它只认识常见的出错模式，不知道你真正想问什么。
- **不会写数据库。** `--db` 只执行 `SELECT`，SQLite 和 DuckDB 文件都以只读方式打开。

## 许可证

MIT
