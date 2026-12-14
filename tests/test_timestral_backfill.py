"""The hourly back-fill: its stations, that no call reads past its clock, and that a restart resumes."""

import datetime
import pathlib

import numpy
import pyarrow.parquet
import pytest
import sqlalchemy

from tests.test_hourly_views import SessionFactory
from tests.test_timestral_forecaster import FakeModel
from tests.test_timestral_inputs import BASTILLE, HISTORY, ODEON, seed
from velib.agent.timestral import backfill, forecaster, inputs

UTC = datetime.UTC
HOUR = datetime.timedelta(hours=1)
# Two clocks inside the seeded history: the history after the first is the second's past.
EARLY, LATE = HISTORY[-6], HISTORY[-1]


def test_the_day_stations_are_50_distinct_ids_and_the_first_ten_are_the_development_set() -> None:
    stations = backfill.day_stations()

    assert len(stations) == len(set(stations)) == 50
    jobs = backfill.plan_jobs(
        stations,
        datetime.datetime(2026, 11, 25, 5, tzinfo=UTC),
        datetime.datetime(2026, 11, 25, 5, tzinfo=UTC),
        datetime.date(2026, 11, 20),
    )
    assert [job.station_ids for job in jobs] == [tuple(stations[:10]), tuple(stations[10:])]


def test_the_plan_runs_recent_daytime_first_development_set_before_the_rest_and_covers_each_clock_once() -> (
    None
):
    stations = list(range(1, 13))
    # Paris is UTC+1: 18 Nov 23:00 UTC to 20 Nov 06:00 UTC covers 19 Nov 00:00 to 20 Nov 07:00 Paris.
    first = datetime.datetime(2026, 11, 18, 23, tzinfo=UTC)
    last = datetime.datetime(2026, 11, 20, 6, tzinfo=UTC)

    jobs = backfill.plan_jobs(stations, first, last, datetime.date(2026, 11, 20))

    paris_hours = [(job.group, job.as_of.astimezone(backfill.PARIS).hour) for job in jobs]
    assert paris_hours[:2] == [("dev", 6), ("dev", 7)]
    assert paris_hours[2:4] == [("rest", 6), ("rest", 7)]
    assert [group for group, _ in paris_hours[4:]] == ["all"] * (len(jobs) - 4)
    covered: dict[datetime.datetime, list[int]] = {}
    for job in jobs:
        covered.setdefault(job.as_of, []).extend(job.station_ids)
    assert len(covered) == 32
    assert all(sorted(ids) == stations for ids in covered.values())


async def test_each_call_sees_exactly_what_was_known_at_its_own_clock(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await seed(session_factory)
    model = FakeModel()
    jobs = [
        backfill.Job("all", (ODEON, BASTILLE), EARLY),
        backfill.Job("all", (ODEON, BASTILLE), LATE),
    ]

    await backfill.run_jobs(session_factory, model, jobs, tmp_path)

    # Take away everything stamped after the early clock, then build its inputs again:
    # the model must have been given the very same numbers.
    async with session_factory.begin() as session:
        for table in ("station_hourly", "network_hourly", "station_neighbours_hourly"):
            await session.execute(
                sqlalchemy.text(f"DELETE FROM {table} WHERE ts > :clock"),  # noqa: S608 - fixed names
                {"clock": EARLY},
            )
        await session.execute(
            sqlalchemy.text("DELETE FROM weather_forecasts WHERE fetched_at > :clock"),
            {"clock": EARLY},
        )
    async with session_factory() as session:
        only_the_past = await inputs.build_inputs(session, (ODEON, BASTILLE), EARLY)
    direct = FakeModel()
    forecaster.forecast(direct, only_the_past)

    early_calls = model.calls[:2]  # the demand call, then the availability call
    assert len(model.calls) == 4
    for seen, expected in zip(early_calls, direct.calls, strict=True):
        numpy.testing.assert_array_equal(seen.context, expected.context)
        numpy.testing.assert_array_equal(seen.past_covariates, expected.past_covariates)
        numpy.testing.assert_array_equal(seen.known_covariates, expected.known_covariates)
    # The early call's history ends at its clock, and is shorter than the late one's.
    assert model.calls[0].context.shape[-1] == len(HISTORY) - 5
    assert model.calls[2].context.shape[-1] == len(HISTORY)


async def test_a_call_is_saved_as_one_file_with_every_station_target_step_and_level(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await seed(session_factory)
    job = backfill.Job("all", (ODEON, BASTILLE), LATE)

    await backfill.run_jobs(session_factory, FakeModel(), [job], tmp_path)

    table = pyarrow.parquet.read_table(tmp_path / job.file_name).to_pylist()
    assert len(table) == 2 * 3 * 24 * 5
    assert {row["as_of"] for row in table} == {LATE}
    first = table[0]
    assert first["station_id"] == ODEON
    assert first["target"] == "pickups"
    assert first["step"] == 1
    assert first["target_ts"] == LATE + HOUR
    assert first["level"] == pytest.approx(0.10)
    last = table[-1]
    assert (last["station_id"], last["target"], last["step"]) == (BASTILLE, "bikes_available", 24)
    assert last["target_ts"] == LATE + 24 * HOUR
    assert last["level"] == pytest.approx(0.90)


def saved_files(folder: pathlib.Path) -> list[pathlib.Path]:
    """The forecast files under `folder`, by name."""
    return sorted(folder.glob("runs/*/*.parquet"))


class Failing(FakeModel):
    """A fake model that stops the run at its `fail_at`-th call, as a crash or a kill would."""

    def __init__(self, fail_at: int) -> None:
        super().__init__()
        self.fail_at = fail_at

    def forecast(self, context, prediction_length, **options):  # noqa: ANN001, ANN003, ANN201 - same as FakeModel's
        """Fail once the given number of calls is reached."""
        if len(self.calls) + 1 >= self.fail_at:
            raise RuntimeError("killed")
        return super().forecast(context, prediction_length, **options)


async def test_a_restart_runs_only_the_calls_whose_files_are_missing(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    await seed(session_factory)
    jobs = [backfill.Job("all", (ODEON, BASTILLE), clock) for clock in HISTORY[-4:]]
    # Two model calls per job: the run dies in the third job's first call.
    with pytest.raises(RuntimeError, match="killed"):
        await backfill.run_jobs(session_factory, Failing(fail_at=5), jobs, tmp_path)
    saved = saved_files(tmp_path)
    assert len(saved) == 2
    first_bytes = saved[0].read_bytes()
    # A half-written file left by a kill does not count as done.
    (tmp_path / jobs[2].file_name).with_name(
        pathlib.Path(jobs[2].file_name).name + ".partial"
    ).write_bytes(b"half")

    model = FakeModel()
    ran = await backfill.run_jobs(session_factory, model, jobs, tmp_path)

    assert ran == 2
    assert len(model.calls) == 4
    assert saved[0].read_bytes() == first_bytes
    assert all((tmp_path / job.file_name).exists() for job in jobs)
    assert len((tmp_path / backfill.TIMINGS).read_text().splitlines()) == 4
    assert await backfill.run_jobs(session_factory, FakeModel(), jobs, tmp_path) == 0


def test_a_restart_with_other_settings_is_refused(tmp_path: pathlib.Path) -> None:
    first = {**backfill.settings([1, 2]), "first_started_at": "then", "repo_commit": "a"}
    backfill.write_manifest(tmp_path, first)

    backfill.write_manifest(tmp_path, {**first, "first_started_at": "now", "repo_commit": "b"})
    with pytest.raises(ValueError, match="stations"):
        backfill.write_manifest(tmp_path, {**first, "stations": [1, 3]})
