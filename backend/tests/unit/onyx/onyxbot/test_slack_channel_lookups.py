"""An ordinary channel message costs no Slack call, and each channel rule still
gives the same decision with an empty, a filled and an old channel name cache."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from slack_sdk.errors import SlackApiError
from slack_sdk.web import SlackResponse

from onyx.onyxbot.slack import listener, utils
from onyx.onyxbot.slack.handlers import handle_message
from onyx.onyxbot.slack.models import ChannelType
from tests.unit.fakes import FakeCache

_BOT_ID = 7
_TAG = "<@UONYX>"

_CONFIGS: dict[str | None, dict[str, Any]] = {
    None: {"channel_name": None, "respond_tag_only": True},
    "open": {"channel_name": "open"},
    "bots": {"channel_name": "bots", "respond_to_bots": True},
    "bots-tag-only": {"respond_to_bots": True, "respond_tag_only": True},
    "off": {"disabled": True},
    "listed": {"respond_member_group_list": ["ann@example.com"]},
    "questions": {"answer_filters": ["questionmark_prefilter"]},
    "tags-in-threads": {"require_tag_in_threads": True},
    "private-answers": {"is_ephemeral": True},
}

_ORDINARY = {"type": "message", "channel_type": "channel", "text": "lunch is ready"}
_MENTION = {"type": "app_mention", "text": f"{_TAG} what is new"}
_DM = {"type": "message", "channel_type": "im", "text": "what is new"}
_GROUP_DM = {"type": "message", "channel_type": "mpim", "text": "what is new"}
_THREAD_REPLY = {**_ORDINARY, "thread_ts": "1.0"}
_BOT = {**_ORDINARY, "subtype": "bot_message", "bot_id": "BCI"}


def _response(data: dict[str, Any]) -> SlackResponse:
    return SlackResponse(
        client=None,
        http_verb="POST",
        api_url="",
        req_args={},
        data={"ok": True, **data},
        headers={},
        status_code=200,
    )


class _Bot:
    """The real event path up to the answer, with a fake Slack and cache."""

    def __init__(self) -> None:
        self.channel: dict[str, Any] = {"id": "C1", "name": "random"}
        self.channel["is_channel"] = True
        self.cache = FakeCache()
        self.answer = MagicMock(return_value=False)
        self.web = MagicMock()
        self.web.conversations_info.side_effect = lambda **_: _response(
            {"channel": dict(self.channel)}
        )
        self.web.users_info.side_effect = lambda user: _response(
            {"user": {"id": user, "real_name": "Ann", "profile": {}}}
        )
        self.web.conversations_replies.side_effect = lambda **_: _response(
            {"messages": [{"user": "U1", "text": "earlier"}]}
        )
        self.client = MagicMock(slack_bot_id=_BOT_ID, web_client=self.web)

    def send(self, event: dict[str, Any]) -> bool:
        """Deliver an event. True if the bot answers it."""
        payload = {"event": {"user": "U1", "channel": "C1", "ts": "9.0", **event}}
        return self._process("events_api", payload)

    def command(self) -> bool:
        payload = {
            "channel_id": "C1",
            "channel_name": self.channel["name"],
            "text": "what is new",
            "user_id": "U1",
        }
        return self._process("slash_commands", payload)

    def _process(self, req_type: str, payload: dict[str, Any]) -> bool:
        self.web.reset_mock()
        self.answer.reset_mock()
        listener.process_message(MagicMock(type=req_type, payload=payload), self.client)
        return self.answer.called

    @property
    def lookups(self) -> tuple[int, int]:
        return self.web.conversations_info.call_count, self.web.users_info.call_count


@contextmanager
def _session() -> Iterator[MagicMock]:
    yield MagicMock()


@pytest.fixture
def bot(monkeypatch: pytest.MonkeyPatch) -> _Bot:
    fake = _Bot()

    def config(**kwargs: Any) -> MagicMock:
        name = kwargs["channel_name"]
        return MagicMock(channel_config=_CONFIGS.get(name, _CONFIGS[None]))

    monkeypatch.setattr(utils, "get_cache_backend", lambda: fake.cache)
    monkeypatch.setattr(utils, "_ONYX_BOT_MESSAGE_COUNT", 0)
    monkeypatch.setattr(listener, "get_session_with_current_tenant", _session)
    monkeypatch.setattr(listener, "fetch_slack_bot_or_none", MagicMock())
    monkeypatch.setattr(
        listener, "get_slack_channel_config_for_bot_and_channel", config
    )
    for module in (listener, utils):
        monkeypatch.setattr(
            module, "get_onyx_bot_auth_ids", lambda *_, **__: ("UONYX", "BONYX")
        )
    monkeypatch.setattr(
        handle_message,
        "fetch_slack_user_ids_from_emails",
        lambda _emails, _client: (["UANN"], []),
    )
    monkeypatch.setattr(
        handle_message, "handle_standard_answers", MagicMock(return_value=False)
    )
    monkeypatch.setattr(handle_message, "handle_regular_answer", fake.answer)
    monkeypatch.setattr(handle_message, "handle_agent_answer", fake.answer)
    return fake


@pytest.fixture
def agent_bot(bot: _Bot, monkeypatch: pytest.MonkeyPatch) -> _Bot:
    """The bot that answers untagged replies in the threads it answered."""
    monkeypatch.setattr(listener, "SLACKBOT_V2_ENABLED", True)
    monkeypatch.setattr(handle_message, "SLACKBOT_V2_ENABLED", True)
    monkeypatch.setattr(
        listener, "bot_is_in_thread", lambda *key: key == (_BOT_ID, "C1", "1.0")
    )
    return bot


@pytest.mark.parametrize(
    ("channel_name", "event", "answers"),
    [
        # The default config is tag-only.
        ("random", _ORDINARY, False),
        ("random", _MENTION, True),
        ("random", {**_MENTION, "thread_ts": "1.0"}, True),
        ("random", {**_ORDINARY, "thread_ts": "1.0"}, False),
        ("random", {**_ORDINARY, "text": f"{_TAG} what is new"}, False),
        ("random", {**_ORDINARY, "subtype": "channel_join"}, False),
        ("random", _DM, True),
        ("random", {**_DM, "thread_ts": "1.0"}, True),
        ("random", _GROUP_DM, False),
        ("random", _BOT, False),
        ("random", {**_BOT, **_MENTION}, True),
        ("open", _ORDINARY, True),
        ("open", _GROUP_DM, True),
        ("open", {**_ORDINARY, "thread_ts": "1.0"}, False),
        ("open", _BOT, False),
        ("bots", _BOT, True),
        ("bots", _ORDINARY, True),
        ("bots-tag-only", _BOT, False),
        ("bots-tag-only", {**_BOT, **_MENTION}, True),
        ("off", _ORDINARY, False),
        ("off", _MENTION, False),
        ("off", _DM, False),
        ("listed", _ORDINARY, False),
        ("listed", _MENTION, False),
        ("listed", {**_ORDINARY, "user": "UANN"}, True),
        ("listed", {**_MENTION, "user": "UANN"}, True),
        ("questions", _ORDINARY, False),
        ("questions", {**_ORDINARY, "text": "lunch?"}, True),
        ("questions", _MENTION, True),
    ],
)
def test_channel_rules_decide_the_same_with_and_without_a_known_name(
    bot: _Bot, channel_name: str, event: dict[str, Any], answers: bool
) -> None:
    bot.channel["name"] = channel_name

    assert [bot.send(event) for _ in range(3)] == [answers] * 3


@pytest.mark.parametrize(
    ("channel_name", "event", "answers"),
    [
        # Tag-only holds for the start of a thread, not for its replies.
        ("random", _THREAD_REPLY, True),
        ("random", {**_THREAD_REPLY, "channel_type": "mpim"}, True),
        ("random", {**_THREAD_REPLY, "text": "", "files": [{"id": "F1"}]}, True),
        ("random", {**_THREAD_REPLY, "thread_ts": "2.0"}, False),
        ("random", _ORDINARY, False),
        ("random", _MENTION, True),
        ("random", _DM, True),
        ("open", _THREAD_REPLY, True),
        ("questions", _THREAD_REPLY, True),
        ("listed", _THREAD_REPLY, False),
        ("listed", {**_THREAD_REPLY, "user": "UANN"}, True),
        ("off", _THREAD_REPLY, False),
        ("tags-in-threads", _THREAD_REPLY, False),
        ("tags-in-threads", {**_MENTION, "thread_ts": "1.0"}, True),
        ("private-answers", _THREAD_REPLY, False),
        ("private-answers", {**_MENTION, "thread_ts": "1.0"}, True),
        # Another bot in the thread, and the bot itself.
        ("random", {**_THREAD_REPLY, **_BOT, "thread_ts": "1.0"}, False),
        ("bots", {**_THREAD_REPLY, **_BOT, "thread_ts": "1.0"}, True),
        ("bots", {**_THREAD_REPLY, "bot_id": "BONYX"}, False),
        # An edit and a removal have no text of their own.
        ("open", {**_THREAD_REPLY, "subtype": "message_changed"}, False),
        ("open", {**_THREAD_REPLY, "subtype": "message_changed", "text": ""}, False),
        ("open", {**_THREAD_REPLY, "subtype": "message_deleted"}, False),
    ],
)
def test_agent_rules_decide_the_same_with_and_without_a_known_name(
    agent_bot: _Bot, channel_name: str, event: dict[str, Any], answers: bool
) -> None:
    agent_bot.channel["name"] = channel_name

    assert [agent_bot.send(event) for _ in range(3)] == [answers] * 3


@pytest.mark.parametrize("old_name", ["off", "tags-in-threads", "private-answers"])
@pytest.mark.parametrize(
    ("new_name", "event"),
    [
        ("random", _THREAD_REPLY),
        ("bots", {**_THREAD_REPLY, **_BOT, "thread_ts": "1.0"}),
    ],
)
def test_old_channel_name_never_drops_a_reply_in_an_active_thread(
    agent_bot: _Bot, old_name: str, new_name: str, event: dict[str, Any]
) -> None:
    agent_bot.channel["name"] = old_name
    assert not agent_bot.send(event)

    agent_bot.channel["name"] = new_name
    # The remembered name is still the old one.
    assert utils.recall_channel_name(_BOT_ID, "C1") == old_name
    assert agent_bot.send(event)


def test_shortcut_answers_with_one_more_channel_lookup(agent_bot: _Bot) -> None:
    payload = {
        "type": "message_action",
        "callback_id": listener.ASK_ONYX_SHORTCUT_CALLBACK_ID,
        "channel": {"id": "C1", "name": "random"},
        "user": {"id": "U2"},
        "message": {"ts": "5.0", "user": "U1", "text": "lunch is ready"},
    }
    with patch.object(listener, "_check_tenant_gated", return_value=False):
        listener.create_process_slack_event()(
            agent_bot.client, MagicMock(type="interactive", payload=payload)
        )

    agent_bot.answer.assert_called_once()
    # The first lookup asks if the bot is in the conversation.
    assert agent_bot.lookups[0] == 2


@pytest.mark.parametrize(
    ("channel_name", "answers"), [("random", True), ("open", True), ("off", False)]
)
def test_slash_command(bot: _Bot, channel_name: str, answers: bool) -> None:
    bot.channel["name"] = channel_name

    assert [bot.command() for _ in range(2)] == [answers] * 2


@pytest.mark.parametrize("event", [_ORDINARY, _GROUP_DM, _BOT])
def test_ignored_message_asks_slack_only_for_an_unknown_channel(
    bot: _Bot, event: dict[str, Any]
) -> None:
    bot.send(event)
    assert bot.lookups == (1, 0)

    for _ in range(5):
        bot.send(event)
        assert bot.lookups == (0, 0)
    assert bot.cache.expiries == dict.fromkeys(bot.cache.store, 5 * 60)


def test_bot_posts_in_a_channel_that_answers_bots(bot: _Bot) -> None:
    bot.channel["name"] = "bots-tag-only"
    bot.send(_BOT)
    assert not bot.send(_BOT)
    assert bot.lookups == (0, 0)

    bot.channel["name"] = "bots"
    bot.send(_MENTION)
    assert bot.send(_BOT)
    assert bot.lookups == (1, 1)


def test_each_bot_has_its_own_channel_names(bot: _Bot) -> None:
    """A shared channel can have another name in each workspace."""
    bot.send(_ORDINARY)
    bot.client.slack_bot_id = _BOT_ID + 1

    bot.send(_ORDINARY)
    assert bot.lookups == (1, 0)


def test_answered_message_looks_up_the_channel_and_the_sender_once(bot: _Bot) -> None:
    for _ in range(2):
        assert bot.send(_MENTION)
        assert bot.lookups == (1, 1)
    assert bot.answer.call_args.kwargs["message_info"].channel_name == "random"


@pytest.mark.parametrize("event", [_ORDINARY, _BOT])
def test_renamed_channel_never_answers_under_its_old_config(
    bot: _Bot, event: dict[str, Any]
) -> None:
    bot.channel["name"] = "bots"
    assert bot.send(event)

    bot.channel["name"] = "random"
    assert not bot.send(event)


def test_rename_reaches_tags_at_once_and_a_tag_refreshes_the_name(bot: _Bot) -> None:
    bot.channel["name"] = "off"
    assert not bot.send(_ORDINARY)

    bot.channel["name"] = "open"
    assert not bot.send(_ORDINARY)
    # The tag asks Slack, so it also corrects the name for the next message.
    assert bot.send(_MENTION)
    assert bot.send(_ORDINARY)


def test_converted_channel_uses_its_new_type(bot: _Bot) -> None:
    def channel_type() -> ChannelType:
        assert bot.send(_MENTION)
        return bot.answer.call_args.kwargs["message_info"].slack_context.channel_type

    assert channel_type() == ChannelType.PUBLIC_CHANNEL
    bot.channel["is_private"] = True
    assert channel_type() == ChannelType.PRIVATE_CHANNEL


def test_failed_lookup_is_not_remembered(bot: _Bot) -> None:
    working = bot.web.conversations_info.side_effect
    bot.web.conversations_info.side_effect = SlackApiError(
        "ratelimited", {"error": "ratelimited"}
    )
    with pytest.raises(SlackApiError):
        bot.send(_ORDINARY)
    assert not bot.cache.store

    bot.web.conversations_info.side_effect = working
    assert bot.send(_MENTION)


def test_cache_outage_falls_back_to_slack(bot: _Bot) -> None:
    with (
        patch.object(bot.cache, "get", side_effect=RedisConnectionError),
        patch.object(bot.cache, "set", side_effect=RedisConnectionError),
    ):
        for _ in range(2):
            assert not bot.send(_ORDINARY)
            assert bot.lookups == (1, 0)
        assert bot.send(_MENTION)
