"""Shared settings for the activity page's browser tests."""

import playwright.sync_api
import pytest


@pytest.fixture(autouse=True)
def short_timeout(page: playwright.sync_api.Page) -> None:
    """A test that can't find something fails in 5 seconds, not Playwright's 30."""
    page.set_default_timeout(5_000)
