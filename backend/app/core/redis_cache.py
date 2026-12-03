"""Fail-open Redis JSON cache helpers for high-latency DB-backed endpoints."""

import json
import logging
from typing import Any

from app.db.session import get_redis

logger = logging.getLogger("unified_ai_gateway.redis_cache")


async def get_cached_json(key: str) -> Any | None:
    """Return parsed JSON from Redis, or None on miss / Redis unavailability."""
    try:
        redis = await get_redis()
        if redis is None:
            return None
        raw = await redis.get(key)
        if raw is None:
            return None
        return json.loads(raw)
    except Exception as exc:
        logger.debug("Redis cache get failed for %s: %s", key, exc)
        return None


async def set_cached_json(key: str, value: Any, ttl_seconds: int) -> None:
    """Store JSON-serializable value in Redis with a bounded TTL (fail-open)."""
    if ttl_seconds <= 0:
        return
    try:
        redis = await get_redis()
        if redis is None:
            return
        await redis.set(key, json.dumps(value, default=str), ex=ttl_seconds)
    except Exception as exc:
        logger.debug("Redis cache set failed for %s: %s", key, exc)


async def delete_cached_keys(*keys: str) -> None:
    """Delete one or more cache keys from Redis (fail-open)."""
    clean_keys = [k for k in keys if k]
    if not clean_keys:
        return
    try:
        redis = await get_redis()
        if redis is None:
            return
        await redis.delete(*clean_keys)
    except Exception as exc:
        logger.debug("Redis cache delete failed for %s: %s", clean_keys, exc)
