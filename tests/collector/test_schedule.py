"""The collector's timer: jobs start on wall-clock beats, never drift and never pile up."""

import asyncio
import datetime

import pytest
import structlog.testing

from tests.support.fakes import FakeClock
from velib.collector.schedule import SystemClock, next_beat, run_every, run_job

UTC = datetime.UTC
MINUTE = datetime.timedelta(minutes=1)


def at(clock_time: str) -> datetime.datetime:
    """A UTC time on 12 Dec 2026, from "HH:MM:SS"."""
    return datetime.datetime.fromisoformat(f"2026-12-12T{clock_time}+00:00")


@pytest.mark.parametrize(
    ("now", "period", "offset", "expected"),
    [
        ("14:00:20", MINUTE, datetime.timedelta(0), "14:01:00"),
        # Exactly on a beat: that beat is already gone, so the next one is a full period away.
        ("14:01:00", MINUTE, datetime.timedelta(0), "14:02:00"),
        # Tidy: one minute after each quarter hour.
        ("14:00:59", 15 * MINUTE, MINUTE, "14:01:00"),
        ("14:01:30", 15 * MINUTE, MINUTE, "14:16:00"),
        # Weather: once an hour at 50 minutes past.
        ("13:50:01", 60 * MINUTE, 50 * MINUTE, "14:50:00"),
    ],
)
def test_next_beat_is_the_first_beat_strictly_after_now(
    now: str, period: datetime.timedelta, offset: datetime.timedelta, expected: str
) -> None:
    assert next_beat(at(now), period, offset) == at(expected)


async def test_job_starts_on_each_beat_and_a_slow_run_skips_the_beat_it_missed() -> None:
    clock = FakeClock(at("14:00:20"))
    stop = asyncio.Event()
    beats: list[datetime.datetime] = []
    started: list[datetime.datetime] = []

    async def job(beat: datetime.datetime) -> None:
        """Record the run; the second run takes 84 seconds, the fifth asks to stop."""
        beats.append(beat)
        started.append(clock.now())
        if len(beats) == 2:
            clock.time += datetime.timedelta(seconds=84)
        if len(beats) == 5:
            stop.set()

    await run_every(job, name="fetch", period=MINUTE, stop=stop, clock=clock, run_limit_seconds=50)

    # 14:03 is missing: the 14:02 run was still going. 14:04 is back on the beat, with no drift.
    expected = [at("14:01:00"), at("14:02:00"), at("14:04:00"), at("14:05:00"), at("14:06:00")]
    assert beats == expected
    assert started == expected


async def test_a_failing_run_is_logged_and_the_next_beat_still_runs() -> None:
    clock = FakeClock(at("14:00:20"))
    stop = asyncio.Event()
    beats: list[datetime.datetime] = []

    async def job(beat: datetime.datetime) -> None:
        """Fail on the first run, then stop on the second."""
        beats.append(beat)
        if len(beats) == 1:
            raise RuntimeError("feed exploded")
        stop.set()

    with structlog.testing.capture_logs() as logs:
        await run_every(
            job, name="fetch", period=MINUTE, stop=stop, clock=clock, run_limit_seconds=50
        )

    assert beats == [at("14:01:00"), at("14:02:00")]
    failures = [line for line in logs if line["event"] == "job_failed"]
    assert len(failures) == 1
    assert failures[0]["job"] == "fetch"
    assert failures[0]["log_level"] == "error"


async def test_a_run_that_hangs_is_cut_off_at_the_timeout() -> None:
    clock = FakeClock(at("14:00:20"))
    stop = asyncio.Event()
    beats: list[datetime.datetime] = []

    async def job(beat: datetime.datetime) -> None:
        """Hang forever on the first run, then stop on the second."""
        beats.append(beat)
        if len(beats) == 1:
            await asyncio.Event().wait()
        stop.set()

    with structlog.testing.capture_logs() as logs:
        await run_every(
            job, name="fetch", period=MINUTE, stop=stop, clock=clock, run_limit_seconds=0.01
        )

    assert beats == [at("14:01:00"), at("14:02:00")]
    assert [line["event"] for line in logs] == ["job_timed_out"]


async def test_a_stop_request_ends_the_loop_without_running_the_job_again() -> None:
    clock = FakeClock(at("14:00:20"))
    stop = asyncio.Event()
    stop.set()
    beats: list[datetime.datetime] = []

    async def job(beat: datetime.datetime) -> None:
        beats.append(beat)

    await run_every(job, name="fetch", period=MINUTE, stop=stop, clock=clock, run_limit_seconds=50)

    assert beats == []


async def test_the_real_clock_wakes_at_once_when_a_stop_is_requested() -> None:
    stop = asyncio.Event()
    clock = SystemClock()
    asyncio.get_running_loop().call_soon(stop.set)

    assert await clock.wait(stop, 3600) is True
    assert await SystemClock().wait(asyncio.Event(), 0.001) is False
    assert clock.now().tzinfo is UTC


async def test_a_single_run_that_fails_is_logged_and_does_not_raise() -> None:
    async def job(_beat: datetime.datetime) -> None:
        raise RuntimeError("the database is away")

    with structlog.testing.capture_logs() as logs:
        await run_job(job, name="tidy", beat=at("14:00:07"), run_limit_seconds=50)

    [line] = logs
    assert (line["event"], line["job"], line["log_level"]) == ("job_failed", "tidy", "error")


async def test_a_timeout_raised_by_the_job_itself_is_a_failure_not_a_cut_off() -> None:
    async def job(_beat: datetime.datetime) -> None:
        raise TimeoutError("the bucket took too long")

    with structlog.testing.capture_logs() as logs:
        await run_job(job, name="tidy", beat=at("14:00:07"), run_limit_seconds=50)

    [line] = logs
    assert line["event"] == "job_failed"
