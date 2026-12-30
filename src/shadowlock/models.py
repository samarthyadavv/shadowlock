"""Plain data passed between steps."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


class ShadowlockError(Exception):
    """A problem the user (or agent) can fix. The message says how."""


@dataclass(frozen=True)
class ColumnStats:
    null_frac: float = 0.0
    n_distinct: float = -1.0  # Postgres convention: negative means a share of the rows
    avg_width: int = 8
    correlation: float = 1.0


@dataclass(frozen=True)
class TableProfile:
    rows: int
    columns: dict[str, ColumnStats] = field(default_factory=dict)


@dataclass(frozen=True)
class Policy:
    """Limits set by a human. The agent can read these but no tool lets it change them."""

    max_freeze_ms: int = 1000
    busy_seconds: float = 4.0
    max_rows: int = 1_000_000
    max_run_seconds: int = 300
    allow_breaking: bool = False

    def __post_init__(self) -> None:
        if self.busy_seconds * 1000 <= self.max_freeze_ms:
            raise ShadowlockError("policy.json: busy_seconds must be longer than max_freeze_ms")


@dataclass(frozen=True)
class Project:
    """The folder a team commits: schema.sql, profile.json, policy.json."""

    schema_sql: str
    tables: dict[str, TableProfile]
    overrides: dict[str, str]
    policy: Policy

    @classmethod
    def load(cls, folder: Path) -> Project:
        for name in ("schema.sql", "profile.json"):
            if not (folder / name).exists():
                raise ShadowlockError(f"{folder / name} is missing. Run `shadowlock export` first.")
        raw = json.loads((folder / "profile.json").read_text())
        policy_file = folder / "policy.json"
        policy = json.loads(policy_file.read_text()) if policy_file.exists() else {}
        return cls(
            schema_sql=(folder / "schema.sql").read_text(),
            tables={
                name: TableProfile(
                    rows=table["rows"],
                    columns={c: ColumnStats(**s) for c, s in table.get("columns", {}).items()},
                )
                for name, table in raw["tables"].items()
            },
            overrides=raw.get("overrides", {}),
            policy=Policy(**policy),
        )


@dataclass(frozen=True)
class Statement:
    sql: str
    kind: str


@dataclass(frozen=True)
class Migration:
    statements: list[Statement]
    tables: set[str]
    mode: str  # "transaction": we wrap it. "autocommit": one by one. "file": it has its own BEGIN.
    opaque: bool  # contains code we cannot see into, such as a DO block
    adds_data_rule: bool  # adds a foreign key, unique or check rule that real rows might break


@dataclass(frozen=True)
class ShadowTable:
    name: str
    rows: int
    columns: list[str]
    key: str | None
    key_sql: str | None  # SQL giving the key of row {i}
    write_column: str | None  # a column UPDATE is allowed to set


@dataclass(frozen=True)
class Shadow:
    template: str
    role: str
    tables: dict[str, ShadowTable]
    index_owner: dict[str, str]  # index name -> table name


@dataclass
class StatementRun:
    sql: str
    start: float
    end: float
    error: str | None = None


@dataclass(frozen=True)
class Freeze:
    """The longest any app query waited, and what it was waiting behind."""

    ms: float = 0.0
    table: str | None = None
    kind: str | None = None
    statement: str | None = None


@dataclass
class Run:
    rows: int  # rows in the largest table involved
    outcome: str  # "applied", "lock_timeout", "error" or "timeout"
    duration_ms: float
    freeze: Freeze
    baseline_p99_ms: float
    broken_queries: dict[str, str]
    locks: dict[str, str]
    statements: list[StatementRun]
    error: str | None = None
    queries: list[tuple[str, float, float]] = field(
        default_factory=list
    )  # kind, due, answered (s from start)


@dataclass(frozen=True)
class Reason:
    code: str
    message: str
    fix: str
    table: str | None = None
    statement: str | None = None
    freeze_ms: float | None = None


@dataclass
class Report:
    verdict: str  # "safe" or "unsafe"
    summary: str
    reasons: list[Reason]
    freeze_ms: float
    freeze_is_estimate: bool
    busy_freeze_ms: float | None
    max_freeze_ms: int
    tested_rows: dict[str, int]
    production_rows: dict[str, int]
    locks: dict[str, str]
    notes: list[str]
    safer_sql: str | None = None
    safer_sql_freeze_ms: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)
