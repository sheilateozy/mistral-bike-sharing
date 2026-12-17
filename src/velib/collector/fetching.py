"""What every feed fetch shares: the HTTP client, one GET with retries, and the run log.

A fetch can't be redone later, so the rules here are strict. Each try gets a hard
10-second limit and there are at most three tries, with pauses of about 2 and 4
seconds between them: the worst case is 37 seconds, so one minute's fetch never
runs into the next. The outcome of every fetch is written twice: as a log
line, which the "no successful fetch" alert counts, and as a `fetch_log` row,
which is the week's reliability record.
"""

import asyncio
import datetime

import httpx2
import sqlalchemy.exc
import sqlalchemy.ext.asyncio
import stamina
import structlog

from velib.collector.schedule import Clock
from velib.shared import database
from velib.shared.database_tables import Feed, FetchLog

log = structlog.get_logger()

# Names the program, never a person, an email address or a project.
USER_AGENT = "velib-collector/0.1"
TRY_SECONDS = 10.0
# The run-log row is a nice-to-have, so it gets little time. When the database is
# unreachable (not just slow), closing the dead connection can add about 10 seconds
# on top of this before the job moves on.
FETCH_LOG_WRITE_SECONDS = 5.0

# What `get` raises when a fetch fails; callers catch these as "the fetch failed".
FETCH_ERRORS = (httpx2.HTTPError, TimeoutError)
# The first status code that means "the server had a problem", which a retry can outlast.
FIRST_SERVER_ERROR = 500


def make_http_client(
    transport: httpx2.AsyncBaseTransport | None = None,
) -> httpx2.AsyncClient:
    """The one HTTP client the collector uses for every feed; tests pass a fake transport."""
    return httpx2.AsyncClient(
        headers={"user-agent": USER_AGENT},
        timeout=httpx2.Timeout(TRY_SECONDS),
        transport=transport,
    )


def _worth_retrying(error: BaseException) -> bool:
    """Whether trying again in a few seconds could help.

    Yes for network trouble, a try that ran out of time, and a server-side (5xx)
    error. No for any other error status: a wrong address (404) or "slow down"
    (429) is not fixed by asking again at once, and the next beat asks anyway.
    """
    if isinstance(error, httpx2.HTTPStatusError):
        return error.response.status_code >= FIRST_SERVER_ERROR
    return isinstance(error, FETCH_ERRORS)


# Worst case: 3 tries x 10 s + pauses of at most 2.5 s and 4.5 s = 37 s. `timeout`
# is a second guard on the same budget: no new try starts after 40 s.
@stamina.retry(
    on=_worth_retrying,
    attempts=3,
    timeout=40.0,
    wait_initial=2.0,
    wait_max=4.5,
    wait_jitter=0.5,
)
async def get(client: httpx2.AsyncClient, url: str, params: dict[str, str] | None = None) -> bytes:
    """The body of `url`, exactly as the server sent it.

    Tries up to three times. A try fails on a network error, an HTTP error status,
    or taking longer than 10 seconds in total; only failures that `_worth_retrying`
    accepts are tried again. The pauses carry a little randomness, so the two
    collector copies don't retry in step. Raises one of `FETCH_ERRORS` when a fetch
    fails for good.
    """
    async with asyncio.timeout(TRY_SECONDS):
        response = await client.get(url, params=params)
        response.raise_for_status()
        return response.content


class RunLog:
    """The record of each fetch: one log line and one `fetch_log` row.

    The row is best effort. If the database can't be reached, that is logged and
    dropped, because fetching must carry on through a database outage: the raw
    file in the bucket is what can't be redone.
    """

    def __init__(
        self,
        session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[
            sqlalchemy.ext.asyncio.AsyncSession
        ],
        collector: str,
        clock: Clock,
    ) -> None:
        self._session_factory = session_factory
        self._collector = collector
        self._clock = clock

    async def succeeded(
        self,
        feed: Feed,
        beat: datetime.datetime,
        *,
        saved: bool,
        data_timestamp: datetime.datetime | None,
    ) -> None:
        """Record that the beat's answer was fetched and is safely in the bucket.

        `saved` is False when the file was already there (the other copy saved it
        first, or the feed repeated itself). `data_timestamp` is the time written
        inside the answer; its distance from now is how late the data was.
        """
        finished_at = self._clock.now()
        data_age_seconds = (
            (finished_at - data_timestamp).total_seconds() if data_timestamp is not None else None
        )
        log.info(
            "fetch_succeeded",
            feed=feed.value,
            beat=beat.isoformat(),
            saved=saved,
            data_age_seconds=data_age_seconds,
        )
        await self._write(
            feed=feed.value,
            scheduled_at=beat,
            collector=self._collector,
            finished_at=finished_at,
            ok=True,
            saved=saved,
            error=None,
            data_timestamp=data_timestamp,
            data_age_seconds=data_age_seconds,
        )

    async def failed(self, feed: Feed, beat: datetime.datetime, error: str) -> None:
        """Record that the beat produced no saved answer, and why."""
        log.error("fetch_failed", feed=feed.value, beat=beat.isoformat(), error=error)
        await self._write(
            feed=feed.value,
            scheduled_at=beat,
            collector=self._collector,
            finished_at=self._clock.now(),
            ok=False,
            saved=False,
            error=error,
            data_timestamp=None,
            data_age_seconds=None,
        )

    async def _write(self, **row: object) -> None:
        """Upsert the `fetch_log` row, so a beat that is retried keeps its latest outcome."""
        try:
            async with (
                asyncio.timeout(FETCH_LOG_WRITE_SECONDS),
                self._session_factory() as session,
                session.begin(),
            ):
                await database.upsert(session, FetchLog, [row])
        except sqlalchemy.exc.SQLAlchemyError, OSError, TimeoutError:
            log.exception("fetch_log_write_failed", feed=row["feed"])
