"""The job's reads on a real database: the scene's stations come out on the right lists."""

import sqlalchemy.ext.asyncio

from tests.agent.job import scene
from velib.agent.job.choose_stations import abnormal_trips, riders_turned_away
from velib.agent.job.gather_facts import history, this_hour

HOUR = scene.HOUR


async def test_the_scene_gives_the_expected_lists(
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> None:
    await scene.build(session_factory)
    async with session_factory() as session:
        run = await this_hour.forecast_run(session, scene.CLOCK, live_only=False)
        assert run is not None
        assert await this_hour.forecast_run(session, scene.CLOCK, live_only=True) is None
        levels = await this_hour.forecast_levels(session, run.forecast_run_id, scene.STATIONS)
        rows = await this_hour.hourly_rows(
            session, scene.STATIONS, [scene.CLOCK - back * HOUR for back in range(4)]
        )
        before = await this_hour.forecast_run(session, scene.CLOCK - 3 * HOUR, live_only=False)
        earlier = await this_hour.forecast_run(session, scene.CLOCK - 4 * HOUR, live_only=False)
        assert before is not None
        assert earlier is not None
        levels_3h = await this_hour.forecast_levels(session, before.forecast_run_id, scene.STATIONS)
        levels_4h = await this_hour.forecast_levels(
            session, earlier.forecast_run_id, scene.STATIONS
        )
        places = await this_hour.station_places(session, scene.STATIONS)
        last_trip = await this_hour.hours_since_last_trip(session, scene.STATIONS, scene.CLOCK)

    worked = [
        riders_turned_away.work_out(
            this_hour.station_now(station, rows.get((station, scene.CLOCK)), levels),
        )
        for station in scene.STATIONS
    ]
    listed = riders_turned_away.need_list(worked, min_turned_away=1.0)
    assert [need.station_id for need in listed] == [scene.BOTH, scene.FILLS]
    assert listed[0].turned_away > listed[1].turned_away >= 1.0

    fired = {}
    for station in scene.STATIONS:
        now = abnormal_trips.read(this_hour.trigger_window(station, scene.CLOCK, rows, levels_3h))
        then = abnormal_trips.read(
            this_hour.trigger_window(station, scene.CLOCK - HOUR, rows, levels_4h)
        )
        if (outcome := abnormal_trips.outcome(now, before=then)) is not None:
            fired[station] = (now.kind, outcome)
    assert fired == {scene.SURGE: ("surge", "sent"), scene.BOTH: ("surge", "sent")}
    assert places[scene.FILLS] == this_hour.Place(
        name="Fills Street", latitude=48.951, longitude=2.35, station_code="6022"
    )
    assert last_trip[scene.CALM] == 0


async def test_usual_riders_seen_in_too_few_hours_are_not_known(
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> None:
    # Two days of history: each clock hour was seen at most three times.
    await scene.build(session_factory)
    async with session_factory() as session:
        seen = await history.usual_hours(session, scene.STATIONS, scene.CLOCK)
        sure = await history.usual_hours(session, scene.STATIONS, scene.CLOCK, at_least=5)
        twice = await history.usual_hours(session, scene.STATIONS, scene.CLOCK, at_least=2)
    assert seen.keys() == sure.keys()
    assert all(usual.pickups and usual.returns for usual in seen.values())
    assert {(usual.pickups, usual.returns) for usual in sure.values()} == {(None, None)}
    assert any(usual.pickups == seen[key].pickups for key, usual in twice.items())
