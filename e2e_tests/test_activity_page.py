"""The activity page in a real browser, against the real server and the development week's database.

Start the server first (see the repo README's "Activity page" section), then:
`uv run --project e2e_tests pytest e2e_tests --base-url http://127.0.0.1:8000`.
The tests read the replay set `dev-job-check` (4 Dec 2026), and take what they
expect from the API, so a rerun of that replay doesn't break them.
"""

import datetime
import re
import zoneinfo
from typing import Any

import playwright.sync_api
import pytest

expect = playwright.sync_api.expect

SET = "dev-job-check"
PAGE = f"?source=development&label={SET}"
HOUR = "2026-12-04T08:00:00Z"


@pytest.fixture
def hour(page: playwright.sync_api.Page, base_url: str) -> dict[str, Any]:
    """The API's answer for the hour the tests look at."""
    response = page.request.get(f"{base_url}/api/sources/development/hours/{HOUR}?label={SET}")
    assert response.ok
    return response.json()


@pytest.fixture
def names(page: playwright.sync_api.Page, base_url: str) -> dict[int, str]:
    """Each station's name, by id."""
    response = page.request.get(f"{base_url}/api/sources/development/overview")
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


def test_the_hour_shows_in_paris_time_with_the_week_s_days_by_the_switch(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    _open_hour(page, base_url)
    _headline(page)
    # The days name themselves; a set's internal label never shows.
    expect(page.get_by_role("navigation", name="Days").get_by_role("button")).to_have_count(7)
    expect(page.get_by_text(SET)).to_have_count(0)
    # A backtest never wears a "Live" or "Replay" label: only the switch names the weeks.
    expect(
        page.get_by_text(re.compile("replay|scratch|live database", re.IGNORECASE))
    ).to_have_count(0)
    expect(page.get_by_text("Live", exact=True)).to_have_count(0)


def test_the_switch_names_the_two_weeks_and_the_i_says_what_each_is(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    # An old link that names the scratch source opens the development week.
    page.goto(f"{base_url}/?source=scratch&label={SET}&hour={HOUR}")
    weeks = page.get_by_role("group", name="Runs")
    expect(weeks.get_by_role("button", name="Development runs", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(weeks.get_by_role("button", name="Live runs", exact=True)).to_be_visible()
    about = page.get_by_role("button", name="About development and live runs")
    note = page.get_by_role("tooltip")
    expect(note).to_be_hidden()
    about.hover()
    expect(note).to_have_text(
        "Development runs: Used to improve the agent."
        "Live runs: The take-home week, where agent ran live on unseen days."
    )
    page.keyboard.press("Escape")
    expect(note).to_be_hidden()
    page.mouse.move(0, 0)
    about.focus()
    expect(note).to_be_visible()
    page.keyboard.press("Escape")
    expect(note).to_be_hidden()


def _layout(page: playwright.sync_api.Page) -> dict[str, Any]:
    """Each card's box, and what it overlaps, in stage pixels, once the cards stop moving."""
    # A card stays hidden until it is placed.
    cards = page.get_by_role("list", name="Stations with something to read")
    expect(cards.get_by_role("article").first).to_be_visible()
    # A function, not a bare expression: the page's Content-Security-Policy refuses eval.
    page.wait_for_function(
        "() => [...document.querySelectorAll('.float')].every(e => e.getAnimations().length === 0)"
    )
    return page.evaluate(
        """() => {
            const box = (e) => e.getBoundingClientRect();
            const hit = (a, b) => !(a.right <= b.left || b.right <= a.left
                || a.bottom <= b.top || b.bottom <= a.top);
            const cards = [...document.querySelectorAll(".float")];
            const kept = [...document.querySelectorAll(".keep-clear")]
                .filter((e) => box(e).width > 0);
            const dots = [...document.querySelectorAll(".dot circle")];
            const problems = [];
            cards.forEach((card, i) => {
                const name = card.querySelector("h3").textContent;
                cards.slice(i + 1).forEach((other) => hit(box(card), box(other))
                    && problems.push(`${name} covers a card`));
                kept.forEach((k) => hit(box(card), box(k))
                    && problems.push(`${name} covers ${k.className}`));
                dots.forEach((d) => hit(box(card), box(d))
                    && problems.push(`${name} covers a dot`));
            });
            const root = document.documentElement;
            return {
                places: Object.fromEntries(cards.map((c) =>
                    [c.querySelector("h3").textContent,
                     [box(c).x, box(c).y, box(c).bottom]])),
                problems,
                scrolls: root.scrollHeight > innerHeight || root.scrollWidth > innerWidth,
            };
        }"""
    )


def test_cards_float_by_their_dots_on_a_full_screen_map_and_never_cover_each_other(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """The busiest hour: no card covers another, a dot or the page's labels, nothing scrolls,
    a station's card keeps its place all day, and a card opens where it sits."""
    # The smaller of the two laptop screens the page is made for.
    page.set_viewport_size({"width": 1280, "height": 800})
    _open_hour(page, base_url)
    first = _layout(page)
    assert len(first["places"]) >= 6
    assert first["problems"] == []
    assert not first["scrolls"]
    page.get_by_role("button", name="Next hour").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("10:00")
    later = _layout(page)
    assert later["problems"] == []
    # A station's card stays where it was, keeping the edge that faces its dot.
    both = set(first["places"]) & set(later["places"])
    assert both
    for name in both:
        (x, top, bottom), (x2, top2, bottom2) = first["places"][name], later["places"][name]
        assert x == pytest.approx(x2, abs=1), name
        assert top == pytest.approx(top2, abs=1) or bottom == pytest.approx(bottom2, abs=1), name
    page.get_by_role("button", name="Previous hour").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("09:00")
    assert _layout(page)["places"] == first["places"]
    # Opened, a card grows downward where it sits, may cover its neighbours, and moves
    # no other card; the page still doesn't scroll.
    danton = page.get_by_role("article", name="Danton - Serpente", exact=True)
    danton.get_by_role("button", name="Show more").click()
    expect(danton.get_by_role("button", name="Show less")).to_be_visible()
    opened = _layout(page)
    assert not opened["scrolls"]
    x, top, bottom = opened["places"].pop("Danton - Serpente")
    assert x == pytest.approx(first["places"]["Danton - Serpente"][0], abs=1)
    assert top <= first["places"]["Danton - Serpente"][1] + 1
    assert bottom <= 800 - 10 + 1
    assert opened["places"] == {k: v for k, v in first["places"].items() if k in opened["places"]}
    assert "Danton - Serpente covers a card" in opened["problems"]
    # A press on a covered card brings it to the front and opens it; the card that was in
    # front stays open behind it. The press lands on the covered card's top row, clear of
    # the open one.
    covered = page.evaluate(
        """() => {
            const cards = [...document.querySelectorAll(".float")];
            const name = (f) => f.querySelector("h3").textContent;
            const open = cards.find((f) => name(f) === "Danton - Serpente").getBoundingClientRect();
            for (const f of cards.filter((f) => name(f) !== "Danton - Serpente")) {
                const r = f.getBoundingClientRect();
                if (r.right <= open.left || open.right <= r.left
                    || r.bottom <= open.top || open.bottom <= r.top) continue;
                const left = r.left < open.left ? r.left : Math.max(r.left, open.right);
                const right = r.left < open.left ? Math.min(r.right, open.left) : r.right;
                if (right - left > 24) return {name: name(f), x: (left + right) / 2 - r.left};
            }
            return null;
        }"""
    )
    assert covered
    below_name = covered["name"]
    below = page.get_by_role("article", name=below_name, exact=True)
    below.click(position={"x": covered["x"], "y": 30})
    expect(below.get_by_role("button", name="Show less")).to_be_visible()
    expect(danton.get_by_role("button", name="Show less")).to_be_visible()
    front = """([name, pair]) => {
        const [a, b] = [...document.querySelectorAll(".float")]
            .filter((f) => pair.includes(f.querySelector("h3").textContent))
            .map((f) => f.getBoundingClientRect());
        const x = (Math.max(a.left, b.left) + Math.min(a.right, b.right)) / 2;
        const y = (Math.max(a.top, b.top) + Math.min(a.bottom, b.bottom)) / 2;
        return document.elementFromPoint(x, y).closest("article").ariaLabel === name;
    }"""
    pair = ["Danton - Serpente", below_name]
    assert page.evaluate(front, [below_name, pair])
    # Pressed again, the covered open card only comes forward; a front card nothing
    # covers closes.
    danton.get_by_role("heading", level=3).click()
    assert page.evaluate(front, ["Danton - Serpente", pair])
    expect(danton.get_by_role("button", name="Show less")).to_be_visible()
    danton.get_by_role("heading", level=3).click()
    expect(danton.get_by_role("button", name="Show more")).to_be_visible()
    assert _layout(page)["places"]["Danton - Serpente"] == first["places"]["Danton - Serpente"]


PLANTED = "One fault was planted in this hour's data, and the forecast was not recomputed."


def test_every_built_examples_hour_says_a_fault_was_planted_and_no_real_hour_does(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    sets = page.request.get(f"{base_url}/api/sources/development/overview").json()["run_sets"]
    built = [s for s in sets if (s["label"] or "").startswith("built-examples") and s["last_clock"]]
    assert any(s["label"] != "built-examples" for s in built), "no numbered built set to check"
    for run_set in [*built, next(s for s in sets if s["label"] == SET)]:
        page.goto(
            f"{base_url}/?source=development&label={run_set['label']}&hour={run_set['last_clock']}"
        )
        expect(page.get_by_role("heading", level=1)).to_be_visible()
        notice = page.get_by_text(PLANTED)
        expect(notice).to_have_count(int(run_set["label"] != SET))


def test_a_day_switch_never_shows_the_old_days_hour_under_the_new_one(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    page.goto(f"{base_url}/?source=development")
    expect(page.get_by_role("article").first).to_be_visible()
    days = page.get_by_role("navigation", name="Days")
    other = days.get_by_role("button", disabled=False).first
    held: list[playwright.sync_api.Route] = []
    page.route("**/api/sources/development/hours/**", held.append)
    # Wait until the new day's hour is asked for and held, so it is still loading below.
    with page.expect_request("**/api/sources/development/hours/**"):
        other.click()
    expect(other).to_have_attribute("aria-current", "date")
    expect(page.get_by_role("status")).to_contain_text("Reading this hour")
    expect(page.get_by_role("article")).to_have_count(0)
    expect(page.get_by_role("button", name=re.compile("checked"))).to_have_count(0)
    for route in held:
        route.continue_()
    page.unroute("**/api/sources/development/hours/**")
    expect(page.get_by_role("heading", level=1)).to_be_visible()


def test_each_station_with_a_run_has_a_card_in_the_operators_words(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any], names: dict[int, str]
) -> None:
    _open_hour(page, base_url)
    cards = page.get_by_role("article")
    with_card = [s for s in hour["stations"] if s["display"] == "card"]
    expect(cards).to_have_count(len(with_card))
    reports = [r for s in with_card if s["decision"] for r in s["decision"]["reports"]]
    # The check below must have something to look at.
    assert any(r["reason"] and r["reason"][0]["text"].strip() for r in reports)
    for station in with_card:
        if station["decision"] is None:
            continue
        card = page.get_by_role("article", name=names[station["station_id"]], exact=True)
        if station["decision"]["source"] == "failed":
            expect(card).to_contain_text("The agent's run failed, so there's no move.")
            continue
        bikes = station["decision"]["move"]["bikes_needed"]
        expect(card).to_contain_text(f"{bikes} bike" if bikes else "No move needed")
        # The card speaks to the operator: no agent-versus-code wording, no jargon.
        expect(card).not_to_contain_text("code's move")
        expect(card).not_to_contain_text("Need list")
        expect(card).not_to_contain_text("null")
        for report in station["decision"]["reports"]:
            if report["reason"]:
                expect(card).to_contain_text(report["reason"][0]["text"].strip()[:30])
            # One heading per report: the kind, then what to do, in code's words.
            heading = card.get_by_role("listitem").get_by_text(report["heading"], exact=True)
            expect(heading.first).to_be_visible()
        # No separate "What to do" line, and nothing code wrote describes the problem.
        expect(card).not_to_contain_text("What to do")
        expect(card).not_to_contain_text("than forecast")
        expect(card).not_to_contain_text("Most urgent")


def test_only_stations_with_something_to_do_get_a_card_each_report_its_own_block(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any], names: dict[int, str]
) -> None:
    _open_hour(page, base_url)
    with_card = [s for s in hour["stations"] if s["display"] == "card"]
    expect(page.get_by_role("article")).to_have_count(len(with_card))
    # Stations left alone are only dots on the map: nothing lists them.
    expect(page.get_by_text(re.compile(r"stations? checked|: no move advised"))).to_have_count(0)
    # Each report is its own block under the reason: its kind once, as a badge, with
    # what to do beside it. Nothing by the station's name.
    reported = [s for s in with_card if s["decision"] and s["decision"]["reports"]]
    assert reported, "the test hour must hold a card with a report"
    for station in reported:
        card = page.get_by_role("article", name=names[station["station_id"]], exact=True)
        # The heading is the name alone: no badge beside it.
        expect(card.get_by_role("heading", level=3)).to_have_text(names[station["station_id"]])
        blocks = card.get_by_role("listitem")
        reports = station["decision"]["reports"]
        expect(blocks).to_have_count(len(reports))
        for block, report in zip(blocks.all(), reports, strict=True):
            expect(block.get_by_text(report["kind"]["title"], exact=True)).to_have_count(1)
            if report["to_do"]:
                expect(block).to_contain_text(report["to_do"])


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
    # A chip in text the card has clamped is out of sight: open a card with chips, then
    # click one the reader sees.
    expect(page.get_by_role("article").first).to_be_visible()
    page.get_by_role("article").filter(
        has=page.get_by_role("link", name=re.compile(r"^q\d+$"))
    ).first.get_by_role("button", name="Show more").click()
    expect(page.get_by_role("button", name="Show less")).to_be_visible()
    _layout(page)
    card, nth = page.evaluate(
        """() => {
            for (const card of document.querySelectorAll("article")) {
                const chips = [...card.querySelectorAll("a")]
                    .filter(chip => /^q\\d+$/.test(chip.textContent));
                const i = chips.findIndex(chip => {
                    const r = chip.getBoundingClientRect();
                    return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === chip;
                });
                if (i >= 0) return [card.getAttribute("aria-label"), i];
            }
            return [null, -1];
        }"""
    )
    assert card is not None, "the test hour must show a query chip in sight"
    citation = (
        page.get_by_role("article", name=card, exact=True)
        .get_by_role("link", name=re.compile(r"^q\d+$"))
        .nth(nth)
    )
    label = citation.inner_text()
    citation.click()
    panel = page.get_by_role("dialog")
    detail = panel.get_by_role("region", name="Step detail")
    expect(detail.get_by_role("heading", level=3).first).to_have_text(re.compile("^Decision"))
    box = detail.get_by_role("region", name="Cited tool calls").get_by_role(
        "button", name=re.compile(rf"\b{label}\b")
    )
    expect(box).to_have_attribute("aria-expanded", "true")
    expect(detail.get_by_role("table")).to_be_visible()
    # A box closes and opens by hand too.
    box.click()
    expect(box).to_have_attribute("aria-expanded", "false")
    box.click()
    # The expanded citation reads as the call's own step: one view for both. Its label
    # is the box's title alone, so inside it the tool's name stands without one.
    region = detail.get_by_role("region", name="Cited tool calls")
    cited = _call_view(region)
    assert cited["name"] == "query_data"
    expect(region.get_by_role("heading", level=4).get_by_text(label, exact=True)).to_have_count(0)
    detail.get_by_role("button", name="Go to this tool call in the trace").click()
    expect(page).to_have_url(re.compile("step=call-"))
    title = detail.get_by_role("heading", level=3).first
    expect(title.get_by_text("query_data", exact=True)).to_be_visible()
    # In its own step the call wears its label as a chip.
    expect(title.get_by_text(label, exact=True)).to_be_visible()
    assert _call_view(detail) == cited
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
    # No raw JSON anywhere in the trace.
    expect(panel.get_by_text("Raw JSON")).to_have_count(0)
    steps = panel.get_by_role("navigation", name="Steps of the run").get_by_role("button")
    expect(steps.nth(0)).to_have_text("Instructions")
    expect(steps.nth(1)).to_have_text("Context")
    # A thinking row is the word alone, no preview.
    expect(steps.nth(2)).to_have_text("Thinking")
    # A divider sets Instructions and Context apart from the run's steps.
    expect(panel.get_by_role("navigation").get_by_role("separator")).to_have_count(1)
    # What the page writes itself never says "null"; the agent's own words are shown as they are.
    expect(panel.get_by_role("banner")).to_have_count(1)
    expect(panel.get_by_role("banner")).not_to_contain_text("null")
    expect(steps.last).to_have_text(re.compile("^Decision"))
    expect(panel.get_by_role("navigation")).not_to_contain_text("submit_decision")
    steps.last.click()
    detail = panel.get_by_role("region", name="Step detail")
    expect(detail.get_by_role("heading", level=3).first).to_contain_text("Decision")
    expect(detail.get_by_role("heading", level=3).first).not_to_contain_text("submit_decision")
    expect(detail).not_to_contain_text("null")
    expect(panel.get_by_text("Raw JSON")).to_have_count(0)


def test_nothing_mentions_a_proposed_move_the_agent_chooses_its_own(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any], names: dict[int, str]
) -> None:
    run = next(s for s in hour["stations"] if s["decision"] and s["decision"]["agent_run_id"])
    _open_hour(page, base_url)
    card = page.get_by_role("article", name=names[run["station_id"]], exact=True)
    # The page's own words, leaving out the agent's reasoning (an old run's may say "Kept").
    own = card.evaluate(
        """card => {
            const copy = card.cloneNode(true);
            copy.querySelectorAll(".reason, .report-reason").forEach(p => p.remove());
            return copy.textContent;
        }"""
    )
    assert not re.search("propos|Changed|Kept", own, re.IGNORECASE), own
    card.get_by_role("button", name=re.compile("^View trace of ")).click()
    panel = page.get_by_role("dialog")
    steps = panel.get_by_role("navigation", name="Steps of the run")
    steps.get_by_role("button", name=re.compile("^Decision")).click()
    detail = panel.get_by_role("region", name="Step detail")
    expect(detail.get_by_role("heading", level=3).first).to_have_text("Decision")
    for gone in ("Changed", "Code proposed", "Code's proposal", "proposed move"):
        expect(panel.get_by_text(gone)).to_have_count(0)


def _runs(page: playwright.sync_api.Page, base_url: str, label: str = SET) -> Any:
    """Each run of a set, hour by hour: its clock, its station's hour and its trace."""
    overview = page.request.get(f"{base_url}/api/sources/development/overview").json()
    run_set = next(s for s in overview["run_sets"] if s["label"] == label)
    for mark in run_set["hours"]:
        hour = page.request.get(
            f"{base_url}/api/sources/development/hours/{mark['clock']}?label={label}"
        ).json()
        for station in hour["stations"]:
            if station["decision"] and station["decision"]["agent_run_id"]:
                run = station["decision"]["agent_run_id"]
                trace = page.request.get(f"{base_url}/api/sources/development/runs/{run}").json()
                yield mark["clock"], station, trace


def test_a_refused_answer_reads_like_the_final_one_under_its_refusal(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    # The test set has no refused answer; the newest set holding one is used instead.
    overview = page.request.get(f"{base_url}/api/sources/development/overview").json()
    clock, trace, call, label = next(
        (clock, trace, call, run_set["label"])
        for run_set in overview["run_sets"]
        for clock, _, trace in _runs(page, base_url, run_set["label"])
        for step in trace["steps"]
        for call in step.get("tools", [])
        if call["answer"] and not call["ok"]
    )
    page.goto(
        f"{base_url}/?source=development&label={label}&hour={clock}"
        f"&run={trace['agent_run_id']}&step=call-{call['seq']}"
    )
    detail = page.get_by_role("dialog").get_by_role("region", name="Step detail")
    expect(detail.get_by_role("heading", level=3).first).to_contain_text("submit_decision, refused")
    expect(detail.get_by_text(f"Refused: {call['error']}")).to_be_visible()
    reason = "".join(p["text"] for p in call["answer"]["reason"])
    expect(detail).to_contain_text(reason[:40])
    expect(detail).not_to_contain_text("Code's proposal")
    for report in call["answer"]["reports"]:
        expect(detail.get_by_text(report["heading"], exact=True)).to_be_visible()
    if call["answer"]["note_for_next_run"]:
        expect(detail.get_by_text("Agent note for itself in the next run")).to_be_visible()
    expect(detail.get_by_text("Raw JSON")).to_have_count(0)


def test_a_station_only_an_anomaly_brought_wears_a_mark_on_card_and_map(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """Not on the hour's list, so no rank: "!" on its card and its dot, never an empty ring."""
    overview = page.request.get(f"{base_url}/api/sources/development/overview").json()
    label, clock, station = next(
        (run_set["label"], mark["clock"], station)
        for run_set in overview["run_sets"]
        for mark in run_set["hours"]
        for station in page.request.get(
            f"{base_url}/api/sources/development/hours/{mark['clock']}?label={run_set['label']}"
        ).json()["stations"]
        if station["display"] == "card" and station["rank"] is None and station["anomaly"]
    )
    name = overview_name(overview, station["station_id"])
    page.goto(f"{base_url}/?source=development&label={label}&hour={clock}")
    card = page.get_by_role("article", name=name, exact=True)
    expect(card.get_by_text("!", exact=True)).to_be_visible()
    dot = page.get_by_role("img", name="Map of the ten stations in Paris").get_by_text(
        "!", exact=True
    )
    expect(dot).to_have_count(1)
    # The "!" sits in a red circle, whatever the move's direction.
    rim = dot.evaluate("mark => getComputedStyle(mark.previousElementSibling).fill")
    assert rim == "rgb(230, 34, 34)"


def test_the_map_key_reads_as_one_list_with_a_sample_of_each_marker(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    _open_hour(page, base_url)
    key = page.get_by_role("list", name="Map key")
    expect(key.get_by_role("listitem")).to_have_text(
        ["Add bikes", "Remove bikes", "1Urgency rank", "!Abnormal trips"]
    )
    # The page names no map data source anywhere.
    expect(page.get_by_text(re.compile("Map data|ODbL"))).to_have_count(0)


def _call_view(where: playwright.sync_api.Locator) -> dict[str, Any]:
    """What a query step shows: its name, figures, objective, query and table, as text."""
    title = where.get_by_role("heading", name=re.compile("^query_data"))
    expect(title).to_have_count(1)
    return {
        "name": title.get_by_text(re.compile("^query_data")).inner_text(),
        "figures": title.get_by_text(re.compile(r"\d+ rows?")).inner_text(),
        "objective": where.get_by_role("paragraph").first.inner_text(),
        "query": where.get_by_role("code").inner_text(),
        "table": where.get_by_role("table").inner_text(),
        "raw": where.get_by_text("Raw JSON").count(),
        "explained": where.get_by_text(
            re.compile("as the model wrote it|query_as_run", re.IGNORECASE)
        ).count(),
    }


def overview_name(overview: dict[str, Any], station_id: int) -> str:
    """A station's name, from the overview."""
    return next(s["name"] for s in overview["stations"] if s["station_id"] == station_id)


def test_a_shared_link_reopens_the_same_step_and_arrows_walk_the_stations_runs(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any]
) -> None:
    run = next(s for s in hour["stations"] if s["decision"] and s["decision"]["agent_run_id"])
    run_id = run["decision"]["agent_run_id"]
    trace = page.request.get(f"{base_url}/api/sources/development/runs/{run_id}").json()
    page.goto(f"{base_url}/{PAGE}&hour={HOUR}&run={run_id}&step=answer")
    panel = page.get_by_role("dialog")
    detail = panel.get_by_role("region", name="Step detail")
    expect(detail.get_by_role("heading", level=3).first).to_have_text(re.compile("^Decision"))
    later = trace["next_run"] or trace["previous_run"]
    assert later, "the test station needs a run in another hour"
    page.keyboard.press("ArrowRight" if trace["next_run"] else "ArrowLeft")
    expect(page).to_have_url(re.compile(f"run={later}"))
    expect(page).to_have_url(re.compile("step=answer"))
    expect(detail.get_by_role("heading", level=3).first).to_have_text(re.compile("^Decision"))


def test_the_live_source_says_plainly_when_it_cannot_be_read(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    page.goto(f"{base_url}/?source=live")
    expect(page.get_by_role("status")).to_contain_text(
        re.compile(
            "live runs (aren't set up here|have no agent tables yet|right now)", re.IGNORECASE
        )
    )


def test_each_step_sits_at_one_level_with_its_full_objective(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    clock, _, trace = next(
        (clock, station, trace)
        for clock, station, trace in _runs(page, base_url)
        if sum(c["tool"] == "query_data" for s in trace["steps"] for c in s.get("tools", [])) > 1
    )
    page.goto(f"{base_url}/{PAGE}&hour={clock}&run={trace['agent_run_id']}")
    steps = page.get_by_role("navigation", name="Steps of the run")
    expect(steps.get_by_role("button", name="Thinking", exact=True).first).to_be_visible()
    # A tool call's name starts where "Thinking" does: one level, no indent. Measured in
    # one frame, since the panel slides in.
    starts = steps.evaluate(
        """nav => ["turn", "call"].map(kind => nav
            .querySelector(`button[data-kind="${kind}"] .step-name`)
            .getBoundingClientRect().left)"""
    )
    assert starts[0] == starts[1]
    calls = [c for s in trace["steps"] for c in s.get("tools", []) if c["objective"]]
    for c in calls:
        objective = steps.get_by_text(c["objective"], exact=True)
        expect(objective).to_be_visible()
        # Wrapped over as many lines as it needs, never cut short.
        assert objective.evaluate("e => e.scrollWidth <= e.clientWidth")
    first = next(c for c in calls if c["tool"] == "query_data" and c["row_count"])
    steps.get_by_role("button").filter(has_text=first["objective"]).first.click()
    view = _call_view(page.get_by_role("region", name="Step detail"))
    assert (view["raw"], view["explained"]) == (0, 0)
    # One version only: the query as the model wrote it.
    assert view["query"].strip() == first["arguments"]["query"].strip()


def test_the_note_for_the_next_run_comes_after_the_cited_calls(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    # The test set's prompt left no notes; the newest set holding one is used instead.
    overview = page.request.get(f"{base_url}/api/sources/development/overview").json()
    clock, trace, label = next(
        (clock, trace, run_set["label"])
        for run_set in overview["run_sets"]
        for clock, _, trace in _runs(page, base_url, run_set["label"])
        if trace["note_for_next_run"]
        and trace["decision"]
        and any(p["citations"] for p in trace["decision"]["reason"])
    )
    page.goto(
        f"{base_url}/?source=development&label={label}&hour={clock}"
        f"&run={trace['agent_run_id']}&step=answer"
    )
    detail = page.get_by_role("region", name="Step detail")
    cited = detail.get_by_role("region", name="Cited tool calls")
    note = detail.get_by_role("region", name="Agent note for itself in the next run")
    expect(note).to_be_visible()
    # A section of its own, headed like the decision.
    expect(note.get_by_role("heading", level=3)).to_have_text(
        "Agent note for itself in the next run"
    )
    below = note.bounding_box()
    above = cited.bounding_box()
    assert below
    assert above
    assert below["y"] >= above["y"] + above["height"]


def test_the_context_shows_the_note_the_run_was_given(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    overview = page.request.get(f"{base_url}/api/sources/development/overview").json()
    clock, trace, label = next(
        (clock, trace, run_set["label"])
        for run_set in overview["run_sets"]
        for clock, _, trace in _runs(page, base_url, run_set["label"])
        if trace["given_note"]
    )
    page.goto(
        f"{base_url}/?source=development&label={label}&hour={clock}"
        f"&run={trace['agent_run_id']}&step=context"
    )
    detail = page.get_by_role("region", name="Step detail")
    note = trace["given_note"]
    # It comes last, under its own heading, and no longer inside "Earlier answers".
    last = detail.get_by_role("heading", level=2).last
    expect(last).to_have_text(re.compile(r"^Your note to yourself from your previous run, at "))
    expect(last).to_contain_text(note["written"].split(" ")[-1])
    expect(detail).to_contain_text(note["text"].split("\n")[0][:60])
    expect(detail).not_to_contain_text(f"Your note from {note['written']}")


PARIS = zoneinfo.ZoneInfo("Europe/Paris")


def _paris_hour(clock: str) -> str:
    """A UTC clock from the API as the hour in Paris, "09:00"."""
    return datetime.datetime.fromisoformat(clock).astimezone(PARIS).strftime("%H:%M")


def _trace_where(page: playwright.sync_api.Page, base_url: str, found: Any) -> Any:
    """The first run of any set for which `found(trace)` gives a value: (url, trace, value)."""
    overview = page.request.get(f"{base_url}/api/sources/development/overview").json()
    for run_set in overview["run_sets"]:
        for clock, _, trace in _runs(page, base_url, run_set["label"]):
            value = found(trace)
            if value is not None:
                url = (
                    f"{base_url}/?source=development&label={run_set['label']}&hour={clock}"
                    f"&run={trace['agent_run_id']}"
                )
                return url, trace, value
    pytest.fail("no run in the development data has what this test needs")


def _calls(trace: dict[str, Any]) -> list[dict[str, Any]]:
    return [call for step in trace["steps"] for call in step.get("tools", [])]


def test_step_labels_are_chips_and_tool_names_are_not_monospace(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    def search(trace: dict[str, Any]) -> Any:
        return next(
            (c for c in _calls(trace) if c["tool"] == "web_search" and len(c["result_ids"]) > 1),
            None,
        )

    url, _, call = _trace_where(page, base_url, search)
    page.goto(url)
    steps = page.get_by_role("navigation", name="Steps of the run")
    expect(steps).not_to_contain_text("[")
    chip = f"{call['result_ids'][0]}\u2013{call['result_ids'][-1]}"
    row = steps.get_by_role("button").filter(has_text=call["objective"]).first
    expect(row.get_by_text(chip, exact=True)).to_be_visible()
    name = row.get_by_text("web_search", exact=True)
    font = name.evaluate("e => getComputedStyle(e).fontFamily")
    assert "mono" not in font.lower()
    assert "menlo" not in font.lower()
    row.click()
    title = page.get_by_role("region", name="Step detail").get_by_role("heading", level=3).first
    font = title.get_by_text("web_search", exact=True).evaluate(
        "e => getComputedStyle(e).fontFamily"
    )
    assert "mono" not in font.lower()


# (milliseconds, as it reads): tenths of a second rounded up, and whole seconds
# rounded up past a minute, so no timing ever reads shorter than it took.
TIMINGS = (
    (55, "0.1s"),
    (1_201, "1.3s"),
    (1_230, "1.3s"),
    (59_901, "1 min 00s"),
    (61_001, "1 min 02s"),
)


def test_timings_read_in_seconds_rounded_up(page: playwright.sync_api.Page, base_url: str) -> None:
    url, trace, _ = _trace_where(page, base_url, lambda t: len(_calls(t)) >= len(TIMINGS) or None)

    def timed(route: playwright.sync_api.Route) -> None:
        body = route.fetch().json()
        calls = [c for step in body["steps"] for c in step.get("tools", [])]
        for index, (call, (ms, _)) in enumerate(zip(calls, TIMINGS, strict=False)):
            call.update(duration_ms=ms, objective=f"Timed call {index}")
        route.fulfill(json=body)

    page.route(f"**/api/sources/development/runs/{trace['agent_run_id']}", timed)
    page.goto(url)
    steps = page.get_by_role("navigation", name="Steps of the run")
    for index, (_, shown) in enumerate(TIMINGS):
        row = steps.get_by_role("button").filter(has_text=f"Timed call {index}")
        expect(row).to_contain_text(shown)
    expect(steps).not_to_contain_text(re.compile(r"\d ms\b|0\.0s|60\.0s|60s"))


def test_result_tables_round_align_and_mark_empty_cells(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    def table(trace: dict[str, Any]) -> Any:
        for c in _calls(trace):
            rows = (c["result"] or {}).get("rows") if isinstance(c["result"], dict) else None
            cells = [v for row in rows or [] for v in row]
            long = any(isinstance(v, float) and len(repr(v).split(".")[-1]) > 2 for v in cells)
            if long and None in cells and c["row_count"] <= 25:
                return c
        return None

    url, _, call = _trace_where(page, base_url, table)
    page.goto(f"{url}&step=call-{call['seq']}")
    grid = page.get_by_role("region", name="Step detail").get_by_role("table")
    expect(grid.get_by_role("cell").first).to_be_visible()
    texts = grid.get_by_role("cell").all_inner_texts()
    assert not [t for t in texts if re.fullmatch(r"-?\d+\.\d{3,}", t)]
    # An empty value is a quiet dash, never a blank gap.
    assert "" not in texts
    assert "\u2014" in texts
    column = next(
        i
        for i, _ in enumerate(call["result"]["columns"])
        if all(isinstance(row[i], (int, float)) for row in call["result"]["rows"])
    )
    cell = grid.get_by_role("row").nth(1).get_by_role("cell").nth(column)
    assert cell.evaluate("e => getComputedStyle(e).textAlign") == "right"


def test_a_chip_sits_tight_against_the_punctuation_after_it(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    def tight(trace: dict[str, Any]) -> Any:
        passages = trace["note_for_next_run"] + ((trace["decision"] or {}).get("reason") or [])
        return next(
            (
                i
                for i, p in enumerate(passages[:-1])
                if p["citations"] and passages[i + 1]["text"][:1] in ";.,"
            ),
            None,
        )

    url, _, _ = _trace_where(page, base_url, tight)
    page.goto(f"{url}&step=answer")
    expect(page.get_by_role("region", name="Step detail")).to_be_visible()
    gaps = page.get_by_role("region", name="Step detail").evaluate(
        """detail => [...detail.querySelectorAll(".nb")].flatMap(tie => {
            // A tie holds the word before its chips, the chips, then the punctuation.
            // The badges themselves: a judged one is a button, an unjudged one holds links.
            const chips = tie.querySelectorAll(".cite");
            const first = tie.firstChild, last = tie.lastChild;
            if (!chips.length || first.nodeType !== 3 || last.nodeType !== 3
                || !";.,".includes(last.textContent[0]))
                return [];
            const box = (node, start) => {
                const range = document.createRange();
                range.setStart(node, start); range.setEnd(node, start + 1);
                return range.getBoundingClientRect();
            };
            const word = box(first, first.length - 1), stop = box(last, 0);
            const a = chips[0].getBoundingClientRect(), z = chips[chips.length - 1].getBoundingClientRect();
            return [[a.left - word.right, stop.left - z.right, stop.top - word.top]];
        })"""
    )
    assert gaps
    for before, after, drop in gaps:
        # A word space before the chip; the punctuation after it sits tight.
        assert before >= 3
        assert after <= 2
        # Word, chips and punctuation share one line.
        assert abs(drop) < 4


def test_the_trace_header_names_the_hours_the_arrows_go_to(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    def both(trace: dict[str, Any]) -> Any:
        return (
            (trace["previous_run"], trace["next_run"])
            if trace["previous_run"] and trace["next_run"]
            else None
        )

    url, _, (before, after) = _trace_where(page, base_url, both)
    page.goto(url)
    panel = page.get_by_role("dialog")
    expect(panel.get_by_role("heading", level=2)).to_be_visible()
    expect(panel.get_by_role("banner")).not_to_contain_text("in Paris")
    expect(panel.get_by_text("Same station", exact=True)).to_have_count(0)
    for run, arrow in ((before, "previous"), (after, "next")):
        clock = page.request.get(f"{base_url}/api/sources/development/runs/{run}").json()["clock"]
        # The visible hour is part of the button's name, for screen readers too.
        name = re.compile(f"{arrow} run.*{_paris_hour(clock)}", re.IGNORECASE)
        expect(panel.get_by_role("button", name=name)).to_be_enabled()


def test_an_arrow_with_no_run_to_go_to_is_dimmed_and_names_no_hour(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    url, _, _ = _trace_where(
        page, base_url, lambda t: True if t["previous_run"] is None and t["next_run"] else None
    )
    page.goto(url)
    panel = page.get_by_role("dialog")
    arrow = panel.get_by_role("button", name=re.compile("previous run", re.IGNORECASE))
    expect(arrow).to_be_disabled()
    expect(arrow).not_to_contain_text(re.compile(r"\d:\d\d"))
    assert float(arrow.evaluate("e => getComputedStyle(e).opacity")) < 0.5


def _tone_colour(page: playwright.sync_api.Page, name: str) -> str:
    """A colour token of the page, as the browser computes it."""
    return page.evaluate(
        """name => {
            const probe = document.createElement("span");
            probe.style.color = `var(--${name})`;
            document.body.append(probe);
            const colour = getComputedStyle(probe).color;
            probe.remove();
            return colour;
        }""",
        name,
    )


@pytest.mark.parametrize(
    ("direction", "tone"), [("add_bikes", "add"), ("remove_bikes", "remove"), (None, "ink-soft")]
)
def test_the_decision_stands_out_in_the_step_list_with_its_move(
    page: playwright.sync_api.Page, base_url: str, direction: str | None, tone: str
) -> None:
    def moved(trace: dict[str, Any]) -> Any:
        move = (trace["decision"] or {}).get("move") or {}
        if direction is None:
            return (
                move if move and (move["direction"] is None or not move["bikes_needed"]) else None
            )
        return move if move.get("bikes_needed") and move.get("direction") == direction else None

    url, _, move = _trace_where(page, base_url, moved)
    page.goto(url)
    steps = page.get_by_role("navigation", name="Steps of the run")
    decision = steps.get_by_role("button", name=re.compile("^Decision"))
    if direction is None:
        shown = decision.get_by_text("No move needed", exact=True)
    else:
        verb = "Add" if direction == "add_bikes" else "Remove"
        shown = decision.get_by_text(re.compile(f"^{verb} {move['bikes_needed']} bikes? "))
    expect(shown).to_be_visible()
    # The move is in the serif, in its tone's colour; no move is the quiet ink.
    look = shown.evaluate("e => [getComputedStyle(e).fontFamily, getComputedStyle(e).color]")
    assert "Fraunces" in look[0]
    assert look[1] == _tone_colour(page, tone)
    title = decision.get_by_text("Decision", exact=True)
    assert "Fraunces" in title.evaluate("e => getComputedStyle(e).fontFamily")
    sizes = [
        float(e.evaluate("e => parseFloat(getComputedStyle(e).fontSize)"))
        for e in (title, steps.get_by_text("Thinking", exact=True).first)
    ]
    assert sizes[0] > sizes[1] * 1.2
    # Set apart from the steps above it: a rule, with space on both sides of it.
    apart = decision.evaluate(
        """button => {
            const item = getComputedStyle(button.closest("li"));
            return [item.borderTopWidth, item.marginTop, item.paddingTop].map(parseFloat);
        }"""
    )
    assert apart[0] >= 1
    assert apart[1] > 0
    assert apart[2] > 0


def test_the_note_for_the_next_run_is_a_section_level_with_the_decision(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    url, _, _ = _trace_where(page, base_url, lambda t: t["note_for_next_run"] or None)
    page.goto(f"{url}&step=answer")
    detail = page.get_by_role("region", name="Step detail")
    note = detail.get_by_role("region", name="Agent note for itself in the next run")
    heading = note.get_by_role("heading", level=3)
    decision = detail.get_by_role("heading", level=3).first
    expect(heading).to_be_visible()
    # Same place and size as the decision's heading: no indent, no rule beside it.
    # Measured in one frame, since the panel slides in.
    left = detail.evaluate(
        """detail => [...detail.querySelectorAll("h3")]
            .filter(h => /^(Decision|Agent note for itself in the next run)/.test(h.textContent))
            .map(h => h.getBoundingClientRect().left)"""
    )
    assert len(left) == 2
    assert left[0] == left[1]
    sizes = [h.evaluate("e => getComputedStyle(e).fontSize") for h in (decision, heading)]
    assert sizes[0] == sizes[1]
    assert note.evaluate("e => getComputedStyle(e).borderLeftWidth") == "0px"
    expect(detail.get_by_role("separator")).to_have_count(1)


def test_a_tool_the_page_does_not_know_shows_no_empty_input_or_output(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any]
) -> None:
    run = next(s for s in hour["stations"] if s["decision"] and s["decision"]["agent_run_id"])
    run_id = run["decision"]["agent_run_id"]

    def unknown(route: playwright.sync_api.Route) -> None:
        body = route.fetch().json()
        call = next(c for step in body["steps"] for c in step.get("tools", []))
        call.update(tool="read_map", ok=False, error="No such tool.", answer=None)
        route.fulfill(json=body)

    page.route(f"**/api/sources/development/runs/{run_id}", unknown)
    page.goto(f"{base_url}/{PAGE}&hour={HOUR}&run={run_id}&step=call-1")
    detail = page.get_by_role("region", name="Step detail")
    expect(detail.get_by_text("No such tool.")).to_be_visible()
    for gone in ("Input", "Output"):
        expect(detail.get_by_role("heading", name=gone)).to_have_count(0)


def test_the_day_total_sits_above_the_map_in_whole_riders(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any]
) -> None:
    # This test alone gives the hour a made-up total, so it doesn't depend on the data.
    hour["day_saves_so_far"] = 37.6
    page.route(
        re.compile(r"/api/sources/development/hours/2026-12-04T08(:|%3A)00(:|%3A)00Z"),
        lambda route: route.fulfill(json=hour),
    )
    _open_hour(page, base_url)
    expect(page.get_by_text("riders so far")).to_be_visible()
    expect(page.get_by_text("38", exact=True)).to_be_visible()
    expect(page.get_by_text("37.6")).to_have_count(0)


def test_a_click_on_a_card_shows_more_and_less_but_never_on_its_links(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    _open_hour(page, base_url)
    more = page.get_by_role("button", name="Show more")
    expect(more.first).to_be_visible()
    name = page.get_by_role("article").filter(has=more).first.get_attribute("aria-label")
    assert name
    card = page.get_by_role("article", name=name, exact=True)
    # A click on the card's text does what "Show more" does, and again for "Show less".
    card.get_by_role("heading", level=3).click()
    expect(card.get_by_role("button", name="Show less")).to_be_visible()
    card.get_by_role("heading", level=3).click()
    expect(card.get_by_role("button", name="Show more")).to_be_visible()
    # A click that ends a text selection selects; it doesn't toggle. The card first glides
    # back to its place.
    _layout(page)
    box = card.get_by_role("heading", level=3).bounding_box()
    assert box
    middle = box["y"] + box["height"] / 2
    page.mouse.move(box["x"] + 2, middle)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] - 2, middle, steps=5)
    page.mouse.up()
    assert page.evaluate("window.getSelection().toString()")
    expect(card.get_by_role("button", name="Show more")).to_be_visible()
    # "View trace" keeps its own action.
    card.get_by_role("button", name=re.compile("^View trace of ")).click()
    expect(page.get_by_role("dialog")).to_be_visible()


def test_a_failed_call_reads_input_then_its_error_as_output(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any]
) -> None:
    run = next(s for s in hour["stations"] if s["decision"] and s["decision"]["agent_run_id"])
    run_id = run["decision"]["agent_run_id"]

    def failed(route: playwright.sync_api.Route) -> None:
        body = route.fetch().json()
        call = next(c for step in body["steps"] for c in step.get("tools", []))
        call.update(
            tool="query_data",
            ok=False,
            error="Syntax error near FROM.",
            answer=None,
            arguments={"sql": "SELECT 1 FROM"},
        )
        route.fulfill(json=body)

    page.route(f"**/api/sources/development/runs/{run_id}", failed)
    page.goto(f"{base_url}/{PAGE}&hour={HOUR}&run={run_id}&step=call-1")
    detail = page.get_by_role("region", name="Step detail")
    expect(detail.get_by_text("Syntax error near FROM.")).to_be_visible()
    error = detail.get_by_text("Syntax error near FROM.")
    shown = [detail.get_by_role("heading", name=n, exact=True) for n in ("Input", "Output")]
    tops = [box["y"] for box in (h.bounding_box() for h in [*shown, error]) if box]
    assert len(tops) == 3
    assert tops == sorted(tops)
    # The failed step's name alone is rose: no bar beside it.
    steps = page.get_by_role("navigation", name="Steps of the run")
    step = steps.get_by_role("button").filter(has_text="query_data, failed").first
    expect(step).to_have_css("box-shadow", "none")


def _decided(bikes: int, reported: list[str]) -> dict:
    """What a judged run decided, as the Scores view's answer gives it."""
    move = {"direction": "add_bikes", "bikes_needed": bikes, "by_when": "now"}
    return {"move": move, "reported": reported}


def _scores_answer(**changed: object) -> dict:
    """The Scores view's answer, fixed here so a test doesn't depend on which rows exist."""
    clock = "2026-12-04T07:00:00Z"
    run = "00000000-0000-0000-0001-{:012d}".format
    decided = [
        _decided(5, ["Faulty bikes"]),
        _decided(2, []),
        _decided(3, ["Abnormal trips: Event found"]),
    ]
    sound = [
        {
            "agent_run_id": run(n),
            "clock": clock,
            "station_id": 1,
            "move": {"sound": n != 2, "reasons": f"Move reasons {n}."},
            "reports": {"sound": True, "reasons": f"Report reasons {n}."},
            "decided": decided[n],
        }
        for n in range(3)
    ]
    failed = [
        {
            "agent_run_id": f"00000000-0000-0000-0000-{n:012d}",
            "clock": clock,
            "station_id": 1,
            "text": f"Claim {n}",
            "why": None if n == 0 else "The rows say otherwise.",
        }
        for n in range(30)
    ]
    return {
        "run_kind": "replay",
        "label": SET,
        "saves": {"agent": 55.3, "days": [{"paris_day": "2026-12-04", "agent": 55.3}]},
        "updated_to": None,
        "sound": sound,
        "examples": {
            "move_sound": [run(0), run(1)],
            "move_weak": [run(2)],
            "reports_sound": [run(0), run(2), run(1)],
            "reports_weak": [],
        },
        "grounded": {"claims": 100, "supported": 70, "failed": failed},
        "forecast": {
            "days": 22,
            "first_day": "2026-11-20",
            "last_day": "2026-12-11",
            "rows": [
                {"series": s, "more_accurate": [5.2, -3.4, 12.0]}
                for s in ("bikes", "pickups", "returns")
            ],
        },
    } | changed


def test_the_scores_view_reads_as_the_mock_up_with_examples_one_click_away(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    scores = _scores_answer(updated_to="2026-12-03")
    page.route("**/api/sources/development/scores?*", lambda route: route.fulfill(json=scores))
    page.goto(f"{base_url}/{PAGE}")
    page.get_by_role("link", name="Evaluation scores").click()
    # How far the scores have come, in one quiet line by the day strip.
    expect(page.get_by_text("Scores updated to Thu 3 Dec", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Evaluation scores")).to_have_attribute(
        "aria-current", "page"
    )
    # Every figure is the chosen day's: the strip of days chooses it, with no date title.
    expect(page.get_by_role("heading", level=1)).to_have_text(["The agent", "The forecast"])
    expect(page.get_by_role("navigation", name="Days")).to_have_count(1)
    # What the agent does is told on the design tab, not here.
    expect(page.get_by_role("table", name="The live data the agent checks")).to_have_count(0)

    riders = page.get_by_role("region", name="Riders saved")
    total = riders.get_by_role("paragraph").filter(has_text="riders saved by")
    expect(total).to_have_text(
        "55riders saved by the agent\N{RIGHT SINGLE QUOTATION MARK}s moves on Fri 4 Dec"
    )
    # The agent chooses its own moves: no comparison with a calculated one.
    expect(riders.get_by_text(re.compile("Forecast alone|more riders than"))).to_have_count(0)
    # One day: no daily chart.
    expect(riders.get_by_role("heading", name="Riders saved each day")).to_have_count(0)
    expect(page.get_by_text(re.compile(r"\bcode\b", re.IGNORECASE))).to_have_count(0)

    judgement = page.get_by_role("region", name="Agent judgement")
    expect(judgement).to_contain_text("2 of 3bike move decisions have sound reasoning")
    expect(judgement).to_contain_text("3 of 3report decisions have sound reasoning")
    expect(judgement.get_by_role("list")).to_have_count(0)
    weak = judgement.get_by_role("button", name=re.compile("^1 weak reasoning"))
    weak.click()
    shown = judgement.get_by_role(
        "list", name="Examples of bike move decisions with weak reasoning"
    )
    expect(shown.get_by_role("listitem")).to_have_text(
        [re.compile(r"^Add 3 bikes now\s*Move reasons 2\.")]
    )
    expect(weak).to_have_attribute("aria-expanded", "true")
    expect(weak).to_contain_text("Hide 1 example")
    # One panel at a time for each type: the sound ones replace the weak ones.
    judgement.get_by_role("button", name=re.compile("^2 sound reasoning")).click()
    expect(shown).to_be_hidden()
    expect(
        judgement.get_by_role(
            "list", name="Examples of bike move decisions with sound reasoning"
        ).get_by_role("listitem")
    ).to_have_text(
        [
            re.compile(r"^Add 5 bikes now"),
            re.compile(r"^Add 2 bikes now"),
        ]
    )
    reports = judgement.get_by_role("button", name=re.compile("^3 sound reasoning"))
    reports.click()
    expect(
        judgement.get_by_role(
            "list", name="Examples of report decisions with sound reasoning"
        ).get_by_role("listitem")
    ).to_have_text(
        [
            re.compile(r"^Reported “Faulty bikes”\s*Report reasons 0\."),
            re.compile(r"^Reported “Abnormal trips: event found”"),
            re.compile(r"^Reported nothing"),
        ]
    )
    # No weak report decisions: plain words, not a link.
    expect(judgement.get_by_role("button", name=re.compile("^0 weak"))).to_have_count(0)
    expect(judgement.get_by_text("0 weak reasoning")).to_be_visible()
    # Each example opens the run's trace.
    judgement.get_by_role("link").first.click()
    expect(page).to_have_url(re.compile(r"run=00000000-0000-0000-0001-000000000000&step=answer"))
    page.go_back()

    grounded = page.get_by_role("region", name="Groundedness")
    expect(
        grounded.get_by_text(re.compile(r"^70%\s*of claims are backed by their source$"))
    ).to_be_visible()
    expect(grounded.get_by_text("70 backed", exact=True)).to_be_visible()
    expect(grounded.get_by_text("30 not backed", exact=True)).to_be_visible()
    # The claims not backed scroll inside a panel of fixed height, which the keyboard reaches.
    box = grounded.get_by_role("list", name="The 30 claims that are not backed")
    expect(box.get_by_role("listitem")).to_have_count(30)
    expect(box.get_by_role("listitem").first).to_contain_text("“Claim 0”No agent citation.")
    assert box.evaluate("e => e.scrollHeight > e.clientHeight && e.clientHeight <= 380")
    box.focus()
    page.keyboard.press("PageDown")
    page.wait_for_function("b => b.scrollTop > 0", arg=box.element_handle())

    accuracy = page.get_by_role("region", name="Accuracy")
    expect(
        accuracy.get_by_text(
            re.compile(
                r"^Timestral is between\s*3% less and 12% more\s*accurate than the baseline$"
            )
        )
    ).to_be_visible()
    expect(accuracy.get_by_role("row")).to_have_count(4)


def test_riders_saved_shows_the_day_s_bar_among_the_week_s_seven_days(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """A fake day below zero: no real day has one, so the scores answer is made up here."""
    days = [{"paris_day": "2026-12-08", "agent": -4.4}]
    saves = {"agent": -4.4, "days": days}
    scores = _scores_answer(saves=saves, sound=None, examples=None, grounded=None, forecast=None)
    page.route("**/api/sources/development/scores?*", lambda route: route.fulfill(json=scores))
    page.goto(f"{base_url}/?source=development&hour=2026-12-08T09:00:00Z&page=scores")
    riders = page.get_by_role("region", name="Riders saved")
    # One total, rounded once, saying what it covers.
    total = riders.get_by_role("paragraph").filter(has_text="riders saved by")
    expect(total).to_have_text(
        "\N{MINUS SIGN}4riders saved by the agent\N{RIGHT SINGLE QUOTATION MARK}s moves on Tue 8 Dec"
    )
    # No day's scores are all in yet: no "updated to" line.
    expect(page.get_by_text(re.compile("^Scores updated to"))).to_have_count(0)
    # Seven slots, the chosen day alone with a bar; it hangs below the zero line.
    week = riders.get_by_role("list").first
    expect(week.get_by_role("listitem")).to_have_count(1)
    expect(week.get_by_role("listitem")).to_have_attribute("aria-label", "Tue 8: \N{MINUS SIGN}4")
    drawn = week.evaluate(
        """w => ({
            slots: w.children.length,
            bars: [...w.querySelectorAll("li i")].map(b => {
                const r = b.getBoundingClientRect();
                return [r.top, r.bottom];
            }),
            zero: w.querySelector(".zero").getBoundingClientRect().top,
        })"""
    )
    assert drawn["slots"] == 7
    [(top, bottom)] = drawn["bars"]
    assert top >= drawn["zero"] - 1
    assert bottom > drawn["zero"] + 1


def _sound_card(page: playwright.sync_api.Page, base_url: str) -> tuple[str, str, dict[str, Any]]:
    """A card whose move the judge called sound, with its set's label and its hour."""
    overview = page.request.get(f"{base_url}/api/sources/development/overview").json()
    for run_set in overview["run_sets"]:
        for mark in run_set["hours"]:
            hour = page.request.get(
                f"{base_url}/api/sources/development/hours/{mark['clock']}?label={run_set['label']}"
            ).json()
            for station in hour["stations"]:
                verdict = station["decision"] and station["decision"]["move_verdict"]
                if verdict and verdict["sound"] and station["display"] == "card":
                    return run_set["label"], mark["clock"], station
    raise AssertionError("the sets hold no card with sound reasoning")


def _badges_on_their_lines(page: playwright.sync_api.Page, shown: str, count: int) -> None:
    """Every card clear of the others, of every dot and of the window's edges, with its
    verdict badge just after its move's last word, on that word's line and centred on it."""
    layout = _layout(page)
    assert len(layout["places"]) == count
    assert layout["problems"] == [], shown
    lines = page.evaluate(
        """() => [...document.querySelectorAll(".float")].map((f) => {
            const card = f.getBoundingClientRect();
            const last = document.createRange();
            last.selectNodeContents(f.querySelector(".move-text .nb").firstChild);
            const word = last.getBoundingClientRect();
            const badge = f.querySelector(".move .sound-mark").getBoundingClientRect();
            return {
                name: f.querySelector("h3").textContent,
                inside: card.left >= 0 && card.right <= innerWidth && card.bottom <= innerHeight,
                gap: badge.left - word.right,
                offset: (badge.top + badge.bottom) / 2 - (word.top + word.bottom) / 2,
            };
        })"""
    )
    for line in lines:
        assert line["inside"], (shown, line["name"])
        assert 6 <= line["gap"] <= 10, (shown, line["name"])
        assert abs(line["offset"]) <= 1, (shown, line["name"])


@pytest.mark.parametrize(("width", "height"), [(1440, 900), (1280, 800)])
def test_each_verdict_badge_sits_just_after_its_move_in_the_busiest_hours(
    page: playwright.sync_api.Page, base_url: str, width: int, height: int
) -> None:
    """The busiest judged hours, 8 and 7 cards, on both laptop screens: each verdict badge
    sits just after its move, on the move's line, and no card covers another or a
    station's dot. A window made narrower places the cards again at their new size."""
    page.set_viewport_size({"width": width, "height": height})
    for clock, shown, count in (
        ("2026-12-10T10:00:00Z", "11:00", 7),
        ("2026-12-10T09:00:00Z", "10:00", 8),
    ):
        page.goto(f"{base_url}/?source=development&label=dev-day-2026-12-10&hour={clock}")
        expect(page.get_by_role("heading", level=1)).to_contain_text(
            f"Thursday 10 December, {shown}"
        )
        expect(page.get_by_role("button", name=re.compile("^Move: "))).to_have_count(count)
        _badges_on_their_lines(page, shown, count)
    if width == 1440:
        # The same page, made narrower without a reload, as a reader drags the window.
        page.set_viewport_size({"width": 1280, "height": 800})
        page.wait_for_function(
            # Every card inside the window, and none still gliding to its new place.
            """() => document.getAnimations().length === 0
                && [...document.querySelectorAll(".float")].every(
                    (f) => f.getBoundingClientRect().right <= innerWidth)"""
        )
        _badges_on_their_lines(page, "10:00 after a resize", 8)


def test_a_click_on_a_judged_source_badge_pins_the_judges_evaluation_with_a_way_to_the_trace(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """A click means one thing on every badge: it opens and pins the judge's box. A judged
    source badge's box holds the way into the trace, one link per source."""
    page.goto(f"{base_url}/?source=development&label=dev-day-2026-12-10&hour=2026-12-10T09:00:00Z")
    expect(page.get_by_text("Hover to see the LLM judge's evaluation")).to_be_visible()
    card = page.get_by_role("article", name="Beaubourg - Michel-le-Comte", exact=True)
    badge = card.get_by_role("button", name=re.compile(r"^Source .*Show the judge's evaluation$"))
    badge.first.click()
    box = page.get_by_role("dialog", name="The LLM judge's evaluation")
    expect(box).to_be_visible()
    expect(badge.first).to_have_attribute("aria-expanded", "true")
    expect(box).to_contain_text(re.compile("Backed|Not backed"))
    # The box starts with the claim: its name is for screen readers, not a visible title.
    expect(box).not_to_contain_text("The LLM judge's evaluation")
    # Pinned: it stays when the pointer leaves, and the card itself didn't open.
    page.mouse.move(2, 2)
    expect(box).to_be_visible()
    expect(card.get_by_role("button", name="Show more")).to_be_visible()
    page.keyboard.press("Escape")
    expect(box).to_be_hidden()
    expect(badge.first).to_be_focused()
    badge.first.click()
    box.get_by_role("link", name=re.compile(r"^See \w+ in the trace$")).first.click()
    expect(page).to_have_url(re.compile(r"step=answer.*cite=|cite=.*step=answer"))


def test_each_card_shows_the_judges_verdict_and_its_reasons_without_labels(
    page: playwright.sync_api.Page, base_url: str, names: dict[int, str]
) -> None:
    label, clock, station = _sound_card(page, base_url)

    # The sets may hold no weak verdict, so this card's is turned weak, in the browser only.
    def weak(route: playwright.sync_api.Route) -> None:
        hour = route.fetch().json()
        for other in hour["stations"]:
            if other["station_id"] == station["station_id"] and hour["clock"] == clock:
                other["decision"]["move_verdict"]["sound"] = False
        route.fulfill(json=hour)

    for planted, said, why in (
        (None, "sound agent reasoning", "The agent's reasoning is sound"),
        (weak, "weak agent reasoning", "The agent's reasoning is weak"),
    ):
        if planted is not None:
            page.route("**/api/sources/development/hours/**", planted)
        page.goto(f"{base_url}/?source=development&label={label}&hour={clock}")
        # On a card the badge is a tick or a cross: its name and its box say it in words.
        card = page.get_by_role("article", name=names[station["station_id"]])
        badge = card.get_by_role("button", name=re.compile(f"^Move: {said}"))
        expect(badge).to_have_text("")
        # Hover opens the judge's reasons; a click keeps them open, Escape closes them.
        badge.hover()
        box = page.get_by_role("dialog", name=why)
        expect(box).to_be_visible()
        expect(box).not_to_contain_text(re.compile(r"\[\s*(?:[qw]\d+|context)\b"))
        badge.click()
        page.mouse.move(2, 2)
        expect(box).to_be_visible()
        page.keyboard.press("Escape")
        expect(box).to_be_hidden()
        expect(badge).to_be_focused()
    page.unroute_all(behavior="ignoreErrors")


@pytest.mark.parametrize(
    ("width", "height"), [(1024, 600), (1152, 650), (1280, 650), (1440, 760), (1920, 950)]
)
def test_no_card_covers_another_or_the_pages_labels_at_any_laptop_or_monitor_size(
    page: playwright.sync_api.Page, base_url: str, width: int, height: int
) -> None:
    """The day's busiest hours on short windows, browser bars taken off: no card covers
    another card, the day total, the map key, the hour's notice or the headline, and none
    runs off the window; from 1152 wide none covers a station's dot either. Under 700px
    tall the key folds into a button that opens it over the map without moving a card. A
    window made smaller without a reload lays the cards out again."""
    page.set_viewport_size({"width": width, "height": height})
    clear = """() => {
        const box = (e) => e.getBoundingClientRect();
        const hit = (a, b) => !(a.right <= b.left || b.right <= a.left
            || a.bottom <= b.top || b.bottom <= a.top);
        const labels = [...document.querySelectorAll(".headline, .mapstage .hour-notice")]
            .filter((e) => box(e).height > 0);
        return [...document.querySelectorAll(".float")].flatMap((f) => {
            const r = box(f), name = f.querySelector("h3").textContent;
            return [
                ...labels.filter((l) => hit(r, box(l))).map((l) => `${name} covers ${l.className}`),
                ...(r.left < 0 || r.top < 0 || r.right > innerWidth || r.bottom > innerHeight
                    ? [`${name} runs off the window`] : []),
            ];
        });
    }"""

    def problems(dots: bool) -> list[str]:
        found = _layout(page)["problems"] + page.evaluate(clear)
        return [p for p in found if dots or not p.endswith("covers a dot")]

    for clock, shown in (
        ("2026-12-10T07:00:00Z", "08:00"),
        ("2026-12-10T09:00:00Z", "10:00"),
        ("2026-12-10T10:00:00Z", "11:00"),
    ):
        page.goto(f"{base_url}/?source=development&label=dev-day-2026-12-10&hour={clock}")
        expect(page.get_by_role("heading", level=1)).to_contain_text(
            f"Thursday 10 December, {shown}"
        )
        assert problems(dots=width >= 1152) == [], (width, shown)
    key = page.get_by_role("button", name="Legend")
    if height < 700:
        # The key starts folded; a click opens it over the map and no card moves.
        expect(page.get_by_role("list", name="Map key")).to_be_hidden()
        places = _layout(page)["places"]
        key.click()
        expect(page.get_by_role("list", name="Map key")).to_be_visible()
        assert _layout(page)["places"] == places
        key.press("Escape")
        expect(key).to_have_attribute("aria-expanded", "false")
    else:
        expect(key).to_be_hidden()
        expect(page.get_by_role("list", name="Map key")).to_be_visible()
    if width == 1920:
        # The last hour, 11:00, with the window dragged down to the smallest laptop size.
        page.set_viewport_size({"width": 1024, "height": 600})
        page.wait_for_function(
            """() => [...document.querySelectorAll(".float")].every(
                (f) => f.getBoundingClientRect().right <= innerWidth)"""
        )
        assert problems(dots=False) == [], "after a resize"


def test_an_ended_hour_says_its_scores_are_pending_until_they_come_or_a_day_passes(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """Made-up answers, in the browser only: an hour that ended an hour ago with its agent
    decisions not yet judged says so under its title, without moving the map; the line goes
    once a re-read brings the scores, and on its own once the hour ended a day ago."""
    clock = "2026-12-10T09:00:00Z"
    ended = datetime.datetime(2026, 12, 17, 3, 0, tzinfo=datetime.UTC)
    scored = {"yet": False}

    def unjudged(route: playwright.sync_api.Route) -> None:
        response = route.fetch()
        hour = response.json()
        hour["finished_at"] = ended.isoformat()
        if not scored["yet"]:
            for station in hour["stations"]:
                if station["decision"] and station["decision"]["source"] == "agent":
                    station["decision"]["move_verdict"] = None
        route.fulfill(response=response, json=hour)

    page.clock.install(time=ended + datetime.timedelta(hours=1))
    page.set_viewport_size({"width": 1440, "height": 760})
    page.route("**/api/sources/development/hours/**", unjudged)
    page.goto(f"{base_url}/?source=development&label=dev-day-2026-12-10&hour={clock}")
    pending = _headline(page).get_by_text("Evaluation scores pending")
    expect(pending).to_be_visible()
    where = "() => JSON.stringify(document.querySelector('.mapstage').getBoundingClientRect())"
    stage = page.evaluate(where)
    # The scores come: the next re-read brings them and the line goes; the map stays put.
    scored["yet"] = True
    page.clock.fast_forward("00:31")
    expect(pending).to_have_count(0)
    assert page.evaluate(where) == stage
    # Unjudged again, but the hour ended more than a day ago: nothing is pending any more.
    scored["yet"] = False
    page.reload()
    expect(pending).to_be_visible()
    page.clock.fast_forward("24:00:00")
    expect(pending).to_have_count(0)
    page.unroute_all(behavior="ignoreErrors")


def _live_week(page: playwright.sync_api.Page) -> None:
    """Fake a live week in this browser only: runs on Sun 13 at 08:00 and 09:00 and on Tue 15
    from 00:00 to 02:00, all Paris time, in one live set. No database holds these."""
    hours = [
        {"clock": clock, "state": "ok"}
        for clock in (
            "2026-12-13T07:00:00Z",
            "2026-12-13T08:00:00Z",
            "2026-12-14T23:00:00Z",
            "2026-12-15T00:00:00Z",
            "2026-12-15T01:00:00Z",
        )
    ]
    live = {
        "run_kind": "live",
        "label": None,
        "hours": hours,
        "first_clock": hours[0]["clock"],
        "last_clock": hours[-1]["clock"],
        "last_run_at": "2026-12-15T01:12:00Z",
        "station_runs": 5,
        "prompt_versions": [],
    }

    def sources(route: playwright.sync_api.Route) -> None:
        body = route.fetch().json()
        for source in body["sources"]:
            if source["name"] == "live":
                source.update(state="ready", message=None)
        route.fulfill(json=body)

    def overview(route: playwright.sync_api.Route) -> None:
        dev = route.fetch(url=route.request.url.replace("/live/", "/development/")).json()
        route.fulfill(json={**dev, "source": "live", "run_sets": [live]})

    page.route("**/api/sources", sources)
    page.route("**/api/sources/live/overview", overview)


def test_the_day_strip_opens_a_day_and_the_arrows_run_on_across_midnight(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    _live_week(page)
    page.goto(f"{base_url}/?source=development&hour=2026-12-08T21:00:00Z")
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_contain_text("Tuesday 8 December, 22:00")
    days = page.get_by_role("navigation", name="Days").get_by_role("button")
    expect(days).to_have_text([f"{d}{n}" for d, n in zip(DAY_NAMES, range(5, 12), strict=True)])
    tuesday = days.nth(3)
    expect(tuesday).to_have_attribute("aria-current", "date")
    # A day with no runs is dimmed and can't be opened.
    expect(days.nth(1)).to_be_disabled()
    # A new day keeps the time of day when it ran then.
    days.nth(5).click()
    expect(heading).to_contain_text("Thursday 10 December, 22:00")
    expect(page).not_to_have_url(re.compile("label="))
    # The scores follow the strip: the chosen day's alone.
    with page.expect_request(re.compile(r"/scores\?.*day=2026-12-10")):
        page.get_by_role("link", name="Evaluation scores").click()
    expect(days.nth(5)).to_have_attribute("aria-current", "date")
    page.get_by_role("link", name="Agent runs").click()

    # The live week, from fake answers: the newest day with runs opens on its last run.
    page.get_by_role("button", name="Live runs", exact=True).click()
    expect(heading).to_contain_text("Tuesday 15 December, 02:00")
    expect(days).to_have_text([f"{d}{n}" for d, n in zip(DAY_NAMES, range(12, 19), strict=True)])
    # A day that never ran at this time of day opens on its last run instead.
    days.nth(1).click()
    expect(heading).to_contain_text("Sunday 13 December, 09:00")
    # The arrows walk across midnight to the next day with runs, skipping Monday.
    for _ in range(14):
        page.get_by_role("button", name="Next hour").click()
    expect(heading).to_contain_text("Sunday 13 December, 23:00")
    page.get_by_role("button", name="Next hour").click()
    expect(heading).to_contain_text("Tuesday 15 December, 00:00")
    page.keyboard.press("ArrowLeft")
    expect(heading).to_contain_text("Sunday 13 December, 23:00")
    # They stop only at the week's first and last hours with runs.
    days.nth(3).click()
    expect(heading).to_contain_text("Tuesday 15 December, 02:00")
    expect(page.get_by_role("button", name="Next hour")).to_be_disabled()
    days.nth(1).click()
    page.get_by_role("button", name="Previous hour").click()
    expect(heading).to_contain_text("Sunday 13 December, 08:00")
    expect(page.get_by_role("button", name="Previous hour")).to_be_disabled()
    page.unroute_all(behavior="ignoreErrors")


DAY_NAMES = ("Sat", "Sun", "Mon", "Tue", "Wed", "Thu", "Fri")


def test_the_agent_chooses_each_move_a_failed_run_has_none_and_a_late_one_is_being_worked_on(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """Planted answers, in the browser only: a run that failed after its retries, and a
    listed station whose run hasn't answered yet."""
    clock = "2026-12-10T09:00:00Z"
    changed: dict[str, Any] = {}

    def planted(route: playwright.sync_api.Route) -> None:
        hour = route.fetch().json()
        ranked = []
        for station in hour["stations"]:
            if station["display"] == "card" and station["rank"] is not None:
                ranked.append(station)
        # Neighbouring hours are read too: only the hour on screen gets the planted runs.
        if hour["clock"] != clock:
            route.fulfill(json=hour)
            return
        hour["state"] = "running"
        hour["finished_at"] = None
        failed, waiting, shown = ranked[0], ranked[1], ranked[2]
        failed["decision"] |= {
            "source": "failed",
            "move": {"direction": None, "bikes_needed": 0, "by_when": None},
            "reason": [],
            "reports": [],
            "move_verdict": None,
            "reports_verdict": None,
        }
        waiting["decision"] = None
        changed.update(failed=failed, waiting=waiting, shown=shown)
        route.fulfill(json=hour)

    page.route("**/api/sources/development/hours/**", planted)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"{base_url}/?source=development&label=dev-day-2026-12-10&hour={clock}")
    expect(page.get_by_role("article").first).to_be_visible()
    overview = page.request.get(f"{base_url}/api/sources/development/overview").json()

    def card(key: str) -> playwright.sync_api.Locator:
        name = overview_name(overview, changed[key]["station_id"])
        return page.get_by_role("article", name=name, exact=True)

    failed = card("failed")
    expect(failed).to_contain_text("The agent's run failed, so there's no move.")
    expect(failed.get_by_text(re.compile("No move needed|bikes? (now|by)"))).to_have_count(0)
    waiting = card("waiting")
    expect(waiting).to_contain_text("The agent is working on it.")
    expect(waiting.get_by_text(re.compile("No move needed|bikes? (now|by)"))).to_have_count(0)
    # A card's mark is the station's own rank.
    rank = str(changed["shown"]["rank"])
    expect(card("shown").get_by_text(rank, exact=True)).to_be_visible()
    # With no move, their dots wear no move's colour.
    tones = page.evaluate(
        "ids => ids.map(id => document.getElementById(`dot-${id}`).dataset.tone)",
        [changed["failed"]["station_id"], changed["waiting"]["station_id"]],
    )
    assert tones == ["still", "still"]
    page.unroute_all(behavior="ignoreErrors")

    # The Design tab: the agent with or without a proposed move, from proposal.json.
    page.get_by_role("link", name="Design", exact=True).click()
    section = page.get_by_role("figure", name="Agent with or without a proposed bike move")
    expect(
        section.get_by_text(
            re.compile(
                r"^Choosing the bike move itself, the agent saves about\s*70%\s*more riders$"
            )
        )
    ).to_be_visible()
    expect(section.get_by_role("definition")).to_have_text(
        [re.compile(r"^95 of 289 riders saved$"), re.compile(r"^161 of 289 riders saved$")]
    )
    expect(section).to_contain_text("Given a proposed move, the agent kept it 110 of 110 times.")
    expect(section).to_contain_text("Final designThe agent chooses the bike move")
