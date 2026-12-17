"""The activity page's server: the read-only API under /api, and the built page at /.

`asgi.py` builds it for `uv run fastapi dev` and `uv run fastapi run`; the
settings come from the environment's `WEB_*` variables (see `config.py`). Every
route is a GET, and every database session is read-only.
"""

import datetime
import logging
import os
import pathlib
import uuid
from collections.abc import AsyncGenerator, Callable
from typing import Annotated, Final

import fastapi
import fastapi.responses
import pydantic
import sqlalchemy.exc
import starlette.types

from velib.shared.run_sets import is_past
from velib.web import schemas
from velib.web import scores_view as scores_read
from velib.web.config import WebSettings, get_settings
from velib.web.databases import Sources
from velib.web.hour_view import read_hour

logger = logging.getLogger(__name__)

# The page's build output, from `npm --prefix frontend run build`. The image, which
# installs this package away from the repo, names its copy in WEB_FRONTEND_BUILD.
FRONTEND_BUILD: Final = pathlib.Path(
    os.environ.get(
        "WEB_FRONTEND_BUILD",
        pathlib.Path(__file__).resolve().parents[3] / "frontend" / "dist",
    )
)

# Sent with every response. The page is public, read-only and loads nothing from
# another site; see the OWASP HTTP Headers Cheat Sheet. Search engines are told not
# to list it (Google reads X-Robots-Tag as it reads a robots meta tag), and no
# robots.txt hides it, or they would never see that.
SECURITY_HEADERS: Final = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    # The run.app address is HTTPS only; browsers ignore this over plain HTTP.
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Robots-Tag": "noindex, nofollow",
}


class SecurityHeaders:
    """Adds `SECURITY_HEADERS` to every response, the page's files and errors included."""

    def __init__(self, app: starlette.types.ASGIApp) -> None:
        self.app = app
        self.raw = [
            (name.lower().encode(), value.encode()) for name, value in SECURITY_HEADERS.items()
        ]

    async def __call__(
        self,
        scope: starlette.types.Scope,
        receive: starlette.types.Receive,
        send: starlette.types.Send,
    ) -> None:
        """Pass the request on, and add the headers to the response's start."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message: starlette.types.Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), *self.raw]
            await send(message)

        await self.app(scope, receive, with_headers)


def get_now() -> Callable[[], datetime.datetime]:
    """The clock the page reads the time from; tests swap in a fixed one."""
    return lambda: datetime.datetime.now(datetime.UTC)


SettingsDep = Annotated[WebSettings, fastapi.Depends(get_settings, scope="lifespan")]
NowDep = Annotated[Callable[[], datetime.datetime], fastapi.Depends(get_now)]


async def open_sources(settings: SettingsDep) -> AsyncGenerator[Sources]:
    """The page's database engines, for the app's whole life."""
    sources = Sources(settings)
    try:
        yield sources
    finally:
        await sources.close()


SourcesDep = Annotated[Sources, fastapi.Depends(open_sources, scope="lifespan")]


async def ready_source(name: schemas.SourceName, sources: SourcesDep) -> Sources:
    """The sources, once source `name` is offered here and can be read now."""
    if name not in sources.offered:
        raise fastapi.HTTPException(fastapi.status.HTTP_404_NOT_FOUND, "No such source.")
    source = await sources.check(name)
    if source.state != schemas.SourceState.READY:
        raise fastapi.HTTPException(fastapi.status.HTTP_503_SERVICE_UNAVAILABLE, source.message)
    return sources


ReadyDep = Annotated[Sources, fastapi.Depends(ready_source)]
api = fastapi.APIRouter(prefix="/api")


@api.get("/health")
async def health() -> schemas.Health:
    """The server is up. It opens no database, so a slow database never restarts it."""
    return schemas.Health(status="ok")


@api.get("/sources")
async def list_sources(sources: SourcesDep) -> schemas.Sources:
    """The sources this server offers, and whether each can be read now."""
    return schemas.Sources(sources=[await sources.check(name) for name in sources.offered])


@api.get("/sources/{name}/overview")
async def overview(name: schemas.SourceName, sources: ReadyDep, now: NowDep) -> schemas.Overview:
    """The ten stations, and each run set with its hours."""
    async with sources.session(name) as session:
        return await read_hour.overview(session, name, now())


@api.get("/sources/{name}/hours/{clock}")
async def hour(
    name: schemas.SourceName,
    clock: datetime.datetime,
    sources: ReadyDep,
    label: Annotated[str | None, fastapi.Query(max_length=200)] = None,
) -> schemas.Hour:
    """One clock hour of the live week (no label), or of replay set `label`."""
    if clock.tzinfo is None or clock != clock.replace(minute=0, second=0, microsecond=0):
        raise fastapi.HTTPException(
            fastapi.status.HTTP_422_UNPROCESSABLE_CONTENT,
            "A clock is a whole hour with its time zone, such as 2026-12-04T08:00:00Z.",
        )
    _check_labels(name, [label] if label is not None else [])
    async with sources.session(name) as session:
        return await read_hour.hour(session, name, clock.astimezone(datetime.UTC), label)


def _check_labels(name: schemas.SourceName, labels: list[str]) -> None:
    """404 unless the labels fit the source: live takes none, development a set it shows.

    The live tab is one set, the week, so it is never asked by label; development never
    names a past set, which the live tab shows.
    """
    fits = not labels if name == "live" else bool(labels) and not any(map(is_past, labels))
    if not fits:
        raise fastapi.HTTPException(fastapi.status.HTTP_404_NOT_FOUND, "No such run set here.")


def _week_labels(
    name: schemas.SourceName,
    label: Annotated[
        list[Annotated[str, pydantic.StringConstraints(max_length=200)]] | None,
        fastapi.Query(max_length=31),
    ] = None,
) -> list[str]:
    """The run sets of one week: replay sets `label`, one each day, or none for the live week."""
    _check_labels(name, label or [])
    return label or []


type WeekDep = Annotated[list[str], fastapi.Depends(_week_labels)]


@api.get("/sources/{name}/scores")
async def scores(name: schemas.SourceName, sources: ReadyDep, labels: WeekDep) -> schemas.Scores:
    """The Scores view of one week, every day together."""
    async with sources.session(name) as session:
        return await scores_read.scores(session, name, labels)


@api.get("/sources/{name}/day-saves")
async def day_saves(
    name: schemas.SourceName, sources: ReadyDep, labels: WeekDep
) -> list[schemas.DaySaves]:
    """Riders saved on each scored day of one week, for the running total above the map."""
    async with sources.session(name) as session:
        return await scores_read.day_saves(session, name, labels)


@api.get("/sources/{name}/runs/{agent_run_id}")
async def run(
    name: schemas.SourceName, agent_run_id: uuid.UUID, sources: ReadyDep
) -> schemas.Trace:
    """One agent run's whole trace."""
    async with sources.session(name) as session:
        found = await read_hour.run(session, agent_run_id, name)
    if found is None:
        raise fastapi.HTTPException(fastapi.status.HTTP_404_NOT_FOUND, "No such run.")
    return found


async def database_failed(request: fastapi.Request, error: Exception) -> fastapi.responses.Response:
    """A database that fails mid-request: a plain sentence, never the error's own text.

    Registered for `sqlalchemy.exc.DBAPIError` only; Starlette types handlers by `Exception`.
    """
    cause = error.orig if isinstance(error, sqlalchemy.exc.DBAPIError) else error
    logger.warning("Database failed on %s: %s", request.url.path, type(cause).__name__)
    return fastapi.responses.JSONResponse(
        {"detail": "Can't read this database right now. Try again shortly."},
        status_code=fastapi.status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def create_app() -> fastapi.FastAPI:
    """The app: the API, plus the built page when there is one."""
    # No interactive API docs: they load scripts from another site, which the page's
    # Content-Security-Policy refuses. /openapi.json still describes the API.
    app = fastapi.FastAPI(title="Agent activity", docs_url=None, redoc_url=None)
    app.add_middleware(SecurityHeaders)
    app.include_router(api)
    app.add_exception_handler(sqlalchemy.exc.DBAPIError, database_failed)
    if FRONTEND_BUILD.is_dir():
        app.frontend("/", directory=FRONTEND_BUILD, fallback="index.html")
    else:
        logger.warning("No page build at %s: serving the API only", FRONTEND_BUILD)
    return app
