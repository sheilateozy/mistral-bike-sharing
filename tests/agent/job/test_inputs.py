"""The job's reads on a real database: the scene's stations come out on the right lists."""

import decimal

import sqlalchemy.ext.asyncio

from tests.agent.job import scene
from velib.agent.job.choosing import anomaly, needs
from velib.agent.job.gathering import inputs

HOUR = scene.HOUR


async def test_the_scene_gives_the_expected_lists(
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
) -> None:
    await scene.build(session_factory)
    async with session_factory() as session:
        run = await inputs.forecast_run(session, scene.CLOCK, live_only=False)
        assert run is not None
        assert await inputs.forecast_run(session, scene.CLOCK, live_only=True) is None
        levels = await inputs.forecast_levels(session, run.forecast_run_id, scene.STATIONS)
        rows = await inputs.hourly_rows(
            session, scene.STATIONS, [scene.CLOCK - back * HOUR for back in range(4)]
        )
        before = await inputs.forecast_run(session, scene.CLOCK - 3 * HOUR, live_only=False)
        earlier = await inputs.forecast_run(session, scene.CLOCK - 4 * HOUR, live_only=False)
        assert before is not None
        assert earlier is not None
        levels_3h = await inputs.forecast_levels(session, before.forecast_run_id, scene.STATIONS)
        levels_4h = await inputs.forecast_levels(session, earlier.forecast_run_id, scene.STATIONS)
        places = await inputs.station_places(session, scene.STATIONS)
        last_trip = await inputs.hours_since_last_trip(session, scene.STATIONS, scene.CLOCK)

    worked = [
        needs.work_out(
            inputs.station_now(station, rows.get((station, scene.CLOCK)), levels),
            threshold=decimal.Decimal("0.01"),
        )
        for station in scene.STATIONS
    ]
    listed = needs.need_list(worked, order="chance_times_riders")
    assert [need.station_id for need in listed] == [scene.FILLS, scene.BOTH]
    fills = listed[0]
    assert fills.direction == "remove_bikes"
    assert fills.bikes_needed == 6
    assert fills.by_when_step == 1
    assert listed[1].direction == "add_bikes"

    fired = {}
    for station in scene.STATIONS:
        now = anomaly.read(inputs.trigger_window(station, scene.CLOCK, rows, levels_3h))
        then = anomaly.read(inputs.trigger_window(station, scene.CLOCK - HOUR, rows, levels_4h))
        if (outcome := anomaly.outcome(now, before=then)) is not None:
            fired[station] = (now.kind, outcome)
    assert fired == {scene.SURGE: ("surge", "sent"), scene.BOTH: ("surge", "sent")}
    assert places[scene.FILLS] == inputs.Place(
        name="Fills Street", latitude=48.951, longitude=2.35, station_code="6022"
    )
    assert last_trip[scene.CALM] == 0
