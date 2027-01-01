"""Clicks on the cards of a response that waits for the user, and thread
replies that answer its questions."""

from collections.abc import Callable
from functools import partial
from uuid import UUID

from slack_sdk.models.blocks import Block
from slack_sdk.socket_mode.request import SocketModeRequest
from slack_sdk.webhook import WebhookClient
from sqlalchemy.orm import Session

from onyx.auth.permissions import has_permission
from onyx.chat.models import SavedToolQuestion
from onyx.connectors.slack.utils import expert_info_from_slack_id
from onyx.db.approval_request import get_approval_request_for_user
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ApprovalDecidedVia,
    ApprovalDecision,
    Permission,
    PermissionAuthority,
)
from onyx.db.models import ApprovalRequest, QuestionRequest, User
from onyx.db.question_request import (
    get_question_request_for_user,
    get_waiting_question_request_id,
)
from onyx.db.users import fetch_user_by_id, get_user_by_email
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.onyxbot.slack.blocks import (
    build_tool_approval_blocks,
    build_tool_question_blocks,
)
from onyx.onyxbot.slack.config import get_slack_channel_config_for_bot_and_channel
from onyx.onyxbot.slack.constants import (
    TOOL_APPROVE_FOR_CHAT_ACTION_ID,
    TOOL_APPROVE_ONCE_ACTION_ID,
    TOOL_DENY_ACTION_ID,
)
from onyx.onyxbot.slack.delivery import AnswerDelivery
from onyx.onyxbot.slack.formatting import escape_slack_specials
from onyx.onyxbot.slack.models import SlackMessageInfo, ThreadTurnContext
from onyx.onyxbot.slack.thread_turn import continue_response
from onyx.onyxbot.slack.utils import (
    TenantSocketModeClient,
    bot_user_info_fetcher,
    get_channel_name_from_id,
    respond_in_thread_or_channel,
)
from onyx.server.features.action_policies.models import ApprovalChoice
from onyx.server.query_and_chat.chat_backend import (
    answer_questions__no_commit,
    decide_approval__no_commit,
)
from onyx.server.query_and_chat.models import ChatQuestionAnswersRequest
from onyx.server.query_and_chat.streaming_models import (
    ToolApprovalRequest,
    ToolQuestionRequest,
)
from onyx.tools.tool_implementations.question.models import ToolQuestionAnswer
from onyx.utils.logger import setup_logger

logger = setup_logger()

TOOL_APPROVAL_ACTION_CHOICES: dict[str, ApprovalChoice] = {
    TOOL_APPROVE_ONCE_ACTION_ID: ApprovalChoice.APPROVE_ONCE,
    TOOL_APPROVE_FOR_CHAT_ACTION_ID: ApprovalChoice.APPROVE_SESSION,
    TOOL_DENY_ACTION_ID: ApprovalChoice.REJECT,
}
ONLY_ASKER_CAN_ANSWER = "Only the person who asked can answer this."
_REFUSALS = {
    OnyxErrorCode.NOT_FOUND: ONLY_ASKER_CAN_ANSWER,
    OnyxErrorCode.CONFLICT: "This was already answered or no longer waits.",
}

# Saves a click: its request, and the line and blocks that replace the card.
# Raises NOT_FOUND when the request is not the user's.
SaveClick = Callable[
    [Session, User], tuple[ApprovalRequest | QuestionRequest, str, list[Block]]
]


def _may_answer(user: User) -> bool:
    """The same check as the web's decision and answer routes."""
    return (
        user.is_active
        and has_permission(user, Permission.WRITE_CHAT) is PermissionAuthority.GLOBAL
    )


def handle_tool_approval_button(
    req: SocketModeRequest, client: TenantSocketModeClient, action_id: str
) -> None:
    clicker = f"<@{req.payload['user']['id']}>"

    def save(
        db_session: Session, user: User
    ) -> tuple[ApprovalRequest, str, list[Block]]:
        approval = get_approval_request_for_user(
            db_session, UUID(req.payload["actions"][0]["value"]), user.id
        )
        if approval is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND)
        decision, via = decide_approval__no_commit(
            db_session, approval, TOOL_APPROVAL_ACTION_CHOICES[action_id], user.id
        )
        if via == ApprovalDecidedVia.POLICY:
            line = "Blocked by an action policy"
        elif decision == ApprovalDecision.REJECTED:
            line = f"Denied by {clicker}"
        elif via == ApprovalDecidedVia.SESSION_GRANT:
            line = f"Approved for this chat by {clicker}"
        else:
            line = f"Approved by {clicker}"
        card = ToolApprovalRequest(
            approval_id=str(approval.id),
            tool_call_id=approval.tool_call_id,
            tool_name=approval.tool_name,
            display_name=approval.display_name,
            arguments=approval.arguments,
        )
        return approval, line, build_tool_approval_blocks(card, decided=line)

    _handle_card_click(req, client, save)


def handle_tool_question_button(
    req: SocketModeRequest, client: TenantSocketModeClient
) -> None:
    """Answer a single-choice question with the clicked option."""
    request_id, option_index = req.payload["actions"][0]["value"].rsplit(":", 1)

    def save(
        db_session: Session, user: User
    ) -> tuple[QuestionRequest, str, list[Block]]:
        row = get_question_request_for_user(db_session, UUID(request_id), user.id)
        if row is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND)
        saved = SavedToolQuestion.model_validate(row)
        question = saved.questions[0]
        label = question.options[int(option_index)].label
        answer = ToolQuestionAnswer(question_id=question.id, option_labels=[label])
        answer_questions__no_commit(
            db_session, user, row.id, ChatQuestionAnswersRequest(answers=[answer])
        )
        card = ToolQuestionRequest(
            question_request_id=request_id,
            tool_call_id=saved.tool_call_id,
            questions=saved.questions,
            elicitation=saved.elicitation,
        )
        clicker = f"<@{req.payload['user']['id']}>"
        line = f"{clicker} answered: {escape_slack_specials(label)}"
        return row, line, build_tool_question_blocks(card, answered=line)

    _handle_card_click(req, client, save)


def answer_with_reply(chat_session_id: UUID, user_id: UUID, message: str) -> int | None:
    """Answer the questions that wait in the user's chat with their thread
    reply, as a typed message does in the web chat: the ID of the response to
    continue. None when no question waits, or an approval waits first: the
    reply then starts a turn, which says what waits."""
    with get_session_with_current_tenant() as db_session:
        request_id = get_waiting_question_request_id(
            db_session, chat_session_id, user_id
        )
        user = fetch_user_by_id(db_session, user_id)
        if request_id is None or user is None or not _may_answer(user):
            return None
        try:
            question, _ = answer_questions__no_commit(
                db_session,
                user,
                request_id,
                ChatQuestionAnswersRequest(message=message),
            )
        except OnyxError as e:
            if e.error_code in (OnyxErrorCode.APPROVAL_PENDING, OnyxErrorCode.CONFLICT):
                return None
            raise
        response_id = question.chat_message_id
        db_session.commit()
    return response_id


def _handle_card_click(
    req: SocketModeRequest, client: TenantSocketModeClient, save: SaveClick
) -> None:
    payload = req.payload
    slack_user_id: str = payload["user"]["id"]
    expert_info = expert_info_from_slack_id(
        slack_user_id, bot_user_info_fetcher(client.web_client), user_cache={}
    )
    email = expert_info.email if expert_info else None
    try:
        with get_session_with_current_tenant() as db_session:
            user = get_user_by_email(email, db_session) if email else None
            if user is None or not _may_answer(user):
                raise OnyxError(OnyxErrorCode.NOT_FOUND)
            request, line, blocks = save(db_session, user)
            continuation = request.chat_session_id, user.id, request.chat_message_id
            db_session.commit()
    except OnyxError as e:
        if e.error_code not in _REFUSALS:
            raise
        respond_in_thread_or_channel(
            client=client.web_client,
            channel=payload["container"]["channel_id"],
            receiver_ids=[slack_user_id],
            text=_REFUSALS[e.error_code],
            thread_ts=_card_thread(payload),
        )
        return

    # The input is saved: a card that cannot be updated must not leave the
    # response parked.
    try:
        WebhookClient(url=payload["response_url"]).send(
            replace_original=True, text=line, blocks=blocks
        )
    except Exception:
        logger.exception("Could not update the Slack card")
    continue_response(*continuation, partial(_start_delivery, payload, client, email))


def _card_thread(payload: dict) -> str | None:
    """A card in a channel is a thread reply or starts a thread; an ephemeral
    card outside a thread starts none."""
    container = payload["container"]
    return container.get("thread_ts") or (
        None if container.get("is_ephemeral") else container["message_ts"]
    )


def _start_delivery(
    payload: dict, client: TenantSocketModeClient, email: str | None
) -> tuple[AnswerDelivery, ThreadTurnContext]:
    """Where the rest of a response goes after a click on its card."""
    channel_id: str = payload["container"]["channel_id"]
    slack_user_id: str = payload["user"]["id"]
    thread_ts = _card_thread(payload)
    channel_name, _ = get_channel_name_from_id(client.web_client, channel_id)
    with get_session_with_current_tenant() as db_session:
        channel_conf = get_slack_channel_config_for_bot_and_channel(
            db_session=db_session,
            slack_bot_id=client.slack_bot_id,
            channel_name=channel_name,
        ).channel_config
    message_info = SlackMessageInfo(
        thread_messages=[],
        channel_to_respond=channel_id,
        msg_to_respond=None,
        thread_to_respond=thread_ts,
        sender_id=slack_user_id,
        email=email,
        bypass_filters=True,
        is_slash_command=False,
        is_bot_dm=payload["channel"]["name"] == "directmessage",
    )
    is_ephemeral = payload["container"].get("is_ephemeral")
    return (
        AnswerDelivery(
            client.web_client,
            message_info,
            thread_ts=thread_ts,
            receiver_ids=[slack_user_id] if is_ephemeral else None,
        ),
        ThreadTurnContext(
            message_info=message_info,
            channel_conf=channel_conf,
            skip_restated_question=True,
            drop_docs_only_answer=False,
        ),
    )
