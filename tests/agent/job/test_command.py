"""What the command line asks for: which hour, which run set, and the web search's cutoff."""

import datetime
import secrets
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
import sqlalchemy.pool
import structlog.testing

from velib.agent import tables
from velib.agent.job import __main__ as job_main
from velib.agent.job.__main__ import NotThisHour, plan
from velib.agent.job.run_hour import RunSet
from velib.agent.station_agent.config import get_review_settings

NOW = datetime.datetime(2026, 12, 15, 9, 8, 30, tzinfo=datetime.UTC)
CURRENT = datetime.datetime(2026, 12, 15, 9, tzinfo=datetime.UTC)
PAST = datetime.datetime(2026, 12, 4, 8, tzinfo=datetime.UTC)


def test_with_no_arguments_it_is_the_live_job_for_the_current_hour_with_no_search_cutoff() -> None:
    asked = plan(None, None, NOW)

    assert (asked.clock, asked.live, asked.run_set.label) == (CURRENT, True, None)
    assert asked.published_before is None


def test_a_live_run_of_a_past_hour_is_refused_so_a_missed_hour_is_never_filled_in() -> None:
    with pytest.raises(NotThisHour):
        plan(PAST, None, NOW)
    assert plan(CURRENT, None, NOW).live


def test_a_replay_is_its_labelled_set_and_sees_no_page_published_after_its_clock() -> None:
    asked = plan(PAST, "dev", NOW)

    assert asked.run_set == RunSet(tables.RunKind.REPLAY, "dev")
    assert (asked.clock, asked.live, asked.published_before) == (PAST, False, PAST)


def test_a_replay_needs_its_clock() -> None:
    with pytest.raises(NotThisHour):
        plan(None, "dev", NOW)


# A database address in an error's text, made here so no address sits in the file.
MARKER = f"postgresql://agent:{secrets.token_hex(8)}@10.1.2.3:5432/velib"


@pytest.fixture
def wiring(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings for `_main`, with addresses that are never reached."""
    for name, value in {
        "DATABASE_URL": "postgresql+psycopg://agent:x@127.0.0.1:1/velib",
        "LLM_DATABASE_URL": "postgresql+psycopg://llm_station:x@127.0.0.1:1/velib",
        "MISTRAL_API_KEY": "mistral-test-key",
        "EXA_API_KEY": "exa-test-key",
    }.items():
        monkeypatch.setenv(name, value)
    get_review_settings.cache_clear()
    monkeypatch.setattr(job_main.settings_file, "development_stations", lambda: [1, 2])

    async def narrow(_engine: Any) -> None:
        """The login check passes: these addresses are never reached."""

    monkeypatch.setattr(job_main.check_login, "check_query_login", narrow)


def _said_anywhere(logs: Sequence[Mapping[str, Any]], text: str) -> bool:
    """Whether `text` is in any field of any log line."""
    return any(text in str(value) for line in logs for value in line.values())


@pytest.mark.usefixtures("wiring")
async def test_a_failed_hour_exits_1_and_logs_the_error_s_kind_never_its_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fails(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError(MARKER)

    monkeypatch.setattr(job_main, "run_hour", fails)

    with structlog.testing.capture_logs() as logs:
        code = await job_main._main(plan(PAST, "dev", NOW))

    assert code == 1
    (failed,) = [line for line in logs if line["event"] == "agent_hour_failed"]
    assert failed["error_type"] == "RuntimeError"
    assert not _said_anywhere(logs, MARKER)


@pytest.mark.usefixtures("wiring")
async def test_a_failure_while_wiring_up_is_logged_the_same_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fails() -> None:
        raise ValueError(MARKER)

    monkeypatch.setattr(job_main, "get_review_settings", fails)

    with structlog.testing.capture_logs() as logs:
        code = await job_main._main(plan(PAST, "dev", NOW))

    assert code == 1
    assert [line["error_type"] for line in logs if line["event"] == "agent_hour_failed"] == [
        "ValueError"
    ]
    assert not _said_anywhere(logs, MARKER)


@pytest.mark.usefixtures("wiring")
async def test_a_replay_searches_with_its_clock_as_the_cutoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    async def records(clock: datetime.datetime, **kwargs: Any) -> None:
        backend = kwargs["tools"].search_for(clock)
        seen.update(clock=clock, cutoff=backend._published_before, wait=kwargs["wait"])

    monkeypatch.setattr(job_main, "run_hour", records)

    assert await job_main._main(plan(PAST, "dev", NOW)) == 0
    assert seen == {"clock": PAST, "cutoff": PAST, "wait": False}


@pytest.mark.usefixtures("wiring")
async def test_a_query_login_wider_than_the_station_agent_s_stops_the_hour_before_any_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[datetime.datetime] = []

    async def too_wide(_engine: Any) -> None:
        raise job_main.check_login.QueryLoginTooWide("asof.forecast_scores")

    async def records(clock: datetime.datetime, **_kwargs: Any) -> None:
        ran.append(clock)

    monkeypatch.setattr(job_main.check_login, "check_query_login", too_wide)
    monkeypatch.setattr(job_main, "run_hour", records)

    with structlog.testing.capture_logs() as logs:
        code = await job_main._main(plan(PAST, "dev", NOW))

    assert (code, ran) == (1, [])
    assert [line["error_type"] for line in logs if line["event"] == "agent_hour_failed"] == [
        "QueryLoginTooWide"
    ]


@pytest.mark.usefixtures("wiring")
async def test_only_a_live_hour_judges_its_runs_and_it_starts_without_the_judges_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replays are judged by command. The key is read at the first judged run, not here."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(job_main, "_now", lambda: NOW)
    hooks: list[object] = []

    async def records(_clock: datetime.datetime, **kwargs: Any) -> None:
        hooks.append(kwargs["tools"].judge_run)

    monkeypatch.setattr(job_main, "run_hour", records)

    assert await job_main._main(plan(None, None, NOW)) == 0
    assert await job_main._main(plan(PAST, "dev", NOW)) == 0
    live, replay = hooks
    assert callable(live)
    assert replay is None


@pytest.mark.usefixtures("wiring")
@pytest.mark.parametrize(("live", "seconds"), [(True, 30), (False, 600)])
async def test_a_past_hour_waits_longer_for_a_database_connection_than_a_live_one(
    live: bool, seconds: int
) -> None:
    async with job_main.open_tools(lambda _clock: None, live=live) as opened:
        pool = opened.sessions.kw["bind"].sync_engine.pool
        assert isinstance(pool, sqlalchemy.pool.QueuePool)
        assert pool.timeout() == seconds
