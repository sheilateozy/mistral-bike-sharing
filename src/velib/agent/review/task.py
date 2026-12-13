"""What a task gives the loop: its prompt, its brief, its final tool and that tool's checks.

The loop, the two look-up tools, the result ids, the citation check and the
number check are the same for every task. A new task is one new object of this
shape; the loop does not change.
"""

from collections.abc import Sequence
from typing import Any, Protocol

import pydantic


class Task[AnswerT: pydantic.BaseModel](Protocol):
    """One job the LLM does in one run, such as reviewing one station's plan.

    `answer_type` checks the arguments of the final tool. The loop then checks the
    text `reason_of` returns: every id cited must exist in the run, and every
    number must be in the prompt, the brief or a result. `problems` adds the
    task's own checks.
    """

    @property
    def name(self) -> str:
        """The task's name, saved with every run: such as "plan_review"."""
        ...

    @property
    def prompt_version(self) -> str:
        """Which wording of the prompt this is, saved with every run."""
        ...

    @property
    def system_prompt(self) -> str:
        """The fixed instructions."""
        ...

    @property
    def brief(self) -> str:
        """What this one run is told before it starts."""
        ...

    @property
    def final_tool(self) -> dict[str, Any]:
        """The definition of the tool that ends the run, as the chat API takes it."""
        ...

    @property
    def answer_type(self) -> type[AnswerT]:
        """The model that checks the final tool's arguments."""
        ...

    def reason_of(self, answer: AnswerT) -> str:
        """The text of `answer` whose citations and numbers the loop checks."""
        ...

    def own_numbers(self, answer: AnswerT) -> Sequence[str]:
        """Numbers `answer` sets itself, which its reason may state without a source."""
        ...

    def problems(self, answer: AnswerT, cited: int) -> list[str]:
        """The task's own checks on `answer`, one sentence per problem.

        `cited` is how many ids of this run the reason cites.
        """
        ...
