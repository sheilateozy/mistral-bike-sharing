"""Command: replay the days of one replay label with its saved decisions. `python -m velib.agent.evals --label L --out DIR`.

Or, with no agent at all, code's own need list on whole Paris days from the saved
Timestral runs: `--code-days FIRST LAST` (dates, 2026-11-20).

Or the forecast accuracy (against averages) of the saved Timestral runs on those days:
`--forecast-days FIRST LAST`, which writes summary.json; with `--write` instead of
`--out`, one forecast_accuracy row to `agent.evals`, labelled "forecast-days FIRST to
LAST": the development days' figure, which the page shows for every replay set.

Or score every run set's saved runs and days and write the score rows the activity
page reads to `agent.evals`: `--write-scores` (day_saves_so_far, day_saves and
period_saves for every run set, replay labels included; forecast_accuracy for live). With
`--live`, the live set alone: what the agent job's pod runs after each agent hour
(velib.agent.evals.job_then_scores). The live write then judges, grounded and sound,
every live run of the last 24 hours that has no row yet, in the time left of its
`job_then_scores.WRITER_SECONDS`: the score rows always come first, then each live
report checked against the real rows after it (report_held_up). `--seconds N` gives
the write another budget and `--all-runs` judges every live run still without a
row: the last write after the live week (deploy/agent-job/final-scores.yaml).

Or judge a replay label's runs, grounded and sound, and write their rows: `--judge
--label L`. Runs already judged are skipped; `--redo` judges them all again. This calls
Claude on the Anthropic key (ANTHROPIC_API_KEY).

Or grade the right report's 4 cases: `--report-cases` grades every saved run of each
case's labels (report_cases.toml), writes one report_case row each, and logs how many
cases passed on the current instructions.

Reads the database named by DATABASE_URL. Only `--write-scores`, `--judge`,
`--report-cases` and `--write` write to it, and only to `agent.evals`. The other results go to DIR: whole_day.csv, day_hours.csv,
summary.json and report.md.
"""

import argparse
import asyncio
import datetime
import pathlib
from collections.abc import Sequence

import structlog

from velib import db
from velib.agent import tables
from velib.agent.evals import (
    eval_rows,
    forecast_scores,
    held_up,
    judges,
    report_cases,
    store,
    write,
)
from velib.agent.evals.claude import make_asker
from velib.agent.evals.job_then_scores import WRITER_SECONDS
from velib.agent.evals.score import score_code_days, score_label
from velib.agent.job.run import RunSet
from velib.agent.job.settings import development_stations
from velib.agent.review.station.prompt import PROMPT_VERSION
from velib.config import DatabaseSettings
from velib.logs import configure_logging

log = structlog.get_logger()


# Time kept back at the end of the live write, so the judges stop before it is stopped.
JUDGE_MARGIN_SECONDS = 15


def _now() -> datetime.datetime:
    """The wall clock, in UTC."""
    return datetime.datetime.now(datetime.UTC)


async def _main(
    label: str | None,
    days: Sequence[datetime.date] | None,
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
        days={
            period: summary[period]["days"]
            for period in ("dev", "held_out", "after")
            if period in summary
        },
    )


async def _write_main(
    *, live_only: bool, seconds: float = WRITER_SECONDS, all_runs: bool = False
) -> None:
    """Score every run set (or the live one alone) and write its rows, on the database the settings name.

    Each set is scored whole, every hour so far, so a run that was missed is caught
    up by the next. Live, the judges then catch up the last 24 hours' runs (every
    live run with `all_runs`) in what is left of `seconds`.
    """
    started = asyncio.get_running_loop().time()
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
        if live_only:
            await held_up.write_held_up_rows(sessions)
            spent = asyncio.get_running_loop().time() - started
            await judges.judge_set(
                sessions,
                make_asker(),
                run_kind=tables.RunKind.LIVE,
                label=None,
                since=None if all_runs else _now() - judges.CATCH_UP,
                seconds=max(seconds - JUDGE_MARGIN_SECONDS - spent, 0.0),
            )
    finally:
        await engine.dispose()


async def _judge_main(label: str, *, redo: bool) -> None:
    """Judge the replay label's runs that lack a row (all of them with `redo`), and write the rows."""
    engine = db.make_engine(DatabaseSettings().database_url)
    try:
        await judges.judge_set(
            db.make_session_factory(engine),
            make_asker(),
            run_kind=tables.RunKind.REPLAY,
            label=label,
            redo=redo,
        )
    finally:
        await engine.dispose()


async def _cases_main() -> None:
    """Grade every report case's runs, write their rows, and log the count on the current prompt."""
    engine = db.make_engine(DatabaseSettings().database_url)
    try:
        sessions = db.make_session_factory(engine)
        cases = report_cases.load_cases()
        rows = await report_cases.write_case_rows(sessions, cases)
        count = await report_cases.case_count(sessions, cases, PROMPT_VERSION)
    finally:
        await engine.dispose()
    log.info(
        "report_cases_counted",
        rows=rows,
        prompt_version=PROMPT_VERSION,
        passed=count["passed"],
        of=count["of"],
        cases=count["cases"],
    )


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


async def _forecast_row_main(days: Sequence[datetime.date]) -> None:
    """Write the forecast accuracy row of the Paris days, on the database the settings name."""
    first, last = days
    run_set = RunSet(tables.RunKind.REPLAY, f"forecast-days {first} to {last}")
    engine = db.make_engine(DatabaseSettings().database_url)
    try:
        sessions = db.make_session_factory(engine)
        clocks, accuracy = await forecast_scores.accuracy_at(
            sessions,
            forecast_scores.day_clocks(first, last),
            development_stations(),
            live_only=False,
        )
        await store.save_rows(
            sessions, [eval_rows.forecast_accuracy(accuracy, run_set, first, last)]
        )
    finally:
        await engine.dispose()
    log.info("forecast_accuracy_written", label=run_set.label, clocks=clocks)


def _check(parser: argparse.ArgumentParser, arguments: argparse.Namespace) -> None:
    """Stop with a usage error when the arguments don't go together."""
    if arguments.judge and arguments.label is None:
        parser.error("--judge goes with --label only")
    if arguments.redo and not arguments.judge:
        parser.error("--redo goes with --judge only")
    if arguments.write and arguments.forecast_days is None:
        parser.error("--write goes with --forecast-days only")
    writes_no_file = (
        arguments.write_scores or arguments.judge or arguments.report_cases or arguments.write
    )
    if (arguments.out is None) != writes_no_file:
        parser.error(
            "--out is needed, except with --write-scores, --judge, --report-cases or --write, "
            "which write no file"
        )
    if arguments.live and not arguments.write_scores:
        parser.error("--live goes with --write-scores only")
    if (arguments.seconds is not None or arguments.all_runs) and not arguments.live:
        parser.error("--seconds and --all-runs go with --write-scores --live only")
    if arguments.seconds is not None and arguments.seconds <= JUDGE_MARGIN_SECONDS:
        parser.error(f"--seconds must be more than {JUDGE_MARGIN_SECONDS}")


def main(argv: Sequence[str] | None = None) -> None:
    """Parse the arguments and score the label."""
    parser = argparse.ArgumentParser(
        description="Replay the days of one label's saved moves.", allow_abbrev=False
    )
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--label", help="the replay label, such as trace-read-a")
    which.add_argument(
        "--code-days",
        nargs=2,
        type=datetime.date.fromisoformat,
        metavar=("FIRST", "LAST"),
        help="Paris days to replay code's own need list on, with no agent",
    )
    which.add_argument(
        "--forecast-days",
        nargs=2,
        type=datetime.date.fromisoformat,
        metavar=("FIRST", "LAST"),
        help="Paris days whose saved Timestral runs get the forecast accuracy score",
    )
    which.add_argument(
        "--report-cases",
        action="store_true",
        help="grade the right report's 4 cases and write their rows to agent.evals",
    )
    which.add_argument(
        "--write-scores",
        action="store_true",
        help="score every run set and write the score rows to agent.evals",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="with --write-scores: the live set alone, not the replay labels",
    )
    parser.add_argument(
        "--seconds",
        type=float,
        help=(
            f"with --live: the write's whole budget, the judges included "
            f"(default {WRITER_SECONDS}, the hourly pod's)"
        ),
    )
    parser.add_argument(
        "--all-runs",
        action="store_true",
        help="with --live: judge every live run still without a row, not only the last 24 hours",
    )
    parser.add_argument(
        "--judge",
        action="store_true",
        help="with --label: judge the label's runs, grounded and sound, instead of replaying",
    )
    parser.add_argument(
        "--redo", action="store_true", help="with --judge: judge runs already judged again"
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="with --forecast-days: write the accuracy row to agent.evals instead of a file",
    )
    parser.add_argument("--out", type=pathlib.Path, help="folder for the results")
    arguments = parser.parse_args(argv)
    _check(parser, arguments)
    configure_logging("INFO")
    if arguments.write_scores:
        asyncio.run(
            _write_main(
                live_only=arguments.live,
                seconds=arguments.seconds or WRITER_SECONDS,
                all_runs=arguments.all_runs,
            )
        )
        return
    if arguments.judge:
        asyncio.run(_judge_main(arguments.label, redo=arguments.redo))
        return
    if arguments.report_cases:
        asyncio.run(_cases_main())
        return
    if arguments.forecast_days and arguments.write:
        asyncio.run(_forecast_row_main(arguments.forecast_days))
        return
    if arguments.forecast_days:
        asyncio.run(_forecast_main(arguments.forecast_days, arguments.out))
        return
    asyncio.run(_main(arguments.label, arguments.code_days, arguments.out))


if __name__ == "__main__":
    main()
