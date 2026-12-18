"""Grounded: does each claim in the agent's reasons come from the source it cites?"""

import datetime
import hashlib
import json
import uuid
from collections.abc import Mapping
from typing import Any

import pydantic
import pytest

from tests.agent.station_agent.factories import anomaly_facts
from velib.agent.station_agent.prompts.system_message import LOOKUP_TOOLS, system_prompt
from velib.evals.judges import ask_claude, groundedness, saved_runs
from velib.evals.judges.groundedness import Claims, Support
from velib.evals.saving import score_rows

QUERY_DATA_TEXT = LOOKUP_TOOLS[0]["function"]["description"]

RUN = uuid.UUID(int=7)
STATION_NAME = "Danton - Serpente"
STATION_PLACE = "Danton - Serpente, in the 6e arrondissement of Paris, at 48.8526, 2.3406"
CLOCK = datetime.datetime(2026, 12, 4, 8, tzinfo=datetime.UTC)
BRIEF = "# Context\n\nThe station holds 4 bikes of 20."
MOVE = "12 pick-ups in the last hour [q1]. A concert starts at 20:00 [w1]. Add bikes now."
REPORT = "The station holds 4 bikes [context]."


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
        "direction": "add_bikes",
        "bikes_needed": 4,
        "by_when": "now",
        "reason": MOVE,
    },
    "reports": [{"kind": "unusual_demand", "faulty_bikes_count": None, "reason": REPORT}],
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
        station_place=STATION_PLACE,
    )


GOOD_LISTS = {
    MOVE: Claims(claims=["12 pick-ups in the last hour", "A concert starts at 20:00"]),
    REPORT: Claims(claims=["The station holds 4 bikes"]),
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
        self.requests: list[ask_claude.Request[Any]] = []

    async def ask[AnswerT: pydantic.BaseModel](
        self, request: ask_claude.Request[AnswerT]
    ) -> ask_claude.Reply[AnswerT]:
        """Step 1 by the reason in the message, step 2 by the claim; "It says so." by default."""
        self.requests.append(request)
        if request.answer_type is Claims:
            key = next(reason for reason in self.lists if reason in request.user)
            outcome = _next(self.lists[key])
        else:
            key = next((c for c in self.support if f"<claim>\n{c}\n</claim>" in request.user), None)
            outcome = (
                _next(self.support[key]) if key else Support(why="It says so.", supported=True)
            )
        if isinstance(outcome, BaseException):
            raise outcome
        return ask_claude.Reply(outcome, ask_claude.Usage(100, 20, 0, 0))  # ty: ignore[invalid-argument-type] # scripted

    def asked(self, answer_type: type[pydantic.BaseModel]) -> list[ask_claude.Request[Any]]:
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


@pytest.mark.parametrize(
    ("reason", "claim", "labels"),
    [
        # Every fact before the sentence's bracket cites it.
        ("36 bikes, no free dock, full for 25 minutes [q1].", "no free dock", ["q1"]),
        # The next bracket in the sentence, not the one before it.
        ("Trips fell [q2], then rose sharply [w1, w2].", "then rose sharply", ["w1", "w2"]),
        # With none after it, the one before it in the same sentence.
        ("Trips fell [q2], to 0.5 an hour.", "to 0.5 an hour", ["q2"]),
        # A decimal point doesn't end a sentence.
        ("A rate of 2.5 [q1] then 0.5 pick-ups an hour.", "0.5 pick-ups an hour", ["q1"]),
        # "[q1]." ends the first sentence; the second has its own bracket.
        ("Full now [q1]. A concert at 20:00 [w1].", "Full now", ["q1"]),
        ("Full now [q1]. A concert at 20:00 [w1].", "A concert at 20:00", ["w1"]),
        # A sentence with no bracket takes nothing from the sentence before it.
        ("Full now [q1]. Riders keep coming.", "Riders keep coming", []),
        ("Full now [q1]! Riders keep coming? Yes.", "Riders keep coming", []),
        # A decimal point ends no sentence: the bracket after "2.5 hours" is the claim's.
        ("Bikes fell to 0 after 2.5 hours [q1]. Full later [w1].", "Bikes fell to 0", ["q1"]),
        # A bracket that is not a citation is not a label.
        ("Open until 22:00 [checked 12:00] [w6].", "Open until 22:00", ["w6"]),
    ],
)
def test_code_gives_each_claim_the_labels_of_its_own_sentence(
    reason: str, claim: str, labels: list[str]
) -> None:
    assert groundedness.labels_of(claim, reason) == labels


async def test_a_run_s_value_is_its_share_of_supported_claims() -> None:
    fake = _Fake(support={"A concert starts at 20:00": Support(why="No time.", supported=False)})

    found = await groundedness.ground(_run(), fake)
    row = score_rows.grounding(_run(), found)

    assert row == score_rows.EvalRow(
        "grounding",
        "replay",
        "trace-read-a",
        2 / 3,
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
                    "supported": False,
                    "why": "No time.",
                },
                {
                    "text": "The station holds 4 bikes",
                    "labels": ["context"],
                    "supported": True,
                    "why": "It says so.",
                },
            ],
            "prompt_version": groundedness.PROMPT_VERSION,
        },
        agent_run_id=RUN,
        clock=CLOCK,
        judged_by="claude-sonnet-5-5",
    )
    # Step 1 reads the move's reason and each report's reason, one call each.
    listed = fake.asked(Claims)
    assert [MOVE in request.user for request in listed] == [True, False]
    assert REPORT in listed[1].user
    # Haiku lists the claims; Sonnet checks each one.
    assert {(r.model, r.effort) for r in listed} == {("claude-haiku-5-5", "medium")}
    assert {(r.model, r.effort) for r in fake.asked(Support)} == {("claude-sonnet-5-5", "medium")}


async def test_each_step_is_priced_on_its_own_model() -> None:
    fake = _Fake()

    found = await groundedness.ground(_run(), fake)

    # Two lists on Haiku and three checks on Sonnet, each 100 tokens in and 20 out.
    lists = ask_claude.cost_usd(ask_claude.HAIKU, ask_claude.Usage(200, 40, 0, 0))
    checks = ask_claude.cost_usd(ask_claude.SONNET, ask_claude.Usage(300, 60, 0, 0))
    assert found.cost_usd == pytest.approx(lists + checks)


async def test_a_run_with_no_claims_has_no_share_but_keeps_its_row() -> None:
    keep = "Add the 4 bikes the forecast calls for."
    answer = {**ANSWER, "move": {**ANSWER["move"], "reason": keep}, "reports": []}
    fake = _Fake({keep: Claims(claims=[])})

    found = await groundedness.ground(_run(answer), fake)
    row = score_rows.grounding(_run(answer), found)

    assert (row.value, row.details) == (
        None,
        {"claims": [], "prompt_version": groundedness.PROMPT_VERSION},
    )
    assert fake.asked(Support) == []


async def test_step_2_gets_the_claim_its_reason_station_time_and_labels_content_only() -> None:
    fake = _Fake()

    await groundedness.ground(_run(), fake)

    (concert,) = [
        r for r in fake.asked(Support) if "<claim>\nA concert starts at 20:00\n" in r.user
    ]
    assert f"<station>{STATION_PLACE}</station>" in concert.user
    for shown in ("Doors open at 20:00.", MOVE, STATION_NAME, "Friday 4 December 2026, 09:00"):
        assert shown in concert.user
    for elsewhere in ("Metro strike", '"rows": [[12]]', "holds 4 bikes of 20", REPORT):
        assert elsewhere not in concert.user
    assert "THE AGENT'S INSTRUCTIONS" not in concert.user + "".join(concert.system)


def test_step_2_writes_why_before_supported() -> None:
    assert list(Support.model_fields) == ["why", "supported"]


async def test_a_claim_in_a_sentence_with_no_bracket_is_unsupported_and_not_checked() -> None:
    move = "12 pick-ups in the last hour [q1]. Riders will keep coming."
    fake = _Fake(
        {
            move: Claims(claims=["12 pick-ups in the last hour", "Riders will keep coming"]),
            REPORT: GOOD_LISTS[REPORT],
        }
    )

    found = await groundedness.ground(
        _run({**ANSWER, "move": {**ANSWER["move"], "reason": move}}), fake
    )

    assert found.value == 2 / 3
    assert found.claims[1] == {
        "text": "Riders will keep coming",
        "labels": [],
        "supported": False,
        "why": "No agent citation.",
    }
    assert not any("<claim>\nRiders will keep coming" in r.user for r in fake.asked(Support))


async def test_a_list_with_a_text_not_in_the_reason_is_asked_once_more() -> None:
    bad = Claims(claims=["12 pick-ups in the past hour"])
    fake = _Fake({MOVE: [bad, GOOD_LISTS[MOVE]], REPORT: GOOD_LISTS[REPORT]})

    found = await groundedness.ground(_run(), fake)

    asked = [request.user for request in fake.asked(Claims) if MOVE in request.user]
    assert len(asked) == 2
    # The second try is told which text was wrong; the first has nothing to be told.
    assert "12 pick-ups in the past hour" not in asked[0]
    assert "12 pick-ups in the past hour" in asked[1]
    assert found.value == 1


async def test_a_list_that_fails_the_check_twice_means_the_run_is_not_judged() -> None:
    bad = Claims(claims=["nothing like the reason"])
    fake = _Fake({MOVE: [bad, bad], REPORT: GOOD_LISTS[REPORT]})

    with pytest.raises(ask_claude.CallFailed):
        await groundedness.ground(_run(), fake)


async def test_a_check_cut_off_twice_means_the_run_is_not_judged() -> None:
    cut = ask_claude.CutOff("max_tokens")
    fake = _Fake(support={"A concert starts at 20:00": [cut, cut]})

    with pytest.raises(ask_claude.CallFailed, match="cut off"):
        await groundedness.ground(_run(), fake)


async def test_a_refused_check_means_the_run_is_not_judged() -> None:
    fake = _Fake(support={"A concert starts at 20:00": ask_claude.Refused("general_harms")})

    with pytest.raises(ask_claude.CallFailed, match="refused"):
        await groundedness.ground(_run(), fake)


def test_step_2_reads_times_by_the_rules_the_agent_was_given() -> None:
    """The checker gets query_data's own time rules, so the two can't disagree."""
    assert groundedness.AGENT_TIMES in QUERY_DATA_TEXT
    assert groundedness.AGENT_TIMES in groundedness.CHECK_INSTRUCTIONS
    for rule in (
        "08:00 UTC is the hour from 08:00 to 09:00 in Paris",
        "15-minute row",
    ):
        assert rule in " ".join(groundedness.CHECK_INSTRUCTIONS.split())


def test_step_2_quotes_the_agents_own_words_for_readings() -> None:
    """The checker reads readings as minutes in the words the agent was given, so the two can't disagree."""
    agent = " ".join(f"{system_prompt(anomaly_facts())} {QUERY_DATA_TEXT}".split())
    checker = " ".join(groundedness.CHECK_INSTRUCTIONS.split())

    assert groundedness.AGENT_READINGS in agent
    assert groundedness.AGENT_READINGS in checker
    for rule in (
        "END of that hour",
        "showed none",
        "through those hours",
    ):
        assert rule in checker


def test_step_1_lists_only_whole_facts_not_causes_meanings_or_scene_words() -> None:
    lister = " ".join(groundedness.LIST_INSTRUCTIONS.split())

    for rule in (
        "what caused something",
        "what it means",
        "what will follow",
        "a subject and what is said about it",
        "set the scene",
    ):
        assert rule in lister


def test_step_2_is_lenient_it_fails_only_a_claim_that_would_mislead() -> None:
    """The judge's rule, word for word: plainly wrong or made up fails; the rest passes."""
    checker = " ".join(groundedness.CHECK_INSTRUCTIONS.split())

    assert "Answer one question: would this claim mislead the operator who reads it?" in checker
    assert "everything else. If you are unsure, answer true. These are all fine:" in checker
    assert "<station> gives the district this station is in." in checker
    assert "does the content support this claim?" not in checker
    # What comes after the question stays.
    assert checker.endswith(
        "Give why, in one sentence of plain English, then supported, true or false."
    )


@pytest.mark.parametrize(
    ("code", "latitude", "longitude", "place"),
    [
        (
            "20123",
            48.85391,
            2.40237,
            "Haies - Réunion, in the 20e arrondissement of Paris, at 48.8539, 2.4024",
        ),
        (
            "1001",
            48.86,
            2.34,
            "Haies - Réunion, in the 1er arrondissement of Paris, at 48.8600, 2.3400",
        ),
        (
            "9038",
            48.8832,
            2.3308,
            "Haies - Réunion, in the 9e arrondissement of Paris, at 48.8832, 2.3308",
        ),
        # Outside Paris's 20 districts, or no district in the code: left out.
        ("21004", 48.82, 2.27, "Haies - Réunion, at 48.8200, 2.2700"),
        ("92004", 48.82, 2.27, "Haies - Réunion, at 48.8200, 2.2700"),
        ("301", 48.82, 2.27, "Haies - Réunion, at 48.8200, 2.2700"),
        ("0123", 48.82, 2.27, "Haies - Réunion, at 48.8200, 2.2700"),
    ],
)
def test_the_station_is_named_with_its_district_and_coordinates(
    code: str, latitude: float, longitude: float, place: str
) -> None:
    assert saved_runs.station_place("Haies - Réunion", code, latitude, longitude) == place


# Each prompt version's exact words: its two instructions and both answer schemas. A wording
# change fails here until it gets a new PROMPT_VERSION and its own line.
WORDING = {
    "grounding-2026-12-16.6": "b9d4b94c5913d6936ca50c07431e2f0c7808aadb50a45be343bfc248ca093dbf",
    "grounding-2026-12-17.7": "a15093940df95bd0ca4cdc53a1b098bd5cb2c66ae462ba2adeeadacb27d8032c",
    # The same words, with step 2 moved from Haiku to Sonnet.
    "grounding-2026-12-17.8": "a15093940df95bd0ca4cdc53a1b098bd5cb2c66ae462ba2adeeadacb27d8032c",
    "grounding-2026-12-17.9": "2046e8d7bc9a147fe701b8a426ea0549d6e8dc0947dc0e297df24c1b0a72f54d",
    "grounding-2026-12-17.10": "6b418144eb0bfaa02723f4bade49c05e61ed71ed4b8ca533aa251b37ae5de806",
    "grounding-2026-12-18.11": "f3c440072b14aabf7cbcf206995217e9a3ec2430e660f5dc3cceb69d4b371ad1",
    "grounding-2026-12-18.12": "ee249cda277549c91703f12b426482ce8b44fc83a3ab1a6060e67152cd42117e",
}


def test_any_change_to_the_wording_needs_a_new_prompt_version() -> None:
    told = "\n".join(
        (
            groundedness.LIST_INSTRUCTIONS,
            groundedness.CHECK_INSTRUCTIONS,
            json.dumps(Claims.model_json_schema(), sort_keys=True),
            json.dumps(Support.model_json_schema(), sort_keys=True),
        )
    )

    assert WORDING.get(groundedness.PROMPT_VERSION) == hashlib.sha256(told.encode()).hexdigest()
