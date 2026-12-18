"""The start-up check on the agent's SQL login gives up on a silent database at its bound."""

import asyncio
import typing

import pytest
import sqlalchemy.ext.asyncio

from velib.agent.job.setup import check_login


class _SilentEngine:
    """An engine whose database takes the connection and never answers."""

    def connect(self) -> _SilentEngine:
        return self

    async def __aenter__(self) -> None:
        await asyncio.Event().wait()

    async def __aexit__(self, *_: object) -> None:
        return None


def test_the_check_waits_at_most_a_minute() -> None:
    assert check_login.CHECK_SECONDS == 60


async def test_a_silent_database_fails_the_check_at_its_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(check_login, "CHECK_SECONDS", 0.05)
    engine = typing.cast("sqlalchemy.ext.asyncio.AsyncEngine", _SilentEngine())
    check = asyncio.create_task(check_login.check_query_login(engine))
    # Only so a missing bound fails this test instead of hanging it; nothing is timed.
    await asyncio.wait({check}, timeout=30)
    if not check.done():
        check.cancel()
        pytest.fail("the check kept waiting on a silent database")
    assert isinstance(check.exception(), TimeoutError)
