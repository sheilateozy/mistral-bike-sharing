"""The station task: one station's run this hour, plugged into the shared loop.

`StationTask(facts)` builds everything for the one run from the facts the job
hands it: the instructions, the "Context" brief, the strict `submit_decision`
schema with this run's choices, the answer model that checks the same, and the
checks on how the answer's parts fit together.
"""

from collections.abc import Sequence
from typing import Any, Final, Literal

import pydantic

from velib.agent.review.station import brief, prompt
from velib.agent.review.station.answer import (
    NOW,
    DecisionAnswer,
    MoveAnswer,
    ReportAnswer,
    strip_citations,
)
from velib.agent.review.station.facts import StationFacts
from velib.agent.review.tools import tool

TASK_NAME: Final = "station"
PROMPT_VERSION: Final = prompt.PROMPT_VERSION
SUBMIT_DECISION: Final = "submit_decision"
# The longest texts of an answer, in words, counted without citation labels: what
# the agent is told, and what code refuses above. A model can't count its own words
# exactly, so a few words over the told limit pass.
NOTE_MAX_WORDS: Final = 150
MOVE_REASON_MAX_WORDS: Final = 60
REPORT_REASON_MAX_WORDS: Final = 80
NOTE_REFUSED_ABOVE: Final = 170
MOVE_REASON_REFUSED_ABOVE: Final = 70
# With a report, the move's reason is one short sentence: told 25 words, refused above 32.
MOVE_REASON_WITH_A_REPORT_MAX_WORDS: Final = 25
MOVE_REASON_WITH_A_REPORT_REFUSED_ABOVE: Final = 32
REPORT_REASON_REFUSED_ABOVE: Final = 92

# The kinds of report every run may give, and those only a run where an anomaly fired may.
REPORT_KINDS: Final = ("station_fault", "faulty_bikes", "access_blocked", "other")
ANOMALY_REPORT_KINDS: Final = ("unusual_demand", "ordinary", "unexplained")

_KEEP_NULL: Final = (
    "With keep, leave direction, bikes_needed and by_when null; code fills in its own proposal."
)
_CITE: Final = "Put a label right after each fact, such as [context], [q1] or [q1, w2]."


def words(text: str | None) -> int:
    """How many words `text` has, its citation labels left out."""
    return len(strip_citations(text or "").split())


def _strict_object(properties: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """A JSON schema object as strict mode wants it: every property required, nothing else."""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
        **extra,
    }


class StationTask:
    """One station's run: a `Task` whose answer keeps or changes code's move and reports.

    Everything is built once, from `facts`, when the task is made.
    """

    def __init__(self, facts: StationFacts) -> None:
        self.facts = facts
        self._kinds = REPORT_KINDS + (ANOMALY_REPORT_KINDS if facts.anomaly_fired else ())
        self._by_when = (NOW, *facts.by_when_choices)
        self._room_out = facts.bikes_now
        self._room_in = facts.docks - facts.bikes_now
        self._system_prompt = prompt.system_prompt(facts)
        self._brief = brief.render_brief(facts)
        self._final_tool = self._build_final_tool()
        self._answer_type = self._build_answer_type()

    @property
    def name(self) -> str:
        """The task's name, saved with every run."""
        return TASK_NAME

    @property
    def prompt_version(self) -> str:
        """Which wording of the prompt this is."""
        return PROMPT_VERSION

    @property
    def system_prompt(self) -> str:
        """The instructions, with the anomaly parts only when an anomaly fired."""
        return self._system_prompt

    @property
    def brief(self) -> str:
        """The "Context": every fact code hands this run."""
        return self._brief

    @property
    def final_tool(self) -> dict[str, Any]:
        """`submit_decision`, strict, with this run's choices."""
        return self._final_tool

    @property
    def answer_type(self) -> type[DecisionAnswer]:
        """The model that checks `submit_decision`'s arguments as the schema does."""
        return self._answer_type

    def reasons_of(self, answer: DecisionAnswer) -> Sequence[str]:
        """The move's reason, each report's reason, and the note: every label in them must exist."""
        note = [answer.note_for_next_run] if answer.note_for_next_run else []
        return [answer.move.reason, *(report.reason for report in answer.reports), *note]

    def problems(self, answer: DecisionAnswer) -> list[str]:
        """The checks on how the answer's parts fit together, one sentence each.

        Only what makes an answer unusable is checked; nothing forces a look-up.
        """
        move = answer.move
        problems = []
        sent = (move.direction, move.bikes_needed, move.by_when)
        proposal = self.facts.proposal
        if move.decision == "keep":
            # A keep that repeats code's proposal is a keep; one with other numbers is unclear.
            # With 0 bikes the schema says direction and by_when are null, so both forms match.
            repeats = {(proposal.direction, proposal.bikes_needed, proposal.by_when)}
            if proposal.bikes_needed == 0:
                repeats.add((None, 0, None))
            if sent != (None, None, None) and sent not in repeats:
                problems.append(
                    "You sent keep with move.direction, move.bikes_needed and move.by_when that "
                    f"differ from code's proposal ({brief.proposal_words(self.facts)}): which do "
                    "you mean, keep (leave the three null) or change (send the numbers you want)?"
                )
        elif move.bikes_needed is None:
            problems.append("With change, move.bikes_needed must be filled: 0 means no move.")
        elif move.bikes_needed > 0:
            problems += [
                f"With change and bikes_needed above 0, move.{field} must be filled."
                for field in ("direction", "by_when")
                if getattr(move, field) is None
            ]
        if (
            move.decision == "change"
            and move.bikes_needed is not None
            and move.direction is not None
        ):
            removing = move.direction == "remove_bikes"
            room = self._room_out if removing else self._room_in
            if move.bikes_needed > room:
                problems.append(
                    f"move.bikes_needed is {move.bikes_needed}, but there is room to "
                    f"{'remove' if removing else 'add'} only {room} bikes "
                    f"({self.facts.bikes_now} bikes in {self.facts.docks} docks)."
                )
        problems += [
            f"Report {number} has kind {report.kind}, so its faulty_bikes_count must be null: "
            "only a faulty_bikes report counts bikes."
            for number, report in enumerate(answer.reports, start=1)
            if report.kind != "faulty_bikes" and report.faulty_bikes_count is not None
        ]
        problems += self._length_problems(answer)
        if self.facts.anomaly_fired and not answer.reports:
            problems.append(
                "An anomaly fired at this station, so reports needs at least one item, "
                "the first saying why it fired."
            )
        return problems

    def _length_problems(self, answer: DecisionAnswer) -> list[str]:
        """The texts well over their word limits, each counted without its labels.

        Refused above the `*_REFUSED_ABOVE` counts; the message names the told limit.
        """
        problems = []
        said = words(answer.move.reason)
        if answer.reports and said > MOVE_REASON_WITH_A_REPORT_REFUSED_ABOVE:
            problems.append(
                f"move.reason has {said} words without its labels; with a report it may have at "
                f"most {MOVE_REASON_WITH_A_REPORT_MAX_WORDS}. Shorten it to one sentence on what "
                "the problem means for bikes here; the evidence belongs in the report."
            )
        elif said > MOVE_REASON_REFUSED_ABOVE:
            problems.append(
                f"move.reason has {said} words without its labels; it may have at most "
                f"{MOVE_REASON_MAX_WORDS}. Shorten it to what is happening at the station and "
                "what drives the move."
            )
        for number, report in enumerate(answer.reports, start=1):
            said = words(report.reason)
            if said > REPORT_REASON_REFUSED_ABOVE:
                problems.append(
                    f"Report {number}'s reason has {said} words without its labels; it may have "
                    f"at most {REPORT_REASON_MAX_WORDS}. Shorten it."
                )
        said = words(answer.note_for_next_run)
        if said > NOTE_REFUSED_ABOVE:
            problems.append(
                f"note_for_next_run has {said} words without its labels; it may have at most "
                f"{NOTE_MAX_WORDS}. Keep only what your next run would otherwise have to find "
                "again."
            )
        return problems

    def _build_final_tool(self) -> dict[str, Any]:
        """`submit_decision` in the shape verified against Mistral's strict mode."""
        facts = self.facts
        reports: dict[str, Any] = {
            "type": "array",
            "description": "One item for each thing the operator should act on. Empty when there "
            "is nothing to act on, which is the usual case. Never a heads-up that ends in no "
            "action: that goes in note_for_next_run or nowhere.",
            "items": _strict_object(
                {
                    "kind": {
                        "type": "string",
                        "enum": list(self._kinds),
                        "description": "What kind of thing it is, from the kinds of report in "
                        "your instructions.",
                    },
                    "faulty_bikes_count": {
                        "type": ["integer", "null"],
                        "minimum": 0,
                        "description": "Your estimate of how many bikes at the station are "
                        "broken. null unless kind is faulty_bikes.",
                    },
                    "reason": {
                        "type": "string",
                        "description": "At most 4 sentences and "
                        f"{REPORT_REASON_MAX_WORDS} words: what is wrong and the evidence for it. It "
                        "never says what the operator should do; the page adds that from the "
                        f"kind. For faulty_bikes, how the count was estimated. {_CITE}",
                    },
                }
            ),
        }
        if facts.anomaly_fired:
            reports["minItems"] = 1
            reports["description"] += (
                " An anomaly fired at this station: give at least one item, and make the first "
                "say why it fired."
            )
        move = _strict_object(
            {
                "decision": {
                    "type": "string",
                    "enum": ["keep", "change"],
                    "description": "keep leaves code's proposal as it is: then direction, "
                    "bikes_needed and by_when are null, and code fills in its own. change sets "
                    "your own move.",
                },
                "direction": {
                    "type": ["string", "null"],
                    "enum": ["add_bikes", "remove_bikes", None],
                    "description": "add_bikes or remove_bikes. Null when bikes_needed is 0. "
                    + _KEEP_NULL,
                },
                "bikes_needed": {
                    "type": ["integer", "null"],
                    "minimum": 0,
                    "maximum": max(self._room_out, self._room_in),
                    "description": "How many bikes to add or remove: 0 up to the room there "
                    f"is, {self._room_out} to remove or {self._room_in} to add. 0 means no "
                    f"move. {_KEEP_NULL}",
                },
                "by_when": {
                    "type": ["string", "null"],
                    "enum": [*self._by_when, None],
                    "description": "When the move must be done by: now, or the Paris start "
                    "time of one of the next three hours. Null when bikes_needed is 0. "
                    + _KEEP_NULL,
                },
                "reason": {
                    "type": "string",
                    "description": "At most 3 sentences and "
                    f"{MOVE_REASON_MAX_WORDS} words, always filled, for keep too. The operator "
                    "reads it on the station's card, under the move. It says what is happening "
                    f"at the station and what drives the move. {_CITE}",
                },
            },
            description="The bikes to move at this station: keep code's proposal or change it.",
        )
        note = {
            "type": ["string", "null"],
            "description": f"At most {NOTE_MAX_WORDS} words. A note you leave for yourself: you "
            "will read it when you next run for this station, usually an hour later. It holds "
            "what that run needn't find out again: each fact with the hours or dates it holds "
            'for and when it was checked, such as "no transport strike today (checked 09:00)" '
            'or "street market here until 13:30". Null when there is nothing worth passing on.',
        }
        return tool(
            SUBMIT_DECISION,
            "End the run with your answer for this station. Call it on its own, after you have "
            f"read the results of your other calls. {_KEEP_NULL} If a check fails you get the "
            "problems back and can submit again.",
            {"move": move, "reports": reports, "note_for_next_run": note},
            ["move", "reports", "note_for_next_run"],
        )

    def _build_answer_type(self) -> type[DecisionAnswer]:
        """The answer model with this run's choices, checking what the schema checks."""
        kind = Literal[self._kinds]  # ty: ignore[invalid-type-form] # the run's kinds, known only at run time
        by_when = Literal[self._by_when]  # ty: ignore[invalid-type-form] # the run's hours, known only at run time
        report = pydantic.create_model("Report", __base__=ReportAnswer, kind=(kind, ...))
        move = pydantic.create_model(
            "Move",
            __base__=MoveAnswer,
            bikes_needed=(
                int | None,
                pydantic.Field(ge=0, le=max(self._room_out, self._room_in)),
            ),
            by_when=(by_when | None, ...),
        )
        return pydantic.create_model(
            "SubmitDecision",
            __base__=DecisionAnswer,
            move=(move, ...),
            reports=(
                list[report],  # ty: ignore[invalid-type-form] # the report model is built for this run
                pydantic.Field(min_length=1 if self.facts.anomaly_fired else 0),
            ),
        )
