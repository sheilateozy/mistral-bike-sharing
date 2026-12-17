"""Replay one run set's days, and write their running totals to `agent.evals`.

Writes `day_saves_so_far`: one row per Paris day and hour of the set's days; then
`day_saves`, one row per day whose last hour is built, and `period_saves`, one row for
those days together. The agent is scored on the hours the set ran, counted in both
rows' details. And `forecast_accuracy`, one row for the forecasts of
the set's clocks (live: every forecast made live on its days), then one row for each
of its Paris days alone. No decision gets a score of its own.

The page reads `day_saves_so_far`, `day_saves` and the whole-set `forecast_accuracy`
row. Nothing reads `period_saves` or the per-day `forecast_accuracy` rows.

Every write scores the set again from the decisions that exist now and replaces its
rows, so a score always matches the decision shown next to it. An hour is written
at its first build and written again by each later write: the collector rebuilds
the newest hour until a later one is built, picking up a raw file that landed late
(`score_days.score_run_set`). Once a later hour is built, more station data never changes
a written row.
On the cluster the live write runs in the agent job's pod after each try of the
agent hour (velib.evals.saving.job_then_scores). A try that fails still writes; the
Job's retry then runs the same clock again, replacing its decisions, and its own
write changes those rows once more. Apart from that retry and the rebuild, a
written row of the live set stays as it is, on one assumption: once the Job and its
retries have ended, a live hour is never run again as live, so no clock's decisions
are replaced after its last write.

A replay set can be run again on purpose; its rows then follow the new decisions.

A past set (`velib.shared.run_sets`), a replay of the live week's hours before the live
job started, is always written with the live hours of its days joined in, whichever
command writes it, so its day rows are the whole day's joint score: the activity page
reads them in place of the live set's that day. No other set is ever joined.
"""

import dataclasses
from collections.abc import Sequence

import sqlalchemy

from velib.agent import tables
from velib.agent.job.choose_stations.riders_turned_away import STEPS
from velib.agent.job.run_hour import RunSet
from velib.evals.forecast import accuracy as forecast_scores
from velib.evals.riders_saved import score_days
from velib.evals.riders_saved.score_days import SessionFactory
from velib.evals.saving import save_scores, score_rows
from velib.evals.saving.score_rows import EvalRow
from velib.shared.database_tables import StationHour
from velib.shared.run_sets import is_past


async def write_scores(
    session_factory: SessionFactory,
    run_set: RunSet,
    stations: Sequence[int],
) -> list[EvalRow]:
    """Score `run_set` on `stations`, write the rows, and give them.

    The running totals of each day so far; then, for each day whose last hour is built,
    its whole-day row, and one row for the set's finished days together.

    A past set's days are scored with the live set's hours on those days joined in, as
    one replay (`score_days.score_run_set`), and the rows are written under the past set; on
    a day with no live hour that is the past set alone. The forecast accuracy stays the
    set's own clocks'.
    """
    scores = await score_days.score_run_set(
        session_factory,
        run_kind=run_set.run_kind,
        label=run_set.label,
        stations=stations,
        # The live set's label is NULL, so it is never joined into itself.
        with_live=is_past(run_set.label),
    )
    rows = score_rows.day_saves_so_far(scores.hours, run_set)
    days = score_rows.day_saves(scores.days, run_set, scores.hours_run)
    rows += days
    if days:
        finished = {row.paris_day.isoformat() for row in days if row.paris_day}
        rows.append(
            score_rows.period_saves(
                scores.days,
                run_set,
                hours=sum(scores.hours_run.get(day, 0) for day in finished),
            )
        )
    rows += await _forecast_accuracy(session_factory, run_set, stations)
    await save_scores.save_rows(session_factory, rows)
    return rows


async def _forecast_accuracy(
    session_factory: SessionFactory, run_set: RunSet, stations: Sequence[int]
) -> list[EvalRow]:
    """The set's forecast accuracy: one row for the set, then one for each Paris day of it.

    The page reads only the set's row; nothing reads the day rows. No row while no
    forecast can be scored.

    Live: the forecasts made live on the days the live set ran. A replay set: the
    forecasts at the clocks it ran, as its agent read them. Only a clock whose 3
    hours are built is scored. Each row names the first and last Paris day it covers.
    """
    async with session_factory() as session:
        clocks = list(
            await session.scalars(
                sqlalchemy.select(tables.AgentHour.clock)
                .where(
                    tables.AgentHour.run_kind == run_set.run_kind,
                    tables.AgentHour.label.is_not_distinct_from(run_set.label),
                    tables.AgentHour.status == tables.HourStatus.OK,
                )
                .distinct()
            )
        )
        built = await session.scalar(sqlalchemy.select(sqlalchemy.func.max(StationHour.ts)))
    if built is None or not clocks:
        return []
    if run_set.run_kind == tables.RunKind.LIVE:
        days = {clock.astimezone(score_days.PARIS).date() for clock in clocks}
        found = await forecast_scores.live_accuracy(
            session_factory, stations, days=days, built=built
        )
    else:
        ready = sorted(clock for clock in clocks if clock + STEPS * score_days.HOUR <= built)
        days = {clock.astimezone(score_days.PARIS).date() for clock in ready}
        found = await forecast_scores.accuracy_at(session_factory, ready, stations, live_only=False)
    if found is None:
        return []
    return [
        score_rows.forecast_accuracy(found.whole, run_set, min(days), max(days)),
        *(
            dataclasses.replace(
                score_rows.forecast_accuracy(accuracy, run_set, day, day), paris_day=day
            )
            for day, accuracy in found.days.items()
        ),
    ]


async def run_sets(session_factory: SessionFactory) -> list[RunSet]:
    """Every run set with a finished hour: live, and each replay label."""
    async with session_factory() as session:
        found = await session.execute(
            sqlalchemy.select(tables.AgentHour.run_kind, tables.AgentHour.label)
            .where(tables.AgentHour.status == tables.HourStatus.OK)
            .distinct()
            .order_by(tables.AgentHour.run_kind, tables.AgentHour.label)
        )
        return [RunSet(tables.RunKind(run_kind), label) for run_kind, label in found]
