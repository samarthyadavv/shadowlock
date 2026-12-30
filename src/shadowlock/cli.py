"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from psycopg import sql

from shadowlock import db, pipeline
from shadowlock.models import Project, Report, ShadowlockError
from shadowlock.steps import export_profile
from shadowlock.steps.judge import seconds

DEFAULT_SERVER = "postgresql://postgres:shadow@127.0.0.1:5544/postgres"
SAFE, UNSAFE, NOT_TESTED = 0, 1, 2


def print_report(report: Report) -> None:
    print(f"\n{report.verdict.upper()}  {report.summary}\n")
    for name, rows in report.production_rows.items():
        lock = report.locks.get(name, "lock too brief to see")
        print(f"  {name}: {rows:,} rows in production, {report.tested_rows[name]:,} rehearsed, {lock}")
    for reason in report.reasons:
        print(f"\n  [{reason.code}] {reason.message}")
        if reason.statement:
            print(f"    Statement: {reason.statement}")
        print(f"    Fix: {reason.fix}")
    if report.safer_sql:
        print(f"\nThis version was rehearsed too. Longest wait: {seconds(report.safer_sql_freeze_ms)}.\n")
        print(report.safer_sql)
    for note in report.notes:
        print(f"  Note: {note}")


def rehearse(args: argparse.Namespace) -> int:
    text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text()
    say = lambda message: print(f"... {message}", file=sys.stderr)  # noqa: E731
    report = pipeline.run(args.server, Project.load(args.dir), text, say)
    print(json.dumps(report.to_dict(), indent=2)) if args.json else print_report(report)
    return SAFE if report.verdict == "safe" else UNSAFE


def export(args: argparse.Namespace) -> int:
    sizes = export_profile.run(args.dsn, args.dir)
    print(
        f"Wrote {args.dir}/schema.sql and {args.dir}/profile.json for {len(sizes)} tables. No rows were read."
    )
    return SAFE


def mcp(args: argparse.Namespace) -> int:
    from shadowlock.mcp_server import build

    build(args.server, args.dir).run()
    return SAFE


def clean(args: argparse.Namespace) -> int:
    with db.connect(args.server) as conn:
        names = [r[0] for r in conn.execute("SELECT datname FROM pg_database") if r[0].startswith(db.PREFIX)]
        for name in names:
            db.drop_database(conn, name)
        roles = [r[0] for r in conn.execute("SELECT rolname FROM pg_roles") if r[0].startswith(db.PREFIX)]
        for role in roles:
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
    print(f"Removed {len(names)} databases.")
    return SAFE


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="shadowlock", description="Rehearse Postgres migrations.")
    parser.add_argument(
        "--dir", type=Path, default=Path("shadowlock"), help="folder with schema.sql and profile.json"
    )
    parser.add_argument(
        "--server",
        default=os.environ.get("SHADOWLOCK_SERVER", DEFAULT_SERVER),
        help="a throwaway Postgres server (or set SHADOWLOCK_SERVER)",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("rehearse", help="rehearse one migration file")
    command.add_argument("file", help="path to the SQL file, or - for stdin")
    command.add_argument("--json", action="store_true")
    command.set_defaults(run=rehearse)

    command = commands.add_parser("export", help="save schema and table statistics from a real database")
    command.add_argument("dsn", help="read-only connection string, ideally to a replica")
    command.set_defaults(run=export)

    commands.add_parser("mcp", help="serve the tools to a coding agent over stdio").set_defaults(run=mcp)
    commands.add_parser("clean", help="delete all rehearsal databases").set_defaults(run=clean)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    try:
        sys.exit(args.run(args))
    except ShadowlockError as error:
        print(f"shadowlock: {error}", file=sys.stderr)
        sys.exit(NOT_TESTED)


if __name__ == "__main__":
    main()
