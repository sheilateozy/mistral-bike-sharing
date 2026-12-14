"""The activity page in a real browser, against the real server and the scratch database.

Start the server first (see the repo README's "Activity page" section), then:
`uv run --project e2e_tests pytest e2e_tests --base-url http://127.0.0.1:8000`.
The tests read the replay set `dev-job-check` (4 Dec 2026), and take what they
expect from the API, so a rerun of that replay doesn't break them.
"""

import re
from typing import Any

import playwright.sync_api
import pytest

expect = playwright.sync_api.expect

SET = "dev-job-check"
PAGE = f"?source=scratch&set=replay&label={SET}"
HOUR = "2026-12-04T08:00:00Z"


@pytest.fixture
def hour(page: playwright.sync_api.Page, base_url: str) -> dict[str, Any]:
    """The API's answer for the hour the tests look at."""
    response = page.request.get(f"{base_url}/api/sources/scratch/hours/{HOUR}?label={SET}")
    assert response.ok
    return response.json()


@pytest.fixture
def names(page: playwright.sync_api.Page, base_url: str) -> dict[int, str]:
    """Each station's name, by id."""
    response = page.request.get(f"{base_url}/api/sources/scratch/overview")
    assert response.ok
    return {s["station_id"]: s["name"] for s in response.json()["stations"]}


def _open_hour(page: playwright.sync_api.Page, base_url: str) -> None:
    """Open the page on the test hour."""
    page.goto(f"{base_url}/{PAGE}&hour={HOUR}")
    expect(page.get_by_role("heading", level=1)).to_contain_text("Friday 4 December, 09:00")


def test_the_hour_shows_in_paris_time_and_is_marked_a_replay(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    _open_hour(page, base_url)
    expect(page.get_by_text("Replay", exact=True)).to_be_visible()
    headline = page.get_by_role("region").filter(has=page.get_by_role("heading", level=1))
    expect(headline.get_by_text("Live", exact=True)).to_have_count(0)


def _slot_names(page: playwright.sync_api.Page) -> list[str]:
    """The station in each slot, west column then east, top to bottom."""
    names = []
    for side in ("west", "east"):
        slots = page.get_by_role("list", name=re.compile(f"Stations {side}"))
        headings = slots.get_by_role("heading", level=3)
        expect(headings).to_have_count(5)
        names += headings.all_inner_texts()
    return names


def test_each_station_keeps_its_slot_from_hour_to_hour(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    _open_hour(page, base_url)
    before = _slot_names(page)
    assert len(before) == 10
    page.get_by_role("button", name="Next hour").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("10:00")
    assert _slot_names(page) == before


def test_the_run_list_puts_the_latest_run_first(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    response = page.request.get(f"{base_url}/api/sources/scratch/overview")
    sets = response.json()["run_sets"]
    newest = max((s for s in sets if s["last_run_at"]), key=lambda s: s["last_run_at"])
    page.goto(f"{base_url}/?source=scratch")
    options = page.get_by_role("combobox", name="Runs to show").get_by_role("option")
    expect(options.first).to_contain_text(newest["label"] or "Live")


def test_each_station_with_a_run_has_a_card_with_its_move(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any], names: dict[int, str]
) -> None:
    _open_hour(page, base_url)
    cards = page.get_by_role("article")
    with_card = [s for s in hour["stations"] if s["display"] == "card"]
    expect(cards).to_have_count(len(with_card))
    checked = [s for s in hour["stations"] if s["display"] == "checked"]
    if checked:
        expect(
            page.get_by_role("button", name=re.compile(rf"{len(checked)} anomal(y|ies) checked"))
        ).to_be_visible()
    for station in with_card:
        if station["decision"] is None:
            continue
        bikes = station["decision"]["move"]["bikes_needed"]
        card = page.get_by_role("article", name=names[station["station_id"]], exact=True)
        expect(card).to_contain_text(f"{bikes} bike" if bikes else "No truck")
        # The card speaks to the operator: no agent-versus-code wording, no jargon.
        expect(card).not_to_contain_text("code's move")
        expect(card).not_to_contain_text("Need list")
        for report in station["decision"]["reports"]:
            words = "".join(passage["text"] for passage in report["reason"]).strip()
            if words:
                expect(card).to_contain_text(words[:40])
        if station["proposal"]:
            expect(card).to_contain_text(re.compile("most urgent station this hour", re.IGNORECASE))


def test_arrows_step_one_hour_and_keys_do_too(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    _open_hour(page, base_url)
    page.get_by_role("button", name="Next hour").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("10:00")
    expect(page).to_have_url(re.compile("hour=2026-12-04T09%3A00%3A00Z"))
    page.keyboard.press("ArrowLeft")
    expect(page.get_by_role("heading", level=1)).to_contain_text("09:00")
    page.get_by_role("button", name="Previous hour").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("08:00")
    expect(page.get_by_text(re.compile("This replay didn't cover this hour"))).to_be_visible()


def test_a_card_opens_its_trace_and_a_citation_opens_its_tool_call(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    _open_hour(page, base_url)
    q_link = re.compile(r"^q\d+$")
    cited = page.get_by_role("article").filter(has=page.get_by_role("link", name=q_link))
    cited.first.get_by_role("button", name=re.compile("Open trace")).click()
    panel = page.get_by_role("dialog")
    expect(panel).to_be_visible()
    expect(panel.get_by_text("mistral-large-4-0")).to_be_visible()
    expect(panel.get_by_role("button", name=re.compile("Instructions"))).to_be_visible()
    panel.get_by_role("button", name=re.compile("Instructions")).click()
    expect(panel.get_by_role("region", name="Step detail")).to_contain_text("operator")
    panel.get_by_role("button", name=re.compile("Saved decision")).click()
    citation = (
        panel.get_by_role("region", name="Step detail").get_by_role("link", name=q_link).first
    )
    label = citation.inner_text()
    citation.click()
    detail = panel.get_by_role("region", name="Step detail")
    expect(detail).to_contain_text("query_data")
    expect(detail.get_by_role("table")).to_be_visible()
    expect(page).to_have_url(re.compile("step=call-"))
    assert label.startswith("q")
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()


def test_the_trace_flags_a_changed_move_and_only_that(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any], names: dict[int, str]
) -> None:
    runs = [s for s in hour["stations"] if s["decision"] and s["decision"]["agent_run_id"]]
    changed = next(s for s in runs if s["decision"]["decision"] == "change")
    kept = next(s for s in runs if s["decision"]["decision"] == "keep")
    _open_hour(page, base_url)
    for station, flagged in ((changed, 1), (kept, 0)):
        card = page.get_by_role("article", name=names[station["station_id"]], exact=True)
        expect(card).not_to_contain_text("Changed code's move")
        card.get_by_role("button", name=re.compile("Open trace")).click()
        panel = page.get_by_role("dialog")
        expect(panel.get_by_text("mistral-large-4-0")).to_be_visible()
        expect(panel.get_by_text("Changed code's move")).to_have_count(flagged)
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()


def test_a_shared_link_reopens_the_same_trace_step(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any]
) -> None:
    run = next(s for s in hour["stations"] if s["decision"] and s["decision"]["agent_run_id"])
    run_id = run["decision"]["agent_run_id"]
    page.goto(f"{base_url}/{PAGE}&hour={HOUR}&run={run_id}&step=call-1")
    detail = page.get_by_role("dialog").get_by_role("region", name="Step detail")
    expect(detail).to_contain_text("Objective")


def test_the_live_source_says_plainly_when_it_cannot_be_read(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    page.goto(f"{base_url}/?source=live")
    expect(page.get_by_role("status")).to_contain_text(
        re.compile(
            "live database (isn't set up here|has no agent tables yet|right now)", re.IGNORECASE
        )
    )
