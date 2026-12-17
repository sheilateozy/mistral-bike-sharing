"""The Design tab, the system's write-up, in a real browser.

It needs no database: start the server (or Vite) and run
`uv run --project e2e_tests pytest e2e_tests/test_design_writeup.py --base-url <url>`.
"""

import re

import playwright.sync_api

expect = playwright.sync_api.expect

PAGE = "?page=about"


def test_the_design_tab_opens_from_the_top_bar_with_the_write_up(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """Every view links to the Design tab, and it opens on the write-up's headline."""
    page.goto(f"{base_url}/?page=scores")
    views = page.get_by_role("navigation", name="Views")
    views.get_by_role("link", name="Design", exact=True).click()
    expect(page).to_have_url(f"{base_url}/{PAGE}")
    writeup = page.get_by_role("article")
    expect(writeup.get_by_role("heading", level=1)).to_have_text("Vélib' station agent")
    expect(writeup.get_by_role("heading", name="The problem")).to_be_visible()
    expect(views.get_by_role("link", name="Design", exact=True)).to_have_attribute(
        "aria-current", "page"
    )


def test_the_hours_tab_is_called_agent_runs(page: playwright.sync_api.Page, base_url: str) -> None:
    """The tab with each hour's runs says so; the old name is gone."""
    page.goto(f"{base_url}/{PAGE}")
    views = page.get_by_role("navigation", name="Views")
    expect(views.get_by_role("link", name="Agent runs")).to_be_visible()
    expect(views.get_by_role("link", name="Agent decisions")).to_have_count(0)


def test_riders_saved_is_set_apart_as_a_callout(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """The business metric stands out from the paragraphs around it."""
    page.goto(f"{base_url}/{PAGE}")
    callout = page.get_by_role("article").get_by_role("complementary", name="Key metric")
    expect(callout).to_have_count(1)
    expect(callout).to_contain_text("riders saved")


def test_every_diagram_loads(page: playwright.sync_api.Page, base_url: str) -> None:
    """The two diagrams draw: neither is a broken image."""
    page.goto(f"{base_url}/{PAGE}")
    images = page.get_by_role("article").get_by_role("img")
    expect(images).to_have_count(2)
    for i in range(2):
        image = images.nth(i)
        image.scroll_into_view_if_needed()
        expect(image).to_have_js_property("complete", value=True)
        assert image.evaluate("img => img.naturalWidth") > 0


def test_a_tab_named_in_the_text_opens_in_place_keeping_the_run_set(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """A tab's name in the write-up opens that tab without reloading the page, as the top
    bar does, and keeps the week and run set; its address does too, for a new browser tab."""
    page.goto(f"{base_url}/?page=about&source=development&label=dev-job-check")
    link = page.get_by_role("article").get_by_role("link", name="Evaluation scores").first
    expect(link).to_have_attribute("href", "/?page=scores&source=development&label=dev-job-check")
    page.evaluate("window.notReloaded = true")
    link.click()
    expect(page).to_have_url(f"{base_url}/?page=scores&source=development&label=dev-job-check")
    assert page.evaluate("window.notReloaded === true")


def test_a_section_link_opened_directly_lands_on_its_heading(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """A section link pasted into a new tab opens at that section, below every diagram."""
    page.goto(f"{base_url}/{PAGE}#a-design-i-tested-and-dropped")
    target = page.get_by_role("heading", level=4, name="A design I tested and dropped")
    expect(target).to_be_in_viewport()
    page.wait_for_load_state("networkidle")
    expect(target).to_be_in_viewport()


def test_a_section_link_with_an_accent_lands_on_its_heading(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """A heading id with an accent, as a browser sends it, percent-encoded."""
    page.goto(f"{base_url}/{PAGE}#focusing-on-10-of-v%C3%A9libs-1525-stations")
    expect(
        page.get_by_role("heading", level=2, name="Focusing on 10 of Vélib's 1,525 stations")
    ).to_be_in_viewport()


def test_a_broken_section_link_still_shows_the_page(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """A link cut off mid-escape, or with a stray %, opens the tab at the top."""
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"{base_url}/{PAGE}#%E0%A4%A")
    expect(page.get_by_role("heading", level=1, name="Vélib' station agent")).to_be_visible()
    assert errors == []


def test_each_diagram_keeps_its_space_before_it_loads(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """Each diagram has its size set, so text below it doesn't move as it loads."""
    page.goto(f"{base_url}/{PAGE}")
    diagrams = page.get_by_role("article").get_by_role("img")
    expect(diagrams).to_have_count(2)
    for i in range(2):
        expect(diagrams.nth(i)).to_have_attribute("width", re.compile(r"^\d+$"))
        expect(diagrams.nth(i)).to_have_attribute("height", re.compile(r"^\d+$"))


def test_a_link_to_a_section_scrolls_to_its_heading(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """Headings carry GitHub-style anchors, and a link to one lands on it."""
    page.goto(f"{base_url}/{PAGE}")
    target = page.get_by_role("heading", level=4, name="Where pick-ups and returns come from")
    expect(target).to_have_attribute("id", "where-pick-ups-and-returns-come-from")
    expect(target).not_to_be_in_viewport()
    page.get_by_role("article").get_by_role(
        "link", name="Where pick-ups and returns come from"
    ).click()
    expect(target).to_be_in_viewport()


def test_a_web_source_opens_in_a_new_tab_and_a_repo_path_is_plain_text(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """Sources on the web open beside the dashboard; a path in the repo isn't served here,
    so it reads as text, never as a link that goes nowhere."""
    page.goto(f"{base_url}/{PAGE}")
    article = page.get_by_role("article")
    links = article.get_by_role("link")
    expect(links.first).to_be_visible()
    hrefs = [(links.nth(i), links.nth(i).get_attribute("href") or "") for i in range(links.count())]
    web = [link for link, href in hrefs if href.startswith("http")]
    assert web, "the write-up cites sources on the web"
    for link in web:
        expect(link).to_have_attribute("target", "_blank")
    assert not [href for _, href in hrefs if href.startswith(("src/", "deploy/"))]
    expect(article.get_by_text("src/velib/agent/job/setup/day_stations.toml").first).to_be_visible()


def test_the_browser_tab_names_the_agent(page: playwright.sync_api.Page, base_url: str) -> None:
    """The page's title is the project's name, not the old tab's."""
    page.goto(f"{base_url}/{PAGE}")
    expect(page).to_have_title("Vélib' station agent")


def test_each_design_test_sits_in_the_write_up_beside_its_choice(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """The covariate and proposal tests are figures in the write-up; there is no separate
    tab for them, and an old link to that tab opens the write-up."""
    page.goto(f"{base_url}/?page=design")
    article = page.get_by_role("article")
    expect(article.get_by_role("heading", level=1)).to_have_text("Vélib' station agent")
    views = page.get_by_role("navigation", name="Views")
    expect(views.get_by_role("link", name="Why this design")).to_have_count(0)
    covariates = article.get_by_role("figure", name="Timestral with or without covariates")
    expect(covariates).to_contain_text("Design decision:Use covariates")
    proposal = article.get_by_role("figure", name="Agent with or without a proposed bike move")
    expect(proposal).to_contain_text("Design decision:The agent chooses the bike move itself")
    expect(proposal).to_contain_text(
        re.compile(r"The agent saves\s*70%\s*more riders when it chooses the bike move itself")
    )
    expect(proposal.get_by_role("term")).to_have_text(
        [
            "Agent chooses the bike move itself",
            "Agent given a proposed bike move, asked to keep or change it",
        ]
    )
    expect(proposal).not_to_contain_text("Each bar is")
    expect(proposal).to_contain_text("Over 110 agent runs")
    # Each sits in the section of the text that makes its choice.
    heading_before = """figure => {
        let node = figure.previousElementSibling;
        while (node && !/^H[234]$/.test(node.tagName)) node = node.previousElementSibling;
        return node?.id;
    }"""
    assert covariates.evaluate(heading_before) == "what-the-covariates-add"
    # The proposal test is a side note in its own box, right after Citations.
    box = article.get_by_role("complementary", name="Side note")
    expect(box).to_have_count(1)
    expect(box.get_by_role("heading", level=4)).to_have_text("A design I tested and dropped")
    expect(box.get_by_role("figure")).to_have_count(1)
    expect(box).to_contain_text("over 95% of runs")
    assert box.evaluate(heading_before) == "citations"


def test_the_contents_open_from_a_button_and_jump_to_a_section(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """The contents stay hidden until asked for; a link in them lands on its section and
    puts them away again."""
    page.goto(f"{base_url}/{PAGE}")
    contents = page.get_by_role("navigation", name="Contents")
    expect(contents).to_be_hidden()
    page.get_by_role("button", name="Contents").click()
    expect(contents).to_be_visible()
    expect(contents.get_by_role("link", name="The problem", exact=True)).to_be_visible()
    expect(
        contents.get_by_role("link", name="Step 2: Code decides which stations the agent looks at")
    ).to_be_visible()
    target = page.get_by_role("heading", level=3, name="Step 3: The agent runs")
    expect(target).not_to_be_in_viewport()
    contents.get_by_role("link", name="Step 3: The agent runs").click()
    expect(target).to_be_in_viewport()
    expect(contents).to_be_hidden()
    page.get_by_role("button", name="Contents").click()
    page.keyboard.press("Escape")
    expect(contents).to_be_hidden()
