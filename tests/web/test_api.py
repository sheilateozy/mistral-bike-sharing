"""The activity page's API, end to end: real routes on a real Postgres holding a small scene."""

import datetime
import decimal
import secrets
from collections.abc import AsyncIterator
from typing import Any

import fastapi.testclient
import psycopg
import pytest
import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.exc
import sqlalchemy.ext.asyncio

from tests.support.agent_rows import SessionFactory, utc
from tests.web import scene
from velib.agent.tables import AgentHour, RunKind, StationDecision
from velib.evals.saving.table import Eval
from velib.web import schemas
from velib.web.activity import trace
from velib.web.config import WebSettings, get_settings
from velib.web.main import create_app, get_now
from velib.web.sources import Sources

UNREACHABLE = "postgresql+psycopg://nobody:nothing@127.0.0.1:9/none"


def _client(settings: WebSettings, now: datetime.datetime) -> fastapi.testclient.TestClient:
    """A test client of the app with `settings`, and the clock fixed at `now`."""
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_now] = lambda: lambda: now
    return fastapi.testclient.TestClient(app)


@pytest.fixture
async def built(session_factory: SessionFactory) -> None:
    """The scene, saved in the test database."""
    await scene.build(session_factory)


@pytest.fixture
async def client(
    database_url: str, session_factory: SessionFactory
) -> AsyncIterator[fastapi.testclient.TestClient]:
    """The app on the scene as the development source, with live configured but unreachable."""
    await scene.build(session_factory)
    settings = WebSettings(
        _env_file=None,
        sources=["development", "live"],
        development_database_url=database_url,
        live_database_url=UNREACHABLE,
    )
    with _client(settings, utc(12, 4, 12, 20)) as test_client:
        yield test_client


def _get(client: fastapi.testclient.TestClient, path: str) -> Any:
    """The JSON body of a GET that must succeed."""
    response = client.get(path)
    assert response.status_code == 200, response.text
    return response.json()


def _station(hour: dict[str, Any], station_id: int) -> dict[str, Any]:
    """One station's entry in an hour."""
    return next(s for s in hour["stations"] if s["station_id"] == station_id)


def test_sources_say_which_can_be_read(client: fastapi.testclient.TestClient) -> None:
    sources = _get(client, "/api/sources")["sources"]
    assert [(s["name"], s["state"]) for s in sources] == [
        ("development", "ready"),
        ("live", "unreachable"),
    ]
    assert "live runs" in sources[1]["message"]
    assert "nobody" not in sources[1]["message"]  # never a login or URL


@pytest.mark.usefixtures("built")
def test_a_source_switched_off_is_not_offered_or_served(database_url: str) -> None:
    settings = WebSettings(
        _env_file=None,
        sources=["live"],
        development_database_url=database_url,
        live_database_url=None,
    )
    with _client(settings, utc(12, 4, 12)) as client:
        sources = _get(client, "/api/sources")["sources"]
        assert [(s["name"], s["state"]) for s in sources] == [("live", "not_configured")]
        assert client.get("/api/sources/development/overview").status_code == 404


def test_an_unreachable_source_answers_503_in_plain_words(
    client: fastapi.testclient.TestClient,
) -> None:
    response = client.get("/api/sources/live/overview")
    assert response.status_code == 503
    assert response.json()["detail"] == "Can't reach the live runs right now."


async def test_a_database_without_agent_tables_says_so(
    database_url: str, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    async with engine.connect() as connection:
        await connection.execution_options(isolation_level="AUTOCOMMIT")
        await connection.execute(sqlalchemy.text("DROP DATABASE IF EXISTS bare"))
        await connection.execute(sqlalchemy.text("CREATE DATABASE bare"))
    bare = database_url.rsplit("/", 1)[0] + "/bare"
    settings = WebSettings(_env_file=None, sources=["live"], live_database_url=bare)
    with _client(settings, utc(12, 4, 12)) as client:
        (live,) = _get(client, "/api/sources")["sources"]
        assert live["state"] == "no_agent_tables"
        assert live["message"] == "The live runs have no agent tables yet."
        response = client.get("/api/sources/live/overview")
        assert response.status_code == 503
        assert response.json()["detail"] == live["message"]


def test_overview_has_the_ten_stations_and_each_run_set(
    client: fastapi.testclient.TestClient,
) -> None:
    overview = _get(client, "/api/sources/development/overview")
    assert [s["station_id"] for s in overview["stations"]] == scene.STATIONS
    first = overview["stations"][0]
    assert (first["name"], first["latitude"], first["docks"]) == ("Station 1", 48.85, 20)
    # Development holds: replay sets only, the one run most recently first.
    trial, older = overview["run_sets"]
    assert (trial["label"], older["label"]) == ("trial", scene.OLDER_LABEL)
    assert (trial["last_run_at"], older["last_run_at"]) == (
        "2026-12-04T10:08:00Z",
        # The older set's run was saved a minute after its hour started: the later wins.
        "2026-12-03T08:09:00Z",
    )
    assert trial["run_kind"] == "replay"
    # What the page names a set by: how many station runs it holds, under which rules.
    assert (trial["station_runs"], older["station_runs"]) == (8, 1)
    assert trial["prompt_versions"] == [scene.NEWER_PROMPT, "station-test.1"]
    assert older["prompt_versions"] == ["station-test.1"]
    assert trial["hours"] == [
        {"clock": "2026-12-04T08:00:00Z", "state": "ok"},
        {"clock": "2026-12-04T10:00:00Z", "state": "missed"},
    ]
    assert (trial["first_clock"], trial["last_clock"]) == (
        "2026-12-04T08:00:00Z",
        "2026-12-04T10:00:00Z",
    )


@pytest.fixture
async def both(
    database_url: str, session_factory: SessionFactory
) -> AsyncIterator[fastapi.testclient.TestClient]:
    """The app with the scene as both development and live, to show what each lets through."""
    await scene.build(session_factory)
    settings = WebSettings(
        _env_file=None,
        sources=["development", "live"],
        development_database_url=database_url,
        live_database_url=database_url,
    )
    with _client(settings, utc(12, 4, 12, 20)) as test_client:
        yield test_client


def test_live_shows_live_runs_only_and_development_replays_only(
    both: fastapi.testclient.TestClient,
) -> None:
    (live,) = _get(both, "/api/sources/live/overview")["run_sets"]
    assert (live["run_kind"], live["label"]) == ("live", None)
    assert live["hours"] == [{"clock": "2026-12-04T08:00:00Z", "state": "running"}]
    # The live set reaches the last whole hour now, 12:00, so hours with no row still show.
    assert live["last_clock"] == "2026-12-04T12:00:00Z"
    replay_hour = "/api/sources/live/hours/2026-12-04T08:00:00Z?label=trial"
    assert both.get(replay_hour).status_code == 404
    assert both.get(f"/api/sources/live/runs/{scene.RUN_A}").status_code == 404
    assert _get(both, f"/api/sources/live/runs/{scene.RUN_A_LIVE}")["run_kind"] == "live"
    assert both.get("/api/sources/development/hours/2026-12-04T08:00:00Z").status_code == 404
    assert both.get(f"/api/sources/development/runs/{scene.RUN_A_LIVE}").status_code == 404


async def test_live_with_no_hour_yet_still_lists_its_empty_set(
    both: fastapi.testclient.TestClient, session_factory: SessionFactory
) -> None:
    async with session_factory() as session, session.begin():
        await session.execute(
            sqlalchemy.delete(AgentHour).where(AgentHour.run_kind == RunKind.LIVE)
        )
    (live,) = _get(both, "/api/sources/live/overview")["run_sets"]
    assert (live["hours"], live["last_run_at"], live["last_clock"]) == ([], None, None)


def test_a_trace_knows_the_stations_runs_either_side(
    client: fastapi.testclient.TestClient,
) -> None:
    a = _get(client, f"/api/sources/development/runs/{scene.RUN_A}")
    # Code proposes no move any more, so a trace shows none.
    assert "proposal" not in a
    assert (a["previous_run"], a["next_run"]) == (None, str(scene.RUN_A_LATER))
    later = _get(client, f"/api/sources/development/runs/{scene.RUN_A_LATER}")
    assert (later["previous_run"], later["next_run"]) == (str(scene.RUN_A), None)
    # Each arrow can name the hour it goes to.
    assert (a["previous_run_clock"], a["next_run_clock"]) == (None, "2026-12-04T11:00:00Z")
    assert later["previous_run_clock"] == a["clock"]


def test_a_database_failing_mid_request_answers_503_in_plain_words(database_url: str) -> None:
    def dropped() -> datetime.datetime:
        raise sqlalchemy.exc.OperationalError("SELECT 1", None, OSError("connection lost"))

    settings = WebSettings(
        _env_file=None, sources=["development"], development_database_url=database_url
    )
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_now] = lambda: dropped
    with fastapi.testclient.TestClient(app) as test_client:
        response = test_client.get("/api/sources/development/overview")
    assert response.status_code == 503
    assert response.json() == {"detail": "Can't read this database right now. Try again shortly."}


def test_the_source_switch_is_off_unless_turned_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WEB_SOURCES", raising=False)
    assert WebSettings(_env_file=None).sources == ["live"]


def test_an_hour_shows_each_station_with_its_move_reports_and_citations(
    client: fastapi.testclient.TestClient,
) -> None:
    hour = _get(client, "/api/sources/development/hours/2026-12-04T08:00:00Z?label=trial")
    assert (hour["state"], hour["run_kind"], hour["label"]) == ("ok", "replay", "trial")
    assert len(hour["stations"]) == 10

    a = _station(hour, scene.A)
    assert (a["display"], a["rank"]) == ("card", 1)
    assert "proposal" not in a
    decision = a["decision"]
    assert decision["source"] == "agent"
    assert "decision" not in decision
    assert decision["move"] == {"direction": "add_bikes", "bikes_needed": 4, "by_when": "now"}
    assert decision["agent_run_id"] == str(scene.RUN_A)
    # [context] is dropped; q1 points at tool call 1, w2 at the search, call 2.
    assert decision["reason"] == [
        {
            "text": "Add 4 bikes: the station emptied last hour",
            "citations": [{"label": "q1", "seq": 1}],
            "facts": None,
        },
        {
            "text": ", and the march is far away",
            "citations": [{"label": "w2", "seq": 2}],
            "facts": None,
        },
        {"text": ".", "citations": [], "facts": None},
    ]
    (report,) = decision["reports"]
    # An old run's kind the agent no longer offers, with its count: plain text, no crash.
    assert report["kind"]["kind"] == "faulty_bikes"
    assert report["kind"]["needs_action"] is True
    assert "faulty_bikes_count" not in report
    assert report["heading"] == "Faulty bikes"
    assert report["to_do"] is None
    assert report["reason"] == [
        {"text": "3 bikes never left", "citations": [{"label": "q1", "seq": 1}], "facts": None},
        {"text": ".", "citations": [], "facts": None},
    ]


def test_a_card_for_each_move_report_to_act_on_or_anomaly_sent_to_the_agent(
    client: fastapi.testclient.TestClient,
) -> None:
    hour = _get(client, "/api/sources/development/hours/2026-12-04T08:00:00Z?label=trial")
    # An anomaly the agent looked at gets a card, even when it moved nothing.
    b = _station(hour, scene.B)
    assert (b["display"], b["decision"]["move"]["bikes_needed"]) == ("card", 0)
    assert b["anomaly"]["kind"] == "surge"
    assert b["decision"]["reports"][0]["kind"]["operator_does"] == "Nothing."
    # A move of bikes is worth a card, whatever brought the station here.
    assert _station(hour, scene.E)["display"] == "card"
    # So does one whose run failed and moved nothing: it was still sent.
    f = _station(hour, scene.F)
    assert (f["display"], f["decision"]["source"], f["decision"]["move"]["bikes_needed"]) == (
        "card",
        "failed",
        0,
    )
    # An anomaly held back as a repeat had no run: no card.
    d = _station(hour, scene.D)
    assert (d["display"], d["anomaly"]["outcome"], d["decision"]) == ("none", "held_back", None)
    # Nothing to move still needs a card when a person must act.
    g = _station(hour, scene.G)
    assert (g["display"], g["decision"]["reports"][0]["kind"]["kind"]) == ("card", "station_fault")
    # Code listed H, but the agent moved no bikes and reported nothing, and H's
    # anomaly was held back, not sent: it folds.
    h = _station(hour, scene.H)
    assert (h["display"], h["rank"], h["decision"]["move"]["bikes_needed"]) == (
        "checked",
        3,
        0,
    )
    quiet = _station(hour, scene.STATIONS[9])
    assert (quiet["display"], quiet["rank"], quiet["anomaly"]) == ("none", None, None)


def test_a_failed_run_is_a_card_with_no_move_that_still_links_its_run(
    client: fastapi.testclient.TestClient,
) -> None:
    hour = _get(client, "/api/sources/development/hours/2026-12-04T08:00:00Z?label=trial")
    c = _station(hour, scene.C)
    assert (c["display"], c["rank"]) == ("card", 2)
    assert c["decision"]["source"] == "failed"
    assert c["decision"]["move"] == {"direction": None, "bikes_needed": 0, "by_when": None}
    assert (c["decision"]["reason"], c["decision"]["reports"]) == ([], [])
    assert c["decision"]["agent_run_id"] == str(scene.RUN_C)


async def test_a_failed_run_is_a_card_even_with_nothing_else_to_read(
    client: fastapi.testclient.TestClient, session_factory: SessionFactory
) -> None:
    """H's run is saved as failed instead: no move, no report, and its anomaly held
    back. Had it answered, it would fold (see the test above); failed, it shows."""
    async with session_factory() as session, session.begin():
        await session.execute(
            sqlalchemy.update(StationDecision)
            .where(StationDecision.station_id == scene.H)
            .values(source="failed", reason=None)
        )
    hour = _get(client, "/api/sources/development/hours/2026-12-04T08:00:00Z?label=trial")
    h = _station(hour, scene.H)
    assert (h["display"], h["decision"]["source"], h["decision"]["move"]["bikes_needed"]) == (
        "card",
        "failed",
        0,
    )


def test_missed_hours_and_hours_with_no_row_are_shown_not_hidden(
    client: fastapi.testclient.TestClient,
) -> None:
    missed = _get(client, "/api/sources/development/hours/2026-12-04T10:00:00Z?label=trial")
    assert (missed["state"], missed["why"]) == ("missed", "No forecast by 25 minutes past.")
    assert {s["display"] for s in missed["stations"]} == {"none"}
    empty = _get(client, "/api/sources/development/hours/2026-12-04T09:00:00Z?label=trial")
    assert (empty["state"], empty["why"], empty["started_at"]) == ("no_record", None, None)


def test_a_live_hour_still_running_says_so(both: fastapi.testclient.TestClient) -> None:
    live = _get(both, "/api/sources/live/hours/2026-12-04T08:00:00Z")
    assert (live["state"], live["run_kind"], live["label"]) == ("running", "live", None)
    # Code listed B and its run hasn't answered: a card, pending, with no move yet.
    b = _station(live, scene.B)
    assert (b["display"], b["decision"], b["rank"]) == ("card", None, 1)
    # A station with neither a listing nor a run shows nothing.
    assert _station(live, scene.A)["display"] == "none"


def test_a_clock_off_the_hour_is_refused(client: fastapi.testclient.TestClient) -> None:
    response = client.get("/api/sources/development/hours/2026-12-04T08:30:00Z?label=trial")
    assert response.status_code == 422


def test_a_trace_holds_every_step_in_order(client: fastapi.testclient.TestClient) -> None:
    trace = _get(client, f"/api/sources/development/runs/{scene.RUN_A}")
    assert (trace["station_id"], trace["station_name"]) == (scene.A, "Station 1")
    assert (trace["run_kind"], trace["label"], trace["status"]) == ("replay", "trial", "ok")
    assert (trace["model"], trace["turns"], trace["cost_usd"]) == ("mistral-large-4-0", 5, 0.0924)
    assert trace["system_prompt"] == scene.SYSTEM_PROMPT
    assert trace["context"] == scene.CONTEXT_A
    assert trace["evals"] is None
    # Run A saved its own settings: the trace reads them, not the code's.
    settings = trace["settings"]
    assert settings["saved_with_run"] is True
    assert settings["reasoning_effort"] == "medium"
    assert settings["max_turns"] == 12
    assert [t["name"] for t in settings["lookup_tools"]] == ["query_data"]
    assert settings["saved"] == scene.SETTINGS_A
    # The note is cut into passages like a reason, its labels pointing at this run's calls.
    assert trace["note_for_next_run"] == [
        {
            "text": "Check the march again at 11:00",
            "citations": [{"label": "q1", "seq": 1}],
            "facts": None,
        },
        {"text": ".", "citations": [], "facts": None},
    ]
    # The note the run was given is lifted out of the context as written, labels and all:
    # they point at the earlier run's calls, so they stay plain text.
    assert trace["given_note"] == {"written": "Fri 4 Dec 08:00", "text": scene.GIVEN_NOTE_A}

    kinds = [(s["kind"], s.get("number")) for s in trace["steps"]]
    assert kinds == [
        ("turn", 1),
        ("turn", 2),
        ("turn", 3),
        ("note", None),
        ("turn", 4),
        ("turn", 5),
    ]
    first = trace["steps"][0]
    assert first["thinking"] == "Look at the station first."
    (query,) = first["tools"]
    assert (query["seq"], query["tool"], query["objective"]) == (
        1,
        "query_data",
        "Recent bike counts",
    )
    assert query["arguments"]["query"] == scene.SQL
    assert query["result_ids"] == ["q1"]
    assert query["result"]["rows"][1] == ["2026-12-04T08:00:00+00:00", 2]
    assert query["duration_ms"] == 10
    (search,) = trace["steps"][1]["tools"]
    assert search["result_ids"] == ["w1", "w2"]
    assert trace["steps"][2] | {"tools": None} == {
        "kind": "turn",
        "number": 3,
        "thinking": "I have enough.",
        "text": "I will add 4 bikes.",
        "tools": None,
        "seconds": None,
    }
    assert trace["steps"][3]["text"] == scene.NUDGE
    (refused,) = trace["steps"][4]["tools"]
    assert (refused["ok"], refused["error"]) == (False, "[q4] is not a result of this run.")
    (accepted,) = trace["steps"][5]["tools"]
    assert accepted["ok"] is True
    assert accepted["seen"] == '{"accepted": true}'
    assert trace["decision"]["reports"][0]["kind"]["kind"] == "faulty_bikes"


def test_a_failed_runs_trace_shows_its_error_and_no_move(
    client: fastapi.testclient.TestClient,
) -> None:
    trace = _get(client, f"/api/sources/development/runs/{scene.RUN_C}")
    assert (trace["status"], trace["error"]) == ("failed", "The model call failed after retries.")
    assert trace["steps"] == []
    assert trace["decision"]["source"] == "failed"
    assert trace["decision"]["move"]["bikes_needed"] == 0


def test_each_answer_the_agent_sent_reads_like_the_final_one(
    client: fastapi.testclient.TestClient,
) -> None:
    """A refused attempt and the accepted one both carry the answer cut into passages."""
    trace = _get(client, f"/api/sources/development/runs/{scene.RUN_A}")
    calls = {call["seq"]: call for step in trace["steps"] for call in step.get("tools", [])}
    refused, accepted = calls[3], calls[4]
    assert refused["ok"] is False
    for call in (refused, accepted):
        answer = call["answer"]
        assert "decision" not in answer
        assert answer["move"] == {"direction": "add_bikes", "bikes_needed": 4, "by_when": "now"}
        assert "".join(p["text"] for p in answer["reason"]).startswith("Add 4 bikes")
        assert answer["note_for_next_run"][0]["citations"] == [{"label": "q1", "seq": 1}]
    assert refused["answer"]["reports"] == []
    [report] = accepted["answer"]["reports"]
    assert (report["kind"]["kind"], report["heading"]) == ("faulty_bikes", "Faulty bikes")
    assert report["reason"][0]["citations"] == [{"label": "q1", "seq": 1}]
    # Only the final tool carries an answer.
    assert all(
        call["answer"] is None for call in calls.values() if call["tool"] != "submit_decision"
    )


def test_a_run_saved_without_settings_shows_the_codes_and_says_so(
    client: fastapi.testclient.TestClient,
) -> None:
    trace = _get(client, f"/api/sources/development/runs/{scene.RUN_B}")
    settings = trace["settings"]
    assert settings["saved_with_run"] is False
    assert settings["saved"] is None
    assert settings["reasoning_effort"] == "high"
    assert settings["max_turns"] == 100
    assert [t["name"] for t in settings["lookup_tools"]] == ["query_data", "web_search"]
    assert trace["note_for_next_run"] == []
    assert trace["given_note"] is None


def test_the_agents_note_never_reaches_the_hour_view(
    client: fastapi.testclient.TestClient,
) -> None:
    hour = client.get(f"/api/sources/development/hours/{scene.CLOCK.isoformat()}?label=trial").text
    assert scene.NOTE_A not in hour
    assert "note_for_next_run" not in hour


def test_an_unknown_run_is_404(client: fastapi.testclient.TestClient) -> None:
    response = client.get("/api/sources/development/runs/00000000-0000-0000-0000-0000000000ff")
    assert response.status_code == 404


async def test_the_page_reads_in_read_only_transactions(database_url: str) -> None:
    """Even a write sent through the page's own sessions is refused by the database."""
    settings = WebSettings(
        _env_file=None, sources=["development"], development_database_url=database_url
    )
    sources = Sources(settings)
    try:
        async with sources.session("development") as session:
            with pytest.raises(sqlalchemy.exc.DBAPIError) as raised:
                await session.execute(sqlalchemy.text("CREATE TABLE nope (x int)"))
    finally:
        await sources.close()
    assert isinstance(raised.value.orig, psycopg.errors.ReadOnlySqlTransaction)


async def test_a_slow_query_is_stopped_by_the_server(database_url: str) -> None:
    settings = WebSettings(
        _env_file=None, sources=["development"], development_database_url=database_url
    )
    sources = Sources(settings)
    try:
        async with sources.session("development") as session:
            timeout = await session.scalar(sqlalchemy.text("SHOW statement_timeout"))
    finally:
        await sources.close()
    assert timeout == "10s"


def test_a_given_note_that_ends_the_context_is_read_whole() -> None:
    """The brief writes its earlier answers last when no anomaly fired: the note ends it."""
    context = (
        "## Earlier answers for this station\n\n"
        "Your note from Fri 4 Dec 08:00: First line.\nSecond line [w2].\n"
    )
    assert trace.given_note(context) == schemas.GivenNote(
        written="Fri 4 Dec 08:00", text="First line.\nSecond line [w2]."
    )


def test_a_brief_that_ends_with_its_own_note_section_gives_no_note_to_lift() -> None:
    """New briefs carry the note as their last section: the page shows them as sent."""
    context = (
        "## Earlier answers for this station\n\n### Fri 4 Dec 08:00\n\n- Move: add 4 bikes now\n\n"
        "## Your note to yourself from your previous run, at 08:00\n\nFirst line [w2].\n"
    )
    assert trace.given_note(context) is None


# agent.evals comes from the eval build's migration, so these tests write into the real
# table, under its real keys: a re-run replaces a row, never adds a second.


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


def _eval(metric: str, value: str | None, **changed: object) -> dict[str, Any]:
    """One agent.evals row of the trial replay set."""
    return {
        "metric": metric,
        "agent_run_id": None,
        "run_kind": "replay",
        "label": scene.LABEL,
        "paris_day": None,
        "clock": None,
        "value": None if value is None else decimal.Decimal(value),
        "details": {},
        "judged_by": None,
        "created_at": utc(12, 4, 12),
    } | changed


async def _save_evals(engine: sqlalchemy.ext.asyncio.AsyncEngine, rows: list[dict]) -> None:
    async with engine.begin() as connection:
        await connection.execute(sqlalchemy.insert(Eval), rows)


def _move_saves(run_id: object, value: str | None, **fields: object) -> dict[str, Any]:
    """A move_saves row of run `run_id`: outcome, outcome_at and unscored go in details."""
    details = {k: fields.pop(k) for k in ("outcome", "outcome_at", "unscored") if k in fields}
    return _eval("move_saves", value, agent_run_id=run_id, details=details, **fields)


async def test_the_days_total_comes_from_agent_evals_and_no_run_carries_a_score(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await _save_evals(
        evals,
        [
            # A run's own score row: the page no longer shows it anywhere.
            _move_saves(scene.RUN_A, "6", outcome="empty", outcome_at="2026-12-04T10:15:00+00:00"),
            # This hour's total, written twice: the newer row counts.
            _eval("day_saves_so_far", "20", clock=scene.CLOCK, created_at=utc(12, 4, 11)),
            _eval(
                "day_saves_so_far", "38", clock=scene.CLOCK, paris_day=datetime.date(2026, 12, 4)
            ),
            # Rows that aren't this hour's total, each newer than it, so code that
            # ignored what tells them apart would pick one: another set's total at this
            # clock, and this set's total for 10:00.
            _eval(
                "day_saves_so_far",
                "99",
                clock=scene.CLOCK,
                label=scene.OLDER_LABEL,
                created_at=utc(12, 4, 13),
            ),
            _eval(
                "day_saves_so_far",
                "41",
                clock=utc(12, 4, 10),
                paris_day=datetime.date(2026, 12, 4),
                created_at=utc(12, 4, 13),
            ),
            # 10:00's newest total couldn't be worked out: no total, not the older 41.
            _eval("day_saves_so_far", None, clock=utc(12, 4, 10), created_at=utc(12, 4, 14)),
            # A newer total from an earlier hour is not this hour's.
            _eval("day_saves_so_far", "12", clock=utc(12, 4, 7), created_at=utc(12, 4, 13)),
            # A newer row of another metric for this set and clock is not the total.
            _eval("move_saves", "77", clock=scene.CLOCK, created_at=utc(12, 4, 13)),
        ],
    )
    hour = _get(client, "/api/sources/development/hours/2026-12-04T08:00:00Z?label=trial")
    assert hour["day_saves_so_far"] == 38
    later = _get(client, "/api/sources/development/hours/2026-12-04T10:00:00Z?label=trial")
    assert later["day_saves_so_far"] is None
    # Neither a card nor a trace carries a run's own score.
    assert all("score" not in station for station in hour["stations"])
    assert "score" not in _get(client, f"/api/sources/development/runs/{scene.RUN_A}")


@pytest.fixture
async def no_evals_table(engine: sqlalchemy.ext.asyncio.AsyncEngine) -> AsyncIterator[None]:
    """A database migrated before the eval build: agent.evals is hidden for one test."""
    async with engine.begin() as connection:
        await connection.exec_driver_sql("ALTER TABLE agent.evals RENAME TO evals_hidden")  # noqa: SQL001 - a rename has no SQLAlchemy construct
    try:
        yield
    finally:
        async with engine.begin() as connection:
            await connection.exec_driver_sql("ALTER TABLE agent.evals_hidden RENAME TO evals")  # noqa: SQL001 - a rename has no SQLAlchemy construct


@pytest.mark.usefixtures("no_evals_table")
def test_with_no_evals_table_the_page_shows_no_total_and_still_works(
    client: fastapi.testclient.TestClient,
) -> None:
    hour = _get(client, "/api/sources/development/hours/2026-12-04T08:00:00Z?label=trial")
    assert hour["day_saves_so_far"] is None
    assert _station(hour, scene.A)["decision"] is not None


async def test_live_reads_only_live_day_totals(
    both: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await _save_evals(
        evals,
        [
            _eval("day_saves_so_far", "5", clock=scene.CLOCK, run_kind="live", label=None),
            _eval("day_saves_so_far", "38", clock=scene.CLOCK),
            # A newer replay row with no label, at the live hour's clock: only run_kind
            # tells it from the live total.
            _eval(
                "day_saves_so_far",
                "77",
                clock=scene.CLOCK,
                label=None,
                created_at=utc(12, 4, 14),
            ),
        ],
    )
    live = _get(both, "/api/sources/live/hours/2026-12-04T08:00:00Z")
    assert live["day_saves_so_far"] == 5
    trial = _get(both, "/api/sources/development/hours/2026-12-04T08:00:00Z?label=trial")
    assert trial["day_saves_so_far"] == 38


async def test_a_day_total_that_is_not_a_number_is_no_total(
    client: fastapi.testclient.TestClient, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await _save_evals(evals, [_eval("day_saves_so_far", "NaN", clock=scene.CLOCK)])
    hour = _get(client, "/api/sources/development/hours/2026-12-04T08:00:00Z?label=trial")
    assert hour["day_saves_so_far"] is None


async def test_a_login_that_may_not_read_agent_evals_sees_no_total_not_an_error(
    database_url: str, session_factory: SessionFactory, evals: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    await _save_evals(evals, [_eval("day_saves_so_far", "6", clock=scene.CLOCK)])
    # A login like a live one set up before the eval build's grant: it reads every
    # table the page needs, but not agent.evals.
    # A fresh random password each run, so no password sits in the code.
    password = secrets.token_hex(16)
    statements = [
        f"CREATE ROLE page_without_evals LOGIN PASSWORD '{password}'",
        "GRANT USAGE ON SCHEMA agent, public TO page_without_evals",
        "GRANT SELECT ON ALL TABLES IN SCHEMA agent, public TO page_without_evals",
        "REVOKE SELECT ON agent.evals FROM page_without_evals",
    ]
    async with evals.begin() as connection:
        for statement in statements:
            await connection.exec_driver_sql(statement)  # noqa: SQL001 - role setup has no SQLAlchemy construct
    try:
        url = sqlalchemy.make_url(database_url).set(
            username="page_without_evals", password=password
        )
        settings = WebSettings(
            _env_file=None,
            sources=["development"],
            development_database_url=url.render_as_string(hide_password=False),
        )
        with _client(settings, utc(12, 4, 12, 20)) as reading:
            hour = _get(reading, "/api/sources/development/hours/2026-12-04T08:00:00Z?label=trial")
            assert _station(hour, scene.A)["decision"] is not None
            assert hour["day_saves_so_far"] is None
    finally:
        async with evals.begin() as connection:
            for statement in ["DROP OWNED BY page_without_evals", "DROP ROLE page_without_evals"]:
                await connection.exec_driver_sql(statement)  # noqa: SQL001 - role setup has no SQLAlchemy construct


async def test_the_page_shows_the_same_as_a_login_in_its_own_role(
    client: fastapi.testclient.TestClient,
    database_url: str,
    evals: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    """`web_ro` (revision affb63bd59f5) grants exactly the tables the page reads: with no
    more, every route answers as it does for the login that owns the tables."""
    await _save_evals(evals, [_eval("day_saves_so_far", "6", clock=scene.CLOCK)])
    password = secrets.token_hex(16)
    async with evals.begin() as connection:
        await connection.exec_driver_sql(  # noqa: SQL001 - role setup has no SQLAlchemy construct
            f"CREATE ROLE test_web LOGIN PASSWORD '{password}' IN ROLE web_ro"
        )
    paths = [
        "/api/sources",
        "/api/sources/development/overview",
        "/api/sources/development/hours/2026-12-04T08:00:00Z?label=trial",
        f"/api/sources/development/runs/{scene.RUN_A}",
        f"/api/sources/development/runs/{scene.RUN_C}",
        "/api/sources/development/scores?label=trial",
    ]
    try:
        url = sqlalchemy.make_url(database_url).set(username="test_web", password=password)
        settings = WebSettings(
            _env_file=None,
            sources=["development", "live"],
            development_database_url=url.render_as_string(hide_password=False),
            live_database_url=UNREACHABLE,
        )
        with _client(settings, utc(12, 4, 12, 20)) as web:
            for path in paths:
                assert _get(web, path) == _get(client, path), path
        assert _get(client, paths[2])["day_saves_so_far"] == 6
    finally:
        async with evals.begin() as connection:
            await connection.exec_driver_sql("DROP ROLE test_web")  # noqa: SQL001 - role setup has no SQLAlchemy construct
