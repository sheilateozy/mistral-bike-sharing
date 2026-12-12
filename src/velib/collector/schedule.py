"""The collector's timer: start a job on fixed wall-clock beats.

Each beat is worked out from the wall clock, so the timer can't drift. A job runs
inside its own loop, so two runs of it never overlap, and a run that overshoots
skips the beats it missed instead of piling them up. The clock is handed in, so
tests can swap in one they control.
"""

import asyncio
import datetime
from collections.abc import Awaitable, Callable
from typing import Protocol

import structlog

log = structlog.get_logger()

EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)


class Clock(Protocol):
    """Where the timer gets the time from, and how it waits."""

    def now(self) -> datetime.datetime:
        """The current time, in UTC."""
        ...

    async def wait(self, stop: asyncio.Event, seconds: float) -> bool:
        """Wait up to `seconds`. True means a stop was requested, so don't run the job."""
        ...


class SystemClock:
    """The real clock."""

    def now(self) -> datetime.datetime:
        """The current time, in UTC."""
        return datetime.datetime.now(datetime.UTC)

    async def wait(self, stop: asyncio.Event, seconds: float) -> bool:
        """Sleep for `seconds`, but wake at once if `stop` is set (Kubernetes sent SIGTERM)."""
        try:
            async with asyncio.timeout(seconds):
                await stop.wait()
        except TimeoutError:
            return False
        return True


def next_beat(
    now: datetime.datetime, period: datetime.timedelta, offset: datetime.timedelta
) -> datetime.datetime:
    """The first beat strictly after `now`.

    Beats sit `period` apart, counted from 1970-01-01 00:00 UTC, then shifted by
    `offset`. A 15-minute period with a 1-minute offset gives :01, :16, :31, :46.
    """
    beats_so_far = (now - EPOCH - offset) // period
    return EPOCH + offset + (beats_so_far + 1) * period


async def run_job(
    job: Callable[[datetime.datetime], Awaitable[None]],
    *,
    name: str,
    beat: datetime.datetime,
    run_limit_seconds: float,
) -> None:
    """Run `job(beat)` once. A run that fails or overruns is logged and dropped, never raised."""
    limit = asyncio.timeout(run_limit_seconds)
    try:
        async with limit:
            await job(beat)
    except Exception:
        # A TimeoutError is only "ran out of time" if our own limit fired; one the
        # job raised by itself (a slow bucket, say) is an ordinary failure.
        if limit.expired():
            log.exception(
                "job_timed_out", job=name, beat=beat.isoformat(), limit_seconds=run_limit_seconds
            )
        else:
            log.exception("job_failed", job=name, beat=beat.isoformat())


async def run_every(
    job: Callable[[datetime.datetime], Awaitable[None]],
    *,
    name: str,
    period: datetime.timedelta,
    offset: datetime.timedelta = datetime.timedelta(0),
    stop: asyncio.Event,
    clock: Clock,
    run_limit_seconds: float,
) -> None:
    """Run `job(beat)` on every beat until `stop` is set.

    The job gets the beat it was started for. A run that fails or takes longer than
    `run_limit_seconds` is logged and dropped, and the loop carries on: one bad run
    must never end the collector.
    """
    while not stop.is_set():
        now = clock.now()
        beat = next_beat(now, period, offset)
        if await clock.wait(stop, (beat - now).total_seconds()):
            return
        await run_job(job, name=name, beat=beat, run_limit_seconds=run_limit_seconds)
