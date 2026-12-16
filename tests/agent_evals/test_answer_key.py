"""The answer-key judge: what it is told, its two tools and their cap, and when it gives no key.

Every test runs on a fake client and fake tools: no real call, no database.
"""

import datetime
import json
import types
from typing import Any

import anthropic
import httpx2
import pydantic
import pytest

from velib.agent.evals import answer_key, claude
from velib.agent.review.search import SearchFailed, SearchResponse, WebResult
from velib.agent.review.sql import QueryFailed, QueryResult

DAY = datetime.date(2026, 12, 10)
STATION = answer_key.StationDay(station_id=129025451, name="Douai - Bruxelles", day=DAY)
FAULT = answer_key.Problem(
    kind="station_fault",
    from_hour="09:00",
    until_hour="11:00",
    visible_from="10:00",
    evidence="No trips 09:00-12:00 with 12 bikes and 10 free docks [q1].",
    certainty="sure",
)


def _usage() -> types.SimpleNamespace:
    return types.SimpleNamespace(
        input_tokens=1000,
        output_tokens=100,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
    )


def _turn(*blocks: Any, stop_reason: str = "tool_use") -> types.SimpleNamespace:
    """One reply of `messages.create`."""
    return types.SimpleNamespace(content=list(blocks), stop_reason=stop_reason, usage=_usage())


def _use(n: int, name: str, **arguments: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(type="tool_use", id=f"use{n}", name=name, input=arguments)


def _text(text: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(type="text", text=text)


def _key(*problems: answer_key.Problem, stop_reason: str = "end_turn") -> types.SimpleNamespace:
    """The reply of the last call, `messages.parse`."""
    parsed = answer_key.AnswerKey(problems=list(problems))
    return types.SimpleNamespace(stop_reason=stop_reason, parsed_output=parsed, usage=_usage())


class _Messages:
    """The client's `messages`: gives `turns` in order to `create`, then `last` to `parse`."""

    def __init__(self, turns: list[Any], last: Any) -> None:
        self.turns = list(turns)
        self.last = last
        self.created: list[dict[str, Any]] = []
        self.parsed: list[dict[str, Any]] = []

    async def create(self, **sent: Any) -> Any:
        """Record the call; give or raise the next turn."""
        self.created.append(json.loads(json.dumps(sent, default=_plain)))
        outcome = self.turns.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def parse(self, **sent: Any) -> Any:
        """Record the call; give or raise the key's reply."""
        self.parsed.append(json.loads(json.dumps(sent, default=_plain)))
        if isinstance(self.last, BaseException):
            raise self.last
        return self.last


def _plain(value: Any) -> Any:
    """What the fakes record of an object the client would send."""
    if isinstance(value, types.SimpleNamespace):
        return vars(value)
    if isinstance(value, type):
        return value.__name__
    return str(value)


class _Tools:
    """Fake look-ups: every query gives one row, every search one page; or fail when told."""

    def __init__(self, *, fail: bool = False, row: Any = 0, published: str | None = None) -> None:
        self.fail = fail
        self.row = row
        self.published = published
        self.queries: list[str] = []
        self.searches: list[str] = []

    async def query(self, sql: str) -> QueryResult:
        """Record the query; one row, or a refusal."""
        self.queries.append(sql)
        if self.fail:
            raise QueryFailed('relation "decisions" does not exist')
        return QueryResult(columns=["value"], rows=[[1, self.row]])

    async def search(self, query: str, objective: str) -> SearchResponse:
        """Record the search; one page, or a failure."""
        self.searches.append(query)
        if self.fail:
            raise SearchFailed("The search service answered 500: no reason given")
        page = WebResult(
            url="https://example.org/travaux",
            title="Travaux",
            highlights=["x"],
            publishedDate=self.published,
        )
        return SearchResponse(results=[page], cost_usd=0.005)


def _client(turns: list[Any], last: Any) -> tuple[Any, _Messages]:
    """A fake client whose `messages` gives `turns`, then `last`."""
    messages = _Messages(turns, last)
    return types.SimpleNamespace(messages=messages), messages


async def _no_wait(_seconds: float) -> None:
    return None


async def test_the_judge_is_told_the_day_and_that_it_sees_the_day_and_after() -> None:
    client, messages = _client([_turn(_text("Done."), stop_reason="end_turn")], _key(FAULT))

    found = await answer_key.judge(client, _Tools(), STATION)

    (first,) = messages.created
    system = " ".join(part["text"] for part in first["system"])
    asked = first["messages"][0]["content"]
    assert "Douai - Bruxelles" in asked
    assert "129025451" in asked
    assert "Thursday 10 December 2026" in asked
    assert "after it" in system
    assert "no cutoff" in system
    # The kinds it may give, each with its meaning; faulty_bikes was dropped.
    for kind in answer_key.KINDS:
        assert f"`{kind}`" in system
    assert "faulty_bikes" not in answer_key.KINDS
    assert "faulty" not in system
    # The agent's own words are never sent: no report, move, reason or note.
    for word in ("submit_decision", "note for the next run", "reason"):
        assert word not in asked
    assert first["model"] == claude.SONNET
    assert found.key.problems == [FAULT]


async def test_each_look_up_goes_to_its_tool_and_its_result_comes_back_labelled() -> None:
    turns = [
        _turn(
            _use(1, "query_data", query="SELECT 1", objective="trips"),
            _use(2, "web_search", query="travaux rue de Douai", objective="works"),
        ),
        _turn(_text("Done."), stop_reason="end_turn"),
    ]
    client, messages = _client(turns, _key(FAULT))
    tools = _Tools()

    found = await answer_key.judge(client, tools, STATION)

    assert (tools.queries, tools.searches) == (["SELECT 1"], ["travaux rue de Douai"])
    results = messages.created[1]["messages"][-1]["content"]
    shown = [json.loads(result["content"]) for result in results]
    assert [result["tool_use_id"] for result in results] == ["use1", "use2"]
    assert shown[0]["id"] == "q1"
    assert shown[1]["results"][0]["id"] == "w1"
    assert [lookup.tool for lookup in found.lookups] == ["query_data", "web_search"]
    assert found.search_cost_usd == pytest.approx(0.005)
    # The last call asks for the key, with no tool allowed.
    assert messages.parsed[0]["tool_choice"] == {"type": "none"}
    assert found.cost_usd > 0


async def test_a_failed_look_up_comes_back_to_the_judge_as_an_error_not_a_failure() -> None:
    turns = [
        _turn(_use(1, "query_data", query="SELECT * FROM decisions", objective="x")),
        _turn(_use(2, "web_search", query="grève", objective="strike")),
        _turn(_text("Done."), stop_reason="end_turn"),
    ]
    client, messages = _client(turns, _key())

    found = await answer_key.judge(client, _Tools(fail=True), STATION)

    errors = [
        json.loads(messages.created[n]["messages"][-1]["content"][0]["content"]) for n in (1, 2)
    ]
    assert ["error" in error for error in errors] == [True, True]
    assert found.key.problems == []


async def test_after_the_cap_every_look_up_is_refused_and_the_key_is_asked_for() -> None:
    many = [
        _turn(_use(n, "query_data", query=f"SELECT {n}", objective="x"))
        for n in range(answer_key.MAX_LOOKUPS + 5)
    ]
    client, messages = _client(many, _key(FAULT))
    tools = _Tools()

    found = await answer_key.judge(client, tools, STATION)

    assert len(tools.queries) == answer_key.MAX_LOOKUPS
    assert len(found.lookups) == answer_key.MAX_LOOKUPS
    assert len(messages.parsed) == 1
    # The judge is told why the key is asked for now.
    last = messages.parsed[0]["messages"][-1]["content"]
    assert "No look-ups are left" in json.dumps(last)


def _rate_limited() -> anthropic.RateLimitError:
    """The API's 429, asking for a 3-second wait."""
    request = httpx2.Request("POST", "https://api.invalid")
    response = httpx2.Response(429, headers={"retry-after": "3"}, request=request)
    return anthropic.RateLimitError("rate limited", response=response, body=None)


async def test_a_rate_limit_waits_and_costs_nothing() -> None:
    turns = [_rate_limited(), _turn(_text("Done."), stop_reason="end_turn")]
    client, _ = _client(turns, _key(FAULT))

    found = await answer_key.judge(client, _Tools(), STATION, wait=_no_wait)

    assert found.key.problems == [FAULT]


@pytest.mark.parametrize(
    ("turns", "last"),
    [
        ([anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x.invalid"))], None),
        ([_turn(_text("No."), stop_reason="refusal")], None),
        ([_turn(_text("..."), stop_reason="max_tokens")], None),
        ([_turn(_text("Done."), stop_reason="end_turn")], _key(stop_reason="refusal")),
        ([_turn(_text("Done."), stop_reason="end_turn")], _key(stop_reason="max_tokens")),
        (
            [_turn(_text("Done."), stop_reason="end_turn")],
            types.SimpleNamespace(stop_reason="end_turn", parsed_output=None, usage=_usage()),
        ),
        (
            [_turn(_text("Done."), stop_reason="end_turn")],
            pydantic.ValidationError.from_exception_data("AnswerKey", []),
        ),
    ],
    ids=["network", "refused", "cut-off", "key-refused", "key-cut-off", "no-key", "bad-key"],
)
async def test_a_failed_call_means_not_judged_never_an_empty_key(
    turns: list[Any], last: Any
) -> None:
    client, _ = _client(turns, last)

    with pytest.raises(claude.CallFailed):
        await answer_key.judge(client, _Tools(), STATION)


@pytest.mark.parametrize(
    "changed",
    [
        {"from_hour": "9:00"},
        {"from_hour": "09:30"},
        {"until_hour": "08:00"},
        {"visible_from": "25:00"},
        {"kind": "ordinary"},
        {"certainty": "maybe"},
        {"evidence": ""},
        {"kind": "faulty_bikes"},
        {"faulty_bikes_count": 3},
    ],
)
def test_a_problem_that_does_not_fit_together_is_refused(changed: dict[str, Any]) -> None:
    with pytest.raises(pydantic.ValidationError):
        answer_key.Problem.model_validate(FAULT.model_dump() | changed)


def test_one_hour_has_from_equal_to_until_and_visible_from_may_be_null() -> None:
    one = answer_key.Problem.model_validate(
        FAULT.model_dump() | {"until_hour": "09:00", "visible_from": None}
    )

    assert (one.from_hour, one.until_hour, one.visible_from) == ("09:00", "09:00", None)


async def test_a_held_out_week_is_named_in_the_task_when_given() -> None:
    held = answer_key.StationDay(
        station_id=129025451,
        name="Douai - Bruxelles",
        day=DAY,
        held_out_from=datetime.date(2026, 12, 12),
    )
    client, messages = _client([_turn(_text("Done."), stop_reason="end_turn")], _key())

    await answer_key.judge(client, _Tools(), held)

    asked = messages.created[0]["messages"][0]["content"]
    assert "from Saturday 12 December 2026 on are held out" in asked
    # With none given, the task names none.
    client, messages = _client([_turn(_text("Done."), stop_reason="end_turn")], _key())
    await answer_key.judge(client, _Tools(), STATION)
    assert "held out" not in messages.created[0]["messages"][0]["content"]


def test_the_judge_is_told_how_to_finish_and_what_a_full_look_covers() -> None:
    told = " ".join(answer_key.INSTRUCTIONS.split())

    for rule in (
        "stop calling tools",
        "the same weekday",
        "15-minute",
        "search the web",
        "before you conclude",
    ):
        assert rule in told
    assert answer_key.PROMPT_VERSION == "answer-key-2026-12-16.3"


async def test_a_call_to_a_tool_that_does_not_exist_is_told_so_and_costs_no_look_up() -> None:
    turns = [
        _turn(_use(1, "submit_answer", problems="[]")),
        _turn(_text("Done."), stop_reason="end_turn"),
    ]
    client, messages = _client(turns, _key())

    found = await answer_key.judge(client, _Tools(), STATION)

    shown = json.loads(messages.created[1]["messages"][-1]["content"][0]["content"])
    assert "no tool named submit_answer" in shown["error"]
    assert "stop calling tools" in shown["error"]
    assert found.lookups == []


async def test_turns_are_capped_too_so_calls_to_no_tool_cannot_loop_for_ever() -> None:
    endless = [
        _turn(_use(n, "submit_answer", problems="[]")) for n in range(answer_key.MAX_TURNS + 5)
    ]
    client, messages = _client(endless, _key())

    await answer_key.judge(client, _Tools(), STATION)

    assert len(messages.created) == answer_key.MAX_TURNS
    assert len(messages.parsed) == 1


HELD = answer_key.StationDay(
    station_id=129025451,
    name="Douai - Bruxelles",
    day=DAY,
    held_out_from=datetime.date(2026, 12, 12),
)


@pytest.mark.parametrize(
    ("tools", "station", "read"),
    [
        # 00:30 UTC on the 12th is 01:30 Paris: held out.
        (_Tools(row="2026-12-12T00:30:00+00:00"), HELD, "look-up 2 (query_data)"),
        # A Paris date in the week.
        (_Tools(row=["2026-12-13", 4]), HELD, "look-up 2 (query_data)"),
        (_Tools(published="2026-12-14T08:00:00.000Z"), HELD, "look-up 1 (web_search)"),
        # 23:00 Paris on the 11th, and the day before: not held out.
        (_Tools(row="2026-12-11T22:00:00+00:00", published="2026-12-11"), HELD, None),
        # No held-out date (the live week): no check.
        (_Tools(row="2026-12-14T00:00:00+00:00"), STATION, None),
    ],
    ids=["utc-time", "paris-date", "page", "just-before", "no-held-out-date"],
)
async def test_a_run_that_read_the_held_out_week_is_not_judged(
    tools: _Tools, station: answer_key.StationDay, read: str | None
) -> None:
    turns = [
        _turn(_use(1, "web_search", query="travaux", objective="o")),
        _turn(_use(2, "query_data", query="SELECT 1", objective="o")),
        _turn(_text("Done."), stop_reason="end_turn"),
    ]
    client, _ = _client(turns, _key())

    if read is None:
        await answer_key.judge(client, tools, station)
        return
    with pytest.raises(
        answer_key.HeldOutRead, match=read.replace("(", r"\(").replace(")", r"\)")
    ) as raised:
        await answer_key.judge(client, tools, station)
    # Its look-ups and cost are kept for the record.
    assert len(raised.value.result.lookups) == 2
    assert isinstance(raised.value, claude.CallFailed)
