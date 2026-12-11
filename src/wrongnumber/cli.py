"""Command line: ``wrongnumber check``, ``wrongnumber rules``, ``wrongnumber explain``."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import textwrap
from pathlib import Path

from . import __version__
from .engine import RULES, check
from .findings import SEVERITIES, Finding, Report
from .schema import Schema

RANK = {s: i for i, s in enumerate(SEVERITIES)}  # error=0 is worst


# ---------------------------------------------------------------- formatting


class Style:
    def __init__(self, color: bool):
        self.color = color

    def __call__(self, text: str, *codes: str) -> str:
        if not self.color or not codes:
            return text
        table = {"bold": "1", "dim": "2", "red": "31", "yellow": "33", "blue": "34", "cyan": "36", "green": "32"}
        return "\033[" + ";".join(table[c] for c in codes) + "m" + text + "\033[0m"


SEV_COLOR = {"error": "red", "warning": "yellow", "info": "blue"}


def _wrap(label: str, text: str, width: int, style: Style, *codes: str) -> list[str]:
    """Wrap ``text`` under a two-space indent, with ``label`` (already styled) on the first line."""
    prefix = f"{label} " if label else ""
    plain = len(label) + 1 if label else 0
    lines = textwrap.wrap(text, width=max(40, width - 2 - plain)) or [""]
    first = f"  {style(prefix.rstrip(), *codes)} " if label else "  "
    return [first + lines[0]] + ["  " + " " * plain + ln for ln in lines[1:]]


def format_text(reports: list[Report], style: Style, width: int = 100) -> str:
    out: list[str] = []
    for rep in reports:
        lines = rep.sql.splitlines() if rep.sql else []
        for f in rep.findings:
            loc = f"{rep.source}:{f.line or 1}:{f.col or 1}"
            head = f"{style(loc, 'bold')}  {style(f.severity, 'bold', SEV_COLOR[f.severity])}  "
            head += style(f"{f.rule} {f.name}", "dim")
            out.append(head)
            if f.line and 0 < f.line <= len(lines):
                src = lines[f.line - 1]
                gutter = " " * len(str(f.line))
                start = max((f.col or 1) - 1, 0)
                carets = max(1, min(len(f.snippet) or 1, len(src) - start))
                out.append(f"{gutter} {style('│', 'blue')}")
                out.append(f"{style(str(f.line), 'blue')} {style('│', 'blue')} {src}")
                out.append(f"{gutter} {style('│', 'blue')} {' ' * start}{style('^' * carets, SEV_COLOR[f.severity])}")
            out.extend(_wrap("", f.message, width, style))
            if f.evidence:
                out.extend(_wrap("measured:", f.evidence, width, style, "bold", "cyan"))
            if f.hint:
                out.extend(_wrap("fix:", f.hint, width, style, "bold", "green"))
            out.append("")
        for err in rep.errors:
            out.append(f"{style(rep.source, 'bold')}  {style('failed', 'bold', 'red')}  {err}")
    counts = {s: sum(f.severity == s for r in reports for f in r.findings) for s in SEVERITIES}
    files = len(reports)
    failed = sum(bool(r.errors) for r in reports)
    if failed:
        out.append(style(f"{failed} of {files} file{'s' * (files != 1)} could not be parsed.", "red"))
    if sum(counts.values()) == 0:
        if failed < files:
            checked = files - failed
            out.append(style(f"No wrong numbers found in {checked} file{'s' * (checked != 1)}.", "green"))
    else:
        parts = [style(f"{n} {s}{'s' * (n != 1)}", SEV_COLOR[s]) for s, n in counts.items() if n]
        out.append(f"Found {', '.join(parts)} in {files} file{'s' * (files != 1)}.")
    return "\n".join(out)


def format_github(reports: list[Report]) -> str:
    level = {"error": "error", "warning": "warning", "info": "notice"}
    out = []
    for rep in reports:
        for f in rep.findings:
            msg = f"{f.message} Fix: {f.hint}" if f.hint else f.message
            msg = msg.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            out.append(
                f"::{level[f.severity]} file={rep.source},line={f.line or 1},col={f.col or 1},title={f.rule} {f.name}::{msg}"
            )
    return "\n".join(out)


def format_json(reports: list[Report]) -> str:
    return json.dumps([r.to_dict() for r in reports], indent=2, default=str)


# ------------------------------------------------------------------ commands


def _load_schema(paths: list[str], dialect: str | None) -> Schema | None:
    schema = None
    for p in paths:
        s = Schema.load(p, dialect)
        schema = s if schema is None else schema.merge(s)
    return schema


def _rule_filter(select: str | None, ignore: str | None) -> list[str]:
    def match(rid: str, spec: str) -> bool:
        return any(rid.startswith(p.strip().upper()) for p in spec.split(",") if p.strip())

    ids = [r for r in RULES if not select or match(r, select)]
    return [r for r in ids if not ignore or not match(r, ignore)]


def cmd_check(args: argparse.Namespace) -> int:
    from . import rules  # noqa: F401  (registers rules before filtering)

    db = None
    if args.db:
        from .db import connect

        db = connect(args.db)
    schema = _load_schema(args.schema or [], args.dialect)
    selected = _rule_filter(args.select, args.ignore)
    inputs: list[tuple[str, str]] = []
    if args.sql:
        inputs.append(("<sql>", args.sql))
    for name in args.files:
        if name == "-":
            inputs.append(("<stdin>", sys.stdin.read()))
            continue
        path = Path(name)
        if not path.exists():
            print(f"wrongnumber: {name}: no such file or directory", file=sys.stderr)
            return 2
        files = sorted(path.rglob("*.sql")) if path.is_dir() else [path]
        inputs.extend((str(p), p.read_text(encoding="utf-8", errors="replace")) for p in files)
    if not inputs:
        print("wrongnumber: nothing to check (pass .sql files, a directory, '-' or --sql)", file=sys.stderr)
        return 2
    reports = []
    for source, sql in inputs:
        rep = check(sql, dialect=args.dialect, schema=schema, db=db, rules=selected, source=source)
        rep.findings = [f for f in rep.findings if RANK[f.severity] <= RANK[args.min_severity]]
        reports.append(rep)
    if args.format == "json":
        print(format_json(reports))
    elif args.format == "github":
        text = format_github(reports)
        if text:
            print(text)
    else:
        color = args.color == "always" or (args.color == "auto" and sys.stdout.isatty() and "NO_COLOR" not in os.environ)
        width = min(shutil.get_terminal_size((100, 24)).columns, 100)
        print(format_text(reports, Style(color), width))
    if any(r.errors for r in reports) and not any(r.findings for r in reports):
        return 2
    if args.fail_on == "never":
        return 0
    worst = min((RANK[f.severity] for r in reports for f in r.findings), default=99)
    return 1 if worst <= RANK[args.fail_on] else 0


def cmd_rules(_: argparse.Namespace) -> int:
    from . import rules  # noqa: F401

    for r in RULES.values():
        print(f"{r.id}  {r.name:<24} {r.summary}")
    return 0


def cmd_explain(args: argparse.Namespace) -> int:
    from . import rules  # noqa: F401

    rid = args.rule.upper()
    match = RULES.get(rid) or next((r for r in RULES.values() if r.name == args.rule), None)
    if match is None:
        print(f"unknown rule {args.rule!r}; see `wrongnumber rules`", file=sys.stderr)
        return 2
    mod = sys.modules[match.func.__module__]
    print(f"{match.id} {match.name}\n\n{match.summary}\n")
    if mod.__doc__:
        print(mod.__doc__.strip())
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from .mcp_server import serve

    db = None
    if args.db:
        from .db import connect

        db = connect(args.db)
    serve(_load_schema(args.schema or [], args.dialect), db, args.dialect)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wrongnumber", description="Find SQL that runs fine and returns the wrong number.")
    p.add_argument("--version", action="version", version=f"wrongnumber {__version__}")
    sub = p.add_subparsers(dest="command")

    c = sub.add_parser("check", help="check SQL files (the default command)")
    c.add_argument("files", nargs="*", help=".sql files or directories; '-' reads stdin")
    c.add_argument("--sql", help="check this SQL string")
    c.add_argument("-d", "--dialect", help="sqlglot dialect: postgres, duckdb, sqlite, snowflake, bigquery, ...")
    c.add_argument("-s", "--schema", action="append", help="schema file: .sql (CREATE TABLE), .json or .yaml")
    c.add_argument("--db", help="read-only database to read keys from and measure impact: duckdb:PATH or sqlite:PATH")
    c.add_argument("--select", help="only these rules, e.g. WN101,WN2")
    c.add_argument("--ignore", help="skip these rules")
    c.add_argument("--format", choices=["text", "json", "github"], default="text")
    c.add_argument("--min-severity", choices=SEVERITIES, default="info", help="hide findings below this")
    c.add_argument("--fail-on", choices=[*SEVERITIES, "never"], default="warning", help="exit 1 at this severity")
    c.add_argument("--color", choices=["auto", "always", "never"], default="auto")
    c.set_defaults(func=cmd_check)

    r = sub.add_parser("rules", help="list rules")
    r.set_defaults(func=cmd_rules)
    e = sub.add_parser("explain", help="explain one rule")
    e.add_argument("rule")
    e.set_defaults(func=cmd_explain)
    m = sub.add_parser("mcp", help="run an MCP server (stdio) so coding agents can check their SQL")
    m.add_argument("-d", "--dialect")
    m.add_argument("-s", "--schema", action="append")
    m.add_argument("--db")
    m.set_defaults(func=cmd_mcp)
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in ("check", "rules", "explain", "mcp", "-h", "--help", "--version"):
        argv.insert(0, "check")
    args = build_parser().parse_args(argv)
    if not getattr(args, "func", None):
        build_parser().print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = ["main", "Finding"]
