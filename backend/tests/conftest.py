import os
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
from app.db.session import close_db_engine, get_session_factory  # noqa: E402
from app.main import app  # noqa: E402

settings = get_settings()


@pytest.fixture(autouse=True)
def setup_test_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure test settings are consistently configured for all test runs."""
    monkeypatch.setattr(settings, "ENABLE_DEV_AUTH", True)


@pytest.fixture(autouse=True)
async def cleanup_db_session() -> AsyncGenerator[None, None]:
    """Dispose DB engine after each async test to prevent cross-event-loop connection leakage."""
    yield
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
