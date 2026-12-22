from collections.abc import Generator
from functools import partial
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from slack_sdk import WebClient
from slack_sdk.models.blocks import ActionsBlock, ButtonElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.chat.execution import chat_turn_work
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ApprovalDecidedVia,
    ApprovalDecision,
    PluginInstallationPolicy,
)
from onyx.db.models import ApprovalRequest, SlackBot, SlackChannelConfig, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.onyxbot.slack.constants import TOOL_APPROVE_ONCE_ACTION_ID
from onyx.onyxbot.slack.delivery import AnswerDelivery
from onyx.onyxbot.slack.handlers.handle_regular_answer import handle_regular_answer
from onyx.onyxbot.slack.handlers.handle_tool_approval import (
    ONLY_ASKER_CAN_APPROVE,
    handle_tool_approval_button,
)
from onyx.onyxbot.slack.models import (
    SlackMessageInfo,
    ThreadMessage,
    ThreadTurnContext,
    TurnOutcome,
)
from onyx.onyxbot.slack.thread_turn import (
    completed_parts,
    run_thread_turn,
    saved_answer,
)
from onyx.server.features.action_policies.models import ApprovalChoice
from onyx.server.query_and_chat.chat_backend import decide_approval
from onyx.server.query_and_chat.models import ChatApprovalDecisionRequest
from tests.external_dependency_unit.chat.test_approval_continuations import Script
from tests.external_dependency_unit.chat.test_parked_agent_handoff import (
    ACTION,
    _gated,
)
from tests.external_dependency_unit.chat.test_wait_agent import ScriptedLLM
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
    stored_action_id,
)

_HANDLERS = "onyx.onyxbot.slack.handlers"
_CHANNEL = "D0APPROVALS"
_OWNER_SLACK_ID = "U0OWNER"
_OTHER_SLACK_ID = "U0OTHER"


@pytest.fixture(autouse=True)
def direct_tools() -> Generator[None, None, None]:
    with patch("onyx.chat.agent.CODE_MODE_ENABLED", False):
        yield


class _Dm:
    def __init__(
        self,
        owner: User,
        other: User,
        slack_bot_id: int,
        channel_config: SlackChannelConfig,
        sent: list[str],
    ) -> None:
        self.owner = owner
        self.other = other
        self.slack_bot_id = slack_bot_id
        self.channel_config = channel_config
        self.sent = sent
        self.thread_ts = f"1700000{uuid4().int % 10**3:03d}.{uuid4().int % 10**6:06d}"


@pytest.fixture
def dm(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[_Dm, None, None]:
    owner = make_test_user("slack_approval_owner")
    other = make_test_user("slack_approval_other")
    integration, _ = make_mcp_integration(
        db_session,
        server_url="https://example.com/mcp",
        name=f"slack_approvals_{uuid4().hex[:8]}",
        tools=[ACTION],
    )
    give_access(
        db_session, [integration], installation_policy=PluginInstallationPolicy.DEFAULT
    )
    unique = uuid4().hex[:8]
    slack_bot = SlackBot(
        name=f"slack-approvals-{unique}",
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
    integration_id, slack_bot_id = integration.id, slack_bot.id
    action_id = stored_action_id(db_session, integration_id, ACTION)

    sent: list[str] = []
    tool = _gated(integration_id, action_id, sent)
    model = ScriptedLLM(Script(tool).generate)
    # The mocked tools hold no search tool, so the turn must not prefer one.
    monkeypatch.setattr(
        "onyx.onyxbot.slack.handlers.handle_regular_answer.SearchTool.is_available",
        lambda _db_session: False,
    )
    monkeypatch.setattr("onyx.chat.execution.construct_tools", lambda **_kwargs: [tool])
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: model
    )
    try:
        yield _Dm(owner, other, slack_bot_id, channel_config, sent)
    finally:
        try:
            assert chat_turn_work.wait_idle(timeout=30)
        finally:
            db_session.rollback()
            db_session.delete(db_session.merge(channel_config))
            db_session.delete(db_session.merge(slack_bot))
            db_session.commit()
            delete_integrations(db_session, [integration_id])


def _slack_client() -> MagicMock:
    client = MagicMock(spec=WebClient)
    client.token = "xoxb-test"
    channel_info = MagicMock()
    channel_info.__getitem__.side_effect = {
        "channel": {"id": _CHANNEL, "is_im": True}
    }.__getitem__
    client.conversations_info.return_value = channel_info
    return client


def _expert(email: str) -> MagicMock:
    expert = MagicMock()
    expert.email = email
    return expert


def _ask(dm: _Dm, client: MagicMock) -> bool:
    with patch(f"{_HANDLERS}.handle_regular_answer.check_token_rate_limits"):
        return handle_regular_answer(
            message_info=SlackMessageInfo(
                thread_messages=[ThreadMessage(message="Email the team")],
                channel_to_respond=_CHANNEL,
                msg_to_respond=dm.thread_ts,
                thread_to_respond=dm.thread_ts,
                sender_id=_OWNER_SLACK_ID,
                email=dm.owner.email,
                bypass_filters=True,
                is_slash_command=False,
                is_bot_dm=True,
            ),
            slack_channel_config=dm.channel_config,
            receiver_ids=None,
            client=client,
            channel=_CHANNEL,
            logger=MagicMock(),
        )


def _click(
    dm: _Dm,
    client: MagicMock,
    slack_user_id: str,
    email: str,
    approval_id: str,
    channel_lookup_error: Exception | None = None,
) -> MagicMock:
    req = MagicMock()
    req.payload = {
        "actions": [{"action_id": TOOL_APPROVE_ONCE_ACTION_ID, "value": approval_id}],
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
    with (
        patch(
            f"{_HANDLERS}.handle_tool_approval.expert_info_from_slack_id",
            return_value=_expert(email),
        ),
        patch(f"{_HANDLERS}.handle_tool_approval.WebhookClient") as webhook,
        patch(
            f"{_HANDLERS}.handle_tool_approval.get_channel_name_from_id",
            side_effect=channel_lookup_error,
            return_value=("directmessage", True),
        ),
    ):
        handle_tool_approval_button(req, socket_client, TOOL_APPROVE_ONCE_ACTION_ID)
    return webhook


def _card_approval_id(client: MagicMock) -> str:
    for call in client.chat_postMessage.call_args_list:
        for block in call.kwargs.get("blocks") or []:
            if isinstance(block, ActionsBlock):
                for element in block.elements:
                    if (
                        isinstance(element, ButtonElement)
                        and element.action_id == TOOL_APPROVE_ONCE_ACTION_ID
                        and element.value is not None
                    ):
                        return element.value
    raise AssertionError("No approval card was posted")


def _request(approval_id: str) -> ApprovalRequest:
    with get_session_with_current_tenant() as session:
        return session.scalars(
            select(ApprovalRequest).where(ApprovalRequest.id == UUID(approval_id))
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


def _set_active(user_id: UUID, is_active: bool) -> None:
    with get_session_with_current_tenant() as session:
        session.get_one(User, user_id).is_active = is_active
        session.commit()


def test_dm_answer_waits_for_approval_and_continues_after_the_owner_approves(
    dm: _Dm,
) -> None:
    asked = _slack_client()
    assert _ask(dm, asked) is False

    approval_id = _card_approval_id(asked)
    assert _request(approval_id).decision is None
    assert "Waiting for your approval" in _posted_text(asked)
    assert dm.sent == []

    refused = _slack_client()
    _click(dm, refused, _OTHER_SLACK_ID, dm.other.email, approval_id)
    assert refused.chat_postEphemeral.call_args.kwargs["text"] == ONLY_ASKER_CAN_APPROVE
    with get_session_with_current_tenant() as session:
        with pytest.raises(OnyxError) as not_found:
            decide_approval(
                approval_id=UUID(approval_id),
                body=ChatApprovalDecisionRequest(decision=ApprovalChoice.APPROVE_ONCE),
                request=Request({"type": "http", "headers": []}),
                user=dm.other,
                db_session=session,
            )
    assert not_found.value.error_code == OnyxErrorCode.NOT_FOUND
    assert _request(approval_id).decision is None

    _set_active(dm.owner.id, False)
    deactivated = _slack_client()
    _click(dm, deactivated, _OWNER_SLACK_ID, dm.owner.email, approval_id)
    _set_active(dm.owner.id, True)
    assert (
        deactivated.chat_postEphemeral.call_args.kwargs["text"]
        == ONLY_ASKER_CAN_APPROVE
    )
    assert _request(approval_id).decision is None

    # A click that fails before it posts leaves the answer to the next click.
    with pytest.raises(RuntimeError):
        _click(
            dm,
            _slack_client(),
            _OWNER_SLACK_ID,
            dm.owner.email,
            approval_id,
            channel_lookup_error=RuntimeError("Slack is down"),
        )

    continued = _slack_client()
    webhook = _click(dm, continued, _OWNER_SLACK_ID, dm.owner.email, approval_id)

    request = _request(approval_id)
    assert request.decision == ApprovalDecision.APPROVED
    assert request.decided_via == ApprovalDecidedVia.USER
    sent_card = webhook.return_value.send.call_args.kwargs
    assert sent_card["replace_original"] is True
    assert sent_card["text"] == f"Approved by <@{_OWNER_SLACK_ID}>"
    assert dm.sent == ["team"]
    assert continued.chat_postMessage.call_args.kwargs["thread_ts"] == dm.thread_ts
    assert "done" in _posted_text(continued)

    # A repeated click replays the saved decision but posts no second answer.
    repeated = _slack_client()
    _click(dm, repeated, _OWNER_SLACK_ID, dm.owner.email, approval_id)
    assert "done" not in _posted_text(repeated)

    # A fast answer can end before the click reads its stream: the saved
    # response then stands in, and its answer is posted.
    late = _slack_client()
    response_id = request.chat_message_id
    message_info = SlackMessageInfo(
        thread_messages=[],
        channel_to_respond=_CHANNEL,
        msg_to_respond=None,
        thread_to_respond=dm.thread_ts,
        sender_id=_OWNER_SLACK_ID,
        email=dm.owner.email,
        bypass_filters=True,
        is_slash_command=False,
        is_bot_dm=True,
    )
    outcome = run_thread_turn(
        iter(completed_parts(dm.owner.id, response_id)),
        partial(saved_answer, dm.owner.id),
        AnswerDelivery(late, message_info, thread_ts=dm.thread_ts, receiver_ids=None),
        ThreadTurnContext(
            message_info=message_info, channel_conf=None, skip_restated_question=True
        ),
    )
    assert outcome is TurnOutcome.FINISHED
    assert "done" in _posted_text(late)
