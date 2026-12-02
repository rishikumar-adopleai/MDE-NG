from collections.abc import Callable, Generator
from time import sleep

from sqlalchemy import create_engine, event, make_url
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import Settings, settings


class Base(DeclarativeBase):
    pass


def create_database_engine(config: Settings, *, migration: bool = False) -> Engine:
    url = make_url(config.database_url)
    options = {"hide_parameters": True, "echo": False}
    if migration:
        options["poolclass"] = NullPool
    elif url.get_backend_name() != "sqlite" or url.database not in (None, "", ":memory:"):
        options.update(
            pool_size=config.db_pool_size,
            max_overflow=config.db_max_overflow,
            pool_timeout=config.db_pool_timeout_seconds,
            pool_recycle=config.db_pool_recycle_seconds,
            pool_pre_ping=True,
            pool_reset_on_return="rollback",
        )
    if url.get_backend_name() == "postgresql":
        statement_limit = (
            config.db_migration_statement_timeout_ms if migration else config.db_statement_timeout_ms
        )
        options["connect_args"] = {
            "sslmode": "verify-full",
            "connect_timeout": config.db_connect_timeout_seconds,
            "options": (
                f"-c statement_timeout={statement_limit} "
                f"-c lock_timeout={config.db_lock_timeout_ms} "
                f"-c idle_in_transaction_session_timeout={config.db_idle_transaction_timeout_ms} "
                "-c timezone=UTC"
            ),
        }
    instance = create_engine(url, **options)
    if url.get_backend_name() == "sqlite":
        @event.listens_for(instance, "connect")
        def configure_sqlite(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")
    return instance


engine = create_database_engine(settings)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    with SessionLocal() as db:
        try:
            yield db
        except Exception:
            db.rollback()
            raise


def transient_transaction_conflict(error: BaseException) -> bool:
    if not isinstance(error, DBAPIError):
        return False
    original = error.orig
    sqlite_code = getattr(original, "sqlite_errorcode", 0)
    return getattr(original, "sqlstate", None) in {"40001", "40P01"} or sqlite_code in {
        5, 6, 261, 262, 517, 518, 773,
    }


def retry_database_transaction[T](operation: Callable[[], T]) -> T:
    """Retry a complete DB-only operation that creates its own transaction."""
    for delay in (0.02, 0.05):
        try:
            return operation()
        except DBAPIError as exc:
            if not transient_transaction_conflict(exc):
                raise
            sleep(delay)
    return operation()
