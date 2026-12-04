"""Service managing Virtual API Key generation, cryptographic hashing, rotation, and authentication."""

import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.config import get_settings
from app.core.redis_cache import delete_cached_keys, get_cached_json, set_cached_json
from app.core.timing import get_current_timing_context
from app.models.routing_policy import VirtualKeyRoutingPolicy
from app.models.user import User
from app.models.virtual_api_key import VirtualAPIKey

settings = get_settings()


class VirtualKeyError(Exception):
    """Base exception for virtual key operations."""

    def __init__(self, message: str, code: str = "invalid_api_key") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class VirtualKeyNotFoundError(VirtualKeyError):
    """Key with specified identifier not found or unowned by user."""

    def __init__(self, message: str = "Virtual API key not found") -> None:
        super().__init__(message, code="key_not_found")


class InvalidVirtualKeyError(VirtualKeyError):
    """Key format invalid or hash mismatch."""

    def __init__(self, message: str = "Invalid API key provided") -> None:
        super().__init__(message, code="invalid_api_key")


class RevokedVirtualKeyError(VirtualKeyError):
    """Key has been revoked."""

    def __init__(self, message: str = "API key has been revoked") -> None:
        super().__init__(message, code="revoked_api_key")


class ExpiredVirtualKeyError(VirtualKeyError):
    """Key has passed its expiration time."""

    def __init__(self, message: str = "API key has expired") -> None:
        super().__init__(message, code="expired_api_key")


class VirtualKeyService:
    """Core cryptographic management of virtual API keys."""

    KEY_PREFIX = "uag_live_"
    PREFIX_LENGTH = 16  # "uag_live_" (9 chars) + 7 chars

    @classmethod
    def _generate_raw_key(cls) -> str:
        """Generate high-entropy random key string using secrets."""
        # 32 bytes of secure entropy base64-urlsafe encoded (~43 chars)
        entropy = secrets.token_urlsafe(32)
        return f"{cls.KEY_PREFIX}{entropy}"

    @classmethod
    def hash_key(cls, raw_key: str) -> str:
        """Compute keyed HMAC-SHA256 hex digest of the raw virtual key."""
        secret_bytes = settings.VIRTUAL_KEY_HMAC_SECRET.encode("utf-8")
        key_bytes = raw_key.strip().encode("utf-8")
        return hmac.new(secret_bytes, key_bytes, hashlib.sha256).hexdigest()

    async def create_key(
        self,
        db: AsyncSession,
        user: User,
        name: str,
        expires_at: datetime | None = None,
        permissions: dict[str, Any] | None = None,
        free_only: bool = False,
    ) -> tuple[VirtualAPIKey, str]:
        """Generate, securely hash, and store a new virtual API key for the user.

        Returns (VirtualAPIKey model, raw_key plaintext).
        Plaintext raw_key is never stored and must be displayed only once.
        """
        raw_key = self._generate_raw_key()
        key_prefix = raw_key[: self.PREFIX_LENGTH]
        key_hash = self.hash_key(raw_key)

        key_record = VirtualAPIKey(
            user_id=user.id,
            name=name.strip(),
            key_prefix=key_prefix,
            key_hash=key_hash,
            permissions=permissions or {},
            is_active=True,
            expires_at=expires_at,
            created_at=datetime.now(UTC),
        )
        db.add(key_record)
        await db.flush()

        routing_policy = VirtualKeyRoutingPolicy(
            virtual_api_key_id=key_record.id,
            user_id=user.id,
            routing_mode="preset",
            routing_preset="balanced",
            quality_weight=Decimal("0.2500"),
            speed_weight=Decimal("0.2500"),
            availability_weight=Decimal("0.2500"),
            cost_weight=Decimal("0.2500"),
            model_access_profile="all_models",
            maximum_cost_per_request=Decimal("0") if free_only else None,
            credential_selection_strategy="round_robin",
        )
        db.add(routing_policy)
        key_record.routing_policy = routing_policy
        await db.commit()
        return key_record, raw_key

    async def list_keys(
        self,
        db: AsyncSession,
        user: User,
    ) -> list[VirtualAPIKey]:
        """Retrieve all virtual keys belonging to the user."""
        stmt = (
            select(VirtualAPIKey)
            .where(VirtualAPIKey.user_id == user.id)
            .order_by(VirtualAPIKey.created_at.desc())
        )
        res = await db.execute(stmt)
        return list(res.scalars().all())

    async def get_key(
        self,
        db: AsyncSession,
        user: User,
        key_id: uuid.UUID,
    ) -> VirtualAPIKey:
        """Retrieve a specific virtual key with strict ownership verification."""
        stmt = select(VirtualAPIKey).where(
            VirtualAPIKey.id == key_id,
            VirtualAPIKey.user_id == user.id,
        )
        res = await db.execute(stmt)
        key = res.scalar_one_or_none()
        if not key:
            raise VirtualKeyNotFoundError(
                f"Virtual key {key_id} not found or not owned by user."
            )
        return key

    async def revoke_key(
        self,
        db: AsyncSession,
        user: User,
        key_id: uuid.UUID,
    ) -> VirtualAPIKey:
        """Revoke a virtual key immediately."""
        key = await self.get_key(db, user, key_id)
        if key.is_active:
            now = datetime.now(UTC)
            key.is_active = False
            key.revoked_at = now
            await db.commit()
            await db.refresh(key)
        await delete_cached_keys(
            f"relay:cache:vkey:v2:{key.key_hash}",
            f"relay:cache:vkey:{key.key_hash}",
        )
        return key

    async def rotate_key(
        self,
        db: AsyncSession,
        user: User,
        key_id: uuid.UUID,
    ) -> tuple[VirtualAPIKey, str]:
        """Rotate key secret entropy while maintaining key configuration and identity."""
        key = await self.get_key(db, user, key_id)
        old_hash = key.key_hash

        new_raw_key = self._generate_raw_key()
        key.key_prefix = new_raw_key[: self.PREFIX_LENGTH]
        key.key_hash = self.hash_key(new_raw_key)
        key.is_active = True
        key.revoked_at = None
        key.last_used_at = None

        await db.commit()
        await db.refresh(key)
        await delete_cached_keys(
            f"relay:cache:vkey:v2:{old_hash}",
            f"relay:cache:vkey:{old_hash}",
        )
        return key, new_raw_key

    async def authenticate_key(
        self,
        db: AsyncSession,
        raw_key: str,
    ) -> tuple[VirtualAPIKey, User]:
        """Authenticate an incoming Bearer virtual key and resolve its owner.

        Validates key structure, constant-time HMAC digest, revocation, and expiration.
        Updates last_used_at at a bounded interval to avoid a write transaction
        on every gateway request.
        """
        timing = get_current_timing_context()
        if timing:
            async with timing.measure("auth"):
                return await self._authenticate_key_impl(db, raw_key, timing)
        return await self._authenticate_key_impl(db, raw_key, None)

    async def _authenticate_key_impl(
        self,
        db: AsyncSession,
        raw_key: str,
        timing: Any,
    ) -> tuple[VirtualAPIKey, User]:
        clean_key = raw_key.strip()
        if not clean_key.startswith(self.KEY_PREFIX) or len(clean_key) < 30:
            raise InvalidVirtualKeyError("Invalid API key format.")

        computed_hash = self.hash_key(clean_key)
        cache_key = f"relay:cache:vkey:v2:{computed_hash}"
        cached = await get_cached_json(cache_key)
        if cached is not None:
            try:
                user_data = cached["user"]
                key_data = cached["key"]
                policy_data = cached.get("routing_policy")
                user_obj = User(
                    id=uuid.UUID(user_data["id"]),
                    email=user_data["email"],
                    is_active=user_data["is_active"],
                    oauth_provider=user_data.get("oauth_provider"),
                    oauth_sub=user_data.get("oauth_sub"),
                    full_name=user_data.get("full_name"),
                    avatar_url=user_data.get("avatar_url"),
                )
                key_obj = VirtualAPIKey(
                    id=uuid.UUID(key_data["id"]),
                    user_id=uuid.UUID(key_data["user_id"]),
                    name=key_data["name"],
                    key_prefix=key_data["key_prefix"],
                    key_hash=key_data["key_hash"],
                    permissions=key_data.get("permissions") or {},
                    is_active=key_data["is_active"],
                    last_used_at=(
                        datetime.fromisoformat(key_data["last_used_at"])
                        if key_data.get("last_used_at")
                        else None
                    ),
                    expires_at=(
                        datetime.fromisoformat(key_data["expires_at"])
                        if key_data.get("expires_at")
                        else None
                    ),
                    revoked_at=(
                        datetime.fromisoformat(key_data["revoked_at"])
                        if key_data.get("revoked_at")
                        else None
                    ),
                )
                key_obj.user = user_obj
                if policy_data is not None:
                    key_obj.routing_policy = VirtualKeyRoutingPolicy(
                        id=uuid.UUID(policy_data["id"]),
                        virtual_api_key_id=uuid.UUID(policy_data["virtual_api_key_id"]),
                        user_id=uuid.UUID(policy_data["user_id"]),
                        routing_mode=policy_data["routing_mode"],
                        routing_preset=policy_data["routing_preset"],
                        quality_weight=Decimal(policy_data["quality_weight"]),
                        speed_weight=Decimal(policy_data["speed_weight"]),
                        availability_weight=Decimal(policy_data["availability_weight"]),
                        cost_weight=Decimal(policy_data["cost_weight"]),
                        model_access_profile=policy_data["model_access_profile"],
                        required_capabilities=policy_data.get("required_capabilities"),
                        allowed_providers=policy_data.get("allowed_providers"),
                        excluded_providers=policy_data.get("excluded_providers"),
                        allowed_models=policy_data.get("allowed_models"),
                        excluded_models=policy_data.get("excluded_models"),
                        preferred_provider=policy_data.get("preferred_provider"),
                        preferred_credential_id=(
                            uuid.UUID(policy_data["preferred_credential_id"])
                            if policy_data.get("preferred_credential_id")
                            else None
                        ),
                        minimum_context_window=policy_data.get("minimum_context_window"),
                        maximum_cost_per_request=(
                            Decimal(policy_data["maximum_cost_per_request"])
                            if policy_data.get("maximum_cost_per_request") is not None
                            else None
                        ),
                        credential_selection_strategy=policy_data[
                            "credential_selection_strategy"
                        ],
                        created_at=(
                            datetime.fromisoformat(policy_data["created_at"])
                            if policy_data.get("created_at")
                            else None
                        ),
                        updated_at=(
                            datetime.fromisoformat(policy_data["updated_at"])
                            if policy_data.get("updated_at")
                            else None
                        ),
                    )
                else:
                    key_obj.routing_policy = None

                if (
                    hmac.compare_digest(key_obj.key_hash, computed_hash)
                    and key_obj.is_active
                    and key_obj.revoked_at is None
                    and user_obj.is_active
                    and (key_obj.expires_at is None or key_obj.expires_at >= datetime.now(UTC))
                ):
                    if timing:
                        timing.record("auth_cache", 0.01)
                    return key_obj, user_obj
            except Exception:
                pass

        # Lookup key by hash with joined user and routing policy in 1 SQL query
        stmt = (
            select(VirtualAPIKey)
            .where(VirtualAPIKey.key_hash == computed_hash)
            .options(
                joinedload(VirtualAPIKey.user),
                joinedload(VirtualAPIKey.routing_policy),
            )
        )
        if timing:
            async with timing.measure("db"):
                res = await db.execute(stmt)
                key = res.unique().scalar_one_or_none()
        else:
            res = await db.execute(stmt)
            key = res.unique().scalar_one_or_none()

        if key is None:
            raise InvalidVirtualKeyError("Invalid API key provided.")

        # Constant-time comparison
        if not hmac.compare_digest(key.key_hash, computed_hash):
            raise InvalidVirtualKeyError("Invalid API key provided.")

        if not key.is_active or key.revoked_at is not None:
            raise RevokedVirtualKeyError("API key has been revoked.")

        now = datetime.now(UTC)
        if key.expires_at is not None and key.expires_at < now:
            raise ExpiredVirtualKeyError("API key has expired.")

        # Persist telemetry on first use and then at a bounded interval. API-key
        # validity is still read from the database on every request, so this does
        # not weaken revocation or expiry enforcement.
        write_interval = timedelta(
            seconds=max(
                0, settings.VIRTUAL_KEY_LAST_USED_WRITE_INTERVAL_SECONDS
            )
        )
        if key.last_used_at is None or now - key.last_used_at >= write_interval:
            key.last_used_at = now
            if timing:
                async with timing.measure("db"):
                    await db.commit()
            else:
                await db.commit()

        try:
            policy = key.routing_policy
            await set_cached_json(
                cache_key,
                {
                    "v": 2,
                    "key": {
                        "id": str(key.id),
                        "user_id": str(key.user_id),
                        "name": key.name,
                        "key_prefix": key.key_prefix,
                        "key_hash": key.key_hash,
                        "permissions": key.permissions,
                        "is_active": key.is_active,
                        "last_used_at": key.last_used_at.isoformat() if key.last_used_at else None,
                        "expires_at": key.expires_at.isoformat() if key.expires_at else None,
                        "revoked_at": key.revoked_at.isoformat() if key.revoked_at else None,
                    },
                    "user": {
                        "id": str(key.user.id),
                        "email": key.user.email,
                        "is_active": key.user.is_active,
                        "oauth_provider": key.user.oauth_provider,
                        "oauth_sub": key.user.oauth_sub,
                        "full_name": key.user.full_name,
                        "avatar_url": key.user.avatar_url,
                    },
                    "routing_policy": (
                        {
                            "id": str(policy.id),
                            "virtual_api_key_id": str(policy.virtual_api_key_id),
                            "user_id": str(policy.user_id),
                            "routing_mode": policy.routing_mode,
                            "routing_preset": policy.routing_preset,
                            "quality_weight": str(policy.quality_weight),
                            "speed_weight": str(policy.speed_weight),
                            "availability_weight": str(policy.availability_weight),
                            "cost_weight": str(policy.cost_weight),
                            "model_access_profile": policy.model_access_profile,
                            "required_capabilities": policy.required_capabilities,
                            "allowed_providers": policy.allowed_providers,
                            "excluded_providers": policy.excluded_providers,
                            "allowed_models": policy.allowed_models,
                            "excluded_models": policy.excluded_models,
                            "preferred_provider": policy.preferred_provider,
                            "preferred_credential_id": (
                                str(policy.preferred_credential_id)
                                if policy.preferred_credential_id
                                else None
                            ),
                            "minimum_context_window": policy.minimum_context_window,
                            "maximum_cost_per_request": (
                                str(policy.maximum_cost_per_request)
                                if policy.maximum_cost_per_request is not None
                                else None
                            ),
                            "credential_selection_strategy": policy.credential_selection_strategy,
                            "created_at": policy.created_at.isoformat() if policy.created_at else None,
                            "updated_at": policy.updated_at.isoformat() if policy.updated_at else None,
                        }
                        if policy is not None
                        else None
                    ),
                },
                ttl_seconds=30,
            )
        except Exception:
            pass

        return key, key.user


# Singleton service instance
virtual_key_service = VirtualKeyService()


def get_virtual_key_service() -> VirtualKeyService:
    """FastAPI dependency provider for VirtualKeyService."""
    return virtual_key_service
