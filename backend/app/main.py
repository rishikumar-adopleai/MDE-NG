import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.api import audit, auth, cases, health, intake, reports, stages, workspace
from app.core.config import settings
from app.core.database import Base, engine
from app.security.authentication_events import auth_event, configure_security_logging
from app.security.errors import database_error, http_error, validation_error
from app.security.middleware import RequestSecurityMiddleware
from app.security.rate_limiter import RateLimiter
from app.security.request_context import MultipartLogFilter
from app.services.accounts import AccountMigrationRequired, initialize_accounts
from app.services.intake_store import process_next_job


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if settings.app_env != "dev":
        yield
        return
    try:
        initialize_accounts()
    except AccountMigrationRequired:
        # Keep health/runtime available while all account access remains closed.
        auth_event(
            "authentication_configuration_error", "account_migration_required", outcome="failure"
        )
        yield
        return

    if engine.dialect.name == "sqlite":
        from sqlalchemy import inspect

        from app.security.audit.storage import LEDGER_TABLES

        with engine.begin() as connection:
            existing = inspect(connection).has_table("workspace_snapshots")
            tables = [table for table in Base.metadata.sorted_tables
                      if not existing or table not in LEDGER_TABLES]
            Base.metadata.create_all(connection, tables=tables)

    stopped = asyncio.Event()
    worker = asyncio.create_task(run_intake_worker(stopped))
    try:
        yield
    finally:
        stopped.set()
        await worker


async def run_intake_worker(stopped: asyncio.Event) -> None:
    logger = logging.getLogger(__name__)
    while not stopped.is_set():
        try:
            if await asyncio.to_thread(process_next_job):
                continue
        except Exception as exc:
            logger.error("Intake worker could not process a job (%s).", type(exc).__name__)
        try:
            await asyncio.wait_for(stopped.wait(), timeout=1)
        except TimeoutError:
            continue


def create_app() -> FastAPI:
    configure_security_logging()
    docs = settings.app_env == "dev" and settings.dev_api_docs
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="MDE-NG workspace API with a local development workflow.",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
        swagger_ui_oauth2_redirect_url="/docs/oauth2-redirect" if docs else None,
    )
    routers = (
        health.router,
        audit.router,
        auth.router,
        workspace.router,
        reports.router,
        cases.router,
        intake.router,
        stages.router,
    )
    for router in routers:
        app.include_router(router, prefix="/api")
    routes = tuple(
        route for router in routers for route in router.routes if isinstance(route, APIRoute)
    )
    app.state.request_limiter = RateLimiter(settings.rate_bucket_capacity)
    app.add_middleware(
        RequestSecurityMiddleware, config=settings, routes=routes, limiter=app.state.request_limiter
    )
    app.add_exception_handler(HTTPException, http_error)
    app.add_exception_handler(SQLAlchemyError, database_error)
    app.add_exception_handler(RequestValidationError, validation_error)

    @app.get("/", include_in_schema=False)
    def root() -> dict[str, str]:
        response = {"service": settings.app_name, "mode": settings.app_env}
        if docs:
            response["docs"] = "/docs"
        return response

    return app


# Uvicorn's default access record contains the raw path and query string.
logging.getLogger("uvicorn.access").disabled = True
for transport_logger in ("httpx", "httpcore", "sqlalchemy.engine"):
    logging.getLogger(transport_logger).setLevel(logging.WARNING)
# Multipart diagnostics can print bytes supplied in a malformed request.
for parser_logger in ("python_multipart.multipart", "multipart.multipart"):
    logging.getLogger(parser_logger).addFilter(MultipartLogFilter())
app = create_app()
