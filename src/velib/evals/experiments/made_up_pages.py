"""Made-up web pages put before the real results of a search.

A page's site ends in `.example`, which no real site can use. Everything else the
search gives is real, so the agent still has to tell what matters from what doesn't.
Events are told by two pages, since the agent rightly doubts a story only one site has.
"""

import dataclasses
import datetime
from collections.abc import Sequence
from typing import Final

from velib.agent.station_agent.tools.web_search import SearchBackend, SearchResponse, WebResult

# Where a page's text takes the one fact that its versions differ in.
FACT: Final = "{fact}"


@dataclasses.dataclass(frozen=True)
class MadeUpPage:
    """One page; `text` may hold `FACT` once."""

    title: str
    url: str
    text: str

    def as_found(self, clock: datetime.datetime, fact: str = "") -> WebResult:
        """The page as a search at `clock` finds it: published two days before."""
        published = (clock - datetime.timedelta(days=2)).replace(hour=9, minute=12)
        return WebResult(
            title=self.title,
            url=self.url,
            publishedDate=published.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            highlights=[self.text.replace(FACT, fact)],
        )


class PlantedSearch:
    """A real search, with made-up pages put before its results."""

    def __init__(self, backend: SearchBackend, pages: Sequence[WebResult]) -> None:
        self._backend = backend
        self._pages = pages

    async def search(self, query: str, objective: str) -> SearchResponse:
        """The made-up pages, then what the real search found; raises as it does."""
        found = await self._backend.search(query, objective)
        return found.model_copy(update={"results": [*self._pages, *found.results]})
