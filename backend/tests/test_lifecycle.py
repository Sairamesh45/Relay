"""Application lifecycle regression tests."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app import main


@pytest.mark.asyncio
async def test_lifespan_closes_provider_redis_and_database_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider_manager = MagicMock(close=AsyncMock())
    redis_close = AsyncMock()
    database_close = AsyncMock()
    monkeypatch.setattr(main, "get_provider_manager", lambda: provider_manager)
    monkeypatch.setattr(main.redis_manager, "close", redis_close)
    monkeypatch.setattr(main, "close_db_engine", database_close)

    async with main.lifespan(main.app):
        pass

    provider_manager.close.assert_awaited_once()
    redis_close.assert_awaited_once()
    database_close.assert_awaited_once()
