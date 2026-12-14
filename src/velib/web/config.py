"""The activity page's settings, read from the environment (or a local .env file)."""

import functools

import pydantic
import pydantic_settings

from velib.web.schemas import SourceName


class WebSettings(pydantic_settings.BaseSettings):
    """Which sources the page offers, and how to reach each.

    `sources` is the switch: a hosted reviewer build sets `WEB_SOURCES=["live"]`
    and the scratch database is neither offered nor served. The URLs are
    `postgresql+psycopg://` URLs; a source with no URL shows as not configured.
    """

    model_config = pydantic_settings.SettingsConfigDict(
        env_file=".env", env_prefix="WEB_", extra="ignore"
    )

    sources: list[SourceName] = ["live"]
    scratch_database_url: pydantic.SecretStr | None = None
    live_database_url: pydantic.SecretStr | None = None


@functools.lru_cache
def get_settings() -> WebSettings:
    """The settings, read once."""
    return WebSettings()
