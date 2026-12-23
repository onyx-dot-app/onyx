import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from discord import Client
from discord.errors import DiscordServerError
from discord.flags import Intents
from discord.http import Route

from onyx.connectors.discord.connector import _retry_service_unavailable


def _server_error(status: int, **headers: str) -> DiscordServerError:
    response = MagicMock(status=status, reason="error", headers=headers)
    return DiscordServerError(response, "error")


def _read_messages(*answers: object) -> tuple[object, AsyncMock]:
    """The answer of a message read, sent through the client's own HTTP layer."""

    async def read() -> tuple[object, AsyncMock]:
        client = Client(intents=Intents.none())
        send = AsyncMock(side_effect=answers)
        with (
            patch.object(client.http, "request", send),
            patch("onyx.connectors.discord.connector.asyncio.sleep", AsyncMock()),
        ):
            _retry_service_unavailable(client)
            return await client.http.logs_from(1, 100), send

    return asyncio.run(read())


def test_a_503_is_sent_again() -> None:
    messages, send = _read_messages(_server_error(503), [])

    assert messages == []
    assert send.await_count == 2
    first, second = send.await_args_list
    assert first == second
    assert isinstance(first.args[0], Route)


def test_a_lasting_503_raises() -> None:
    with pytest.raises(DiscordServerError):
        _read_messages(*[_server_error(503)] * 5)


def test_another_server_error_is_not_sent_again() -> None:
    with pytest.raises(DiscordServerError) as raised:
        _read_messages(_server_error(500), [])
    assert raised.value.status == 500


def test_the_wait_is_the_one_that_discord_asks_for() -> None:
    with patch(
        "onyx.connectors.discord.connector.bound_server_wait", return_value=30.0
    ) as wait:
        _read_messages(_server_error(503, **{"Retry-After": "30"}), [])
    wait.assert_called_once_with(30.0, "discord")
