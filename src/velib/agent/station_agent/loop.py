"""One run of a task: the model reads the brief, calls tools, and ends with one final answer.

Nothing here knows what the task is. The task brings its prompt, its brief, its
final tool and that tool's checks (see `task_protocol.py`).
"""

import datetime
import json
import time
import uuid
from collections.abc import Callable
from typing import Any, Final, Literal, NamedTuple

import pydantic
import structlog

from velib.agent.station_agent.answer_checks import answer_problems
from velib.agent.station_agent.llm import ChatModel, ModelCallFailed
from velib.agent.station_agent.task_protocol import Task
from velib.agent.station_agent.tools import tool_definitions as tools
from velib.agent.station_agent.tools.query_data import ClockedQueries
from velib.agent.station_agent.tools.run_sql import QueryFailed
from velib.agent.station_agent.tools.web_search import LimitedSearch, SearchBackend, SearchFailed

logger = structlog.get_logger()

# A run stops after this many model calls. High on purpose: it only prevents an endless loop.
MAX_TURNS: Final = 100

# What the model is told when it replies without calling a tool; {final} is the final tool.
NUDGE: Final = (
    "Carry on with query_data or web_search if you need more, then end the run by calling {final}."
)

Clock = Callable[[], datetime.datetime]


class ToolCallRecord(pydantic.BaseModel):
    """One tool call of a run, as it is saved: what was asked, and what came back."""

    model_config = pydantic.ConfigDict(frozen=True)

    seq: int
    tool: str
    result_id: str | None
    arguments: dict[str, Any]
    objective: str | None
    ok: bool
    error: str | None
    row_count: int | None
    duration_ms: int
    result: dict[str, Any]


class RunRecord(pydantic.BaseModel):
    """Everything one run did, ready to be saved.

    `status` is "ok" only if the model submitted a final answer that passed the
    checks; `answer` holds that answer's fields and is set only then. `turns`
    counts the model's replies. `cost_usd` is the model's tokens plus the web
    searches. `reply_seconds` holds how long each reply took to come, in reply
    order, retries included: one per turn. It is kept out of `messages`, which the
    judges read.
    """

    model_config = pydantic.ConfigDict(frozen=True)

    agent_run_id: uuid.UUID
    task: str
    model: str
    prompt_version: str
    started_at: datetime.datetime
    finished_at: datetime.datetime
    turns: int
    status: Literal["ok", "failed", "turn_cap"]
    answer: dict[str, Any] | None
    error: str | None
    input_tokens: int
    output_tokens: int
    cost_usd: float
    messages: list[dict[str, Any]]
    tool_calls: list[ToolCallRecord]
    # The run's configuration as it started (see `run_settings`); kept for a failed run too.
    settings: dict[str, Any] | None = None
    reply_seconds: list[float] = []


class _Outcome(NamedTuple):
    """What one tool call came to, before it is numbered and timed."""

    arguments: dict[str, Any]
    result: dict[str, Any]
    ok: bool = True
    result_id: str | None = None
    row_count: int | None = None
    objective: str | None = None
    # Saved in the trace beside `result`, but never sent to the model.
    trace_only: dict[str, Any] | None = None
    # What the model reads, where it is not `result` word for word.
    shown: dict[str, Any] | None = None


def _refused(arguments: dict[str, Any], why: str, objective: str | None = None) -> _Outcome:
    """A call that did nothing: `why` goes back to the model as the error."""
    return _Outcome(arguments, {"error": why}, ok=False, objective=objective)


class _Run[AnswerT: pydantic.BaseModel]:
    """One run's own state: the conversation, the log of tool calls and the result ids.

    Nothing here is shared between runs, so ten can go at once.
    """

    def __init__(self, task: Task[AnswerT], queries: ClockedQueries, search: SearchBackend) -> None:
        self._task = task
        # The task instance builds its final tool and answer model for this run; both
        # are read once, so the whole run is held to one schema.
        final_tool = task.final_tool
        self._final: str = final_tool["function"]["name"]
        self._answer_type = task.answer_type
        self._queries = queries
        self._search = search
        self.messages: list[dict[str, Any]] = [
            {"role": "system", "content": task.system_prompt},
            {"role": "user", "content": task.brief},
        ]
        self.tools = (*task.lookup_tools, final_tool)
        self.tool_calls: list[ToolCallRecord] = []
        self.answer: AnswerT | None = None
        self.search_cost_usd = 0.0
        # The labels of results that came back; refusals and errors get none.
        self._result_ids: set[str] = set()
        self._queries_answered = 0

    async def answer_to(self, reply: dict[str, Any]) -> None:
        """Add the model's `reply` to the conversation and run every tool call in it."""
        self.messages.append(reply)
        calls = reply.get("tool_calls") or []
        if not calls:
            self.messages.append({"role": "user", "content": NUDGE.format(final=self._final)})
        for call in calls:
            name = call["function"]["name"]
            started = time.perf_counter()
            outcome = await self._run_tool(name, call["function"]["arguments"], len(calls) == 1)
            self.tool_calls.append(
                ToolCallRecord(
                    seq=len(self.tool_calls) + 1,
                    tool=name,
                    result_id=outcome.result_id,
                    arguments=outcome.arguments,
                    objective=outcome.objective,
                    ok=outcome.ok,
                    error=None if outcome.ok else outcome.result["error"],
                    row_count=outcome.row_count,
                    duration_ms=round((time.perf_counter() - started) * 1000),
                    result={**outcome.result, **(outcome.trace_only or {})},
                )
            )
            content = json.dumps(outcome.shown or outcome.result, ensure_ascii=False)
            self.messages.append(
                {"role": "tool", "name": name, "tool_call_id": call["id"], "content": content}
            )

    async def _run_tool(self, name: str, raw: str | dict[str, Any], alone: bool) -> _Outcome:
        """Check the arguments the model sent for tool `name`, then run it."""
        try:
            arguments = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            return _refused({"unparsed": raw}, "The arguments are not valid JSON.")
        if not isinstance(arguments, dict):
            return _refused({"unparsed": raw}, "The arguments must be one JSON object.")
        try:
            match name:
                case tools.QUERY_DATA:
                    return await self._query(tools.QueryDataArgs.model_validate(arguments))
                case tools.WEB_SEARCH:
                    return await self._web_search(tools.WebSearchArgs.model_validate(arguments))
                case self._final:
                    return self._submit(self._answer_type.model_validate(arguments), alone)
        except pydantic.ValidationError as error:
            problems = (
                ".".join(str(part) for part in problem["loc"]) + ": " + problem["msg"]
                for problem in error.errors()
            )
            return _refused(arguments, "; ".join(problem.lstrip(": ") for problem in problems))
        return _refused(
            arguments,
            f"There is no tool named {name}. The tools are {tools.QUERY_DATA}, "
            f"{tools.WEB_SEARCH} and {self._final}.",
        )

    async def _query(self, call: tools.QueryDataArgs) -> _Outcome:
        """Run the model's SQL with the run's clock; its rows get the next `q` id.

        If code wrote a clock word out as the time now, the result says so and
        carries the query as it ran, so the model cites what was really asked.
        """
        try:
            prepared = self._queries.prepare(call.query)
        except QueryFailed as failure:
            return _refused(call.model_dump(), str(failure), call.objective)
        about = self._queries.about(prepared)
        try:
            rows = await self._queries.run(prepared)
        except QueryFailed as failure:
            return _Outcome(
                call.model_dump(),
                {"error": str(failure), **about},
                ok=False,
                objective=call.objective,
            )
        self._queries_answered += 1
        result_id = f"q{self._queries_answered}"
        self._result_ids.add(result_id)
        head = {"id": result_id, "row_count": len(rows.rows), **about}
        return _Outcome(
            call.model_dump(),
            {**head, **rows.model_dump()},
            shown={**head, "rows": rows.named_rows()},
            result_id=result_id,
            row_count=len(rows.rows),
            objective=call.objective,
        )

    async def _web_search(self, call: tools.WebSearchArgs) -> _Outcome:
        """Search the web; each page gets the next `w` id."""
        try:
            found = await self._search.search(call.query, call.objective)
        except SearchFailed as failure:
            return _refused(call.model_dump(), str(failure), call.objective)
        self.search_cost_usd += found.cost_usd
        pages = []
        for page in found.results:
            page_id = f"w{sum(1 for known in self._result_ids if known.startswith('w')) + 1}"
            self._result_ids.add(page_id)
            pages.append({"id": page_id, **page.model_dump()})
        result: dict[str, Any] = {"results": pages}
        if found.notices:
            result["notices"] = found.notices
        whole = None
        if found.full_results is not None:
            whole = {"full_results": [page.model_dump() for page in found.full_results]}
        return _Outcome(
            call.model_dump(),
            result,
            row_count=len(pages),
            objective=call.objective,
            trace_only=whole,
        )

    def _submit(self, answer: AnswerT, alone: bool) -> _Outcome:
        """Accept the model's final answer if it passes the checks; that ends the run."""
        if not alone:
            return _refused(
                answer.model_dump(),
                f"Call {self._final} on its own, after you have read the results of your "
                "other calls.",
            )
        problems = answer_problems(self._task, answer, result_ids=self._result_ids)
        if problems:
            return _refused(answer.model_dump(), " ".join(problems))
        self.answer = answer
        return _Outcome(answer.model_dump(), {"accepted": True})


def run_settings(task: Task[Any], model: ChatModel, search: SearchBackend) -> dict[str, Any]:
    """A run's configuration as it starts, saved with the run whatever its end.

    The model's call settings, the turn cap, the prompt version, the tools
    exactly as the model gets them, this run's final tool included, and the
    search's limits when it has any.
    """
    settings = {
        **model.settings,
        "task": task.name,
        "prompt_version": task.prompt_version,
        "max_turns": MAX_TURNS,
        "tools": [*task.lookup_tools, task.final_tool],
    }
    if isinstance(search, LimitedSearch):
        settings["web_search"] = search.settings
    return settings


async def run_task[AnswerT: pydantic.BaseModel](
    task: Task[AnswerT],
    *,
    agent_run_id: uuid.UUID,
    model: ChatModel,
    queries: ClockedQueries,
    search: SearchBackend,
    clock: Clock,
) -> RunRecord:
    """Run `task` to its end and return the whole record.

    The run ends in one of three ways: the model submits a final answer that
    passes the checks ("ok"), a model call fails after its retries ("failed"), or
    the model has replied `MAX_TURNS` times ("turn_cap"). None of the three
    raises, and a tool error goes back to the model as text.
    """
    started_at = clock()
    run = _Run(task, queries, search)
    settings = run_settings(task, model, search)
    status: Literal["ok", "failed", "turn_cap"] = "turn_cap"
    error = None
    turns = input_tokens = output_tokens = 0
    model_cost_usd = 0.0
    reply_seconds: list[float] = []
    while turns < MAX_TURNS:
        asked = time.perf_counter()
        try:
            reply = await model.complete(run.messages, run.tools, str(agent_run_id))
        except ModelCallFailed as failure:
            status, error = "failed", str(failure)
            break
        reply_seconds.append(round(time.perf_counter() - asked, 3))
        turns += 1
        input_tokens += reply.input_tokens
        output_tokens += reply.output_tokens
        model_cost_usd += reply.cost_usd
        await run.answer_to(reply.message)
        if run.answer is not None:
            status = "ok"
            break
    record = RunRecord(
        agent_run_id=agent_run_id,
        task=task.name,
        model=model.name,
        prompt_version=task.prompt_version,
        started_at=started_at,
        finished_at=clock(),
        turns=turns,
        status=status,
        answer=run.answer.model_dump() if run.answer else None,
        error=error,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=model_cost_usd + run.search_cost_usd,
        messages=run.messages,
        tool_calls=run.tool_calls,
        settings=settings,
        reply_seconds=reply_seconds,
    )
    logger.info(
        "agent_run_finished",
        agent_run_id=str(agent_run_id),
        task=task.name,
        status=status,
        turns=turns,
        tool_calls=len(run.tool_calls),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=round(record.cost_usd, 6),
    )
    return record
