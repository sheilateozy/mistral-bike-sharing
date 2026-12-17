"""A scripted model for whole hours of the job: each station's reply is set by its name.

The runs of an hour go at the same time, so one shared script would be read out of
order. Each reply is chosen by the station's name in the run's brief instead.
"""

import asyncio
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

from tests.agent.job import scene
from tests.agent.review.fakes import call, says
from velib.agent.review import model

# The move the scripted agent chooses at every station.
MOVE = {"direction": "remove_bikes", "bikes_needed": 1, "by_when": "now"}
NO_MOVE = {"direction": None, "bikes_needed": 0, "by_when": None}
NOTE = "No strike today [context]; market here until 13:30 [w1]."
# The note as saved: its labels taken out.
SAVED_NOTE = "No strike today; market here until 13:30."


class StationModels:
    """Moves one bike away from every station, except the stations it is told to break.

    A station in `fail` gets a failed model call; one in `hang` never gets a reply.
    `move` is the move it chooses instead. An anomaly is reported with `anomaly_kind` as the first report. Every move's reason
    is `move_reason`, and every report's reason `report_reason`.
    """

    name = "scripted-model"
    settings: Mapping[str, Any] = MappingProxyType({"model": "scripted-model"})

    def __init__(
        self,
        *,
        fail: Sequence[int] = (scene.BOTH,),
        hang: Sequence[int] = (),
        anomaly_kind: str = "ordinary",
        move: Mapping[str, Any] = MappingProxyType(MOVE),
        move_reason: str = "It may fill [context].",
        report_reason: str = "Looked at the hours [context].",
    ) -> None:
        self.briefs: list[str] = []
        # The tools each call was sent, by the station's name.
        self.tools: dict[str, list[dict[str, Any]]] = {}
        self._fail = [scene.NAMES[station] for station in fail]
        self._hang = [scene.NAMES[station] for station in hang]
        self._anomaly_kind = anomaly_kind
        self._move = dict(move)
        self._move_reason = move_reason
        self._report_reason = report_reason

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]], cache_key: str
    ) -> model.ModelReply:
        """Fail, hang, or submit a move that cites the context."""
        del cache_key
        brief = str(messages[1]["content"])
        self.briefs.append(brief)
        for name in scene.NAMES.values():
            if name in brief:
                self.tools[name] = list(tools)
        if any(name in brief for name in self._fail):
            raise model.ModelCallFailed("The model gave no reply.")
        if any(name in brief for name in self._hang):
            await asyncio.Event().wait()
        reports = []
        if "## The anomaly\n" in brief:
            reports = [
                {
                    "kind": self._anomaly_kind,
                    "reason": self._report_reason,
                }
            ]
        answer = {
            "move": self._move | {"reason": self._move_reason},
            "reports": reports,
            "note_for_next_run": NOTE,
        }
        return says(call("submit_decision", "c1", **answer))
