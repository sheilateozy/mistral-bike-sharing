"""A small, real-shaped record of the hourly job for the activity page's tests.

Two replay hours and one live hour, on the job's ten stations:

- Replay `trial`, 4 Dec 08:00 UTC (09:00 in Paris), state ok:
  - station A: on the need list, the agent added 4 bikes now; its run made a
    query (q1), a web search (w1, w2), a refused answer, then an accepted one,
    with a code nudge between; one report of a kind the agent no longer offers
    (`faulty_bikes`, with its count), as an old run holds.
  - station B: only an anomaly fired; the agent found it ordinary and moved nothing.
  - station C: on the need list, the agent failed, so no bikes move.
  - station D: an anomaly held back as a repeat, so no run.
  - station E: only an anomaly fired; the agent found it ordinary but moved bikes.
  - station F: only an anomaly fired; the agent failed, so no bikes move.
  - station H: on the need list, the agent moved nothing; its anomaly was held back.
- Replay `trial`, 4 Dec 10:00 UTC: missed, with a reason. 09:00 has no row.
- Live, 4 Dec 08:00 UTC: running; code listed station B, whose run hasn't answered yet.
"""

import datetime
import decimal
import json
import uuid
from typing import Any, Final

from tests.support.agent_rows import SessionFactory, forecast_run, save, utc
from velib.agent.job.setup.settings import development_stations
from velib.agent.tables import (
    AgentHour,
    AgentRun,
    Anomaly,
    ForecastRun,
    Need,
    StationDecision,
    ToolCall,
)
from velib.shared.database_tables import Station

STATIONS: Final = development_stations()
A, B, C, D, E, F, G, H = STATIONS[:8]
CLOCK: Final = utc(12, 4, 8)
LABEL: Final = "trial"
HOUR_ID: Final = uuid.UUID(int=1)
MISSED_HOUR_ID: Final = uuid.UUID(int=2)
LIVE_HOUR_ID: Final = uuid.UUID(int=3)
OLDER_HOUR_ID: Final = uuid.UUID(int=4)
OLDER_LABEL: Final = "older"
FORECAST_RUN_ID: Final = uuid.UUID(int=10)
RUN_A: Final = uuid.UUID(int=21)
RUN_B: Final = uuid.UUID(int=22)
RUN_C: Final = uuid.UUID(int=23)
RUN_E: Final = uuid.UUID(int=25)
RUN_F: Final = uuid.UUID(int=26)
RUN_G: Final = uuid.UUID(int=27)
RUN_H: Final = uuid.UUID(int=28)
# A's next run in the same set, at 11:00. A live run of A and a run of A in another
# set, both an hour before A's own run: neither may count as A's previous run.
RUN_A_LATER: Final = uuid.UUID(int=29)
RUN_A_LIVE: Final = uuid.UUID(int=30)
RUN_A_OTHER_SET: Final = uuid.UUID(int=31)
NEWER_PROMPT: Final = "station-2026-12-15.3"
# Run A saved its settings, and its effort differs from the code's, so the page must
# read the run's own; the other runs saved none.
SETTINGS_A: Final = {
    "model": "mistral-large-4-0",
    "reasoning_effort": "medium",
    "tool_choice": "any",
    "task": "station",
    "prompt_version": "station-test.1",
    "max_turns": 12,
    "tools": [
        {
            "type": "function",
            "function": {
                "name": "query_data",
                "description": "Run one read-only SQL query.",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ],
}
CONTEXT_A: Final = (
    "# Context\n\nIt is 09:00 in Paris on Friday 4 December 2026.\n\n## The station\n\n35 docks."
)
# What a run saved before 18 December 2026 holds: its earlier answers and the note it was
# left, in its context, and a note in its own answer. The agent has neither now.
OLD_CONTEXT: Final = (
    CONTEXT_A + "\n\n## Your earlier answers for this station\n\n- 08:00: add 4 bikes now."
    "\n\n## Your note to yourself from your previous run, at 08:00\n\nNo strike today."
)
SYSTEM_PROMPT: Final = "You advise the operator of the bike-share network about one station."
CONTEXT: Final = "# Context\n\nIt is 09:00 in Paris on Friday 4 December 2026."
REASON_A: Final = (
    "Add 4 bikes: the station emptied last hour [context, q1], and the march is far away [w2]."
)
SQL: Final = "SELECT ts, bikes FROM station_hourly WHERE station_id = 1 LIMIT 3"


def _station(index: int, station_id: int) -> dict[str, Any]:
    """A `stations` row for one of the ten, spread across central Paris."""
    return {
        "station_id": station_id,
        "station_code": str(10_000 + index),
        "name": f"Station {index + 1}",
        "latitude": 48.85 + index * 0.003,
        "longitude": 2.33 + index * 0.004,
        "capacity": 20 + index,
        "listed_at": CLOCK,
    }


def _hour(hour_id: uuid.UUID, clock: datetime.datetime, **changed: object) -> dict[str, Any]:
    """An `agent_hours` row of the replay set, done."""
    return {
        "hour_id": hour_id,
        "clock": clock,
        "run_kind": "replay",
        "label": LABEL,
        "status": "ok",
        "why": None,
        "forecast_run_id": FORECAST_RUN_ID,
        "started_at": clock + datetime.timedelta(minutes=8),
        "finished_at": clock + datetime.timedelta(minutes=11),
    } | changed


def _need(station_id: int, rank: int, **changed: object) -> dict[str, Any]:
    """A listed `needs` row as the job saves it now: no move turns 6.5 riders away."""
    return {
        "hour_id": HOUR_ID,
        "clock": CLOCK,
        "station_id": station_id,
        "status": "listed",
        "rank": rank,
        "name": None,
        "bikes_now": 2,
        "docks": 20,
        "direction": None,
        "bikes_needed": None,
        "by_when": None,
        "deadline_ts": None,
        "chance": None,
        "riders_expected": None,
        "steps": [],
        "state": {},
        "threshold": None,
        "sizing_rule": None,
        "turned_away": 6.5,
    } | changed


def _anomaly(station_id: int, **changed: object) -> dict[str, Any]:
    """A surge `anomalies` row, sent to the agent and explained."""
    return {
        "hour_id": HOUR_ID,
        "clock": CLOCK,
        "station_id": station_id,
        "kind": "surge",
        "forecast_run_id": FORECAST_RUN_ID,
        "trips_real": 30,
        "trips_bottom": 8.0,
        "trips_middle": 14.0,
        "trips_top": 21.0,
        "pickups_real": 20,
        "pickups_bottom": 4.0,
        "pickups_middle": 7.0,
        "pickups_top": 11.0,
        "outcome": "sent",
        "explained": "explained",
    } | changed


def _decision(station_id: int, run_id: uuid.UUID | None, **changed: object) -> dict[str, Any]:
    """A `decisions` row: the agent added 4 bikes now, with no reports."""
    return {
        "hour_id": HOUR_ID,
        "clock": CLOCK,
        "station_id": station_id,
        "source": "agent",
        "agent_run_id": run_id,
        "on_need_list": True,
        "anomaly_fired": False,
        "decision": None,
        "direction": "add_bikes",
        "bikes_needed": 4,
        "by_when": "now",
        "deadline_ts": CLOCK,
        "reason": "Add 4 bikes [context].",
        "reports": [],
        "saved_at": CLOCK + datetime.timedelta(minutes=10),
    } | changed


def _call(call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """One tool call in an assistant message, as the chat completions API sends it."""
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _assistant(thinking: str, *calls: dict[str, Any], text: str = "") -> dict[str, Any]:
    """An assistant message with Mistral's thinking chunk, optional text and tool calls."""
    content: list[dict[str, Any]] = [
        {"type": "thinking", "thinking": [{"type": "text", "text": thinking}]}
    ]
    if text:
        content.append({"type": "text", "text": text})
    return {"role": "assistant", "content": content, "tool_calls": list(calls)}


def _tool_message(call_id: str, name: str, result: object) -> dict[str, Any]:
    """The tool result message that goes back to the model."""
    return {"role": "tool", "name": name, "tool_call_id": call_id, "content": json.dumps(result)}


QUERY_RESULT: Final = {
    "id": "q1",
    "row_count": 2,
    "columns": ["ts", "bikes"],
    "rows": [["2026-12-04T07:00:00+00:00", 3], ["2026-12-04T08:00:00+00:00", 2]],
}
SEARCH_RESULT: Final = {
    "results": [
        {
            "id": "w1",
            "title": "Marché de Noël",
            "url": "https://example.org/a",
            "publishedDate": None,
            "highlights": ["Opens at 14:00."],
        },
        {
            "id": "w2",
            "title": "Manifestation",
            "url": "https://example.org/b",
            "publishedDate": "2026-12-03",
            "highlights": ["Leaves République at 14:00."],
        },
    ]
}
REFUSED: Final = {"error": "[q4] is not a result of this run."}
# Run A's answer: add 4 bikes now.
ANSWER: Final = {
    "move": {
        "direction": "add_bikes",
        "bikes_needed": 4,
        "by_when": "now",
        "reason": REASON_A,
    },
    "reports": [
        {"kind": "faulty_bikes", "faulty_bikes_count": 3, "reason": "3 bikes never left [q1]."}
    ],
}
OLD_ANSWER: Final = ANSWER | {"note_for_next_run": "No strike today [q1]."}
NUDGE: Final = "Carry on with query_data or web_search if you need more, then end the run."


def _run_a_messages() -> list[dict[str, Any]]:
    """Station A's whole conversation: query, search, text only, refusal, answer."""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": CONTEXT_A},
        _assistant("Look at the station first.", _call("c1", "query_data", {"query": SQL})),
        _tool_message("c1", "query_data", QUERY_RESULT),
        _assistant("Now the news.", _call("c2", "web_search", {"query": "Paris marche"})),
        _tool_message("c2", "web_search", SEARCH_RESULT),
        _assistant("I have enough.", text="I will add 4 bikes."),
        {"role": "user", "content": NUDGE},
        _assistant("Submit.", _call("c3", "submit_decision", ANSWER | {"reports": []})),
        _tool_message("c3", "submit_decision", REFUSED),
        _assistant("Fix it.", _call("c4", "submit_decision", ANSWER)),
        _tool_message("c4", "submit_decision", {"accepted": True}),
    ]


def _tool_call(seq: int, tool: str, **changed: object) -> dict[str, Any]:
    """A `tool_calls` row of station A's run."""
    return {
        "agent_run_id": RUN_A,
        "seq": seq,
        "tool": tool,
        "result_id": None,
        "arguments": {},
        "objective": None,
        "ok": True,
        "error": None,
        "row_count": None,
        "duration_ms": 10 * seq,
        "result": None,
    } | changed


def _agent_run(run_id: uuid.UUID, station_id: int, **changed: object) -> dict[str, Any]:
    """An `agent_runs` row of a station run that ended well."""
    return {
        "agent_run_id": run_id,
        "station_id": station_id,
        "run_kind": "replay",
        "label": LABEL,
        "model": "mistral-large-4-0",
        "prompt_version": "station-test.1",
        "started_at": CLOCK + datetime.timedelta(minutes=8),
        "finished_at": CLOCK + datetime.timedelta(minutes=9, seconds=30),
        "turns": 5,
        "status": "ok",
        "error": None,
        "input_tokens": 120_000,
        "output_tokens": 4_000,
        "cost_usd": decimal.Decimal("0.092400"),
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": CONTEXT},
        ],
        "task": "station",
        "clock": CLOCK,
        "settings": None,
    } | changed


async def build(session_factory: SessionFactory) -> None:
    """Save the whole scene."""
    await save(session_factory, Station, [_station(i, s) for i, s in enumerate(STATIONS)])
    run = forecast_run(FORECAST_RUN_ID, CLOCK, run_kind="replay", label=LABEL)
    await save(session_factory, ForecastRun, [run])
    await save(
        session_factory,
        AgentHour,
        [
            _hour(HOUR_ID, CLOCK),
            _hour(
                MISSED_HOUR_ID,
                utc(12, 4, 10),
                status="missed",
                why="No forecast by 25 minutes past.",
                forecast_run_id=None,
                finished_at=None,
            ),
            # Another replay set, run on 3 December, before "trial".
            _hour(
                OLDER_HOUR_ID,
                utc(12, 3, 8),
                label=OLDER_LABEL,
                forecast_run_id=None,
            ),
            _hour(
                LIVE_HOUR_ID,
                CLOCK,
                run_kind="live",
                label=None,
                status="running",
                finished_at=None,
            ),
        ],
    )
    await save(
        session_factory,
        Need,
        [
            _need(A, 1),
            _need(C, 2),
            _need(H, 3),
            _need(B, 1, hour_id=LIVE_HOUR_ID),
        ],
    )
    await save(
        session_factory,
        Anomaly,
        [
            _anomaly(B),
            _anomaly(D, kind="quiet", outcome="held_back", explained=None),
            _anomaly(E),
            _anomaly(F, explained="not_explained"),
            _anomaly(G, kind="quiet"),
            _anomaly(H, outcome="held_back", explained=None),
        ],
    )
    await save(
        session_factory,
        AgentRun,
        [
            _agent_run(RUN_A, A, messages=_run_a_messages(), settings=SETTINGS_A),
            _agent_run(RUN_B, B),
            _agent_run(RUN_C, C, status="failed", error="The model call failed after retries."),
            _agent_run(RUN_E, E),
            _agent_run(RUN_F, F, status="turn_cap"),
            _agent_run(RUN_G, G),
            _agent_run(RUN_A_LATER, A, clock=utc(12, 4, 11)),
            _agent_run(RUN_A_LIVE, A, run_kind="live", label=None, clock=utc(12, 4, 7)),
            _agent_run(
                RUN_A_OTHER_SET,
                A,
                label=OLDER_LABEL,
                clock=utc(12, 4, 7),
                started_at=utc(12, 3, 8) + datetime.timedelta(minutes=8),
                finished_at=utc(12, 3, 8) + datetime.timedelta(minutes=9),
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": OLD_CONTEXT},
                    _assistant("As before.", _call("c1", "submit_decision", OLD_ANSWER)),
                    _tool_message("c1", "submit_decision", {"accepted": True}),
                ],
            ),
            # Run H ran under newer rules, so the trial set mixes two prompt versions.
            _agent_run(RUN_H, H, prompt_version=NEWER_PROMPT),
        ],
    )
    await save(
        session_factory,
        ToolCall,
        [
            _tool_call(
                1,
                "query_data",
                result_id="q1",
                arguments={"query": SQL, "objective": "Recent bike counts"},
                objective="Recent bike counts",
                row_count=2,
                result=QUERY_RESULT,
            ),
            _tool_call(
                2,
                "web_search",
                arguments={"query": "Paris marche", "objective": "Events nearby"},
                objective="Events nearby",
                row_count=2,
                result=SEARCH_RESULT,
            ),
            _tool_call(
                3,
                "submit_decision",
                arguments=ANSWER | {"reports": []},
                ok=False,
                error=REFUSED["error"],
                result=REFUSED,
            ),
            _tool_call(4, "submit_decision", arguments=ANSWER, result={"accepted": True}),
            _tool_call(
                1,
                "submit_decision",
                agent_run_id=RUN_A_OTHER_SET,
                arguments=OLD_ANSWER,
                result={"accepted": True},
            ),
        ],
    )
    await save(
        session_factory,
        StationDecision,
        [
            _decision(
                A,
                RUN_A,
                reason=REASON_A,
                reports=ANSWER["reports"],
            ),
            _decision(
                B,
                RUN_B,
                on_need_list=False,
                anomaly_fired=True,
                direction=None,
                bikes_needed=0,
                by_when=None,
                deadline_ts=None,
                reason="Nothing to move [context].",
                reports=[
                    {
                        "kind": "ordinary",
                        "faulty_bikes_count": None,
                        "reason": "The morning rush [context].",
                    }
                ],
            ),
            _decision(
                C,
                RUN_C,
                source="failed",
                direction=None,
                bikes_needed=0,
                by_when=None,
                deadline_ts=None,
                reason=None,
            ),
            _decision(
                E,
                RUN_E,
                on_need_list=False,
                anomaly_fired=True,
                bikes_needed=3,
                reports=[
                    {"kind": "ordinary", "faulty_bikes_count": None, "reason": "A rush [context]."}
                ],
            ),
            _decision(
                F,
                RUN_F,
                source="failed",
                on_need_list=False,
                anomaly_fired=True,
                direction=None,
                bikes_needed=0,
                by_when=None,
                deadline_ts=None,
                reason=None,
            ),
            # G: an anomaly only, no truck, but a dock fault for a technician.
            _decision(
                G,
                RUN_G,
                on_need_list=False,
                anomaly_fired=True,
                direction=None,
                bikes_needed=0,
                by_when=None,
                deadline_ts=None,
                reason="No truck needed [context].",
                reports=[
                    {
                        "kind": "station_fault",
                        "faulty_bikes_count": None,
                        "reason": "Three docks refuse returns [context].",
                    }
                ],
            ),
            # H: on the need list, the agent moved no bikes.
            _decision(
                H,
                RUN_H,
                direction=None,
                bikes_needed=0,
                by_when=None,
                deadline_ts=None,
                reason="Enough bikes for now [context].",
            ),
        ],
    )
