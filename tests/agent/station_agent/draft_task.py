"""A task for the shared loop's tests: keep or change one station's draft move.

It stands in for a real task, so the loop and the shared checks are tested on
their own: a final tool with a nullable field, a validator that refuses some
answers, and checks of the task's own that can fail beside the shared ones.
"""

import dataclasses
from collections.abc import Sequence
from typing import Any, ClassVar, Final, Literal, Self

import pydantic

from velib.agent.station_agent import answer_checks
from velib.agent.station_agent.tools import tool_definitions as tools
from velib.agent.station_agent.tools.tool_definitions import Arguments, tool

TASK_NAME: Final = "draft_review"
SUBMIT_DECISION: Final = "submit_decision"

SUBMIT_DECISION_TOOL: Final = tool(
    SUBMIT_DECISION,
    "End the review with your decision for this station. Call it on its own, after you "
    "have read the results of your other calls. If a check fails you get the error back "
    "and can submit again.",
    {
        "decision": {
            "type": "string",
            "enum": ["keep", "change"],
            "description": "'keep' leaves the draft's move as it is. 'change' sets a new move.",
        },
        "move": {
            "type": ["integer", "null"],
            "description": "Only with 'change': the bikes the truck brings in (a positive "
            "number) or takes away (a negative number). 0 means no truck. null with 'keep'.",
        },
        "reason": {
            "type": "string",
            "description": "Why this count, in plain sentences. Right after each fact that "
            "came from a tool, put that result's id in square brackets, such as [q3] or [w2].",
        },
    },
    # Strict mode wants every property listed; a keep sends move as null.
    ["decision", "move", "reason"],
)


class SubmitDecisionArgs(Arguments):
    """The arguments of `submit_decision`: a move comes with "change" and only with "change"."""

    decision: Literal["keep", "change"]
    move: int | None = None
    reason: str = pydantic.Field(min_length=1)

    @pydantic.model_validator(mode="after")
    def _move_goes_with_change(self) -> Self:
        """Refuse a "keep" that carries a move, and a "change" that carries none."""
        if self.decision == "keep" and self.move is not None:
            raise ValueError("with 'keep', move must be null: the draft's move stands")
        if self.decision == "change" and self.move is None:
            raise ValueError("'change' needs a move: the bikes to bring in or take away")
        return self


class StationDraft(pydantic.BaseModel):
    """The facts of one station's draft that the checks need."""

    model_config = pydantic.ConfigDict(frozen=True)

    station_id: int
    docks: int
    bikes_now: int
    draft_move: int


# A test task's look-up tools: any description will do.
DRAFT_LOOKUP_TOOLS: Final = (
    tools.query_data_tool("Run one read-only SQL query on the draft's tables."),
    tools.WEB_SEARCH_TOOL,
)


@dataclasses.dataclass(frozen=True)
class DraftTask:
    """The review of one station's draft: a `Task` whose answer keeps or changes the move."""

    station: StationDraft
    brief: str
    system_prompt: str
    prompt_version: str

    name: ClassVar[str] = TASK_NAME
    lookup_tools: ClassVar[tuple[dict[str, Any], ...]] = DRAFT_LOOKUP_TOOLS
    final_tool: ClassVar[dict[str, Any]] = SUBMIT_DECISION_TOOL
    answer_type: ClassVar[type[SubmitDecisionArgs]] = SubmitDecisionArgs

    def reasons_of(self, answer: SubmitDecisionArgs) -> Sequence[str]:
        """The reason is the one text whose citations are checked."""
        return (answer.reason,)

    def problems(self, answer: SubmitDecisionArgs) -> list[str]:
        """The checks on a change: not the draft's own move, inside the docks, and citing a result."""
        if answer.move is None:
            return []
        problems = []
        station = self.station
        count_after = station.bikes_now + answer.move
        if answer.move == station.draft_move:
            problems.append(
                f"A move of {station.draft_move} is the draft's own move. Submit 'keep' to leave "
                "the draft as it is."
            )
        elif not 0 <= count_after <= station.docks:
            problems.append(
                f"A move of {answer.move} would leave the station holding {count_after} bikes. "
                f"It holds {station.bikes_now} now and has {station.docks} docks, so the "
                f"move must leave between 0 and {station.docks}."
            )
        # Whether each label exists is the shared check's job; here a change needs one.
        if not any(
            label != answer_checks.CONTEXT for label in answer_checks.citations(answer.reason)
        ):
            problems.append(
                "A change must cite its evidence. Put the id of a result of this run in the "
                "reason, such as [q3] or [w2]."
            )
        return problems
