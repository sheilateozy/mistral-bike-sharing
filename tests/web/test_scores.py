"""agent.evals on the page, end to end: the Scores view's rows of one run set, and the
judges' marks on an hour's cards and on a run's trace."""

import datetime
import decimal
from collections.abc import AsyncIterator
from typing import Any

import fastapi.testclient
import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.agent_rows import SessionFactory, utc
from tests.web import scene
from tests.web.test_api import UNREACHABLE, _client
from velib.agent.evals.table import Eval
from velib.web import scores as scores_read
from velib.web.config import WebSettings

PATH = f"/api/sources/development/scores?label={scene.LABEL}"
A, B, C, D, E = scene.STATIONS[:5]
DAY_ONE = datetime.date(2026, 12, 4)
DAY_TWO = datetime.date(2026, 12, 5)


@pytest.fixture
async def client(
    database_url: str, session_factory: SessionFactory
) -> AsyncIterator[fastapi.testclient.TestClient]:
    """The app on the scene as the development source."""
    await scene.build(session_factory)
    settings = WebSettings(
        _env_file=None,
        sources=["development", "live"],
        development_database_url=database_url,
        live_database_url=UNREACHABLE,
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


def _row(metric: str, value: str | None, details: dict[str, Any], **changed: object) -> dict:
    """One agent.evals row of the trial replay set."""
    return {
        "metric": metric,
        "agent_run_id": None,
        "run_kind": "replay",
        "label": scene.LABEL,
        "paris_day": None,
        "clock": None,
        "value": None if value is None else decimal.Decimal(value),
        "details": details,
        "judged_by": None,
        "created_at": utc(12, 6, 12),
    } | changed


def _day(
    day: datetime.date, agent: str, code: float, stations: list[dict], **changed: object
) -> dict:
    """A day_saves row with the spec's fields."""
    details = {
        "code": code,
        "no_move": 900.0,
        "stations": stations,
        "hours": 24,
        "unscored_hours": 0,
    }
    return _row("day_saves", agent, details, paris_day=day, **changed)


def _station(station_id: int, agent: float, code: float) -> dict:
    """One station of a day_saves row."""
    return {"station_id": station_id, "name": f"Station {station_id}", "agent": agent, "code": code}


async def _save(engine: sqlalchemy.ext.asyncio.AsyncEngine, rows: list[dict]) -> None:
    """Save `rows` to agent.evals."""
    async with engine.begin() as connection:
        await connection.execute(sqlalchemy.insert(Eval), rows)


def _scores(client: fastapi.testclient.TestClient, path: str = PATH) -> dict[str, Any]:
    """The Scores view of `path`, which must answer."""
    response = client.get(path)
    assert response.status_code == 200, response.text
    return response.json()


def test_a_set_with_no_score_rows_shows_no_part(
    client: fastapi.testclient.TestClient,
) -> None:
    scores = _scores(client)
    for part in ("saves", "sound", "grounded", "forecast"):
        assert part in scores
        assert scores[part] is None
    # Reports are judged on Sound alone now: nothing reads report_key.
    assert "reports" not in scores


async def test_riders_saved_come_from_the_day_rows_of_this_set_alone(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await _save(
        evals,
        [
            # A row's station list is not read; a missing name never drops the day.
            _day(DAY_ONE, "10", 6.0, [_station(A, 7, 5), _station(B, 3, 1) | {"name": None}]),
            _day(DAY_TWO, "-2", 4.0, [_station(A, -2, 3), _station(B, 0, 1)]),
            # Another set's day: never mixed in.
            _day(DAY_ONE, "500", 500.0, [_station(A, 500, 500)], label=scene.OLDER_LABEL),
        ],
    )
    saves = _scores(client)["saves"]
    assert saves["agent"] == 8
    assert saves["code"] == 10
    assert saves["days"] == [
        {"paris_day": "2026-12-04", "agent": 10, "code": 6},
        {"paris_day": "2026-12-05", "agent": -2, "code": 4},
    ]


async def test_the_period_row_gives_the_total_when_there_is_one(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await _save(
        evals,
        [
            _day(DAY_ONE, "10", 6.0, []),
            _row("period_saves", "11.5", {"code": 7.25, "days": 1, "low": None, "high": None}),
        ],
    )
    saves = _scores(client)["saves"]
    assert (saves["agent"], saves["code"]) == (11.5, 7.25)
    assert len(saves["days"]) == 1


async def test_sound_and_grounded_read_one_row_a_run_with_its_station_and_hour(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    claims_a = [
        {"text": "The station is full.", "labels": ["q1"], "supported": True, "why": "q1 shows it"},
        {"text": "A march at 14:00.", "labels": ["w2"], "supported": False, "why": "w2 says 11:00"},
    ]
    claims_b = [{"text": "Quiet morning.", "labels": [], "supported": True, "why": "context"}]
    await _save(
        evals,
        [
            _row(
                "trace_judge",
                "0",
                # The newer shape: the move and the reports judged apart.
                {
                    "move": {"verdict": "sound", "reasons": "Checks out [q1]."},
                    "reports": {"verdict": "not_sound", "reasons": "A march went unreported."},
                    "judge_prompt_version": "2",
                },
                agent_run_id=scene.RUN_A,
                clock=scene.CLOCK,
            ),
            _row(
                "trace_judge",
                "0",
                # The older shape: one verdict for the run, read as the move's.
                {
                    "verdict": "not_sound",
                    "reasons": "It skipped the forecast.",
                    "judge_prompt_version": "1",
                },
                agent_run_id=scene.RUN_B,
                clock=scene.CLOCK,
            ),
            _row(
                "grounding",
                "0.5",
                {"claims": claims_a},
                agent_run_id=scene.RUN_A,
                clock=scene.CLOCK,
            ),
            _row(
                "grounding", "1", {"claims": claims_b}, agent_run_id=scene.RUN_B, clock=scene.CLOCK
            ),
        ],
    )
    scores = _scores(client)
    # Hour order, then station order within an hour.
    assert sorted((A, B)) == [B, A]
    assert [(s["station_id"], s["move"], s["reports"]) for s in scores["sound"]] == [
        (B, {"sound": False, "reasons": "It skipped the forecast."}, None),
        (
            A,
            {"sound": True, "reasons": "Checks out [q1]."},
            {"sound": False, "reasons": "A march went unreported."},
        ),
    ]
    assert scores["sound"][1]["agent_run_id"] == str(scene.RUN_A)
    grounded = scores["grounded"]
    assert (grounded["supported"], grounded["claims"]) == (2, 3)
    assert grounded["failed"] == [
        {
            "agent_run_id": str(scene.RUN_A),
            "clock": "2026-12-04T08:00:00Z",
            "station_id": A,
            "text": "A march at 14:00.",
            "why": "w2 says 11:00",
        }
    ]


def _accuracy(bikes: float, days: int, first: str, last: str) -> dict:
    """A forecast_accuracy row's details: `bikes` 1 hour ahead, with fixed figures elsewhere."""

    def steps(*values: float | None) -> dict:
        return {
            str(step): {"timestral": 1.0, "averages": 1.1, "more_accurate": value}
            for step, value in enumerate(values, start=1)
        }

    return {
        "bikes": steps(bikes, 7.0, 9.4),
        "pickups": steps(11.0, None, 11.0),
        "returns": steps(-3.0, 12.1, 11.0),
        "days": days,
        "first_day": first,
        "last_day": last,
    }


async def test_a_set_shows_its_own_forecast_accuracy_and_no_other(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await _save(
        evals,
        [
            _row("forecast_accuracy", None, _accuracy(5.2, 1, "2026-12-04", "2026-12-04")),
            # The development days' row, another set's and live's: never this set's figure.
            _row(
                "forecast_accuracy",
                None,
                _accuracy(97.0, 22, "2026-11-20", "2026-12-11"),
                label="forecast-days 2026-11-20 to 2026-12-11",
                created_at=utc(12, 6, 13),
            ),
            _row(
                "forecast_accuracy",
                None,
                _accuracy(99.0, 1, "2026-12-03", "2026-12-03"),
                label=scene.OLDER_LABEL,
            ),
            _row(
                "forecast_accuracy",
                None,
                _accuracy(98.0, 7, "2026-12-12", "2026-12-18"),
                run_kind="live",
                label=None,
            ),
        ],
    )
    assert _scores(client)["forecast"] == {
        "days": 1,
        "first_day": "2026-12-04",
        "last_day": "2026-12-04",
        "rows": [
            {"series": "bikes", "more_accurate": [5.2, 7.0, 9.4]},
            {"series": "pickups", "more_accurate": [11.0, None, 11.0]},
            {"series": "returns", "more_accurate": [-3.0, 12.1, 11.0]},
        ],
    }


async def test_a_set_with_no_forecast_row_of_its_own_shows_none(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await _save(
        evals,
        [
            _row(
                "forecast_accuracy",
                None,
                _accuracy(97.0, 22, "2026-11-20", "2026-12-11"),
                label="forecast-days 2026-11-20 to 2026-12-11",
            ),
            _row(
                "forecast_accuracy",
                None,
                _accuracy(98.0, 7, "2026-12-12", "2026-12-18"),
                run_kind="live",
                label=None,
            ),
        ],
    )
    assert _scores(client)["forecast"] is None


async def test_a_forecast_row_without_its_days_still_shows(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    details = _accuracy(5.2, 1, "", "")
    del details["first_day"], details["last_day"]
    await _save(evals, [_row("forecast_accuracy", None, details)])
    forecast = _scores(client)["forecast"]
    assert (forecast["first_day"], forecast["last_day"], forecast["days"]) == (None, None, 1)


async def test_a_row_with_another_shape_is_left_out_not_a_failure(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await _save(
        evals,
        [
            _row("day_saves", "10", {"code": "not a number"}, paris_day=DAY_ONE),
            _row("forecast_accuracy", None, {"bikes": "?"}),
            _row("trace_judge", "1", {}, agent_run_id=scene.RUN_A),
            _row(
                "trace_judge",
                "1",
                {"move": {"verdict": "maybe", "reasons": "?"}},
                agent_run_id=scene.RUN_B,
            ),
        ],
    )
    scores = _scores(client)
    assert scores["saves"] is None
    assert scores["forecast"] is None
    assert scores["sound"] is None


async def test_a_day_keeps_only_its_own_rows_and_the_finished_days_are_listed(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    def judge(run: object, clock: datetime.datetime) -> dict:
        details = {"verdict": "sound", "reasons": "Fine.", "judge_prompt_version": "1"}
        return _row("trace_judge", "1", details, agent_run_id=run, clock=clock)

    await _save(
        evals,
        [
            _day(DAY_ONE, "10", 6.0, []),
            _day(DAY_TWO, "-2", 4.0, []),
            _row("period_saves", "8", {"code": 10.0, "days": 2}),
            # 23:00 UTC on 3 December is midnight in Paris: 4 December, as the hour view says.
            judge(scene.RUN_A, utc(12, 3, 23)),
            judge(scene.RUN_B, utc(12, 5, 8)),
            _row("forecast_accuracy", None, _accuracy(5.2, 2, "2026-12-04", "2026-12-05")),
        ],
    )
    whole = _scores(client)
    assert whole["finished_days"] == ["2026-12-04", "2026-12-05"]
    assert (whole["day"], whole["saves"]["agent"], len(whole["sound"])) == (None, 8, 2)

    one = _scores(client, f"{PATH}&day=2026-12-04")
    assert one["day"] == "2026-12-04"
    assert one["finished_days"] == ["2026-12-04", "2026-12-05"]
    assert (one["saves"]["agent"], one["saves"]["code"]) == (10, 6)
    assert [s["agent_run_id"] for s in one["sound"]] == [str(scene.RUN_A)]
    # The box's sentence uses the day's own totals: 10 against 6.
    assert one["saves"]["result"] == "The agent saved 67% more riders than the forecast alone."
    assert whole["saves"]["result"] == "The forecast alone saved 25% more riders than the agent."
    # The forecast is the set's one figure: it shows whichever day is picked.
    assert one["forecast"] == whole["forecast"]

    # A day the agent saved fewer than none: no percentage, the bars alone.
    assert _scores(client, f"{PATH}&day=2026-12-05")["saves"]["result"] is None
    assert client.get(f"{PATH}&day=tomorrow").status_code == 422


async def test_the_live_week_s_rows_never_show_on_a_replay_set(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await _save(
        evals,
        [
            _day(DAY_ONE, "500", 500.0, [], run_kind="live", label=None),
            # A live row wrongly given a replay set's label is still live.
            _day(DAY_TWO, "500", 500.0, [], run_kind="live"),
        ],
    )
    assert _scores(client)["saves"] is None


@pytest.fixture
async def both_weeks(
    database_url: str, session_factory: SessionFactory
) -> AsyncIterator[fastapi.testclient.TestClient]:
    """The app with the scene offered as both weeks."""
    await scene.build(session_factory)
    settings = WebSettings(
        _env_file=None,
        sources=["development", "live"],
        development_database_url=database_url,
        live_database_url=database_url,
    )
    with _client(settings, utc(12, 4, 12, 20)) as test_client:
        yield test_client


def test_live_takes_no_label(both_weeks: fastapi.testclient.TestClient) -> None:
    assert both_weeks.get("/api/sources/live/scores?label=trial").status_code == 404
    scores = _scores(both_weeks, "/api/sources/live/scores")
    assert (scores["run_kind"], scores["label"], scores["saves"]) == ("live", None, None)


def test_live_takes_no_label_and_development_needs_one(
    client: fastapi.testclient.TestClient,
) -> None:
    assert client.get("/api/sources/development/scores").status_code == 404


async def test_a_judged_run_shows_its_verdicts_and_each_fact_on_its_bracket(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    claims = [
        {"text": "the station emptied last hour", "labels": ["context", "q1"], "supported": True},
        {"text": "the march is far away", "labels": ["w2"], "supported": False},
        {"text": "3 bikes never left", "labels": ["q1"], "supported": True},
    ]
    for claim in claims:
        claim["why"] = "Checked."
    await _save(
        evals,
        [
            _row(
                "trace_judge",
                "0",
                {
                    "move": {"verdict": "sound", "reasons": "It follows."},
                    "reports": {"verdict": "not_sound", "reasons": "The count is a guess."},
                },
                agent_run_id=scene.RUN_A,
            ),
            _row("grounding", "0.67", {"claims": claims}, agent_run_id=scene.RUN_A),
        ],
    )
    hour = client.get("/api/sources/development/hours/2026-12-04T08:00:00Z?label=trial").json()
    (card,) = [s for s in hour["stations"] if s["station_id"] == A]
    run = client.get(f"/api/sources/development/runs/{scene.RUN_A}").json()
    for decision in (card["decision"], run["decision"]):
        assert decision["move_verdict"] == {"sound": True, "reasons": "It follows."}
        assert decision["reports_verdict"] == {"sound": False, "reasons": "The count is a guess."}
        fact = [{k: c[k] for k in ("text", "supported", "why")} for c in claims]
        assert [p["facts"] for p in decision["reason"]] == [[fact[0]], [fact[1]], None]
        assert decision["reports"][0]["reason"][0]["facts"] == [fact[2]]


@pytest.mark.parametrize(
    ("metric", "details"),
    [
        ("grounding", {"claims": "not a list"}),
        ("grounding", {"claims": [{"text": "x", "labels": [], "supported": 5, "why": None}]}),
        ("trace_judge", {}),
        ("trace_judge", {"move": {"verdict": "maybe", "reasons": "?"}}),
    ],
)
async def test_an_odd_row_shows_no_marks_and_never_fails_a_route(
    client: fastapi.testclient.TestClient,
    evals: sqlalchemy.ext.asyncio.AsyncEngine,
    metric: str,
    details: dict[str, Any],
) -> None:
    await _save(evals, [_row(metric, "1", details, agent_run_id=scene.RUN_A)])
    hour = client.get("/api/sources/development/hours/2026-12-04T08:00:00Z?label=trial")
    run = client.get(f"/api/sources/development/runs/{scene.RUN_A}")
    assert (hour.status_code, run.status_code) == (200, 200)
    (card,) = [s for s in hour.json()["stations"] if s["station_id"] == A]
    for decision in (card["decision"], run.json()["decision"]):
        assert (decision["move_verdict"], decision["reports_verdict"]) == (None, None)
        assert all(p["facts"] is None for p in decision["reason"])


@pytest.mark.parametrize(
    ("agent", "forecast", "expected"),
    [
        (55.35, 52.35, "The agent saved 6% more riders than the forecast alone."),
        (52.35, 55.35, "The forecast alone saved 6% more riders than the agent."),
        # From the unrounded totals: 10.4 against 10.0 is 4%, though both round to 10.
        (10.4, 10.0, "The agent saved 4% more riders than the forecast alone."),
        # A gap that rounds to 0%, and an exact tie, read as a tie.
        (52.2, 52.0, "The agent saved as many riders as the forecast alone."),
        (52.0, 52.0, "The agent saved as many riders as the forecast alone."),
        # Half a percent rounds up.
        (100.5, 100.0, "The agent saved 1% more riders than the forecast alone."),
        # A total at zero or below: no share, the bars alone.
        (0.0, 5.0, None),
        (5.0, -1.0, None),
    ],
)
def test_the_box_says_who_saved_more_and_by_how_much(
    agent: float, forecast: float, expected: str | None
) -> None:
    assert scores_read.result(agent, forecast) == expected
