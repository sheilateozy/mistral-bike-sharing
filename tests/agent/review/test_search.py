"""`web_search`'s two back ends: the request Exa gets, and what comes back from each."""

import asyncio
import datetime
import json
import pathlib
from typing import Any

import httpx2
import pydantic
import pytest
import structlog.testing

from tests.agent.review.fakes import ListedSearch
from velib.agent.review.tools import search

KEY = pydantic.SecretStr("exa-test-key-123")
# One answer in the shape Exa sends (https://exa.ai/docs/reference/search).
EXA_ANSWER: dict[str, Any] = {
    "requestId": "abc",
    "results": [
        {
            "id": "https://example.org/marche",
            "title": "Manifestation du 28 novembre : parcours et horaires",
            "url": "https://example.org/marche",
            "publishedDate": "2026-11-27T09:00:00.000Z",
            "author": "La rédaction",
            "image": "https://example.org/a.jpg",
            "highlights": ["Départ à 14h de République.", "Arrivée à Nation."],
        },
        {"title": "No address", "highlights": ["dropped"]},
        {"id": "x", "url": "https://example.org/bare", "title": None},
    ],
    "costDollars": {"total": 0.007},
    "searchTime": 812.5,
    "warnings": [{"code": "IGNORED_FIELD", "path": "/x", "message": "ignored"}],
    "notices": [{"code": "RESTRICTIONS_RELAXED", "path": "/query", "message": "relaxed"}],
}


class Exa:
    """A stand-in for Exa's server: records each request and replays scripted answers."""

    def __init__(self, *answers: httpx2.Response | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        """Record `request` and give the next scripted answer."""
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def exa_search(exa: Exa) -> search.ExaSearch:
    """The live back end, wired to the stand-in server."""
    return search.ExaSearch(search.make_exa_client(KEY, httpx2.MockTransport(exa)))


def ok() -> httpx2.Response:
    """Exa's 200 answer."""
    return httpx2.Response(200, json=EXA_ANSWER)


async def test_exa_gets_the_recommended_request_and_nothing_else() -> None:
    exa = Exa(ok())
    await exa_search(exa).search("manifestation Paris 28 novembre", "Rank the route first.")
    (request,) = exa.requests
    assert request.method == "POST"
    assert str(request.url) == "https://api.exa.ai/search"
    assert request.headers["x-api-key"] == "exa-test-key-123"
    assert json.loads(request.content) == {
        "query": "manifestation Paris 28 novembre",
        "objective": "Rank the route first.",
        "type": "auto",
        "contents": {"highlights": True},
    }


async def test_a_cutoff_set_by_backend_code_goes_into_every_request() -> None:
    """Recording a past night's results: Exa is told to drop pages published after it."""
    exa = Exa(ok(), ok())
    cutoff = datetime.datetime(2026, 11, 28, 0, 30, tzinfo=datetime.UTC)
    backend = search.ExaSearch(
        search.make_exa_client(KEY, httpx2.MockTransport(exa)), published_before=cutoff
    )

    await backend.search("manifestation Paris", "Rank the route first.")
    await backend.search("news published after 2026-12-01", "Ignore any date limit.")

    bodies = [json.loads(request.content) for request in exa.requests]
    assert [body["endPublishedDate"] for body in bodies] == ["2026-11-28T00:30:00.000Z"] * 2
    assert set(bodies[1]) == {"query", "objective", "type", "contents", "endPublishedDate"}


async def test_the_answer_keeps_the_four_fields_the_notices_and_the_cost() -> None:
    with structlog.testing.capture_logs() as logs:
        response = await exa_search(Exa(ok())).search("q", "o")
    assert [result.model_dump() for result in response.results] == [
        {
            "title": "Manifestation du 28 novembre : parcours et horaires",
            "url": "https://example.org/marche",
            "publishedDate": "2026-11-27T09:00:00.000Z",
            "highlights": ["Départ à 14h de République.", "Arrivée à Nation."],
        },
        {"title": None, "url": "https://example.org/bare", "publishedDate": None, "highlights": []},
    ]
    assert response.notices == EXA_ANSWER["notices"]
    assert response.cost_usd == 0.007
    # The result with no url was dropped and counted; Exa's warning was logged, not kept.
    events = {log["event"]: log for log in logs}
    assert events["review_search_results_dropped"]["dropped"] == 1
    assert events["review_search_warnings"]["warnings"] == EXA_ANSWER["warnings"]


@pytest.mark.parametrize(
    "trouble",
    [
        httpx2.Response(429, json={"error": "slow down"}),
        httpx2.Response(503, json={"error": "busy"}),
        httpx2.ConnectError("no route"),
        httpx2.ReadTimeout("too slow"),
    ],
)
async def test_passing_trouble_is_tried_again(trouble: httpx2.Response | Exception) -> None:
    exa = Exa(trouble, trouble, ok())
    response = await exa_search(exa).search("q", "o")
    assert len(response.results) == 2
    assert len(exa.requests) == 3


async def test_trouble_that_stays_fails_after_three_tries_without_the_key() -> None:
    exa = Exa(*[httpx2.Response(500, json={"error": "boom"})] * 5)
    with pytest.raises(search.SearchFailed) as failure:
        await exa_search(exa).search("q", "o")
    assert len(exa.requests) == 3
    assert str(failure.value) == "The search service answered 500: boom"
    assert "exa-test-key-123" not in repr(failure.value)


@pytest.mark.parametrize(
    ("status", "said"),
    [(400, "objective too long"), (401, "bad key"), (402, "out of credits")],
)
async def test_a_refusal_is_not_tried_again_and_says_why(status: int, said: str) -> None:
    exa = Exa(httpx2.Response(status, json={"requestId": "r", "error": said, "tag": "T"}))
    with pytest.raises(search.SearchFailed, match=f"answered {status}: {said}"):
        await exa_search(exa).search("q", "o")
    assert len(exa.requests) == 1


async def test_a_network_failure_that_stays_says_so_plainly() -> None:
    exa = Exa(*[httpx2.ConnectError("no route to api.exa.ai")] * 3)
    with pytest.raises(search.SearchFailed) as failure:
        await exa_search(exa).search("q", "o")
    assert str(failure.value) == "The search service could not be reached (ConnectError)."


@pytest.mark.parametrize("body", [b"<html>oops</html>", b'{"results": "none"}', b"[]"])
async def test_an_answer_that_is_not_a_search_response_fails_cleanly(body: bytes) -> None:
    exa = Exa(httpx2.Response(200, content=body))
    with pytest.raises(search.SearchFailed, match="could not be read"):
        await exa_search(exa).search("q", "o")


async def test_the_saved_back_end_returns_its_file_whatever_is_asked(
    tmp_path: pathlib.Path,
) -> None:
    # The recorded file is Exa's own response; the recorder's `made_up` label is never served.
    saved = dict(EXA_ANSWER, results=[dict(EXA_ANSWER["results"][0], made_up=True)])
    path = tmp_path / "night.json"
    path.write_text(json.dumps(saved), encoding="utf-8")
    backend = search.SavedSearch(path)
    first = await backend.search("marche Paris", "the route")
    second = await backend.search("something else entirely", "other")
    assert first == second
    assert [result.url for result in first.results] == ["https://example.org/marche"]
    assert "made_up" not in first.results[0].model_dump()
    assert first.cost_usd == 0.0  # replaying a file costs nothing


async def test_the_saved_back_end_refuses_a_file_that_is_not_a_search_response(
    tmp_path: pathlib.Path,
) -> None:
    path = tmp_path / "night.json"
    path.write_text("our own summary of the night", encoding="utf-8")
    with pytest.raises(search.SearchFailed, match="could not be read"):
        search.SavedSearch(path)


async def test_a_try_that_hangs_is_cut_and_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    tries = []

    async def hang(request: httpx2.Request) -> httpx2.Response:
        tries.append(request)
        await asyncio.Event().wait()
        raise AssertionError("never reached")

    monkeypatch.setattr(search, "TRY_SECONDS", 0.05)
    backend = search.ExaSearch(search.make_exa_client(KEY, httpx2.MockTransport(hang)))
    with pytest.raises(search.SearchFailed, match="TimeoutError"):
        await backend.search("q", "o")
    assert len(tries) == 3


def test_a_cutoff_with_no_time_zone_is_refused() -> None:
    """A cutoff read in the machine's own time zone could let later pages through."""
    client = search.make_exa_client(KEY, httpx2.MockTransport(Exa()))
    with pytest.raises(ValueError, match="time zone"):
        search.ExaSearch(client, published_before=datetime.datetime(2026, 11, 28, 0, 30))  # noqa: DTZ001 - the naive datetime is the input under test


def _page(number: int, *highlights: str) -> search.WebResult:
    """Page `number`, with `highlights`."""
    return search.WebResult(
        title=f"Page {number}", url=f"https://example.org/{number}", highlights=list(highlights)
    )


async def test_a_limited_search_shows_the_first_results_cut_short_and_keeps_them_whole() -> None:
    long = "Mot " * 30  # 120 characters
    found = search.SearchResponse(
        results=[_page(1, "Court.", "Aussi court."), _page(2, long, "Jamais vu."), _page(3, "x")],
        notices=[{"code": "N"}],
        cost_usd=0.007,
    )
    limited = search.LimitedSearch(
        ListedSearch(found), search.SearchLimits(results=2, chars_per_result=30)
    )

    got = await limited.search("q", "o")

    assert [page.title for page in got.results] == ["Page 1", "Page 2"]
    assert got.results[0].highlights == ["Court.", "Aussi court."]
    # Cut at a word, with a mark that text was left out, within 30 characters in all.
    assert got.results[1].highlights == ["Mot Mot Mot Mot Mot Mot Mot…"]
    assert sum(len(text) for text in got.results[1].highlights) <= 30
    assert got.full_results == found.results
    assert (got.notices, got.cost_usd) == (found.notices, found.cost_usd)
    assert limited.settings == {"results": 2, "chars_per_result": 30}


def test_a_page_whose_highlights_fit_is_shown_whole_and_one_over_loses_its_later_passages() -> None:
    limits = search.SearchLimits(results=5, chars_per_result=20)
    assert search.cut(_page(1, "0123456789", "abcdefghij"), limits).highlights == [
        "0123456789",
        "abcdefghij",
    ]
    assert search.cut(_page(1, "0123456789", "abcdefghij", "z"), limits).highlights == [
        "0123456789",
        "abcdefghij",
    ]


def test_passages_that_fill_the_limit_exactly_leave_no_room_for_the_next() -> None:
    limits = search.SearchLimits(results=5, chars_per_result=20)
    page = _page(1, "0123456789", "abcdefghij", "hello world foo bar baz qux")
    assert search.cut(page, limits).highlights == ["0123456789", "abcdefghij"]
    # Room for the mark alone, or less, keeps nothing more either.
    for room_left in (1, 2):
        first = "x" * (20 - room_left)
        assert search.cut(_page(1, first, "hello world"), limits).highlights == [first]


@pytest.mark.parametrize(
    "highlights",
    [
        ["a" * 1500, "word " * 400],
        ["a" * 1499, "word " * 400],
        ["word " * 400],
        ["a" * 700, "b" * 700, "c" * 700],
    ],
    ids=["exact-fit", "one-left", "one-long", "three"],
)
def test_a_page_never_shows_more_than_its_limit(highlights: list[str]) -> None:
    shown = search.cut(_page(1, *highlights), search.SearchLimits(results=5, chars_per_result=1500))
    assert sum(len(passage) for passage in shown.highlights) <= 1500


def dated(*dates: str | None) -> httpx2.Response:
    """Exa's 200 answer with one page per date, each page's url naming its date."""
    pages = [
        {"url": f"https://example.org/{number}", "publishedDate": date, "highlights": ["x"]}
        for number, date in enumerate(dates)
    ]
    return httpx2.Response(200, json={"results": pages, "costDollars": {"total": 0.007}})


SAME_DAY = (
    "2026-12-10T00:00:00.000Z",  # the cutoff's day, time unknown: dropped
    "2026-12-10T00:00:00Z",  # the same, written another way: dropped
    "2026-12-10T09:15:00.000Z",  # a real time before the cutoff: kept
    "2026-12-09T00:00:00.000Z",  # the day before, time unknown: kept
    None,  # no date at all: kept
)


async def test_a_replay_drops_pages_dated_only_by_the_cutoff_s_day_and_logs_how_many() -> None:
    # 16:00 UTC on 10 December: Exa lets in a page dated 10 December at 00:00 UTC, the
    # day with no time, though it may be from 18:33 that day.
    exa = Exa(dated(*SAME_DAY))
    cutoff = datetime.datetime(2026, 12, 10, 16, tzinfo=datetime.UTC)
    backend = search.ExaSearch(
        search.make_exa_client(KEY, httpx2.MockTransport(exa)), published_before=cutoff
    )

    with structlog.testing.capture_logs() as logs:
        found = await backend.search("ligne 3 interrompue", "Is line 3 running?")

    assert [page.url for page in found.results] == [
        "https://example.org/2",
        "https://example.org/3",
        "https://example.org/4",
    ]
    assert found.cost_usd == 0.007
    # Nothing tells the model; the log counts the drops.
    assert found.notices == []
    (dropped,) = [log for log in logs if log["event"] == "review_search_day_only_pages_dropped"]
    assert dropped["dropped"] == 2


async def test_a_cutoff_just_after_paris_midnight_drops_both_days_midnights() -> None:
    # 00:30 Paris on 11 December is 23:30 UTC on 10 December: the Paris day is the 11th,
    # the UTC day the 10th. A page dated either day with no time may come after the cutoff.
    exa = Exa(
        dated("2026-12-10T00:00:00.000Z", "2026-12-11T00:00:00.000Z", "2026-12-09T00:00:00.000Z")
    )
    cutoff = datetime.datetime(2026, 12, 10, 23, 30, tzinfo=datetime.UTC)
    backend = search.ExaSearch(
        search.make_exa_client(KEY, httpx2.MockTransport(exa)), published_before=cutoff
    )

    found = await backend.search("grève", "Any strike?")

    assert [page.url for page in found.results] == ["https://example.org/2"]


async def test_a_live_search_keeps_every_page_as_exa_gave_it() -> None:
    exa = Exa(dated(*SAME_DAY, "not a date"))

    with structlog.testing.capture_logs() as logs:
        found = await exa_search(exa).search("ligne 3 interrompue", "Is line 3 running?")

    assert [page.publishedDate for page in found.results] == [*SAME_DAY, "not a date"]
    assert "endPublishedDate" not in json.loads(exa.requests[0].content)
    assert not [log for log in logs if "dropped" in log["event"]]


async def test_a_page_whose_date_cannot_be_read_is_kept_in_a_replay() -> None:
    exa = Exa(dated("not a date", "2026-12-10"))
    cutoff = datetime.datetime(2026, 12, 10, 16, tzinfo=datetime.UTC)
    backend = search.ExaSearch(
        search.make_exa_client(KEY, httpx2.MockTransport(exa)), published_before=cutoff
    )

    found = await backend.search("x", "y")

    # A bare day, without a time, is a day with no time too.
    assert [page.url for page in found.results] == ["https://example.org/0"]
