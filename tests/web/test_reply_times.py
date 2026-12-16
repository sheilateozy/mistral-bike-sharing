"""How long each model reply took, on a run's trace: read from agent.agent_runs.reply_seconds
when the database has that column (the agent's migration 9f1c2e7a4b60 adds it), and
nothing at all when it hasn't, when the run is older, or when the numbers don't match."""

from collections.abc import AsyncIterator

import fastapi.testclient
import pytest
import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.ext.asyncio

from tests.agent_rows import SessionFactory, utc
from tests.web import scene
from tests.web.test_api import UNREACHABLE, _client
from velib.web.config import WebSettings

RUN = f"/api/sources/development/runs/{scene.RUN_A}"
RUNS = sqlalchemy.table(
    "agent_runs",
    sqlalchemy.column("agent_run_id", sqlalchemy.Uuid),
    sqlalchemy.column("reply_seconds", sqlalchemy.dialects.postgresql.ARRAY(sqlalchemy.Double)),
    schema="agent",
)
# Run A of the scene has five replies.
FIVE = [1.25, 3.4, 0.5, 2.0, 12.75]


@pytest.fixture
async def client(
    database_url: str, session_factory: SessionFactory
) -> AsyncIterator[fastapi.testclient.TestClient]:
    """The app on the scene as the development source."""
    await scene.build(session_factory)
    settings = WebSettings(
        _env_file=None,
        sources=["development", "live"],
        development_database_url=database_url,
        live_database_url=UNREACHABLE,
    )
    with _client(settings, utc(12, 4, 12, 20)) as test_client:
        yield test_client


@pytest.fixture
async def column(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> AsyncIterator[sqlalchemy.ext.asyncio.AsyncEngine]:
    """The database with the agent's reply_seconds column, as its migration adds it; the
    column goes again afterwards, so every other test sees this branch's own schema."""
    add = "ALTER TABLE agent.agent_runs ADD COLUMN reply_seconds double precision[]"
    async with engine.begin() as connection:
        await connection.execute(sqlalchemy.text(add))  # noqa: SQL001 - test-only DDL
    try:
        yield engine
    finally:
        drop = "ALTER TABLE agent.agent_runs DROP COLUMN reply_seconds"
        async with engine.begin() as connection:
            await connection.execute(sqlalchemy.text(drop))  # noqa: SQL001 - test-only DDL


async def _times(engine: sqlalchemy.ext.asyncio.AsyncEngine, seconds: list[float] | None) -> None:
    """Give run A these reply times."""
    async with engine.begin() as connection:
        await connection.execute(
            sqlalchemy.update(RUNS)
            .where(RUNS.c.agent_run_id == scene.RUN_A)
            .values(reply_seconds=seconds)
        )


def _seconds(client: fastapi.testclient.TestClient) -> list[float | None]:
    """Each reply's time on run A's trace, in order."""
    response = client.get(RUN)
    assert response.status_code == 200
    return [step["seconds"] for step in response.json()["steps"] if step["kind"] == "turn"]


def test_a_database_without_the_column_shows_no_times(
    client: fastapi.testclient.TestClient,
) -> None:
    assert _seconds(client) == [None] * 5


async def test_each_reply_shows_its_own_time_in_order(
    client: fastapi.testclient.TestClient, column: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await _times(column, FIVE)
    assert _seconds(client) == FIVE


@pytest.mark.parametrize(
    "seconds",
    [
        pytest.param(None, id="an older run"),
        pytest.param([], id="no replies saved"),
        pytest.param(FIVE[:4], id="one too few"),
        pytest.param([*FIVE, 1.0], id="one too many"),
    ],
)
async def test_no_times_unless_there_is_one_for_every_reply(
    client: fastapi.testclient.TestClient,
    column: sqlalchemy.ext.asyncio.AsyncEngine,
    seconds: list[float] | None,
) -> None:
    await _times(column, seconds)
    assert _seconds(client) == [None] * 5
