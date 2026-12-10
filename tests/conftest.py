import pytest

import wrongnumber
from wrongnumber import Schema

SHOP = Schema.from_ddl("""
CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, country TEXT, referrer_id INTEGER);
CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL, amount DECIMAL(10,2) NOT NULL,
                     status TEXT, coupon TEXT, created_at TIMESTAMP NOT NULL, ship_date DATE);
CREATE TABLE order_items (id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL, sku TEXT NOT NULL, quantity INTEGER NOT NULL,
                          line_no INTEGER NOT NULL, UNIQUE (order_id, line_no));
CREATE TABLE payments (id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL, paid DECIMAL(10,2) NOT NULL);
CREATE TABLE products (sku TEXT PRIMARY KEY, price DECIMAL(10,2) NOT NULL);
""")


def found(sql, dialect="duckdb", schema=SHOP, db=None):
    report = wrongnumber.check(sql, dialect=dialect, schema=schema, db=db)
    assert report.errors == [], report.errors
    return [f.rule for f in report.findings]


@pytest.fixture
def check():
    return found
