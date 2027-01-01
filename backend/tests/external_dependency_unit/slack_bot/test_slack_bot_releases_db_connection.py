"""The Slack bot holds no Postgres connection across the answer or Slack calls.

Runs the real message flow against real Postgres. Only the Slack Web API and
the chat turn (LLM, search) are mocked, and each mock records how many pool
connections are checked out while it runs.
"""

from collections.abc import Callable, Generator, Iterator
from dataclasses import dataclass
from typing import Any, cast
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from onyx.chat.models import AnswerStreamPart, ChatFullResponse
from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.models import (
    ChatSession,
    Persona,
    SlackBot,
    SlackChannelConfig,
    StandardAnswer,
    StandardAnswerCategory,
    User,
)
from onyx.onyxbot.slack.listener import SlackbotHandler, process_message
from onyx.onyxbot.slack.models import ChannelType
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user
from tests.unit.onyx.onyxbot.slack_turn_fakes import chat_outcome, turn_parts

_CHANNEL_ID = "C0CONNTEST"
_SENDER_ID = "U0SENDER"
_BOT_USER_ID = "U0ONYXBOT"
_MESSAGE_TS = "1700000000.000100"
_LISTENER = "onyx.onyxbot.slack.listener"
_HANDLE_REGULAR_ANSWER = "onyx.onyxbot.slack.handlers.handle_regular_answer"


@dataclass
class _SlackSetup:
    user: User
    slack_bot: SlackBot
    channel_config: SlackChannelConfig


@pytest.fixture
def slack_setup(
    tenant_context: None,  # noqa: ARG001
    db_session: Session,
) -> Generator[_SlackSetup, None, None]:
    unique = uuid4().hex[:8]
    user = create_test_user(db_session, "slack_conn")
    persona = Persona(
        name=f"slack-conn-persona-{unique}",
        description="",
        system_prompt="You are a helpful assistant.",
        task_prompt="",
        is_public=True,
    )
    slack_bot = SlackBot(
        name=f"slack-conn-bot-{unique}",
        bot_token=f"xoxb-{unique}",
        app_token=f"xapp-{unique}",
        enabled=True,
    )
    db_session.add_all([persona, slack_bot])
    db_session.flush()
    channel_config = SlackChannelConfig(
        slack_bot_id=slack_bot.id,
        persona_id=persona.id,
        channel_config={"channel_name": "conn-test", "disabled": False},
        enable_auto_filters=False,
        is_default=True,
    )
    db_session.add(channel_config)
    db_session.commit()

    yield _SlackSetup(user=user, slack_bot=slack_bot, channel_config=channel_config)

    db_session.rollback()
    db_session.execute(delete(ChatSession).where(ChatSession.persona_id == persona.id))
    db_session.execute(
        delete(SlackChannelConfig).where(SlackChannelConfig.id == channel_config.id)
    )
    db_session.execute(delete(SlackBot).where(SlackBot.id == slack_bot.id))
    db_session.execute(delete(Persona).where(Persona.id == persona.id))
    db_session.commit()
    delete_test_user(db_session, user)
    db_session.commit()


class _PoolRecorder:
    """Records the connections checked out, above the starting count, at each call."""

    def __init__(self) -> None:
        self.pool = cast(QueuePool, SqlEngine.get_engine().pool)
        self.baseline = self.pool.checkedout()
        self.by_call: dict[str, list[int]] = {}

    def record(self, name: str) -> None:
        self.by_call.setdefault(name, []).append(self.pool.checkedout() - self.baseline)

    def recording(self, name: str, result: Any) -> Callable[..., Any]:
        def _side_effect(*_args: Any, **_kwargs: Any) -> Any:
            self.record(name)
            return result

        return _side_effect


def _slack_response(data: dict[str, Any]) -> Mock:
    response = Mock()
    response.data = data
    response.validate.return_value = None
    response.get = data.get
    response.__getitem__ = Mock(side_effect=data.__getitem__)
    return response


def _mock_socket_client(slack_bot_id: int, email: str, recorder: _PoolRecorder) -> Mock:
    web_client = Mock()
    web_client.auth_test.side_effect = recorder.recording(
        "auth_test", {"ok": True, "user_id": _BOT_USER_ID, "bot_id": "B0ONYXBOT"}
    )
    web_client.users_info.side_effect = recorder.recording(
        "users_info",
        _slack_response(
            {
                "ok": True,
                "user": {
                    "id": _SENDER_ID,
                    "name": "sender",
                    "real_name": "Sender",
                    "profile": {"display_name": "Sender", "email": email},
                },
            }
        ),
    )
    web_client.conversations_info.side_effect = recorder.recording(
        "conversations_info",
        _slack_response(
            {
                "channel": {
                    "id": _CHANNEL_ID,
                    "name": "conn-test",
                    "is_channel": True,
                    "is_private": False,
                    "is_im": False,
                    "is_mpim": False,
                }
            }
        ),
    )
    posted = {"ok": True, "ts": _MESSAGE_TS, "message_ts": _MESSAGE_TS}
    web_client.reactions_add.side_effect = recorder.recording("reactions_add", posted)
    web_client.reactions_remove.side_effect = recorder.recording(
        "reactions_remove", posted
    )
    web_client.chat_postMessage.side_effect = recorder.recording(
        "chat_postMessage", posted
    )

    client = Mock()
    client.slack_bot_id = slack_bot_id
    client.web_client = web_client
    return client


def _mention(text: str) -> Mock:
    req = Mock()
    req.type = "events_api"
    req.envelope_id = f"envelope-{uuid4().hex[:8]}"
    req.payload = {
        "event": {
            "type": "app_mention",
            "text": f"<@{_BOT_USER_ID}> {text}",
            "channel": _CHANNEL_ID,
            "user": _SENDER_ID,
            "ts": _MESSAGE_TS,
        }
    }
    return req


def _assert_no_connection_held(recorder: _PoolRecorder, calls: list[str]) -> None:
    for call in calls:
        assert recorder.by_call.get(call), f"{call} was not called"
    assert all(
        count == 0 for counts in recorder.by_call.values() for count in counts
    ), recorder.by_call


def test_answer_and_slack_calls_hold_no_db_connection(
    slack_setup: _SlackSetup,
) -> None:
    recorder = _PoolRecorder()

    def _run_chat_turn(**_kwargs: Any) -> ChatFullResponse:
        recorder.record("run_chat_turn")
        return ChatFullResponse(
            answer="Here is the answer.",
            answer_citationless="Here is the answer.",
            top_documents=[],
            citation_info=[],
            message_id=1,
        )

    client = _mock_socket_client(
        slack_setup.slack_bot.id, slack_setup.user.email, recorder
    )
    with (
        patch(
            f"{_LISTENER}.get_channel_type_from_id",
            return_value=ChannelType.PUBLIC_CHANNEL,
        ),
        patch(f"{_HANDLE_REGULAR_ANSWER}.run_chat_turn", side_effect=_run_chat_turn),
    ):
        process_message(_mention("how do I reset my password?"), client)

    _assert_no_connection_held(
        recorder, ["run_chat_turn", "chat_postMessage", "reactions_remove"]
    )


def test_agent_answer_holds_no_db_connection(slack_setup: _SlackSetup) -> None:
    recorder = _PoolRecorder()
    client = _mock_socket_client(
        slack_setup.slack_bot.id, slack_setup.user.email, recorder
    )

    def _turn(**kwargs: Any) -> Iterator[AnswerStreamPart]:
        kwargs["response_future"].set_result(chat_outcome("Here is the answer."))
        for part in turn_parts("Here is the answer."):
            recorder.record("chat_turn")
            yield part

    with (
        patch(f"{_LISTENER}.SLACKBOT_V2_ENABLED", True),
        patch("onyx.onyxbot.slack.handlers.handle_message.SLACKBOT_V2_ENABLED", True),
        patch(
            f"{_LISTENER}.get_channel_type_from_id",
            return_value=ChannelType.PUBLIC_CHANNEL,
        ),
        patch(
            "onyx.onyxbot.slack.thread_turn.handle_stream_message_objects",
            side_effect=_turn,
        ),
    ):
        process_message(_mention("how do I reset my password?"), client)

    _assert_no_connection_held(recorder, ["chat_turn", "chat_postMessage"])


@pytest.mark.usefixtures("enable_ee")
def test_standard_answer_slack_calls_hold_no_db_connection(
    slack_setup: _SlackSetup, db_session: Session
) -> None:
    unique = uuid4().hex[:8]
    keyword = f"connkeyword{unique}"
    standard_answer = StandardAnswer(
        keyword=keyword,
        answer="See the handbook.",
        active=True,
        match_regex=False,
        match_any_keywords=True,
    )
    category = StandardAnswerCategory(
        name=f"slack-conn-category-{unique}", standard_answers=[standard_answer]
    )
    db_session.add(category)
    db_session.flush()
    channel_config = db_session.get(SlackChannelConfig, slack_setup.channel_config.id)
    assert channel_config is not None
    channel_config.standard_answer_categories = [category]
    db_session.commit()

    recorder = _PoolRecorder()
    client = _mock_socket_client(
        slack_setup.slack_bot.id, slack_setup.user.email, recorder
    )
    try:
        with (
            patch(
                f"{_LISTENER}.get_channel_type_from_id",
                return_value=ChannelType.PUBLIC_CHANNEL,
            ),
            patch(f"{_HANDLE_REGULAR_ANSWER}.run_chat_turn") as run_chat_turn,
        ):
            process_message(_mention(f"what does {keyword} mean?"), client)

        run_chat_turn.assert_not_called()
        _assert_no_connection_held(recorder, ["chat_postMessage", "reactions_remove"])
    finally:
        db_session.rollback()
        db_session.delete(db_session.merge(category))
        db_session.delete(db_session.merge(standard_answer))
        db_session.commit()


def test_bot_startup_network_calls_hold_no_db_connection(
    slack_setup: _SlackSetup,
) -> None:
    recorder = _PoolRecorder()
    handler = object.__new__(SlackbotHandler)
    handler.tenant_ids = set()
    handler.socket_clients = {}
    handler.slack_bot_tokens = {}
    handler.unreachable_bots = set()
    handler.redis_locks = {}

    with (
        patch(
            f"{_LISTENER}.get_all_tenant_ids",
            return_value=[POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE],
        ),
        patch(f"{_LISTENER}.get_cache_backend"),
        patch(
            f"{_LISTENER}.warm_up_bi_encoder",
            side_effect=recorder.recording("warm_up_bi_encoder", None),
        ),
        patch.object(
            SlackbotHandler,
            "start_socket_client",
            side_effect=recorder.recording("start_socket_client", Mock()),
        ),
    ):
        handler.acquire_tenants()

    assert (
        POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        slack_setup.slack_bot.id,
    ) in handler.slack_bot_tokens
    _assert_no_connection_held(recorder, ["warm_up_bi_encoder", "start_socket_client"])
