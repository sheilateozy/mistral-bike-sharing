"""Command: score every saved decision of one replay label. `python -m velib.agent.evals --label L --out DIR`.

Or, with no agent at all, code's need list against the averages rung on whole Paris
days from the saved Timestral runs: `--code-days FIRST LAST` (dates, 2026-11-20).

Or the forecast metrics (accuracy against averages, honest chances) of the saved
Timestral runs on those days: `--forecast-days FIRST LAST`, which writes summary.json.

Or score every run set's saved runs and days and write the score rows the activity
page reads to `agent.evals`: `--write-scores` (move_saves and day_saves_so_far). With
`--live`, the live set alone: what the agent job's pod runs after each agent hour
(velib.agent.evals.job_then_scores).

Reads the database named by DATABASE_URL. Only `--write-scores` writes to it, and
only to `agent.evals`. The other results go to DIR: decisions.csv, averages.csv,
whole_day.csv, day_hours.csv, all_stations.csv, summary.json and report.md.
"""

import argparse
import asyncio
import datetime
import pathlib
import typing
from collections.abc import Sequence

import structlog

from velib import db
from velib.agent import tables
from velib.agent.evals import forecast_scores, sizing, write
from velib.agent.evals.score import score_code_days, score_label
from velib.agent.evals.sizing import Rule as Sizing
from velib.agent.job import needs
from velib.agent.job.run import RunSet
from velib.agent.job.settings import development_stations
from velib.config import DatabaseSettings
from velib.logs import configure_logging

log = structlog.get_logger()


async def _main(
    label: str | None,
    days: Sequence[datetime.date] | None,
    order: needs.Order | None,
    rule: Sizing,
    earlier_cap: int | None,
    drop_zero: bool,
    out_dir: pathlib.Path,
) -> None:
    """Score the label, or code on the days, on the database the settings name."""
    engine = db.make_engine(DatabaseSettings().database_url)
    try:
        sessions = db.make_session_factory(engine)
        if days is not None:
            summary = await score_code_days(
                sessions,
                first_day=days[0],
                last_day=days[1],
                out_dir=out_dir,
                stations=development_stations(),
                order=order,
                sizing=rule,
                earlier_cap=earlier_cap,
                drop_zero=drop_zero,
            )
        else:
            summary = await score_label(
                sessions, label=label or "", out_dir=out_dir, stations=development_stations()
            )
    finally:
        await engine.dispose()
    log.info(
        "move_eval_written",
        label=summary["label"],
        out_dir=str(out_dir),
        decisions={
            period: summary[period]["decisions"]
            for period in ("dev", "held_out", "after")
            if period in summary
        },
    )


async def _write_main(*, live_only: bool) -> None:
    """Score every run set (or the live one alone) and write its rows, on the database the settings name.

    Each set is scored whole, every hour so far, so a run that was missed is caught
    up by the next.
    """
    engine = db.make_engine(DatabaseSettings().database_url)
    try:
        sessions = db.make_session_factory(engine)
        run_sets = (
            [RunSet(tables.RunKind.LIVE, None)] if live_only else await write.run_sets(sessions)
        )
        for run_set in run_sets:
            rows = await write.write_scores(sessions, run_set, development_stations())
            log.info(
                "eval_scores_written",
                run_kind=run_set.run_kind,
                label=run_set.label,
                rows=len(rows),
            )
    finally:
        await engine.dispose()


async def _forecast_main(days: Sequence[datetime.date], out_dir: pathlib.Path) -> None:
    """Score the saved Timestral runs of the days, on the database the settings name."""
    engine = db.make_engine(DatabaseSettings().database_url)
    try:
        summary = await forecast_scores.score_forecast_days(
            db.make_session_factory(engine),
            first_day=days[0],
            last_day=days[1],
            stations=development_stations(),
            out_dir=out_dir,
        )
    finally:
        await engine.dispose()
    log.info("forecast_scores_written", out_dir=str(out_dir), clocks=summary["clocks"])


def main(argv: Sequence[str] | None = None) -> None:
    """Parse the arguments and score the label."""
    parser = argparse.ArgumentParser(description="Score the saved move decisions of one label.")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--label", help="the replay label, such as trace-read-a")
    which.add_argument(
        "--code-days",
        nargs=2,
        type=datetime.date.fromisoformat,
        metavar=("FIRST", "LAST"),
        help="Paris days to score code against averages on, with no agent",
    )
    which.add_argument(
        "--forecast-days",
        nargs=2,
        type=datetime.date.fromisoformat,
        metavar=("FIRST", "LAST"),
        help="Paris days whose saved Timestral runs get the two forecast metrics",
    )
    which.add_argument(
        "--write-scores",
        action="store_true",
        help="score every run set and write the score rows to agent.evals",
    )
    parser.add_argument(
        "--order",
        choices=typing.get_args(needs.Order.__value__),
        help="with --code-days: the need list's order (default: the job's setting)",
    )
    parser.add_argument(
        "--sizing",
        choices=sizing.RULES,
        default="code",
        help="with --code-days: how each move is sized (default: code's own, the weighted"
        " average; earlier_middle is the earlier design, kept for comparison)",
    )
    parser.add_argument(
        "--earlier-cap",
        type=int,
        metavar="N",
        help="with --code-days: the EARLIER list design, kept for comparison: the first N"
        " candidates, needs of 0 bikes included (default: the job's list, every need above 0)",
    )
    parser.add_argument(
        "--drop-zero",
        action="store_true",
        help="with --earlier-cap: drop needs of 0 bikes before the first N are taken",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="with --write-scores: the live set alone, not the replay labels",
    )
    parser.add_argument("--out", type=pathlib.Path, help="folder for the results")
    arguments = parser.parse_args(argv)
    if (arguments.out is None) != arguments.write_scores:
        parser.error("--out is needed, except with --write-scores, which writes no file")
    if arguments.live and not arguments.write_scores:
        parser.error("--live goes with --write-scores only")
    if not arguments.code_days and (
        arguments.order
        or arguments.sizing != "code"
        or arguments.earlier_cap is not None
        or arguments.drop_zero
    ):
        parser.error("--order, --sizing, --earlier-cap and --drop-zero go with --code-days only")
    if arguments.drop_zero and arguments.earlier_cap is None:
        parser.error("--drop-zero goes with --earlier-cap: the job's list already drops needs of 0")
    configure_logging("INFO")
    if arguments.write_scores:
        asyncio.run(_write_main(live_only=arguments.live))
        return
    if arguments.forecast_days:
        asyncio.run(_forecast_main(arguments.forecast_days, arguments.out))
        return
    asyncio.run(
        _main(
            arguments.label,
            arguments.code_days,
            arguments.order,
            arguments.sizing,
            arguments.earlier_cap,
            arguments.drop_zero,
            arguments.out,
        )
    )


if __name__ == "__main__":
    main()
