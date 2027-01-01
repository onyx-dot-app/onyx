"""In a DM the bot shows the agent's approvals and questions as cards. The
asker answers with a button or a thread reply, and the answer continues."""

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from slack_sdk import WebClient
from slack_sdk.models.blocks import ActionsBlock
from sqlalchemy.orm import Session

from onyx.chat.execution import chat_turn_work
from onyx.chat.process_message import USER_INPUT_PENDING
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ApprovalDecidedVia,
    ApprovalDecision,
    PluginInstallationPolicy,
    QuestionAnsweredVia,
    QuestionOutcome,
)
from onyx.db.models import (
    ApprovalRequest,
    QuestionRequest,
    SlackBot,
    SlackChannelConfig,
    User,
)
from onyx.llm.models import ToolResultMessage
from onyx.onyxbot.slack.answer_view import apply_part
from onyx.onyxbot.slack.constants import TOOL_APPROVE_ONCE_ACTION_ID
from onyx.onyxbot.slack.handlers.handle_agent_answer import handle_agent_answer
from onyx.onyxbot.slack.handlers.handle_tool_cards import (
    ONLY_ASKER_CAN_ANSWER,
    handle_tool_approval_button,
    handle_tool_question_button,
)
from onyx.onyxbot.slack.models import (
    SlackAnswerView,
    SlackFile,
    ThreadMessage,
    TurnOutcome,
)
from onyx.onyxbot.slack.thread_turn import completed_parts
from tests.external_dependency_unit.chat.test_approval_continuations import Script
from tests.external_dependency_unit.chat.test_chat_tool_questions import Asker
from tests.external_dependency_unit.chat.test_parked_agent_handoff import ACTION, _gated
from tests.external_dependency_unit.chat.test_wait_agent import ScriptedLLM
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
    stored_action_id,
)
from tests.unit.onyx.onyxbot.slack_turn_fakes import message_info, posted_text

_HANDLERS = "onyx.onyxbot.slack.handlers"
_CHANNEL = "D0CARDS"


class _Dm:
    """A DM thread of `owner` with a bot whose model follows a script."""

    def __init__(
        self,
        owner: User,
        other: User,
        config: SlackChannelConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self.owner = owner
        self.other = other
        self.config = config
        self.monkeypatch = monkeypatch
        self.thread_ts = f"1700000{uuid4().int % 10**3:03d}.{uuid4().int % 10**6:06d}"

    def script(self, generate: Any, tools: list[Any]) -> None:
        model = ScriptedLLM(generate)
        self.monkeypatch.setattr(
            "onyx.chat.execution.construct_tools", lambda **_kwargs: list(tools)
        )
        self.monkeypatch.setattr(
            "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: model
        )

    def send(
        self, text: str, ts: str | None = None, files: list[SlackFile] | None = None
    ) -> MagicMock:
        """Send a message; returns the Slack client that the bot posted to."""
        client = _slack_client()
        with patch(f"{_HANDLERS}.handle_agent_answer.check_token_rate_limits"):
            handle_agent_answer(
                message_info=message_info(
                    thread_messages=[ThreadMessage(message=text)],
                    channel_to_respond=_CHANNEL,
                    msg_to_respond=ts or self.thread_ts,
                    thread_to_respond=self.thread_ts,
                    email=self.owner.email,
                    is_bot_dm=True,
                    files=files or [],
                ),
                slack_channel_config=self.config,
                receiver_ids=None,
                client=client,
                channel=_CHANNEL,
                logger=MagicMock(),
            )
        return client

    def click(
        self,
        value: str,
        user: User | None = None,
        card_error: Exception | None = None,
        channel_error: Exception | None = None,
    ) -> tuple[MagicMock, MagicMock]:
        """Click a card's button; returns the Slack client and the card update."""
        req = MagicMock()
        req.payload = {
            "actions": [{"value": value}],
            "container": {
                "channel_id": _CHANNEL,
                "message_ts": "1700000000.555555",
                "thread_ts": self.thread_ts,
            },
            "user": {"id": "U0CLICKER"},
            "channel": {"id": _CHANNEL, "name": "directmessage"},
            "response_url": "https://hooks.slack.test/actions/1",
        }
        client = MagicMock(
            web_client=_slack_client(), slack_bot_id=self.config.slack_bot_id
        )
        expert = MagicMock(email=(user or self.owner).email)
        webhook = MagicMock()
        card = webhook.return_value.send
        card.side_effect = card_error
        with patch.multiple(
            f"{_HANDLERS}.handle_tool_cards",
            expert_info_from_slack_id=MagicMock(return_value=expert),
            WebhookClient=webhook,
            get_channel_name_from_id=MagicMock(
                return_value=("directmessage", True), side_effect=channel_error
            ),
        ):
            if ":" in value:
                handle_tool_question_button(req, client)
            else:
                handle_tool_approval_button(req, client, TOOL_APPROVE_ONCE_ACTION_ID)
        return client.web_client, card


@pytest.fixture
def dm(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[_Dm, None, None]:
    unique = uuid4().hex[:8]
    bot = SlackBot(
        name=f"slack-cards-{unique}",
        bot_token=f"xoxb-{unique}",
        app_token=f"xapp-{unique}",
        enabled=True,
    )
    db_session.add(bot)
    db_session.flush()
    config = SlackChannelConfig(
        slack_bot_id=bot.id,
        persona_id=None,
        channel_config={"channel_name": None, "disabled": False},
        enable_auto_filters=False,
        is_default=True,
    )
    db_session.add(config)
    db_session.commit()
    # The scripted tools hold no search tool, so the turn must not prefer one.
    monkeypatch.setattr(
        f"{_HANDLERS}.handle_regular_answer.SearchTool.is_available", lambda _db: False
    )
    owner, other = make_test_user("slack_owner"), make_test_user("slack_other")
    try:
        yield _Dm(owner, other, config, monkeypatch)
    finally:
        try:
            assert chat_turn_work.wait_idle(timeout=30)
        finally:
            db_session.rollback()
            db_session.delete(db_session.merge(config))
            db_session.delete(db_session.merge(bot))
            db_session.commit()


@pytest.fixture
def sent(dm: _Dm, db_session: Session) -> Generator[list[str], None, None]:
    """What the DM's model sent with a tool that asks for approval."""
    integration, _ = make_mcp_integration(
        db_session,
        server_url="https://example.com/mcp",
        name=f"slack_cards_{uuid4().hex[:8]}",
        tools=[ACTION],
    )
    give_access(
        db_session, [integration], installation_policy=PluginInstallationPolicy.DEFAULT
    )
    integration_id = integration.id
    sent: list[str] = []
    tool = _gated(
        integration_id, stored_action_id(db_session, integration_id, ACTION), sent
    )
    dm.script(Script(tool).generate, [tool])
    with patch("onyx.chat.agent.CODE_MODE_ENABLED", False):
        yield sent
        assert chat_turn_work.wait_idle(timeout=30)
    delete_integrations(db_session, [integration_id])


@pytest.fixture
def asker(dm: _Dm) -> Asker:
    """The DM's model, which asks a single-choice question."""
    asker = Asker()
    dm.script(asker.generate, [])
    return asker


def _slack_client() -> MagicMock:
    client = MagicMock(spec=WebClient)
    client.token = "xoxb-test"
    info = MagicMock()
    info.__getitem__.side_effect = {
        "channel": {"id": _CHANNEL, "is_im": True}
    }.__getitem__
    client.conversations_info.return_value = info
    return client


def _first_button(client: MagicMock) -> str:
    return next(
        block.to_dict()["elements"][0]["value"]
        for call in client.chat_postMessage.call_args_list
        for block in call.kwargs["blocks"] or []
        if isinstance(block, ActionsBlock)
    )


def _question(value: str) -> QuestionRequest:
    with get_session_with_current_tenant() as session:
        return session.get_one(QuestionRequest, UUID(value.split(":")[0]))


def _approval(value: str) -> ApprovalRequest:
    with get_session_with_current_tenant() as session:
        return session.get_one(ApprovalRequest, UUID(value))


def _set_active(user_id: UUID, is_active: bool) -> None:
    with get_session_with_current_tenant() as session:
        session.get_one(User, user_id).is_active = is_active
        session.commit()


def _last_tool_result(asker: Asker) -> str:
    message = asker.requests[-1].messages[-1]
    assert isinstance(message, ToolResultMessage)
    return str(message.content)


def test_answer_waits_for_the_owners_approval(dm: _Dm, sent: list[str]) -> None:
    asked = dm.send("Email the team")
    value = _first_button(asked)
    assert "Waiting for your approval" in posted_text(asked)

    refused, _ = dm.click(value, user=dm.other)
    assert refused.chat_postEphemeral.call_args.kwargs["text"] == ONLY_ASKER_CAN_ANSWER
    _set_active(dm.owner.id, False)
    refused, _ = dm.click(value)
    _set_active(dm.owner.id, True)
    assert refused.chat_postEphemeral.call_args.kwargs["text"] == ONLY_ASKER_CAN_ANSWER
    assert _approval(value).decision is None
    assert sent == []

    # A click that fails before it posts leaves the answer to the next click.
    with pytest.raises(RuntimeError):
        dm.click(value, channel_error=RuntimeError("Slack is down"))
    continued, card = dm.click(value)

    approval = _approval(value)
    assert approval.decision == ApprovalDecision.APPROVED
    assert approval.decided_via == ApprovalDecidedVia.USER
    assert card.call_args.kwargs["replace_original"] is True
    assert card.call_args.kwargs["text"] == "Approved by <@U0CLICKER>"
    assert sent == ["team"]
    assert continued.chat_postMessage.call_args.kwargs["thread_ts"] == dm.thread_ts
    assert "done" in posted_text(continued)

    repeated, _ = dm.click(value)
    assert "done" not in posted_text(repeated)

    # An answer that ended before its stream was read is read from its record.
    view = SlackAnswerView()
    for part in completed_parts(dm.owner.id, approval.chat_message_id):
        apply_part(view, part)
    assert (view.text, view.outcome) == ("done", TurnOutcome.FINISHED)


# The input is saved, so a card that cannot be updated holds up nothing.
@pytest.mark.parametrize("card_error", [None, RuntimeError("Slack is down")])
def test_question_takes_the_owners_option(
    dm: _Dm, asker: Asker, card_error: Exception | None
) -> None:
    asked = dm.send("Email the team")
    value = _first_button(asked)
    assert "Waiting for your answer" in posted_text(asked)

    refused, _ = dm.click(value, user=dm.other)
    assert refused.chat_postEphemeral.call_args.kwargs["text"] == ONLY_ASKER_CAN_ANSWER
    assert _question(value).outcome is None

    continued, card = dm.click(value, card_error=card_error)

    question = _question(value)
    assert question.outcome == QuestionOutcome.ANSWERED
    assert question.answered_via == QuestionAnsweredVia.CARD
    assert card.call_args.kwargs["text"] == "<@U0CLICKER> answered: Team (Recommended)"
    assert "Team (Recommended)" in _last_tool_result(asker)
    assert "done" in posted_text(continued)


def test_question_takes_the_owners_thread_reply(dm: _Dm, asker: Asker) -> None:
    value = _first_button(dm.send("Email the team"))
    file = SlackFile(id="F1", name="team.csv")

    # Files alone answer nothing.
    with patch(
        f"{_HANDLERS}.handle_agent_answer.store_message_files", return_value=([], [])
    ):
        waiting = dm.send("", "1800000000.000001", files=[file])
    assert _question(value).outcome is None
    assert USER_INPUT_PENDING in posted_text(waiting)

    replied = dm.send("Just my manager", "1800000000.000002", files=[file])

    question = _question(value)
    assert question.answered_via == QuestionAnsweredVia.MESSAGE
    assert question.message == "Just my manager"
    assert "Just my manager" in _last_tool_result(asker)
    assert "done" in posted_text(replied)
    assert "Onyx could not read: team.csv" in posted_text(replied)


@pytest.mark.usefixtures("asker")
def test_a_deactivated_owners_reply_does_not_answer(dm: _Dm) -> None:
    value = _first_button(dm.send("Email the team"))
    _set_active(dm.owner.id, False)
    try:
        dm.send("Just my manager", "1800000000.000003")
    finally:
        _set_active(dm.owner.id, True)
    assert _question(value).outcome is None
