"""Project the freeze from the rehearsed size to the production size.

Two rehearsals at different sizes give a straight line. That suits table scans and rewrites,
which cost about the same per row. See bench/ for how far off it has been.
"""

from __future__ import annotations

from shadowlock.models import Run


def run(small: Run | None, large: Run, production_rows: int) -> float:
    if small is None or large.rows >= production_rows:
        return large.freeze.ms
    ms_per_row = max(0.0, (large.freeze.ms - small.freeze.ms) / (large.rows - small.rows))
    return round(large.freeze.ms + ms_per_row * (production_rows - large.rows), 1)
