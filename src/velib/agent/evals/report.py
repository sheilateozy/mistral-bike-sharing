"""Add up the whole-day rows into a summary, and write it as CSV, JSON and a short Markdown report."""

import csv
import dataclasses
import json
import pathlib
from collections.abc import Sequence
from typing import Any, Final

type Row = dict[str, Any]

PERIODS: Final = ("dev", "held_out", "after")
# The rungs of the whole-day replay; riders saved count from no move.
DAY_RUNGS: Final = ("no_move", "code", "agent", "averages")


@dataclasses.dataclass(frozen=True)
class Scored:
    """The whole-day replay's rows of one label, one list per results file.

    `days`: per station's whole Paris day and estimate. `day_hours`: per station and
    hour of each whole day, at the main estimate.
    """

    days: list[Row]
    day_hours: list[Row]


def write_files(out_dir: pathlib.Path, summary: dict[str, Any], scored: Scored) -> None:
    """Write the results tables and the report into `out_dir`, making it if needed."""
    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(out_dir / "whole_day.csv", scored.days)
    write_csv(out_dir / "day_hours.csv", scored.day_hours)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n")
    (out_dir / "report.md").write_text(markdown(summary))


def write_csv(path: pathlib.Path, rows: Sequence[Row]) -> None:
    """Write `rows` as CSV; the columns are every key in the order first seen."""
    columns = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def sign(value: float) -> int:
    """-1, 0 or 1; differences this close to 0 are 0."""
    return 0 if abs(value) < 1e-9 else (1 if value > 0 else -1)


def _whole_day(days: Sequence[Row], fill: str) -> dict[str, Any]:
    """Riders each rung turned away over one estimate's scored station-days, and the hours left out."""
    rows = [row for row in days if row["fill"] == fill]
    scored = [row for row in rows if row["scored"]]
    return {
        "station_days": len(scored),
        "unscored_hours": sum(int(row["unscored_hours"]) for row in rows),
        **{rung: round(sum(row[rung] for row in scored), 6) for rung in DAY_RUNGS},
    }


def summarise(label: str, scored: Scored, fills: Sequence[str]) -> dict[str, Any]:
    """The summary of one label, per period (development days, held-out week, later)."""
    summary: dict[str, Any] = {"label": label, "main_fill": fills[0]}
    for period in PERIODS:
        in_period = [row for row in scored.days if row["period"] == period]
        if not in_period:
            continue
        summary[period] = {
            "days": len({row["paris_date"] for row in in_period}),
            "fills": {fill: _whole_day(in_period, fill) for fill in fills},
        }
    return summary


def _number(value: float | None, digits: int = 1) -> str:
    """A number for a table, or a dash."""
    return "-" if value is None else f"{value:.{digits}f}"


def markdown(summary: dict[str, Any]) -> str:
    """A short plain report of the summary: each period's whole days, under every estimate."""
    main = summary["main_fill"]
    lines = [f"# Move-decision eval: {summary['label']}", ""]
    lines += [
        (
            "Each Paris day is replayed from 00:00 to 24:00 with each rung's moves of the "
            "day, carrying the count from hour to hour. Riders play in 15-minute slices, the "
            "spec's main version: in each slice, returns and pick-ups cancel before anyone is "
            "turned away, so every rung's riders turned away are a floor. The `hourly_` "
            "estimates net over the whole hour instead."
        ),
        "",
        f"Hidden riders (minutes a station sat empty or full) are estimated by `{main}` unless said.",
        "Riders saved count from no move.",
        "",
    ]
    for period in PERIODS:
        if period not in summary:
            continue
        part = summary[period]
        lines += [
            f"## {period}: {part['days']} days",
            "",
            (
                "Moves are only those advised at the clocks this label holds, so the day's "
                "other hours have no advice from any rung and count the same for all."
            ),
            "",
            (
                "| Estimate | Station-days | Hours left out | No move, turned away | Code saved "
                "| Agent saved | Averages saved |"
            ),
            "|---|---|---|---|---|---|---|",
        ]
        for name, day in part["fills"].items():
            lines.append(
                f"| {name} | {day['station_days']} | {day['unscored_hours']} "
                f"| {_number(day['no_move'])} | {_number(day['no_move'] - day['code'])} "
                f"| {_number(day['no_move'] - day['agent'])} "
                f"| {_number(day['no_move'] - day['averages'])} |"
            )
        lines.append("")
    return "\n".join(lines) + "\n"
