"""The agent that starts from a proposed move: how the hourly job ran it until 17 December 2026.

The agent now chooses each move itself. `ProposalTask` is the same run with one thing
added: the move `calculation.py` works out, which the agent keeps or changes. It has the
same model, tools, forecast and facts. `__main__.py` compares the two on the same station
days, by the riders each one saved.

The texts are the real agent's own, with each passage about choosing the move replaced,
so every other word stays the same. A passage that is no longer found raises: the two
versions can't drift apart unseen. The old agent was also shown its own answers of the
last 6 hours and a note it had left itself; no run is now, with a proposal or without.
"""

import copy
from typing import Any, Final, Literal

import pydantic

from velib.agent.station_agent.answer import DecisionAnswer, MoveAnswer
from velib.agent.station_agent.facts import Direction, StationFacts
from velib.agent.station_agent.prompts import context_message, system_message
from velib.agent.station_agent.station_task import StationTask
from velib.evals.experiments.proposal.calculation import Proposal, propose

VERSION: Final = f"{system_message.PROMPT_VERSION}-with-proposal"

# Each passage of the instructions on choosing a move, and what it becomes with a proposal.
_INSTRUCTIONS: Final = (
    (
        (
            ' Your brief, under the heading "Context", gives that forecast and the facts about '
            "this station."
        ),
        (
            " From that forecast, a deterministic calculation gives a proposed move: the "
            "direction (add or remove bikes), how many bikes, and by when. It tries every "
            "number of bikes and keeps the one that should turn away the fewest riders. Your "
            'brief, under the heading "Context", gives the proposed move and the facts about '
            "this station."
        ),
    ),
    (
        (
            "1. **The bike move.** Choose the direction (add or remove bikes), how many bikes, "
            "and by when; or choose no move."
        ),
        "1. **The bike move.** Keep the proposed move, or change it.",
    ),
    (
        (
            "**Choosing the move.** Choose the move that should turn away the fewest riders "
            "over the next 3 hours. 0 bikes means no move. Work out the number "
            "from the bikes there now and the riders forecast. In your reason,"
        ),
        (
            "**The default.** Keep the proposed move. It comes from the forecast, and the "
            "forecast is right in an ordinary hour. In your reason,"
        ),
    ),
    (
        (
            "**When the forecast isn't enough.** When you've found something different about "
            "this hour or this day that the forecast can't know,"
        ),
        (
            "**When to change the number.** When you've found something different about this "
            "hour or this day that the forecast can't know,"
        ),
    ),
    (
        "Before you use it in your move, say which way the fact pushes riders:",
        "Before you change a move, say which way the fact pushes riders:",
    ),
    (
        (
            "Let it change your number only when what you found is big next to the station's "
            "usual riders. If you can't say roughly how many riders it adds or removes here, "
            "go by the forecast and leave it out of the reason."
        ),
        (
            "Change the number only when what you found is big next to the station's usual "
            "riders. If you can't say roughly how many riders it adds or removes here, keep "
            "the proposed move and leave it out of the reason."
        ),
    ),
    (
        (
            "Something that already happened, such as a surge in the last hour, is not enough: "
            "the forecast has seen that hour.\n\n"
        ),
        (
            "**When to change the direction.** Rarely. Only when you've found something that "
            "will push the station the other way within the 3 hours, and it is still going on. "
            "Something that already happened, such as a surge in the last hour, is not enough: "
            "the forecast has seen that hour. If what you found only cancels the trouble, set "
            "the number to 0.\n\n"
            "**When to change the deadline.** Only when you've found a fact with a time "
            "attached, such as doors opening at 19:00 or a march reaching the street at 15:00."
            "\n\n"
        ),
    ),
    (
        "Take it as a cue to look harder before you choose.",
        (
            "That alone doesn't justify a different number. Take it as a cue to look harder "
            "before you keep the proposed move."
        ),
    ),
    (
        "Don't mention the forecast model,",
        (
            "Don't say whether you kept or changed the proposed move, and don't mention the "
            "calculation, the forecast model,"
        ),
    ),
    (
        (
            "    - `bikes_needed` has a number. If that number is above 0, give `direction` "
            "and `by_when` too. 0 means no bikes move.\n"
        ),
        (
            "    - If you keep the proposed move, `direction`, `bikes_needed` and `by_when` "
            "are null. The proposed move is filled in for you.\n"
            "    - If you change it, `bikes_needed` has a number. If that number is above 0, "
            "give `direction` and `by_when` too. 0 means no bikes move.\n"
        ),
    ),
)
_AVERAGES: Final = "the average over all 21 levels"
_NEXT_HOURS: Final = "## The next 3 hours\n\n"
# What the final tool says of the three fields that "keep" leaves empty.
_KEEP_WORDS: Final = (
    " With keep, leave direction, bikes_needed and by_when null; the proposed move is filled in "
    "for you."
)
_MOVE_FIELDS: Final = ("direction", "bikes_needed", "by_when")


def _replace_once(text: str, old: str, new: str) -> str:
    """`text` with its one `old` made `new`; raises if `old` isn't there exactly once."""
    if text.count(old) != 1:
        raise ValueError(f"the agent's text changed: {old[:60]!r} is there {text.count(old)} times")
    return text.replace(old, new)


def instructions(anomaly_fired: bool) -> str:
    """The real agent's instructions for one run, with a proposed move to keep or change."""
    text = system_message.instructions(anomaly_fired)
    for old, new in _INSTRUCTIONS:
        text = _replace_once(text, old, new)
    return text


_DIRECTION_WORDS: Final[dict[Direction, str]] = {"add_bikes": "add", "remove_bikes": "remove"}


def move_words(direction: Direction | None, bikes_needed: int, by_when: str | None) -> str:
    """A move in words: "remove 6 bikes by 15:00", "add 2 bikes now" or "no move"."""
    if bikes_needed == 0 or direction is None:
        return "no move"
    when = "now" if by_when == "now" else f"by {by_when}"
    bikes = "bike" if bikes_needed == 1 else "bikes"
    return f"{_DIRECTION_WORDS[direction]} {bikes_needed} {bikes} {when}"


def render_brief(facts: StationFacts, proposal: Proposal) -> str:
    """The real agent's "Context" for one run, with the proposed move before the forecast."""
    words = move_words(proposal.direction, proposal.bikes_needed, proposal.by_when)
    section = f"## The proposed move\n\n{words[0].upper()}{words[1:]}.\n\n"
    text = _replace_once(context_message.render_brief(facts), _NEXT_HOURS, section + _NEXT_HOURS)
    if facts.on_need_list:
        text = _replace_once(text, _AVERAGES, f"{_AVERAGES}, which the proposed move was sized on")
    return text


class _MoveWithDecision(MoveAnswer):
    """The move that stands, and whether it is the proposed one."""

    decision: Literal["keep", "change"]


class ProposalTask(StationTask):
    """One station's run where the agent is given a move, and keeps or changes it."""

    def __init__(self, facts: StationFacts) -> None:
        self.proposal = propose(facts)
        super().__init__(facts)
        self._system_prompt = instructions(facts.anomaly_fired)
        self._brief = render_brief(facts, self.proposal)

    @property
    def prompt_version(self) -> str:
        """The real agent's wording, marked as having a proposal."""
        return VERSION

    def _build_final_tool(self) -> dict[str, Any]:
        """`submit_decision` with `decision`, keep or change, before the move's own fields."""
        built = copy.deepcopy(super()._build_final_tool())
        function = built["function"]
        function["description"] += _KEEP_WORDS
        move = function["parameters"]["properties"]["move"]
        for field in _MOVE_FIELDS:
            move["properties"][field]["description"] += _KEEP_WORDS
        move["properties"]["bikes_needed"]["type"] = ["integer", "null"]
        move["properties"] = {
            "decision": {
                "type": "string",
                "enum": ["keep", "change"],
                "description": "keep the proposed move, or change it.",
            },
            **move["properties"],
        }
        move["required"] = list(move["properties"])
        move["description"] = "The bikes to move at this station: the proposed move, or yours."
        return built

    def _build_answer_type(self) -> type[DecisionAnswer]:
        """The real agent's answer model, where "keep" is filled in with the proposed move.

        So a kept move is checked, saved and scored like a chosen one. A keep that comes
        with other numbers is refused, since it doesn't say which of the two is meant.
        """
        proposed = {field: getattr(self.proposal, field) for field in _MOVE_FIELDS}
        real = super()._build_answer_type()
        fields = real.model_fields["move"].annotation.model_fields  # ty: ignore[missing-attribute] # the run's Move model

        def fill_in(sent: Any) -> Any:
            """The move as sent, or the proposed one for a keep."""
            if not isinstance(sent, dict) or sent.get("decision") != "keep":
                return sent
            if any(sent.get(field) not in (None, proposed[field]) for field in _MOVE_FIELDS):
                raise ValueError(
                    "With keep, direction, bikes_needed and by_when must be null: the proposed "
                    "move is filled in for you. To give your own move, send change."
                )
            return sent | proposed

        validator: Any = pydantic.model_validator(mode="before")(fill_in)
        move = pydantic.create_model(
            "Move",
            __base__=_MoveWithDecision,
            __validators__={"fill_in": validator},
            bikes_needed=(fields["bikes_needed"].annotation, fields["bikes_needed"]),
            by_when=(fields["by_when"].annotation, ...),
        )
        return pydantic.create_model("SubmitDecision", __base__=real, move=(move, ...))
