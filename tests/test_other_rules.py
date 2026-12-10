import duckdb
import pytest

import wrongnumber
from wrongnumber.db import DuckDB

from .conftest import found


@pytest.mark.parametrize("sql", ["SELECT SUM(DISTINCT amount) FROM orders", "SELECT AVG(DISTINCT o.amount) FROM orders o"])
def test_sum_distinct(sql):
    assert "WN102" in found(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(amount) FROM orders",
        "SELECT COUNT(DISTINCT status) FROM orders",
        "SELECT DISTINCT status FROM orders",
    ],
)
def test_sum_distinct_silent(sql):
    assert "WN102" not in found(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c.id, COUNT(*) FROM customers c LEFT JOIN orders o ON o.customer_id = c.id GROUP BY c.id",
        "SELECT c.country, COUNT(1) FROM customers c LEFT JOIN orders o ON o.customer_id = c.id GROUP BY c.country",
    ],
)
def test_count_star_left_join(sql):
    assert "WN104" in found(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c.id, COUNT(o.id) FROM customers c LEFT JOIN orders o ON o.customer_id = c.id GROUP BY c.id",
        "SELECT c.id, COUNT(*) FROM customers c JOIN orders o ON o.customer_id = c.id GROUP BY c.id",
        "SELECT o.status, COUNT(*) FROM customers c LEFT JOIN orders o ON o.customer_id = c.id GROUP BY o.status",
        "SELECT COUNT(*) FROM customers c LEFT JOIN orders o ON o.customer_id = c.id",
    ],
)
def test_count_star_left_join_silent(sql):
    assert "WN104" not in found(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(CASE WHEN status = 'paid' THEN 1 ELSE 0 END) * 100 / COUNT(*) FROM orders",
        "SELECT COUNT(coupon) / COUNT(*) FROM orders",
        "SELECT SUM(quantity) / COUNT(DISTINCT order_id) FROM order_items",
    ],
)
def test_integer_division(sql):
    assert "WN301" in found(sql, dialect="postgres")
    assert "WN301" in found(sql, dialect="sqlite")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT CAST(SUM(CASE WHEN status = 'paid' THEN 1 ELSE 0 END) AS REAL) * 100 / COUNT(*) FROM orders",
        "SELECT COUNT(coupon) * 1.0 / COUNT(*) FROM orders",
        "SELECT SUM(amount) / COUNT(*) FROM orders",  # DECIMAL numerator
        "SELECT AVG(quantity) / 2 FROM order_items",
    ],
)
def test_integer_division_silent(sql):
    assert "WN301" not in found(sql, dialect="postgres")


def test_integer_division_dialects():
    sql = "SELECT COUNT(coupon) / COUNT(*) FROM orders"
    assert "WN301" not in found(sql, dialect="duckdb")
    assert "WN301" not in found(sql, dialect="bigquery")
    report = wrongnumber.check(sql, schema=__import__("tests.conftest", fromlist=["SHOP"]).SHOP)
    assert [(f.rule, f.severity) for f in report.findings] == [("WN301", "info")]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(amount) FROM orders WHERE created_at BETWEEN '2025-01-01' AND '2025-01-31'",
        "SELECT SUM(amount) FROM orders WHERE created_at <= '2025-01-31'",
        "SELECT SUM(amount) FROM orders WHERE created_at <= DATE '2025-01-31'",
        "SELECT SUM(amount) FROM orders WHERE '2025-01-31' >= created_at",
    ],
)
def test_date_upper_bound(sql):
    assert "WN401" in found(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(amount) FROM orders WHERE created_at < '2025-02-01'",
        "SELECT SUM(amount) FROM orders WHERE ship_date <= '2025-01-31'",  # DATE column
        "SELECT SUM(amount) FROM orders WHERE created_at <= '2025-01-31 23:59:59'",
        "SELECT SUM(amount) FROM orders WHERE created_at >= '2025-01-01'",
    ],
)
def test_date_upper_bound_silent(sql):
    assert "WN401" not in found(sql)


def test_date_upper_bound_measured():
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE ev (id INT PRIMARY KEY, ts TIMESTAMP); INSERT INTO ev VALUES "
        "(1, '2025-01-31 00:00:00'), (2, '2025-01-31 15:00:00'), (3, '2025-01-30 10:00:00')"
    )
    (f,) = wrongnumber.check("SELECT COUNT(*) FROM ev WHERE ts <= '2025-01-31'", db=DuckDB(con)).findings
    assert "1 ev rows have ts on 2025-01-31" in f.evidence


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT country, name, COUNT(*) FROM customers GROUP BY country",
        "SELECT o.status, o.amount FROM orders o GROUP BY o.status",
    ],
)
def test_ungrouped_column(sql):
    assert "WN501" in found(sql, dialect="sqlite")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c.id, c.name, COUNT(*) FROM customers c JOIN orders o ON o.customer_id = c.id GROUP BY c.id",
        "SELECT country, COUNT(*) FROM customers GROUP BY country",
        "SELECT country, name, MAX(id) FROM customers GROUP BY country",  # SQLite bare-column MAX
        "SELECT country, UPPER(country) FROM customers GROUP BY country",
    ],
)
def test_ungrouped_column_silent(sql):
    assert "WN501" not in found(sql, dialect="sqlite")


def test_ungrouped_column_skipped_on_strict_dialects():
    assert "WN501" not in found("SELECT country, name FROM customers GROUP BY country", dialect="postgres")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT name FROM customers LIMIT 5",
        "SELECT c.name, SUM(o.amount) AS s FROM customers c JOIN orders o ON o.customer_id = c.id GROUP BY c.name LIMIT 1",
    ],
)
def test_limit_without_order(sql):
    assert "WN601" in found(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT name FROM customers ORDER BY id LIMIT 5",
        "SELECT name FROM customers c WHERE EXISTS (SELECT 1 FROM orders o WHERE o.customer_id = c.id LIMIT 1)",
        "SELECT COUNT(*) FROM orders LIMIT 1",
    ],
)
def test_limit_without_order_silent(sql):
    assert "WN601" not in found(sql)


def test_ungrouped_column_determined_through_join_equality():
    sql = "SELECT c.name, COUNT(*) FROM orders o JOIN customers c ON c.id = o.customer_id GROUP BY o.customer_id"
    assert "WN501" not in found(sql, dialect="sqlite")
    sql = "SELECT c.name, COUNT(*) FROM orders o JOIN customers c ON c.id = o.customer_id GROUP BY o.status"
    assert "WN501" in found(sql, dialect="sqlite")
