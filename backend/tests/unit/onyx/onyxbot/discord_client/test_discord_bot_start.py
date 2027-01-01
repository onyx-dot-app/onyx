"""The process waits for an outage at its start, and exits for a refused token.

discord.py is real; only its HTTP request is fake.
"""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from aiohttp import ServerDisconnectedError

from onyx.onyxbot.discord.client import main
from onyx.onyxbot.discord.constants import START_RETRY_INTERVAL
from onyx.onyxbot.discord.exceptions import CacheError

_CLIENT = "onyx.onyxbot.discord.client"


def _response(status: int) -> MagicMock:
    return MagicMock(status=status, reason="error")


@pytest.mark.parametrize(
    "outage",
    [
        ConnectionRefusedError("refused"),
        TimeoutError(),
        ServerDisconnectedError(),
        discord.DiscordServerError(_response(503), "unavailable"),
        discord.HTTPException(_response(429), "rate limited"),
        CacheError("redis is away"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_outage_is_retried_and_refused_token_is_not(outage: Exception) -> None:
    refused = discord.HTTPException(_response(401), "401: Unauthorized")
    request = AsyncMock(side_effect=[outage, outage, refused])
    discord_logger = logging.getLogger("discord")
    handlers = list(discord_logger.handlers)
    try:
        with (
            patch("onyx.db.engine.sql_engine.SqlEngine.init_engine"),
            patch("onyx.utils.variable_functionality.set_is_ee_if_available"),
            patch(f"{_CLIENT}.validate_encryption_configuration"),
            patch(f"{_CLIENT}.get_bot_token", return_value="token"),
            patch(f"{_CLIENT}.time.sleep") as sleep,
            patch("discord.http.HTTPClient.request", request),
            pytest.raises(discord.LoginFailure),
        ):
            main()

        assert request.await_count == 3
        assert [call.args for call in sleep.call_args_list] == [
            (START_RETRY_INTERVAL,)
        ] * 2
        # Each handler prints each line of discord.py again.
        assert len(discord_logger.handlers) == len(handlers) + 1
    finally:
        discord_logger.handlers = handlers
