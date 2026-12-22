"""The Slack bot shows the agent's questions in the thread. The asker answers
with an option button or a thread reply, and the answer continues."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from slack_sdk import WebClient
from slack_sdk.models.blocks import ActionsBlock, ButtonElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.chat.execution import chat_turn_work
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import QuestionAnsweredVia, QuestionOutcome
from onyx.db.models import QuestionRequest, SlackBot, SlackChannelConfig, User
from onyx.llm.models import ToolResultMessage
from onyx.onyxbot.slack.constants import TOOL_QUESTION_OPTION_ACTION_ID
from onyx.onyxbot.slack.handlers.handle_regular_answer import handle_regular_answer
from onyx.onyxbot.slack.handlers.handle_tool_question import (
    ONLY_ASKER_CAN_ANSWER,
    handle_tool_question_button,
)
from onyx.onyxbot.slack.models import SlackFile, SlackMessageInfo, ThreadMessage
from tests.external_dependency_unit.chat.test_chat_tool_questions import Asker
from tests.external_dependency_unit.chat.test_wait_agent import ScriptedLLM
from tests.external_dependency_unit.conftest import MakeTestUser

_HANDLERS = "onyx.onyxbot.slack.handlers"
_CHANNEL = "D0QUESTIONS"
_OWNER_SLACK_ID = "U0OWNER"
_OTHER_SLACK_ID = "U0OTHER"


class _Dm:
    def __init__(
        self,
        owner: User,
        other: User,
        slack_bot_id: int,
        channel_config: SlackChannelConfig,
        asker: Asker,
    ) -> None:
        self.owner = owner
        self.other = other
        self.slack_bot_id = slack_bot_id
        self.channel_config = channel_config
        self.asker = asker
        self.thread_ts = f"1700000{uuid4().int % 10**3:03d}.{uuid4().int % 10**6:06d}"


@pytest.fixture
def dm(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[_Dm, None, None]:
    owner = make_test_user("slack_question_owner")
    other = make_test_user("slack_question_other")
    unique = uuid4().hex[:8]
    slack_bot = SlackBot(
        name=f"slack-questions-{unique}",
        bot_token=f"xoxb-{unique}",
        app_token=f"xapp-{unique}",
        enabled=True,
    )
    db_session.add(slack_bot)
    db_session.flush()
    channel_config = SlackChannelConfig(
        slack_bot_id=slack_bot.id,
        persona_id=None,
        channel_config={"channel_name": None, "disabled": False},
        enable_auto_filters=False,
        is_default=True,
    )
    db_session.add(channel_config)
    db_session.commit()

    asker = Asker()
    model = ScriptedLLM(asker.generate)
    # The mocked tools hold no search tool, so the turn must not prefer one.
    monkeypatch.setattr(
        "onyx.onyxbot.slack.handlers.handle_regular_answer.SearchTool.is_available",
        lambda _db_session: False,
    )
    monkeypatch.setattr("onyx.chat.execution.construct_tools", lambda **_kwargs: [])
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: model
    )
    try:
        yield _Dm(owner, other, slack_bot.id, channel_config, asker)
    finally:
        try:
            assert chat_turn_work.wait_idle(timeout=30)
        finally:
            db_session.rollback()
            db_session.delete(db_session.merge(channel_config))
            db_session.delete(db_session.merge(slack_bot))
            db_session.commit()


def _slack_client() -> MagicMock:
    client = MagicMock(spec=WebClient)
    client.token = "xoxb-test"
    channel_info = MagicMock()
    channel_info.__getitem__.side_effect = {
        "channel": {"id": _CHANNEL, "is_im": True}
    }.__getitem__
    client.conversations_info.return_value = channel_info
    return client


def _send(
    dm: _Dm,
    client: MagicMock,
    text: str,
    message_ts: str,
    files: list[SlackFile] | None = None,
) -> bool:
    with patch(f"{_HANDLERS}.handle_regular_answer.check_token_rate_limits"):
        return handle_regular_answer(
            message_info=SlackMessageInfo(
                thread_messages=[ThreadMessage(message=text)],
                channel_to_respond=_CHANNEL,
                msg_to_respond=message_ts,
                thread_to_respond=dm.thread_ts,
                sender_id=_OWNER_SLACK_ID,
                email=dm.owner.email,
                bypass_filters=True,
                is_slash_command=False,
                is_bot_dm=True,
                files=files or [],
            ),
            slack_channel_config=dm.channel_config,
            receiver_ids=None,
            client=client,
            channel=_CHANNEL,
            logger=MagicMock(),
        )


def _option_buttons(client: MagicMock) -> list[ButtonElement]:
    return [
        element
        for call in client.chat_postMessage.call_args_list
        for block in call.kwargs.get("blocks") or []
        if isinstance(block, ActionsBlock)
        for element in block.elements
        if isinstance(element, ButtonElement)
        and (element.action_id or "").startswith(TOOL_QUESTION_OPTION_ACTION_ID)
    ]


def _click(
    dm: _Dm,
    client: MagicMock,
    slack_user_id: str,
    email: str,
    value: str,
    card_update_error: Exception | None = None,
) -> MagicMock:
    req = MagicMock()
    req.payload = {
        "actions": [
            {"action_id": f"{TOOL_QUESTION_OPTION_ACTION_ID}:0", "value": value}
        ],
        "container": {
            "channel_id": _CHANNEL,
            "message_ts": "1700000000.555555",
            "thread_ts": dm.thread_ts,
        },
        "user": {"id": slack_user_id, "team_id": "T0TEAM"},
        "channel": {"id": _CHANNEL, "name": "directmessage"},
        "response_url": "https://hooks.slack.test/actions/1",
    }
    socket_client = MagicMock()
    socket_client.web_client = client
    socket_client.slack_bot_id = dm.slack_bot_id
    expert = MagicMock()
    expert.email = email
    with (
        patch(
            f"{_HANDLERS}.handle_tool_question.expert_info_from_slack_id",
            return_value=expert,
        ),
        patch(f"{_HANDLERS}.handle_tool_question.WebhookClient") as webhook,
        patch(
            f"{_HANDLERS}.handle_tool_approval.get_channel_name_from_id",
            return_value=("directmessage", True),
        ),
    ):
        webhook.return_value.send.side_effect = card_update_error
        handle_tool_question_button(req, socket_client)
    return webhook


def _question(question_request_id: UUID) -> QuestionRequest:
    with get_session_with_current_tenant() as session:
        return session.scalars(
            select(QuestionRequest).where(QuestionRequest.id == question_request_id)
        ).one()


def _posted_text(client: MagicMock) -> str:
    return str(
        [
            [
                call.kwargs["text"],
                *(b.to_dict() for b in call.kwargs.get("blocks") or []),
            ]
            for call in client.chat_postMessage.call_args_list
        ]
    )


def _last_tool_result(asker: Asker) -> str:
    message = asker.requests[-1].messages[-1]
    assert isinstance(message, ToolResultMessage)
    return str(message.content)


def test_dm_question_takes_the_owners_option_click(dm: _Dm) -> None:
    asked = _slack_client()
    assert _send(dm, asked, "Email the team", dm.thread_ts) is False

    buttons = _option_buttons(asked)
    assert [button.value.rsplit(":", 1)[1] for button in buttons if button.value] == [
        "0",
        "1",
    ]
    assert "Team (Recommended)" in _posted_text(asked)
    assert "Waiting for your answer" in _posted_text(asked)
    value = buttons[0].value
    assert value is not None
    question_request_id = UUID(value.rsplit(":", 1)[0])
    assert _question(question_request_id).outcome is None

    refused = _slack_client()
    _click(dm, refused, _OTHER_SLACK_ID, dm.other.email, value)
    assert refused.chat_postEphemeral.call_args.kwargs["text"] == ONLY_ASKER_CAN_ANSWER
    assert _question(question_request_id).outcome is None

    continued = _slack_client()
    webhook = _click(dm, continued, _OWNER_SLACK_ID, dm.owner.email, value)

    question = _question(question_request_id)
    assert question.outcome == QuestionOutcome.ANSWERED
    assert question.answered_via == QuestionAnsweredVia.CARD
    sent_card = webhook.return_value.send.call_args.kwargs
    assert sent_card["replace_original"] is True
    assert sent_card["text"] == f"<@{_OWNER_SLACK_ID}> answered: Team (Recommended)"
    assert "Team (Recommended)" in _last_tool_result(dm.asker)
    assert continued.chat_postMessage.call_args.kwargs["thread_ts"] == dm.thread_ts
    assert "done" in _posted_text(continued)


def test_dm_question_takes_the_owners_thread_reply(dm: _Dm) -> None:
    asked = _slack_client()
    assert _send(dm, asked, "Email the team", dm.thread_ts) is False
    value = _option_buttons(asked)[0].value
    assert value is not None
    question_request_id = UUID(value.rsplit(":", 1)[0])

    replied = _slack_client()
    # A question takes only text, so the reply's file is named as not read.
    assert (
        _send(
            dm,
            replied,
            "Just my manager",
            "1800000000.000001",
            files=[SlackFile(id="F1", name="team.csv")],
        )
        is False
    )

    question = _question(question_request_id)
    assert question.outcome == QuestionOutcome.ANSWERED
    assert question.answered_via == QuestionAnsweredVia.MESSAGE
    assert question.message == "Just my manager"
    assert "Just my manager" in _last_tool_result(dm.asker)
    assert "done" in _posted_text(replied)
    assert "Onyx could not read: team.csv" in _posted_text(replied)


def test_answer_continues_when_the_card_update_fails(dm: _Dm) -> None:
    asked = _slack_client()
    assert _send(dm, asked, "Email the team", dm.thread_ts) is False
    value = _option_buttons(asked)[0].value
    assert value is not None

    continued = _slack_client()
    _click(
        dm,
        continued,
        _OWNER_SLACK_ID,
        dm.owner.email,
        value,
        card_update_error=RuntimeError("Slack is down"),
    )

    assert "done" in _posted_text(continued)


def test_a_deactivated_owners_reply_does_not_answer(dm: _Dm) -> None:
    asked = _slack_client()
    assert _send(dm, asked, "Email the team", dm.thread_ts) is False
    value = _option_buttons(asked)[0].value
    assert value is not None
    question_request_id = UUID(value.rsplit(":", 1)[0])

    with get_session_with_current_tenant() as session:
        session.get_one(User, dm.owner.id).is_active = False
        session.commit()
    try:
        _send(dm, _slack_client(), "Just my manager", "1800000000.000002")
    finally:
        with get_session_with_current_tenant() as session:
            session.get_one(User, dm.owner.id).is_active = True
            session.commit()

    assert _question(question_request_id).outcome is None
