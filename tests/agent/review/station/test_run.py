"""One station run end to end: a scripted model, the real loop and tools, a real Postgres."""

import json
import uuid
from typing import Any

from tests.agent.review.fakes import ListedSearch, ScriptedModel, call, pages, says
from tests.agent.review.station.factories import CLOCK, anomaly_facts, station_facts
from velib.agent.review import loop
from velib.agent.review.station.answer import final_move
from velib.agent.review.station.prompt import LOOKUP_TOOLS
from velib.agent.review.station.task import StationTask
from velib.agent.review.tools import queries, sql

RUN_ID = uuid.UUID("00000000-0000-4000-8000-000000000002")
TRIPS = "select sum(pickups) as total from rides where station_id = 7 limit 1"
KEEP_MOVE = {"decision": "keep", "direction": None, "bikes_needed": None, "by_when": None}


def tool_content(message: dict[str, Any]) -> dict[str, Any]:
    """The JSON a tool message carries."""
    assert message["role"] == "tool"
    return json.loads(message["content"])


async def run(
    task: StationTask, scripted: ScriptedModel, runner: sql.QueryRunner
) -> loop.RunRecord:
    """Run `task` with `scripted` as the model."""
    return await loop.run_task(
        task,
        agent_run_id=RUN_ID,
        model=scripted,
        queries=queries.ClockedQueries(runner, CLOCK),
        search=ListedSearch(pages("Marché de Noël, place du Châtelet")),
        clock=lambda: CLOCK,
    )


async def test_a_bad_label_is_refused_by_name_and_the_fixed_answer_is_accepted(
    runner: sql.QueryRunner,
) -> None:
    task = StationTask(station_facts())
    bad = {
        "move": KEEP_MOVE | {"reason": "Pick-ups total 60 [q1]."},
        "reports": [{"kind": "station_fault", "reason": "Frozen since 09:00 [q4]."}],
        "note_for_next_run": None,
    }
    good = {
        "move": KEEP_MOVE | {"reason": "Pick-ups total 60 [q1], as usual [context]."},
        "reports": [{"kind": "station_fault", "reason": "No pick-up for hours [q1]."}],
        # A label in the note, even one that names no result, is never refused.
        "note_for_next_run": "Checked at 14:00 [q4].",
    }
    scripted = ScriptedModel(
        says(call("query_data", "c1", query=TRIPS, objective="Pick-ups at the station so far?")),
        says(call("submit_decision", "c2", **bad)),
        says(call("submit_decision", "c3", **good)),
    )

    record = await run(task, scripted, runner)

    assert (record.status, record.task, record.turns) == ("ok", "station", 3)
    assert record.messages[:2] == [
        {"role": "system", "content": task.system_prompt},
        {"role": "user", "content": task.brief},
    ]
    assert scripted.tools[0] == (*LOOKUP_TOOLS, task.final_tool)
    assert tool_content(record.messages[3])["rows"] == [[60]]
    assert tool_content(record.messages[5]) == {"error": "[q4] is not a result of this run."}
    assert tool_content(record.messages[7]) == {"accepted": True}
    assert record.answer == good

    query, refused, accepted = record.tool_calls
    assert (query.result_id, query.objective) == ("q1", "Pick-ups at the station so far?")
    assert query.arguments == {"query": TRIPS, "objective": "Pick-ups at the station so far?"}
    assert (refused.ok, refused.error) == (False, "[q4] is not a result of this run.")
    assert accepted.ok

    # The job turns the accepted answer into the saved move: code's proposal, with the reports.
    saved = final_move(task.facts, task.answer_type.model_validate(record.answer))
    assert (saved.decision, saved.direction, saved.bikes_needed, saved.by_when) == (
        "keep",
        "remove_bikes",
        6,
        "15:00",
    )
    assert saved.reports[0].model_dump() == {
        "kind": "station_fault",
        "reason": "No pick-up for hours [q1].",
    }


async def test_a_parts_problem_and_a_kind_not_offered_both_come_back(
    runner: sql.QueryRunner,
) -> None:
    task = StationTask(anomaly_facts())
    keep_with_number = {"move": KEEP_MOVE | {"bikes_needed": 3, "reason": "x"}, "reports": [
        {"kind": "ordinary", "reason": "Rain [context]."}],
        "note_for_next_run": None}  # fmt: skip
    scripted = ScriptedModel(
        says(
            call(
                "submit_decision",
                "c1",
                move=KEEP_MOVE | {"reason": "x"},
                reports=[],
                note_for_next_run=None,
            )
        ),
        says(call("submit_decision", "c2", **keep_with_number)),
        says(
            call(
                "submit_decision",
                "c3",
                move=KEEP_MOVE | {"reason": "Nothing to move."},
                reports=keep_with_number["reports"],
                note_for_next_run=None,
            )
        ),
    )

    record = await run(task, scripted, runner)

    assert record.status == "ok"
    # An anomaly run with no report is refused by the schema's own minItems.
    assert "reports" in (record.tool_calls[0].error or "")
    assert "move.bikes_needed" in (record.tool_calls[1].error or "")
