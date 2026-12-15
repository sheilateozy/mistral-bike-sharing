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
    # The picker names the set from its data, never by its internal label.
    picker = headline.get_by_role("button", name=re.compile("^Run set: Run "))
    expect(picker).to_be_visible()
    expect(picker).not_to_contain_text(SET)
    # A backtest never wears a "Live" or "Replay" label: only the switch says Live.
    expect(headline.get_by_text("Replay", exact=True)).to_have_count(0)
    expect(headline.get_by_text("Live", exact=True)).to_have_count(1)
    expect(headline.get_by_role("button", name="Live", exact=True)).to_have_count(1)


def test_the_closed_picker_names_the_days_a_set_covers(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """One day by itself; several as a span, from the first to the last."""
    sets = page.request.get(f"{base_url}/api/sources/scratch/overview").json()["run_sets"]
    several = next(s for s in sets if s["first_clock"][:10] != s["last_clock"][:10])
    page.goto(f"{base_url}/?source=scratch&label={several['label']}")
    expect(page.get_by_role("button", name=re.compile("^Run set: "))).to_have_text(
        re.compile(r"· \w{3} \d+ \w{3} to \w{3} \d+ \w{3}$")
    )
    page.goto(f"{base_url}/{PAGE}")
    expect(page.get_by_role("button", name=re.compile("^Run set: "))).to_have_text(
        re.compile(r"· Fri 4 Dec$")
    )


def _cards_by_side(page: playwright.sync_api.Page) -> dict[str, list[str]]:
    """The stations with a card in each column, top to bottom."""
    expect(page.get_by_role("article").first).to_be_visible()
    return {
        side: page.get_by_role("list", name=re.compile(f"Stations {side}"))
        .get_by_role("heading", level=3)
        .all_inner_texts()
        for side in ("west", "east")
    }


def test_each_station_keeps_its_side_and_order_from_hour_to_hour(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """Stations with nothing to do show nothing; the rest keep their column and order."""
    _open_hour(page, base_url)
    before = _cards_by_side(page)
    page.get_by_role("button", name="Next hour").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("10:00")
    after = _cards_by_side(page)
    for side, other in (("west", "east"), ("east", "west")):
        both = [name for name in before[side] if name in after[side]]
        assert [name for name in after[side] if name in both] == both
        assert not set(before[side]) & set(after[other])
    assert any(before.values())
    assert any(after.values())


def test_the_run_list_puts_the_latest_run_first_with_its_hours(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    response = page.request.get(f"{base_url}/api/sources/scratch/overview")
    sets = response.json()["run_sets"]
    newest = max((s for s in sets if s["last_run_at"]), key=lambda s: s["last_run_at"])
    page.goto(f"{base_url}/?source=scratch")
    # The newest set heads the list, each named from its data; the page opens on the
    # newest finished set of real runs, and a set still running says so.
    page.get_by_role("button", name=re.compile("^Run set: ")).click()
    choices = page.get_by_role("list", name="Run sets").get_by_role("button")
    expect(choices).to_have_count(len(sets))
    running = [any(h["state"] == "running" for h in s["hours"]) for s in sets]
    opened = next(
        i
        for i, s in enumerate(sets)
        if s["hours"] and not running[i] and s["label"] != "built-examples"
    )
    expect(choices.nth(opened)).to_have_attribute("aria-current", "true")
    for i, is_running in enumerate(running):
        expect(choices.nth(i).get_by_text("running", exact=True)).to_have_count(int(is_running))
    expect(choices.first).to_contain_text(
        re.compile(r"^(Run|Built example, run) (today|yesterday|\w+ \d+ \w+), \d\d:\d\d")
    )
    runs = newest["station_runs"]
    expect(choices.first).to_contain_text(f"{runs} station {'run' if runs == 1 else 'runs'}")
    # No raw label anywhere; every entry names the agent rules it ran under.
    texts = choices.all_inner_texts()
    assert not [label for label in (s["label"] for s in sets) if any(label in t for t in texts)]
    assert all(re.search(r"rules of \d+ \w+, v\d+", text) for text in texts)


def test_a_set_switch_never_shows_the_old_sets_hour_under_the_new_one(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    sets = page.request.get(f"{base_url}/api/sources/scratch/overview").json()["run_sets"]
    index, other = next((i, s["label"]) for i, s in enumerate(sets) if s["label"] != SET)
    _open_hour(page, base_url)
    expect(page.get_by_role("article").first).to_be_visible()
    held: list[playwright.sync_api.Route] = []
    page.route(f"**/hours/**label={other}", held.append)
    # Wait until the new set's hour is asked for and held, so it is still loading below.
    with page.expect_request(f"**/hours/**label={other}"):
        page.get_by_role("button", name=re.compile("^Run set: ")).click()
        page.get_by_role("list", name="Run sets").get_by_role("button").nth(index).click()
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
            # One heading per report: the kind, then what to do, in code's words.
            heading = card.get_by_role("listitem").get_by_text(report["heading"], exact=True)
            expect(heading.first).to_be_visible()
        # No separate "What to do" line, and nothing code wrote describes the problem.
        expect(card).not_to_contain_text("What to do")
        expect(card).not_to_contain_text("than forecast")
        expect(card).not_to_contain_text("Most urgent")


def test_reports_and_checked_anomalies_can_be_found_without_opening_anything(
    page: playwright.sync_api.Page, base_url: str, hour: dict[str, Any], names: dict[int, str]
) -> None:
    _open_hour(page, base_url)
    with_card = [s for s in hour["stations"] if s["display"] == "card"]
    checked = [s for s in hour["stations"] if s["display"] == "checked"]
    expect(page.get_by_role("article")).to_have_count(len(with_card))
    # One checked anomaly is named; several fold behind their count.
    if len(checked) == 1:
        name = names[checked[0]["station_id"]]
        expect(
            page.get_by_role("button", name=f"Anomaly checked at {name}, nothing to act on")
        ).to_be_visible()
    elif checked:
        expect(page.get_by_role("button", name=f"{len(checked)} anomalies checked")).to_be_visible()
    # A station with nothing to do shows nothing in the lists.
    expect(page.get_by_text("Nothing needed this hour")).to_have_count(0)
    # A card holding a report wears its kind by the station's name.
    for station in with_card:
        if station["decision"] and station["decision"]["reports"]:
            card = page.get_by_role("article", name=names[station["station_id"]], exact=True)
            reports = station["decision"]["reports"]
            title = reports[0]["kind"]["title"]
            # The first report's kind by the name, with a count of any others.
            if len(reports) > 1:
                expect(card.get_by_text(f"{title} +{len(reports) - 1}", exact=True)).to_be_visible()
            else:
                # Once by the name, and once on the report unless a bike count follows it.
                alone = reports[0]["faulty_bikes_count"] is None
                expect(card.get_by_text(title, exact=True)).to_have_count(1 + alone)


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
        card.get_by_role("button", name=re.compile("^View the trace")).click()
        panel = page.get_by_role("dialog")
        expect(panel.get_by_text("mistral-large-4-0")).to_be_visible()
        steps = panel.get_by_role("navigation", name="Steps of the run")
        expect(steps.get_by_text("Changed", exact=True)).to_have_count(flagged)
        steps.get_by_role("button", name=re.compile("^Final answer")).click()
        detail = panel.get_by_role("region", name="Step detail")
        expect(detail.get_by_text("Code's proposal", exact=True)).to_have_count(flagged)
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()


def _runs(page: playwright.sync_api.Page, base_url: str, label: str = SET) -> Any:
    """Each run of a set, hour by hour: its clock, its station's hour and its trace."""
    overview = page.request.get(f"{base_url}/api/sources/scratch/overview").json()
    run_set = next(s for s in overview["run_sets"] if s["label"] == label)
    for mark in run_set["hours"]:
        hour = page.request.get(
            f"{base_url}/api/sources/scratch/hours/{mark['clock']}?label={label}"
        ).json()
        for station in hour["stations"]:
            if station["decision"] and station["decision"]["agent_run_id"]:
                run = station["decision"]["agent_run_id"]
                trace = page.request.get(f"{base_url}/api/sources/scratch/runs/{run}").json()
                yield mark["clock"], station, trace


def test_a_keep_shows_codes_proposal_as_the_move_never_its_empty_answer(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """A keep is sent with an empty move by design: the move shown is code's, as saved."""
    clock, _, trace = next(
        (clock, station, trace)
        for clock, station, trace in _runs(page, base_url)
        if station["decision"]["decision"] == "keep"
        and trace["proposal"]
        and trace["proposal"]["move"]["direction"]
        and trace["proposal"]["move"]["bikes_needed"] > 0
    )
    page.goto(f"{base_url}/{PAGE}&hour={clock}&run={trace['agent_run_id']}&step=answer")
    detail = page.get_by_role("dialog").get_by_role("region", name="Step detail")
    expect(detail.get_by_role("heading", level=3)).to_contain_text("Final answer")
    expect(detail.get_by_text("Code's proposal, kept", exact=True)).to_be_visible()
    expect(detail).not_to_contain_text("No move needed")
    expect(detail).not_to_contain_text("Saved instead")
    # The hour's card shows the same saved move.
    page.keyboard.press("Escape")
    card = page.get_by_role("article").filter(has_text=trace["station_name"])
    expect(card.get_by_text("No move needed")).to_have_count(0)


def test_a_refused_answer_reads_like_the_final_one_under_its_refusal(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    # The test set has no refused answer; the newest set holding one is used instead.
    overview = page.request.get(f"{base_url}/api/sources/scratch/overview").json()
    clock, trace, call, label = next(
        (clock, trace, call, run_set["label"])
        for run_set in overview["run_sets"]
        for clock, _, trace in _runs(page, base_url, run_set["label"])
        for step in trace["steps"]
        for call in step.get("tools", [])
        if call["answer"] and not call["ok"]
    )
    page.goto(
        f"{base_url}/?source=scratch&label={label}&hour={clock}"
        f"&run={trace['agent_run_id']}&step=call-{call['seq']}"
    )
    detail = page.get_by_role("dialog").get_by_role("region", name="Step detail")
    expect(detail.get_by_role("heading", level=3)).to_contain_text("submit_decision, refused")
    expect(detail.get_by_text(f"Refused: {call['error']}")).to_be_visible()
    expect(
        detail.get_by_text(re.compile("^(Agent's answer|Code's proposal, kept|Move)$"))
    ).to_be_visible()
    if call["answer"]["note_for_next_run"]:
        expect(detail.get_by_text("Note to itself for the next run")).to_be_visible()


def test_a_station_only_an_anomaly_brought_wears_a_mark_on_card_and_map(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """Not on code's list, so no rank: "!" on its card and its dot, never an empty ring."""
    overview = page.request.get(f"{base_url}/api/sources/scratch/overview").json()
    label, clock, station = next(
        (run_set["label"], mark["clock"], station)
        for run_set in overview["run_sets"]
        for mark in run_set["hours"]
        for station in page.request.get(
            f"{base_url}/api/sources/scratch/hours/{mark['clock']}?label={run_set['label']}"
        ).json()["stations"]
        if station["display"] == "card" and station["proposal"] is None and station["anomaly"]
    )
    name = overview_name(overview, station["station_id"])
    page.goto(f"{base_url}/?source=scratch&label={label}&hour={clock}")
    card = page.get_by_role("article", name=name, exact=True)
    expect(card.get_by_text("!", exact=True)).to_be_visible()
    dot = page.get_by_role("img", name="Map of the ten stations in Paris").get_by_text(
        "!", exact=True
    )
    expect(dot).to_have_count(1)
    # The "!" sits in a red circle, whatever the move's direction.
    rim = dot.evaluate("mark => getComputedStyle(mark.previousElementSibling).fill")
    assert rim == "rgb(240, 96, 93)"


def test_the_map_key_reads_as_one_list_with_a_sample_of_each_marker(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    _open_hour(page, base_url)
    key = page.get_by_role("list", name="Map key")
    expect(key.get_by_role("listitem")).to_have_text(
        ["Add bikes", "Remove bikes", "No move needed", "1Most urgent", "!Unusual trips"]
    )
    # Where the map data comes from is only the small credit on the map, never in the key.
    expect(key).not_to_contain_text("Map data")
    expect(page.get_by_role("figure").get_by_text("Ville de Paris, ODbL")).to_be_visible()


def overview_name(overview: dict[str, Any], station_id: int) -> str:
    """A station's name, from the overview."""
    return next(s["name"] for s in overview["stations"] if s["station_id"] == station_id)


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
