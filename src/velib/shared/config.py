"""The collector's settings, read from the environment (or a local .env file)."""

import functools
import pathlib
import socket
import tempfile
from typing import Literal

import pydantic
import pydantic_settings


class DatabaseSettings(pydantic_settings.BaseSettings):
    """Only the database URL: all that migrations need, so CI can run them with nothing else set.

    `database_url` has no password: the collector logs in to the database with its
    cloud identity, through a proxy on localhost.
    """

    model_config = pydantic_settings.SettingsConfigDict(
        env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    database_url: str


class Settings(DatabaseSettings):
    """Everything that differs between a laptop and the cluster.

    `collector_name` tells the two running copies apart in `fetch_log`; in
    Kubernetes it is the pod name.
    """

    raw_bucket: str
    heartbeat_file: pathlib.Path = pydantic.Field(
        default_factory=lambda: pathlib.Path(tempfile.gettempdir()) / "velib-collector-heartbeat"
    )
    collector_name: str = pydantic.Field(default_factory=socket.gethostname)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"


@functools.lru_cache
def get_settings() -> Settings:
    """The settings, read once; stops with a validation error naming any missing value."""
    return Settings()
