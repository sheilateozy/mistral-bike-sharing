"""Loading the back-fill's files into the agent's tables: replay rows, steps 1 to 6, and idempotent."""

import datetime
import pathlib

import sqlalchemy

from tests.test_hourly_views import SessionFactory
from tests.test_timestral_forecaster import FakeModel
from tests.test_timestral_inputs import BASTILLE, HISTORY, ODEON, seed
from velib.agent import tables
from velib.agent.timestral import backfill, load_backfill

LABEL = "hourly-backfill-test"
CLOCKS = HISTORY[-3:]


async def no_pause() -> None:
    """Skip the pause between clocks."""


async def make_files(
    session_factory: SessionFactory, folder: pathlib.Path, jobs: list[backfill.Job]
) -> None:
    """The files and manifest the back-fill would write for `jobs`."""
    backfill.write_manifest(
        folder,
        {**backfill.settings([ODEON, BASTILLE]), "first_started_at": "then", "repo_commit": "abc"},
    )
    await backfill.run_jobs(session_factory, FakeModel(), jobs, folder)


async def counts(session_factory: SessionFactory) -> tuple[int, int]:
    """How many run rows and forecast rows the tables hold."""
    async with session_factory() as session:
        runs = await session.scalar(
            sqlalchemy.select(sqlalchemy.func.count()).select_from(tables.ForecastRun)
        )
        rows = await session.scalar(
            sqlalchemy.select(sqlalchemy.func.count()).select_from(tables.Forecast)
        )
    return runs or 0, rows or 0


async def test_each_clock_becomes_one_replay_run_with_steps_1_to_6(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await seed(session_factory)
    await make_files(
        session_factory, tmp_path, [backfill.Job("all", (ODEON, BASTILLE), c) for c in CLOCKS]
    )

    result = await load_backfill.load(session_factory, tmp_path, LABEL, pause=no_pause)

    per_clock = 2 * 3 * 6 * 5
    assert result == {"loaded": 3, "already_there": 0, "not_whole_yet": 0, "rows": 3 * per_clock}
    assert load_backfill.expected_rows(3, 2) == 3 * per_clock
    async with session_factory() as session:
        runs = (await session.scalars(sqlalchemy.select(tables.ForecastRun))).all()
        steps = await session.execute(
            sqlalchemy.select(
                sqlalchemy.func.min(tables.Forecast.hours_ahead),
                sqlalchemy.func.max(tables.Forecast.hours_ahead),
                sqlalchemy.func.count(sqlalchemy.distinct(tables.Forecast.run_kind)),
            )
        )
        first = await session.scalar(
            sqlalchemy.select(tables.Forecast).where(
                tables.Forecast.as_of == CLOCKS[0],
                tables.Forecast.station_id == BASTILLE,
                tables.Forecast.target == "returns",
                tables.Forecast.hours_ahead == 6,
                tables.Forecast.level == tables.MIDDLE,
            )
        )
    assert sorted(run.as_of for run in runs) == list(CLOCKS)
    assert {(run.run_kind, run.label, run.status) for run in runs} == {
        (tables.RunKind.REPLAY, LABEL, tables.ForecastRunStatus.OK)
    }
    assert all(run.settings["hours_ahead_loaded"] == 6 for run in runs)
    assert tuple(steps.one()) == (1, 6, 1)
    assert first is not None
    assert first.run_kind == tables.RunKind.REPLAY
    assert first.target_ts == CLOCKS[0] + datetime.timedelta(hours=6)
    # FakeModel's value for series 1, variate 1 (returns), step index 5, level 0.5.
    assert first.value == 1000 + 100 + 5 + 0.5


async def test_loading_again_writes_nothing_and_a_new_clock_is_added_alone(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await seed(session_factory)
    await make_files(
        session_factory, tmp_path, [backfill.Job("all", (ODEON, BASTILLE), c) for c in CLOCKS[:2]]
    )
    await load_backfill.load(session_factory, tmp_path, LABEL, pause=no_pause)
    before = await counts(session_factory)

    again = await load_backfill.load(session_factory, tmp_path, LABEL, pause=no_pause)

    assert again == {"loaded": 0, "already_there": 2, "not_whole_yet": 0, "rows": 0}
    assert await counts(session_factory) == before
    await backfill.run_jobs(
        session_factory, FakeModel(), [backfill.Job("all", (ODEON, BASTILLE), CLOCKS[2])], tmp_path
    )
    more = await load_backfill.load(session_factory, tmp_path, LABEL, pause=no_pause)
    assert more["loaded"] == 1
    assert more["already_there"] == 2
    assert await counts(session_factory) == (3, before[1] * 3 // 2)


async def test_a_clock_with_only_some_of_its_stations_waits_for_the_rest(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await seed(session_factory)
    await make_files(session_factory, tmp_path, [backfill.Job("dev", (ODEON,), CLOCKS[0])])

    waiting = await load_backfill.load(session_factory, tmp_path, LABEL, pause=no_pause)

    assert waiting == {"loaded": 0, "already_there": 0, "not_whole_yet": 1, "rows": 0}
    assert await counts(session_factory) == (0, 0)
    await backfill.run_jobs(
        session_factory, FakeModel(), [backfill.Job("rest", (BASTILLE,), CLOCKS[0])], tmp_path
    )
    whole = await load_backfill.load(session_factory, tmp_path, LABEL, pause=no_pause)
    assert whole["loaded"] == 1
    async with session_factory() as session:
        stations = await session.scalars(sqlalchemy.select(tables.Forecast.station_id).distinct())
        assert sorted(stations) == sorted([ODEON, BASTILLE])


async def test_another_label_loads_the_same_clocks_as_separate_runs(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await seed(session_factory)
    await make_files(session_factory, tmp_path, [backfill.Job("all", (ODEON, BASTILLE), CLOCKS[0])])

    await load_backfill.load(session_factory, tmp_path, LABEL, pause=no_pause)
    await load_backfill.load(session_factory, tmp_path, "another", pause=no_pause)

    assert (await counts(session_factory))[0] == 2
    assert load_backfill.run_id(LABEL, CLOCKS[0]) != load_backfill.run_id("another", CLOCKS[0])
