"""The activity page's settings, read from the environment (or a local .env file)."""

import functools
from typing import Self

import pydantic
import pydantic_settings
import sqlalchemy

from velib.web.schemas import SourceName


class WebSettings(pydantic_settings.BaseSettings):
    """Which sources the page offers, and how to reach each.

    `sources` is the switch: the default is the live week only, and a week left out
    is neither offered nor served. The cloud service (infra/web.tf) offers both
    weeks. A source reads the
    database its own URL names (`postgresql+psycopg://` URLs) or, with none, the
    database the `database_*` parts name. A source with neither shows as not
    configured. The two may name the same database (in the cloud both read the
    live one): each source's run kind keeps them apart.

    The parts keep the password out of any plain variable: in the cloud it comes
    from Secret Manager as `WEB_DATABASE_PASSWORD` alone.
    """

    model_config = pydantic_settings.SettingsConfigDict(
        env_file=".env", env_prefix="WEB_", extra="ignore", hide_input_in_errors=True
    )

    sources: list[SourceName] = ["live"]
    development_database_url: pydantic.SecretStr | None = None
    live_database_url: pydantic.SecretStr | None = None

    database_host: str | None = None
    database_port: int = pydantic.Field(default=5432, ge=1, le=65535)
    database_name: str | None = None
    database_user: str | None = None
    database_password: pydantic.SecretStr | None = None

    @pydantic.model_validator(mode="after")
    def _parts_all_or_none(self) -> Self:
        """The database parts come all together, or not at all."""
        parts = {
            "WEB_DATABASE_HOST": self.database_host,
            "WEB_DATABASE_NAME": self.database_name,
            "WEB_DATABASE_USER": self.database_user,
            "WEB_DATABASE_PASSWORD": self.database_password,
        }
        missing = [name for name, value in parts.items() if value is None]
        if 0 < len(missing) < len(parts):
            raise ValueError(f"The database parts come together; missing: {', '.join(missing)}")
        return self

    def url_of(self, source: SourceName) -> pydantic.SecretStr | None:
        """The database URL source `source` reads, if this server has one."""
        own = self.development_database_url if source == "development" else self.live_database_url
        if own is not None:
            return own
        if self.database_password is None:
            return None
        url = sqlalchemy.URL.create(
            "postgresql+psycopg",
            username=self.database_user,
            password=self.database_password.get_secret_value(),
            host=self.database_host,
            port=self.database_port,
            database=self.database_name,
        )
        return pydantic.SecretStr(url.render_as_string(hide_password=False))


@functools.lru_cache
def get_settings() -> WebSettings:
    """The settings, read once."""
    return WebSettings()
