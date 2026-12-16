"""Grounded: does each claim in the agent's reasons come from the source it cites?"""

import datetime
import json
import uuid
from collections.abc import Mapping
from typing import Any

import pydantic
import pytest

from velib.agent.evals import claude, eval_rows, grounding, saved_runs
from velib.agent.evals.grounding import Claim, Claims, Support

RUN = uuid.UUID(int=7)
CLOCK = datetime.datetime(2026, 12, 4, 8, tzinfo=datetime.UTC)
BRIEF = "# Context\n\nThe station holds 4 bikes of 20."
MOVE = "12 pick-ups in the last hour [q1]. A concert starts at 20:00 [w1]. Add bikes now."
REPORT = "The station holds 4 bikes [context]."
NOTE = "Check the concert again [w1]."


def _call(call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _tool(call_id: str, name: str, result: dict[str, Any]) -> dict[str, Any]:
    return {"role": "tool", "name": name, "tool_call_id": call_id, "content": json.dumps(result)}


MESSAGES: list[dict[str, Any]] = [
    {"role": "system", "content": "THE AGENT'S INSTRUCTIONS"},
    {"role": "user", "content": BRIEF},
    {
        "role": "assistant",
        "content": "Look at the trips.",
        "tool_calls": [_call("a1", "query_data", {"query": "SELECT 12", "objective": "trips"})],
    },
    _tool("a1", "query_data", {"id": "q1", "row_count": 1, "columns": ["n"], "rows": [[12]]}),
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [_call("a2", "web_search", {"query": "concert", "objective": "events"})],
    },
    _tool(
        "a2",
        "web_search",
        {
            "results": [
                {"id": "w1", "title": "Concert", "highlights": ["Doors open at 20:00."]},
                {"id": "w2", "title": "Strike", "highlights": ["Metro strike on line 4."]},
            ]
        },
    ),
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [_call("a3", "query_data", {"query": "SELECT nope", "objective": "x"})],
    },
    _tool("a3", "query_data", {"error": "column nope does not exist"}),
]

ANSWER: dict[str, Any] = {
    "move": {
        "decision": "change",
        "direction": "add_bikes",
        "bikes_needed": 4,
        "by_when": "now",
        "reason": MOVE,
    },
    "reports": [{"kind": "unusual_demand", "faulty_bikes_count": None, "reason": REPORT}],
    "note_for_next_run": NOTE,
}


def _run(
    answer: dict[str, Any] = ANSWER, messages: list[dict[str, Any]] = MESSAGES
) -> saved_runs.SavedRun:
    return saved_runs.SavedRun(
        agent_run_id=RUN,
        run_kind="replay",
        label="trace-read-a",
        clock=CLOCK,
        prompt_version="station-1",
        messages=messages,
        answer=answer,
    )


GOOD_LISTS = {
    MOVE: Claims(
        claims=[
            Claim(text="12 pick-ups in the last hour", labels=["q1"]),
            Claim(text="A concert starts at 20:00", labels=["w1"]),
        ]
    ),
    REPORT: Claims(claims=[Claim(text="The station holds 4 bikes", labels=["context"])]),
}


class _Fake:
    """Answers step 1 from `lists` (by reason) and step 2 from `support` (by claim).

    A list of answers for one key is given in turn, one per call, the last one again
    after that; an exception is raised.
    """

    def __init__(
        self,
        lists: Mapping[str, object] | None = None,
        support: Mapping[str, object] | None = None,
    ) -> None:
        self.lists = {key: _queue(value) for key, value in (lists or GOOD_LISTS).items()}
        self.support = {key: _queue(value) for key, value in (support or {}).items()}
        self.requests: list[claude.Request[Any]] = []

    async def ask[AnswerT: pydantic.BaseModel](
        self, request: claude.Request[AnswerT]
    ) -> claude.Reply[AnswerT]:
        """Step 1 by the reason in the message, step 2 by the claim; "It says so." by default."""
        self.requests.append(request)
        if request.answer_type is Claims:
            key = next(reason for reason in self.lists if reason in request.user)
            outcome = _next(self.lists[key])
        else:
            key = next((claim for claim in self.support if claim in request.user), None)
            outcome = (
                _next(self.support[key]) if key else Support(supported=True, why="It says so.")
            )
        if isinstance(outcome, BaseException):
            raise outcome
        return claude.Reply(outcome, claude.Usage(100, 20, 0, 0))  # ty: ignore[invalid-argument-type] # scripted

    def asked(self, answer_type: type[pydantic.BaseModel]) -> list[claude.Request[Any]]:
        return [request for request in self.requests if request.answer_type is answer_type]


def _next(queue: list[object]) -> object:
    """The next scripted answer; the last one is given again once the others are used."""
    return queue.pop(0) if len(queue) > 1 else queue[0]


def _queue(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else [value]


def test_each_label_holds_what_the_agent_saw_under_it() -> None:
    contents = saved_runs.label_contents(MESSAGES)

    # A failed call gets no label.
    assert set(contents) == {"context", "q1", "w1", "w2"}
    assert contents["context"] == BRIEF
    assert "SELECT 12" in contents["q1"]
    assert '"rows": [[12]]' in contents["q1"]
    # A page is the search's arguments and that page only, not the search's other pages.
    assert "Doors open at 20:00." in contents["w1"]
    assert '"query": "concert"' in contents["w1"]
    assert "Metro strike" not in contents["w1"]


async def test_a_run_whose_every_claim_has_a_label_and_support_is_grounded() -> None:
    fake = _Fake()

    found = await grounding.ground(_run(), fake)
    row = eval_rows.grounding(_run(), found)

    assert row == eval_rows.EvalRow(
        "grounding",
        "replay",
        "trace-read-a",
        1,
        {
            "claims": [
                {
                    "text": "12 pick-ups in the last hour",
                    "labels": ["q1"],
                    "supported": True,
                    "why": "It says so.",
                },
                {
                    "text": "A concert starts at 20:00",
                    "labels": ["w1"],
                    "supported": True,
                    "why": "It says so.",
                },
                {
                    "text": "The station holds 4 bikes",
                    "labels": ["context"],
                    "supported": True,
                    "why": "It says so.",
                },
            ],
            "prompt_version": grounding.PROMPT_VERSION,
        },
        agent_run_id=RUN,
        clock=CLOCK,
        judged_by="claude-haiku-5-5",
    )
    # Step 1 reads the move's reason and each report's reason, one call each; never the note.
    listed = fake.asked(Claims)
    assert [MOVE in request.user for request in listed] == [True, False]
    assert REPORT in listed[1].user
    assert not any(NOTE in request.user for request in fake.requests)
    assert {(request.model, request.effort) for request in fake.requests} == {
        ("claude-haiku-5-5", "medium")
    }


async def test_step_2_gets_the_claim_and_its_labels_content_and_nothing_else_from_the_run() -> None:
    fake = _Fake()

    await grounding.ground(_run(), fake)

    (concert,) = [r for r in fake.asked(Support) if "A concert starts at 20:00" in r.user]
    assert "Doors open at 20:00." in concert.user
    for elsewhere in ("Metro strike", '"rows": [[12]]', "holds 4 bikes of 20", MOVE):
        assert elsewhere not in concert.user
    assert "THE AGENT'S INSTRUCTIONS" not in concert.user + "".join(concert.system)


async def test_one_claim_with_no_label_fails_the_run_and_is_not_checked() -> None:
    move = "12 pick-ups in the last hour [q1]. Riders will keep coming."
    lists = {
        move: Claims(
            claims=[
                Claim(text="12 pick-ups in the last hour", labels=["q1"]),
                Claim(text="Riders will keep coming", labels=[]),
            ]
        ),
        REPORT: GOOD_LISTS[REPORT],
    }
    fake = _Fake(lists)

    found = await grounding.ground(
        _run({**ANSWER, "move": {**ANSWER["move"], "reason": move}}), fake
    )

    assert found.value == 0
    assert found.claims[1] == {
        "text": "Riders will keep coming",
        "labels": [],
        "supported": False,
        "why": "No label.",
    }
    assert not any("Riders will keep coming" in r.user for r in fake.asked(Support))


async def test_one_unsupported_claim_fails_the_run() -> None:
    fake = _Fake(support={"A concert starts at 20:00": Support(supported=False, why="No time.")})

    found = await grounding.ground(_run(), fake)

    assert found.value == 0
    assert [claim["supported"] for claim in found.claims] == [True, False, True]


async def test_reasons_with_no_claims_are_grounded() -> None:
    keep = "Keep code's move."
    answer = {**ANSWER, "move": {**ANSWER["move"], "reason": keep}, "reports": []}
    fake = _Fake({keep: Claims(claims=[])})

    found = await grounding.ground(_run(answer), fake)

    assert (found.value, found.claims) == (1, [])
    assert fake.asked(Support) == []


@pytest.mark.parametrize(
    "bad",
    [
        Claims(claims=[Claim(text="12 pick-ups in the past hour", labels=["q1"])]),
        Claims(claims=[Claim(text="12 pick-ups in the last hour", labels=["q2"])]),
        # w1 is in the reason but belongs to no claim.
        Claims(claims=[Claim(text="12 pick-ups in the last hour", labels=["q1"])]),
    ],
    ids=["text-not-in-the-reason", "label-not-in-the-reason", "label-left-out"],
)
async def test_a_list_that_fails_the_code_check_is_asked_once_more(bad: Claims) -> None:
    fake = _Fake({MOVE: [bad, GOOD_LISTS[MOVE]], REPORT: GOOD_LISTS[REPORT]})

    found = await grounding.ground(_run(), fake)

    assert [MOVE in request.user for request in fake.asked(Claims)].count(True) == 2
    assert found.value == 1


async def test_a_list_that_fails_the_check_twice_means_the_run_is_not_judged() -> None:
    bad = Claims(claims=[Claim(text="nothing like the reason", labels=["q1"])])
    fake = _Fake({MOVE: [bad, bad], REPORT: GOOD_LISTS[REPORT]})

    with pytest.raises(claude.CallFailed):
        await grounding.ground(_run(), fake)


async def test_a_check_cut_off_twice_means_the_run_is_not_judged() -> None:
    cut = claude.CutOff("max_tokens")
    fake = _Fake(support={"A concert starts at 20:00": [cut, cut]})

    with pytest.raises(claude.CallFailed, match="cut off"):
        await grounding.ground(_run(), fake)


async def test_a_refused_check_means_the_run_is_not_judged() -> None:
    fake = _Fake(support={"A concert starts at 20:00": claude.Refused("general_harms")})

    with pytest.raises(claude.CallFailed, match="refused"):
        await grounding.ground(_run(), fake)
