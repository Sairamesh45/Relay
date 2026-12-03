"""Regression tests for VirtualKeyService Redis authentication cache."""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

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
async def test_vkey_cache_invalidated_on_revoke_and_rotate():
    svc, raw_key, key, user = _make_key_and_user()
    mock_db = AsyncMock()
    svc.get_key = AsyncMock(return_value=key)

    with patch("app.services.virtual_key_service.delete_cached_keys", new=AsyncMock()) as mock_del:
        await svc.revoke_key(mock_db, user, key.id)
        mock_del.assert_called_once_with(f"relay:cache:vkey:{key.key_hash}")

    old_hash = key.key_hash
    with patch("app.services.virtual_key_service.delete_cached_keys", new=AsyncMock()) as mock_del:
        await svc.rotate_key(mock_db, user, key.id)
        mock_del.assert_called_once_with(f"relay:cache:vkey:{old_hash}")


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
