"""Regression tests for VirtualKeyService Redis authentication cache."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.routing_policy import VirtualKeyRoutingPolicy
from app.models.user import User
from app.models.virtual_api_key import VirtualAPIKey
from app.services.virtual_key_service import (
    InvalidVirtualKeyError,
    VirtualKeyService,
)


def _make_key_and_user(*, is_active: bool = True, user_active: bool = True, expires_at=None):
    svc = VirtualKeyService()
    raw_key = f"{svc.KEY_PREFIX}{'a' * 32}"
    key_hash = svc.hash_key(raw_key)
    user_id = uuid.uuid4()
    key_id = uuid.uuid4()
    user = User(
        id=user_id,
        email="cache_test@relay.test",
        is_active=user_active,
    )
    key = VirtualAPIKey(
        id=key_id,
        user_id=user_id,
        name="Cache Test Key",
        key_prefix=raw_key[:12],
        key_hash=key_hash,
        permissions={},
        is_active=is_active,
        last_used_at=datetime.now(UTC),
        expires_at=expires_at,
        revoked_at=None,
    )
    key.user = user
    key.routing_policy = None
    return svc, raw_key, key, user


@pytest.mark.asyncio
async def test_vkey_cache_hit_skips_db():
    svc, raw_key, key, user = _make_key_and_user()
    cached_payload = {
        "key": {
            "id": str(key.id),
            "user_id": str(key.user_id),
            "name": key.name,
            "key_prefix": key.key_prefix,
            "key_hash": key.key_hash,
            "permissions": {},
            "is_active": True,
            "last_used_at": key.last_used_at.isoformat(),
            "expires_at": None,
            "revoked_at": None,
        },
        "user": {
            "id": str(user.id),
            "email": user.email,
            "is_active": True,
        },
        "routing_policy": None,
    }
    mock_db = AsyncMock()

    with patch("app.services.virtual_key_service.get_cached_json", new=AsyncMock(return_value=cached_payload)):
        authed_key, authed_user = await svc.authenticate_key(mock_db, raw_key)

    assert authed_key.id == key.id
    assert authed_user.id == user.id
    mock_db.execute.assert_not_called()


@pytest.mark.asyncio
async def test_vkey_cache_rejects_suspended_user_and_falls_back_to_db():
    svc, raw_key, key, user = _make_key_and_user(user_active=False)
    cached_payload = {
        "key": {
            "id": str(key.id),
            "user_id": str(key.user_id),
            "name": key.name,
            "key_prefix": key.key_prefix,
            "key_hash": key.key_hash,
            "permissions": {},
            "is_active": True,
            "last_used_at": key.last_used_at.isoformat(),
            "expires_at": None,
            "revoked_at": None,
        },
        "user": {
            "id": str(user.id),
            "email": user.email,
            "is_active": False,
        },
        "routing_policy": None,
    }
    mock_res = MagicMock()
    mock_res.unique.return_value.scalar_one_or_none.return_value = None
    mock_db = AsyncMock()
    mock_db.execute.return_value = mock_res

    with patch("app.services.virtual_key_service.get_cached_json", new=AsyncMock(return_value=cached_payload)):
        with pytest.raises(InvalidVirtualKeyError):
            await svc.authenticate_key(mock_db, raw_key)
    mock_db.execute.assert_called_once()


@pytest.mark.asyncio
async def test_vkey_routing_policy_full_orm_round_trip():
    """Verify real VirtualKeyRoutingPolicy ORM instance serializes and deserializes without AttributeError."""
    svc, raw_key, key, user = _make_key_and_user()
    policy = VirtualKeyRoutingPolicy(
        id=uuid.uuid4(),
        virtual_api_key_id=key.id,
        user_id=user.id,
        routing_mode="custom",
        routing_preset="fast",
        quality_weight=Decimal("0.1000"),
        speed_weight=Decimal("0.6000"),
        availability_weight=Decimal("0.2000"),
        cost_weight=Decimal("0.1000"),
        model_access_profile="restricted",
        required_capabilities=["tools"],
        allowed_providers=["groq"],
        excluded_providers=["openrouter"],
        allowed_models=["groq:llama-3.3-70b-versatile"],
        excluded_models=["gemini:gemini-2.0-flash"],
        preferred_provider="groq",
        preferred_credential_id=uuid.uuid4(),
        minimum_context_window=8192,
        maximum_cost_per_request=Decimal("0.005000"),
        credential_selection_strategy="lowest_latency",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    key.routing_policy = policy

    store: dict[str, object] = {}

    async def fake_get(k: str):
        return store.get(k)

    async def fake_set(k: str, val: object, ttl_seconds: int = 30):
        store[k] = val

    mock_res = MagicMock()
    mock_res.unique.return_value.scalar_one_or_none.return_value = key
    mock_db = AsyncMock()
    mock_db.execute.return_value = mock_res

    with (
        patch("app.services.virtual_key_service.get_cached_json", side_effect=fake_get),
        patch("app.services.virtual_key_service.set_cached_json", side_effect=fake_set),
    ):
        # Cold auth populates cache
        cold_key, _ = await svc.authenticate_key(mock_db, raw_key)
        assert cold_key.routing_policy is not None
        assert len(store) == 1

        # Warm auth reads from cache without hitting DB again
        warm_key, _ = await svc.authenticate_key(mock_db, raw_key)
        assert mock_db.execute.call_count == 1
        assert warm_key.routing_policy is not None
        assert warm_key.routing_policy.virtual_api_key_id == key.id
        assert warm_key.routing_policy.allowed_providers == ["groq"]
        assert warm_key.routing_policy.maximum_cost_per_request == Decimal("0.005000")
        assert warm_key.routing_policy.speed_weight == Decimal("0.6000")


@pytest.mark.asyncio
async def test_vkey_cache_set_failure_does_not_fail_auth():
    svc, raw_key, key, user = _make_key_and_user()
    mock_res = MagicMock()
    mock_res.unique.return_value.scalar_one_or_none.return_value = key
    mock_db = AsyncMock()
    mock_db.execute.return_value = mock_res

    with (
        patch("app.services.virtual_key_service.get_cached_json", new=AsyncMock(return_value=None)),
        patch("app.services.virtual_key_service.set_cached_json", side_effect=RuntimeError("redis down")),
    ):
        authed_key, authed_user = await svc.authenticate_key(mock_db, raw_key)

    assert authed_key.id == key.id
    assert authed_user.id == user.id


@pytest.mark.asyncio
async def test_vkey_cache_invalidated_on_revoke_and_rotate():
    svc, raw_key, key, user = _make_key_and_user()
    mock_db = AsyncMock()
    svc.get_key = AsyncMock(return_value=key)

    with patch("app.services.virtual_key_service.delete_cached_keys", new=AsyncMock()) as mock_del:
        await svc.revoke_key(mock_db, user, key.id)
        mock_del.assert_called_once_with(
            f"relay:cache:vkey:v2:{key.key_hash}",
            f"relay:cache:vkey:{key.key_hash}",
        )

    old_hash = key.key_hash
    with patch("app.services.virtual_key_service.delete_cached_keys", new=AsyncMock()) as mock_del:
        await svc.rotate_key(mock_db, user, key.id)
        mock_del.assert_called_once_with(
            f"relay:cache:vkey:v2:{old_hash}",
            f"relay:cache:vkey:{old_hash}",
        )


@pytest.mark.asyncio
async def test_vkey_redis_outage_fails_open_to_db():
    svc, raw_key, key, user = _make_key_and_user()
    mock_res = MagicMock()
    mock_res.unique.return_value.scalar_one_or_none.return_value = key
    mock_db = AsyncMock()
    mock_db.execute.return_value = mock_res

    with (
        patch("app.services.virtual_key_service.get_cached_json", new=AsyncMock(return_value=None)),
        patch("app.services.virtual_key_service.set_cached_json", new=AsyncMock(return_value=None)),
    ):
        authed_key, authed_user = await svc.authenticate_key(mock_db, raw_key)

    assert authed_key.id == key.id
    assert authed_user.id == user.id
    mock_db.execute.assert_called_once()


@pytest.mark.asyncio
async def test_vkey_expired_in_cache_not_accepted():
    expired = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    svc, raw_key, key, user = _make_key_and_user()
    cached_payload = {
        "key": {
            "id": str(key.id),
            "user_id": str(key.user_id),
            "name": key.name,
            "key_prefix": key.key_prefix,
            "key_hash": key.key_hash,
            "permissions": {},
            "is_active": True,
            "last_used_at": key.last_used_at.isoformat(),
            "expires_at": expired,
            "revoked_at": None,
        },
        "user": {
            "id": str(user.id),
            "email": user.email,
            "is_active": True,
        },
        "routing_policy": None,
    }
    mock_res = MagicMock()
    mock_res.unique.return_value.scalar_one_or_none.return_value = None
    mock_db = AsyncMock()
    mock_db.execute.return_value = mock_res

    with patch("app.services.virtual_key_service.get_cached_json", new=AsyncMock(return_value=cached_payload)):
        with pytest.raises(InvalidVirtualKeyError):
            await svc.authenticate_key(mock_db, raw_key)
    mock_db.execute.assert_called_once()


@pytest.mark.asyncio
async def test_vkey_routing_policy_full_orm_round_trip():
    """Verify real VirtualKeyRoutingPolicy ORM instance serializes and deserializes without AttributeError."""
    svc, raw_key, key, user = _make_key_and_user()
    policy = VirtualKeyRoutingPolicy(
        id=uuid.uuid4(),
        virtual_api_key_id=key.id,
        user_id=user.id,
        routing_mode="custom",
        routing_preset="fast",
        quality_weight=Decimal("0.1000"),
        speed_weight=Decimal("0.6000"),
        availability_weight=Decimal("0.2000"),
        cost_weight=Decimal("0.1000"),
        model_access_profile="restricted",
        required_capabilities=["tools"],
        allowed_providers=["groq"],
        excluded_providers=["openrouter"],
        allowed_models=["groq:llama-3.3-70b-versatile"],
        excluded_models=["gemini:gemini-2.0-flash"],
        preferred_provider="groq",
        preferred_credential_id=uuid.uuid4(),
        minimum_context_window=8192,
        maximum_cost_per_request=Decimal("0.005000"),
        credential_selection_strategy="lowest_latency",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    key.routing_policy = policy

    store: dict[str, object] = {}

    async def fake_get(k: str):
        return store.get(k)

    async def fake_set(k: str, val: object, ttl_seconds: int = 30):
        store[k] = val

    mock_res = MagicMock()
    mock_res.unique.return_value.scalar_one_or_none.return_value = key
    mock_db = AsyncMock()
    mock_db.execute.return_value = mock_res

    with (
        patch("app.services.virtual_key_service.get_cached_json", side_effect=fake_get),
        patch("app.services.virtual_key_service.set_cached_json", side_effect=fake_set),
    ):
        # Cold auth populates cache
        cold_key, _ = await svc.authenticate_key(mock_db, raw_key)
        assert cold_key.routing_policy is not None
        assert len(store) == 1

        # Warm auth reads from cache without hitting DB again
        warm_key, _ = await svc.authenticate_key(mock_db, raw_key)
        assert mock_db.execute.call_count == 1
        assert warm_key.routing_policy is not None
        assert warm_key.routing_policy.virtual_api_key_id == key.id
        assert warm_key.routing_policy.allowed_providers == ["groq"]
        assert warm_key.routing_policy.maximum_cost_per_request == Decimal("0.005000")
        assert warm_key.routing_policy.speed_weight == Decimal("0.6000")


@pytest.mark.asyncio
async def test_vkey_cache_set_failure_does_not_fail_auth():
    svc, raw_key, key, user = _make_key_and_user()
    mock_res = MagicMock()
    mock_res.unique.return_value.scalar_one_or_none.return_value = key
    mock_db = AsyncMock()
    mock_db.execute.return_value = mock_res

    with (
        patch("app.services.virtual_key_service.get_cached_json", new=AsyncMock(return_value=None)),
        patch("app.services.virtual_key_service.set_cached_json", side_effect=RuntimeError("redis down")),
    ):
        authed_key, authed_user = await svc.authenticate_key(mock_db, raw_key)

    assert authed_key.id == key.id
    assert authed_user.id == user.id
