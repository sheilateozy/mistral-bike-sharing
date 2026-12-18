"""The live tab shows the whole assignment week: the live set plus the past sets run afterwards.

The scene's live set has one hour, 4 Dec 08:00 UTC (running), and a live run of station A
at 07:00. Here two past sets are added, as the week's earlier hours are saved:

- `past-2026-12-03`: one hour, 3 Dec 09:00 UTC, ok. A day with no live hour.
- `past-2026-12-04`: 06:00 UTC (ok, A ran and added 4 bikes) and 08:00 UTC (ok): the
  live set ran 08:00 too, so on the live tab the live hour wins there.
"""

import datetime
import uuid
from collections.abc import AsyncIterator
from typing import Any

import fastapi.testclient
import pytest
import sqlalchemy.ext.asyncio

from tests.support.agent_rows import SessionFactory, save, utc
from tests.web import scene
from tests.web.test_api import _client, _eval, _get, _save_evals, _station
from tests.web.test_scores_view import _accuracy
from velib.agent.tables import AgentHour, AgentRun, StationDecision
from velib.evals.saving.evals_table import Eval
from velib.web.config import WebSettings

PAST_DAY_ONE = "past-2026-12-03"
PAST_DAY_TWO = "past-2026-12-04"
PAST_06_ID = uuid.UUID(int=501)
PAST_08_ID = uuid.UUID(int=502)
PAST_DAY_ONE_ID = uuid.UUID(int=503)
RUN_PAST = uuid.UUID(int=511)
SIX = utc(12, 4, 6)


async def _build_past(session_factory: SessionFactory) -> None:
    """Save the two past sets beside the scene."""
    past = {"forecast_run_id": None}
    await save(
        session_factory,
        AgentHour,
        [
            scene._hour(PAST_06_ID, SIX, label=PAST_DAY_TWO, **past),
            scene._hour(PAST_08_ID, scene.CLOCK, label=PAST_DAY_TWO, **past),
            scene._hour(PAST_DAY_ONE_ID, utc(12, 3, 9), label=PAST_DAY_ONE, **past),
        ],
    )
    await save(
        session_factory,
        AgentRun,
        [scene._agent_run(RUN_PAST, scene.A, label=PAST_DAY_TWO, clock=SIX)],
    )
    await save(
        session_factory,
        StationDecision,
        [scene._decision(scene.A, RUN_PAST, hour_id=PAST_06_ID, clock=SIX, deadline_ts=SIX)],
    )


@pytest.fixture
async def week(
    database_url: str, session_factory: SessionFactory
) -> AsyncIterator[fastapi.testclient.TestClient]:
    """The scene and the past sets, offered as both sources on one database."""
    await scene.build(session_factory)
    await _build_past(session_factory)
    settings = WebSettings(
        _env_file=None,
        sources=["development", "live"],
        development_database_url=database_url,
        live_database_url=database_url,
    )
    with _client(settings, utc(12, 4, 12, 20)) as test_client:
        yield test_client


@pytest.fixture
async def evals(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> AsyncIterator[sqlalchemy.ext.asyncio.AsyncEngine]:
    """The engine, with agent.evals emptied again afterwards."""
    try:
        yield engine
    finally:
        async with engine.begin() as connection:
            await connection.execute(sqlalchemy.delete(Eval))


def test_the_live_set_holds_the_past_hours_and_the_live_hour_wins_a_clock_run_both_ways(
    week: fastapi.testclient.TestClient,
) -> None:
    (live,) = _get(week, "/api/sources/live/overview")["run_sets"]
    assert (live["run_kind"], live["label"]) == ("live", None)
    assert live["hours"] == [
        {"clock": "2026-12-03T09:00:00Z", "state": "ok", "run_kind": "replay"},
        {"clock": "2026-12-04T06:00:00Z", "state": "ok", "run_kind": "replay"},
        {"clock": "2026-12-04T08:00:00Z", "state": "running", "run_kind": "live"},
    ]
    assert (live["first_clock"], live["last_clock"]) == (
        "2026-12-03T09:00:00Z",
        "2026-12-04T12:00:00Z",
    )
    # The live run of A, and the past run of A.
    assert live["station_runs"] == 2
    assert live["prompt_versions"] == ["station-test.1"]


async def test_two_past_sets_on_one_clock_show_the_lowest_label_in_overview_and_hour_alike(
    week: fastapi.testclient.TestClient, session_factory: SessionFactory
) -> None:
    """A second past set, labelled lower, also has 06:00, missed. Both views pick it."""
    await save(
        session_factory,
        AgentHour,
        [
            scene._hour(
                uuid.UUID(int=504),
                SIX,
                label="past-2026-12-03-again",
                status="missed",
                why="No forecast.",
                forecast_run_id=None,
                finished_at=None,
            )
        ],
    )
    (live,) = _get(week, "/api/sources/live/overview")["run_sets"]
    six = next(mark for mark in live["hours"] if mark["clock"] == "2026-12-04T06:00:00Z")
    hour = _get(week, "/api/sources/live/hours/2026-12-04T06:00:00Z")
    assert (six["state"], hour["state"], hour["label"]) == (
        "missed",
        "missed",
        "past-2026-12-03-again",
    )


def test_development_neither_lists_nor_opens_a_past_set(
    week: fastapi.testclient.TestClient,
) -> None:
    development = _get(week, "/api/sources/development/overview")["run_sets"]
    assert [run_set["label"] for run_set in development] == [scene.LABEL, scene.OLDER_LABEL]
    assert {mark["run_kind"] for run_set in development for mark in run_set["hours"]} == {"replay"}
    past_hour = f"/api/sources/development/hours/2026-12-04T06:00:00Z?label={PAST_DAY_TWO}"
    assert week.get(past_hour).status_code == 404
    assert week.get(f"/api/sources/development/runs/{RUN_PAST}").status_code == 404
    for route in ("scores", "day-saves"):
        path = f"/api/sources/development/{route}?label={scene.LABEL}&label={PAST_DAY_ONE}"
        assert week.get(path).status_code == 404


async def test_a_past_hour_wins_a_clock_the_live_job_only_marked_as_missed(
    week: fastapi.testclient.TestClient, session_factory: SessionFactory
) -> None:
    # The live job got no machine at 06:00, and the next hour's job marked it missed.
    missed = scene._hour(
        uuid.UUID(int=504),
        SIX,
        run_kind="live",
        label=None,
        status="missed",
        why="The job never ran for this hour.",
        forecast_run_id=None,
    )
    await save(session_factory, AgentHour, [missed])
    (live,) = _get(week, "/api/sources/live/overview")["run_sets"]
    assert live["hours"][1] == {
        "clock": "2026-12-04T06:00:00Z",
        "state": "ok",
        "run_kind": "replay",
    }
    hour = _get(week, "/api/sources/live/hours/2026-12-04T06:00:00Z")
    assert (hour["state"], hour["run_kind"], hour["label"]) == ("ok", "replay", PAST_DAY_TWO)
    assert _station(hour, scene.A)["decision"]["agent_run_id"] == str(RUN_PAST)


def test_a_live_tab_hour_is_the_live_one_if_saved_else_the_past_one_as_it_ran(
    week: fastapi.testclient.TestClient,
) -> None:
    past = _get(week, "/api/sources/live/hours/2026-12-04T06:00:00Z")
    assert (past["state"], past["run_kind"], past["label"]) == ("ok", "replay", PAST_DAY_TWO)
    assert _station(past, scene.A)["decision"]["agent_run_id"] == str(RUN_PAST)
    live = _get(week, "/api/sources/live/hours/2026-12-04T08:00:00Z")
    assert (live["state"], live["run_kind"], live["label"]) == ("running", "live", None)
    nothing = _get(week, "/api/sources/live/hours/2026-12-04T07:00:00Z")
    assert (nothing["state"], nothing["run_kind"], nothing["label"]) == ("no_record", "live", None)
    # The live tab still takes no label.
    labelled = f"/api/sources/live/hours/2026-12-04T06:00:00Z?label={PAST_DAY_TWO}"
    assert week.get(labelled).status_code == 404


def test_the_live_tab_opens_a_past_run_as_it_ran_and_steps_on_to_the_live_one(
    week: fastapi.testclient.TestClient,
) -> None:
    trace = _get(week, f"/api/sources/live/runs/{RUN_PAST}")
    assert (trace["run_kind"], trace["label"]) == ("replay", PAST_DAY_TWO)
    assert (trace["previous_run"], trace["next_run"]) == (None, str(scene.RUN_A_LIVE))
    live = _get(week, f"/api/sources/live/runs/{scene.RUN_A_LIVE}")
    assert live["previous_run"] == str(RUN_PAST)
    # A replay that isn't a past set stays off the live tab.
    assert week.get(f"/api/sources/live/runs/{scene.RUN_A}").status_code == 404


def _so_far(value: str, clock: datetime.datetime, label: str | None) -> dict[str, Any]:
    """A day_saves_so_far row of the live set (no label) or of past set `label`."""
    kind = "live" if label is None else "replay"
    return _eval("day_saves_so_far", value, clock=clock, run_kind=kind, label=label)


async def test_a_day_with_a_past_set_takes_its_running_total_from_the_past_rows_only(
    week: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    """4 Dec has a past set and a live hour: the past set's joint total counts, and a live
    total that day is never shown. 5 Dec has no past set: its live total counts."""
    await _save_evals(
        evals,
        [
            _so_far("3", SIX, PAST_DAY_TWO),
            _so_far("9", scene.CLOCK, PAST_DAY_TWO),
            _so_far("5", scene.CLOCK, None),
            _so_far("7", utc(12, 4, 11), None),
            _so_far("4", utc(12, 5, 8), None),
            _so_far("2", utc(12, 3, 9), PAST_DAY_ONE),
        ],
    )

    def total(clock: str) -> float | None:
        return _get(week, f"/api/sources/live/hours/{clock}")["day_saves_so_far"]

    assert total("2026-12-04T06:00:00Z") == 3
    assert total("2026-12-04T08:00:00Z") == 9
    assert total("2026-12-04T11:00:00Z") is None
    assert total("2026-12-05T08:00:00Z") == 4
    assert total("2026-12-03T09:00:00Z") == 2


def _day(day: str, value: str, label: str | None) -> dict[str, Any]:
    """A day_saves row of the live set (no label) or of past set `label`."""
    kind = "live" if label is None else "replay"
    return _eval(
        "day_saves",
        value,
        paris_day=datetime.date.fromisoformat(day),
        run_kind=kind,
        label=label,
        details={"no_move": 100.0, "hours": 24, "unscored_hours": 0},
    )


async def test_the_live_week_s_scores_cover_the_past_and_live_rows_counting_each_day_once(
    week: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    def forecast(first: str, last: str, days: int, **changed: object) -> dict[str, Any]:
        return _eval(
            "forecast_accuracy", None, details=_accuracy(5.0, days, first, last), **changed
        )

    await _save_evals(
        evals,
        [
            _day("2026-12-03", "2", PAST_DAY_ONE),
            _day("2026-12-04", "9", PAST_DAY_TWO),
            _day("2026-12-04", "50", None),
            _day("2026-12-05", "4", None),
            # A replay set that isn't a past one: never on the live tab.
            _day("2026-12-05", "300", scene.LABEL),
            forecast("2026-12-04", "2026-12-05", 2, run_kind="live", label=None),
            # The live row already holds 4 December's forecasts: the past set's would count twice.
            forecast("2026-12-04", "2026-12-04", 1, label=PAST_DAY_TWO),
            forecast("2026-12-03", "2026-12-03", 1, label=PAST_DAY_ONE),
        ],
    )
    days = _get(week, "/api/sources/live/day-saves")
    assert days == [
        {"paris_day": "2026-12-03", "agent": 2},
        {"paris_day": "2026-12-04", "agent": 9},
        {"paris_day": "2026-12-05", "agent": 4},
    ]
    scores = _get(week, "/api/sources/live/scores")
    assert (scores["saves"]["agent"], scores["updated_to"]) == (15, "2026-12-05")
    assert (
        scores["forecast"]["days"],
        scores["forecast"]["first_day"],
        scores["forecast"]["last_day"],
    ) == (3, "2026-12-03", "2026-12-05")
