"""Test fixtures: in-memory async SQLite app instance with a seeded tablet.

CI additionally runs the same suite against a real PostgreSQL 16 service
container (DATABASE_URL=postgresql://... ) to prove the ON CONFLICT DO NOTHING
path on the production dialect.
"""

from __future__ import annotations

import os

# Must be set before app settings are first read (lru_cache).
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite://")
os.environ.setdefault("DEVICE_JWT_SECRET", "test-device-secret-0123456789abcdef")
os.environ.setdefault("ADMIN_JWT_SECRET", "test-admin-secret-0123456789abcdef")
os.environ.setdefault("SYNC_ACK_SECRET", "test-ack-secret-0123456789abcdef")

import pytest
import pytest_asyncio
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool, StaticPool

from app.core.db import get_session
from app.core.security import create_device_token
from app.main import app
from app.models import Base, TabletDevice

TEST_DEVICE = "TAB-SMB-C-004"
REVOKED_DEVICE = "TAB-SMB-C-009"


@pytest_asyncio.fixture
async def session_maker():
    """Real PostgreSQL when DATABASE_URL points at one (CI proves the ON
    CONFLICT DO NOTHING production path); in-memory SQLite for local dev."""
    url = os.environ.get("DATABASE_URL", "sqlite+aiosqlite://")
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    elif url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+asyncpg://", 1)
    if url.startswith("postgresql"):
        # Tests drive this engine across BOTH pytest-asyncio and anyio
        # event loops (test_packages); an asyncpg connection is bound to
        # the loop that created it, so a pooled survivor from an earlier
        # test's loop dies mid-ping on CI (ConnectionDoesNotExistError,
        # which anyio's runner surfaces as StopAsyncIteration). NullPool
        # opens a fresh connection per checkout — always on the current
        # loop — eliminating the whole cross-loop staleness class.
        engine = create_async_engine(url, poolclass=NullPool)
    else:
        engine = create_async_engine(
            "sqlite+aiosqlite://",
            poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    yield maker
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest_asyncio.fixture
async def client(session_maker: async_sessionmaker[AsyncSession]):
    async with session_maker() as session:
        session.add_all(
            [
                TabletDevice(
                    tablet_device_id=TEST_DEVICE,
                    device_profile="FACILITATOR",
                    revoked=False,
                ),
                TabletDevice(
                    tablet_device_id=REVOKED_DEVICE,
                    device_profile="HOUSEHOLD",
                    revoked=True,
                ),
            ]
        )
        await session.commit()

    async def override_get_session(request: Request):
        async with session_maker() as s:
            request.state.db = s
            yield s

    app.dependency_overrides[get_session] = override_get_session
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def device_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_device_token(TEST_DEVICE)}"}


@pytest.fixture
def revoked_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_device_token(REVOKED_DEVICE)}"}


def make_batch(
    *,
    batch_uuid: str = "11111111-1111-4111-8111-111111111111",
    device_id: str = TEST_DEVICE,
    contract_version: str = "1.0.0",
    rows: int = 2,
) -> dict:
    return {
        "header": {
            "sync_batch_uuid": batch_uuid,
            "tablet_device_id": device_id,
            "transport_method": "OFFICE_WIFI",
            "initiated_at_local": "2027-01-05T09:30:00+03:00",
            "monotonic_ms": 10_000_000,
            "boot_sequence_id": 1,
            "app_version": "0.1.0",
            "contract_version": contract_version,
            "content_version": "mil_pkg_v1.0.0",
        },
        "rows": [
            {
                "entity_table": "sessions",
                "entity_uuid": f"22222222-2222-4222-8222-2222222222{i:02d}",
                "payload": {
                    "timestamp_local": "2027-01-04T10:00:00+03:00",
                    "monotonic_ms": 9_000_000,
                    "boot_sequence_id": 1,
                    "completion_status": "COMPLETED",
                },
            }
            for i in range(rows)
        ],
    }
