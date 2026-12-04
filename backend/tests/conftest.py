import asyncio
import os
import socket
from collections.abc import AsyncGenerator
from urllib.parse import urlsplit

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

# Check explicit process settings before importing the application, which loads
# the repository .env and constructs singleton clients at import time.
for variable in ("DATABASE_URL", "REDIS_URL"):
    value = os.environ.get(variable, "")
    parsed = urlsplit(value)
    if parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError(
            f"Tests require an explicit {variable} pointing to isolated loopback infrastructure."
        )
    if variable == "DATABASE_URL" and "test" not in parsed.path.lower():
        raise RuntimeError("The isolated test database name must contain 'test'.")

from app.core.config import get_settings  # noqa: E402
from app.db.session import close_db_engine, get_session_factory, redis_manager  # noqa: E402
from app.main import app  # noqa: E402

settings = get_settings()


@pytest.fixture(autouse=True)
def block_external_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent unmocked provider requests and non-local database connections."""
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_create_connection = asyncio.BaseEventLoop.create_connection
    temporary_loop = asyncio.new_event_loop()
    loop_type = type(temporary_loop)
    temporary_loop.close()
    original_sock_connect = loop_type.sock_connect

    def check_address(address: object) -> None:
        if not isinstance(address, tuple) or address[0] not in (
            "127.0.0.1", "::1", "localhost"
        ):
            raise RuntimeError("External network access is forbidden during tests")

    def safe_connect(sock: socket.socket, address: object) -> None:
        check_address(address)
        return original_connect(sock, address)

    def safe_connect_ex(sock: socket.socket, address: object) -> int:
        check_address(address)
        return original_connect_ex(sock, address)

    async def safe_create_connection(loop, protocol_factory, host=None, port=None, **kwargs):
        if host is not None:
            check_address((host, port))
        return await original_create_connection(loop, protocol_factory, host, port, **kwargs)

    async def safe_sock_connect(loop, sock, address):
        check_address(address)
        return await original_sock_connect(loop, sock, address)

    monkeypatch.setattr(socket.socket, "connect", safe_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", safe_connect_ex)
    monkeypatch.setattr(asyncio.BaseEventLoop, "create_connection", safe_create_connection)
    monkeypatch.setattr(loop_type, "sock_connect", safe_sock_connect)


@pytest.fixture(autouse=True)
def setup_test_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure test settings are consistently configured for all test runs."""
    monkeypatch.setattr(settings, "ENABLE_DEV_AUTH", True)


@pytest.fixture(autouse=True)
async def cleanup_db_session() -> AsyncGenerator[None, None]:
    """Dispose DB engine after each async test to prevent cross-event-loop connection leakage."""
    yield
    from app.services.reliability.failover_engine import drain_background_telemetry

    await drain_background_telemetry()
    try:
        from sqlalchemy import delete

        from app.models.reliability import CircuitBreakerState

        async with get_session_factory().begin() as cb_db:
            await cb_db.execute(delete(CircuitBreakerState))
    except Exception:
        pass
    await redis_manager.close()
    await close_db_engine()


@pytest.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    """Provide an isolated database session for testing."""
    factory = get_session_factory()
    async with factory() as session:
        yield session


@pytest.fixture
async def async_client() -> AsyncGenerator[AsyncClient, None]:
    """Provide an asynchronous HTTP client for end-to-end endpoint testing."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
