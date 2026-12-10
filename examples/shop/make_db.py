"""Build examples/shop/shop.duckdb: a small, seeded shop database for the demos."""

import random
from datetime import datetime, timedelta
from pathlib import Path

import duckdb

here = Path(__file__).parent
path = here / "shop.duckdb"
path.unlink(missing_ok=True)
con = duckdb.connect(str(path))
con.execute((here / "schema.sql").read_text())
rng = random.Random(7)
countries = ["US", "DE", "JP", "BR", None]
con.executemany("INSERT INTO customers VALUES (?, ?, ?)", [(i, f"customer {i}", rng.choice(countries)) for i in range(1, 201)])
orders, items = [], []
for oid in range(1, 1601):
    day = rng.randrange(0, 365)
    created = datetime(2025, 1, 1) + timedelta(days=day, minutes=rng.randrange(24 * 60))
    status = rng.choice(["paid", "paid", "refunded", None])
    orders.append((oid, rng.randrange(1, 201), round(rng.uniform(5, 120), 2), status, created))
    for _ in range(rng.choice([1, 1, 2, 3, 4, 6])):
        items.append((len(items) + 1, oid, rng.choice(["MUG-RED", "MUG-BLUE", "TEE-S", "TEE-M", "CAP"]), rng.randrange(1, 4)))
con.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", orders)
con.executemany("INSERT INTO order_items VALUES (?, ?, ?, ?)", items)
con.close()
print(f"wrote {path}: {len(orders)} orders, {len(items)} items")
