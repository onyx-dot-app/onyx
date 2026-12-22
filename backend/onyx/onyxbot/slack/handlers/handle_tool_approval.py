from functools import partial
from uuid import UUID

from slack_sdk.socket_mode.request import SocketModeRequest
from slack_sdk.webhook import WebhookClient

from onyx.auth.permissions import has_permission
from onyx.cache.factory import get_cache_backend
from onyx.chat.chat_processing_checker import get_processing_stream
from onyx.chat.process_message import dispatch_pending_chat_messages
from onyx.chat.tool_approvals import decide_tool_approval__no_commit
from onyx.connectors.slack.utils import expert_info_from_slack_id
from onyx.db.approval_request import get_approval_request_for_user
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ApprovalDecidedVia,
    ApprovalDecision,
    Permission,
    PermissionAuthority,
)
from onyx.db.users import get_user_by_email
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.onyxbot.slack.blocks import build_tool_approval_blocks
from onyx.onyxbot.slack.config import get_slack_channel_config_for_bot_and_channel
from onyx.onyxbot.slack.constants import (
    TOOL_APPROVE_FOR_CHAT_ACTION_ID,
    TOOL_APPROVE_ONCE_ACTION_ID,
    TOOL_DENY_ACTION_ID,
)
from onyx.onyxbot.slack.delivery import AnswerDelivery
from onyx.onyxbot.slack.models import (
    DecidedApproval,
    SlackMessageInfo,
    ThreadTurnContext,
    TurnOutcome,
)
from onyx.onyxbot.slack.thread_turn import (
    completed_parts,
    resumed_parts,
    run_thread_turn,
    saved_answer,
)
from onyx.onyxbot.slack.utils import (
    TenantSocketModeClient,
    bot_user_info_fetcher,
    get_channel_name_from_id,
    respond_in_thread_or_channel,
)
from onyx.server.features.action_policies.models import ApprovalChoice
from onyx.server.query_and_chat.streaming_models import ToolApprovalRequest
from onyx.utils.logger import setup_logger

logger = setup_logger()

TOOL_APPROVAL_ACTION_CHOICES: dict[str, ApprovalChoice] = {
    TOOL_APPROVE_ONCE_ACTION_ID: ApprovalChoice.APPROVE_ONCE,
    TOOL_APPROVE_FOR_CHAT_ACTION_ID: ApprovalChoice.APPROVE_SESSION,
    TOOL_DENY_ACTION_ID: ApprovalChoice.REJECT,
}
_DELIVERY_CLAIM_TTL_S = 24 * 60 * 60
ONLY_ASKER_CAN_APPROVE = "Only the person who asked can approve this."
ALREADY_DECIDED = "This request was already decided or no longer waits."


def decide_slack_approval(
    approval_id: UUID, choice: ApprovalChoice, email: str | None
) -> DecidedApproval | None:
    with get_session_with_current_tenant() as db_session:
        user = get_user_by_email(email, db_session) if email else None
        # The same check as the decision route: an active user who may chat.
        can_decide = (
            user is not None
            and user.is_active
            and has_permission(user, Permission.WRITE_CHAT)
            is PermissionAuthority.GLOBAL
        )
        approval = (
            get_approval_request_for_user(db_session, approval_id, user.id)
            if user is not None and can_decide
            else None
        )
        if user is None or approval is None:
            return None
        decision, decided_via = decide_tool_approval__no_commit(
            db_session, approval, choice, user.id
        )
        decided = DecidedApproval(
            user_id=user.id,
            chat_session_id=approval.chat_session_id,
            response_id=approval.chat_message_id,
            card=ToolApprovalRequest(
                approval_id=str(approval.id),
                tool_call_id=approval.tool_call_id,
                tool_name=approval.tool_name,
                display_name=approval.display_name,
                arguments=approval.arguments,
            ),
            decision=decision,
            decided_via=decided_via,
        )
        db_session.commit()
    return decided


def _decided_line(decided: DecidedApproval, slack_user_id: str) -> str:
    if decided.decided_via == ApprovalDecidedVia.POLICY:
        return "Blocked by an action policy"
    if decided.decision == ApprovalDecision.REJECTED:
        return f"Denied by <@{slack_user_id}>"
    if decided.decided_via == ApprovalDecidedVia.SESSION_GRANT:
        return f"Approved for this chat by <@{slack_user_id}>"
    return f"Approved by <@{slack_user_id}>"


def handle_tool_approval_button(
    req: SocketModeRequest, client: TenantSocketModeClient, action_id: str
) -> None:
    payload = req.payload
    container = payload["container"]
    channel_id: str = container["channel_id"]
    is_ephemeral = bool(container.get("is_ephemeral"))
    # A card in a channel is a thread reply or starts one; an ephemeral card
    # outside a thread starts none.
    thread_ts: str | None = container.get("thread_ts") or (
        None if is_ephemeral else container["message_ts"]
    )
    slack_user_id: str = payload["user"]["id"]
    web_client = client.web_client

    expert_info = expert_info_from_slack_id(
        slack_user_id, bot_user_info_fetcher(web_client), user_cache={}
    )
    email = expert_info.email if expert_info else None
    try:
        decided = decide_slack_approval(
            UUID(payload["actions"][0]["value"]),
            TOOL_APPROVAL_ACTION_CHOICES[action_id],
            email,
        )
    except OnyxError as e:
        if e.error_code != OnyxErrorCode.CONFLICT:
            raise
        decided = None
        refusal = ALREADY_DECIDED
    else:
        refusal = ONLY_ASKER_CAN_APPROVE
    if decided is None:
        respond_in_thread_or_channel(
            client=web_client,
            channel=channel_id,
            receiver_ids=[slack_user_id],
            text=refusal,
            thread_ts=thread_ts,
        )
        return

    decided_line = _decided_line(decided, slack_user_id)
    WebhookClient(url=payload["response_url"]).send(
        replace_original=True,
        text=decided_line,
        blocks=build_tool_approval_blocks(decided.card, decided=decided_line),
    )

    dispatch_pending_chat_messages(
        decided.chat_session_id,
        decided.user_id,
        decided_response_id=decided.response_id,
    )
    stream = get_processing_stream(decided.chat_session_id, get_cache_backend())
    if (
        stream is not None
        and stream.resumed
        and decided.response_id in stream.response_ids
    ):
        parts = resumed_parts(decided.chat_session_id, stream.stream_id)
    else:
        completed = completed_parts(decided.user_id, decided.response_id)
        if not completed:
            return
        parts = iter(completed)

    # A repeated click, or a click on another card that "Approve for this
    # chat" already decided, must not post the same answer again.
    cache = get_cache_backend()
    claim = f"onyxbot_approval_delivery:{decided.response_id}"
    if not cache.set_if_absent(claim, b"1", ex=_DELIVERY_CLAIM_TTL_S):
        return

    try:
        channel_name, _ = get_channel_name_from_id(
            client=web_client, channel_id=channel_id
        )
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
        outcome = run_thread_turn(
            parts,
            partial(saved_answer, decided.user_id),
            AnswerDelivery(
                web_client,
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
    except Exception:
        cache.delete(claim)
        raise
    # The response waits for another decision, or its answer did not post:
    # a later click delivers it.
    if outcome in (TurnOutcome.AWAITING_APPROVAL, TurnOutcome.FAILED):
        cache.delete(claim)
