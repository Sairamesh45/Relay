"""The test suite must never open live provider connections."""

import asyncio
import socket

import pytest


def test_external_socket_connection_is_blocked() -> None:
    with socket.socket() as sock, pytest.raises(RuntimeError, match="External network"):
        sock.connect(("203.0.113.1", 443))


@pytest.mark.asyncio
async def test_external_async_connection_is_blocked() -> None:
    with pytest.raises(RuntimeError, match="External network"):
        await asyncio.get_running_loop().create_connection(
            asyncio.Protocol, "203.0.113.1", 443
        )
