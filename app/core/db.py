"""Async engine + session factory.

DATABASE_URL may be Neon (asyncpg) or a local SQLite file for development.
Neon connection strings carry libpq params (sslmode/channel_binding) that
asyncpg rejects as kwargs, so TLS is stripped from the URL and re-attached
as a verified SSL context here - one helper shared by the app and Alembic.
"""

from __future__ import annotations

import ssl
from collections.abc import AsyncIterator
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from fastapi import Request
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings
from app.models import Base

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None

_SSL_PARAMS = {"sslmode", "ssl", "channel_binding"}


def build_async_engine(url: str) -> AsyncEngine:
    """Create an async engine, translating libpq SSL params for asyncpg."""
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    ssl_requested = any(
        value in ("require", "verify-full", "verify-ca")
        for key in ("sslmode", "ssl")
        for value in query.get(key, [])
    )
    kept = {k: v for k, v in query.items() if k not in _SSL_PARAMS}
    # Only rebuild through urlunsplit when there are query params to strip.
    # The urlsplit->urlunsplit round-trip mangles absolute-path SQLite
    # development URLs (sqlite+aiosqlite:////tmp/x -> sqlite+aiosqlite://tmp/x),
    # so a clean URL passes through verbatim.
    clean = (
        urlunsplit(parts._replace(query=urlencode(kept, doseq=True)))
        if query
        else url
    )

    connect_args: dict[str, object] = {}
    if ssl_requested and clean.startswith("postgresql"):
        context = ssl.create_default_context()
        connect_args["ssl"] = context
    if clean.startswith("sqlite"):
        connect_args["check_same_thread"] = False
    else:
        # Neon (and any PgBouncer-style pooler) break asyncpg PREPARED
        # statements after DDL: pooled server connections keep stale plans and
        # every request 500s with InvalidCachedStatementError. Neon's guidance
        # is to disable the client statement cache on pooled endpoints.
        connect_args["statement_cache_size"] = 0
    return create_async_engine(clean, pool_pre_ping=True, connect_args=connect_args)


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = build_async_engine(get_settings().async_database_url)
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    global _sessionmaker
    if _sessionmaker is None:
        _sessionmaker = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _sessionmaker


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency. Also stashed on request.state.db for RBAC lookups."""
    async with get_sessionmaker()() as session:
        request.state.db = session
        yield session


async def create_all() -> None:
    """Convenience for dev/tests. Production schema changes go through Alembic."""
    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def drop_all() -> None:
    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
