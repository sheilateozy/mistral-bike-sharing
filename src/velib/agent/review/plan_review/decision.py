"""The plan review's own part of a run: its final tool, and the checks on a decision."""

import dataclasses
from collections.abc import Sequence
from typing import Any, ClassVar, Final, Literal, Self

import pydantic

from velib.agent.review.plan_review import prompt
from velib.agent.review.tools import Arguments, tool

TASK_NAME: Final = "plan_review"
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
            "type": "integer",
            "description": "Only with 'change': the bikes the truck brings in (a positive "
            "number) or takes away (a negative number) before 06:00. 0 means no truck. "
            "Leave it out with 'keep'.",
        },
        "reason": {
            "type": "string",
            "description": "Two or three plain sentences for the dispatcher: what the "
            "forecast expects here tomorrow, how that compares with a usual day, and why "
            "this count. With 'change', also what the draft missed. Never say why the "
            "forecast expects something. Right after each fact that came from a tool, put "
            "that result's id in square brackets, such as [q3] or [w2]. Use only numbers "
            "that are in your brief or in your results.",
        },
    },
    ["decision", "reason"],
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
            raise ValueError("with 'keep', leave move out: the draft's move stands")
        if self.decision == "change" and self.move is None:
            raise ValueError("'change' needs a move: the bikes to bring in or take away")
        return self


class StationDraft(pydantic.BaseModel):
    """The facts of one station's draft that the checks need."""

    model_config = pydantic.ConfigDict(frozen=True)

    station_id: int
    docks: int
    count_at_0130: int
    draft_move: int


@dataclasses.dataclass(frozen=True)
class PlanReviewTask:
    """The review of one station's draft: a `Task` whose answer keeps or changes the move."""

    station: StationDraft
    brief: str
    system_prompt: str = dataclasses.field(default_factory=prompt.system_prompt)
    prompt_version: str = prompt.PROMPT_VERSION

    name: ClassVar[str] = TASK_NAME
    final_tool: ClassVar[dict[str, Any]] = SUBMIT_DECISION_TOOL
    answer_type: ClassVar[type[SubmitDecisionArgs]] = SubmitDecisionArgs

    def reason_of(self, answer: SubmitDecisionArgs) -> str:
        """The reason is the text whose citations and numbers are checked."""
        return answer.reason

    def own_numbers(self, answer: SubmitDecisionArgs) -> Sequence[str]:
        """A change may state its own move and the count that move leaves."""
        if answer.move is None:
            return ()
        return (str(abs(answer.move)), str(self.station.count_at_0130 + answer.move))

    def problems(self, answer: SubmitDecisionArgs, cited: int) -> list[str]:
        """The checks on a change: not the draft's own move, inside the docks, and cited."""
        if answer.move is None:
            return []
        problems = []
        station = self.station
        count_after = station.count_at_0130 + answer.move
        if answer.move == station.draft_move:
            problems.append(
                f"A move of {station.draft_move} is the draft's own move. Submit 'keep' to leave "
                "the draft as it is."
            )
        elif not 0 <= count_after <= station.docks:
            problems.append(
                f"A move of {answer.move} would leave the station holding {count_after} bikes. "
                f"It holds {station.count_at_0130} now and has {station.docks} docks, so the "
                f"move must leave between 0 and {station.docks}."
            )
        if cited == 0:
            problems.append(
                "A change must cite its evidence. Put the id of a result of this run in the "
                "reason, such as [q3] or [w2]."
            )
        return problems
