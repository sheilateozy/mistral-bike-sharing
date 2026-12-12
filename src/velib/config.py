"""The collector's settings, read from the environment (or a local .env file)."""

import functools
import pathlib
import socket
import tempfile

import pydantic
import pydantic_settings


class Settings(pydantic_settings.BaseSettings):
    """Everything that differs between a laptop and the cluster.

    `database_url` has no password: the collector logs in to the database with its
    cloud identity, through a proxy on localhost. `collector_name` tells the two
    running copies apart in `fetch_log`; in Kubernetes it is the pod name.
    """

    model_config = pydantic_settings.SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    raw_bucket: str
    heartbeat_file: pathlib.Path = pydantic.Field(
        default_factory=lambda: pathlib.Path(tempfile.gettempdir()) / "velib-collector-heartbeat"
    )
    collector_name: str = pydantic.Field(default_factory=socket.gethostname)
    log_level: str = "INFO"


@functools.lru_cache
def get_settings() -> Settings:
    """The settings, read once; stops with a validation error naming any missing value."""
    return Settings()
