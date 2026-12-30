from shadowlock.models import Freeze, Policy, Run
from shadowlock.steps import judge

POLICY = Policy(max_freeze_ms=1000, busy_seconds=4)


def run_of(ms: float, outcome: str = "applied", **extra) -> Run:
    return Run(100, outcome, ms, Freeze(ms, "public.a", "read", "ALTER TABLE a"), 1.0, {}, {}, [], **extra)


def codes(quiet: Run, busy: Run | None, freeze_ms: float, estimated: bool = False) -> list[str]:
    return [reason.code for reason in judge.run(quiet, busy, freeze_ms, estimated, POLICY)]


def test_quick_migration_passes():
    assert codes(run_of(5), run_of(500), 5) == []


def test_estimates_need_extra_headroom():
    assert codes(run_of(5), None, 900) == []
    assert codes(run_of(5), None, 900, estimated=True) == ["table_freeze"]


def test_queueing_behind_a_slow_query_is_its_own_problem():
    assert codes(run_of(5), run_of(4000), 5) == ["lock_queue"]
