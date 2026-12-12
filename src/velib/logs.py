"""Structured logs: one JSON line per event on stdout, shaped for Google Cloud Logging.

Cloud Logging turns a JSON line into a structured entry by itself and lifts out
`severity`, `message` and `time` (an RFC 3339 UTC string, such as
2026-12-12T09:15:42.123456Z). It reads `timestamp` only as a {seconds, nanos}
object, so a string time must go in `time`. We keep structlog's `event` key as
well, because alerts filter on `jsonPayload.event`.
"""

import logging
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog
import structlog.contextvars
import structlog.processors
import structlog.stdlib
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

    Libraries (SQLAlchemy, Google's clients) log through Python's own `logging`.
    Their warnings and errors are sent through the same steps, so they come out
    in the same JSON shape with a real severity, not as loose text.
    """
    shared: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,
        _cloud_logging_fields,
        structlog.processors.TimeStamper(fmt="iso", utc=True, key="time"),
        structlog.processors.format_exc_info,
    ]
    structlog.configure(
        processors=[*shared, structlog.processors.JSONRenderer()],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
        cache_logger_on_first_use=False,
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[structlog.stdlib.add_logger_name, *shared],
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.JSONRenderer(),
            ],
        )
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.WARNING)
