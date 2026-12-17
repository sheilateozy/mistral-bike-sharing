"""Check the hidden-rider estimate against hours in which every rider was seen.

The replay adds riders for the minutes a station sat empty or full: the usual rate
per hour, over 60, times those minutes. Whether that estimate is right can't be
checked on the minutes it fills, because nobody saw those riders. So the check
uses hours where the station was never empty or full, all four flow rows exist and
it was open: every rider was seen. Each such hour is treated as if it had been
hidden in full, estimated the same way (the usual rate times 60 minutes), and
compared with the riders really counted.

Hourly rows don't say which minutes riders came in, so a whole hour is hidden, not
some minutes of it. If riders arrive evenly within an hour, hiding a share f of it
has f times this bias. Usual rates are read as of the start of the tested hour's
Paris day, so a day never helps estimate itself.

What this can't see: demand in minutes a station is really stuck may differ from
demand in ordinary minutes (a full station near a busy office at 09:00 may be full
because more riders than usual are arriving).

Development days only: a range that touches the held-out week is refused.
"""

import argparse
import asyncio
import datetime
import pathlib
import statistics
from collections.abc import Sequence
from typing import Any, Final

import sqlalchemy.ext.asyncio

from velib.agent.job.gather_facts import history
from velib.agent.job.setup.settings import development_stations
from velib.evals.riders_saved import report, score_days
from velib.shared import database
from velib.shared.config import DatabaseSettings
from velib.shared.logs import configure_logging

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]
type Row = dict[str, Any]

# The estimates checked: the main one and the averages forecast's. Scaled versions
# (x0.5, x1.5) are the main one's bias times the scale, so they aren't run.
CHECKED: Final = tuple(
    fill for fill in score_days.FILLS if fill.source and fill.scale == 1.0 and fill.step == "15min"
)
SIDES: Final = ("pickups", "returns")
# Paris clock hours counted as day: those starting 06:00 to 19:00.
DAY_HOURS: Final = range(6, 20)


async def check_estimator(
    session_factory: SessionFactory,
    *,
    stations: Sequence[int],
    first_day: datetime.date,
    last_day: datetime.date,
    out_dir: pathlib.Path,
) -> list[Row]:
    """Estimate each fully seen hour of the Paris days `first_day` to `last_day` as if hidden.

    Returns one row per hour, estimate and side, and writes them with a summary
    (`estimator.csv`, `estimator_summary.csv`, `estimator.md`) into `out_dir`.
    Raises ValueError if the days reach the held-out week or later.
    """
    if last_day >= score_days.HELD_OUT[0]:
        raise ValueError(f"{last_day} is held out or later: development days only")
    days = [
        first_day + datetime.timedelta(days=offset)
        for offset in range((last_day - first_day).days + 1)
    ]
    rows: list[Row] = []
    async with session_factory() as session:
        for day in days:
            ends = score_days.day_hour_ends(day)
            start = ends[0] - score_days.HOUR
            usuals = score_days.Usuals(
                served=await history.served_rates(session, stations, start),
                seen=await history.usual_hours(session, stations, start),
            )
            hours = await history.real_hours(session, stations, ends)
            calendar = await history.calendar_hours(session, ends)
            for (station_id, end), hour in sorted(hours.items()):
                if not _fully_seen(hour):
                    continue
                when = calendar[end]
                for fill in CHECKED:
                    estimate = usuals.rate(fill, (station_id, when.paris_hour, when.working_day))
                    for side, real, guess in zip(
                        SIDES, (hour.pickups, hour.returns), estimate, strict=True
                    ):
                        if guess is None:
                            continue
                        rows.append(
                            {
                                "station_id": station_id,
                                "hour_end": end.isoformat(),
                                "paris_date": day.isoformat(),
                                "paris_hour": when.paris_hour,
                                "day_or_night": "day" if when.paris_hour in DAY_HOURS else "night",
                                "fill": fill.name,
                                "side": side,
                                "real": real,
                                "estimate": guess,
                            }
                        )
    summary = summarise(rows)
    await asyncio.to_thread(_write, out_dir, rows, summary, first_day, last_day)
    return rows


def _fully_seen(hour: Any) -> bool:
    """Whether every rider of the hour was seen: never empty or full, all flows, open, alive."""
    return (
        hour.readings_empty == 0
        and hour.readings_full == 0
        and hour.flow_marks == history.FLOW_MARKS_IN_AN_HOUR
        and hour.marks_out_of_service == 0
        and not hour.is_dead
        and hour.pickups is not None
        and hour.returns is not None
    )


def summarise(rows: Sequence[Row]) -> list[Row]:
    """Bias and spread of estimate minus real, per estimate, side and group of hours.

    Groups: all hours, day, night, and each station. Bias is the mean error in riders
    per hour; relative bias is total estimate over total real, minus 1.
    """
    found = []
    for fill in CHECKED:
        for side in SIDES:
            chosen = [row for row in rows if row["fill"] == fill.name and row["side"] == side]
            groups: dict[str, list[Row]] = {"all": chosen}
            for when in ("day", "night"):
                groups[when] = [row for row in chosen if row["day_or_night"] == when]
            for station_id in sorted({row["station_id"] for row in chosen}):
                groups[f"station {station_id}"] = [
                    row for row in chosen if row["station_id"] == station_id
                ]
            for group, members in groups.items():
                if not members:
                    continue
                errors = [row["estimate"] - row["real"] for row in members]
                real = sum(row["real"] for row in members)
                found.append(
                    {
                        "fill": fill.name,
                        "side": side,
                        "group": group,
                        "hours": len(members),
                        "real_mean": round(real / len(members), 4),
                        "estimate_mean": round(
                            sum(row["estimate"] for row in members) / len(members), 4
                        ),
                        "bias": round(statistics.fmean(errors), 4),
                        "relative_bias": round(sum(errors) / real, 4) if real else None,
                        "error_sd": round(statistics.stdev(errors), 4) if len(errors) > 1 else None,
                        "mean_abs_error": round(statistics.fmean(abs(e) for e in errors), 4),
                    }
                )
    return found


def _write(
    out_dir: pathlib.Path,
    rows: Sequence[Row],
    summary: Sequence[Row],
    first_day: datetime.date,
    last_day: datetime.date,
) -> None:
    """Write the rows, the summary and a short report."""
    out_dir.mkdir(parents=True, exist_ok=True)
    report.write_csv(out_dir / "estimator.csv", rows)
    report.write_csv(out_dir / "estimator_summary.csv", summary)
    lines = [
        "# Hidden-rider estimator check",
        "",
        f"Paris days {first_day} to {last_day}. Each hour in which every rider was seen is",
        "estimated as if it had been hidden in full (usual rate x 60 minutes, rates as of the",
        "start of its day) and compared with the riders counted. Error = estimate - real,",
        "in riders per hour. Relative bias = total estimate / total real - 1.",
        "",
        (
            "| Estimate | Side | Group | Hours | Real mean | Estimate mean | Bias | Relative bias "
            "| Error SD | Mean abs error |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in summary:
        relative = "-" if row["relative_bias"] is None else f"{100 * row['relative_bias']:+.0f}%"
        spread = "-" if row["error_sd"] is None else f"{row['error_sd']:.2f}"
        lines.append(
            f"| {row['fill']} | {row['side']} | {row['group']} | {row['hours']} "
            f"| {row['real_mean']:.2f} | {row['estimate_mean']:.2f} | {row['bias']:+.2f} "
            f"| {relative} | {spread} | {row['mean_abs_error']:.2f} |"
        )
    (out_dir / "estimator.md").write_text("\n".join(lines) + "\n")


async def _main(first_day: datetime.date, last_day: datetime.date, out_dir: pathlib.Path) -> None:
    """Run the check on the database the settings name, for the job's stations."""
    engine = database.make_engine(DatabaseSettings().database_url)
    try:
        await check_estimator(
            database.make_session_factory(engine),
            stations=development_stations(),
            first_day=first_day,
            last_day=last_day,
            out_dir=out_dir,
        )
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> None:
    """`python -m velib.evals.riders_saved.hidden_riders --first 2026-11-20 --last 2026-12-11 --out DIR`."""
    parser = argparse.ArgumentParser(description="Check the hidden-rider estimate.")
    parser.add_argument("--first", required=True, type=datetime.date.fromisoformat)
    parser.add_argument("--last", required=True, type=datetime.date.fromisoformat)
    parser.add_argument("--out", required=True, type=pathlib.Path)
    arguments = parser.parse_args(argv)
    configure_logging("INFO")
    asyncio.run(_main(arguments.first, arguments.last, arguments.out))


if __name__ == "__main__":
    main()
