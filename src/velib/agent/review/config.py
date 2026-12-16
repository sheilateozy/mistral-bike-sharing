"""The review's settings, read from the environment (or a local .env file)."""

import functools

import pydantic
import pydantic_settings


class ReviewSettings(pydantic_settings.BaseSettings):
    """What the review needs to reach the model, the search service and the database.

    `llm_database_url` is the login the model's own SQL runs under. It is a
    setting of its own so that production can give it a read-only login, apart
    from the login the rest of the program writes with. All three are secrets:
    printing the settings shows stars.
    """

    model_config = pydantic_settings.SettingsConfigDict(
        env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    mistral_api_key: pydantic.SecretStr
    exa_api_key: pydantic.SecretStr
    llm_database_url: pydantic.SecretStr


@functools.lru_cache
def get_review_settings() -> ReviewSettings:
    """The settings, read once; stops with a validation error naming any missing value."""
    return ReviewSettings()
