# BIRD gold SQL audit

[BIRD](https://bird-bench.github.io) is a widely used text-to-SQL benchmark.
Models are scored by whether their query returns the same rows as the "gold"
query, so a gold query that is wrong makes a correct model look wrong.

## Method

1. `python bench/bird_gold.py DATA_DIR` runs every rule over the 1,534 gold
   queries of BIRD dev (`dev_20240627`) with `--db` pointed at each question's
   real SQLite database. Keys come from the database (declared keys plus a
   duplicate check on the data), and every fan-out finding carries the measured
   repetition factor. Runtime: about 2.5 minutes on a laptop.
2. Findings were reviewed by hand against the question text. The verdicts are in
   [`bird_review.csv`](bird_review.csv):
   - `wrong`: the gold query does not answer the question as asked, for the
     reason the rule gives;
   - `correct`: the query is right and the finding is a false positive;
   - `no_effect`: the pattern is there but cannot change this result;
   - `ambiguous`: the question can be read either way.
   Reviewed: every `error`, every non-fan-out finding, and a random sample of 20
   of the 61 fan-out `warning`s (`random.Random(7)`).

## Results (dev, 1,534 gold queries)

| Severity | Findings | Reviewed | Wrong | Correct / no effect | Ambiguous |
|---|---:|---:|---:|---:|---:|
| error (fan-out on SUM/AVG, or every table repeated) | 18 | 18 | 15 | 2 | 1 |
| warning, fan-out (`COUNT(key)` of a repeated table) | 61 | 20 | 14 | 3 | 3 |
| warning, other rules (integer division, `SUM(DISTINCT)`, ungrouped column, `<>` and NULL) | 15 | 15 | 12 | 2 | 1 |

**40 different gold queries return a wrong answer for the question as worded**,
each confirmed by reading the question and, for fan-out, by the measured
repetition (up to 2,718x). Examples:

| # | Question | What the gold SQL does |
|---|---|---|
| 1529 | How much did customer 38508 spend at the gas stations? | joins a monthly table that has 20 rows per customer: 68,740.20 instead of 3,437.01 |
| 963 | How many French drivers have a lap under 2:00? | `COUNT(drivers.driverId)` over lap times: 24,465 instead of 9 |
| 1033 | Average height of players born 1990–1995? | `SUM(height) / COUNT(id)` on integers: the decimals are cut off |
| 1128 | Which country's players are heaviest on average? | averages weight once per match played, so regulars count 27x more |
| 603 | Sum of favourite counts of user 686 in 2011? | `SUM(DISTINCT FavoriteCount)` drops posts that share a count |

Not counted above: the 41 unreviewed fan-out warnings, and the `info` findings
(32 fan-outs that `--db` downgraded because the repetition does not change the
result on this data, 6 `LIMIT` without `ORDER BY`, 1 `NOT IN` over a column
that has no NULLs today).

## Caveats

- One reviewer, no second annotator. The CSV is there so you can disagree.
- Precision on `error` is 15/18 (83%) here; BIRD queries are short and use
  few joins, so real warehouses will look different.
- The audit says nothing about recall: gold queries can be wrong in ways no
  rule looks for (wrong filter value, wrong column), and most of BIRD's known
  annotation errors are of that kind.

## LLM-generated SQL

On a separate, smaller test (90 answers from a local 7B model over a star
schema, 40 correct and 50 wrong), wrongnumber raised no finding on any correct
answer and flagged 1 of the 50 wrong ones. Most wrong answers there used the
wrong metric definition or filter, which no structural check can see. Use
wrongnumber as one guard among several, not as an accuracy metric.
