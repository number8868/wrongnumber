import duckdb
import pytest

import wrongnumber
from wrongnumber.db import DuckDB

from .conftest import found


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c.name, o.id FROM customers c LEFT JOIN orders o ON o.customer_id = c.id WHERE o.status = 'paid'",
        "SELECT c.name FROM customers c LEFT JOIN orders o ON o.customer_id = c.id WHERE o.amount > 10 AND c.country = 'DE'",
        "SELECT c.name FROM orders o RIGHT JOIN customers c ON o.customer_id = c.id WHERE o.status IN ('paid')",
        "SELECT c.name FROM customers c LEFT JOIN orders o ON o.customer_id = c.id WHERE UPPER(o.status) LIKE 'P%'",
    ],
)
def test_left_join_filtered(sql):
    assert "WN201" in found(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c.name FROM customers c LEFT JOIN orders o ON o.customer_id = c.id AND o.status = 'paid'",
        "SELECT c.name FROM customers c LEFT JOIN orders o ON o.customer_id = c.id WHERE o.id IS NULL",
        "SELECT c.name FROM customers c LEFT JOIN orders o ON o.customer_id = c.id WHERE o.status = 'paid' OR o.id IS NULL",
        "SELECT c.name FROM customers c LEFT JOIN orders o ON o.customer_id = c.id WHERE COALESCE(o.status, 'x') <> 'paid'",
        "SELECT c.name FROM customers c LEFT JOIN orders o ON o.customer_id = c.id WHERE c.country = 'DE'",
        "SELECT c.name FROM customers c JOIN orders o ON o.customer_id = c.id WHERE o.status = 'paid'",
    ],
)
def test_left_join_filtered_silent(sql):
    assert "WN201" not in found(sql)


def test_not_in_nullable_subquery():
    sql = "SELECT name FROM customers WHERE id NOT IN (SELECT referrer_id FROM customers)"
    report = wrongnumber.check(sql, dialect="duckdb", schema=__import__("tests.conftest", fromlist=["SHOP"]).SHOP)
    assert [(f.rule, f.severity) for f in report.findings] == [("WN202", "error")]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT name FROM customers WHERE id NOT IN (SELECT customer_id FROM orders)",  # NOT NULL column
        "SELECT name FROM customers WHERE id NOT IN (SELECT referrer_id FROM customers WHERE referrer_id IS NOT NULL)",
        "SELECT name FROM customers WHERE id IN (SELECT referrer_id FROM customers)",
        "SELECT name FROM customers WHERE country NOT IN ('DE', 'FR')",
    ],
)
def test_not_in_silent(sql):
    assert "WN202" not in found(sql)


def test_not_in_unknown_nullability_is_warning():
    report = wrongnumber.check("SELECT * FROM a WHERE x NOT IN (SELECT y FROM b)", dialect="duckdb")
    assert [(f.rule, f.severity) for f in report.findings] == [("WN202", "warning")]


def test_not_in_measured():
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE a (x INT); CREATE TABLE b (y INT); INSERT INTO a VALUES (1), (2); INSERT INTO b VALUES (1), (NULL)"
    )
    (f,) = wrongnumber.check("SELECT * FROM a WHERE x NOT IN (SELECT y FROM b)", db=DuckDB(con)).findings
    assert f.severity == "error" and "1 NULL value" in f.evidence


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM orders WHERE coupon = NULL",
        "SELECT * FROM orders WHERE NULL <> status",
        "SELECT CASE WHEN coupon = NULL THEN 1 END FROM orders",
    ],
)
def test_compare_null(sql):
    assert "WN203" in found(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE orders SET coupon = NULL WHERE id = 1",
        "SELECT * FROM orders WHERE coupon IS NULL",
        "SELECT * FROM orders WHERE coupon IS NOT NULL",
    ],
)
def test_compare_null_silent(sql):
    assert "WN203" not in found(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM orders WHERE status <> 'refunded'",
        "SELECT COUNT(*) FROM orders WHERE NOT status = 'refunded'",
        "SELECT COUNT(*) FROM orders WHERE status NOT IN ('refunded', 'void')",
        "SELECT COUNT(*) FROM orders WHERE coupon NOT LIKE 'STAFF%'",
    ],
)
def test_not_equal_drops_null(sql):
    assert "WN204" in found(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM orders WHERE (status <> 'refunded' OR status IS NULL)",
        "SELECT COUNT(*) FROM orders WHERE customer_id <> 3",  # NOT NULL column
        "SELECT COUNT(*) FROM a WHERE x <> 1",  # nullability unknown: stay quiet
        "SELECT COUNT(*) FROM orders WHERE status = 'paid'",
    ],
)
def test_not_equal_silent(sql):
    assert "WN204" not in found(sql)


def test_not_equal_evidence_and_skip_when_no_nulls():
    con = duckdb.connect()
    con.execute("CREATE TABLE t (id INT PRIMARY KEY, s TEXT); INSERT INTO t VALUES (1, 'a'), (2, NULL), (3, NULL)")
    (f,) = wrongnumber.check("SELECT COUNT(*) FROM t WHERE s <> 'a'", db=DuckDB(con)).findings
    assert "2 rows of t have s NULL" in f.evidence
    con.execute("DELETE FROM t WHERE s IS NULL")
    assert wrongnumber.check("SELECT COUNT(*) FROM t WHERE s <> 'a'", db=DuckDB(con)).findings == []
