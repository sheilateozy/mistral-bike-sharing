"""agent.evals on the page, end to end: the Scores view's rows of one run set, and the
judges' marks on an hour's cards and on a run's trace."""

import datetime
import decimal
import uuid
from collections.abc import AsyncIterator
from typing import Any

import fastapi.testclient
import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.support.agent_rows import SessionFactory, utc
from tests.web import scene
from tests.web.test_api import UNREACHABLE, _client
from velib.agent import tables
from velib.agent.tables import Need
from velib.evals.saving.table import Eval
from velib.web import schemas
from velib.web import scores as scores_read
from velib.web.config import WebSettings

PATH = f"/api/sources/development/scores?label={scene.LABEL}"
A, B, C, D, E, F, G = scene.STATIONS[:7]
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
    for part in ("saves", "sound", "examples", "grounded", "forecast"):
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
            {"sound": True, "reasons": "Checks out."},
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
        # A row saved before the ranges were has none to show.
        "ranges": None,
    }


async def test_a_forecast_row_gives_each_forecasts_range_and_the_real_number(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    clock = "2026-12-04T08:00:00+00:00"
    ranges = {
        "bikes": [[A, clock, 3, 0.5, 1, 2, 2.5, 4, 6], [B, clock, 9, 1, 2, 3, 4, 5, 8]],
        "pickups": [[A, clock, 0, 0, 0, 0.1, 0.2, 1, 2]],
        "returns": [],
    }
    details = _accuracy(5.2, 1, "2026-12-04", "2026-12-04") | {"ranges": ranges}
    await _save(evals, [_row("forecast_accuracy", None, details)])
    shown = _scores(client)["forecast"]["ranges"]
    assert [series["series"] for series in shown] == ["bikes", "pickups", "returns"]
    at = "2026-12-04T08:00:00Z"
    assert shown[0]["hours"] == [
        {"station_id": A, "clock": at, "real": 3, "levels": [0.5, 1, 2, 2.5, 4, 6]},
        {"station_id": B, "clock": at, "real": 9, "levels": [1, 2, 3, 4, 5, 8]},
    ]
    assert [len(series["hours"]) for series in shown] == [2, 1, 0]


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


async def test_every_figure_is_the_whole_set_s_and_each_finished_day_is_listed(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    def judge(run: object, clock: datetime.datetime) -> dict:
        details = {"verdict": "sound", "reasons": "Fine.", "judge_prompt_version": "1"}
        return _row("trace_judge", "1", details, agent_run_id=run, clock=clock)

    await _save(
        evals,
        [
            _day(DAY_TWO, "-2", 4.0, []),
            _day(DAY_ONE, "10", 6.0, []),
            _row("period_saves", "8", {"code": 10.0, "days": 2}),
            judge(scene.RUN_A, utc(12, 3, 23)),
            judge(scene.RUN_B, utc(12, 5, 8)),
        ],
    )
    scores = _scores(client)
    # There is no choice of day: the view has no day of its own and lists no choices.
    assert "day" not in scores
    assert "finished_days" not in scores
    saves = scores["saves"]
    assert (saves["agent"], saves["code"], len(scores["sound"])) == (8, 10, 2)
    assert saves["result"] == "The forecast alone saves 25% more riders than the agent."
    # The daily chart's days, oldest first, a day below zero as it is.
    assert [(d["paris_day"], d["agent"], d["code"]) for d in saves["days"]] == [
        ("2026-12-04", 10, 6),
        ("2026-12-05", -2, 4),
    ]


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
        (55.35, 52.35, "The agent saves 6% more riders than the forecast alone."),
        (52.35, 55.35, "The forecast alone saves 6% more riders than the agent."),
        # From the unrounded totals: 10.4 against 10.0 is 4%, though both round to 10.
        (10.4, 10.0, "The agent saves 4% more riders than the forecast alone."),
        # A gap that rounds to 0%, and an exact tie, read as a tie.
        (52.2, 52.0, "The agent saves as many riders as the forecast alone."),
        (52.0, 52.0, "The agent saves as many riders as the forecast alone."),
        # Half a percent rounds up.
        (100.5, 100.0, "The agent saves 1% more riders than the forecast alone."),
        # A total at zero or below: no share, the bars alone.
        (0.0, 5.0, None),
        (5.0, -1.0, None),
    ],
)
def test_the_box_says_who_saved_more_and_by_how_much(
    agent: float, forecast: float, expected: str | None
) -> None:
    assert scores_read.result(agent, forecast) == expected


async def test_a_judged_run_says_what_it_decided_and_what_code_proposed(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    details = {
        "move": {"verdict": "sound", "reasons": "Fine."},
        "reports": {"verdict": "sound", "reasons": "Fine."},
    }
    async with evals.begin() as connection:
        await connection.execute(
            sqlalchemy.insert(Need),
            [
                # Code listed E in another hour of the set: not E's proposal at 08:00.
                scene._need(E, 1, hour_id=scene.MISSED_HOUR_ID, bikes_needed=9),
                # G had a need row at 08:00, but code didn't list it: no proposal either.
                scene._need(G, 1)
                | {"status": "no_reading", "rank": None, "direction": None, "bikes_needed": None},
            ],
        )
    await _save(
        evals,
        [
            _row("trace_judge", "1", details, agent_run_id=run)
            for run in (scene.RUN_A, scene.RUN_E, scene.RUN_G, scene.RUN_A_LATER)
        ],
    )
    scores = _scores(client)
    decided = {s["agent_run_id"]: s["decided"] for s in scores["sound"]}
    add = {"direction": "add_bikes", "by_when": "now"}
    # A kept code's move and filed a faulty-bikes report, which the page names by its title.
    assert decided[str(scene.RUN_A)] == {
        "decision": "keep",
        "move": add | {"bikes_needed": 4},
        "proposed": add | {"bikes_needed": 4},
        "reported": ["Faulty bikes"],
    }
    # E came for an anomaly, so code proposed nothing; it changed the move to 3 bikes.
    assert decided[str(scene.RUN_E)] == {
        "decision": "change",
        "move": add | {"bikes_needed": 3},
        "proposed": None,
        "reported": ["Unusual trips: Nothing found"],
    }
    assert decided[str(scene.RUN_G)]["proposed"] is None
    # A run with no decision, as when its hour ran again, counts in no figure.
    assert str(scene.RUN_A_LATER) not in decided
    # The route gives the examples. All three moves are sound: E's change first, then the
    # kept ones in station order.
    examples = scores["examples"]
    assert examples["move_sound"] == [str(scene.RUN_E), str(scene.RUN_G), str(scene.RUN_A)]
    assert examples["move_weak"] == []


def _judged(
    run: int,
    hour: int,
    station: int,
    *,
    move: bool = True,
    reports: bool = True,
    decision: str = "keep",
    reported: tuple[str, ...] = (),
) -> schemas.Judged:
    """A judged run for the example rule: its hour on 10 December, station and verdicts."""
    still = schemas.Move(direction=None, bikes_needed=0, by_when=None)
    return schemas.Judged(
        agent_run_id=uuid.UUID(int=run),
        clock=utc(12, 10, hour),
        station_id=station,
        move=schemas.Verdict(sound=move, reasons="."),
        reports=schemas.Verdict(sound=reports, reasons="."),
        decided=schemas.Decided(
            decision=tables.Decision(decision),
            move=still,
            proposed=still,
            reported=list(reported),
        ),
    )


def _ids(runs: list[uuid.UUID]) -> list[int]:
    return [run.int for run in runs]


def test_the_examples_put_decisions_that_did_something_first_newest_first_one_a_station() -> None:
    runs = [
        _judged(1, 10, 1, decision="change"),
        _judged(2, 11, 1, decision="change", reported=("Faulty bikes",)),
        _judged(3, 9, 2),
        _judged(4, 12, 3, reported=("Station fault",)),
        _judged(5, 8, 4, decision="change"),
        # Weak runs: one keeps, one changes, at the same hour; station order breaks the tie.
        _judged(6, 7, 6, move=False, reports=False),
        _judged(7, 7, 5, move=False, reports=False),
    ]
    examples = scores_read.examples(runs)
    # Changed moves first, newest first, then a kept one: station 1's older change waits.
    assert _ids(examples.move_sound) == [2, 5, 4]
    assert _ids(examples.move_weak) == [7, 6]
    # Filed reports first, newest first, then the newest that filed none.
    assert _ids(examples.reports_sound) == [4, 2, 3]
    assert _ids(examples.reports_weak) == [7, 6]


def test_a_station_repeats_only_when_no_other_is_left() -> None:
    runs = [
        _judged(1, 10, 1, decision="change"),
        _judged(2, 11, 1),
        _judged(3, 9, 1, decision="change"),
        _judged(4, 8, 1, decision="change"),
    ]
    examples = scores_read.examples(runs)
    # Both kinds exist, so two changes and the kept move, though all share one station.
    assert _ids(examples.move_sound) == [1, 3, 2]
    # Reports keep the old rule: none filed one, so the newest come first.
    assert _ids(examples.reports_sound) == [2, 1, 3]


def test_each_kind_is_listed_newest_first_whatever_order_it_was_picked_in() -> None:
    runs = [
        _judged(1, 11, 1, decision="change"),
        # Picked second, since the change already shows its station; still the newer of the two.
        _judged(2, 10, 1),
        _judged(3, 9, 2),
    ]
    assert _ids(scores_read.examples(runs).move_sound) == [1, 2, 3]


def test_each_part_is_picked_by_its_own_verdict_and_its_own_doing() -> None:
    runs = [
        # Newest, but it filed nothing and changed nothing.
        _judged(1, 12, 1, reports=False),
        # Older, at another station: it filed a report, so it comes first among reports.
        _judged(2, 9, 2, move=False, reports=False, reported=("Station fault",)),
    ]
    examples = scores_read.examples(runs)
    assert _ids(examples.reports_weak) == [2, 1]
    # The move's verdict alone splits the moves: run 2's move was weak, run 1's sound.
    assert _ids(examples.move_sound) == [1]
    assert _ids(examples.move_weak) == [2]
    # Runs judged under the older shape have no report verdict, so they give no example.
    older = runs[0].model_copy(update={"reports": None})
    assert _ids(scores_read.examples([older]).reports_sound) == []


async def test_a_day_scope_shows_only_that_paris_day_s_rows(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    def judge(run: object, clock: datetime.datetime) -> dict:
        details = {"verdict": "sound", "reasons": "Fine.", "judge_prompt_version": "1"}
        return _row("trace_judge", "1", details, agent_run_id=run, clock=clock)

    def grounding(run: object, clock: datetime.datetime, supported: bool) -> dict:
        claim = {"text": "A claim.", "labels": ["q1"], "supported": supported, "why": "q1"}
        return _row("grounding", "1", {"claims": [claim]}, agent_run_id=run, clock=clock)

    await _save(
        evals,
        [
            _day(DAY_ONE, "10.4", 6.0, []),
            _day(DAY_TWO, "-2", 4.0, []),
            # The set's whole-period total is never a day's.
            _row("period_saves", "8", {"code": 10.0, "days": 2}),
            # 23:00 UTC on 3 Dec is 00:00 in Paris on 4 Dec: day one.
            judge(scene.RUN_A, utc(12, 3, 23)),
            judge(scene.RUN_B, utc(12, 5, 8)),
            grounding(scene.RUN_A, utc(12, 3, 23), False),
            grounding(scene.RUN_B, utc(12, 5, 8), True),
        ],
    )
    day = _scores(client, f"{PATH}&day=2026-12-04")
    saves = day["saves"]
    assert (saves["agent"], saves["code"]) == (10.4, 6)
    assert [d["paris_day"] for d in saves["days"]] == ["2026-12-04"]
    assert [s["agent_run_id"] for s in day["sound"]] == [str(scene.RUN_A)]
    assert (day["grounded"]["claims"], day["grounded"]["supported"]) == (1, 0)
    # A day with no rows of its own shows no part, never the set's.
    empty = _scores(client, f"{PATH}&day=2026-12-06")
    assert (empty["saves"], empty["sound"], empty["grounded"]) == (None, None, None)
    # With no scope, every figure is still the whole set's.
    assert _scores(client)["saves"]["agent"] == 8
    assert client.get(f"{PATH}&day=4-12-2026").status_code == 422


async def test_a_day_shows_a_forecast_row_only_when_it_covers_that_day_alone(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await _save(
        evals, [_row("forecast_accuracy", None, _accuracy(5.2, 1, "2026-12-04", "2026-12-04"))]
    )
    assert (
        _scores(client, f"{PATH}&day=2026-12-04")["forecast"]["rows"][0]["more_accurate"][0] == 5.2
    )
    assert _scores(client, f"{PATH}&day=2026-12-05")["forecast"] is None
    async with evals.begin() as connection:
        await connection.execute(sqlalchemy.delete(Eval))
    # A row over several days (the live week's) is never shown as one day's figure.
    await _save(
        evals, [_row("forecast_accuracy", None, _accuracy(5.2, 2, "2026-12-04", "2026-12-05"))]
    )
    assert _scores(client, f"{PATH}&day=2026-12-04")["forecast"] is None
    assert _scores(client, f"{PATH}&day=2026-12-05")["forecast"] is None
    assert _scores(client)["forecast"] is not None


async def test_the_live_week_is_cut_by_paris_day(
    both_weeks: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    live = {"run_kind": "live", "label": None}
    await _save(
        evals,
        [
            _day(DAY_ONE, "10", 6.0, [], **live),
            _day(DAY_TWO, "3", 2.0, [], **live),
            _row(
                "forecast_accuracy",
                None,
                _accuracy(5.2, 2, "2026-12-04", "2026-12-05"),
                **live,
            ),
            # A replay set's day is never the live week's.
            _day(DAY_ONE, "500", 500.0, []),
        ],
    )
    day = _scores(both_weeks, "/api/sources/live/scores?day=2026-12-05")
    assert (day["saves"]["agent"], day["saves"]["code"]) == (3, 2)
    assert [d["paris_day"] for d in day["saves"]["days"]] == ["2026-12-05"]
    # The week's accuracy covers two days: never shown as one day's.
    assert day["forecast"] is None
    assert _scores(both_weeks, "/api/sources/live/scores")["saves"]["agent"] == 13


async def test_a_day_reads_its_own_forecast_row_and_the_whole_set_reads_the_set_s(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    whole = _accuracy(5.2, 2, "2026-12-04", "2026-12-05")
    await _save(
        evals,
        [
            # Each Paris day's row has the set's details; only its day and figures differ.
            _row(
                "forecast_accuracy",
                None,
                whole | {"bikes": _accuracy(1.5, 2, "", "")["bikes"]},
                paris_day=DAY_ONE,
            ),
            _row("forecast_accuracy", None, whole),
        ],
    )

    def bikes(path: str) -> float | None:
        forecast = _scores(client, path)["forecast"]
        return None if forecast is None else forecast["rows"][0]["more_accurate"][0]

    # A day reads its own row; the rows come day rows first, yet the set never reads one.
    assert bikes(f"{PATH}&day=2026-12-04") == 1.5
    assert bikes(PATH) == 5.2
    # A day with no row of its own never borrows the two-day row.
    assert bikes(f"{PATH}&day=2026-12-05") is None


async def test_a_day_with_no_row_of_its_own_reads_a_set_row_of_that_day_alone(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    """A set scored before day rows existed: its one row covers the set's one day."""
    await _save(
        evals, [_row("forecast_accuracy", None, _accuracy(5.2, 1, "2026-12-04", "2026-12-04"))]
    )
    assert _scores(client, f"{PATH}&day=2026-12-04")["forecast"] is not None
    assert _scores(client, f"{PATH}&day=2026-12-05")["forecast"] is None


async def test_a_day_s_own_row_wins_over_a_set_row_of_that_day_alone(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    whole = _accuracy(5.2, 1, "2026-12-04", "2026-12-04")
    own = whole | {"bikes": _accuracy(1.5, 1, "", "")["bikes"]}
    await _save(
        evals,
        [
            _row("forecast_accuracy", None, whole),
            _row("forecast_accuracy", None, own, paris_day=DAY_ONE),
        ],
    )
    day = _scores(client, f"{PATH}&day=2026-12-04")["forecast"]
    assert day["rows"][0]["more_accurate"][0] == 1.5
    assert _scores(client)["forecast"]["rows"][0]["more_accurate"][0] == 5.2
