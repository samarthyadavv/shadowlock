from shadowlock.models import Freeze, Run
from shadowlock.steps import estimate_freeze


def run_of(rows: int, ms: float) -> Run:
    return Run(rows, "applied", ms, Freeze(ms), 1.0, {}, {}, [])


def test_projects_a_straight_line():
    assert estimate_freeze.run(run_of(100, 20), run_of(200, 30), 1000) == 110


def test_full_size_runs_are_not_projected():
    assert estimate_freeze.run(None, run_of(200, 30), 200) == 30


def test_noise_never_lowers_the_estimate():
    assert estimate_freeze.run(run_of(100, 40), run_of(200, 30), 1000) == 30
