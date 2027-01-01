"""The process waits for an outage at its start, and exits for a refused token.

discord.py is real; only its HTTP request is fake.
"""

import logging
from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, call, patch

import discord
import pytest
from aiohttp import ServerDisconnectedError

from onyx.onyxbot.discord.client import main
from onyx.onyxbot.discord.constants import START_RETRY_INTERVAL

_CLIENT = "onyx.onyxbot.discord.client"


def _response(status: int) -> MagicMock:
    return MagicMock(status=status, reason="error")


_REFUSED = discord.HTTPException(_response(401), "401: Unauthorized")

_USER = {"id": "1", "username": "onyx", "discriminator": "0", "avatar": None}
_APPLICATION = {
    "id": "1",
    "name": "onyx",
    "description": "",
    "icon": None,
    "bot_public": True,
    "bot_require_code_grant": False,
    "verify_key": "",
    "flags": 0,
    "owner": _USER,
}


@pytest.fixture
def sleep() -> Iterator[MagicMock]:
    discord_logger = logging.getLogger("discord")
    handlers = list(discord_logger.handlers)
    with (
        patch("onyx.db.engine.sql_engine.SqlEngine.init_engine"),
        patch("onyx.utils.variable_functionality.set_is_ee_if_available"),
        patch(f"{_CLIENT}.validate_encryption_configuration"),
        patch(f"{_CLIENT}.get_bot_token", return_value="token"),
        patch(f"{_CLIENT}.time.sleep") as sleep,
    ):
        yield sleep
    discord_logger.handlers = handlers


@pytest.mark.parametrize(
    "outage",
    [
        ConnectionRefusedError("refused"),
        TimeoutError(),
        ServerDisconnectedError(),
        discord.DiscordServerError(_response(503), "unavailable"),
        discord.HTTPException(_response(429), "rate limited"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_outage_is_retried_and_refused_token_is_not(
    sleep: MagicMock, outage: Exception
) -> None:
    request = AsyncMock(side_effect=[outage, outage, _REFUSED])
    handler_count = len(logging.getLogger("discord").handlers)

    with (
        patch("discord.http.HTTPClient.request", request),
        pytest.raises(discord.LoginFailure),
    ):
        main()

    assert request.await_count == 3
    assert sleep.call_args_list == [call(START_RETRY_INTERVAL)] * 2
    # Each handler prints each line of discord.py again.
    assert len(logging.getLogger("discord").handlers) == handler_count + 1


def test_failed_first_cache_load_is_retried(sleep: MagicMock) -> None:
    """The load runs in `setup_hook`, after Discord accepted the token."""
    with (
        patch(
            "discord.http.HTTPClient.request",
            AsyncMock(side_effect=[_USER, _APPLICATION, _REFUSED]),
        ),
        patch(
            "onyx.onyxbot.discord.cache.fetch_ee_implementation_or_noop",
            side_effect=ConnectionError("redis is away"),
        ) as read_paused_tenants,
        pytest.raises(discord.LoginFailure),
    ):
        main()

    read_paused_tenants.assert_called_once()
    sleep.assert_called_once_with(START_RETRY_INTERVAL)


@pytest.mark.parametrize(
    "error", [ServerDisconnectedError(), TimeoutError(), discord.GatewayNotFound()]
)
def test_failed_first_gateway_connection_is_retried(
    sleep: MagicMock, error: Exception
) -> None:
    """Discord accepts the token, but its gateway is away."""
    connect = AsyncMock(side_effect=error)
    with (
        patch(
            "discord.http.HTTPClient.request",
            AsyncMock(side_effect=[_USER, _APPLICATION, _REFUSED]),
        ),
        patch("discord.http.HTTPClient.ws_connect", connect),
        patch("discord.backoff.ExponentialBackoff.delay", return_value=0),
        patch("onyx.onyxbot.discord.cache.DiscordCacheManager.refresh_all"),
        pytest.raises(discord.LoginFailure),
    ):
        main()

    connect.assert_awaited_once()
    sleep.assert_called_once_with(START_RETRY_INTERVAL)
