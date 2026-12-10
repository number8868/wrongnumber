"""Cases from the first external review (Codex gpt-6.1-sol), each reproduced on a real engine."""

import sqlite3

import duckdb

import wrongnumber
from wrongnumber import Schema
from wrongnumber.db import SQLite, DuckDB

DDL = """
CREATE TABLE customers(id INT PRIMARY KEY, name TEXT);
CREATE TABLE orders(id INT PRIMARY KEY, customer_id INT NOT NULL, amount INT NOT NULL, status TEXT, ts TIMESTAMP);
CREATE TABLE items(id INT PRIMARY KEY, order_id INT);
"""
S = Schema.from_ddl(DDL)


def rules(sql, dialect="duckdb", schema=S, db=None):
    r = wrongnumber.check(sql, dialect=dialect, schema=schema, db=db)
    assert r.errors == [], r.errors
    return [f.rule for f in r.findings]


def test_sqlite_expression_index_does_not_crash():
    c = sqlite3.connect(":memory:")
    c.executescript("CREATE TABLE users(id INTEGER PRIMARY KEY, email TEXT); CREATE UNIQUE INDEX uq ON users(lower(email));")
    assert rules("SELECT * FROM users WHERE email = NULL", dialect="sqlite", schema=None, db=SQLite(c)) == ["WN203"]


def test_sqlite_partial_unique_index_is_not_a_key():
    c = sqlite3.connect(":memory:")
    c.executescript(
        "CREATE TABLE orders(id INTEGER PRIMARY KEY, amount INTEGER);"
        "CREATE TABLE items(id INTEGER PRIMARY KEY, order_id INTEGER, active INTEGER);"
        "CREATE UNIQUE INDEX uq ON items(order_id) WHERE active = 1;"
        "INSERT INTO orders VALUES (1, 100); INSERT INTO items VALUES (1, 1, 0), (2, 1, 0);"
    )
    assert "WN101" in rules(
        "SELECT SUM(o.amount) FROM orders o JOIN items i ON i.order_id = o.id", "sqlite", None, SQLite(c)
    )


def test_duckdb_schemas_are_not_merged_by_table_name():
    c = duckdb.connect()
    c.execute(
        "CREATE SCHEMA a; CREATE SCHEMA b; CREATE TABLE a.items(order_id INT PRIMARY KEY);"
        "CREATE TABLE b.items(id INT PRIMARY KEY, order_id INT); CREATE TABLE orders(id INT PRIMARY KEY, amount INT);"
        "INSERT INTO orders VALUES (1, 100); INSERT INTO b.items VALUES (1, 1), (2, 1);"
    )
    assert "WN101" in rules(
        "SELECT SUM(o.amount) FROM orders o JOIN b.items i ON i.order_id = o.id", schema=None, db=DuckDB(c)
    )


def test_not_in_over_outer_join_output():
    sql = "SELECT id FROM customers WHERE id NOT IN (SELECT o.customer_id FROM customers c LEFT JOIN orders o ON o.customer_id = c.id)"
    assert "WN202" in rules(sql)


def test_complete_schema_beats_naming_heuristic():
    s = Schema.from_ddl(
        "CREATE TABLE customers(id INT, name TEXT); CREATE TABLE orders(id INT PRIMARY KEY, customer_id INT, amount INT);"
    )
    assert rules("SELECT SUM(o.amount) FROM orders o JOIN customers c ON c.id = o.customer_id", schema=s) == ["WN101"]


def test_filtered_count_integer_division():
    assert rules("SELECT COUNT(*) FILTER (WHERE status = 'paid') / COUNT(*) FROM orders", "sqlite") == ["WN301"]


def test_not_in_through_cast():
    assert "WN202" in rules("SELECT id FROM customers WHERE id NOT IN (SELECT CAST(order_id AS BIGINT) FROM items)")


def test_group_by_function_does_not_group_its_column():
    assert rules("SELECT ts, COUNT(*) FROM orders GROUP BY DATE(ts)", "sqlite") == ["WN501"]


def test_max_date_sentinel_does_not_crash():
    assert rules("SELECT * FROM orders WHERE ts <= '9999-12-31'") == []


def test_postgres_sum_bigint_is_numeric():
    s = Schema.from_ddl("CREATE TABLE orders(amount BIGINT)", "postgres")
    assert rules("SELECT SUM(amount) / COUNT(*) FROM orders", "postgres", s) == []
    s = Schema.from_ddl("CREATE TABLE orders(amount INT)", "postgres")
    assert rules("SELECT SUM(amount) / COUNT(*) FROM orders", "postgres", s) == ["WN301"]


def test_cte_projection_keeps_primary_key():
    assert (
        rules("WITH c AS (SELECT id, name FROM customers) SELECT SUM(o.amount) FROM orders o JOIN c ON c.id = o.customer_id")
        == []
    )


def test_filtered_count_after_left_join():
    sql = "SELECT c.id, COUNT(*) FILTER (WHERE o.id IS NOT NULL) FROM customers c LEFT JOIN orders o ON o.customer_id = c.id GROUP BY c.id"
    assert "WN104" not in rules(sql)


def test_not_in_with_null_rejecting_filter():
    assert rules("SELECT id FROM customers WHERE id NOT IN (SELECT order_id FROM items WHERE order_id > 0)") == []


def test_coalesce_that_still_rejects_unmatched_rows():
    sql = "SELECT c.id FROM customers c LEFT JOIN orders o ON o.customer_id = c.id WHERE COALESCE(o.status, '') = 'paid'"
    assert rules(sql) == ["WN201"]
    keep = "SELECT c.id FROM customers c LEFT JOIN orders o ON o.customer_id = c.id WHERE COALESCE(o.status, '') <> 'paid'"
    assert rules(keep) == []
