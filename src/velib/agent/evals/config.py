"""The judges' settings, read from the environment (or a local .env file)."""

import functools

import pydantic
import pydantic_settings


class JudgeSettings(pydantic_settings.BaseSettings):
    """The Anthropic key the judges call Claude with; printing the settings shows stars.

    In the cluster it comes from the Kubernetes Secret `agent-job-keys`; locally, from
    the repo's Git-ignored .env.
    """

    model_config = pydantic_settings.SettingsConfigDict(
        env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    anthropic_api_key: pydantic.SecretStr


@functools.lru_cache
def get_judge_settings() -> JudgeSettings:
    """The settings, read once; stops with a validation error naming any missing value."""
    return JudgeSettings()
