"""The Design tab, the system's write-up, in a real browser.

It needs no database: start the server (or Vite) and run
`uv run --project e2e_tests pytest e2e_tests/test_design_writeup.py --base-url <url>`.
"""

import playwright.sync_api

expect = playwright.sync_api.expect

PAGE = "?page=about"


def test_the_design_tab_opens_from_the_top_bar_with_the_write_up(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """Every view links to the Design tab, and it opens on the write-up's headline."""
    page.goto(f"{base_url}/?page=design")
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
    callout = page.get_by_role("article").get_by_role("complementary")
    expect(callout).to_have_count(1)
    expect(callout).to_contain_text("riders saved")


def test_every_diagram_loads(page: playwright.sync_api.Page, base_url: str) -> None:
    """The three diagrams draw: none is a broken image."""
    page.goto(f"{base_url}/{PAGE}")
    images = page.get_by_role("article").get_by_role("img")
    expect(images).to_have_count(3)
    for i in range(3):
        image = images.nth(i)
        image.scroll_into_view_if_needed()
        expect(image).to_have_js_property("complete", value=True)
        assert image.evaluate("img => img.naturalWidth") > 0


def test_a_tab_named_in_the_text_links_to_that_tab(
    page: playwright.sync_api.Page, base_url: str
) -> None:
    """A click on a tab's name in the write-up opens that tab."""
    page.goto(f"{base_url}/{PAGE}")
    page.get_by_role("article").get_by_role("link", name="Why this design").first.click()
    expect(page).to_have_url(f"{base_url}/?page=design")
    expect(page.get_by_role("heading", level=1, name="Why this design")).to_be_visible()
