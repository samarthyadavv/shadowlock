"""Record two real rehearsals and draw them for the README.

python docs/draw_freeze.py           # rehearse, save docs/freeze.json, draw
python docs/draw_freeze.py --redraw  # draw again from the saved recording
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from shadowlock.cli import DEFAULT_SERVER
from shadowlock.models import Project
from shadowlock.steps import build_shadow, parse_migration, rehearse_once

DOCS = Path(__file__).parent
SERVER = os.environ.get("SHADOWLOCK_SERVER", DEFAULT_SERVER)
TABLE = "public.organizations"
ADD_COLUMN = "ALTER TABLE organizations ADD COLUMN log_retention_days integer"
PANELS = [
    ("As the agent wrote it", ADD_COLUMN, ADD_COLUMN),
    (
        "The safer version",
        f"SET lock_timeout = '500ms'; {ADD_COLUMN}",
        "SET lock_timeout = '500ms', then the same ADD COLUMN",
    ),
]

BIN_S = 0.1
FROM_S, TO_S = -0.8, 5.0
TOP_QPS = 250
WIDTH, HEIGHT = 860, 470
LEFT, RIGHT, PLOT_H = 56, 24, 120
PANEL_TOPS = (106, 298)
FONT = "system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
THEMES = {
    "light": {
        "surface": "#ffffff",
        "ink": "#191919",
        "muted": "#666666",
        "grid": "#e6e6e6",
        "line": "#257de0",
    },
    "dark": {
        "surface": "#191919",
        "ink": "#efefef",
        "muted": "#9c9c9c",
        "grid": "#333333",
        "line": "#338ced",
    },
}


def record() -> list[dict]:
    project = Project.load(DOCS.parent / "examples" / "shop")
    shadow = build_shadow.run(SERVER, project, project.policy.max_rows)
    recording = []
    for title, sql, caption in PANELS:
        run = rehearse_once.run(
            SERVER, shadow, parse_migration.run(sql), [TABLE], project.policy, busy=True, cooldown_s=TO_S
        )
        recording.append(
            {
                "title": title,
                "caption": caption,
                "outcome": run.outcome,
                "freeze_ms": run.freeze.ms,
                "answered_at": sorted(round(done, 3) for _, _, done in run.queries if FROM_S <= done <= TO_S),
            }
        )
    (DOCS / "freeze.json").write_text(json.dumps(recording) + "\n")
    return recording


def x_of(second: float) -> float:
    return LEFT + (second - FROM_S) / (TO_S - FROM_S) * (WIDTH - LEFT - RIGHT)


def queries_per_second(answered_at: list[float]) -> list[tuple[float, float]]:
    bins = round((max(answered_at) - FROM_S) / BIN_S)  # the recording can end before the axis does
    counts = [0] * bins
    for moment in answered_at:
        index = int((moment - FROM_S) / BIN_S)
        if index < bins:
            counts[index] += 1
    return [(FROM_S + (i + 0.5) * BIN_S, count / BIN_S) for i, count in enumerate(counts)]


def draw_panel(panel: dict, top: int, theme: dict) -> str:
    base = top + PLOT_H

    def y_of(value: float) -> float:
        return base - min(value, TOP_QPS) / TOP_QPS * PLOT_H

    points = [(x_of(second), y_of(value)) for second, value in queries_per_second(panel["answered_at"])]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    freeze_s = panel["freeze_ms"] / 1000
    middle = x_of(freeze_s / 2)
    parts = [
        f'<text x="{LEFT}" y="{top - 30}" class="title">{panel["title"]}</text>',
        f'<text x="{LEFT}" y="{top - 12}" class="note">{panel["caption"]}</text>',
    ]
    for value in (0, 100, 200):
        y = y_of(value)
        parts.append(f'<line x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{y}" y2="{y}" stroke="{theme["grid"]}"/>')
        parts.append(f'<text x="{LEFT - 8}" y="{y + 4}" class="tick" text-anchor="end">{value}</text>')
    parts += [
        f'<polygon points="{points[0][0]:.1f},{base} {line} {points[-1][0]:.1f},{base}" '
        f'fill="{theme["line"]}" fill-opacity="0.1"/>',
        f'<polyline points="{line}" fill="none" stroke="{theme["line"]}" stroke-width="2" '
        'stroke-linejoin="round" stroke-linecap="round"/>',
        f'<line x1="{x_of(0)}" x2="{x_of(0)}" y1="{top - 4}" y2="{base}" stroke="{theme["muted"]}" '
        'stroke-width="1.5" stroke-dasharray="6 4"/>',
    ]
    if freeze_s > 2:
        parts.append(
            f'<text x="{middle}" y="{top + 58}" class="big" text-anchor="middle">No answers for {freeze_s:.1f} s</text>'
        )
    else:
        parts.append(
            f'<text x="{x_of(freeze_s) + 14}" y="{top + 70}" class="big">Gives up after {freeze_s:.1f} s, app recovers. Retry later.</text>'
        )
    return "\n".join(parts)


def draw(recording: list[dict], theme: dict) -> str:
    axis_y = PANEL_TOPS[1] + PLOT_H
    ticks = "\n".join(
        f'<text x="{x_of(s)}" y="{axis_y + 20}" class="tick" text-anchor="middle">{s} s</text>'
        for s in range(6)
    )
    panels = "\n".join(draw_panel(p, top, theme) for p, top in zip(recording, PANEL_TOPS, strict=True))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" width="{WIDTH}" height="{HEIGHT}" role="img" aria-labelledby="t d">
<title id="t">App queries answered per second while one migration runs</title>
<desc id="d">Two recorded rehearsals with a 4 second slow query already reading the table. As written, the app gets no answers for {recording[0]["freeze_ms"] / 1000:.1f} seconds. With a lock timeout, it recovers after {recording[1]["freeze_ms"] / 1000:.1f} seconds.</desc>
<style>
text {{ font-family: {FONT}; fill: {theme["ink"]}; }}
.head {{ font-size: 17px; font-weight: 600; }}
.title {{ font-size: 14px; font-weight: 600; }}
.big {{ font-size: 14px; font-weight: 600; }}
.note, .tick {{ font-size: 12px; fill: {theme["muted"]}; }}
</style>
<rect width="100%" height="100%" rx="8" fill="{theme["surface"]}"/>
<text x="{LEFT}" y="34" class="head">App queries answered per second, while a slow query is already reading the table</text>
{panels}
{ticks}
<text x="{LEFT}" y="{axis_y + 40}" class="note">Seconds since the migration started. Recorded by docs/draw_freeze.py with test traffic of 200 queries a second.</text>
</svg>
"""


def main() -> None:
    saved = DOCS / "freeze.json"
    recording = json.loads(saved.read_text()) if "--redraw" in sys.argv else record()
    for name, theme in THEMES.items():
        (DOCS / f"freeze-{name}.svg").write_text(draw(recording, theme))
    for panel in recording:
        print(f"{panel['title']}: {panel['outcome']}, longest wait {panel['freeze_ms']:.0f} ms")


if __name__ == "__main__":
    main()
