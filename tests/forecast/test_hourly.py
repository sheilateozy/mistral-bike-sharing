"""The live hourly forecast job: wait for the hour, forecast the ten, save one live run per clock."""

import datetime
import pathlib
import secrets
import threading
from collections.abc import Awaitable, Callable
from typing import Any

import numpy
import pytest
import sqlalchemy
import sqlalchemy.pool
import yaml

from tests.database.test_hourly_views import SessionFactory
from tests.forecast.test_timestral import FakeModel
from tests.forecast.test_timestral_inputs import (
    BASTILLE,
    HISTORY,
    LAST_HOUR,
    ODEON,
    save,
    seed,
    station_hour,
)
from velib.agent import tables
from velib.forecast.jobs import backfill, hourly, load_backfill
from velib.forecast.model import timestral, timestral_inputs
from velib.forecast.saving import saved
from velib.shared import database
from velib.shared.database_tables import StationHour

UTC = datetime.UTC
HOUR = datetime.timedelta(hours=1)
MINUTE = datetime.timedelta(minutes=1)
BOTH = (ODEON, BASTILLE)
PER_STATION = 3 * 3 * 21
REPO = pathlib.Path(__file__).resolve().parents[2]


class Clock:
    """A fake wall clock: `wait` moves it on instead of waiting, and can run a hook."""

    def __init__(
        self,
        start: datetime.datetime,
        on_wait: Callable[[int], Awaitable[None]] | None = None,
    ) -> None:
        self.time = start
        self.sleeps: list[float] = []
        self.on_wait = on_wait

    def now(self) -> datetime.datetime:
        """The fake time."""
        return self.time

    async def wait(self, seconds: float) -> None:
        """Move the clock on by `seconds`, then run the hook with the number of waits so far."""
        self.sleeps.append(seconds)
        self.time += datetime.timedelta(seconds=seconds)
        if self.on_wait is not None:
            await self.on_wait(len(self.sleeps))


async def run(
    session_factory: SessionFactory,
    model: timestral.QuantileModel,
    clock: datetime.datetime,
    wall: Clock,
) -> str:
    return await hourly.run_hour(
        session_factory, model, clock, BOTH, now=wall.now, sleep=wall.wait, commit="abc"
    )


async def runs(session_factory: SessionFactory) -> list[tables.ForecastRun]:
    async with session_factory() as session:
        return list((await session.scalars(sqlalchemy.select(tables.ForecastRun))).all())


async def forecast_rows(session_factory: SessionFactory) -> list[tables.Forecast]:
    async with session_factory() as session:
        return list((await session.scalars(sqlalchemy.select(tables.Forecast))).all())


def test_the_clock_is_the_hour_that_just_ended() -> None:
    assert hourly.clock_at(datetime.datetime(2026, 12, 15, 14, 2, 37, tzinfo=UTC)) == (
        datetime.datetime(2026, 12, 15, 14, tzinfo=UTC)
    )
    assert hourly.clock_at(datetime.datetime(2026, 12, 15, 14, tzinfo=UTC)) == (
        datetime.datetime(2026, 12, 15, 14, tzinfo=UTC)
    )


def test_the_job_forecasts_the_development_ten() -> None:
    assert hourly.stations() == backfill.day_stations()[: backfill.DEVELOPMENT_SET]


async def test_an_hour_whose_rows_are_in_is_forecast_and_saved_as_one_live_run(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    model = FakeModel(levels=backfill.KNOTS)
    wall = Clock(LAST_HOUR + 8 * MINUTE)

    outcome = await run(session_factory, model, LAST_HOUR, wall)

    assert outcome == "saved"
    assert wall.sleeps == []
    # A 3-hour ask: a demand call and an availability call, each for 3 steps.
    assert [call.prediction_length for call in model.calls] == [3, 3]
    [saved] = await runs(session_factory)
    assert saved.forecast_run_id == hourly.run_id(LAST_HOUR)
    assert saved.forecast_run_id != load_backfill.run_id("hourly-20nov", LAST_HOUR)
    assert (saved.run_kind, saved.label, saved.source) == ("live", hourly.LABEL, "timestral")
    assert saved.status == tables.ForecastRunStatus.OK
    assert saved.as_of == LAST_HOUR
    assert saved.settings["asked_steps"] == 3
    assert saved.settings["steps"] == 3
    assert saved.settings["stations"] == 2
    assert saved.settings["missing_stations"] == []
    assert saved.settings["levels"] == [str(level) for level in tables.KNOTS]
    assert saved.settings["repo_commit"] == "abc"
    rows = await forecast_rows(session_factory)
    assert len(rows) == 2 * PER_STATION
    assert {(row.run_kind, row.as_of, row.forecast_run_id) for row in rows} == {
        ("live", LAST_HOUR, saved.forecast_run_id)
    }
    assert {(row.hours_ahead, row.target_ts) for row in rows} == {
        (step, LAST_HOUR + step * HOUR) for step in (1, 2, 3)
    }
    assert {row.target for row in rows} == {target.value for target in tables.Target}
    assert sorted({row.level for row in rows}) == list(tables.KNOTS)
    # Each value is the model's number for its own station, target, hour and level.
    async with session_factory() as session:
        built = await timestral_inputs.build_inputs(session, BOTH, LAST_HOUR, horizon_hours=3)
    expected = timestral.forecast(FakeModel(levels=backfill.KNOTS), built, levels=backfill.KNOTS)
    targets = [target.value for target in expected.targets]
    for row in rows:
        cell = expected.values[
            BOTH.index(row.station_id),
            targets.index(row.target),
            row.hours_ahead - 1,
            backfill.KNOTS.index(float(row.level)),
        ]
        assert row.value == pytest.approx(cell)


async def test_a_rerun_of_a_saved_hour_does_not_forecast_or_write_again(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    await run(session_factory, FakeModel(levels=backfill.KNOTS), LAST_HOUR, Clock(LAST_HOUR))
    before = [
        (row.station_id, row.target, row.target_ts, row.level, row.value)
        for row in await forecast_rows(session_factory)
    ]
    again = FakeModel(levels=backfill.KNOTS)

    outcome = await run(session_factory, again, LAST_HOUR, Clock(LAST_HOUR + 30 * MINUTE))

    assert outcome == "already_there"
    assert again.calls == []
    after = [
        (row.station_id, row.target, row.target_ts, row.level, row.value)
        for row in await forecast_rows(session_factory)
    ]
    assert sorted(after) == sorted(before)
    assert len(await runs(session_factory)) == 1


async def test_the_job_checks_every_15_seconds_until_the_hours_rows_are_in(
    session_factory: SessionFactory,
) -> None:
    # The hour ending at the clock is missing for both stations until the third check.
    await seed(session_factory, {(ODEON, LAST_HOUR): None, (BASTILLE, LAST_HOUR): None})

    async def rows_arrive(sleeps: int) -> None:
        if sleeps == 2:
            await save(session_factory, StationHour, [station_hour(s, LAST_HOUR) for s in BOTH])

    wall = Clock(LAST_HOUR + 8 * MINUTE, rows_arrive)
    model = FakeModel(levels=backfill.KNOTS)

    outcome = await run(session_factory, model, LAST_HOUR, wall)

    assert outcome == "saved"
    assert wall.sleeps == [15, 15]
    assert len(await forecast_rows(session_factory)) == 2 * PER_STATION


async def test_one_station_still_missing_its_row_keeps_the_job_waiting(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory, {(BASTILLE, LAST_HOUR): None})

    async def row_arrives(sleeps: int) -> None:
        if sleeps == 1:
            await save(session_factory, StationHour, [station_hour(BASTILLE, LAST_HOUR)])

    wall = Clock(LAST_HOUR + 8 * MINUTE, row_arrives)

    assert await run(session_factory, FakeModel(levels=backfill.KNOTS), LAST_HOUR, wall) == "saved"
    assert wall.sleeps == [15]


async def test_at_20_past_the_stations_with_their_row_are_forecast_and_the_rest_listed(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory, {(BASTILLE, LAST_HOUR): None})
    wall = Clock(LAST_HOUR + 8 * MINUTE)

    outcome = await run(session_factory, FakeModel(levels=backfill.KNOTS), LAST_HOUR, wall)

    assert outcome == "saved"
    assert wall.time == LAST_HOUR + 20 * MINUTE
    [saved] = await runs(session_factory)
    assert saved.status == tables.ForecastRunStatus.OK
    assert saved.settings["stations"] == 1
    assert saved.settings["missing_stations"] == [BASTILLE]
    rows = await forecast_rows(session_factory)
    assert {row.station_id for row in rows} == {ODEON}
    assert len(rows) == PER_STATION


async def test_an_hour_whose_rows_never_come_is_saved_as_missed_and_never_filled_in(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    clock = LAST_HOUR + HOUR  # no hourly row ends here
    wall = Clock(clock + 8 * MINUTE)
    model = FakeModel(levels=backfill.KNOTS)

    outcome = await run(session_factory, model, clock, wall)

    assert outcome == "missed"
    assert model.calls == []
    # It gave up at 20 past: 12 minutes of checks, 15 seconds apart.
    assert wall.time == clock + 20 * MINUTE
    assert set(wall.sleeps) == {15}
    [missed] = await runs(session_factory)
    assert missed.forecast_run_id == hourly.run_id(clock)
    assert (missed.run_kind, missed.status) == ("live", tables.ForecastRunStatus.FAILED)
    assert missed.settings["missed"] == "no_hourly_rows"
    assert missed.settings["hourly_rows_found"] == 0
    assert await forecast_rows(session_factory) == []

    # The rows arrive later and the job runs again: the hour stays missed.
    await save(session_factory, StationHour, [station_hour(s, clock) for s in BOTH])
    late = FakeModel(levels=backfill.KNOTS)
    assert await run(session_factory, late, clock, Clock(clock + 30 * MINUTE)) == "already_there"
    assert late.calls == []
    assert await forecast_rows(session_factory) == []


@pytest.mark.parametrize("minutes", [24, 34])  # a retry, or a slow start
async def test_rows_already_in_are_forecast_even_after_20_past(
    session_factory: SessionFactory, minutes: int
) -> None:
    await seed(session_factory)
    wall = Clock(LAST_HOUR + minutes * MINUTE)

    assert await run(session_factory, FakeModel(levels=backfill.KNOTS), LAST_HOUR, wall) == "saved"


def run_row(clock: datetime.datetime, status: tables.ForecastRunStatus) -> dict[str, object]:
    """A run row for `clock` as another try would have saved it."""
    return {
        "forecast_run_id": hourly.run_id(clock),
        "source": "timestral",
        "model": "Timestral-209M",
        "settings": {"by": "another try"},
        "as_of": clock,
        "run_kind": "live",
        "label": hourly.LABEL,
        "started_at": clock,
        "finished_at": clock,
        "status": status,
    }


async def test_a_missed_hour_never_replaces_a_run_another_try_saved_meanwhile(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    clock = LAST_HOUR + HOUR  # no hourly row ends here

    async def another_try_saves(waits: int) -> None:
        if waits == 1:
            await save(
                session_factory, tables.ForecastRun, [run_row(clock, tables.ForecastRunStatus.OK)]
            )

    outcome = await run(
        session_factory,
        FakeModel(levels=backfill.KNOTS),
        clock,
        Clock(clock + 8 * MINUTE, another_try_saves),
    )

    assert outcome == "already_there"
    [kept] = await runs(session_factory)
    assert (kept.status, kept.settings) == ("ok", {"by": "another try"})


async def test_a_forecast_never_fills_in_an_hour_another_try_saved_as_missed_meanwhile(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory, {(BASTILLE, LAST_HOUR): None})

    async def another_try_gives_up(waits: int) -> None:
        if waits == 1:
            await save(
                session_factory,
                tables.ForecastRun,
                [run_row(LAST_HOUR, tables.ForecastRunStatus.FAILED)],
            )

    outcome = await run(
        session_factory,
        FakeModel(levels=backfill.KNOTS),
        LAST_HOUR,
        Clock(LAST_HOUR + 8 * MINUTE, another_try_gives_up),
    )

    assert outcome == "already_there"
    [kept] = await runs(session_factory)
    assert (kept.status, kept.settings) == ("failed", {"by": "another try"})
    assert await forecast_rows(session_factory) == []


class SlowModel(FakeModel):
    """A model whose calls block until the test lets them go."""

    def __init__(self) -> None:
        super().__init__(levels=backfill.KNOTS)
        self.release = threading.Event()
        self.on_daemon_thread: list[bool] = []

    def forecast(self, *args: Any, **kwargs: Any) -> Any:
        """Wait for the test, then answer like FakeModel."""
        self.on_daemon_thread.append(threading.current_thread().daemon)
        self.release.wait(timeout=30)
        return super().forecast(*args, **kwargs)


async def test_a_forecast_still_running_at_35_past_saves_the_hour_as_missed(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    model = SlowModel()
    # Half a second before the job's own limit at 35 past.
    wall = Clock(LAST_HOUR + 35 * MINUTE - datetime.timedelta(seconds=0.5))
    try:
        outcome = await run(session_factory, model, LAST_HOUR, wall)
    finally:
        model.release.set()

    assert outcome == "missed"
    [missed] = await runs(session_factory)
    assert missed.status == tables.ForecastRunStatus.FAILED
    assert missed.settings["missed"] == "timeout"
    assert await forecast_rows(session_factory) == []
    # A daemon thread: the hung model can't keep the process alive once it exits.
    assert model.on_daemon_thread[0] is True


class BrokenModel(FakeModel):
    """A model that fails, as a crash inside Timestral would."""

    def forecast(self, *args: Any, **kwargs: Any) -> Any:
        """Fail at once."""
        raise RuntimeError("the model broke")


async def test_a_model_that_fails_ends_the_try_with_its_error_and_saves_nothing(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)

    with pytest.raises(RuntimeError, match="the model broke"):
        await run(session_factory, BrokenModel(levels=backfill.KNOTS), LAST_HOUR, Clock(LAST_HOUR))

    # No run row, so Kubernetes' next try forecasts the hour from the start.
    assert await runs(session_factory) == []
    assert await forecast_rows(session_factory) == []


async def test_a_job_started_after_35_past_saves_the_hour_as_missed_without_forecasting(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    model = FakeModel(levels=backfill.KNOTS)

    outcome = await run(session_factory, model, LAST_HOUR, Clock(LAST_HOUR + 35 * MINUTE))

    assert outcome == "missed"
    assert model.calls == []
    [missed] = await runs(session_factory)
    assert missed.settings["missed"] == "timeout"


async def test_a_run_sees_only_what_was_known_at_its_clock(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    early = HISTORY[-6]
    model = FakeModel(levels=backfill.KNOTS)

    await run(session_factory, model, early, Clock(early + 8 * MINUTE))

    async with session_factory.begin() as session:
        for table in ("station_hourly", "network_hourly", "station_neighbours_hourly"):
            await session.execute(
                sqlalchemy.text(f"DELETE FROM {table} WHERE ts > :clock"),  # noqa: S608 - fixed names
                {"clock": early},
            )
        await session.execute(
            sqlalchemy.text("DELETE FROM weather_forecasts WHERE fetched_at > :clock"),
            {"clock": early},
        )
    async with session_factory() as session:
        only_the_past = await timestral_inputs.build_inputs(session, BOTH, early, horizon_hours=3)
    direct = FakeModel(levels=backfill.KNOTS)
    timestral.forecast(direct, only_the_past, levels=backfill.KNOTS)

    assert len(model.calls) == len(direct.calls) == 2
    for seen, expected in zip(model.calls, direct.calls, strict=True):
        numpy.testing.assert_array_equal(seen.context, expected.context)
        numpy.testing.assert_array_equal(seen.past_covariates, expected.past_covariates)
        numpy.testing.assert_array_equal(seen.known_covariates, expected.known_covariates)


async def test_the_engine_has_one_connection_a_statement_limit_and_utc(database_url: str) -> None:
    engine = hourly.engine(database_url)
    try:
        async with engine.connect() as connection:
            limit = await connection.scalar(sqlalchemy.text("SHOW statement_timeout"))
            zone = await connection.scalar(sqlalchemy.text("SHOW TimeZone"))
            read_only = await connection.scalar(sqlalchemy.text("SHOW transaction_read_only"))
        assert (limit, zone, read_only) == ("1min", "UTC", "off")
        assert "Pool size: 1 " in engine.pool.status()
        assert isinstance(engine.pool, sqlalchemy.pool.QueuePool)
        assert engine.pool._max_overflow == 0
    finally:
        await engine.dispose()


async def test_the_agent_login_may_do_all_the_job_does(
    session_factory: SessionFactory, database_url: str
) -> None:
    await seed(session_factory)
    secret = secrets.token_hex(16)  # made here, so no password sits in the file
    async with session_factory.begin() as session:
        await session.execute(sqlalchemy.text("DROP ROLE IF EXISTS hourly_test_agent"))
        await session.execute(
            sqlalchemy.text(
                f"CREATE ROLE hourly_test_agent LOGIN PASSWORD '{secret}' IN ROLE agent_rw"
            )
        )
    url = sqlalchemy.engine.make_url(database_url).set(
        username="hourly_test_agent", password=secret
    )
    agent_engine = hourly.engine(url.render_as_string(hide_password=False))
    try:
        outcome = await hourly.run_hour(
            database.make_session_factory(agent_engine),
            FakeModel(levels=backfill.KNOTS),
            LAST_HOUR,
            BOTH,
            now=Clock(LAST_HOUR + 8 * MINUTE).now,
            commit="abc",
        )
    finally:
        await agent_engine.dispose()
        async with session_factory.begin() as session:
            await session.execute(sqlalchemy.text("DROP OWNED BY hourly_test_agent"))
            await session.execute(sqlalchemy.text("DROP ROLE hourly_test_agent"))

    assert outcome == "saved"
    assert len(await forecast_rows(session_factory)) == 2 * PER_STATION


def test_the_command_stops_at_once_without_a_database_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NO_SUCH_URL", raising=False)
    assert hourly.main(["--database-url-env", "NO_SUCH_URL", "--commit", "abc"]) == 2


def test_the_cronjob_has_the_agreed_limits() -> None:
    manifest = yaml.safe_load((REPO / "deploy/forecast-hourly/cronjob.yaml").read_text())
    spec = manifest["spec"]
    job = spec["jobTemplate"]["spec"]
    pod = job["template"]["spec"]

    assert manifest["kind"] == "CronJob"
    assert manifest["metadata"]["namespace"] == "velib"
    assert spec["concurrencyPolicy"] == "Forbid"
    # A start more than 5 minutes late is skipped, so a missed hour is never run late.
    assert spec["startingDeadlineSeconds"] == 300
    assert job["backoffLimit"] == 2
    assert job["activeDeadlineSeconds"] == 1680
    assert pod["restartPolicy"] == "Never"
    [container] = pod["containers"]
    assert container["command"] == ["python", "-m", "velib.forecast.jobs.hourly"]
    # The narrow agent login, its password from the Secret only, never the collector's.
    env = {item["name"]: item for item in container["env"]}
    assert env["AGENT_DB_PASSWORD"]["valueFrom"]["secretKeyRef"] == {
        "name": hourly.SECRET_NAME,
        "key": "password",
    }
    assert env["DATABASE_URL"]["value"].startswith(
        "postgresql+psycopg://agent:$(AGENT_DB_PASSWORD)@"
    )
    scripts = REPO / "scripts"
    assert (
        f"secret_name={hourly.SECRET_NAME}\n"
        in (scripts / "release/forecast_hourly.sh").read_text()
    )
    assert f"\nname={hourly.SECRET_NAME}\n" in (scripts / "logins/agent_db_secret.sh").read_text()
    [proxy] = pod["initContainers"]
    # Automatic IAM login would send a Google token instead of the agent's password.
    assert "--auto-iam-authn" not in proxy["args"]


async def replay(session_factory: SessionFactory, model: Any, clock: datetime.datetime) -> str:
    """Forecast a past hour again as the replay set `dev-day`, nine days after it ended."""
    wall = Clock(clock + datetime.timedelta(days=9))
    outcome = await hourly.run_hour(
        session_factory,
        model,
        clock,
        BOTH,
        now=wall.now,
        sleep=wall.wait,
        commit="abc",
        replay="dev-day",
    )
    assert wall.sleeps == []
    return outcome


async def test_a_past_hour_is_forecast_as_the_live_job_would_and_saved_as_a_labelled_replay(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    live_model = FakeModel(levels=backfill.KNOTS)
    await run(session_factory, live_model, LAST_HOUR, Clock(LAST_HOUR + 8 * MINUTE))
    model = FakeModel(levels=backfill.KNOTS)

    assert await replay(session_factory, model, LAST_HOUR) == "saved"

    # The same two 3-hour asks as the live job's, so the same numbers.
    assert [call.prediction_length for call in model.calls] == [3, 3]
    by_kind = {saved.run_kind: saved for saved in await runs(session_factory)}
    assert set(by_kind) == {"live", "replay"}
    again = by_kind["replay"]
    assert again.forecast_run_id == load_backfill.run_id("dev-day", LAST_HOUR)
    assert again.label == "dev-day"
    assert again.settings == by_kind["live"].settings
    # When it was really made, not the hour it is for.
    assert again.started_at == LAST_HOUR + datetime.timedelta(days=9)
    values: dict[str, dict[Any, float]] = {"live": {}, "replay": {}}
    for row in await forecast_rows(session_factory):
        values[row.run_kind][row.station_id, row.target, row.hours_ahead, row.level] = row.value
    assert len(values["replay"]) == 2 * PER_STATION
    assert values["replay"] == values["live"]


async def test_a_replayed_hour_with_no_rows_saves_nothing_so_it_can_be_tried_again(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    clock = LAST_HOUR + HOUR  # no hourly row ends here

    assert await replay(session_factory, FakeModel(levels=backfill.KNOTS), clock) == "missed"

    assert await runs(session_factory) == []


def test_a_replay_covers_each_hour_from_the_clock_to_the_last_one() -> None:
    now = LAST_HOUR + 5 * HOUR
    assert hourly.clocks(LAST_HOUR, LAST_HOUR + 2 * HOUR, "dev-day", now) == [
        LAST_HOUR,
        LAST_HOUR + HOUR,
        LAST_HOUR + 2 * HOUR,
    ]
    assert hourly.clocks(LAST_HOUR, None, "dev-day", now) == [LAST_HOUR]
    # The live job: one hour, the one that has just ended unless told otherwise.
    assert hourly.clocks(None, None, None, now + 8 * MINUTE) == [now]
    assert hourly.clocks(LAST_HOUR, None, None, now) == [LAST_HOUR]


@pytest.mark.parametrize(
    ("first", "last", "label"),
    [
        pytest.param(None, None, "dev-day", id="a replay with no clock"),
        pytest.param(LAST_HOUR, LAST_HOUR + HOUR, None, id="several live hours"),
        pytest.param(LAST_HOUR, LAST_HOUR - HOUR, "dev-day", id="backwards"),
        pytest.param(LAST_HOUR, LAST_HOUR + 6 * HOUR, "dev-day", id="an hour not over yet"),
        pytest.param(LAST_HOUR, None, hourly.LABEL, id="the live runs' own label"),
    ],
)
def test_hours_that_make_no_sense_are_refused(
    first: datetime.datetime | None, last: datetime.datetime | None, label: str | None
) -> None:
    with pytest.raises(ValueError, match=r"replay|hour|label"):
        hourly.clocks(first, last, label, LAST_HOUR + 5 * HOUR)


@pytest.mark.parametrize(("label", "code"), [(None, 0), ("dev-day", 1)])
def test_only_a_missed_replay_fails_the_command(
    monkeypatch: pytest.MonkeyPatch, label: str | None, code: int
) -> None:
    """A missed live hour is already saved as missed: failing would start a pod for nothing."""

    async def missed(*_args: Any, **_options: Any) -> str:
        return "missed"

    async def every_hour(_sessions: SessionFactory, clocks: list[Any]) -> list[Any]:
        return clocks

    monkeypatch.setattr(hourly, "run_hour", missed)
    monkeypatch.setattr(saved, "missing_hours", every_hour)
    monkeypatch.setattr(timestral, "load_model", lambda: None)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://nobody@localhost/none")
    replay_options = ["--replay", label, "--clock", "2026-12-08T10:00Z"] if label else []
    assert hourly.main(["--commit", "abc", *replay_options]) == code


async def test_an_hour_with_a_finished_forecast_of_any_kind_is_not_missing(
    session_factory: SessionFactory,
) -> None:
    live, failed, loaded, none = (LAST_HOUR - step * HOUR for step in range(4))
    ok = tables.ForecastRunStatus.OK
    await save(
        session_factory,
        tables.ForecastRun,
        [
            run_row(live, ok),
            run_row(failed, tables.ForecastRunStatus.FAILED),
            {
                **run_row(loaded, ok),
                "forecast_run_id": load_backfill.run_id("backfill-dev-week", loaded),
                "run_kind": "replay",
                "label": "backfill-dev-week",
            },
        ],
    )

    hours = saved.hours_between(none, live)

    assert await saved.missing_hours(session_factory, hours) == [none, failed]


@pytest.mark.parametrize(
    ("options", "forecast"),
    [
        (
            [
                "--replay",
                "dev-day",
                "--clock",
                "2026-12-08T10:00Z",
                "--last-clock",
                "2026-12-08T12:00Z",
            ],
            [11],
        ),
        # The live job never asks: its hour is forecast even when a replay has it.
        (["--clock", "2026-12-08T10:00Z"], [10]),
    ],
    ids=["replay", "live"],
)
def test_a_replay_forecasts_only_the_missing_hours_and_the_live_job_always_its_own(
    monkeypatch: pytest.MonkeyPatch, options: list[str], forecast: list[int]
) -> None:
    done: list[int] = []

    async def missing(_sessions: SessionFactory, clocks: list[Any]) -> list[Any]:
        return [clock for clock in clocks if clock.hour == 11]

    async def run_hour(_sessions: Any, _model: Any, clock: Any, *_: Any, **_options: Any) -> str:
        done.append(clock.hour)
        return "saved"

    monkeypatch.setattr(saved, "missing_hours", missing)
    monkeypatch.setattr(hourly, "run_hour", run_hour)
    monkeypatch.setattr(timestral, "load_model", lambda: None)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://nobody@localhost/none")

    assert hourly.main(["--commit", "abc", *options]) == 0
    assert done == forecast


def test_a_replay_with_every_forecast_saved_never_loads_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def nothing(_sessions: SessionFactory, _clocks: list[Any]) -> list[Any]:
        return []

    def load_model() -> None:
        raise AssertionError("the model was loaded for nothing")

    monkeypatch.setattr(saved, "missing_hours", nothing)
    monkeypatch.setattr(timestral, "load_model", load_model)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://nobody@localhost/none")

    options = ["--replay", "dev-day", "--clock", "2026-12-08T10:00Z"]
    assert hourly.main(["--commit", "abc", *options]) == 0
