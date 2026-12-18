"""What a task gives the loop: its prompt, its brief, its final tool and that tool's checks.

The loop, the citation labels and the citation check are the same for every task.
Each task gives its own two look-up tools, so that `query_data` describes only the
tables that task may use. A new task is one new object of this shape; the loop
does not change.
"""

from collections.abc import Sequence
from typing import Any, Protocol

import pydantic


class Task[AnswerT: pydantic.BaseModel](Protocol):
    """One job the agent does in one run, such as deciding one station's move this hour.

    Everything here may be built for the one run: the final tool's schema and the
    answer model can hold choices that only this run has. `answer_type` checks the
    arguments of the final tool. The loop then checks every text `reasons_of`
    returns: each citation label must exist in the run. `problems` adds the
    task's own checks.
    """

    @property
    def name(self) -> str:
        """The task's name, saved with every run: such as "station"."""
        ...

    @property
    def prompt_version(self) -> str:
        """Which wording of the prompt this is, saved with every run."""
        ...

    @property
    def system_prompt(self) -> str:
        """The instructions."""
        ...

    @property
    def brief(self) -> str:
        """What this one run is told before it starts."""
        ...

    @property
    def lookup_tools(self) -> tuple[dict[str, Any], ...]:
        """`query_data` and `web_search`, as the chat API takes them, for this task."""
        ...

    @property
    def final_tool(self) -> dict[str, Any]:
        """The definition of the tool that ends the run, as the chat API takes it."""
        ...

    @property
    def answer_type(self) -> type[AnswerT]:
        """The model that checks the final tool's arguments."""
        ...

    def reasons_of(self, answer: AnswerT) -> Sequence[str]:
        """Every text of `answer` whose citation labels the loop checks."""
        ...

    def problems(self, answer: AnswerT) -> list[str]:
        """The task's own checks on `answer`, one sentence per problem."""
        ...
