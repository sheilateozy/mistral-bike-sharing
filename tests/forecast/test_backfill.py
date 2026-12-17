"""The hourly back-fill: its stations, its plan, that no call reads past its clock, and resuming."""

import dataclasses
import datetime
import importlib.resources
import io
import pathlib
import tomllib

import numpy
import pyarrow.parquet
import pytest
import sqlalchemy
import sqlalchemy.exc
import sqlalchemy.pool

from tests.database.test_hourly_views import SessionFactory
from tests.forecast.test_timestral import FakeModel, make_inputs
from tests.forecast.test_timestral_inputs import BASTILLE, HISTORY, ODEON, seed
from tests.support.fakes import MemoryObjectStore
from velib.forecast.jobs import backfill
from velib.forecast.model import timestral, timestral_inputs

UTC = datetime.UTC
HOUR = datetime.timedelta(hours=1)
# Two clocks inside the seeded history: the hours after the first are the second's past.
EARLY, LATE = HISTORY[-6], HISTORY[-1]
BOTH = (ODEON, BASTILLE)


def test_the_day_stations_are_50_distinct_ids_and_the_first_ten_are_5_full_then_5_empty() -> None:
    text = (
        importlib.resources.files("velib.agent.job.setup").joinpath("day_stations.toml").read_text()
    )
    listed = tomllib.loads(text)["station"]

    stations = backfill.day_stations()

    assert len(stations) == len(set(stations)) == 50
    assert [station["type"] for station in listed[:10]] == ["full"] * 5 + ["empty"] * 5
    assert [station["type"] for station in listed].count("full") == 25


def test_the_plan_runs_the_development_set_at_every_clock_first_then_the_rest() -> None:
    stations = list(range(1, 13))
    first = datetime.datetime(2026, 11, 19, 22, tzinfo=UTC)
    last = datetime.datetime(2026, 11, 20, 2, tzinfo=UTC)

    jobs = backfill.plan_jobs(stations, first, last)

    clocks = [first + HOUR * step for step in range(5)]
    assert [(job.group, job.as_of) for job in jobs] == [
        *(("dev", clock) for clock in clocks),
        *(("rest", clock) for clock in clocks),
    ]
    assert {job.station_ids for job in jobs} == {tuple(stations[:10]), tuple(stations[10:])}


def test_workers_share_the_plan_with_each_job_once_and_keep_its_order() -> None:
    jobs = backfill.plan_jobs(
        list(range(1, 51)),
        datetime.datetime(2026, 11, 3, 9, tzinfo=UTC),
        datetime.datetime(2026, 11, 4, 9, tzinfo=UTC),
    )

    shares = [backfill.worker_jobs(jobs, worker, 3) for worker in range(3)]

    assert sorted((job for share in shares for job in share), key=jobs.index) == jobs
    assert all(share == sorted(share, key=jobs.index) for share in shares)
    with pytest.raises(ValueError, match="worker 3"):
        backfill.worker_jobs(jobs, 3, 3)


def test_bikes_alone_skip_the_demand_call_and_the_model_is_asked_for_the_hours_given() -> None:
    model = FakeModel()
    built = make_inputs()
    three = dataclasses.replace(built, target_hours=built.target_hours[:3])

    result = timestral.forecast(
        model, three, levels=backfill.KNOTS, targets=(timestral.Target.BIKES_AVAILABLE,)
    )

    assert len(model.calls) == 1
    assert model.calls[0].context.shape[1] == 1
    assert model.calls[0].prediction_length == 3
    assert result.targets == (timestral.Target.BIKES_AVAILABLE,)
    assert result.values.shape == (2, 1, 3, 21)


async def test_each_call_sees_exactly_what_was_known_at_its_own_clock(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    model = FakeModel()
    jobs = [backfill.Job("dev", BOTH, EARLY), backfill.Job("dev", BOTH, LATE)]

    await backfill.run_jobs(session_factory, model, jobs, MemoryObjectStore())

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
        only_the_past = await timestral_inputs.build_inputs(
            session, BOTH, EARLY, horizon_hours=backfill.ASKED_STEPS
        )
    direct = FakeModel()
    timestral.forecast(direct, only_the_past, levels=backfill.KNOTS)

    assert len(model.calls) == 4  # two jobs, each a demand call and an availability call
    for seen, expected in zip(model.calls[:2], direct.calls, strict=True):
        numpy.testing.assert_array_equal(seen.context, expected.context)
        numpy.testing.assert_array_equal(seen.past_covariates, expected.past_covariates)
        numpy.testing.assert_array_equal(seen.known_covariates, expected.known_covariates)
        assert seen.prediction_length == backfill.ASKED_STEPS
    assert model.calls[0].context.shape[-1] == len(HISTORY) - 5
    assert model.calls[2].context.shape[-1] == len(HISTORY)


async def test_a_call_is_saved_with_every_station_target_step_and_knot(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    job = backfill.Job("dev", BOTH, LATE)

    model = FakeModel()

    await backfill.run_jobs(session_factory, model, [job], store, "fb/")

    # The model is asked 24 hours, as for every accuracy figure so far; the file keeps 3.
    assert {call.prediction_length for call in model.calls} == {24}
    table = pyarrow.parquet.read_table(io.BytesIO(store.objects["fb/" + job.name])).to_pylist()
    assert len(table) == 2 * 3 * 3 * 21
    assert {row["as_of"] for row in table} == {LATE}
    first, last = table[0], table[-1]
    assert (first["station_id"], first["target"], first["step"]) == (ODEON, "pickups", 1)
    assert first["target_ts"] == LATE + HOUR
    assert first["level"] == pytest.approx(0.01)
    assert (last["station_id"], last["target"], last["step"]) == (BASTILLE, "bikes_available", 3)
    assert last["target_ts"] == LATE + 3 * HOUR
    assert last["level"] == pytest.approx(0.99)
    timing = "fb/timings/" + job.name.removeprefix("runs/").replace(".parquet", ".json")
    assert timing in store.objects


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


@pytest.mark.parametrize("kind", ["bucket", "folder"])
async def test_a_restart_runs_only_the_calls_whose_objects_are_missing(
    session_factory: SessionFactory, tmp_path: pathlib.Path, kind: str
) -> None:
    await seed(session_factory)
    store = MemoryObjectStore() if kind == "bucket" else backfill.FolderStore(tmp_path)
    jobs = [backfill.Job("dev", BOTH, clock) for clock in HISTORY[-4:]]
    # Two model calls per job: the run dies in the third job's first call.
    with pytest.raises(RuntimeError, match="killed"):
        await backfill.run_jobs(session_factory, Failing(fail_at=5), jobs, store)
    saved = await store.list_names("runs/")
    assert saved == [job.name for job in jobs[:2]]
    first_bytes = await store.read(saved[0])

    model = FakeModel()
    ran = await backfill.run_jobs(session_factory, model, jobs, store)

    assert ran == 2
    assert len(model.calls) == 4
    assert await store.read(saved[0]) == first_bytes
    assert await store.list_names("runs/") == [job.name for job in jobs]
    assert len(await store.list_names("timings/")) == 4
    assert await backfill.run_jobs(session_factory, FakeModel(), jobs, store) == 0


async def test_a_folder_store_writes_each_name_once_and_hides_half_written_files(
    tmp_path: pathlib.Path,
) -> None:
    store = backfill.FolderStore(tmp_path)
    await store.create("runs/y.parquet", b"y")
    await backfill.asyncio.to_thread(
        (tmp_path / "runs" / ".x.parquet.1.partial").write_bytes, b"half"
    )

    assert await store.create("runs/x.parquet", b"one")
    assert not await store.create("runs/x.parquet", b"two")
    assert await store.read("runs/x.parquet") == b"one"
    assert await store.list_names("runs/") == ["runs/x.parquet", "runs/y.parquet"]


async def test_a_restart_with_other_settings_is_refused() -> None:
    store = MemoryObjectStore()
    first = {**backfill.settings([1, 2]), "created_at": "then", "repo_commit": "a"}
    await backfill.save_manifest(store, "fb/", first)

    await backfill.save_manifest(store, "fb/", {**first, "created_at": "now", "repo_commit": "b"})
    with pytest.raises(ValueError, match="stations"):
        await backfill.save_manifest(store, "fb/", {**first, "stations": [1, 3]})
    with pytest.raises(ValueError, match="asked_steps"):
        await backfill.save_manifest(store, "fb/", {**first, "asked_steps": 3})


def test_out_is_a_bucket_prefix_or_a_folder(tmp_path: pathlib.Path) -> None:
    bucket, prefix = backfill.open_store("gs://raw-bucket/forecast-backfill/hourly-v1")
    folder, none = backfill.open_store(str(tmp_path))

    assert isinstance(bucket, backfill.raw_files.GcsObjectStore)
    assert (bucket.bucket_name, prefix) == ("raw-bucket", "forecast-backfill/hourly-v1/")
    assert isinstance(folder, backfill.FolderStore)
    assert none == ""


async def test_the_workers_database_connection_cannot_write(database_url: str) -> None:
    engine = backfill.read_only_engine(database_url)
    try:
        async with engine.connect() as connection:
            settings = [
                await connection.scalar(sqlalchemy.text(f"SHOW {name}"))
                for name in ("default_transaction_read_only", "statement_timeout", "TimeZone")
            ]
            with pytest.raises(sqlalchemy.exc.DBAPIError, match="read-only transaction"):
                await connection.execute(sqlalchemy.text("CREATE TABLE written (x int)"))
        assert settings == ["on", "1min", "UTC"]
        assert "Pool size: 1 " in engine.pool.status()
        assert isinstance(engine.pool, sqlalchemy.pool.QueuePool)
        assert engine.pool._max_overflow == 0  # one connection: none beyond the pool
    finally:
        await engine.dispose()


def test_a_worker_without_a_database_url_stops_before_writing_anything(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NO_SUCH_URL", raising=False)
    args = ["--database-url-env", "NO_SUCH_URL", "--out", str(tmp_path / "out")]
    clocks = ["--first", "2026-12-12T00:00Z", "--last", "2026-12-12T01:00Z", "--commit", "abc"]

    assert backfill.main([*args, *clocks]) == 2
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())
