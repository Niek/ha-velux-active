"""Tests for pyatmo authentication compatibility."""

import asyncio
import time
from typing import Any

import pytest
from velux_active.api import OAuthTokens, VeluxActiveAuth

import client


class FakeSuccessfulResponse:
    """Minimal successful response accepted by pyatmo."""

    def __init__(self) -> None:
        self.status = 200
        self.ok = True
        self.headers = {"content-type": "application/json"}

    async def read(self) -> bytes:
        return b"{}"


@pytest.mark.parametrize("auth_class", [VeluxActiveAuth, client.VeluxAsyncAuth])
async def test_process_response_accepts_request_params(auth_class: type[Any]) -> None:
    """Accept the request context passed by pyatmo 9.9 and later."""
    auth = object.__new__(auth_class)
    response = FakeSuccessfulResponse()

    result = await auth.process_response(
        response,
        "https://api.netatmo.com/api/homesdata",
        params={"home_id": "home1"},
    )

    assert result is response


async def test_concurrent_access_token_requests_refresh_once() -> None:
    """Concurrent callers hitting an expired token share one refresh request."""
    auth = VeluxActiveAuth(
        websession=object(),  # type: ignore[arg-type]
        username="user@example.com",
        password="password",
        initial_tokens=OAuthTokens(
            access_token="expired",
            refresh_token="refresh-1",
            expires_at=0,
        ),
    )
    refresh_calls = 0

    async def fake_refresh() -> OAuthTokens:
        nonlocal refresh_calls
        refresh_calls += 1
        await asyncio.sleep(0.02)
        auth._tokens = OAuthTokens(
            access_token="fresh-token",
            refresh_token="refresh-2",
            expires_at=int(time.time()) + 3600,
        )
        return auth._tokens

    auth.async_refresh = fake_refresh  # type: ignore[method-assign]

    tokens = await asyncio.gather(
        auth.async_get_access_token(),
        auth.async_get_access_token(),
        auth.async_get_access_token(),
    )

    assert tokens == ["fresh-token", "fresh-token", "fresh-token"]
    assert refresh_calls == 1
