"""Fixtures for Discord bot unit tests."""

import random
from unittest.mock import MagicMock

import discord
import pytest


def mock_message(
    content: str = "Test message",
    author_bot: bool = False,
    message_type: discord.MessageType = discord.MessageType.default,
    reference: MagicMock | None = None,
    message_id: int | None = None,
    author_id: int | None = None,
    author_display_name: str | None = None,
    channel: MagicMock | None = None,
) -> MagicMock:
    """Helper to create mock Discord messages."""
    msg = MagicMock(spec=discord.Message)
    msg.id = message_id or random.randint(100000, 999999)
    msg.content = content
    msg.author = MagicMock()
    msg.author.id = author_id or random.randint(100000, 999999)
    msg.author.bot = author_bot
    msg.author.display_name = author_display_name or ("Bot" if author_bot else "User")
    msg.type = message_type
    msg.reference = reference
    if channel is not None:
        msg.channel = channel
    msg.mentions = []
    msg.role_mentions = []
    msg.channel_mentions = []
    return msg


@pytest.fixture
def mock_bot_user() -> MagicMock:
    """Mock Discord bot user."""
    user = MagicMock(spec=discord.ClientUser)
    user.id = 123456789
    user.display_name = "OnyxBot"
    user.bot = True
    return user


@pytest.fixture
def mock_discord_message(mock_bot_user: MagicMock) -> MagicMock:  # noqa: ARG001
    """Mock Discord message for testing."""
    msg = MagicMock(spec=discord.Message)
    msg.id = 555555555
    msg.author = MagicMock()
    msg.author.id = 444444444
    msg.author.bot = False
    msg.author.display_name = "TestUser"
    msg.content = "Hello bot"
    msg.guild = MagicMock()
    msg.guild.id = 987654321
    msg.guild.name = "Test Server"
    msg.channel = MagicMock()
    msg.channel.id = 111111111
    msg.channel.name = "general"
    msg.type = discord.MessageType.default
    msg.mentions = []
    msg.role_mentions = []
    msg.channel_mentions = []
    msg.reference = None
    return msg


@pytest.fixture
def mock_thread_forum_parent() -> MagicMock:
    """Mock thread with ForumChannel parent (special case)."""
    thread = MagicMock(spec=discord.Thread)
    thread.id = 777777777
    thread.name = "Forum Post"
    thread.parent = MagicMock(spec=discord.ForumChannel)
    thread.parent.id = 222222222
    return thread


@pytest.fixture
def mock_message_with_bot_mention(mock_bot_user: MagicMock) -> MagicMock:
    """Message that mentions the bot."""
    msg = MagicMock(spec=discord.Message)
    msg.id = 888888888
    msg.mentions = [mock_bot_user]
    msg.author = MagicMock()
    msg.author.id = 444444444
    msg.author.bot = False
    msg.author.display_name = "TestUser"
    msg.type = discord.MessageType.default
    msg.content = f"<@{mock_bot_user.id}> hello"
    msg.reference = None
    msg.guild = MagicMock()
    msg.guild.id = 987654321
    msg.channel = MagicMock()
    msg.channel.id = 111111111
    msg.role_mentions = []
    msg.channel_mentions = []
    return msg
