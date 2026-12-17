"""Loading the back-fill's files into the agent's tables: replay rows, the kept levels, idempotent."""

import asyncio
import datetime
import io
import pathlib

import pyarrow
import pyarrow.parquet
import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.database.test_hourly_views import SessionFactory
from tests.forecast.test_timestral import FakeModel
from tests.forecast.test_timestral_inputs import BASTILLE, HISTORY, ODEON, seed
from tests.support.fakes import MemoryObjectStore
from velib.agent import tables
from velib.forecast.jobs import backfill, load_backfill
from velib.forecast.model import timestral

LABEL = "hourly-backfill-test"
PREFIX = "fb/"
CLOCKS = HISTORY[-3:]
STATIONS = (ODEON, BASTILLE)
# Per station and clock: all three targets at all 21 knots, for 3 steps.
PER_STATION_CLOCK = 3 * 3 * 21
BOTH_GROUPS = frozenset({"dev", "rest"})


async def no_pause() -> None:
    """Skip the pause between clocks."""


def jobs_for(clocks: list[datetime.datetime]) -> list[backfill.Job]:
    """Both groups' calls at `clocks`: Odéon is the development set, Bastille the rest."""
    return [
        backfill.Job(group, (station,), clock)
        for clock in clocks
        for group, station in (("dev", ODEON), ("rest", BASTILLE))
    ]


async def make_files(
    session_factory: SessionFactory, store: MemoryObjectStore, jobs: list[backfill.Job]
) -> None:
    """The files and manifest the back-fill would write for `jobs`."""
    await backfill.save_manifest(
        store,
        PREFIX,
        {
            **backfill.settings(list(STATIONS)),
            "development_set": 1,
            "created_at": "then",
            "repo_commit": "abc",
        },
    )
    await backfill.run_jobs(session_factory, FakeModel(), jobs, store, PREFIX)


async def load(
    session_factory: SessionFactory,
    store: MemoryObjectStore,
    label: str = LABEL,
    groups: frozenset[str] = BOTH_GROUPS,
) -> dict[str, int]:
    """Run the loader over the test files, for both groups unless told otherwise."""
    return await load_backfill.load(
        session_factory, store, label, prefix=PREFIX, groups=groups, pause=no_pause
    )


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


async def test_each_clock_becomes_one_replay_run_with_every_target_at_21_knots(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    await make_files(session_factory, store, jobs_for(list(CLOCKS)))

    result = await load(session_factory, store)

    per_clock = 2 * PER_STATION_CLOCK
    assert result == {
        "loaded": 3,
        "already_there": 0,
        "not_whole_yet": 0,
        "refused": 0,
        "rows": 3 * per_clock,
    }
    assert load_backfill.expected_rows(3, 2) == 3 * per_clock
    async with session_factory() as session:
        runs = (await session.scalars(sqlalchemy.select(tables.ForecastRun))).all()
        pairs = await session.execute(
            sqlalchemy.select(tables.Forecast.target, tables.Forecast.level).distinct()
        )
        steps = await session.execute(
            sqlalchemy.select(
                sqlalchemy.func.min(tables.Forecast.hours_ahead),
                sqlalchemy.func.max(tables.Forecast.hours_ahead),
                sqlalchemy.func.count(sqlalchemy.distinct(tables.Forecast.run_kind)),
            )
        )
        returns = await session.scalar(
            sqlalchemy.select(tables.Forecast).where(
                tables.Forecast.as_of == CLOCKS[0],
                tables.Forecast.station_id == BASTILLE,
                tables.Forecast.target == "returns",
                tables.Forecast.hours_ahead == 3,
                tables.Forecast.level == tables.MIDDLE,
            )
        )
    levels: dict[str, list] = {}
    for target, level in pairs:
        levels.setdefault(str(target), []).append(level)
    assert sorted(run.as_of for run in runs) == list(CLOCKS)
    assert {(run.run_kind, run.label, run.status) for run in runs} == {
        (tables.RunKind.REPLAY, LABEL, tables.ForecastRunStatus.OK)
    }
    assert all(run.settings["hours_ahead_loaded"] == 3 for run in runs)
    assert sorted(levels["bikes_available"]) == list(tables.KNOTS)
    # The anomaly trigger reads the flows' tails, 0.01 and 0.99, too.
    assert sorted(levels["pickups"]) == list(tables.KNOTS)
    assert sorted(levels["returns"]) == list(tables.KNOTS)
    assert tuple(steps.one()) == (1, 3, 1)
    assert returns is not None
    assert returns.target_ts == CLOCKS[0] + datetime.timedelta(hours=3)
    # FakeModel's value for series 0 (Bastille alone in its call), variate 1 (returns),
    # step index 2, level 0.5.
    assert returns.value == 100 + 2 + 0.5


async def test_the_development_set_alone_loads_without_waiting_for_the_rest(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    # Clock 0 has only Odéon's file (the development set); clock 1 has both.
    await make_files(
        session_factory,
        store,
        [backfill.Job("dev", (ODEON,), CLOCKS[0]), *jobs_for([CLOCKS[1]])],
    )

    result = await load(session_factory, store, groups=frozenset({"dev"}))

    assert result == {
        "loaded": 2,
        "already_there": 0,
        "not_whole_yet": 0,
        "refused": 0,
        "rows": 2 * PER_STATION_CLOCK,
    }
    async with session_factory() as session:
        stations = await session.scalars(sqlalchemy.select(tables.Forecast.station_id).distinct())
        runs = (await session.scalars(sqlalchemy.select(tables.ForecastRun))).all()
    assert list(stations) == [ODEON]
    assert {run.settings["stations"] for run in runs} == {1}
    assert {tuple(run.settings["groups"]) for run in runs} == {("dev",)}
    # The back-filled runs came from a 24-hour ask, the live ones from a 3-hour ask.
    assert {run.settings["asked_steps"] for run in runs} == {backfill.ASKED_STEPS}


async def test_a_development_load_ignores_a_rest_file_whose_timing_is_not_written_yet(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    await make_files(session_factory, store, jobs_for([CLOCKS[0]]))
    rest = PREFIX + backfill.Job("rest", (BASTILLE,), CLOCKS[0]).name
    del store.objects[load_backfill.timing_name(rest)]

    result = await load(session_factory, store, groups=frozenset({"dev"}))

    assert (result["loaded"], result["not_whole_yet"], result["refused"]) == (1, 0, 0)


@pytest.mark.parametrize("groups", [frozenset(), frozenset({"rset"})])
async def test_groups_outside_dev_and_rest_are_refused(groups: frozenset[str]) -> None:
    with pytest.raises(ValueError, match="groups"):
        await load_backfill.load(
            sqlalchemy.ext.asyncio.async_sessionmaker(), MemoryObjectStore(), LABEL, groups=groups
        )


def test_the_command_refuses_an_unknown_group() -> None:
    with pytest.raises(SystemExit) as stopped:
        load_backfill.main(["--files", "x", "--label", LABEL, "--groups", "rset"])
    assert stopped.value.code == 2


async def test_loading_again_writes_nothing_and_a_new_clock_is_added_alone(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    await make_files(session_factory, store, jobs_for(list(CLOCKS[:2])))
    await load(session_factory, store)
    before = await counts(session_factory)

    again = await load(session_factory, store)

    assert again == {"loaded": 0, "already_there": 2, "not_whole_yet": 0, "refused": 0, "rows": 0}
    assert await counts(session_factory) == before
    await backfill.run_jobs(session_factory, FakeModel(), jobs_for([CLOCKS[2]]), store, PREFIX)
    more = await load(session_factory, store)
    assert more["loaded"] == 1
    assert more["already_there"] == 2
    assert await counts(session_factory) == (3, before[1] * 3 // 2)


async def test_a_clock_with_only_the_development_file_waits_for_the_rest(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    await make_files(session_factory, store, [backfill.Job("dev", (ODEON,), CLOCKS[0])])

    waiting = await load(session_factory, store)

    assert waiting == {"loaded": 0, "already_there": 0, "not_whole_yet": 1, "refused": 0, "rows": 0}
    assert await counts(session_factory) == (0, 0)
    await backfill.run_jobs(
        session_factory, FakeModel(), [backfill.Job("rest", (BASTILLE,), CLOCKS[0])], store, PREFIX
    )
    whole = await load(session_factory, store)
    assert whole["loaded"] == 1
    async with session_factory() as session:
        stations = await session.scalars(sqlalchemy.select(tables.Forecast.station_id).distinct())
        assert sorted(stations) == sorted(STATIONS)


async def test_another_label_loads_the_same_clocks_as_separate_runs(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    await make_files(session_factory, store, jobs_for([CLOCKS[0]]))

    await load(session_factory, store)
    await load(session_factory, store, "another")

    assert (await counts(session_factory))[0] == 2
    assert load_backfill.run_id(LABEL, CLOCKS[0]) != load_backfill.run_id("another", CLOCKS[0])


async def test_a_bad_clock_is_refused_alone_and_the_later_clocks_still_load(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    # At the first clock the "rest" file forecasts Odéon again instead of Bastille.
    await make_files(
        session_factory,
        store,
        [
            backfill.Job("dev", (ODEON,), CLOCKS[0]),
            backfill.Job("rest", (ODEON,), CLOCKS[0]),
            *jobs_for([CLOCKS[1]]),
        ],
    )

    result = await load(session_factory, store)

    assert result == {
        "loaded": 1,
        "already_there": 0,
        "not_whole_yet": 0,
        "refused": 1,
        "rows": 2 * PER_STATION_CLOCK,
    }
    async with session_factory() as session:
        runs = await session.scalars(sqlalchemy.select(tables.ForecastRun.as_of))
        assert list(runs) == [CLOCKS[1]]


def off_knot(store: MemoryObjectStore, name: str) -> None:
    """Move one level of the file `name` a hair off its knot."""
    table = pyarrow.parquet.read_table(io.BytesIO(store.objects[name]))
    levels = table.column("level").to_pylist()
    levels[0] += 1e-9
    table = table.set_column(
        table.schema.get_field_index("level"), "level", pyarrow.array(levels, pyarrow.float64())
    )
    buffer = io.BytesIO()
    pyarrow.parquet.write_table(table, buffer)
    store.objects[name] = buffer.getvalue()


@pytest.mark.parametrize("damage", ["off_knot", "empty_timing", "unreadable_timing"])
async def test_a_damaged_clock_is_refused_and_the_next_clock_still_loads(
    session_factory: SessionFactory, damage: str
) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    await make_files(session_factory, store, jobs_for(list(CLOCKS[:2])))
    dev = PREFIX + backfill.Job("dev", (ODEON,), CLOCKS[0]).name
    if damage == "off_knot":
        off_knot(store, dev)
    else:
        damaged = b"{}" if damage == "empty_timing" else b"not json"
        store.objects[load_backfill.timing_name(dev)] = damaged

    result = await load(session_factory, store)

    assert (result["refused"], result["loaded"]) == (1, 1)
    async with session_factory() as session:
        runs = await session.scalars(sqlalchemy.select(tables.ForecastRun.as_of))
        assert list(runs) == [CLOCKS[1]]


async def test_names_under_runs_that_are_not_forecast_files_never_hold_a_clock_back(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    await make_files(session_factory, store, jobs_for([CLOCKS[0]]))
    dev = PREFIX + backfill.Job("dev", (ODEON,), CLOCKS[0]).name
    for stray in (
        dev.replace("_dev.parquet", "_dev (1).parquet"),
        dev.replace(".parquet", ".json"),
    ):
        store.objects[stray] = b"stray"

    result = await load(session_factory, store)

    assert (result["loaded"], result["not_whole_yet"], result["refused"]) == (1, 0, 0)


@pytest.mark.parametrize("bad", [False, True])
async def test_the_command_exits_1_when_a_clock_was_refused(
    session_factory: SessionFactory,
    database_url: str,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    bad: bool,
) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    await make_files(session_factory, store, jobs_for([CLOCKS[0]]))
    if bad:
        off_knot(store, PREFIX + backfill.Job("dev", (ODEON,), CLOCKS[0]).name)
    for name, data in store.objects.items():
        path = tmp_path / name.removeprefix(PREFIX)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    monkeypatch.setenv("LOADER_TEST_URL", database_url)
    command = ["--database-url-env", "LOADER_TEST_URL", "--files", str(tmp_path)]

    code = await asyncio.to_thread(load_backfill.main, [*command, "--label", LABEL, "--pause", "0"])

    assert code == (1 if bad else 0)
    if not bad:
        # With no --groups, the command loads the development set (Odéon) only.
        async with session_factory() as session:
            stations = await session.scalars(
                sqlalchemy.select(tables.Forecast.station_id).distinct()
            )
            assert list(stations) == [ODEON]


async def test_a_file_holding_another_clock_is_refused(session_factory: SessionFactory) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    await make_files(session_factory, store, jobs_for([CLOCKS[0]]))
    # The file named for the first clock now holds the second clock's forecasts.
    other = MemoryObjectStore()
    await backfill.run_jobs(session_factory, FakeModel(), jobs_for([CLOCKS[1]]), other)
    dev = backfill.Job("dev", (ODEON,), CLOCKS[0]).name
    store.objects[PREFIX + dev] = other.objects[backfill.Job("dev", (ODEON,), CLOCKS[1]).name]

    result = await load(session_factory, store)

    assert (result["refused"], result["loaded"]) == (1, 0)
    assert await counts(session_factory) == (0, 0)


async def test_a_forecast_file_without_its_timing_waits_and_strays_are_left_out(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    await make_files(session_factory, store, jobs_for([CLOCKS[0]]))
    rest = PREFIX + backfill.Job("rest", (BASTILLE,), CLOCKS[0]).name
    del store.objects[load_backfill.timing_name(rest)]
    store.objects[PREFIX + "runs/2026-12-12/notes.txt"] = b"stray"

    result = await load(session_factory, store)

    assert result["not_whole_yet"] == 1
    assert await counts(session_factory) == (0, 0)


async def test_every_forecast_row_is_a_timestral_replay(session_factory: SessionFactory) -> None:
    await seed(session_factory)
    store = MemoryObjectStore()
    await make_files(session_factory, store, jobs_for([CLOCKS[0]]))

    await load(session_factory, store)

    async with session_factory() as session:
        kinds = await session.execute(
            sqlalchemy.select(tables.Forecast.run_kind, tables.Forecast.source).distinct()
        )
        assert [tuple(row) for row in kinds] == [(tables.RunKind.REPLAY, tables.Source.TIMESTRAL)]


class KilledAfterOneWrite(MemoryObjectStore):
    """A bucket whose worker is killed between a call's two writes, then restarted."""

    def __init__(self) -> None:
        super().__init__()
        self.writes = 0
        self.armed = False

    async def create(self, name: str, data: bytes) -> bool:
        """Save, but die on the second write after `armed` is set."""
        if self.armed:
            self.writes += 1
            if self.writes == 2:
                self.armed = False
                raise RuntimeError("killed")
        return await super().create(name, data)


async def test_a_worker_killed_between_a_calls_two_writes_still_leaves_a_loadable_clock(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    store = KilledAfterOneWrite()
    await make_files(session_factory, store, jobs_for([CLOCKS[0]])[:1])
    rest = jobs_for([CLOCKS[0]])[1:]
    store.armed = True
    with pytest.raises(RuntimeError, match="killed"):
        await backfill.run_jobs(session_factory, FakeModel(), rest, store, PREFIX)

    await backfill.run_jobs(session_factory, FakeModel(), rest, store, PREFIX)  # the restart
    result = await load(session_factory, store)

    assert (result["loaded"], result["refused"], result["not_whole_yet"]) == (1, 0, 0)


async def test_a_step_beyond_the_files_is_refused() -> None:
    with pytest.raises(ValueError, match="max_step"):
        await load_backfill.load(
            sqlalchemy.ext.asyncio.async_sessionmaker(), MemoryObjectStore(), LABEL, max_step=4
        )


def test_the_live_load_keeps_every_knot_of_every_target() -> None:
    assert set(load_backfill.KEPT_LEVELS) == set(timestral.Target)
    assert all(levels == tables.KNOTS for levels in load_backfill.KEPT_LEVELS.values())
    assert load_backfill.per_station_clock() == PER_STATION_CLOCK == 189
    assert load_backfill.per_station_clock(1) == 63
