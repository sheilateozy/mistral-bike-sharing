"""Structured logs: one JSON line per event on stdout, shaped for Google Cloud Logging.

Cloud Logging turns a JSON line into a structured entry by itself and lifts out
`severity`, `message` and `time` (an RFC 3339 UTC string, such as
2026-12-12T09:15:42.123456Z). It reads `timestamp` only as a {seconds, nanos}
object, so a string time must go in `time`. We keep structlog's `event` key as
well, because alerts filter on `jsonPayload.event`.
"""

import sys
from collections.abc import MutableMapping
from typing import Any

import structlog
import structlog.contextvars
import structlog.processors
import structlog.typing


def _cloud_logging_fields(
    _logger: structlog.typing.WrappedLogger,
    method_name: str,
    event_dict: structlog.typing.EventDict,
) -> MutableMapping[str, Any]:
    """Add `severity` (from the log method's name) and `message` (a copy of `event`)."""
    event_dict["severity"] = method_name.upper()
    event_dict["message"] = event_dict.get("event")
    return event_dict


def configure_logging(level: str) -> None:
    """Send every log event to stdout as one JSON line, dropping events below `level`.

    Loggers made earlier with `structlog.get_logger()` pick this up, because the
    logger cache stays off; that also keeps `structlog.testing.capture_logs()` working.
    """
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            _cloud_logging_fields,
            structlog.processors.TimeStamper(fmt="iso", utc=True, key="time"),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level.upper()),
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
        cache_logger_on_first_use=False,
    )
