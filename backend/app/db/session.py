"""Lazy SQLAlchemy 2 engine and session factory.

Security & testability rules:
    - Does NOT connect or require DATABASE_URL at module import time.
    - Never logs or includes DATABASE_URL in exception messages.
    - Transaction commit/rollback remains explicit in future service boundaries.
"""

from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError


def _require_database_url() -> str:
    url = get_settings().database_url
    if not url:
        raise AppError(
            "Database connection is not configured.",
            code="database_not_configured",
            status_code=503,
        )
    return url


def build_engine_kwargs(database_url: str, settings: Settings) -> dict[str, object]:
    """Build explicit pool & timeout kwargs safe for direct PG and Supabase poolers (GAP-11).

    Total possible connections across a deployment:
        ``(api_replicas + worker_replicas) * (db_pool_size + db_max_overflow)``
    """
    kwargs: dict[str, object] = {
        "pool_pre_ping": True,
        "future": True,
        "echo": False,  # Never echo SQL statements or parameter values (PII safety).
        "pool_size": settings.db_pool_size,
        "max_overflow": settings.db_max_overflow,
        "pool_timeout": settings.db_pool_timeout_seconds,
        "pool_recycle": settings.db_pool_recycle_seconds,
    }
    if database_url.strip().lower().startswith("postgresql"):
        connect_args: dict[str, object] = {
            "connect_timeout": settings.db_connect_timeout_seconds,
        }
        # Supavisor transaction-mode pooler (port 6543) rejects startup `options`.
        if not settings.db_use_transaction_pooler and settings.db_statement_timeout_ms > 0:
            connect_args["options"] = f"-c statement_timeout={settings.db_statement_timeout_ms}"
        kwargs["connect_args"] = connect_args
    return kwargs


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Create and cache the SQLAlchemy Engine on first use."""
    settings = get_settings()
    database_url = _require_database_url()
    return create_engine(database_url, **build_engine_kwargs(database_url, settings))


def dispose_engine_if_initialized() -> None:
    """Dispose the cached default engine during graceful shutdown without creating one."""
    if get_engine.cache_info().currsize > 0:
        get_engine().dispose()


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker[Session]:
    """Create and cache the SQLAlchemy session factory."""
    return sessionmaker(
        bind=get_engine(),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding an explicit SQLAlchemy Session."""
    session = get_session_factory()()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
