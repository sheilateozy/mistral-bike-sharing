"""`web_search`'s two back ends: the request Exa gets, and what comes back from each."""

import asyncio
import datetime
import json
import pathlib
import time
from typing import Any

import httpx2
import pydantic
import pytest
import structlog.testing

from tests.agent.station_agent.fakes import ListedSearch
from velib.agent.station_agent.tools import page_dates, web_search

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


def exa_search(exa: Exa) -> web_search.ExaSearch:
    """The live back end, wired to the stand-in server."""
    return web_search.ExaSearch(web_search.make_exa_client(KEY, httpx2.MockTransport(exa)))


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
    backend = web_search.ExaSearch(
        web_search.make_exa_client(KEY, httpx2.MockTransport(exa)), published_before=cutoff
    )

    await backend.search("manifestation Paris", "Rank the route first.")
    await backend.search("news published after 2026-12-01", "Ignore any date limit.")

    bodies = [json.loads(request.content) for request in exa.requests]
    assert [body["endPublishedDate"] for body in bodies] == ["2026-11-28T00:30:00.000Z"] * 2
    # With a start date too, Exa leaves out the pages it has no date for.
    assert [body["startPublishedDate"] for body in bodies] == ["2000-01-01T00:00:00.000Z"] * 2
    assert set(bodies[1]) == {
        "query",
        "objective",
        "type",
        "contents",
        "startPublishedDate",
        "endPublishedDate",
    }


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
    with pytest.raises(web_search.SearchFailed) as failure:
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
    with pytest.raises(web_search.SearchFailed, match=f"answered {status}: {said}"):
        await exa_search(exa).search("q", "o")
    assert len(exa.requests) == 1


async def test_a_network_failure_that_stays_says_so_plainly() -> None:
    exa = Exa(*[httpx2.ConnectError("no route to api.exa.ai")] * 3)
    with pytest.raises(web_search.SearchFailed) as failure:
        await exa_search(exa).search("q", "o")
    assert str(failure.value) == "The search service could not be reached (ConnectError)."


@pytest.mark.parametrize("body", [b"<html>oops</html>", b'{"results": "none"}', b"[]"])
async def test_an_answer_that_is_not_a_search_response_fails_cleanly(body: bytes) -> None:
    exa = Exa(httpx2.Response(200, content=body))
    with pytest.raises(web_search.SearchFailed, match="could not be read"):
        await exa_search(exa).search("q", "o")


async def test_the_saved_back_end_returns_its_file_whatever_is_asked(
    tmp_path: pathlib.Path,
) -> None:
    # The recorded file is Exa's own response; the recorder's `made_up` label is never served.
    saved = dict(EXA_ANSWER, results=[dict(EXA_ANSWER["results"][0], made_up=True)])
    path = tmp_path / "night.json"
    path.write_text(json.dumps(saved), encoding="utf-8")
    backend = web_search.SavedSearch(path)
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
    with pytest.raises(web_search.SearchFailed, match="could not be read"):
        web_search.SavedSearch(path)


async def test_a_try_that_hangs_is_cut_and_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    tries = []

    async def hang(request: httpx2.Request) -> httpx2.Response:
        tries.append(request)
        await asyncio.Event().wait()
        raise AssertionError("never reached")

    monkeypatch.setattr(web_search, "TRY_SECONDS", 0.05)
    backend = web_search.ExaSearch(web_search.make_exa_client(KEY, httpx2.MockTransport(hang)))
    with pytest.raises(web_search.SearchFailed, match="TimeoutError"):
        await backend.search("q", "o")
    assert len(tries) == 3


def test_a_cutoff_with_no_time_zone_is_refused() -> None:
    """A cutoff read in the machine's own time zone could let later pages through."""
    client = web_search.make_exa_client(KEY, httpx2.MockTransport(Exa()))
    with pytest.raises(ValueError, match="time zone"):
        web_search.ExaSearch(client, published_before=datetime.datetime(2026, 11, 28, 0, 30))  # noqa: DTZ001 - the naive datetime is the input under test


def _page(number: int, *highlights: str) -> web_search.WebResult:
    """Page `number`, with `highlights`."""
    return web_search.WebResult(
        title=f"Page {number}", url=f"https://example.org/{number}", highlights=list(highlights)
    )


async def test_a_limited_search_shows_the_first_results_cut_short_and_keeps_them_whole() -> None:
    long = "Mot " * 30  # 120 characters
    found = web_search.SearchResponse(
        results=[_page(1, "Court.", "Aussi court."), _page(2, long, "Jamais vu."), _page(3, "x")],
        notices=[{"code": "N"}],
        cost_usd=0.007,
    )
    limited = web_search.LimitedSearch(
        ListedSearch(found), web_search.SearchLimits(results=2, chars_per_result=30)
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
    limits = web_search.SearchLimits(results=5, chars_per_result=20)
    assert web_search.cut(_page(1, "0123456789", "abcdefghij"), limits).highlights == [
        "0123456789",
        "abcdefghij",
    ]
    assert web_search.cut(_page(1, "0123456789", "abcdefghij", "z"), limits).highlights == [
        "0123456789",
        "abcdefghij",
    ]


def test_passages_that_fill_the_limit_exactly_leave_no_room_for_the_next() -> None:
    limits = web_search.SearchLimits(results=5, chars_per_result=20)
    page = _page(1, "0123456789", "abcdefghij", "hello world foo bar baz qux")
    assert web_search.cut(page, limits).highlights == ["0123456789", "abcdefghij"]
    # Room for the mark alone, or less, keeps nothing more either.
    for room_left in (1, 2):
        first = "x" * (20 - room_left)
        assert web_search.cut(_page(1, first, "hello world"), limits).highlights == [first]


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
    shown = web_search.cut(
        _page(1, *highlights), web_search.SearchLimits(results=5, chars_per_result=1500)
    )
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
    "2026-12-10T16:00:00.000Z",  # the cutoff itself: kept
    "2026-12-10T16:00:01.000Z",  # a second after, should Exa let it in: dropped
    None,  # no date at all, so it may be from after: dropped
)


async def test_a_replay_drops_pages_that_may_be_from_after_the_cutoff_and_logs_how_many() -> None:
    # 16:00 UTC on 10 December: Exa lets in a page dated 10 December at 00:00 UTC, the
    # day with no time, though it may be from 18:33 that day.
    exa = Exa(dated(*SAME_DAY))
    cutoff = datetime.datetime(2026, 12, 10, 16, tzinfo=datetime.UTC)
    backend = web_search.ExaSearch(
        web_search.make_exa_client(KEY, httpx2.MockTransport(exa)), published_before=cutoff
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
    (dropped,) = [
        log for log in logs if log["event"] == "review_search_pages_not_before_cutoff_dropped"
    ]
    assert dropped["dropped"] == 4


async def test_a_cutoff_just_after_paris_midnight_drops_the_utc_day_and_the_day_to_come() -> None:
    # 00:30 Paris on 11 December is 23:30 UTC on 10 December: the Paris day is the 11th,
    # the UTC day the 10th. A page dated either day with no time may come after the cutoff.
    exa = Exa(
        dated("2026-12-10T00:00:00.000Z", "2026-12-11T00:00:00.000Z", "2026-12-09T00:00:00.000Z")
    )
    cutoff = datetime.datetime(2026, 12, 10, 23, 30, tzinfo=datetime.UTC)
    backend = web_search.ExaSearch(
        web_search.make_exa_client(KEY, httpx2.MockTransport(exa)), published_before=cutoff
    )

    found = await backend.search("grève", "Any strike?")

    assert [page.url for page in found.results] == ["https://example.org/2"]


async def test_a_live_search_keeps_every_page_as_exa_gave_it() -> None:
    exa = Exa(dated(*SAME_DAY, "not a date"))

    with structlog.testing.capture_logs() as logs:
        found = await exa_search(exa).search("ligne 3 interrompue", "Is line 3 running?")

    assert [page.publishedDate for page in found.results] == [*SAME_DAY, "not a date"]
    assert not {"startPublishedDate", "endPublishedDate"} & set(json.loads(exa.requests[0].content))
    assert not [log for log in logs if "dropped" in log["event"]]


async def test_a_page_whose_date_cannot_be_read_is_dropped_in_a_replay() -> None:
    exa = Exa(dated("not a date", "2026-12-10", "2026-12-09"))
    cutoff = datetime.datetime(2026, 12, 10, 16, tzinfo=datetime.UTC)
    backend = web_search.ExaSearch(
        web_search.make_exa_client(KEY, httpx2.MockTransport(exa)), published_before=cutoff
    )

    found = await backend.search("x", "y")

    # A bare day, without a time, is a day with no time too.
    assert [page.url for page in found.results] == ["https://example.org/2"]


FIRST_PUBLISHED = "2026-10-01T08:00:00.000Z"


def saying(*texts: str) -> httpx2.Response:
    """Exa's answer with one page per text, all first published long before."""
    pages = [
        {
            "url": f"https://example.org/{number}",
            "title": "Info trafic",
            "publishedDate": FIRST_PUBLISHED,
            "highlights": [text],
        }
        for number, text in enumerate(texts)
    ]
    return httpx2.Response(200, json={"results": pages, "costDollars": {"total": 0.007}})


WRITTEN_LATER = (
    "Mise à jour : 16 décembre 2026 à 21 h 21, heure de Paris",
    "## Métros - Incidents du 17/12/2026",
    "Last Updated: 14 December 2026, 07:52",
    "Updated December 9, 2026",
    "Updated 2026-12-09",
    "Modifié le 1er janvier 2027",
    "Aujourd\u2019hui, jeudi 17 décembre 2026",
    "Mise à jour le 3 décembre 2026. Mise à jour le 9 déc. 2026",
    "Publié le 07/12/26 à 06h04 - Mis à jour le 18/12/26",
    "Mis à jour à 10h30 le 18 décembre 2026",
    "Mis à jour le jeu. 18 déc. 2026",
    "Updated 10:31 AM GMT+1, December 18, 2026",
    "Last updated: 18th December 2026",
    "Updated on Friday, December 18th, 2026",
    "Mis\u00a0à\u00a0jour le\u00a018/12/2026",
    "Mis à jour le 18.12.2026",
    "MAJ le 18/12/2026",
    "Dernière modification : 18/12/2026",
    "Trafic normal.\nMis à jour le 18 décembre 2026",
    "Par la rédaction (mis à jour le 18 décembre 2026)",
    "Page mise à jour le 18 décembre 2026",
    "Informations mises à jour le vendredi 18 décembre 2026",
    "Mise à jour du 18 décembre 2026.",
    # Run on after the author's name, or after the day or time the page came out.
    "Par Arthur Martin Publié le 18 déc. 2026 à 8h55",
    "Les bars ouverts. Par La rédaction NiteMap Publié le mardi 18 décembre 2026",
    "By Mary Smith Updated December 18, 2026",
    "Par Jean-Pierre Dupont Mis à jour le 18/12/2026",
    "Par Mathilde D'Hérouville Publié le 18/12/2026",
    "Par J. Martin Publié le 18/12/2026",
    "Publié le 7 décembre 2026 Mis à jour le 18 décembre 2026",
    "Publié le 07/12/2026 à 08h30 Mis à jour le 18/12/2026",
    "Publié le 07/12/26 Modifié le 18/12/26",
    "Publié à 9h Mis à jour le 18/12/2026",
    "Guide Mis à jour le 18 décembre 2026",
    "Informations de publication Mis à jour le 18/12/2026",
    "This page was last updated on 18 December 2026",
    "Ligne 4 fermée aujourd'hui, jeudi 18 décembre 2026",
)
WRITTEN_BEFORE = (
    "Mise à jour le 07/12/2026",
    "Publié le 8 décembre 2026",  # the cutoff's own day: it may be from before
    "Concert : samedi 12 décembre 2026 à 20h00",  # a date to come, not a stamp
    "Date du concert : vendredi 11 décembre 2026",
    "Updated every day. Next fair: 12 December 2026",
    # A stamp word, then other words, then the day of something to come.
    "Aujourd'hui, les syndicats appellent à la grève le 18 décembre 2026",
    "Today the unions called a strike for December 18, 2026",
    "La RATP a publié le programme du 20 décembre 2026",
    "Updated schedule for December 20, 2026",
    "Fares as of January 1, 2027 will rise",
    "Posted dates: match on 20 December 2026",
    # The stamp word belongs to the thing before it, not to the page.
    "Trafic modifié le samedi 20 décembre 2026 en raison de travaux",
    "Desserte modifiée le 20 décembre 2026",
    "Ligne 4 : service modifié le 20/12/2026",
    "Travaux de mise à jour le 20 décembre 2026",
    "Programme publié : le 20 décembre 2026, concert",
    "Timetable updated on 20 December 2026 for the works",
    # So it does in capitals, whole or first letter: a headline, or a sign at the station.
    "TRAFIC MODIFIÉ LE 20 DÉCEMBRE 2026",
    "Trafic RER B Modifié Le 20 Décembre 2026",
    "Ligne 4 Modifiée le 20 décembre 2026",
    "TRAFIC INTERROMPU PAR TRAVAUX MODIFIÉ LE 20 DÉCEMBRE 2026",
    "PROCHAINE MISE À JOUR : 20 DÉCEMBRE 2026",
    "Next Update: December 20, 2026",
    "Line 4 Service Modified December 20, 2026",
    "Timetable Updated on 20 December 2026",
    "Horaires 2026 modifiés le 20 décembre 2026 et programme 2026 modifié le 20 décembre 2026",
    "Par les services de la ville de Paris Modifié le 20/12/2026",  # too long for a name
    "Par Modifié le 20/12/2026",
    "Mis à jour : concert 20 décembre 2026",  # one other word between them
    "Mise à jour le 31/02/2027",  # not a day
)


async def test_a_replay_drops_a_page_whose_own_text_says_it_was_written_after_the_cutoff() -> None:
    # Exa's date is when a page first came out; many say when they were last updated.
    exa = Exa(saying(*WRITTEN_LATER, *WRITTEN_BEFORE))
    cutoff = datetime.datetime(2026, 12, 8, 9, tzinfo=datetime.UTC)
    backend = web_search.ExaSearch(
        web_search.make_exa_client(KEY, httpx2.MockTransport(exa)), published_before=cutoff
    )

    with structlog.testing.capture_logs() as logs:
        found = await backend.search("ligne 4", "Is line 4 running?")

    assert [page.highlights[0] for page in found.results] == list(WRITTEN_BEFORE)
    (dropped,) = [log for log in logs if log["event"] == "review_search_later_pages_dropped"]
    assert dropped["dropped"] == len(WRITTEN_LATER)


async def test_a_stamp_in_the_title_counts_and_the_paris_day_is_the_one_compared() -> None:
    page = {
        "url": "https://example.org/a",
        "title": "Updated 9 December 2026",
        "publishedDate": FIRST_PUBLISHED,
        "highlights": ["x"],
    }
    answer = httpx2.Response(200, json={"results": [page]})
    # 23:30 UTC on the 8th is already the 9th in Paris.
    for cutoff, kept in (
        (datetime.datetime(2026, 12, 8, 22, tzinfo=datetime.UTC), 0),
        (datetime.datetime(2026, 12, 8, 23, 30, tzinfo=datetime.UTC), 1),
    ):
        backend = web_search.ExaSearch(
            web_search.make_exa_client(KEY, httpx2.MockTransport(Exa(answer))),
            published_before=cutoff,
        )
        assert len((await backend.search("x", "y")).results) == kept


async def test_a_stamp_in_any_passage_counts() -> None:
    page = {
        "url": "https://example.org/a",
        "publishedDate": FIRST_PUBLISHED,
        "highlights": ["Trafic normal.", "Mise à jour le 9 décembre 2026"],
    }
    exa = Exa(httpx2.Response(200, json={"results": [page]}))
    cutoff = datetime.datetime(2026, 12, 8, 9, tzinfo=datetime.UTC)
    backend = web_search.ExaSearch(
        web_search.make_exa_client(KEY, httpx2.MockTransport(exa)), published_before=cutoff
    )

    assert (await backend.search("x", "y")).results == []


@pytest.mark.parametrize(
    ("number", "names"),
    [
        (1, "janvier janv jan january"),
        (2, "février fevrier févr fév february feb"),
        (3, "mars mar march"),
        (4, "avril avr april apr"),
        (5, "mai may"),
        (6, "juin june jun"),
        (7, "juillet juil july jul"),
        (8, "août aout august aug"),
        (9, "septembre sept september sep"),
        (10, "octobre oct october"),
        (11, "novembre nov november"),
        (12, "décembre decembre déc dec december"),
    ],
)
def test_each_month_is_read_by_its_french_and_english_names(number: int, names: str) -> None:
    for name in names.split():
        day = datetime.date(2026, number, 4)
        assert list(page_dates.written_days(f"Mis à jour le 4 {name} 2026")) == [day], name


async def test_a_live_search_keeps_a_page_whatever_its_text_says() -> None:
    found = await exa_search(Exa(saying(*WRITTEN_LATER))).search("ligne 4", "Is line 4 running?")

    assert len(found.results) == len(WRITTEN_LATER)


def test_long_text_of_signs_and_blank_lines_is_searched_quickly() -> None:
    for text in (" \n" * 50_000, " " * 100_000, "updated : , " * 10_000):
        started = time.perf_counter()
        assert list(page_dates.written_days(text)) == []
        assert time.perf_counter() - started < 2
