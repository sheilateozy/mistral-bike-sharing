"""The trace judge's verdict on one run, read from its trace_judge row in either shape.

The newer row judges the move and the reports apart: details `move` and `reports`, each
`{verdict, reasons}` with verdict "sound" or "not_sound". An older row has one
`verdict` and `reasons` for the whole run, read as the move's, with no reports verdict.

The judge's reasons are shown without source labels: older rows cite them, as in
"[w1, w5]", and the page's pop-up has no use for them.
"""

import re
from collections.abc import Mapping
from typing import Any, Final

from velib.agent.station_agent.answer_checks import LABEL
from velib.web import schemas

# One label, or a range of them: "w1", "w16-w25", "w1\u2013w5".
_ITEM: Final = rf"{LABEL}(?:\s*[-\u2013]\s*{LABEL})?"
# A bracket of labels alone, with the space before it on its own line (a line break
# stays): "[w1, w5, w13]", "[q2]", "[context]", "[w16-w25]".
_LABELS: Final = re.compile(rf"[ \t]*\[\s*{_ITEM}(?:\s*,\s*{_ITEM})*\s*\]")

VERDICTS = {"sound": True, "not_sound": False}


class OddVerdict(ValueError):
    """A trace_judge row whose details have neither shape."""


def _verdict(part: object) -> schemas.Verdict:
    """One `{verdict, reasons}` as the page shows it."""
    if not isinstance(part, Mapping):
        raise OddVerdict(f"not an object: {part!r}")
    verdict, reasons = part.get("verdict"), part.get("reasons")
    if verdict not in VERDICTS or not isinstance(reasons, str):
        raise OddVerdict(f"not a verdict with reasons: {part!r}")
    return schemas.Verdict(sound=VERDICTS[verdict], reasons=_LABELS.sub("", reasons).lstrip())


def judgement(details: Any) -> tuple[schemas.Verdict, schemas.Verdict | None]:
    """The move's verdict, and the reports' (None for an older row); or `OddVerdict`."""
    if not isinstance(details, Mapping):
        raise OddVerdict(f"not an object: {details!r}")
    if "move" in details:
        reports = details.get("reports")
        return _verdict(details["move"]), None if reports is None else _verdict(reports)
    return _verdict(details), None
