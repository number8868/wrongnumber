"""Table metadata the rules need: column types, nullability and unique keys.

A schema can come from a JSON/YAML file, from ``CREATE TABLE`` statements, or
from a live database. Every source is optional: rules degrade to warnings when
they cannot prove something.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp


def norm(name: str) -> str:
    return name.strip('"`[]').lower()


@dataclass
class Column:
    name: str
    type: str = ""
    nullable: bool | None = None  # None = unknown


@dataclass
class Table:
    name: str
    columns: dict[str, Column] = field(default_factory=dict)
    unique_keys: list[frozenset[str]] = field(default_factory=list)

    def is_unique_on(self, cols: set[str]) -> bool | None:
        """True if some known unique key is covered by ``cols``.

        Returns None when the table has no declared keys at all, because then
        we genuinely do not know.
        """
        cols = {norm(c) for c in cols}
        if any(key <= cols for key in self.unique_keys):
            return True
        if not self.unique_keys:
            return None
        return False


@dataclass
class Schema:
    tables: dict[str, Table] = field(default_factory=dict)
    # True when keys came from a source that lists all of them (DDL, a
    # database, or a file); then "no key covers these columns" means False.
    complete_keys: bool = False

    def table(self, name: str) -> Table | None:
        name = norm(name)
        if name in self.tables:
            return self.tables[name]
        parts = name.split(".")
        # "main.orders" / "db.main.orders" -> "orders" only for the default schemas
        if len(parts) >= 2 and parts[-2] in ("main", "public", "dbo"):
            return self.tables.get(parts[-1])
        if len(parts) >= 3:
            return self.tables.get(".".join(parts[-2:]))
        return None

    def column(self, table: str, column: str) -> Column | None:
        t = self.table(table)
        return t.columns.get(norm(column)) if t else None

    def mapping(self) -> dict[str, dict[str, str]]:
        """The ``{table: {column: type}}`` dict sqlglot's qualifier takes."""
        return {
            t.name: {c.name: (c.type or "UNKNOWN") for c in t.columns.values()} for t in self.tables.values() if t.columns
        }

    def merge(self, other: Schema) -> Schema:
        out = Schema(dict(self.tables), self.complete_keys or other.complete_keys)
        for name, t in other.tables.items():
            if name not in out.tables:
                out.tables[name] = t
                continue
            mine = out.tables[name]
            cols = dict(mine.columns)
            for c in t.columns.values():
                old = cols.get(c.name)
                cols[c.name] = Column(
                    c.name,
                    c.type or (old.type if old else ""),
                    c.nullable if c.nullable is not None else (old.nullable if old else None),
                )
            keys = list(dict.fromkeys(mine.unique_keys + t.unique_keys))
            out.tables[name] = Table(name, cols, keys)
        return out

    # ------------------------------------------------------------------ loaders

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Schema:
        """Load the documented file format::

        tables:
          orders:
            columns: {id: INT, customer_id: INT, amount: DECIMAL}
            primary_key: [id]
            unique: [[order_no]]
            not_null: [customer_id]
            nullable: [coupon_code]
        """
        tables: dict[str, Table] = {}
        raw = data.get("tables", data)
        for tname, spec in raw.items():
            spec = spec or {}
            cols_spec = spec.get("columns", {})
            if isinstance(cols_spec, list):
                cols_spec = {c: "" for c in cols_spec}
            pk = [norm(c) for c in spec.get("primary_key", []) or []]
            not_null = {norm(c) for c in spec.get("not_null", []) or []} | set(pk)
            nullable = {norm(c) for c in spec.get("nullable", []) or []}
            cols = {}
            for cname, ctype in cols_spec.items():
                n = norm(cname)
                null = False if n in not_null else (True if n in nullable else None)
                cols[n] = Column(n, str(ctype or ""), null)
            keys = [frozenset(pk)] if pk else []
            for key in spec.get("unique", []) or []:
                key = [key] if isinstance(key, str) else key
                keys.append(frozenset(norm(c) for c in key))
            tables[norm(tname)] = Table(norm(tname), cols, keys)
        return cls(tables, complete_keys=True)

    @classmethod
    def from_ddl(cls, sql: str, dialect: str | None = None) -> Schema:
        tables: dict[str, Table] = {}
        for stmt in sqlglot.parse(sql, read=dialect):
            if not isinstance(stmt, exp.Create) or stmt.args.get("kind", "").upper() != "TABLE":
                continue
            target = stmt.this
            if not isinstance(target, exp.Schema):
                continue  # CREATE TABLE ... AS SELECT
            tname = norm(target.this.name)
            cols: dict[str, Column] = {}
            keys: list[frozenset[str]] = []
            for item in target.expressions:
                if isinstance(item, exp.ColumnDef):
                    cname = norm(item.name)
                    ctype = item.args["kind"].sql(dialect=dialect) if item.args.get("kind") else ""
                    null: bool | None = True
                    for cons in item.args.get("constraints", []) or []:
                        kind = cons.args.get("kind")
                        if isinstance(kind, exp.NotNullColumnConstraint):
                            null = bool(kind.args.get("allow_null"))
                        elif isinstance(kind, exp.PrimaryKeyColumnConstraint):
                            null = False
                            keys.append(frozenset([cname]))
                        elif isinstance(kind, exp.UniqueColumnConstraint):
                            keys.append(frozenset([cname]))
                    cols[cname] = Column(cname, ctype, null)
                elif isinstance(item, (exp.PrimaryKey, exp.Constraint)):
                    inner = item
                    if isinstance(item, exp.Constraint):
                        inner = next(
                            (e for e in item.expressions if isinstance(e, (exp.PrimaryKey, exp.UniqueColumnConstraint))),
                            None,
                        )
                    if isinstance(inner, exp.PrimaryKey):
                        names = [norm(e.name) for e in inner.expressions]
                        keys.append(frozenset(names))
                        for n in names:
                            if n in cols:
                                cols[n].nullable = False
                    elif isinstance(inner, exp.UniqueColumnConstraint) and inner.this is not None:
                        names = [norm(e.name) for e in inner.this.expressions]
                        keys.append(frozenset(names))
                elif isinstance(item, exp.UniqueColumnConstraint) and item.this is not None:
                    keys.append(frozenset(norm(e.name) for e in item.this.expressions))
            tables[tname] = Table(tname, cols, list(dict.fromkeys(keys)))
        return cls(tables, complete_keys=True)

    @classmethod
    def load(cls, path: str | Path, dialect: str | None = None) -> Schema:
        path = Path(path)
        text = path.read_text()
        if path.suffix == ".sql":
            return cls.from_ddl(text, dialect)
        if path.suffix in (".yml", ".yaml"):
            try:
                import yaml  # type: ignore[import-untyped]
            except ImportError as e:  # pragma: no cover - depends on env
                raise SystemExit("YAML schemas need PyYAML: pip install 'wrongnumber[yaml]'") from e
            return cls.from_dict(yaml.safe_load(text) or {})
        return cls.from_dict(json.loads(text))


def guess_unique(table: str, cols: set[str]) -> bool:
    """Naming heuristic used only when no schema says otherwise.

    ``id`` and ``<table>_id`` / ``<table>_key`` (singular or plural table
    name, with a ``dim_``/``fact_`` prefix stripped) are assumed to be keys.
    """
    base = norm(table).rsplit(".", 1)[-1]
    stems = {base}
    for prefix in ("dim_", "fact_", "tbl_", "t_"):
        if base.startswith(prefix):
            stems.add(base[len(prefix) :])
    for s in list(stems):
        if s.endswith("ies"):
            stems.add(s[:-3] + "y")
        elif s.endswith("s"):
            stems.add(s[:-1])
    candidates = {"id"} | {f"{s}_id" for s in stems} | {f"{s}_key" for s in stems} | {f"{s}id" for s in stems}
    return any(norm(c) in candidates for c in cols)
