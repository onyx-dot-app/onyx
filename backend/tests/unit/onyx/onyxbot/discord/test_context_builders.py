"""Unit tests for Discord bot context builders.

Tests the thread and reply context building logic with mocked Discord API.
"""

from collections.abc import AsyncIterator, Sequence
from functools import partial
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from onyx.chat.models import ChatFullResponse
from onyx.onyxbot.discord.api_client import OnyxAPIClient
from onyx.onyxbot.discord.constants import MAX_CONTEXT_MESSAGES
from onyx.onyxbot.discord.handle_message import (
    _build_conversation_context,
    _build_reply_chain_context,
    _build_thread_context,
    _format_messages_as_context,
    format_message_content,
    process_chat_message,
)
from tests.unit.onyx.onyxbot.discord.conftest import mock_message

# Discord gives a thread the ID of its starter message, so the starter sorts first.
THREAD_ID = 1000


def _context(*lines: str) -> str:
    return (
        "You are a Discord bot named OnyxBot.\n"
        'Always assume that [user] is the same as the "Current message" author.'
        "Conversation history:\n"
        "---\n" + "\n".join(lines) + "\n---"
    )


def _reference(message_id: int | None) -> MagicMock:
    reference = MagicMock(spec=discord.MessageReference)
    reference.message_id = message_id
    return reference


def _fetch_from(messages: Sequence[MagicMock]) -> AsyncMock:
    by_id = {message.id: message for message in messages}

    async def fetch_message(message_id: int) -> MagicMock:
        if message_id not in by_id:
            raise discord.NotFound(MagicMock(), "Not found")
        return by_id[message_id]

    return AsyncMock(side_effect=fetch_message)


def _thread(
    history: Sequence[MagicMock],
    parent_messages: Sequence[MagicMock] = (),
    parent_type: type = discord.TextChannel,
) -> MagicMock:
    """A thread whose history obeys `limit`, `before` and `oldest_first`."""
    thread = MagicMock(spec=discord.Thread)
    thread.id = THREAD_ID
    thread.name = "Test Thread"
    thread.parent = MagicMock(spec=parent_type)
    thread.parent.fetch_message = _fetch_from(parent_messages)

    async def read_history(
        *,
        limit: int | None = 100,
        before: discord.abc.Snowflake | None = None,
        oldest_first: bool = False,
    ) -> AsyncIterator[MagicMock]:
        ordered = sorted(
            (m for m in history if before is None or m.id < before.id),
            key=lambda m: m.id,
            reverse=not oldest_first,
        )
        for message in ordered[:limit]:
            yield message

    thread.history = read_history
    return thread


def _message_in(
    channel: MagicMock, message_id: int = 9999, reply_to: int | None = None
) -> MagicMock:
    return mock_message(
        content="Current message",
        message_id=message_id,
        reference=_reference(reply_to) if reply_to is not None else None,
        channel=channel,
    )


def _text_channel(messages: Sequence[MagicMock] = ()) -> MagicMock:
    channel = MagicMock(spec=discord.TextChannel)
    channel.name = "general"
    channel.fetch_message = _fetch_from(messages)
    return channel


class TestThreadContextBuilder:
    """Tests for _build_thread_context function."""

    @pytest.mark.asyncio
    async def test_messages_are_chronological_and_exclude_the_current_one(
        self, mock_bot_user: MagicMock
    ) -> None:
        current = mock_message(content="Current message", message_id=1004)
        thread = _thread(
            [
                mock_message(content="User msg 1", message_id=1001),
                mock_message(
                    content="Bot response", message_id=1002, author_id=mock_bot_user.id
                ),
                mock_message(content="User msg 2", message_id=1003),
                current,
            ]
        )
        current.channel = thread

        assert await _build_thread_context(current, mock_bot_user) == _context(
            "@User: User msg 1", "OnyxBot: Bot response", "@User: User msg 2"
        )

    @pytest.mark.asyncio
    async def test_keeps_only_the_most_recent_messages(
        self, mock_bot_user: MagicMock
    ) -> None:
        total = MAX_CONTEXT_MESSAGES * 2
        thread = _thread(
            [
                mock_message(content=f"Message {i}", message_id=1001 + i)
                for i in range(total)
            ]
        )

        result = await _build_thread_context(_message_in(thread), mock_bot_user)

        assert result == _context(
            *(f"@User: Message {i}" for i in range(total - MAX_CONTEXT_MESSAGES, total))
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("later_count", [0, 3, MAX_CONTEXT_MESSAGES])
    async def test_outbound_prompt_keeps_history_before_the_triggering_message(
        self, mock_bot_user: MagicMock, later_count: int
    ) -> None:
        # Use the actual discord.py history implementation, replacing just the
        # network transport and message construction. Messages may arrive while
        # the bot is awaiting the reaction or other API calls.
        thread = _thread([], parent_type=discord.ForumChannel)
        current = _message_in(thread, message_id=2000)
        earlier = [
            mock_message(
                content=f"Earlier message {i}",
                message_id=current.id - MAX_CONTEXT_MESSAGES + i,
            )
            for i in range(MAX_CONTEXT_MESSAGES)
        ]
        later = [
            mock_message(content=f"Later message {i}", message_id=current.id + i + 1)
            for i in range(later_count)
        ]
        messages = {m.id: m for m in [*earlier, current, *later]}

        async def logs_from(
            channel_id: int, limit: int, *, before: int | None = None
        ) -> list[dict[str, str]]:
            assert channel_id == THREAD_ID
            ids = sorted(
                (mid for mid in messages if before is None or mid < before),
                reverse=True,
            )
            return [{"id": str(mid)} for mid in ids[:limit]]

        thread._get_channel = AsyncMock(return_value=thread)
        thread._state.http.logs_from = AsyncMock(side_effect=logs_from)

        def create_message(
            *, channel: discord.Thread, data: dict[str, str]
        ) -> MagicMock:
            assert channel is thread
            return messages[int(data["id"])]

        thread._state.create_message = MagicMock(side_effect=create_message)
        thread.history = partial(discord.Thread.history, thread)

        api_client = MagicMock(spec=OnyxAPIClient)
        api_client.send_chat_message.return_value = MagicMock(
            spec=ChatFullResponse,
            answer="Answer",
            citation_info=None,
            top_documents=None,
        )

        await process_chat_message(
            current, "test-key", None, False, api_client, mock_bot_user
        )

        api_client.send_chat_message.assert_awaited_once_with(
            message=(
                _context(*(f"@User: {m.content}" for m in earlier))
                + "\n\nForum post title: Test Thread"
                + "\n\nCurrent message from @User: Current message"
            ),
            api_key="test-key",
            persona_id=None,
        )
        thread._state.http.logs_from.assert_awaited_once_with(
            THREAD_ID, MAX_CONTEXT_MESSAGES, before=current.id
        )
        thread.send.assert_awaited_once_with("Answer")

    @pytest.mark.asyncio
    async def test_includes_the_starter_and_its_reply_chain(
        self, mock_bot_user: MagicMock
    ) -> None:
        thread = _thread(
            [mock_message(content="Reply", message_id=1001)],
            parent_messages=[
                mock_message(content="First", message_id=800),
                mock_message(
                    content="Second", message_id=900, reference=_reference(800)
                ),
                mock_message(
                    content="Starter", message_id=THREAD_ID, reference=_reference(900)
                ),
            ],
        )

        result = await _build_thread_context(_message_in(thread), mock_bot_user)

        assert result == _context(
            "@User: First", "@User: Second", "@User: Starter", "@User: Reply"
        )

    @pytest.mark.asyncio
    async def test_starter_already_in_history_is_not_duplicated(
        self, mock_bot_user: MagicMock
    ) -> None:
        starter = mock_message(content="Starter", message_id=THREAD_ID)
        thread = _thread(
            [starter, mock_message(content="Reply", message_id=1001)],
            parent_messages=[starter],
        )

        result = await _build_thread_context(_message_in(thread), mock_bot_user)

        assert result == _context("@User: Starter", "@User: Reply")

    @pytest.mark.asyncio
    async def test_filters_system_messages(self, mock_bot_user: MagicMock) -> None:
        thread = _thread(
            [
                mock_message(content="Normal", message_id=1001),
                mock_message(
                    content="System notice",
                    message_id=1002,
                    message_type=discord.MessageType.pins_add,
                ),
                mock_message(
                    content="Reply",
                    message_id=1003,
                    message_type=discord.MessageType.reply,
                ),
            ]
        )

        result = await _build_thread_context(_message_in(thread), mock_bot_user)

        assert result == _context("@User: Normal", "@User: Reply")

    @pytest.mark.asyncio
    async def test_only_system_messages_returns_none(
        self, mock_bot_user: MagicMock
    ) -> None:
        thread = _thread(
            [
                mock_message(
                    content="System notice",
                    message_id=1001,
                    message_type=discord.MessageType.pins_add,
                )
            ]
        )

        assert await _build_thread_context(_message_in(thread), mock_bot_user) is None

    @pytest.mark.asyncio
    async def test_forum_thread_does_not_fetch_a_starter(
        self, mock_bot_user: MagicMock
    ) -> None:
        thread = _thread(
            [mock_message(content="Forum reply", message_id=1001)],
            parent_type=discord.ForumChannel,
        )

        result = await _build_thread_context(_message_in(thread), mock_bot_user)

        assert result == _context("@User: Forum reply")
        thread.parent.fetch_message.assert_not_called()

    @pytest.mark.asyncio
    async def test_deleted_starter_keeps_the_history(
        self, mock_bot_user: MagicMock
    ) -> None:
        thread = _thread([mock_message(content="Reply", message_id=1001)])

        result = await _build_thread_context(_message_in(thread), mock_bot_user)

        assert result == _context("@User: Reply")
        thread.parent.fetch_message.assert_awaited_once_with(THREAD_ID)


class TestReplyChainContextBuilder:
    """Tests for _build_reply_chain_context function."""

    @pytest.mark.asyncio
    async def test_chain_is_followed_and_chronological(
        self, mock_bot_user: MagicMock
    ) -> None:
        channel = _text_channel(
            [
                mock_message(content="First", message_id=1),
                mock_message(content="Second", message_id=2, reference=_reference(1)),
                mock_message(content="Third", message_id=3, reference=_reference(2)),
            ]
        )

        result = await _build_reply_chain_context(
            _message_in(channel, reply_to=3), mock_bot_user
        )

        assert result == _context("@User: First", "@User: Second", "@User: Third")

    @pytest.mark.asyncio
    async def test_chain_stops_at_the_limit(self, mock_bot_user: MagicMock) -> None:
        total = MAX_CONTEXT_MESSAGES + 5
        channel = _text_channel(
            [
                mock_message(
                    content=f"Message {i}",
                    message_id=i,
                    reference=_reference(i - 1) if i > 1 else None,
                )
                for i in range(1, total + 1)
            ]
        )

        result = await _build_reply_chain_context(
            _message_in(channel, reply_to=total), mock_bot_user
        )

        assert result == _context(
            *(
                f"@User: Message {i}"
                for i in range(total - MAX_CONTEXT_MESSAGES + 1, total + 1)
            )
        )

    @pytest.mark.asyncio
    async def test_deleted_ancestor_keeps_the_partial_chain(
        self, mock_bot_user: MagicMock
    ) -> None:
        channel = _text_channel(
            [mock_message(content="Parent", message_id=2, reference=_reference(1))]
        )

        result = await _build_reply_chain_context(
            _message_in(channel, reply_to=2), mock_bot_user
        )

        assert result == _context("@User: Parent")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [
            discord.NotFound(MagicMock(), "Not found"),
            discord.HTTPException(MagicMock(), "HTTP error"),
        ],
    )
    async def test_failed_parent_fetch_returns_none(
        self, mock_bot_user: MagicMock, error: discord.HTTPException
    ) -> None:
        channel = _text_channel()
        channel.fetch_message = AsyncMock(side_effect=error)

        result = await _build_reply_chain_context(
            _message_in(channel, reply_to=100), mock_bot_user
        )

        assert result is None
        channel.fetch_message.assert_awaited_once_with(100)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reference", [None, _reference(None)])
    async def test_message_without_a_parent_returns_none(
        self, mock_bot_user: MagicMock, reference: MagicMock | None
    ) -> None:
        message = _message_in(_text_channel())
        message.reference = reference

        assert await _build_reply_chain_context(message, mock_bot_user) is None
        message.channel.fetch_message.assert_not_called()


class TestConversationContext:
    """Tests for the choice between thread and reply context."""

    @pytest.mark.asyncio
    async def test_reply_in_a_thread_uses_the_thread_history(
        self, mock_bot_user: MagicMock
    ) -> None:
        thread = _thread(
            [
                mock_message(content="Thread msg 1", message_id=1001),
                mock_message(content="Thread msg 2", message_id=1002),
            ]
        )

        result = await _build_conversation_context(
            _message_in(thread, reply_to=1002), mock_bot_user
        )

        assert result == _context("@User: Thread msg 1", "@User: Thread msg 2")

    @pytest.mark.asyncio
    async def test_reply_in_a_channel_uses_the_reply_chain(
        self, mock_bot_user: MagicMock
    ) -> None:
        channel = _text_channel([mock_message(content="Parent", message_id=100)])

        result = await _build_conversation_context(
            _message_in(channel, reply_to=100), mock_bot_user
        )

        assert result == _context("@User: Parent")

    @pytest.mark.asyncio
    async def test_plain_channel_message_has_no_context(
        self, mock_bot_user: MagicMock
    ) -> None:
        message = _message_in(_text_channel())

        assert await _build_conversation_context(message, mock_bot_user) is None


class TestContextFormatting:
    """Tests for context formatting."""

    def test_format_message_content_mentions(self) -> None:
        """Messages with <@123> mentions are converted to @username."""
        msg = MagicMock(spec=discord.Message)
        msg.content = "Hello <@123456789> how are you?"

        user = MagicMock()
        user.id = 123456789
        user.display_name = "TestUser"
        msg.mentions = [user]
        msg.role_mentions = []
        msg.channel_mentions = []

        result = format_message_content(msg)
        assert result == "Hello @TestUser how are you?"

    def test_format_message_content_roles(self) -> None:
        """Messages with <@&456> roles are converted to @rolename."""
        msg = MagicMock(spec=discord.Message)
        msg.content = "Attention <@&456789> members"

        role = MagicMock()
        role.id = 456789
        role.name = "Moderators"
        msg.mentions = []
        msg.role_mentions = [role]
        msg.channel_mentions = []

        result = format_message_content(msg)
        assert result == "Attention @Moderators members"

    def test_format_message_content_channels(self) -> None:
        """Messages with <#789> channels are converted to #channelname."""
        msg = MagicMock(spec=discord.Message)
        msg.content = "Check out <#789012>"

        channel = MagicMock()
        channel.id = 789012
        channel.name = "announcements"
        msg.mentions = []
        msg.role_mentions = []
        msg.channel_mentions = [channel]

        result = format_message_content(msg)
        assert result == "Check out #announcements"

    def test_context_format_senders(self, mock_bot_user: MagicMock) -> None:
        """Users get their display name; the bot is always OnyxBot."""
        messages: list[Any] = [
            mock_message(content="Hello bot", author_display_name="TestUser"),
            mock_message(
                content="Hello user",
                author_id=mock_bot_user.id,
                author_display_name="Renamed bot",
            ),
        ]

        assert _format_messages_as_context(messages, mock_bot_user) == _context(
            "@TestUser: Hello bot", "OnyxBot: Hello user"
        )
