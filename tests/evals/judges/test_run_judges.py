"""Where the two judges run: one run at a time, a whole set, and the live catch-up.

Every run here is saved in the database with the messages and answer of
`test_groundedness`, and judged by fake models: no real call is ever made.
"""

import asyncio
import datetime
import types
import uuid
from typing import Any

import pydantic
import pytest
import sqlalchemy
import structlog

from tests.database.test_agent_tables import agent_run
from tests.evals.judges.test_groundedness import ANSWER, MESSAGES, _Fake
from tests.support.agent_rows import SessionFactory, save, utc
from velib.agent import tables
from velib.agent.job.run_hour import RunSet
from velib.agent.station_agent.loop import RunRecord
from velib.evals import __main__ as evals_command
from velib.evals.judges import ask_claude
from velib.evals.judges import run_judges as judges
from velib.evals.judges.sound_reasoning import Crowd, SoundVerdict, Verdict
from velib.evals.saving import evals_table
from velib.evals.saving.evals_table import Eval
from velib.shared.database_tables import Station

STATION = 77
T = utc(12, 4, 8)
NOW = T + datetime.timedelta(minutes=30)
LABEL = "judge-test"
SOUND = SoundVerdict(
    crowd=Crowd(
        event="none", times="none", people="neither", bikes="no clear effect", supports="neither"
    ),
    move=Verdict(verdict="sound", reasons="The concert [w1] is new and near."),
    reports=Verdict(verdict="sound", reasons="Nothing points to a problem."),
)
NOT_SOUND = SOUND.model_copy(update={"move": Verdict(verdict="not_sound", reasons="x")})


class _Judges(_Fake):
    """Grounding as `_Fake` gives it; the trace judge gives `verdict`, or never answers if `hangs`."""

    def __init__(self, verdict: object = SOUND, *, hangs: bool = False) -> None:
        super().__init__()
        self.verdict = verdict
        self.hangs = hangs

    async def ask[AnswerT: pydantic.BaseModel](
        self, request: ask_claude.Request[AnswerT]
    ) -> ask_claude.Reply[AnswerT]:
        """The trace judge's verdict, or step 1 or 2 of grounding."""
        if request.answer_type is not SoundVerdict:
            return await super().ask(request)
        self.requests.append(request)
        if self.hangs:
            await asyncio.Event().wait()
        if isinstance(self.verdict, BaseException):
            raise self.verdict
        return ask_claude.Reply(self.verdict, ask_claude.Usage(30_000, 1_000, 0, 0))  # ty: ignore[invalid-argument-type] # scripted

    def judged(self) -> int:
        """How many trace judge calls were made."""
        return sum(1 for request in self.requests if request.answer_type is SoundVerdict)


async def _saved_run(
    session_factory: SessionFactory,
    run_id: int,
    *,
    run_kind: str = "replay",
    label: str | None = LABEL,
    source: str = "agent",
    run_status: str | None = None,
    clock: datetime.datetime = T,
    station: int | None = None,
    prompt_version: str = "station-1",
    **decided: object,
) -> uuid.UUID:
    """A saved run at its own station (STATION + `run_id` by default), its hour and decision.

    `source` "failed" is a run that gave no answer, saved with no move. Runs of one set
    and clock share their hour. `decided` changes the decision's columns.
    """
    agent_run_id = uuid.UUID(int=run_id)
    station = STATION + run_id if station is None else station
    finished_at = clock + datetime.timedelta(minutes=3)
    hour_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{run_kind}/{label}/{clock.isoformat()}")
    await save(
        session_factory,
        Station,
        [
            {
                "station_id": station,
                "station_code": str(station),
                "name": f"S{station}",
                "latitude": 48.85,
                "longitude": 2.35,
                "capacity": 20,
                "listed_at": T,
            }
        ],
    )
    hour = {
        "hour_id": hour_id,
        "clock": clock,
        "run_kind": run_kind,
        "label": label,
        "status": "ok",
        "why": None,
        "forecast_run_id": None,
        "started_at": clock,
        "finished_at": finished_at,
    }
    await save(session_factory, tables.AgentHour, [hour])
    await save(
        session_factory,
        tables.AgentRun,
        [
            agent_run(
                agent_run_id=agent_run_id,
                station_id=station,
                run_kind=run_kind,
                label=label,
                clock=clock,
                finished_at=finished_at,
                status=run_status or ("ok" if source == "agent" else "failed"),
                messages=MESSAGES,
                prompt_version=prompt_version,
            )
        ],
    )
    move = ANSWER["move"]
    agent = source == "agent"
    decision = {
        "hour_id": hour_id,
        "clock": clock,
        "station_id": station,
        "source": source,
        "agent_run_id": agent_run_id,
        "on_need_list": True,
        "anomaly_fired": False,
        "decision": None,
        "direction": move["direction"] if agent else None,
        "bikes_needed": move["bikes_needed"] if agent else 0,
        "by_when": move["by_when"] if agent else None,
        "deadline_ts": None,
        "reason": move["reason"] if agent else None,
        "reports": ANSWER["reports"] if agent else [],
        "saved_at": finished_at,
    } | decided
    await save(session_factory, tables.StationDecision, [decision])
    return agent_run_id


async def _stored(
    session_factory: SessionFactory,
) -> dict[tuple[str, uuid.UUID | None], tuple[Any, ...]]:
    """Every run row: (metric, run) to (value, judged_by, run_kind, label, clock)."""
    async with session_factory() as session:
        found = await session.execute(
            sqlalchemy.select(
                Eval.metric,
                Eval.agent_run_id,
                Eval.value,
                Eval.judged_by,
                Eval.run_kind,
                Eval.label,
                Eval.clock,
            )
        )
    return {(metric, run): tuple(rest) for metric, run, *rest in found}


async def test_a_run_is_judged_both_ways_and_both_rows_are_saved(
    session_factory: SessionFactory,
) -> None:
    run_id = await _saved_run(session_factory, 1)
    (run,) = await judges.unjudged(session_factory, run_kind="replay", label=LABEL)

    await judges.judge_saved(session_factory, _Judges(), run.run, run.missing)

    assert await _stored(session_factory) == {
        ("grounding", run_id): (1, "claude-sonnet-5-5", "replay", LABEL, T),
        ("trace_judge", run_id): (1, "claude-sonnet-5-5", "replay", LABEL, T),
    }


async def test_a_failed_check_writes_no_row_and_leaves_the_other_one(
    session_factory: SessionFactory,
) -> None:
    run_id = await _saved_run(session_factory, 1)
    (run,) = await judges.unjudged(session_factory, run_kind="replay", label=LABEL)

    with structlog.testing.capture_logs() as logs:
        await judges.judge_saved(
            session_factory, _Judges(ask_claude.Refused("cyber")), run.run, run.missing
        )

    assert set(await _stored(session_factory)) == {("grounding", run_id)}
    (failed,) = [log for log in logs if log["event"] == "run_not_judged"]
    assert (failed["metric"], failed["why"]) == ("trace_judge", "refused: cyber")


async def test_a_check_gets_long_enough_that_only_a_hung_call_is_stopped(
    session_factory: SessionFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert judges.CHECK_SECONDS == 900
    monkeypatch.setattr(judges, "CHECK_SECONDS", 0.05)
    run_id = await _saved_run(session_factory, 1)
    (run,) = await judges.unjudged(session_factory, run_kind="replay", label=LABEL)

    await judges.judge_saved(session_factory, _Judges(hangs=True), run.run, run.missing)

    assert set(await _stored(session_factory)) == {("grounding", run_id)}


async def test_a_set_skips_what_is_judged_and_runs_without_the_agents_own_answer(
    session_factory: SessionFactory,
) -> None:
    fresh = await _saved_run(session_factory, 1)
    half = await _saved_run(session_factory, 2)
    await _saved_run(session_factory, 3, source="failed")
    # It ended well, but too late: the hour had already saved the station as failed.
    await _saved_run(session_factory, 5, source="failed", run_status="ok")
    other = await _saved_run(session_factory, 4, label="another-label")
    found = {
        found.run.agent_run_id: found
        for found in await judges.unjudged(session_factory, run_kind="replay", label=LABEL)
    }
    assert set(found) == {fresh, half}
    await judges.judge_saved(session_factory, _Judges(), found[half].run, ("grounding",))
    fake = _Judges(NOT_SOUND)

    judged = await judges.judge_set(session_factory, lambda: fake, run_kind="replay", label=LABEL)

    assert judged == 2
    assert fake.judged() == 2
    stored = await _stored(session_factory)
    assert set(stored) == {
        ("grounding", fresh),
        ("trace_judge", fresh),
        ("grounding", half),
        ("trace_judge", half),
    }
    assert stored["trace_judge", half][0] == 0
    assert ("grounding", other) not in stored


async def test_redo_judges_every_run_of_the_set_again(session_factory: SessionFactory) -> None:
    run_id = await _saved_run(session_factory, 1)
    await judges.judge_set(session_factory, _Judges, run_kind="replay", label=LABEL)
    fake = _Judges(NOT_SOUND)

    assert (
        await judges.judge_set(session_factory, lambda: fake, run_kind="replay", label=LABEL) == 0
    )
    await judges.judge_set(session_factory, lambda: fake, run_kind="replay", label=LABEL, redo=True)

    assert (await _stored(session_factory))["trace_judge", run_id][0] == 0


async def test_a_saved_run_comes_back_with_the_tools_it_was_given(
    session_factory: SessionFactory,
) -> None:
    given = [{"type": "function", "function": {"name": "query_data", "description": "Then."}}]
    run_id = await _saved_run(session_factory, 1)
    async with session_factory.begin() as session:
        await session.execute(
            sqlalchemy.update(tables.AgentRun)
            .where(tables.AgentRun.agent_run_id == run_id)
            .values(settings={"tools": given})
        )

    (found,) = await judges.unjudged(session_factory, run_kind="replay", label=LABEL)

    assert found.run.tools == given


async def test_the_live_catch_up_looks_back_24_hours(session_factory: SessionFactory) -> None:
    recent = await _saved_run(session_factory, 1, run_kind="live", label=None)
    day_ago = await _saved_run(
        session_factory,
        4,
        run_kind="live",
        label=None,
        clock=T - datetime.timedelta(hours=23),
    )
    await _saved_run(
        session_factory,
        2,
        run_kind="live",
        label=None,
        clock=T - datetime.timedelta(hours=25),
    )
    await _saved_run(session_factory, 3)

    await judges.judge_set(
        session_factory,
        _Judges,
        run_kind="live",
        label=None,
        since=NOW - judges.CATCH_UP,
    )

    assert {run for _, run in await _stored(session_factory)} == {recent, day_ago}


async def test_a_set_stopped_partway_keeps_the_runs_judged_so_far(
    session_factory: SessionFactory,
) -> None:
    await _saved_run(session_factory, 1)

    # Without the stop this test fails instead of hanging.
    async with asyncio.timeout(20):
        judged = await judges.judge_set(
            session_factory,
            lambda: _Judges(hangs=True),
            run_kind="replay",
            label=LABEL,
            seconds=0.2,
        )

    assert judged == 0
    # Grounding finished before the stop; the trace judge didn't, and has no row.
    assert {metric for metric, _ in await _stored(session_factory)} == {"grounding"}


async def test_the_live_hook_judges_the_record_it_is_handed(
    session_factory: SessionFactory,
) -> None:
    run_id = await _saved_run(session_factory, 1, run_kind="live", label=None)
    record = RunRecord(
        agent_run_id=run_id,
        task="station",
        model="mistral",
        prompt_version="station-1",
        started_at=T,
        finished_at=T,
        turns=3,
        status="ok",
        # As submitted, before the job saved it: the judges read the saved decision.
        answer=ANSWER | {"move": {**ANSWER["move"], "reason": "As submitted."}},
        error=None,
        input_tokens=1,
        output_tokens=1,
        cost_usd=0.0,
        messages=MESSAGES,
        tool_calls=[],
    )
    hook_judges = _Judges()
    hook = judges.live_hook(session_factory, lambda: hook_judges)

    station = types.SimpleNamespace(clock=T, name="S301", station_id=STATION + 1)
    by_command = _Judges()
    (waiting,) = await judges.unjudged(session_factory, run_kind="live", label=None)
    await judges.judge_saved(session_factory, by_command, waiting.run)
    async with session_factory.begin() as session:
        await session.execute(sqlalchemy.delete(Eval))
    # Another station's run waits too: it is its own hook's to judge, not this one's.
    await _saved_run(session_factory, 2, run_kind="live", label=None)
    await hook(
        record,
        RunSet(tables.RunKind.LIVE, None),
        station,  # ty: ignore[invalid-argument-type] # the hook reads its clock and id only
    )
    # The judges read the same text whichever way a run reaches them.
    assert {(r.system, r.user) for r in hook_judges.requests} == {
        (r.system, r.user) for r in by_command.requests
    }
    # Grounding is told the station's place from public.stations.
    shown = [request.user for request in hook_judges.requests if "<station>" in request.user]
    assert shown
    assert all(f"<station>S{STATION + 1}, at 48.8500, 2.3500</station>" in user for user in shown)

    assert await _stored(session_factory) == {
        ("grounding", run_id): (1, "claude-sonnet-5-5", "live", None, T),
        ("trace_judge", run_id): (1, "claude-sonnet-5-5", "live", None, T),
    }


async def test_the_command_judges_a_replay_label_and_redoes_only_when_told(
    session_factory: SessionFactory, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = await _saved_run(session_factory, 1)
    monkeypatch.setenv("DATABASE_URL", database_url)
    fake = _Judges(NOT_SOUND)
    monkeypatch.setattr(evals_command, "make_asker", lambda: fake)

    await asyncio.to_thread(evals_command.main, ["--judge", "--label", LABEL])
    await asyncio.to_thread(evals_command.main, ["--judge", "--label", LABEL])
    assert fake.judged() == 1
    await asyncio.to_thread(evals_command.main, ["--judge", "--label", LABEL, "--redo"])
    assert fake.judged() == 2

    assert set(await _stored(session_factory)) == {("grounding", run_id), ("trace_judge", run_id)}
    for alone in (
        ["--judge"],
        ["--redo", "--live"],
        ["--judge", "--live", "--label", LABEL],
        ["--judge", "--forecast-days", "2026-12-05", "2026-12-06"],
    ):
        with pytest.raises(SystemExit):
            evals_command.main(alone)


async def test_the_command_judges_the_live_runs_alone(
    session_factory: SessionFactory, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _saved_run(session_factory, 1)
    live = await _saved_run(session_factory, 2, run_kind="live", label=None)
    monkeypatch.setenv("DATABASE_URL", database_url)
    fake = _Judges(NOT_SOUND)
    monkeypatch.setattr(evals_command, "make_asker", lambda: fake)

    await asyncio.to_thread(evals_command.main, ["--judge", "--live"])
    await asyncio.to_thread(evals_command.main, ["--judge", "--live", "--redo"])

    assert fake.judged() == 2
    assert set(await _stored(session_factory)) == {("grounding", live), ("trace_judge", live)}


@pytest.mark.parametrize(
    ("budget", "since", "seconds"),
    [
        ([], NOW - judges.CATCH_UP, 165),
        # The last write, after the live week: its own budget, and every run left.
        (["--seconds", "1680", "--all-runs"], None, 1665),
    ],
    ids=["hourly", "final"],
)
async def test_the_live_write_scores_first_then_judges_what_is_left(
    session_factory: SessionFactory,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    budget: list[str],
    since: datetime.datetime | None,
    seconds: float,
) -> None:
    run_id = await _saved_run(session_factory, 1, run_kind="live", label=None)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(evals_command, "development_stations", lambda: [STATION + 1])
    monkeypatch.setattr(evals_command, "_now", lambda: NOW)
    order: list[str] = []
    written = evals_command.score_writer.write_scores

    async def write_scores(*args: Any) -> Any:
        order.append("scores")
        return await written(*args)

    async def judge_set(*_args: Any, **asked: Any) -> int:
        order.append("judges")
        assert asked == {
            "run_kind": tables.RunKind.LIVE,
            "label": None,
            "since": since,
            "seconds": pytest.approx(seconds, abs=10),
        }
        return 0

    monkeypatch.setattr(evals_command.score_writer, "write_scores", write_scores)
    monkeypatch.setattr(evals_command.judges, "judge_set", judge_set)
    monkeypatch.setattr(evals_command, "make_asker", lambda: _Judges())

    await asyncio.to_thread(evals_command.main, ["--write-scores", "--live", *budget])

    # The score rows first, then the judges in the time left; no report is checked by code.
    assert order == ["scores", "judges"]
    assert not hasattr(evals_command, "held_up")
    assert run_id is not None


@pytest.mark.parametrize(
    "argv",
    [
        ["--write-scores", "--seconds", "60"],
        ["--write-scores", "--all-runs"],
        ["--write-scores", "--live", "--seconds", "0"],
    ],
    ids=["seconds-without-live", "all-runs-without-live", "no-time"],
)
def test_the_budget_and_all_runs_go_with_the_live_write_only(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        evals_command.main(argv)


class _BreaksOnce(_Judges):
    """The trace judge breaks with an error no check expects, on its first call only."""

    async def ask[AnswerT: pydantic.BaseModel](
        self, request: ask_claude.Request[AnswerT]
    ) -> ask_claude.Reply[AnswerT]:
        """Raise on the first trace judge call; answer as `_Judges` after that."""
        first = request.answer_type is SoundVerdict and self.judged() == 0
        reply = await super().ask(request)
        if first:
            raise RuntimeError("a bug in a check")
        return reply


async def test_an_unexpected_error_in_one_run_leaves_the_other_runs_judged(
    session_factory: SessionFactory,
) -> None:
    """A bug in one run's check is logged as not judged; the set's other runs carry on."""
    for n in (1, 2, 3):
        await _saved_run(session_factory, n)

    with structlog.testing.capture_logs() as logs:
        try:
            judged = await judges.judge_set(
                session_factory, _BreaksOnce, run_kind="replay", label=LABEL
            )
        except BaseException as stopped:  # noqa: BLE001 - the red step must show as an assertion
            judged = stopped

    assert judged == 2
    stored = await _stored(session_factory)
    assert sum(metric == "trace_judge" for metric, _ in stored) == 2
    (failed,) = [log for log in logs if log["event"] == "run_not_judged"]
    assert (failed["metric"], failed["why"]) == ("trace_judge", "failed: RuntimeError")


async def test_a_set_with_nothing_to_judge_never_makes_a_client(
    session_factory: SessionFactory,
) -> None:
    """The client, and the key it needs, are made only when a run waits to be judged."""
    made: list[int] = []

    def make() -> ask_claude.Asker:
        made.append(1)
        return _Judges()

    judged = await judges.judge_set(session_factory, make, run_kind="replay", label=LABEL)

    assert (judged, made) == (0, [])


def test_report_cases_are_gone_from_the_command_and_the_metrics() -> None:
    """Reports are judged on Sound only."""
    with pytest.raises(SystemExit):
        evals_command.main(["--report-cases"])
    assert not {"report_case", "report_held_up", "report_key"} & set(evals_table.METRICS)


class _CountsAtOnce(_Judges):
    """`_Judges`, holding each trace judge call until `ready` calls are in flight together."""

    def __init__(self, ready: int) -> None:
        super().__init__()
        self.ready = ready
        self.now = 0
        self.most = 0
        self.go = asyncio.Event()

    async def ask[AnswerT: pydantic.BaseModel](
        self, request: ask_claude.Request[AnswerT]
    ) -> ask_claude.Reply[AnswerT]:
        """Wait for the others, so the runs that may overlap do."""
        if request.answer_type is not SoundVerdict:
            return await super().ask(request)
        self.now += 1
        self.most = max(self.most, self.now)
        if self.now >= self.ready:
            self.go.set()
        try:
            await self.go.wait()
            return await super().ask(request)
        finally:
            self.now -= 1


async def test_a_set_judges_3_runs_at_once_and_no_more(
    session_factory: SessionFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Six runs wait: 3 are judged together (the calls are held until 3 are in flight),
    and the set's limit lets no more in, so rate limits stay rare."""
    for n in range(1, 7):
        await _saved_run(session_factory, n)
    asker = _CountsAtOnce(ready=3)
    limits: list[int] = []
    semaphore = asyncio.Semaphore

    def limit(value: int) -> asyncio.Semaphore:
        limits.append(value)
        return semaphore(value)

    monkeypatch.setattr(judges.asyncio, "Semaphore", limit)
    try:
        async with asyncio.timeout(30):
            judged = await judges.judge_set(
                session_factory, lambda: asker, run_kind="replay", label=LABEL
            )
    except TimeoutError:
        judged = "fewer than 3 at once: the held calls never went"

    assert (judged, asker.most, limits) == (6, 3, [3])
