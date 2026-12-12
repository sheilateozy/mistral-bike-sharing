"""Logs: one JSON line per event on stdout, in the shape Google Cloud Logging reads by itself."""

import datetime
import json
import logging
from collections.abc import Iterator

import pytest
import structlog
import structlog.contextvars
import structlog.testing

from velib.logs import configure_logging

log = structlog.get_logger()


@pytest.fixture(autouse=True)
def reset_logging() -> Iterator[None]:
    """Put structlog back to its defaults, so other tests' log capture is unaffected."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    structlog.reset_defaults()
    structlog.contextvars.clear_contextvars()
    root.handlers[:] = handlers
    root.setLevel(level)


def test_one_event_is_one_json_line_cloud_logging_understands(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")
    structlog.contextvars.bind_contextvars(collector="collector-0")

    log.info("fetch_saved", feed="station_status")
    log.debug("too_quiet_to_show")

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["severity"] == "INFO"
    assert entry["message"] == "fetch_saved"
    assert entry["event"] == "fetch_saved"
    assert entry["feed"] == "station_status"
    assert entry["collector"] == "collector-0"
    # Cloud Logging reads a string time only from `time`; a string `timestamp` is ignored.
    assert "timestamp" not in entry
    assert entry["time"].endswith("Z")
    stamp = datetime.datetime.fromisoformat(entry["time"])
    assert stamp.utcoffset() == datetime.timedelta(0)


def test_exception_stays_on_one_line(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")

    try:
        _ = 1 / 0
    except ZeroDivisionError:
        log.exception("job_failed", job="tidy")

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["severity"] == "ERROR"
    assert entry["event"] == "job_failed"
    assert "ZeroDivisionError" in json.dumps(entry)


def test_capture_logs_still_works_after_configuring() -> None:
    configure_logging("INFO")

    with structlog.testing.capture_logs() as captured:
        log.warning("feed_stale", age_seconds=600)

    assert captured == [{"event": "feed_stale", "age_seconds": 600, "log_level": "warning"}]


def test_a_library_warning_comes_out_in_the_same_json_shape(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")

    # Libraries such as SQLAlchemy and Google's clients log through `logging`, not structlog.
    logging.getLogger("sqlalchemy.pool").warning("connection %s was reset", 7)
    logging.getLogger("sqlalchemy.pool").info("too quiet to show")

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["severity"] == "WARNING"
    assert entry["message"] == "connection 7 was reset"
    assert entry["logger"] == "sqlalchemy.pool"
    assert entry["time"].endswith("Z")
