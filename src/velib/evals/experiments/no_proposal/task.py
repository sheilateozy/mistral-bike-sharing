"""The agent without the calculation's proposal: the other side of a small test of our setup.

The agent normally starts from a move a deterministic calculation proposes, and
keeps or changes it. To test that choice, `NoProposalTask` is the same run with
the proposal gone: the same model, tools, forecast and facts, but the agent
picks the direction, the number of bikes and the time itself. `__main__.py` runs
both agents on the same station days and counts the riders each one saved.

The texts are the real agent's own with each mention of the proposal replaced,
so every other word stays the same. A passage that is no longer found raises:
the two versions can't drift apart unseen.
"""

import copy
from typing import Any, Final, Literal

import pydantic

from velib.agent.review.station import brief, prompt
from velib.agent.review.station.answer import DecisionAnswer, MoveAnswer
from velib.agent.review.station.facts import StationFacts
from velib.agent.review.station.task import StationTask

VERSION: Final = f"{prompt.PROMPT_VERSION}-no-proposal"

# Each passage of the instructions that speaks of the proposed move, and what it becomes.
_INSTRUCTIONS: Final = (
    (
        (
            " From that forecast, a deterministic calculation gives a proposed move: the direction "
            "(add or remove bikes), how many bikes, and by when. It tries every number of bikes and "
            "keeps the one that should turn away the fewest riders. Your brief, under the heading "
            '"Context", gives the proposed move and the facts about this station.'
        ),
        (
            ' Your brief, under the heading "Context", gives that forecast and the facts about this '
            "station."
        ),
    ),
    (
        "1. **The bike move.** Keep the proposed move, or change it.",
        (
            "1. **The bike move.** Choose the direction (add or remove bikes), how many bikes, and by "
            "when; or choose no move."
        ),
    ),
    (
        (
            "**The default.** Keep the proposed move. It comes from the forecast, and the forecast is "
            "right in an ordinary hour. In your reason,"
        ),
        (
            "**Choosing the move.** Choose the move that should turn away the fewest riders over the "
            "next 3 hours. 0 bikes means no move. In your reason,"
        ),
    ),
    (
        (
            "**When to change the number.** When you've found something different about this hour or "
            "this day that the forecast can't know,"
        ),
        (
            "**When the forecast isn't enough.** When you've found something different about this hour "
            "or this day that the forecast can't know,"
        ),
    ),
    (
        "Before you change a move, say which way the fact pushes riders:",
        "Before you use it in your move, say which way the fact pushes riders:",
    ),
    (
        (
            "Change the number only when what you found is big next to the station's usual riders. If "
            "you can't say roughly how many riders it adds or removes here, keep the proposed move."
        ),
        (
            "Let it change your number only when what you found is big next to the station's usual "
            "riders. If you can't say roughly how many riders it adds or removes here, go by the "
            "forecast."
        ),
    ),
    (
        (
            "**When to change the direction.** Rarely. Only when you've found something that will push "
            "the station the other way within the 3 hours, and it is still going on. Something that "
            "already happened, such as a surge in the last hour, is not enough: the forecast has seen "
            "that hour. If what you found only cancels the trouble, set the number to 0.\n\n"
            "**When to change the deadline.** Only when you've found a fact with a time attached, such "
            "as doors opening at 19:00 or a march reaching the street at 15:00.\n\n"
        ),
        (
            "Something that already happened, such as a surge in the last hour, is not enough: the "
            "forecast has seen that hour.\n\n"
        ),
    ),
    (
        (
            "That alone doesn't justify a different number. Take it as a cue to look harder before you "
            "keep the proposed move."
        ),
        "Take it as a cue to look harder before you choose.",
    ),
    (
        (
            "Don't say whether you kept or changed the proposed move, and don't mention the "
            "calculation, the forecast model,"
        ),
        "Don't mention the forecast model,",
    ),
    (
        "check one of those again before you change a move because of it.",
        "check one of those again before you choose a move because of it.",
    ),
    (
        (
            "    - If you keep the proposed move, `direction`, `bikes_needed` and `by_when` are null. "
            "The proposed move is filled in for you.\n"
            "    - If you change it, `bikes_needed` has a number. If that number is above 0, give "
            "`direction` and `by_when` too. 0 means no bikes move.\n"
        ),
        (
            "    - `bikes_needed` has a number. If that number is above 0, give `direction` and "
            "`by_when` too. 0 means no bikes move.\n"
        ),
    ),
)
_SIZED_ON: Final = ", which the proposed move was sized on"
# How the context says what the agent did with the proposal at an earlier hour.
_DID: Final = (" You kept the proposed move.", " You changed the proposed move.")
# The final tool's sentences about keeping the proposal.
_KEEP_WORDS: Final = (
    " With keep, leave direction, bikes_needed and by_when null; the proposed move is filled in "
    "for you."
)


def _replace_once(text: str, old: str, new: str) -> str:
    """`text` with its one `old` made `new`; raises if `old` isn't there exactly once."""
    if text.count(old) != 1:
        raise ValueError(f"the agent's text changed: {old[:60]!r} is there {text.count(old)} times")
    return text.replace(old, new)


def instructions(anomaly_fired: bool) -> str:
    """The real agent's instructions for one run, with no proposed move."""
    text = prompt.instructions(anomaly_fired)
    for old, new in _INSTRUCTIONS:
        text = _replace_once(text, old, new)
    return text


def render_brief(facts: StationFacts) -> str:
    """The real agent's "Context" for one run, with no proposed move."""
    words = brief.proposal_words(facts)
    section = f"## The proposed move\n\n{words[0].upper()}{words[1:]}.\n\n"
    text = _replace_once(brief.render_brief(facts), section, "")
    if facts.on_need_list:
        text = _replace_once(text, _SIZED_ON, "")
    for did in _DID:
        text = text.replace(did, "")
    return text


class _OwnMove(MoveAnswer):
    """A move with no keep or change: saved as a change, which carries its own numbers."""

    decision: Literal["change"] = "change"


class NoProposalTask(StationTask):
    """One station's run where the agent picks the move itself, from the same facts."""

    def __init__(self, facts: StationFacts) -> None:
        super().__init__(facts)
        self._system_prompt = instructions(facts.anomaly_fired)
        self._brief = render_brief(facts)

    @property
    def prompt_version(self) -> str:
        """The real agent's wording, marked as having no proposal."""
        return VERSION

    def problems(self, answer: DecisionAnswer) -> list[str]:
        """The real agent's checks, without their words about keep and change."""
        return [
            problem.replace("With change and bikes_needed", "With bikes_needed").replace(
                "With change, move.bikes_needed", "move.bikes_needed"
            )
            for problem in super().problems(answer)
        ]

    def _build_final_tool(self) -> dict[str, Any]:
        """`submit_decision` with no keep or change, and no words about a proposal."""
        built = copy.deepcopy(super()._build_final_tool())
        function = built["function"]
        function["description"] = _replace_once(function["description"], _KEEP_WORDS, "")
        move = function["parameters"]["properties"]["move"]
        del move["properties"]["decision"]
        move["required"].remove("decision")
        move["description"] = "The bikes to move at this station."
        for field in ("direction", "bikes_needed", "by_when"):
            one = move["properties"][field]
            one["description"] = _replace_once(one["description"], _KEEP_WORDS, "")
        reason = move["properties"]["reason"]
        reason["description"] = _replace_once(
            reason["description"], "always filled, for keep too.", "always filled."
        )
        return built

    def _build_answer_type(self) -> type[DecisionAnswer]:
        """The real agent's answer model, its move saved as the agent's own."""
        real = super()._build_answer_type()
        fields = real.model_fields["move"].annotation.model_fields  # ty: ignore[missing-attribute] # the run's Move model
        move = pydantic.create_model(
            "Move",
            __base__=_OwnMove,
            bikes_needed=(fields["bikes_needed"].annotation, fields["bikes_needed"]),
            by_when=(fields["by_when"].annotation, ...),
        )
        return pydantic.create_model("SubmitDecision", __base__=real, move=(move, ...))
