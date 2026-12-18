"""`web_search`: one interface, two back ends.

Live, a search goes to Exa. In an eval, every search returns one night's saved
results, whatever the query. Both back ends hand back Exa's own response, read by
the same code, so the agent sees the same fields either way.
"""

import asyncio
import datetime
import pathlib
import zoneinfo
from typing import Any, Final, Protocol

import httpx2
import pydantic
import stamina
import structlog

from velib.agent.station_agent.tools import page_dates

logger = structlog.get_logger()

# Exa's search endpoint (https://exa.ai/docs/reference/search, read 14 Dec 2026).
EXA_SEARCH_URL: Final = "https://api.exa.ai/search"
# Early enough to leave out no page for its age.
_EARLIEST: Final = "2000-01-01T00:00:00.000Z"
_PARIS: Final = zoneinfo.ZoneInfo("Europe/Paris")
# One try at a search may take this long. Exa's `auto` search usually answers in a few seconds.
TRY_SECONDS: Final = 30.0
# Statuses a retry can outlast: "slow down", and any server-side error.
SLOW_DOWN: Final = 429
FIRST_SERVER_ERROR: Final = 500


class SearchFailed(Exception):
    """A search that gave no results; `str()` is the text to show the agent, safe to log."""


class WebResult(pydantic.BaseModel):
    """One page of a search, with the fields the agent is shown, under Exa's own names."""

    model_config = pydantic.ConfigDict(frozen=True)

    title: str | None = None
    url: str
    publishedDate: str | None = None  # Exa's field name, passed to the agent as it is
    highlights: list[str] = pydantic.Field(default_factory=list)


class SearchResponse(pydantic.BaseModel):
    """What one search gave: its pages, Exa's notices for the model, and what it cost."""

    model_config = pydantic.ConfigDict(frozen=True)

    results: list[WebResult]
    notices: list[dict[str, Any]] = pydantic.Field(default_factory=list)
    cost_usd: float = 0.0
    # Every page as the search service gave it, when `results` is a cut copy
    # (see `LimitedSearch`): saved in the trace, never shown to the model.
    full_results: list[WebResult] | None = None


class SearchBackend(Protocol):
    """Anything that can answer a web search."""

    async def search(self, query: str, objective: str) -> SearchResponse:
        """The pages for `query`; raises `SearchFailed` if there are none to give."""
        ...


class _ExaCost(pydantic.BaseModel):
    """Exa's `costDollars`: what the request cost, in dollars."""

    total: float = 0.0


class _ExaAnswer(pydantic.BaseModel):
    """The parts of Exa's search response we read; each result is checked on its own later."""

    results: list[dict[str, Any]]
    notices: list[dict[str, Any]] = pydantic.Field(default_factory=list)
    warnings: list[dict[str, Any]] = pydantic.Field(default_factory=list)
    costDollars: _ExaCost = pydantic.Field(default_factory=_ExaCost)


def read_exa_response(body: bytes) -> SearchResponse:
    """Exa's search response as the fields we use.

    A result with no `url` is dropped, and one warning counts the drops: one bad
    result must not lose the rest. Exa's `warnings` are logged and not kept,
    because they are for the developer. Its `notices` are kept for the model.
    Raises `SearchFailed` if `body` is not a search response at all.
    """
    try:
        answer = _ExaAnswer.model_validate_json(body)
    except pydantic.ValidationError as error:
        raise SearchFailed("The search service's answer could not be read.") from error
    results, dropped = [], 0
    for item in answer.results:
        try:
            results.append(WebResult.model_validate(item))
        except pydantic.ValidationError:
            dropped += 1
    if dropped:
        logger.warning("review_search_results_dropped", dropped=dropped)
    if answer.warnings:
        logger.warning("review_search_warnings", warnings=answer.warnings)
    return SearchResponse(
        results=results, notices=answer.notices, cost_usd=answer.costDollars.total
    )


def make_exa_client(
    api_key: pydantic.SecretStr, transport: httpx2.AsyncBaseTransport | None = None
) -> httpx2.AsyncClient:
    """The HTTP client for Exa, carrying the key; tests pass a fake transport."""
    return httpx2.AsyncClient(
        headers={"x-api-key": api_key.get_secret_value()},
        timeout=httpx2.Timeout(TRY_SECONDS),
        transport=transport,
    )


def _worth_retrying(error: BaseException) -> bool:
    """Whether asking Exa again in a few seconds could help."""
    if isinstance(error, httpx2.HTTPStatusError):
        status = error.response.status_code
        return status == SLOW_DOWN or status >= FIRST_SERVER_ERROR
    return isinstance(error, httpx2.HTTPError | TimeoutError)


# Worst case: 3 tries x 30 s + pauses of at most 2.5 s and 4.5 s = 97 s. `timeout`
# is a second guard on the same budget: no new try starts after 100 s.
@stamina.retry(
    on=_worth_retrying,
    attempts=3,
    timeout=100.0,
    wait_initial=2.0,
    wait_max=4.5,
    wait_jitter=0.5,
)
async def _post(client: httpx2.AsyncClient, request: dict[str, Any]) -> bytes:
    """Exa's answer to one search request, as sent; raises on an error status."""
    async with asyncio.timeout(TRY_SECONDS):
        response = await client.post(EXA_SEARCH_URL, json=request)
        response.raise_for_status()
        return response.content


def _exa_error(response: httpx2.Response) -> str:
    """The `error` text of Exa's error body, or a stand-in if the body has none."""
    try:
        said = response.json().get("error")
    except ValueError, AttributeError:
        said = None
    return str(said)[:300] if said else "no reason given"


def _came_out_before(published: str | None, cutoff: datetime.datetime) -> bool:
    """Whether the date Exa gave a page shows it came out before the cutoff.

    It can't when there is no date, or one that can't be read. Nor when the page is dated
    only by the cutoff's own day: Exa writes a date it knows only to the day as midnight UTC,
    so the page may have come out later that day.
    """
    if published is None:
        return False
    try:
        moment = datetime.datetime.fromisoformat(published)
    except ValueError:
        return False
    if moment.tzinfo is None:  # Exa gives UTC; a bare day such as "2026-12-10" has no zone
        moment = moment.replace(tzinfo=datetime.UTC)
    moment = moment.astimezone(datetime.UTC)
    day_only = moment.time() == datetime.time()
    if day_only and moment.date() == cutoff.astimezone(datetime.UTC).date():
        return False
    return moment <= cutoff


def _keep_pages_from_before(found: SearchResponse, cutoff: datetime.datetime) -> SearchResponse:
    """`found` with only the pages shown to be from before the cutoff. The drops are logged."""
    kept = [page for page in found.results if _came_out_before(page.publishedDate, cutoff)]
    if len(kept) < len(found.results):
        logger.info(
            "review_search_pages_not_before_cutoff_dropped", dropped=len(found.results) - len(kept)
        )
    return found.model_copy(update={"results": kept})


def _written_after(page: WebResult, today: datetime.date) -> bool:
    """Whether the page's title or a passage says it was written or updated after `today`."""
    texts = (page.title or "", *page.highlights)
    return any(day > today for text in texts for day in page_dates.written_days(text))


def _drop_later_pages(found: SearchResponse, cutoff: datetime.datetime) -> SearchResponse:
    """`found` without the pages whose own text says they were written after the cutoff's day.

    Exa's date is when a page first came out, but it gives the page as it stands today: a
    strike page from November, read for last week, shows this week's strikes. The page's title and passages are
    searched for the day it was last updated. A page updated on the cutoff's own Paris day
    is kept, because it may be from before. The drops are logged, never shown.
    """
    today = cutoff.astimezone(_PARIS).date()
    kept = [page for page in found.results if not _written_after(page, today)]
    if len(kept) < len(found.results):
        logger.info("review_search_later_pages_dropped", dropped=len(found.results) - len(kept))
    return found.model_copy(update={"results": kept})


class ExaSearch:
    """The live back end: each search is one request to Exa."""

    def __init__(
        self, client: httpx2.AsyncClient, published_before: datetime.datetime | None = None
    ) -> None:
        """`client` comes from `make_exa_client`; the caller closes it.

        `published_before` is a cutoff for recording a past night's results: Exa then
        gives only pages it has a date for, from before the cutoff, and this drops those
        dated only by the cutoff's own day or whose text says they were written later.
        Only backend code can set it. A live run sets none.
        """
        if published_before is not None and published_before.tzinfo is None:
            raise ValueError("published_before needs a time zone, or the cutoff could move")
        self._client = client
        self._published_before = published_before

    async def search(self, query: str, objective: str) -> SearchResponse:
        """Ask Exa, with the request Exa recommends and nothing else.

        Tries up to three times on a network error, a timeout, "slow down" (429) or
        a server error. Raises `SearchFailed` when the search fails for good.
        """
        # Exa's recommended request: the query, the goal, and token-efficient
        # highlights. Every other field changes a server default and stays out.
        request: dict[str, Any] = {
            "query": query,
            "objective": objective,
            "type": "auto",
            "contents": {"highlights": True},
        }
        if self._published_before is not None:
            cutoff = self._published_before.astimezone(datetime.UTC)
            # An end date alone lets through every page Exa has no date for, about 8 in 10
            # (seen on the API, 17 Dec 2026; its docs don't say). A start date too leaves them out.
            request["startPublishedDate"] = _EARLIEST
            request["endPublishedDate"] = cutoff.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        try:
            body = await _post(self._client, request)
        except httpx2.HTTPStatusError as error:
            raise SearchFailed(
                f"The search service answered {error.response.status_code}: "
                f"{_exa_error(error.response)}"
            ) from error
        except (httpx2.HTTPError, TimeoutError) as error:
            raise SearchFailed(
                f"The search service could not be reached ({type(error).__name__})."
            ) from error
        found = read_exa_response(body)
        if self._published_before is None:
            return found
        return _drop_later_pages(
            _keep_pages_from_before(found, self._published_before), self._published_before
        )


class SavedSearch:
    """The eval back end: one saved Exa response, returned for every search."""

    def __init__(self, path: pathlib.Path) -> None:
        """Read the file at `path` once; raises `SearchFailed` if it isn't a search response."""
        recorded = read_exa_response(path.read_bytes())
        # The recorded cost was paid once, when the file was made. A replay is free.
        self._response = recorded.model_copy(update={"cost_usd": 0.0})

    async def search(self, query: str, objective: str) -> SearchResponse:
        """The saved pages, at no cost, whatever is asked."""
        return self._response


# What marks text left out of a passage.
_CUT_MARK: Final = "…"
# The shortest piece of a later passage worth showing; a first passage is always cut to fit.
_SHORTEST_PIECE: Final = 20


class SearchLimits(pydantic.BaseModel):
    """How much of a search the model is shown: the first `results` pages, each cut short."""

    model_config = pydantic.ConfigDict(frozen=True, extra="forbid")

    results: int = pydantic.Field(ge=1)
    chars_per_result: int = pydantic.Field(ge=1)


def cut(page: WebResult, limits: SearchLimits) -> WebResult:
    """`page` with its passages cut to `limits.chars_per_result` characters in all.

    Passages are kept in Exa's order. The first one that doesn't fit is cut at a
    word and marked with "…", unless an earlier passage was kept and less than
    `_SHORTEST_PIECE` characters are left; the ones after it are left out. The
    passages shown never add up to more than the limit.
    """
    room = limits.chars_per_result
    kept: list[str] = []
    for passage in page.highlights:
        if len(passage) <= room:
            kept.append(passage)
            room -= len(passage)
            continue
        if room <= len(_CUT_MARK) or (kept and room < _SHORTEST_PIECE):
            break
        piece = passage[: room - len(_CUT_MARK)]
        if " " in piece:
            piece = piece.rsplit(" ", 1)[0]
        piece = piece.rstrip()
        if piece:
            kept.append(piece + _CUT_MARK)
        break
    return page.model_copy(update={"highlights": kept})


class LimitedSearch:
    """Another back end's search, with only the first pages shown, each cut short.

    The model reads `results`; the trace keeps every page whole, in `full_results`.
    """

    def __init__(self, backend: SearchBackend, limits: SearchLimits) -> None:
        self._backend = backend
        self._limits = limits

    @property
    def settings(self) -> dict[str, int]:
        """The limits, saved with each run's settings."""
        return self._limits.model_dump()

    async def search(self, query: str, objective: str) -> SearchResponse:
        """The other back end's answer, its first pages cut short; raises as it does."""
        found = await self._backend.search(query, objective)
        shown = [cut(page, self._limits) for page in found.results[: self._limits.results]]
        return found.model_copy(update={"results": shown, "full_results": found.results})
