"""The activity page's server: the read-only API under /api, and the built page at /.

`asgi.py` builds it for `uv run fastapi dev` and `uv run fastapi run`; the
settings come from the environment's `WEB_*` variables (see `config.py`). Every
route is a GET, and every database session is read-only.
"""

import datetime
import logging
import pathlib
import uuid
from collections.abc import AsyncGenerator, Callable
from typing import Annotated, Final

import fastapi
import fastapi.responses
import sqlalchemy.exc

from velib.agent.tables import RunKind
from velib.web import reading, schemas
from velib.web.config import WebSettings, get_settings
from velib.web.sources import Sources

logger = logging.getLogger(__name__)

# The page's build output, from `npm --prefix frontend run build`.
FRONTEND_BUILD: Final = pathlib.Path(__file__).resolve().parents[3] / "frontend" / "dist"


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


@api.get("/sources")
async def list_sources(sources: SourcesDep) -> schemas.Sources:
    """The sources this server offers, and whether each can be read now."""
    return schemas.Sources(sources=[await sources.check(name) for name in sources.offered])


@api.get("/sources/{name}/overview")
async def overview(name: schemas.SourceName, sources: ReadyDep, now: NowDep) -> schemas.Overview:
    """The ten stations, and each run set with its hours."""
    async with sources.session(name) as session:
        return await reading.overview(session, name, now())


@api.get("/sources/{name}/hours/{clock}")
async def hour(
    name: schemas.SourceName,
    clock: datetime.datetime,
    sources: ReadyDep,
    label: Annotated[str | None, fastapi.Query(max_length=200)] = None,
) -> schemas.Hour:
    """One clock hour of the live set, or of replay set `label`."""
    if clock.tzinfo is None or clock != clock.replace(minute=0, second=0, microsecond=0):
        raise fastapi.HTTPException(
            fastapi.status.HTTP_422_UNPROCESSABLE_CONTENT,
            "A clock is a whole hour with its time zone, such as 2026-12-04T08:00:00Z.",
        )
    # Live shows the live set only (no label); development shows replay sets only (a label).
    if (reading.KIND_OF_SOURCE[name] == RunKind.LIVE) != (label is None):
        raise fastapi.HTTPException(fastapi.status.HTTP_404_NOT_FOUND, "No such run set here.")
    async with sources.session(name) as session:
        return await reading.hour(session, clock.astimezone(datetime.UTC), label)


@api.get("/sources/{name}/runs/{agent_run_id}")
async def run(
    name: schemas.SourceName, agent_run_id: uuid.UUID, sources: ReadyDep
) -> schemas.Trace:
    """One agent run's whole trace."""
    async with sources.session(name) as session:
        found = await reading.run(session, agent_run_id, reading.KIND_OF_SOURCE[name])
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
    app = fastapi.FastAPI(title="Agent activity")
    app.include_router(api)
    app.add_exception_handler(sqlalchemy.exc.DBAPIError, database_failed)
    if FRONTEND_BUILD.is_dir():
        app.frontend("/", directory=FRONTEND_BUILD, fallback="index.html")
    else:
        logger.warning("No page build at %s: serving the API only", FRONTEND_BUILD)
    return app
