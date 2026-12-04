"""Scope-aware cooldown manager for AI provider credentials and models.

Implements exponential backoff with jitter, respects confirmed upstream reset
times (Retry-After), enforces scope-aware cooldowns (model vs credential),
and resets failure counters upon successful execution.
"""

from __future__ import annotations

import enum
import logging
import math
import random
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_redis
from app.models.reliability import CredentialHealth, HealthStatus
from app.services.reliability.error_classifier import ClassifiedError, ErrorCategory

logger = logging.getLogger(__name__)


class CooldownScope(enum.StrEnum):
    """Scope granularity for cooldown enforcement."""

    CREDENTIAL = "credential"
    MODEL = "model"


class CooldownManager:
    """Manages scoped backoff intervals and cooldown tracking."""

    def __init__(
        self,
        initial_backoff: float = 2.0,
        max_cooldown: float = 300.0,
        backoff_multiplier: float = 2.0,
    ) -> None:
        self.initial_backoff = initial_backoff
        self.max_cooldown = max_cooldown
        self.backoff_multiplier = backoff_multiplier
        # In-memory storage for fine-grained model-specific cooldowns: (credential_id, model_id) -> expiry_datetime
        self._model_cooldowns: dict[tuple[uuid.UUID, str], datetime] = {}

    def calculate_cooldown(
        self,
        consecutive_failures: int,
        retry_after: float | None = None,
        initial_backoff: float | None = None,
        max_cooldown: float | None = None,
        jitter: bool = True,
    ) -> float:
        """Calculate cooldown duration in seconds using exponential backoff with full jitter.

        If upstream provides an explicit retry_after value, that duration is prioritized.
        """
        init_bo = (
            initial_backoff if initial_backoff is not None else self.initial_backoff
        )
        max_cd = max_cooldown if max_cooldown is not None else self.max_cooldown

        if retry_after is not None and retry_after > 0:
            # Respect upstream provider reset duration
            return float(retry_after)

        # Exponential backoff based on consecutive failures
        exp = max(0, consecutive_failures - 1)
        base = min(init_bo * (self.backoff_multiplier**exp), max_cd)

        if jitter:
            # Full jitter: randomized between 0.5 * base and 1.5 * base
            delay = random.uniform(0.5 * base, 1.5 * base)
        else:
            delay = base

        return min(delay, max_cd)

    def determine_cooldown_scope(
        self,
        error: ClassifiedError,
        model_id: str | None = None,
    ) -> CooldownScope:
        """Determine whether the cooldown should apply narrowly to a model or broadly to the credential."""
        if not model_id:
            return CooldownScope.CREDENTIAL

        # Errors strictly bound to a specific model architecture
        if error.category in (
            ErrorCategory.MODEL_UNAVAILABLE,
            ErrorCategory.CONTEXT_LENGTH_EXCEEDED,
            ErrorCategory.UNSUPPORTED_PARAMETER,
        ):
            return CooldownScope.MODEL

        # For rate limits on Groq (which are often per-model), narrow to model scope if model_id is present
        if (
            error.category == ErrorCategory.RATE_LIMITED
            and error.provider.lower() == "groq"
        ):
            return CooldownScope.MODEL

        # Credential-wide failures: Auth, Perm, Quota, Server Error, Provider Outage
        return CooldownScope.CREDENTIAL

    async def apply_cooldown(
        self,
        db: AsyncSession,
        health: CredentialHealth,
        error: ClassifiedError,
        model_id: str | None = None,
    ) -> tuple[datetime, CooldownScope]:
        """Apply a calculated cooldown either to the in-memory model registry or the database CredentialHealth."""
        now = datetime.now(UTC)
        duration = self.calculate_cooldown(
            consecutive_failures=health.consecutive_failures,
            retry_after=error.retry_after,
        )
        expiry = now + timedelta(seconds=duration)
        scope = self.determine_cooldown_scope(error, model_id)

        if scope == CooldownScope.MODEL and model_id:
            # Record narrow model cooldown
            self._model_cooldowns[(health.credential_id, model_id)] = expiry
            await self._set_redis_cooldown(
                f"relay:cooldown:model:{health.credential_id}:{model_id}",
                duration,
            )
        else:
            # Record credential-wide cooldown
            health.cooldown_until = expiry
            if health.health_status not in (
                HealthStatus.AUTH_FAILED,
                HealthStatus.PERM_DENIED,
                HealthStatus.DISABLED,
            ):
                health.health_status = (
                    HealthStatus.RATE_LIMITED
                    if error.category
                    in (ErrorCategory.RATE_LIMITED, ErrorCategory.QUOTA_EXHAUSTED)
                    else HealthStatus.COOLING_DOWN
                )
            await db.flush()
            await self._set_redis_cooldown(
                f"relay:cooldown:cred:{health.credential_id}",
                duration,
            )

        return expiry, scope

    @staticmethod
    async def _set_redis_cooldown(key: str, duration_seconds: float) -> None:
        """Persist cooldown marker in Redis without letting a shorter cooldown overwrite a longer one."""
        ttl = max(1, int(math.ceil(duration_seconds)))
        new_expiry = datetime.now(UTC).timestamp() + duration_seconds
        lua = """
        local cur = tonumber(redis.call('GET', KEYS[1]))
        local nxt = tonumber(ARGV[1])
        local ttl = tonumber(ARGV[2])
        if not cur or nxt > cur then
            redis.call('SET', KEYS[1], tostring(nxt), 'EX', ttl)
            return 1
        end
        return 0
        """
        try:
            redis = await get_redis()
            if redis is not None:
                await redis.eval(lua, 1, key, str(new_expiry), str(ttl))
        except Exception as exc:
            logger.debug("Redis cooldown set failed for %s: %s", key, exc)

    async def get_active_cooldowns_batch(
        self,
        candidates: list[tuple[uuid.UUID, str | None]],
    ) -> dict[tuple[uuid.UUID, str | None], bool]:
        """Batch-check shared Redis cooldowns for all candidate (credential_id, model_id) pairs."""
        if not candidates:
            return {}
        unique_pairs = list(dict.fromkeys(candidates))
        cred_ids = list(dict.fromkeys(cid for cid, _ in unique_pairs))
        cred_keys = [f"relay:cooldown:cred:{cid}" for cid in cred_ids]
        model_pairs = [(cid, mid) for cid, mid in unique_pairs if mid]
        model_keys = [
            f"relay:cooldown:model:{cid}:{mid}" for cid, mid in model_pairs
        ]

        active_creds: set[uuid.UUID] = set()
        active_models: set[tuple[uuid.UUID, str]] = set()
        try:
            redis = await get_redis()
            if redis is not None:
                all_keys = cred_keys + model_keys
                values = await redis.mget(all_keys)
                for idx, cid in enumerate(cred_ids):
                    if values[idx] is not None:
                        active_creds.add(cid)
                offset = len(cred_keys)
                for idx, pair in enumerate(model_pairs):
                    if values[offset + idx] is not None:
                        active_models.add(pair)
        except Exception as exc:
            logger.debug("Redis batch cooldown check failed (failing open): %s", exc)

        result: dict[tuple[uuid.UUID, str | None], bool] = {}
        for cid, mid in unique_pairs:
            is_cool = (cid in active_creds) or (
                bool(mid) and (cid, mid) in active_models
            )
            result[(cid, mid)] = is_cool
        return result

    async def clear_shared_cooldown(
        self,
        credential_id: uuid.UUID,
        model_id: str | None = None,
        *,
        if_started_before: float | None = None,
    ) -> None:
        """Clear shared Redis cooldown keys upon recovery (fenced against newer cooldowns)."""
        keys = [f"relay:cooldown:cred:{credential_id}"]
        if model_id:
            keys.append(f"relay:cooldown:model:{credential_id}:{model_id}")
        try:
            redis = await get_redis()
            if redis is None:
                return
            if if_started_before is None:
                await redis.delete(*keys)
                return
            # Only delete if no cooldown was set after the request started
            lua = """
            local threshold = tonumber(ARGV[1])
            for i, k in ipairs(KEYS) do
                local cur = tonumber(redis.call('GET', k))
                if cur and cur <= threshold then
                    redis.call('DEL', k)
                end
            end
            return 1
            """
            await redis.eval(lua, len(keys), *keys, str(if_started_before))
        except Exception as exc:
            logger.debug("Redis cooldown clear failed: %s", exc)

    def is_cooling_down(
        self,
        health: CredentialHealth | None,
        model_id: str | None = None,
    ) -> bool:
        """Check whether a credential or specific model on that credential is under active cooldown."""
        now = datetime.now(UTC)

        # Check credential-level cooldown in DB health model
        if health and health.cooldown_until and now < health.cooldown_until:
            return True

        # Check model-level cooldown in in-memory scope registry
        if health and model_id:
            model_key = (health.credential_id, model_id)
            expiry = self._model_cooldowns.get(model_key)
            if expiry:
                if now < expiry:
                    return True
                # Clean up expired entry
                self._model_cooldowns.pop(model_key, None)

        return False

    def clear_model_cooldown(self, credential_id: uuid.UUID, model_id: str) -> None:
        """Clear model-specific cooldown upon successful recovery."""
        self._model_cooldowns.pop((credential_id, model_id), None)

    def clear_all_model_cooldowns(self, credential_id: uuid.UUID) -> None:
        """Clear all model cooldowns for a credential."""
        keys_to_remove = [k for k in self._model_cooldowns if k[0] == credential_id]
        for k in keys_to_remove:
            self._model_cooldowns.pop(k, None)


# Singleton instance provider
_cooldown_manager: CooldownManager | None = None


def get_cooldown_manager() -> CooldownManager:
    """Dependency injection provider for CooldownManager."""
    global _cooldown_manager
    if _cooldown_manager is None:
        _cooldown_manager = CooldownManager()
    return _cooldown_manager
