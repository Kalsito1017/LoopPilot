"""Async database engine/session management."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.database.models import Base

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def _prepare_sqlite_path(url: str) -> None:
    if url.startswith("sqlite"):
        # sqlite+aiosqlite:///./data/looppilot.db
        raw = url.split(":///", 1)[-1]
        if raw and raw != ":memory:":
            Path(raw).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)


def init_db(database_url: str) -> None:
    global _engine, _session_factory
    _prepare_sqlite_path(database_url)
    kwargs: dict = {"future": True, "pool_pre_ping": True}
    if database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    _engine = create_async_engine(database_url, **kwargs)

    if database_url.startswith("sqlite"):
        @event.listens_for(_engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):  # type: ignore[no-untyped-def]
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()

    _session_factory = async_sessionmaker(
        _engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )


def get_engine() -> AsyncEngine:
    if _engine is None:
        raise RuntimeError("Database is not initialized. Call init_db() first.")
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    if _session_factory is None:
        raise RuntimeError("Database is not initialized. Call init_db() first.")
    return _session_factory


async def create_all() -> None:
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_ensure_legacy_columns_sync)


def _ensure_legacy_columns_sync(connection) -> None:  # type: ignore[no-untyped-def]
    """Best-effort in-place column upgrades for databases created before Alembic migrations."""
    inspector = inspect(connection)
    tables = set(inspector.get_table_names())
    if "tasks" in tables:
        columns = {col["name"] for col in inspector.get_columns("tasks")}
        for name, ddl in (
            ("claimed_by", "VARCHAR(128)"),
            ("heartbeat_at", "TIMESTAMP"),
            ("lease_expires_at", "TIMESTAMP"),
        ):
            if name not in columns:
                connection.execute(text(f"ALTER TABLE tasks ADD COLUMN {name} {ddl}"))
    if "approval_requests" in tables:
        columns = {col["name"] for col in inspector.get_columns("approval_requests")}
        if "kind" not in columns:
            connection.execute(
                text(
                    "ALTER TABLE approval_requests ADD COLUMN kind VARCHAR(32) NOT NULL DEFAULT 'action'"
                )
            )


async def drop_all() -> None:
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


async def dispose_db() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    factory = get_session_factory()
    async with factory() as session:
        yield session


async def get_session() -> AsyncIterator[AsyncSession]:
    factory = get_session_factory()
    async with factory() as session:
        yield session


async def ping_db() -> bool:
    try:
        async with session_scope() as session:
            await session.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
