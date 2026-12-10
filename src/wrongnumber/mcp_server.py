"""MCP server: lets coding agents check SQL before they report a number.

Run ``wrongnumber mcp --db duckdb:warehouse.duckdb`` (or ``--schema schema.sql``)
and register it with your agent, e.g. for Claude Code::

    claude mcp add wrongnumber -- uvx --from 'wrongnumber[mcp]' wrongnumber mcp --db duckdb:./warehouse.duckdb
"""

from __future__ import annotations

from typing import Any

from .engine import check
from .feedback import feedback
from .schema import Schema

INSTRUCTIONS = (
    "Call check_sql on every SQL query whose result you are about to report or use, "
    "after it runs without errors. It finds queries that run but return wrong numbers "
    "(join fan-out double counting, NULL traps, integer division, date bounds). "
    "If it returns findings, fix the query and check again before answering."
)


def make_server(schema: Schema | None, db: Any, dialect: str | None):
    try:  # mcp >= 2
        from mcp.server.mcpserver import MCPServer as Server
    except ImportError:  # mcp 1.x
        try:
            from mcp.server.fastmcp import FastMCP as Server
        except ImportError as e:  # pragma: no cover - depends on env
            raise SystemExit("the MCP server needs the mcp package: pip install 'wrongnumber[mcp]'") from e

    server = Server("wrongnumber", instructions=INSTRUCTIONS)

    @server.tool()
    def check_sql(sql: str, dialect_override: str | None = None, schema_ddl: str | None = None) -> dict:
        """Check SQL for silent wrong-result bugs.

        Args:
            sql: one or more SQL statements.
            dialect_override: sqlglot dialect (postgres, duckdb, sqlite, snowflake, bigquery...).
            schema_ddl: optional CREATE TABLE statements with PRIMARY KEY/UNIQUE/NOT NULL, used
                in addition to the schema the server was started with.
        """
        d = dialect_override or dialect
        s = schema
        if schema_ddl:
            extra = Schema.from_ddl(schema_ddl, d)
            s = extra if s is None else s.merge(extra)
        report = check(sql, dialect=d, schema=s, db=db)
        return {
            "ok": not report.findings,
            "findings": [f.to_dict() for f in report.findings],
            "errors": report.errors,
            "repair_prompt": feedback(report, "info"),
        }

    return server


def serve(schema: Schema | None, db: Any, dialect: str | None) -> None:
    make_server(schema, db, dialect).run()
