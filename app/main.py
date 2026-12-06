"""Application entry point."""

import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from app.auth import routes as auth_routes
from app.auth.sessions import get_redis
from app.config import settings
from app.db import engine
from app.logbooks import consent as consent_routes
from app.logbooks import members as member_routes
from app.logbooks import ownership as ownership_routes
from app.logbooks import routes as logbook_routes
from app.version import get_version


logger = logging.getLogger("bitamed.errors")


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_redis()
    yield
    await engine.dispose()
    await get_redis().aclose()


app = FastAPI(
    title="bitamed",
    lifespan=lifespan,
    # No public API docs in production: the route list is a map of the system.
    docs_url=None if settings.is_production else "/docs",
    redoc_url=None,
)

app.include_router(auth_routes.router)
app.include_router(logbook_routes.router)
app.include_router(logbook_routes.invitations_router)
app.include_router(member_routes.router)
app.include_router(member_routes.accept_router)
app.include_router(consent_routes.router)
app.include_router(ownership_routes.router)


def apply_security_headers(request: Request, response: Response) -> None:
    # Shared views must never leak the token through the Referer header when
    # the doctor clicks an outbound link, and must never be indexed.
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    if request.url.path.startswith("/s/"):
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"

    if settings.is_production:
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )


@app.middleware("http")
async def request_context(request: Request, call_next):
    # An id the client can quote when something fails, and that ties the
    # response to the log line. The log line is the only place the cause is
    # recorded, so without this the two cannot be matched.
    request.state.request_id = uuid.uuid4().hex[:12]
    response = await call_next(request)
    apply_security_headers(request, response)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception):
    # Never let a stack trace or a database error message reach the client:
    # they leak schema details, and here the schema describes medical records.
    #
    # The cause goes to the log instead. Method and path only: no query
    # string, no body, no headers, because any of them can carry clinical data
    # and CLAUDE.md forbids writing it to logs. Database parameters are
    # stripped from SQLAlchemy messages by the engine (hide_parameters).
    request_id = getattr(request.state, "request_id", None) or uuid.uuid4().hex[:12]
    logger.error(
        "unhandled exception request_id=%s %s %s",
        request_id,
        request.method,
        request.url.path,
        exc_info=exc,
    )
    # Handlers for Exception run in Starlette's outermost layer, outside the
    # middleware above, so this response has to carry the headers itself.
    response = JSONResponse(
        status_code=500,
        content={"detail": "Ocurrió un error inesperado.", "request_id": request_id},
    )
    apply_security_headers(request, response)
    response.headers["X-Request-ID"] = request_id
    return response


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    return {"status": "ok", "version": get_version()}
