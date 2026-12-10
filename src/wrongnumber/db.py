"""Optional live database: introspects keys and measures how wrong a query is.

Everything here is read-only. Measurements are plain ``SELECT`` statements
built from the user's own query, with a statement timeout where the engine
supports one.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from .schema import Column, Schema, Table, norm


class Database:
    """A thin, read-only wrapper over a DB-API connection."""

    dialect = ""

    def __init__(self, conn: Any):
        self.conn = conn
        self._unique_cache: dict[tuple[str, frozenset[str]], bool | None] = {}

    # Subclasses implement these two.
    def query(self, sql: str) -> list[tuple]:  # pragma: no cover - abstract
        raise NotImplementedError

    def schema(self) -> Schema:  # pragma: no cover - abstract
        raise NotImplementedError

    def rowid(self, alias: str) -> str | None:
        """An expression that identifies one physical row of ``alias``."""
        return None

    def is_unique(self, table: str, cols: set[str]) -> bool | None:
        key = (norm(table), frozenset(norm(c) for c in cols))
        if key not in self._unique_cache:
            col_sql = ", ".join(_q(c) for c in sorted(key[1]))
            dupes = f"SELECT 1 FROM {_qt(table)} GROUP BY {col_sql} HAVING COUNT(*) > 1 LIMIT 1"
            try:
                if self.query(dupes):
                    verdict = False
                else:
                    # No duplicates today. With fewer than two rows that proves nothing.
                    ((n,),) = self.query(f"SELECT COUNT(*) FROM (SELECT 1 FROM {_qt(table)} LIMIT 2) AS t")
                    verdict = True if n >= 2 else None
            except Exception:
                verdict = None
            self._unique_cache[key] = verdict
        return self._unique_cache[key]


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _qt(name: str) -> str:
    return ".".join(_q(p) for p in name.split("."))


class DuckDB(Database):
    dialect = "duckdb"

    @classmethod
    def open(cls, path: str) -> DuckDB:
        import duckdb

        return cls(duckdb.connect(path, read_only=path != ":memory:"))

    def query(self, sql: str) -> list[tuple]:
        return self.conn.execute(sql).fetchall()

    def rowid(self, alias: str) -> str | None:
        return f"{_q(alias)}.rowid"

    def schema(self) -> Schema:
        tables: dict[str, Table] = {}
        rows = self.query(
            "SELECT table_name, column_name, data_type, is_nullable "
            "FROM information_schema.columns "
            "WHERE table_schema NOT IN ('information_schema', 'pg_catalog') "
            "ORDER BY table_name, ordinal_position"
        )
        for tname, cname, ctype, nullable in rows:
            t = tables.setdefault(norm(tname), Table(norm(tname)))
            t.columns[norm(cname)] = Column(norm(cname), ctype, nullable == "YES")
        for tname, _kind, cols in self.query(
            "SELECT table_name, constraint_type, constraint_column_names "
            "FROM duckdb_constraints() WHERE constraint_type IN ('PRIMARY KEY', 'UNIQUE')"
        ):
            if norm(tname) in tables:
                tables[norm(tname)].unique_keys.append(frozenset(norm(c) for c in cols))
        return Schema(tables, complete_keys=False)


class SQLite(Database):
    dialect = "sqlite"

    @classmethod
    def open(cls, path: str) -> SQLite:
        uri = f"file:{Path(path).resolve()}?mode=ro" if path != ":memory:" else ":memory:"
        return cls(sqlite3.connect(uri, uri=path != ":memory:"))

    def query(self, sql: str) -> list[tuple]:
        return self.conn.execute(sql).fetchall()

    def rowid(self, alias: str) -> str | None:
        return f"{_q(alias)}.rowid"

    def schema(self) -> Schema:
        tables: dict[str, Table] = {}
        names = [r[0] for r in self.query("SELECT name FROM sqlite_master WHERE type = 'table'")]
        for tname in names:
            t = Table(norm(tname))
            pk = []
            for _cid, cname, ctype, notnull, _default, pkpos in self.query(f"PRAGMA table_info({_q(tname)})"):
                t.columns[norm(cname)] = Column(norm(cname), ctype, not notnull and not pkpos)
                if pkpos:
                    pk.append((pkpos, norm(cname)))
            if pk:
                t.unique_keys.append(frozenset(c for _, c in sorted(pk)))
            for row in self.query(f"PRAGMA index_list({_q(tname)})"):
                idx_name, unique = row[1], row[2]
                if unique:
                    cols = [norm(r[2]) for r in self.query(f"PRAGMA index_info({_q(idx_name)})")]
                    t.unique_keys.append(frozenset(cols))
            tables[t.name] = t
        return Schema(tables, complete_keys=False)


def connect(target: str) -> Database:
    """Open ``duckdb:path``, ``sqlite:path``, or a file path by extension."""
    for prefix, kind in (("duckdb:", DuckDB), ("sqlite:", SQLite)):
        if target.startswith(prefix):
            path = target[len(prefix) :]
            path = path[2:] if path.startswith("//") else path  # duckdb://x.db
            return kind.open(path or ":memory:")
    suffix = Path(target).suffix.lower()
    if suffix in (".duckdb", ".ddb", ".db") and _looks_like_duckdb(target):
        return DuckDB.open(target)
    if suffix in (".sqlite", ".sqlite3", ".db"):
        return SQLite.open(target)
    raise ValueError(f"cannot tell what database {target!r} is; prefix it with duckdb: or sqlite:")


def _looks_like_duckdb(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return Path(path).suffix.lower() != ".db"
    return not head.startswith(b"SQLite format 3")
