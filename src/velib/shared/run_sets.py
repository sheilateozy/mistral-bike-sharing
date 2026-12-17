"""The past sets: the live week's hours before the live job started, run afterwards.

The live job started on 17 December 2026 at 15:00 Paris time. The week's earlier hours
are run as replays with their true times, one set a Paris day, under labels that start
with `PAST_PREFIX` (`past-2026-12-12` and on). The scorer scores each with the live
hours of its day joined in (`velib.evals.saving.score_writer`), and the activity page shows
them on the live week (`velib.web.tab_run_sets`).
"""

from typing import Final

PAST_PREFIX: Final = "past-"


def is_past(label: str | None) -> bool:
    """Whether `label` names a past set."""
    return label is not None and label.startswith(PAST_PREFIX)
