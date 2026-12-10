import duckdb
import pytest

import wrongnumber
from wrongnumber import Schema
from wrongnumber.db import DuckDB

from .conftest import SHOP, found

BAD = [
    # amount repeated once per item
    "SELECT SUM(o.amount) FROM orders o JOIN order_items i ON i.order_id = o.id",
    # filter on the many side does not help
    "SELECT SUM(o.amount) FROM orders o JOIN order_items i ON i.order_id = o.id WHERE i.sku = 'MUG'",
    # grouped by the one side's key is still inflated within each group
    "SELECT o.id, SUM(o.amount) FROM orders o JOIN order_items i ON i.order_id = o.id GROUP BY o.id",
    # two hops: customers -> orders -> items
    "SELECT c.country, COUNT(o.id) FROM customers c JOIN orders o ON o.customer_id = c.id "
    "JOIN order_items i ON i.order_id = o.id GROUP BY c.country",
    # chasm trap: items and payments both hang off orders
    "SELECT SUM(i.quantity) FROM orders o JOIN order_items i ON i.order_id = o.id JOIN payments p ON p.order_id = o.id",
    "SELECT COUNT(*) FROM orders o JOIN order_items i ON i.order_id = o.id JOIN payments p ON p.order_id = o.id",
    # implicit join in WHERE
    "SELECT SUM(o.amount) FROM orders o, order_items i WHERE i.order_id = o.id",
    # AVG is weighted by item count
    "SELECT AVG(o.amount) FROM orders o JOIN order_items i ON i.order_id = o.id",
    # inside a CTE
    "WITH t AS (SELECT o.customer_id, SUM(o.amount) AS s FROM orders o JOIN payments p ON p.order_id = o.id "
    "GROUP BY 1) SELECT * FROM t",
]

GOOD = [
    # many -> one: each order matches one customer
    "SELECT c.country, SUM(o.amount) FROM orders o JOIN customers c ON c.id = o.customer_id GROUP BY c.country",
    # counting the many side is what you want
    "SELECT c.name, COUNT(*) FROM customers c JOIN orders o ON o.customer_id = c.id GROUP BY c.name",
    # the many side's own column, item grain
    "SELECT SUM(i.quantity * p.price) FROM order_items i JOIN products p ON p.sku = i.sku",
    "SELECT SUM(i.quantity) FROM orders o JOIN order_items i ON i.order_id = o.id",
    # pre-aggregated in a CTE: one row per order
    "WITH it AS (SELECT order_id, SUM(quantity) AS q FROM order_items GROUP BY order_id) "
    "SELECT SUM(o.amount), SUM(it.q) FROM orders o JOIN it ON it.order_id = o.id",
    # DISTINCT counts
    "SELECT COUNT(DISTINCT o.id) FROM orders o JOIN order_items i ON i.order_id = o.id",
    # composite key pinned by a constant
    "SELECT SUM(o.amount) FROM orders o JOIN order_items i ON i.order_id = o.id AND i.line_no = 1",
    # EXISTS instead of a join
    "SELECT SUM(o.amount) FROM orders o WHERE EXISTS (SELECT 1 FROM order_items i WHERE i.order_id = o.id)",
    # single table
    "SELECT SUM(amount) FROM orders",
    # MIN/MAX are not affected by repetition
    "SELECT MAX(o.amount) FROM orders o JOIN order_items i ON i.order_id = o.id",
    # window aggregate
    "SELECT o.id, SUM(o.amount) OVER () FROM orders o JOIN customers c ON c.id = o.customer_id",
    # one-row subquery cross join
    "SELECT SUM(o.amount) / MAX(t.total) FROM orders o CROSS JOIN (SELECT SUM(amount) AS total FROM orders) t",
]


@pytest.mark.parametrize("sql", BAD)
def test_fanout_found(sql):
    assert "WN101" in found(sql)


@pytest.mark.parametrize("sql", GOOD)
def test_fanout_silent(sql):
    assert "WN101" not in found(sql)


def test_unknown_keys_downgrade_to_warning():
    report = wrongnumber.check("SELECT SUM(a.v) FROM a JOIN b ON b.k = a.k", dialect="duckdb")
    assert [f.severity for f in report.findings if f.rule == "WN101"] == ["warning"]


def test_naming_heuristic_trusts_id_columns():
    assert found("SELECT SUM(f.v) FROM fact_sales f JOIN dim_store d ON d.store_key = f.store_key", schema=None) == []


def test_measured_on_database():
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE orders (id INT PRIMARY KEY, amount INT); CREATE TABLE items (id INT PRIMARY KEY, order_id INT);"
        "INSERT INTO orders VALUES (1, 10), (2, 20); INSERT INTO items VALUES (1, 1), (2, 1), (3, 1), (4, 2);"
    )
    report = wrongnumber.check("SELECT SUM(o.amount) FROM orders o JOIN items i ON i.order_id = o.id", db=DuckDB(con))
    (f,) = report.findings
    assert f.severity == "error"
    assert "4 rows for 2 distinct orders rows" in f.evidence
    assert "As written: 50" in f.evidence and "counted once: 30" in f.evidence


def test_database_proves_uniqueness_without_constraints():
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE a (k INT, v INT); CREATE TABLE b (k INT); INSERT INTO a VALUES (1, 1), (2, 2);"
        "INSERT INTO b VALUES (1), (2)"
    )
    assert wrongnumber.check("SELECT SUM(a.v) FROM a JOIN b ON b.k = a.k", db=DuckDB(con)).findings == []
    con.execute("INSERT INTO b VALUES (2)")
    db = DuckDB(con)
    assert [f.severity for f in wrongnumber.check("SELECT SUM(a.v) FROM a JOIN b ON b.k = a.k", db=db).findings] == ["error"]


def test_schema_from_dict_matches_ddl():
    s = Schema.from_dict(
        {
            "tables": {
                "orders": {"columns": {"id": "INT", "amount": "INT"}, "primary_key": ["id"]},
                "items": {"columns": ["id", "order_id"], "primary_key": ["id"]},
            }
        }
    )
    assert found("SELECT SUM(o.amount) FROM orders o JOIN items i ON i.order_id = o.id", schema=s) == ["WN101"]


def test_using_clause():
    schema = Schema.from_ddl(
        "CREATE TABLE o (oid INT PRIMARY KEY, amount INT); CREATE TABLE p (id INT PRIMARY KEY, oid INT)"
    )
    assert found("SELECT SUM(o.amount) FROM o JOIN p USING (oid)", schema=schema) == ["WN101"]
    assert found("SELECT SUM(o.amount) FROM p JOIN o USING (oid)", schema=schema) == ["WN101"]


def test_indicator_sum_is_a_row_count_warning():
    sql = "SELECT SUM(CASE WHEN c.country = 'DE' THEN 1 ELSE 0 END) FROM orders o JOIN customers c ON c.id = o.customer_id"
    assert found(sql) == []  # counts orders of German customers: orders keep their grain
    # counting the key of a repeated table says "I count orders": warn
    sql = "SELECT COUNT(o.id) FROM orders o JOIN order_items i ON i.order_id = o.id WHERE i.sku = 'MUG'"
    report = wrongnumber.check(sql, dialect="duckdb", schema=SHOP)
    assert [(f.rule, f.severity) for f in report.findings] == [("WN101", "warning")]
    # chasm trap: no table keeps its grain, so even a row count is wrong
    sql = (
        "SELECT SUM(CASE WHEN o.status = 'paid' THEN 1 ELSE 0 END) FROM orders o "
        "JOIN order_items i ON i.order_id = o.id JOIN payments p ON p.order_id = o.id"
    )
    assert found(sql) == ["WN101"]


def test_sum_unchanged_when_filter_pins_the_many_side():
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE t (id INT PRIMARY KEY, price INT, cust INT); CREATE TABLE ym (cust INT, month TEXT);"
        "INSERT INTO t VALUES (1, 10, 7), (2, 20, 7); INSERT INTO ym VALUES (7, '2012-01'), (7, '2012-02');"
    )
    sql = "SELECT SUM(CASE WHEN ym.month = '2012-01' THEN t.price ELSE 0 END) FROM t JOIN ym ON ym.cust = t.cust"
    (f,) = wrongnumber.check(sql, db=DuckDB(con)).findings
    assert f.severity == "info"
    (f,) = wrongnumber.check("SELECT SUM(t.price) FROM t JOIN ym ON ym.cust = t.cust", db=DuckDB(con)).findings
    assert f.severity == "error" and "As written: 60" in f.evidence
