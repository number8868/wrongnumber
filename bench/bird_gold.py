"""Run wrongnumber over the BIRD dev set's gold SQL and save every finding.

BIRD (https://bird-bench.github.io) is a widely used text-to-SQL benchmark. Its
"gold" SQL is the reference that model answers are scored against, so a gold
query that double counts makes correct models look wrong.

Usage:
    python bench/bird_gold.py DATA_DIR [--out bench/results/bird_gold.jsonl]

DATA_DIR is the unpacked dev.zip (it contains dev.json and dev_databases/).
Every finding is checked against the real SQLite database with --db, so WN101
findings carry the measured duplication factor.
"""

from __future__ import annotations

import argparse
import collections
import json
import time
from pathlib import Path

from wrongnumber import check
from wrongnumber.db import SQLite


def find(root: Path, name: str) -> Path:
    hits = sorted(root.rglob(name))
    if not hits:
        raise SystemExit(f"{name} not found under {root}")
    return hits[0]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path)
    ap.add_argument("--out", type=Path, default=Path("bench/results/bird_gold.jsonl"))
    args = ap.parse_args()
    dev = json.loads(find(args.data, "dev.json").read_text())
    db_root = find(args.data, "dev_databases") if not (args.data / "dev_databases").exists() else args.data / "dev_databases"
    dbs: dict[str, SQLite] = {}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    counts: collections.Counter[str] = collections.Counter()
    flagged = 0
    t0 = time.time()
    with args.out.open("w") as out:
        for item in dev:
            db_id = item["db_id"]
            if db_id not in dbs:
                dbs[db_id] = SQLite.open(str(db_root / db_id / f"{db_id}.sqlite"))
            rep = check(item["SQL"], dialect="sqlite", db=dbs[db_id], source=str(item["question_id"]))
            if rep.findings:
                flagged += 1
            for f in rep.findings:
                counts[f.rule] += 1
                out.write(json.dumps({
                    "question_id": item["question_id"], "db_id": db_id, "difficulty": item.get("difficulty"),
                    "question": item["question"], "evidence_hint": item.get("evidence", ""),
                    "sql": item["SQL"], **f.to_dict(),
                }) + "\n")
            for err in rep.errors:
                counts["parse/rule error"] += 1
    print(f"{len(dev)} gold queries, {flagged} with findings, {time.time() - t0:.0f}s")
    for rule, n in counts.most_common():
        print(f"  {rule:18} {n}")


if __name__ == "__main__":
    main()
