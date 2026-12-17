"""One review run, end to end: a scripted model, the real tools, a real Postgres."""

import datetime
import json
import uuid
from collections.abc import Sequence
from typing import Any

import pytest

from tests.agent.station_agent.draft_task import DRAFT_LOOKUP_TOOLS as LOOKUP_TOOLS
from tests.agent.station_agent.draft_task import SUBMIT_DECISION_TOOL, DraftTask, StationDraft
from tests.agent.station_agent.fakes import ListedSearch, ScriptedModel, call, pages, says
from velib.agent.station_agent import llm, loop
from velib.agent.station_agent.tools import query_data, run_sql, web_search

RUN_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
# 24 bikes in 25 docks; the draft takes 4 away.
STATION = StationDraft(station_id=7, docks=25, bikes_now=24, draft_move=-4)
SYSTEM = "You review one station's draft."
BRIEF = "Station 7: 25 docks, 24 bikes at 01:30. Draft: take 4 away."
BALANCE = "select sum(pickups) as total from rides where station_id = 7 limit 1"
T0 = datetime.datetime(2026, 11, 28, 0, 30, tzinfo=datetime.UTC)


def ticking_clock() -> loop.Clock:
    """A clock that reads T0 first, and one minute later each time after."""
    ticks = iter(range(1000))
    return lambda: T0 + datetime.timedelta(minutes=next(ticks))


async def run(
    scripted: ScriptedModel,
    runner: run_sql.QueryRunner,
    web: web_search.SearchBackend | None = None,
) -> loop.RunRecord:
    """Review the station above with `scripted` as the model."""
    return await loop.run_task(
        DraftTask(STATION, BRIEF, system_prompt=SYSTEM, prompt_version="test-1"),
        agent_run_id=RUN_ID,
        model=scripted,
        queries=query_data.ClockedQueries(runner, T0),
        search=web or ListedSearch(pages("Marche du 28 novembre")),
        clock=ticking_clock(),
    )


def answered(record: loop.RunRecord, field: str) -> Any:
    """One field of the accepted final answer; None if the run has none."""
    return (record.answer or {}).get(field)


def tool_content(message: dict[str, Any]) -> dict[str, Any]:
    """The JSON a tool message carries."""
    assert message["role"] == "tool"
    return json.loads(message["content"])


async def test_a_run_searches_queries_and_keeps_the_draft(runner: run_sql.QueryRunner) -> None:
    web = ListedSearch(pages("Marche du 28 novembre", "Trafic"))
    scripted = ScriptedModel(
        says(call("web_search", "c1", query="manifestation Paris", objective="Find the route.")),
        says(call("query_data", "c2", query=BALANCE, objective="Total pick-ups so far?")),
        says(
            call(
                "submit_decision",
                "c3",
                decision="keep",
                reason="A march starts at 14h [w1]. Pick-ups total 60 [q1], so 4 away stands.",
            )
        ),
    )
    record = await run(scripted, runner, web)

    assert (
        record.status,
        answered(record, "decision"),
        answered(record, "move"),
        record.error,
    ) == ("ok", "keep", None, None)
    assert (
        answered(record, "reason")
        == "A march starts at 14h [w1]. Pick-ups total 60 [q1], so 4 away stands."
    )
    assert (record.agent_run_id, record.task) == (RUN_ID, "draft_review")
    assert (record.model, record.prompt_version, record.turns) == ("scripted-model", "test-1", 3)
    assert (record.started_at, record.finished_at) == (T0, T0 + datetime.timedelta(minutes=1))
    # Three calls of 1,000 input tokens (100 of them cached) and 50 output tokens, plus one search.
    assert (record.input_tokens, record.output_tokens) == (3000, 150)
    one_call = (900 * 0.70 + 100 * 0.07 + 50 * 2.10) / 1_000_000
    assert record.cost_usd == pytest.approx(3 * one_call + 0.007)

    # The search got the model's own words, and each tool result reached the model.
    assert web.asked == [("manifestation Paris", "Find the route.")]
    assert [message["role"] for message in record.messages] == [
        "system", "user", "assistant", "tool", "assistant", "tool", "assistant", "tool",
    ]  # fmt: skip
    assert record.messages[:2] == [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": BRIEF},
    ]
    assert tool_content(record.messages[3]) == {
        "results": [
            {
                "id": "w1",
                "title": "Marche du 28 novembre",
                "url": "https://example.org/1",
                "publishedDate": "2026-11-27T09:00:00.000Z",
                "highlights": ["Départ à 14h de République."],
            },
            {
                "id": "w2",
                "title": "Trafic",
                "url": "https://example.org/2",
                "publishedDate": "2026-11-27T09:00:00.000Z",
                "highlights": ["Départ à 14h de République."],
            },
        ]
    }
    assert record.messages[3]["tool_call_id"] == "c1"
    assert record.messages[3]["name"] == "web_search"
    assert tool_content(record.messages[5]) == {
        "id": "q1",
        "row_count": 1,
        "rows": [{"total": 60}],
    }
    assert tool_content(record.messages[7]) == {"accepted": True}
    # On its third call the model saw its own two replies, unchanged, and both results.
    assert scripted.seen[2] == record.messages[:6]
    assert scripted.seen[2][2]["content"][0]["signature"] == "c2ln"
    assert scripted.cache_keys == [str(RUN_ID)] * 3
    assert scripted.tools == [(*LOOKUP_TOOLS, SUBMIT_DECISION_TOOL)] * 3
    # Every tool is strict: the API holds the model's arguments to the schema.
    assert [spec["function"]["strict"] for spec in scripted.tools[0]] == [True, True, True]

    calls = record.tool_calls
    assert [(c.seq, c.tool, c.result_id, c.ok, c.row_count) for c in calls] == [
        (1, "web_search", None, True, 2),
        (2, "query_data", "q1", True, 1),
        (3, "submit_decision", None, True, None),
    ]
    assert [c.objective for c in calls] == ["Find the route.", "Total pick-ups so far?", None]
    assert calls[1].arguments == {"query": BALANCE, "objective": "Total pick-ups so far?"}
    # The saved copy keeps the columns apart from the rows, as the activity page draws them.
    assert calls[1].result == {"id": "q1", "row_count": 1, "columns": ["total"], "rows": [[60]]}
    assert calls[0].result == tool_content(record.messages[3])
    assert all(c.error is None and c.duration_ms >= 0 for c in calls)


async def test_a_change_is_accepted_and_recorded_with_its_move(runner: run_sql.QueryRunner) -> None:
    scripted = ScriptedModel(
        says(call("web_search", query="marche", objective="route")),
        says(
            call(
                "submit_decision",
                decision="change",
                move=-22,
                reason="A march starts at 14h [w1]. The draft takes 4. I take 22, leaving 2.",
            )
        ),
    )
    record = await run(scripted, runner)
    assert (
        record.status,
        answered(record, "decision"),
        answered(record, "move"),
        record.turns,
    ) == ("ok", "change", -22, 2)


async def test_a_refused_decision_comes_back_as_text_and_the_run_carries_on(
    runner: run_sql.QueryRunner,
) -> None:
    scripted = ScriptedModel(
        # No real citation, a label from nowhere, and an overfull station.
        says(call("submit_decision", "c1", decision="change", move=5, reason="I expect 77 [q4].")),
        says(call("submit_decision", "c2", decision="keep", move=0, reason="Fine.")),
        says(call("submit_decision", "c3", decision="keep", reason="Nothing announced nearby.")),
    )
    record = await run(scripted, runner)
    assert (record.status, answered(record, "decision"), record.turns) == ("ok", "keep", 3)
    first, second = tool_content(record.messages[3]), tool_content(record.messages[5])
    assert "[q4] is not a result of this run." in first["error"]
    assert "29 bikes" in first["error"]
    assert "move must be null" in second["error"]
    assert [(c.seq, c.ok) for c in record.tool_calls] == [(1, False), (2, False), (3, True)]
    assert record.tool_calls[0].error == first["error"]
    assert record.tool_calls[0].arguments == {
        "decision": "change",
        "move": 5,
        "reason": "I expect 77 [q4].",
    }
    # The model saw the refusal before it tried again.
    assert tool_content(scripted.seen[1][-1]) == first


async def test_a_failed_query_gets_no_label(runner: run_sql.QueryRunner) -> None:
    scripted = ScriptedModel(
        says(call("query_data", query="select 77 from nowhere limit 1", objective="?")),
        says(call("submit_decision", decision="keep", reason="I expect 77 riders [q1].")),
        says(call("submit_decision", decision="keep", reason="Nothing announced nearby.")),
    )
    record = await run(scripted, runner)
    assert [c.ok for c in record.tool_calls] == [False, False, True]
    assert record.tool_calls[0].result_id is None
    assert (record.tool_calls[0].error or "").startswith("nowhere isn't available in query_data.")
    assert record.tool_calls[1].error == "[q1] is not a result of this run."


async def test_the_final_tool_may_be_retried_until_the_turns_run_out(
    runner: run_sql.QueryRunner,
) -> None:
    refused = [says(call("submit_decision", decision="keep", reason="Steady [q9]."))] * 60
    scripted = ScriptedModel(
        *refused, says(call("submit_decision", decision="keep", reason="Steady."))
    )
    record = await run(scripted, runner)
    assert (record.status, record.turns) == ("ok", 61)


async def test_result_ids_count_up_across_the_run(runner: run_sql.QueryRunner) -> None:
    web = ListedSearch(
        pages("a", "b"), web_search.SearchFailed("The search service answered 500: x"), pages("c")
    )
    scripted = ScriptedModel(
        says(call("web_search", query="one", objective="o")),
        says(call("web_search", query="two", objective="o")),
        says(call("web_search", query="three", objective="o")),
        says(call("query_data", query="select 1 limit 1", objective="a")),
        says(call("query_data", query="select nope limit 1", objective="b")),
        says(call("query_data", query="select 2 limit 1", objective="c")),
        says(call("submit_decision", decision="keep", reason="Quiet [w3] and steady [q2].")),
    )
    record = await run(scripted, runner, web)
    assert record.status == "ok"
    assert [page["id"] for page in tool_content(record.messages[3])["results"]] == ["w1", "w2"]
    assert tool_content(record.messages[5]) == {"error": "The search service answered 500: x"}
    assert [page["id"] for page in tool_content(record.messages[7])["results"]] == ["w3"]
    assert [c.result_id for c in record.tool_calls] == [None, None, None, "q1", None, "q2", None]
    assert [c.ok for c in record.tool_calls] == [True, False, True, True, False, True, True]
    # Two searches were paid for; the failed one cost nothing.
    assert record.cost_usd == pytest.approx(7 * says().cost_usd + 2 * 0.007)


async def test_exas_notices_reach_the_model_with_the_results(runner: run_sql.QueryRunner) -> None:
    notice = {"code": "RESTRICTIONS_RELAXED", "path": "/query", "message": "relaxed"}
    scripted = ScriptedModel(
        says(call("web_search", query="one", objective="o")),
        says(call("submit_decision", decision="keep", reason="Nothing announced nearby.")),
    )
    record = await run(scripted, runner, ListedSearch(pages("a", notices=[notice])))
    assert tool_content(record.messages[3])["notices"] == [notice]


async def test_a_run_stops_at_100_turns_with_no_decision(runner: run_sql.QueryRunner) -> None:
    scripted = ScriptedModel(says(call("query_data", query="select 1 limit 1", objective="x")))
    record = await run(scripted, runner)
    assert (record.status, record.turns, answered(record, "decision")) == ("turn_cap", 100, None)
    assert (answered(record, "move"), answered(record, "reason"), record.error) == (
        None,
        None,
        None,
    )
    assert len(scripted.seen) == 100
    assert len(record.tool_calls) == 100
    assert record.tool_calls[-1].result_id == "q100"
    assert record.input_tokens == 100_000


async def test_a_decision_on_the_100th_turn_still_counts(runner: run_sql.QueryRunner) -> None:
    looking = [says(call("query_data", query="select 1 limit 1", objective="x"))] * 99
    scripted = ScriptedModel(
        *looking, says(call("submit_decision", decision="keep", reason="Nothing nearby."))
    )
    record = await run(scripted, runner)
    assert (record.status, record.turns, answered(record, "decision")) == ("ok", 100, "keep")


async def test_a_model_call_that_fails_ends_the_run_as_failed(runner: run_sql.QueryRunner) -> None:
    scripted = ScriptedModel(
        says(call("query_data", query="select 1 limit 1", objective="x")),
        llm.ModelCallFailed("Mistral answered 500: boom"),
        says(call("submit_decision", decision="keep", reason="never reached")),
    )
    record = await run(scripted, runner)
    assert (record.status, record.error) == ("failed", "Mistral answered 500: boom")
    assert (record.turns, answered(record, "decision"), answered(record, "reason")) == (
        1,
        None,
        None,
    )
    # What happened before the failure is kept.
    assert [message["role"] for message in record.messages] == [
        "system",
        "user",
        "assistant",
        "tool",
    ]
    assert len(record.tool_calls) == 1
    assert (record.input_tokens, record.output_tokens) == (1000, 50)
    # Only the reply that came is timed; the failed call is not a reply.
    assert len(record.reply_seconds) == 1


async def test_the_model_cannot_set_a_search_cutoff_through_the_tools_arguments(
    runner: run_sql.QueryRunner,
) -> None:
    """A date limit is backend code's to set: a search that carries one is not run at all."""
    web = ListedSearch(pages("Marche du 28 novembre"))
    scripted = ScriptedModel(
        says(
            call(
                "web_search",
                "c1",
                query="marche Paris",
                objective="Find the route.",
                endPublishedDate="2027-01-01T00:00:00.000Z",
            )
        ),
        says(call("submit_decision", "c2", decision="keep", reason="Nothing announced nearby.")),
    )

    record = await run(scripted, runner, web)

    assert web.asked == []
    assert "endPublishedDate: Extra inputs" in tool_content(record.messages[3])["error"]
    assert record.status == "ok"


@pytest.mark.parametrize(
    ("bad_call", "said"),
    [
        (call("look_up_weather", city="Paris"), "no tool named look_up_weather"),
        (call("query_data", query="select 1"), "objective: Field required"),
        (call("query_data", query="select 1", objective="x", limit=5), "limit: Extra inputs"),
        (call("web_search", query="marche"), "objective: Field required"),
        (call("submit_decision", decision="maybe", reason="x"), "decision: Input should be"),
        (
            call("submit_decision", decision="change", move="-3", reason="x"),
            "move: Input should be",
        ),
        (
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "query_data", "arguments": "{oops"},
            },
            "not valid JSON",
        ),
        (
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "query_data", "arguments": "[1]"},
            },
            "one JSON object",
        ),
    ],
)
async def test_a_malformed_call_comes_back_as_text_and_runs_nothing(
    runner: run_sql.QueryRunner, bad_call: dict[str, Any], said: str
) -> None:
    web = ListedSearch()
    scripted = ScriptedModel(
        says(bad_call),
        says(call("submit_decision", decision="keep", reason="Nothing announced nearby.")),
    )
    record = await run(scripted, runner, web)
    assert record.status == "ok"
    assert said in tool_content(record.messages[3])["error"]
    assert (record.tool_calls[0].ok, record.tool_calls[0].result_id) == (False, None)
    assert web.asked == []


async def test_arguments_that_arrive_as_an_object_work_like_a_json_string(
    runner: run_sql.QueryRunner,
) -> None:
    as_object = call("query_data", query="select 5 as n limit 1", objective="x")
    as_object["function"]["arguments"] = json.loads(as_object["function"]["arguments"])
    scripted = ScriptedModel(
        says(as_object),
        says(call("submit_decision", decision="keep", reason="Nothing announced nearby.")),
    )
    record = await run(scripted, runner)
    assert tool_content(record.messages[3])["rows"] == [{"n": 5}]


async def test_a_decision_sent_with_other_calls_is_refused_and_the_others_run(
    runner: run_sql.QueryRunner,
) -> None:
    scripted = ScriptedModel(
        says(
            call("query_data", "c1", query="select 19 as n limit 1", objective="x"),
            call("submit_decision", "c2", decision="keep", reason="It ran 19 over [q1]."),
        ),
        says(call("submit_decision", "c3", decision="keep", reason="It ran 19 over [q1].")),
    )
    record = await run(scripted, runner)
    assert (record.status, record.turns) == ("ok", 2)
    assert tool_content(record.messages[3])["rows"] == [{"n": 19}]
    assert "on its own" in tool_content(record.messages[4])["error"]
    assert [(m["role"], m.get("tool_call_id")) for m in record.messages[3:5]] == [
        ("tool", "c1"),
        ("tool", "c2"),
    ]
    assert [(c.seq, c.tool, c.ok) for c in record.tool_calls] == [
        (1, "query_data", True),
        (2, "submit_decision", False),
        (3, "submit_decision", True),
    ]


async def test_a_reply_with_no_tool_call_is_told_to_decide(runner: run_sql.QueryRunner) -> None:
    silent = says().model_copy(
        update={"message": {"role": "assistant", "content": "I think keep."}}
    )
    scripted = ScriptedModel(
        silent, says(call("submit_decision", decision="keep", reason="Nothing announced nearby."))
    )
    record = await run(scripted, runner)
    assert (record.status, record.turns) == ("ok", 2)
    assert record.messages[3]["role"] == "user"
    assert "submit_decision" in record.messages[3]["content"]
    assert scripted.seen[1][-1] == record.messages[3]


async def test_two_runs_share_nothing(runner: run_sql.QueryRunner) -> None:
    def scripted() -> ScriptedModel:
        return ScriptedModel(
            says(call("query_data", query="select 1 limit 1", objective="x")),
            says(call("submit_decision", decision="keep", reason="Steady [q1].")),
        )

    first = await run(scripted(), runner)
    second = await run(scripted(), runner)
    # The second run's first query is q1 again, and its log starts from nothing.
    assert [c.result_id for c in second.tool_calls] == ["q1", None]
    assert len(first.messages) == len(second.messages) == 6


async def test_a_query_that_asks_the_time_gets_the_runs_clock_and_the_model_is_told(
    runner: run_sql.QueryRunner,
) -> None:
    asked = "select count(*) as days from rides where day < current_date limit 1"
    scripted = ScriptedModel(
        says(call("query_data", "c1", query=asked, objective="Days before today?")),
        says(call("submit_decision", "c2", decision="keep", reason="The draft stands [q1].")),
    )
    record = await run(scripted, runner)

    as_run = "select count(*) as days from rides where day < ('2026-11-28'::date) limit 1"
    told = tool_content(record.messages[3])
    assert told["id"] == "q1"
    assert told["query_as_run"] == as_run
    assert told["note"] == (
        "now() and current_date give the time now, 2026-11-28 00:30:00+00. "
        "Your query ran with current_date written as that time, as query_as_run shows."
    )
    # The saved row holds the query as the model wrote it and as it ran.
    (query, _) = record.tool_calls
    assert (query.arguments["query"], query.result["query_as_run"]) == (asked, as_run)


async def test_a_query_that_is_not_one_select_is_refused_and_the_run_goes_on(
    runner: run_sql.QueryRunner,
) -> None:
    scripted = ScriptedModel(
        says(call("query_data", "c1", query="select 1; delete from rides", objective="Try.")),
        says(call("query_data", "c2", query="select age(day) from rides", objective="Age?")),
        says(call("submit_decision", "c3", decision="keep", reason="The draft stands.")),
    )
    record = await run(scripted, runner)

    first, second, _ = record.tool_calls
    assert (first.ok, first.result_id) == (False, None)
    assert "one SELECT" in (first.error or "")
    assert (second.ok, second.result_id) == (False, None)
    assert "give the time now, 2026-11-28 00:30:00+00" in (second.error or "")
    assert record.status == "ok"
    remaining = await runner.run(
        "select count(*) from rides", as_of=datetime.datetime.now(datetime.UTC)
    )
    assert remaining.rows == [[3]]


async def test_a_limited_search_shows_the_model_the_cut_pages_and_saves_the_whole_answer(
    runner: run_sql.QueryRunner,
) -> None:
    web = web_search.LimitedSearch(
        ListedSearch(pages("Marche", "Trafic", "Météo")),
        web_search.SearchLimits(results=2, chars_per_result=10),
    )
    scripted = ScriptedModel(
        says(call("web_search", "c1", query="manifestation Paris", objective="Find the route.")),
        says(call("submit_decision", "c2", decision="keep", reason="Nothing near [w2].")),
    )

    record = await run(scripted, runner, web)

    shown = tool_content(record.messages[3])
    assert [page["id"] for page in shown["results"]] == ["w1", "w2"]
    assert shown["results"][0]["highlights"] == ["Départ à…"]
    assert "full_results" not in shown
    (searched, _submitted) = record.tool_calls
    assert searched.result["results"] == shown["results"]
    assert [page["title"] for page in searched.result["full_results"]] == [
        "Marche", "Trafic", "Météo",
    ]  # fmt: skip
    assert searched.result["full_results"][0]["highlights"] == ["Départ à 14h de République."]
    assert searched.row_count == 2


class SlowModel(ScriptedModel):
    """A scripted model whose replies take the given seconds on the loop's clock."""

    def __init__(self, delays: list[float], *replies: llm.ModelReply | Exception) -> None:
        super().__init__(*replies)
        self._delays = delays
        self.now = 1000.0

    def perf_counter(self) -> float:
        """The loop's clock: it moves only while the model replies."""
        return self.now

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]], cache_key: str
    ) -> llm.ModelReply:
        """Take the next delay, then give the next scripted reply."""
        self.now += self._delays.pop(0)
        return await super().complete(messages, tools, cache_key)


async def test_each_model_reply_is_timed_in_order_and_never_shown_in_the_messages(
    runner: run_sql.QueryRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripted = SlowModel(
        [4.25, 0.5],
        says(call("query_data", query="select 1 limit 1", objective="x")),
        says(call("submit_decision", decision="keep", reason="Nothing nearby.")),
    )
    monkeypatch.setattr(loop, "time", scripted)

    record = await run(scripted, runner)

    assert (record.turns, record.reply_seconds) == (2, [4.25, 0.5])
    # The judges read the messages: the times are not in them.
    said = json.dumps(record.messages) + json.dumps(scripted.seen)
    assert "seconds" not in said
    assert "4.25" not in said
