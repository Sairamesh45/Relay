"""Redis rate limiter regression tests."""

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.gateway_errors import OpenAIHTTPException
from app.services import rate_limiter as rate_limiter_module
from app.services.rate_limiter import RateLimiterService


class InMemoryRedis:
    """Minimal atomic Redis EVAL substitute for limiter behaviour tests."""

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._lock = asyncio.Lock()

    async def eval(self, _script: str, _keys: int, key: str, limit: int) -> list[int]:
        async with self._lock:
            count = self._counts.get(key, 0) + 1
            self._counts[key] = count
            if count > limit:
                self._counts[key] -= 1
                return [-1, 60]
            return [count, 60]


class UnavailableRedis:
    def __init__(self) -> None:
        self.calls = 0

    async def eval(self, *_args: object) -> list[int]:
        self.calls += 1
        raise RedisConnectionError("test Redis is unavailable")


@pytest.mark.asyncio
async def test_redis_limit_is_atomic_under_concurrent_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent callers receive exactly the configured number of permits."""
    monkeypatch.setattr(rate_limiter_module.settings, "RATE_LIMIT_REDIS_REQUIRED", False)
    limiter = RateLimiterService(default_rpm=3, redis_client=InMemoryRedis())
    key_id = uuid.uuid4()

    async def request() -> int:
        try:
            await limiter.check_rate_limit(None, key_id)
            return 200
        except OpenAIHTTPException as exc:
            return exc.status_code

    statuses = await asyncio.gather(*(request() for _ in range(10)))
    assert statuses.count(200) == 3
    assert statuses.count(429) == 7


@pytest.mark.asyncio
async def test_redis_limit_enforcement_includes_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rate_limiter_module.settings, "RATE_LIMIT_REDIS_REQUIRED", False)
    limiter = RateLimiterService(default_rpm=1, redis_client=InMemoryRedis())
    key_id = uuid.uuid4()

    await limiter.check_rate_limit(None, key_id)
    with pytest.raises(OpenAIHTTPException) as exc_info:
        await limiter.check_rate_limit(None, key_id)

    assert exc_info.value.status_code == 429
    assert exc_info.value.headers == {"Retry-After": "60"}


@pytest.mark.asyncio
async def test_unavailable_redis_uses_database_fallback_when_not_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rate_limiter_module.settings, "RATE_LIMIT_REDIS_REQUIRED", False)
    limiter = RateLimiterService(default_rpm=1, redis_client=UnavailableRedis())
    fallback = AsyncMock()
    monkeypatch.setattr(limiter, "_check_database_rate_limit", fallback)

    await limiter.check_rate_limit(AsyncMock(), uuid.uuid4())

    fallback.assert_awaited_once()


@pytest.mark.asyncio
async def test_required_redis_rejects_without_database_fallback_during_retry_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Required mode stays fail-closed even after a prior Redis connection error."""
    monkeypatch.setattr(rate_limiter_module.settings, "RATE_LIMIT_REDIS_REQUIRED", True)
    unavailable = UnavailableRedis()
    limiter = RateLimiterService(default_rpm=1, redis_client=unavailable)
    fallback = AsyncMock()
    monkeypatch.setattr(limiter, "_check_database_rate_limit", fallback)

    for _ in range(2):
        with pytest.raises(OpenAIHTTPException) as exc_info:
            await limiter.check_rate_limit(AsyncMock(), uuid.uuid4())
        assert exc_info.value.status_code == 503
        assert exc_info.value.detail["error"]["code"] == "rate_limit_backend_unavailable"

    assert unavailable.calls == 2
    fallback.assert_not_awaited()
