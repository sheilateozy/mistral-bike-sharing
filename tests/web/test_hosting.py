"""What the page needs to be hosted: its health path, its headers, its database parts and
its connection cap."""

import importlib.util
import pathlib
import secrets

import pydantic
import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio
import sqlalchemy.pool

from tests.support.agent_rows import SessionFactory, utc
from tests.web import scene
from tests.web.test_api import UNREACHABLE, _client, _get
from velib.web.config import WebSettings
from velib.web.databases import Sources
from velib.web.schemas import SourceName

# Written out, not read from the code under test, so that weakening either fails here.
CONNECTIONS_PER_COPY = 4
COPIES = 2  # max_instance_count in infra/web.tf
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Robots-Tag": "noindex, nofollow",
}
REPO = pathlib.Path(__file__).resolve().parents[2]

BOTH: list[SourceName] = ["development", "live"]


def _from_parts(database_url: str, sources: list[SourceName]) -> WebSettings:
    """Settings that name `database_url`'s database by its parts, with no URL of their own."""
    url = sqlalchemy.make_url(database_url)
    assert url.host
    assert url.port
    assert url.database
    assert url.username
    assert url.password
    return WebSettings(
        _env_file=None,
        sources=sources,
        database_host=url.host,
        database_port=url.port,
        database_name=url.database,
        database_user=url.username,
        database_password=pydantic.SecretStr(url.password),
    )


def _named(password: str) -> WebSettings:
    """Settings that name a made-up database by its parts, with `password`."""
    return WebSettings(
        _env_file=None,
        database_host="db.internal",
        database_name="velib",
        database_user="web",
        database_password=pydantic.SecretStr(password),
    )


def _url(settings: WebSettings, source: SourceName) -> sqlalchemy.URL:
    """The database URL `settings` give `source`, which must have one."""
    url = settings.url_of(source)
    assert url is not None
    return sqlalchemy.make_url(url.get_secret_value())


def _held(engine: sqlalchemy.ext.asyncio.AsyncEngine) -> int:
    """The most connections `engine` may hold at once."""
    pool = engine.pool
    assert isinstance(pool, sqlalchemy.pool.QueuePool)
    return pool.size() + pool._max_overflow


async def _engines_after_reading_both(settings: WebSettings) -> list[int]:
    """Read once from each week; the connection limit of each engine that made."""
    sources = Sources(settings)
    try:
        for name in sources.offered:
            async with sources.session(name) as session:
                await session.execute(sqlalchemy.text("SELECT 1"))
        return [_held(engine) for engine in sources._engines.values()]
    finally:
        await sources.close()


def test_the_health_path_answers_with_no_database() -> None:
    settings = WebSettings(_env_file=None, sources=["live"], live_database_url=UNREACHABLE)
    with _client(settings, utc(12, 4, 12)) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("path", ["/api/health", "/api/sources/nowhere/overview", "/"])
def test_every_response_carries_the_security_headers_and_noindex(path: str) -> None:
    settings = WebSettings(_env_file=None, sources=["live"], live_database_url=UNREACHABLE)
    with _client(settings, utc(12, 4, 12)) as client:
        response = client.get(path)
    for name, value in HEADERS.items():
        assert response.headers[name] == value, (path, name)
    assert "noindex" in response.headers["X-Robots-Tag"]
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


def test_the_interactive_api_docs_are_off() -> None:
    settings = WebSettings(_env_file=None, sources=["live"], live_database_url=UNREACHABLE)
    with _client(settings, utc(12, 4, 12)) as client:
        for path in ("/docs", "/redoc"):
            assert "swagger" not in client.get(path).text.lower(), path


async def test_both_weeks_read_the_database_named_by_its_parts(
    database_url: str, session_factory: SessionFactory
) -> None:
    await scene.build(session_factory)
    with _client(_from_parts(database_url, BOTH), utc(12, 4, 12, 20)) as client:
        sources = _get(client, "/api/sources")["sources"]
        assert [(s["name"], s["state"]) for s in sources] == [
            ("development", "ready"),
            ("live", "ready"),
        ]
        assert _get(client, "/api/sources/development/overview")["run_sets"]


def test_the_parts_come_all_together() -> None:
    with pytest.raises(pydantic.ValidationError, match="WEB_DATABASE_PASSWORD"):
        WebSettings(_env_file=None, database_host="h", database_name="n", database_user="u")


def test_the_password_never_shows_in_the_settings() -> None:
    password = secrets.token_urlsafe(12)
    settings = _named(password)
    assert password not in repr(settings)
    assert password not in str(settings.url_of("live"))
    built = _url(settings, "live")
    assert (built.username, built.password, built.host, built.port, built.database) == (
        "web",
        password,
        "db.internal",
        5432,
        "velib",
    )


def test_a_password_with_signs_survives_the_url() -> None:
    password = secrets.token_urlsafe(8) + "@:/?#% "
    assert _url(_named(password), "development").password == password


async def test_two_weeks_on_one_database_share_one_engine_of_four_connections(
    database_url: str,
) -> None:
    assert await _engines_after_reading_both(_from_parts(database_url, BOTH)) == [
        CONNECTIONS_PER_COPY
    ]


async def test_two_weeks_on_two_databases_split_the_four_connections(database_url: str) -> None:
    # Two URLs for the same server that differ in text are two engines, as two databases are.
    other = sqlalchemy.make_url(database_url).update_query_dict({"application_name": "other"})
    settings = WebSettings(
        _env_file=None,
        sources=BOTH,
        development_database_url=pydantic.SecretStr(database_url),
        live_database_url=pydantic.SecretStr(other.render_as_string(hide_password=False)),
    )
    held = await _engines_after_reading_both(settings)
    assert len(held) == 2
    assert sum(held) == CONNECTIONS_PER_COPY


async def test_one_week_offered_keeps_all_four_though_the_other_names_a_database(
    database_url: str,
) -> None:
    other = sqlalchemy.make_url(database_url).update_query_dict({"application_name": "other"})
    settings = WebSettings(
        _env_file=None,
        sources=["live"],
        development_database_url=pydantic.SecretStr(database_url),
        live_database_url=pydantic.SecretStr(other.render_as_string(hide_password=False)),
    )
    assert await _engines_after_reading_both(settings) == [CONNECTIONS_PER_COPY]


def test_the_database_lets_the_web_login_hold_every_copy_s_connections() -> None:
    spec = importlib.util.spec_from_file_location(
        "limit_login_connections", REPO / "scripts/logins/limit_login_connections.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.LIMITS["web"] == COPIES * CONNECTIONS_PER_COPY
    service = (REPO / "infra/web.tf").read_text()
    assert f"max_instance_count = {COPIES}" in service


def test_a_url_of_its_own_wins_over_the_parts(database_url: str) -> None:
    settings = WebSettings(
        _env_file=None,
        development_database_url=pydantic.SecretStr(database_url),
        database_host="elsewhere",
        database_name="n",
        database_user="u",
        database_password=pydantic.SecretStr(secrets.token_urlsafe(8)),
    )
    assert _url(settings, "development") == sqlalchemy.make_url(database_url)
    assert _url(settings, "live").host == "elsewhere"
