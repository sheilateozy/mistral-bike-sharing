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
PAGE = f"?source=scratch&label={SET}"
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


def _headline(page: playwright.sync_api.Page) -> playwright.sync_api.Locator:
    """The hour's headline, which must exist, so a check inside it can't pass on nothing."""
    headline = page.get_by_role("region", name="This hour")
    expect(headline).to_have_count(1)
    return headline


def test_the_hour_shows_in_paris_time_with_its_runs_beside_the_switch(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    _open_hour(page, base_url)
    headline = _headline(page)
    expect(headline.get_by_role("combobox", name="Run set")).to_have_value(SET)
    # A backtest never wears a "Live" or "Replay" label: only the switch says Live.
    expect(headline.get_by_text("Replay", exact=True)).to_have_count(0)
    expect(headline.get_by_text("Live", exact=True)).to_have_count(1)
    expect(headline.get_by_role("button", name="Live", exact=True)).to_have_count(1)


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


def test_the_run_list_puts_the_latest_run_first_with_its_hours(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    response = page.request.get(f"{base_url}/api/sources/scratch/overview")
    sets = response.json()["run_sets"]
    newest = max((s for s in sets if s["last_run_at"]), key=lambda s: s["last_run_at"])
    page.goto(f"{base_url}/?source=scratch")
    options = page.get_by_role("combobox", name="Run set").get_by_role("option")
    expect(options).to_have_count(len(sets))
    expect(options.first).to_have_text(re.compile(rf"^{newest['label']}, \d+ Dec, \d\d:00"))


def test_a_set_switch_never_shows_the_old_sets_hour_under_the_new_one(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    other = next(
        s["label"]
        for s in page.request.get(f"{base_url}/api/sources/scratch/overview").json()["run_sets"]
        if s["label"] != SET
    )
    _open_hour(page, base_url)
    expect(page.get_by_role("article").first).to_be_visible()
    held: list[playwright.sync_api.Route] = []
    page.route(f"**/hours/**label={other}", held.append)
    # Wait until the new set's hour is asked for and held, so it is still loading below.
    with page.expect_request(f"**/hours/**label={other}"):
        page.get_by_role("combobox", name="Run set").select_option(other)
    expect(page.get_by_role("status")).to_contain_text("Reading this hour")
    expect(page.get_by_role("article")).to_have_count(0)
    expect(page.get_by_role("button", name=re.compile("checked"))).to_have_count(0)
    for route in held:
        route.continue_()
    page.unroute(f"**/hours/**label={other}")
    expect(page.get_by_role("article").first).to_be_visible()


def test_each_station_with_a_run_has_a_card_in_the_operators_words(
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
    reports = [r for s in with_card if s["decision"] for r in s["decision"]["reports"]]
    # The check below must have something to look at.
    assert any(r["reason"] and r["reason"][0]["text"].strip() for r in reports)
    for station in with_card:
        if station["decision"] is None:
            continue
        bikes = station["decision"]["move"]["bikes_needed"]
        card = page.get_by_role("article", name=names[station["station_id"]], exact=True)
        expect(card).to_contain_text(f"{bikes} bike" if bikes else "No move needed")
        # The card speaks to the operator: no agent-versus-code wording, no jargon.
        expect(card).not_to_contain_text("code's move")
        expect(card).not_to_contain_text("Need list")
        expect(card).not_to_contain_text("null")
        for report in station["decision"]["reports"]:
            if report["reason"]:
                expect(card).to_contain_text(report["reason"][0]["text"].strip()[:30])
            if report["kind"]["what_to_do"]:
                expect(card).to_contain_text(f"What to do: {report['kind']['what_to_do']}")
        top = (station["proposal"] or {}).get("rank") == 1
        expect(card.get_by_text("Most urgent")).to_have_count(1 if top else 0)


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
    expect(page.get_by_text("These runs didn't cover this hour.")).to_be_visible()


def test_a_citation_on_a_card_opens_the_trace_at_that_tool_call(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    _open_hour(page, base_url)
    citation = page.get_by_role("article").get_by_role("link", name=re.compile(r"^q\d+$")).first
    label = citation.inner_text()
    citation.click()
    panel = page.get_by_role("dialog")
    detail = panel.get_by_role("region", name="Step detail")
    expect(detail.get_by_role("heading", level=3)).to_contain_text("Final answer")
    box = detail.get_by_role("region", name="Cited tool calls").get_by_role(
        "button", name=re.compile(rf"\b{label}\b")
    )
    expect(box).to_have_attribute("aria-expanded", "true")
    expect(detail.get_by_role("table")).to_be_visible()
    # A box closes and opens by hand too.
    box.click()
    expect(box).to_have_attribute("aria-expanded", "false")
    box.click()
    detail.get_by_role("button", name="Go to this call in the steps").click()
    expect(page).to_have_url(re.compile("step=call-"))
    expect(detail.get_by_role("heading", level=3)).to_contain_text(f"query_data [{label}")
    # The raw JSON unfolds under the readable view and never replaces it.
    detail.get_by_role("button", name="Raw JSON").click()
    expect(detail.get_by_role("heading", name="Input")).to_be_visible()
    expect(detail.get_by_role("table")).to_be_visible()
    expect(detail.get_by_text('"input"')).to_be_visible()
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()


def test_the_trace_header_holds_the_run_and_nothing_more(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any]
) -> None:
    run = next(s for s in hour["stations"] if s["decision"] and s["decision"]["agent_run_id"])
    page.goto(f"{base_url}/{PAGE}&hour={HOUR}&run={run['decision']['agent_run_id']}")
    panel = page.get_by_role("dialog")
    expect(panel.get_by_text("mistral-large-4-0")).to_be_visible()
    for gone in ("Prompt", "Tokens", "Replay", "Settings and tools", "Evals", "Turn 1"):
        expect(panel.get_by_text(gone, exact=True)).to_have_count(0)
    expect(panel.get_by_role("link", name="Raw JSON")).to_have_attribute(
        "href", re.compile("/api/sources/scratch/runs/")
    )
    steps = panel.get_by_role("navigation", name="Steps of the run").get_by_role("button")
    expect(steps.nth(0)).to_have_text("Instructions")
    expect(steps.nth(1)).to_have_text("Context")
    expect(steps.nth(2)).to_contain_text("Thinking")
    # What the page writes itself never says "null"; the agent's own words are shown as they are.
    expect(panel.get_by_role("banner")).to_have_count(1)
    expect(panel.get_by_role("banner")).not_to_contain_text("null")
    steps.last.click()
    detail = panel.get_by_role("region", name="Step detail")
    expect(detail.get_by_role("heading", level=3)).to_contain_text("Final answer")
    expect(detail).not_to_contain_text("null")


def test_the_trace_flags_a_changed_move_and_only_that(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any], names: dict[int, str]
) -> None:
    runs = [s for s in hour["stations"] if s["decision"] and s["decision"]["agent_run_id"]]
    changed = next(s for s in runs if s["decision"]["decision"] == "change")
    kept = next(s for s in runs if s["decision"]["decision"] == "keep")
    _open_hour(page, base_url)
    for station, flagged in ((changed, 1), (kept, 0)):
        card = page.get_by_role("article", name=names[station["station_id"]], exact=True)
        expect(card).not_to_contain_text("Changed")
        card.get_by_role("button", name=re.compile("^Trace")).click()
        panel = page.get_by_role("dialog")
        expect(panel.get_by_text("mistral-large-4-0")).to_be_visible()
        steps = panel.get_by_role("navigation", name="Steps of the run")
        expect(steps.get_by_text("Changed", exact=True)).to_have_count(flagged)
        steps.get_by_role("button", name=re.compile("^Final answer")).click()
        detail = panel.get_by_role("region", name="Step detail")
        expect(detail.get_by_text("Code's proposal", exact=True)).to_have_count(flagged)
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()


def test_a_shared_link_reopens_the_same_step_and_arrows_walk_the_stations_runs(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any]
) -> None:
    run = next(s for s in hour["stations"] if s["decision"] and s["decision"]["agent_run_id"])
    run_id = run["decision"]["agent_run_id"]
    trace = page.request.get(f"{base_url}/api/sources/scratch/runs/{run_id}").json()
    page.goto(f"{base_url}/{PAGE}&hour={HOUR}&run={run_id}&step=answer")
    panel = page.get_by_role("dialog")
    detail = panel.get_by_role("region", name="Step detail")
    expect(detail.get_by_role("heading", level=3)).to_contain_text("Final answer")
    later = trace["next_run"] or trace["previous_run"]
    assert later, "the test station needs a run in another hour"
    page.keyboard.press("ArrowRight" if trace["next_run"] else "ArrowLeft")
    expect(page).to_have_url(re.compile(f"run={later}"))
    expect(page).to_have_url(re.compile("step=answer"))
    expect(detail.get_by_role("heading", level=3)).to_contain_text("Final answer")


def test_the_live_source_says_plainly_when_it_cannot_be_read(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    page.goto(f"{base_url}/?source=live")
    expect(page.get_by_role("status")).to_contain_text(
        re.compile(
            "live database (isn't set up here|has no agent tables yet|right now)", re.IGNORECASE
        )
    )
