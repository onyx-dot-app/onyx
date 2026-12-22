from enum import Enum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, SkipValidation

from onyx.configs.constants import MessageType
from onyx.configs.onyxbot_configs import (
    ONYX_BOT_DISABLE_DOCS_ONLY_ANSWER,
    ONYX_BOT_DISPLAY_ERROR_MSGS,
)
from onyx.context.search.models import Tag
from onyx.db.enums import ApprovalDecidedVia, ApprovalDecision
from onyx.db.models import ChannelConfig
from onyx.onyxbot.slack.constants import THINKING_STATUS
from onyx.server.query_and_chat.streaming_models import (
    AWAITING_USER,
    USER_CANCELLED,
    StreamingError,
    ToolApprovalRequest,
    ToolQuestionRequest,
)


class ChannelType(str, Enum):
    """Slack channel types."""

    IM = "im"  # Direct message
    MPIM = "mpim"  # Multi-person direct message
    PRIVATE_CHANNEL = "private_channel"  # Private channel
    PUBLIC_CHANNEL = "public_channel"  # Public channel
    UNKNOWN = "unknown"  # Unknown channel type


class SlackContext(BaseModel):
    """Context information for Slack bot interactions."""

    channel_type: ChannelType
    channel_id: str
    user_id: str
    message_ts: str | None = None  # Used as request ID for log correlation


class ThreadMessage(BaseModel):
    message: str
    sender: str | None = None
    role: MessageType = MessageType.USER
    # The Slack message ts, when the message was read from a thread.
    ts: str | None = None


class SlackFile(BaseModel):
    """A file attached to a Slack message, as the event lists it. A file the
    bot cannot open (deleted, or hidden by the workspace plan) has no URL."""

    id: str
    name: str | None = None
    mimetype: str | None = None
    size: int = 0
    url_private_download: str | None = None


class SlackMessageInfo(BaseModel):
    thread_messages: list[ThreadMessage]
    channel_to_respond: str
    msg_to_respond: str | None
    thread_to_respond: str | None
    sender_id: str | None
    email: str | None
    bypass_filters: bool  # User has tagged @OnyxBot
    is_slash_command: bool  # User is using /OnyxBot
    is_bot_dm: bool  # User is direct messaging to OnyxBot
    is_thread_follow_up: bool = False
    slack_context: SlackContext | None = None
    files: list[SlackFile] = []


class ActionValuesEphemeralMessageMessageInfo(BaseModel):
    bypass_filters: bool | None
    channel_to_respond: str | None
    msg_to_respond: str | None
    email: str | None
    sender_id: str | None
    thread_messages: list[ThreadMessage] | None
    is_slash_command: bool | None
    is_bot_dm: bool | None
    thread_to_respond: str | None


class ActionValuesEphemeralMessageChannelConfig(BaseModel):
    channel_name: str | None
    respond_tag_only: bool | None
    respond_to_bots: bool | None
    is_ephemeral: bool
    respond_member_group_list: list[str] | None
    answer_filters: (
        list[Literal["well_answered_postfilter", "questionmark_prefilter"]] | None
    )
    follow_up_tags: list[str] | None
    show_continue_in_web_ui: bool


class ActionValuesEphemeralMessage(BaseModel):
    original_question_ts: str | None
    feedback_reminder_id: str | None
    chat_message_id: int
    message_info: ActionValuesEphemeralMessageMessageInfo
    channel_conf: ActionValuesEphemeralMessageChannelConfig


class TurnOutcome(str, Enum):
    FINISHED = "finished"
    AWAITING_USER = "awaiting_user"
    STOPPED = "stopped"
    FAILED = "failed"


class SlackAnswerView(BaseModel):
    text: str = ""
    # The running tool steps, by placement, with their titles.
    open_steps: dict[str, str] = {}
    pending_approvals: list[ToolApprovalRequest] = []
    pending_questions: list[ToolQuestionRequest] = []
    generated_file_ids: list[str] = []
    message_id: int | None = None
    stop_reason: str | None = None
    error: StreamingError | None = None
    internal_search_steps: set[str] = set()
    internal_search_returned: bool = False

    @property
    def outcome(self) -> TurnOutcome:
        if self.stop_reason == USER_CANCELLED:
            return TurnOutcome.STOPPED
        if self.error is not None or self.message_id is None:
            return TurnOutcome.FAILED
        if self.stop_reason == AWAITING_USER:
            return TurnOutcome.AWAITING_USER
        if self.stop_reason == "finished":
            return TurnOutcome.FINISHED
        return TurnOutcome.FAILED

    @property
    def status(self) -> str:
        """The thread status: the latest running step, or thinking."""
        if not self.open_steps:
            return THINKING_STATUS
        title = list(self.open_steps.values())[-1]
        return f"is {title[:1].lower()}{title[1:]}…"


class ThreadTurnContext(BaseModel):
    message_info: SlackMessageInfo
    channel_conf: SkipValidation[ChannelConfig | None]
    offer_ephemeral_publication: bool = False
    skip_restated_question: bool = False
    channel_tags: list[Tag] = []
    drop_uncited_answer: bool = False
    drop_docs_only_answer: bool = ONYX_BOT_DISABLE_DOCS_ONLY_ANSWER
    rejected_files: list[str] = []
    show_errors: bool = ONYX_BOT_DISPLAY_ERROR_MSGS

    @property
    def replies_need_tag(self) -> bool:
        """Whether a thread reply reaches the bot only with a tag
        (`handle_message` drops untagged follow-ups in these channels)."""
        conf = self.channel_conf or {}
        return not self.message_info.is_bot_dm and bool(
            conf.get("require_tag_in_threads") or conf.get("is_ephemeral")
        )


class DecidedApproval(BaseModel):
    user_id: UUID
    chat_session_id: UUID
    response_id: int
    card: ToolApprovalRequest
    decision: ApprovalDecision
    decided_via: ApprovalDecidedVia
