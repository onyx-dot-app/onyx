import datetime
import json
import posixpath
import time
from collections.abc import Callable, Generator
from concurrent.futures import Future
from datetime import timedelta
from functools import partial
from typing import Annotated, Literal
from uuid import UUID

from anyio import CapacityLimiter
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Query,
    Request,
    Response,
)
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, JsonValue
from sqlalchemy.orm import Session

from onyx.access.access import user_can_access_chat_file
from onyx.agents.models import MessageDelivery, RunFailureKind, RunStatus
from onyx.auth.api_key import get_api_key_from_request
from onyx.auth.constants import NO_STORE_HEADERS
from onyx.auth.pat import get_hashed_pat_from_request
from onyx.auth.permissions import (
    has_explicit_permission,
    has_global_permission,
    require_permission,
    token_allows,
)
from onyx.background.task_utils import enqueue_user_file_deletes
from onyx.browser_extension.relay import connected_installations, end_grant
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.chat.agent_mentions import mentioned_agent_ids, resolve_agent_mentions
from onyx.chat.agent_stream import read_agent_stream_pointer
from onyx.chat.argument_headers import override_header_values
from onyx.chat.chat_processing_checker import (
    ADMISSION_CACHE_TIMEOUT_S,
    CHAT_BUSY,
    current_turn_owner,
    get_processing_stream,
    is_chat_session_processing,
    stop_current_turn,
)
from onyx.chat.chat_utils import (
    create_chat_session_from_request,
)
from onyx.chat.connections import answer_connect_card__no_commit
from onyx.chat.errors import unhandled_stream_error
from onyx.chat.file_preview import (
    convert_chat_file_preview_pdf,
    read_stored_chat_file_preview,
)
from onyx.chat.files import chat_session_stored_file_ids
from onyx.chat.incognito import (
    delete_incognito_generated_files,
    incognito_allowed_for_user,
)
from onyx.chat.incognito_context import teardown_incognito_session
from onyx.chat.mention_models import RecordedAgentMention, RecordedMention
from onyx.chat.models import (
    AnswerStream,
    AnswerStreamPart,
    ChatFullResponse,
    ChatResponseOutcome,
    CreateChatSessionID,
    PendingChatMessage,
    SavedToolQuestion,
)
from onyx.chat.presentation import overall_stop
from onyx.chat.process_message import (
    USER_INPUT_PENDING,
    dispatch_pending_chat_messages,
    handle_multi_model_stream,
    handle_stream_message_objects,
    process_chat_query,
    run_chat_turn,
)
from onyx.chat.prompt_utils import get_default_base_system_prompt
from onyx.chat.run_store import (
    ownerless_response_ids,
    request_response_stop,
    stop_response,
)
from onyx.chat.session_model import validate_session_request
from onyx.chat.session_naming import name_chat_session
from onyx.chat.stop_signal_checker import request_stop
from onyx.chat.stream_buffer import ChatStream, StreamChunkRead, read_stream_chunks
from onyx.chat.tool_approvals import action_now_blocked
from onyx.chat.tool_questions import card_answers, connect_target, connected
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.configs.chat_configs import (
    CHAT_HEARTBEAT_INTERVAL_S,
    CHAT_RESUME_POLL_INTERVAL_S,
    HARD_DELETE_CHATS,
)
from onyx.configs.constants import (
    PUBLIC_API_TAGS,
    MessageType,
    MilestoneRecordType,
)
from onyx.configs.model_configs import LITELLM_PASS_THROUGH_HEADERS
from onyx.configs.tool_configs import CUSTOM_TOOL_PASS_THROUGH_HEADERS
from onyx.db.access import (
    is_chat_output_file_of_session,
    user_can_read_chat_session,
)
from onyx.db.action_approval import get_chat_action_approval_for_user
from onyx.db.api_key import fetch_api_key_chat_scope, require_api_key_chat_history
from onyx.db.approval_request import (
    approval_scope,
    approvals_version,
    close_pending_approval_requests__no_commit,
    get_approval_request_for_user,
    has_pending_approval_requests,
    record_approval_decision__no_commit,
)
from onyx.db.chat import (
    add_chat_session__no_commit,
    add_chats_to_session_from_slack_thread,
    agent_subtree_ids,
    compacted_response_ids,
    delete_all_chat_sessions_for_user,
    delete_chat_artifact,
    delete_chat_session,
    duplicate_chat_session_for_user_from_slack,
    foreground_tree_response_ids,
    get_chat_artifact_file,
    get_chat_artifact_version_time,
    get_chat_message,
    get_chat_message_page_ids,
    get_chat_messages_by_session,
    get_chat_published_files,
    get_chat_session_by_id,
    get_chat_sessions_by_user,
    get_incognito_session_ids_for_user,
    get_latest_chat_message_id,
    get_owned_chat_session,
    get_pinned_chat_sessions,
    get_selected_branch,
    lock_agent,
    lock_chat_session_for_edit,
    response_invocation_chain,
    set_as_latest_chat_message,
    set_chat_artifact_title,
    set_chat_session_pinned,
    set_chat_session_tool_options__no_commit,
    set_preferred_response,
    translate_db_message_to_chat_message_detail,
    update_chat_session,
)
from onyx.db.chat_checkpoint import parked_response_ids
from onyx.db.chat_inputs import (
    active_agent_response_ids,
    chat_message_content,
    drop_agent_work__no_commit,
    get_human_input_session,
    interrupt_human_message__no_commit,
    list_human_messages,
    pause_chat_queue__no_commit,
    read_chat_inbox,
    submit_human_message__no_commit,
    withdraw_human_message__no_commit,
)
from onyx.db.chat_response import (
    load_chat_approvals,
    load_child_responses,
    waiting_approval_reply_ids,
)
from onyx.db.chat_search import search_chat_sessions
from onyx.db.chat_subagents import (
    agent_run_summaries,
    first_response_ids,
    latest_agent_response,
    latest_feedback_by_response,
    load_session_agent_metadata,
    selected_agent_message_ids,
)
from onyx.db.engine.sql_engine import (
    get_session,
    get_session_with_current_tenant,
    read_snapshot,
)
from onyx.db.enums import (
    ApprovalDecidedVia,
    ApprovalDecision,
    HostedPageRole,
    Permission,
    QuestionAnsweredVia,
    QuestionOutcome,
    record_mode_persists_content,
)
from onyx.db.feedback import create_chat_message_feedback, remove_chat_message_feedback
from onyx.db.file_record import FileRecordNotFoundError
from onyx.db.hosted_page import (
    add_page_comment__no_commit,
    check_page_size,
    delete_page_comment__no_commit,
    duplicate_page_for_user,
    get_hosted_page_role,
    get_listed_hosted_page,
    get_own_page_file,
    get_page_publisher_email,
    get_page_shares,
    hand_over_hosted_page__no_commit,
    host_own_chat_artifact__no_commit,
    is_hosted_page,
    is_hosted_page_pinned,
    list_hosted_pages,
    list_page_comments,
    list_page_versions,
    list_pages_editable_by_user,
    list_pages_shared_with_user,
    list_pinned_hosted_pages,
    lock_hosted_page_for_delete__no_commit,
    note_page_version_published,
    page_has_shares,
    pin_hosted_page__no_commit,
    record_page_open__no_commit,
    remove_page_group_share__no_commit,
    remove_page_user_share__no_commit,
    reopen_page_comment__no_commit,
    require_hosted_pages,
    resolve_page_comment__no_commit,
    restore_page_version,
    search_hosted_pages,
    set_page_user_share__no_commit,
    stop_hosting_chat_artifact__no_commit,
    unpin_hosted_page__no_commit,
    user_can_edit_hosted_page,
)
from onyx.db.hosted_page_data import (
    HOSTED_PAGE_DATA_VALUE_MAX_BYTES,
    delete_page_data__no_commit,
    get_page_data_entries,
    get_page_data_value,
    write_page_data__no_commit,
)
from onyx.db.hosted_page_request import page_requests_wait_for_owner
from onyx.db.incognito import (
    is_incognito_teardown_target,
    mark_incognito_user_files_deleting,
)
from onyx.db.models import (
    ApprovalRequest,
    ChatMessage,
    FileRecord,
    Persona,
    User,
)
from onyx.db.persona import get_persona_by_id, get_persona_names
from onyx.db.question_request import (
    get_question_request_for_user,
    get_response_question_requests,
    resolve_question_requests__no_commit,
)
from onyx.db.seeding import environment
from onyx.db.seeding.mock_ids import is_mock_chat_id
from onyx.db.token_limit import fetch_user_email
from onyx.db.usage import UsageType
from onyx.db.user_file import get_file_id_by_user_file_id
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_processing.file_types import PDF_MIME_TYPE
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.serving import (
    ATTACHMENT_SAFE_MIME_TYPES,
    RESPONSE_POLICY_VERSION,
    ensure_filename_extension,
    resolve_inline_disposition,
)
from onyx.indexing.chat_artifact_index import (
    delete_chat_artifacts_from_index,
    send_chat_artifact_index_tasks,
)
from onyx.integrations.actions import resolve_action_names
from onyx.integrations.models import ApprovalMode
from onyx.integrations.page_requests import (
    PageRequestsReview,
    review_page_requests,
    run_page_request,
    turn_on_page_requests__no_commit,
)
from onyx.integrations.policy import AgentOfResponse, action_always_asks
from onyx.llm.constants import LlmProviderNames
from onyx.llm.factory import (
    get_llm_for_persona,
    get_llm_token_counter,
)
from onyx.llm.models import (
    USER_SELECTABLE_REASONING_EFFORTS,
    ReasoningEffort,
    parse_user_selectable_reasoning_effort,
)
from onyx.microvm.availability import browser_tools_available, sandbox_tools_available
from onyx.oauth_provider.auth import get_oauth_provider_token_info
from onyx.secondary_llm_flows.chat_session_naming import (
    DEFAULT_CHAT_SESSION_NAME,
)
from onyx.server.api_key_usage import check_api_key_usage
from onyx.server.documents.models import PaginatedReturn
from onyx.server.features.action_policies.models import ApprovalChoice
from onyx.server.features.sandbox.firecracker.purge import (
    purge_deleted_chat_sessions,
)
from onyx.server.middleware.rate_limiting import get_feedback_rate_limiters
from onyx.server.query_and_chat.acp_stream import ChatAcpTranslator
from onyx.server.query_and_chat.chat_utils import (
    is_spreadsheet_mime_type,
    parse_spreadsheet_for_preview,
)
from onyx.server.query_and_chat.command_approvals import (
    decide_command_approval,
    saved_answer_or_conflict,
)
from onyx.server.query_and_chat.dev_examples import add_example_steps
from onyx.server.query_and_chat.models import (
    AdminHostedPage,
    ApprovalDecisionResponse,
    ChatApprovalDecisionRequest,
    ChatArtifactAccess,
    ChatArtifactFile,
    ChatFeedbackRequest,
    ChatMessageDetail,
    ChatMessageIdentifier,
    ChatQuestionAnswersRequest,
    ChatRenameRequest,
    ChatSearchResponse,
    ChatSessionCreationRequest,
    ChatSessionDetailResponse,
    ChatSessionDetails,
    ChatSessionGroup,
    ChatSessionProcessingStatus,
    ChatSessionsResponse,
    ChatSessionSummary,
    ChatSessionUpdateRequest,
    ChatSubagent,
    ChatSubagentHistory,
    CurrentStreamInfo,
    EditableHostedPage,
    HostedPageCommentList,
    HostedPageCommentRequest,
    HostedPageCommentView,
    HostedPageCopy,
    HostedPageDataEntry,
    HostedPageDataValue,
    HostedPageDataWrite,
    HostedPageDetails,
    HostedPageForReader,
    HostedPageHandOver,
    HostedPageRestore,
    HostedPageSearchResponse,
    HostedPageShareRequest,
    HostedPageShares,
    HostedPageState,
    HostedPageVersion,
    HostedPageView,
    MessageOrigin,
    PageRequestResult,
    PageRequestRun,
    PageRequestsTurnOn,
    PendingChatMessageRequest,
    PinnedHostedPage,
    QuestionAnswersResponse,
    RenameChatSessionResponse,
    SendMessageRequest,
    SetPreferredResponseRequest,
    SharedChatStatus,
    SharedHostedPage,
    StopChatResponse,
    StopSubagentsRequest,
    StopSubagentsResponse,
    UpdateChatSessionReasoningRequest,
    UpdateChatSessionTemperatureRequest,
    UpdateChatSessionThreadRequest,
)
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.session_loading import (
    load_session_tools,
    translate_assistant_message_to_packets,
)
from onyx.server.query_and_chat.streaming_models import (
    OverallStop,
    Packet,
    StreamCursor,
    ToolApprovalRequest,
    UserMessagePacket,
    heartbeat_packet,
)
from onyx.server.query_and_chat.token_limit import (
    check_token_rate_limits,
)
from onyx.server.settings.store import load_browser_enabled
from onyx.server.stream_body import StreamPause, stream_body
from onyx.server.usage_limits import (
    check_usage_and_raise,
    is_usage_limits_enabled,
    record_usage,
)
from onyx.server.utils import bounded_body_route, get_json_line
from onyx.skills.naming import called_persona_id, mentioned_persona_id
from onyx.tools.models import ToolOptions
from onyx.tools.tool_implementations.mcp.elicitation import elicitation_content
from onyx.tools.tool_implementations.question.models import SWITCH_LABEL
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactNotFound,
    BrowserTarget,
    PublishedFileView,
)
from onyx.tools.tool_implementations.subagents.models import ChatConfiguration
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from onyx.utils.headers import get_relevant_headers
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import sanitize_string
from onyx.utils.telemetry import mt_cloud_telemetry
from onyx.utils.variable_functionality import fetch_versioned_implementation
from shared_configs.configs import IS_PLAYGROUND
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# Largest page a client can ask of `get-chat-session`.
MAX_CHAT_SESSION_PAGE_SIZE = 200

router = APIRouter(prefix="/chat")


def _get_available_tokens_for_persona(
    persona: Persona,
    db_session: Session,
    user: User,
) -> int:
    def _get_non_reserved_input_tokens(
        model_max_input_tokens: int,
        system_and_agent_prompt_tokens: int,
        num_tools: int,
        token_reserved_per_tool: int = 256,
        # Estimating for a long user input message, hard to know ahead of time
        default_reserved_tokens: int = 2000,
    ) -> int:
        return (
            model_max_input_tokens
            - system_and_agent_prompt_tokens
            - num_tools * token_reserved_per_tool
            - default_reserved_tokens
        )

    llm = get_llm_for_persona(persona=persona, user=user, user_defaults=None)
    token_counter = get_llm_token_counter(llm)

    if persona.replace_base_system_prompt and persona.system_prompt:
        # User has opted to replace the base system prompt entirely
        combined_prompt_tokens = token_counter(persona.system_prompt)
    else:
        # Default behavior: prepend custom prompt to base system prompt
        system_prompt = get_default_base_system_prompt(db_session)
        agent_prompt = persona.system_prompt + " " if persona.system_prompt else ""
        combined_prompt_tokens = token_counter(agent_prompt + system_prompt)

    return _get_non_reserved_input_tokens(
        model_max_input_tokens=llm.config.max_input_tokens,
        system_and_agent_prompt_tokens=combined_prompt_tokens,
        num_tools=len(persona.tools),
    )


@router.get("/get-user-chat-sessions", tags=PUBLIC_API_TAGS)
def get_user_chat_sessions(
    user: User = Depends(require_permission(Permission.READ_CHAT)),
    db_session: Session = Depends(get_session),
    project_id: int | None = None,
    only_non_project_chats: bool = True,
    include_failed_chats: bool = False,
    page_size: int = Query(default=50, ge=1, le=100),
    before: str | None = Query(default=None),
) -> ChatSessionsResponse:
    require_api_key_chat_history(db_session, user)
    user_id = user.id

    try:
        before_dt = (
            datetime.datetime.fromisoformat(before) if before is not None else None
        )
    except ValueError:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Invalid 'before' timestamp format",
            status_code_override=422,
        )

    try:
        # Fetch one extra to determine if there are more results
        chat_sessions = get_chat_sessions_by_user(
            user_id=user_id,
            deleted=False,
            db_session=db_session,
            project_id=project_id,
            only_non_project_chats=only_non_project_chats,
            include_failed_chats=include_failed_chats,
            # The owner's own history is the one surface incognito hides from.
            exclude_incognito=True,
            limit=page_size + 1,
            before=before_dt,
        )

    except ValueError:
        raise ValueError("Chat session does not exist or has been deleted")

    has_more = len(chat_sessions) > page_size
    chat_sessions = chat_sessions[:page_size]

    return ChatSessionsResponse(
        sessions=[ChatSessionDetails.from_model(chat) for chat in chat_sessions],
        has_more=has_more,
        pinned_sessions=[
            ChatSessionDetails.from_model(chat)
            for chat in get_pinned_chat_sessions(db_session, user_id)
        ]
        if before_dt is None and project_id is None
        else [],
    )


@router.put("/update-chat-session-temperature")
def update_chat_session_temperature(
    update_thread_req: UpdateChatSessionTemperatureRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    chat_session = lock_chat_session_for_edit(
        chat_session_id=update_thread_req.chat_session_id,
        user_id=user.id,
        db_session=db_session,
    )

    # Validate temperature_override
    if update_thread_req.temperature_override is not None:
        if (
            update_thread_req.temperature_override < 0
            or update_thread_req.temperature_override > 2
        ):
            raise OnyxError(
                OnyxErrorCode.BAD_REQUEST, "Temperature must be between 0 and 2"
            )

        # Additional check for Anthropic models
        if (
            chat_session.current_alternate_model
            and LlmProviderNames.ANTHROPIC
            in chat_session.current_alternate_model.lower()
        ):
            if update_thread_req.temperature_override > 1:
                raise OnyxError(
                    OnyxErrorCode.BAD_REQUEST,
                    "Temperature for Anthropic models must be between 0 and 1",
                )

    chat_session.temperature_override = update_thread_req.temperature_override

    add_chat_session__no_commit(db_session, chat_session)
    db_session.commit()


@router.put("/update-chat-session-reasoning")
def update_chat_session_reasoning(
    update_thread_req: UpdateChatSessionReasoningRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    chat_session = lock_chat_session_for_edit(
        chat_session_id=update_thread_req.chat_session_id,
        user_id=user.id,
        db_session=db_session,
    )

    # NULL clears the override. Any set value must be a user-selectable effort.
    reasoning_effort: ReasoningEffort | None = None
    if update_thread_req.reasoning_effort_override is not None:
        try:
            reasoning_effort = parse_user_selectable_reasoning_effort(
                update_thread_req.reasoning_effort_override
            )
        except ValueError:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "reasoning_effort_override must be one of: "
                + ", ".join(
                    effort.value
                    for effort in ReasoningEffort
                    if effort in USER_SELECTABLE_REASONING_EFFORTS
                ),
            )

    chat_session.reasoning_effort_override = reasoning_effort
    add_chat_session__no_commit(db_session, chat_session)
    db_session.commit()


@router.put("/update-chat-session-model")
def update_chat_session_model(
    update_thread_req: UpdateChatSessionThreadRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    chat_session = lock_chat_session_for_edit(
        chat_session_id=update_thread_req.chat_session_id,
        user_id=user.id,
        db_session=db_session,
    )
    chat_session.current_alternate_model = update_thread_req.new_alternate_model

    add_chat_session__no_commit(db_session, chat_session)
    db_session.commit()


def _shared_mentions(mentions: list[RecordedMention]) -> list[RecordedMention]:
    """The picks that a shared view shows: the agents that the question
    named, whose answers it shows under their names, and no skill or
    integration that the owner picked."""
    return [m for m in mentions if isinstance(m, RecordedAgentMention)]


def _redact_shared_packet(packet: Packet) -> Packet:
    """A shared view shows no skills the owner picked: not on questions and
    not on messages accepted during a response. It also names no integration
    on an approval card, as the viewer may not have access."""
    if isinstance(packet.obj, UserMessagePacket):
        return packet.model_copy(
            update={
                "obj": packet.obj.model_copy(
                    update={"mentions": _shared_mentions(packet.obj.mentions)}
                )
            }
        )
    if isinstance(packet.obj, ToolApprovalRequest):
        return packet.model_copy(
            update={"obj": packet.obj.model_copy(update={"app_name": None})}
        )
    return packet


def _redact_shared_lines(block: str) -> str:
    """Redact a block of buffered stream lines for a shared reader: each
    packet as ``_redact_shared_packet`` does, and the skills on the line that
    names the turn's question and responses."""
    lines = block.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if '"mentions"' not in line and '"tool_approval_request"' not in line:
            continue
        data = json.loads(line)
        if "obj" in data:
            lines[index] = get_json_line(
                _redact_shared_packet(Packet.model_validate(data)).model_dump()
            )
        elif "mentions" in data:
            lines[index] = get_json_line(
                {
                    **data,
                    "mentions": [
                        m for m in data["mentions"] if m.get("type") == "agent"
                    ],
                }
            )
    return "".join(lines)


@router.get("/get-chat-session/{session_id}", tags=PUBLIC_API_TAGS)
def get_chat_session(
    session_id: UUID,
    is_shared: bool = False,
    include_deleted: bool = False,
    # In `Annotated`, so a direct call (as in tests) gets the plain default.
    limit: Annotated[
        int | None,
        Query(
            ge=1,
            le=MAX_CHAT_SESSION_PAGE_SIZE,
            description=(
                "Return one page of the current branch: its last `limit` "
                "messages and their children. `has_older_messages` tells "
                "whether the branch has messages before the page. Without it, "
                "every message on every branch is returned."
            ),
        ),
    ] = None,
    before_message_id: Annotated[
        int | None,
        Query(
            description=(
                "With `limit`, return the page that ends before this message. "
                "Pass the oldest loaded message to load the next older page."
            ),
        ),
    ] = None,
    user: User = Depends(
        require_permission(Permission.READ_CHAT, allow_anonymous=True)
    ),
    db_session: Session = Depends(get_session),
) -> ChatSessionDetailResponse:
    user_id = user.id
    try:
        chat_session = get_chat_session_by_id(
            chat_session_id=session_id,
            user_id=user_id,
            db_session=db_session,
            is_shared=is_shared,
            include_deleted=include_deleted,
        )
    except ValueError:
        if is_shared:
            # One answer for a chat that is private, deleted or was never
            # there: a reader of a share link learns nothing about a chat
            # that is not shared with them.
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Chat session not found")
        try:
            # If we failed to get a chat session, try to retrieve the session with
            # less restrictive filters in order to identify what exactly mismatched
            # so we can bubble up an accurate error code andmessage.
            existing_chat_session = get_chat_session_by_id(
                chat_session_id=session_id,
                user_id=None,
                db_session=db_session,
                is_shared=False,
                include_deleted=True,
            )
        except ValueError:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Chat session not found")

        if not include_deleted and existing_chat_session.deleted:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Chat session has been deleted")

        if user_id is not None and existing_chat_session.user_id not in (
            user_id,
            None,
        ):
            raise OnyxError(OnyxErrorCode.UNAUTHORIZED, "Access denied")

        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Chat session not found")

    # for chat-seeding: if the session is unassigned, assign it now. This is done here
    # to avoid another back and forth between FE -> BE before starting the first
    # message generation
    if chat_session.user_id is None and user_id is not None:
        chat_session.user_id = user_id
        db_session.commit()

    # Read admission and the approvals version before the messages. A turn
    # saves before it releases admission, so an idle result means the page
    # holds that turn's saves, and a request that opens meanwhile changes the
    # version.
    current_stream: CurrentStreamInfo | None = None
    is_processing = True
    try:
        cache = get_cache_backend(operation_timeout_s=ADMISSION_CACHE_TIMEOUT_S)
        is_processing = is_chat_session_processing(session_id, cache)
        stream = get_processing_stream(session_id, cache)
        if stream is not None:
            current_stream = CurrentStreamInfo(
                stream_id=stream.stream_id, response_ids=stream.response_ids
            )
    except Exception:
        is_processing = True
        logger.exception(
            "An error occurred while checking if the chat session is processing"
        )
    with read_snapshot(db_session):
        version = approvals_version(db_session, session_id)

        page_message_ids: set[int] | None = None
        has_older_messages = False
        if limit is not None:
            # The latest page reaches back to every waiting card's reply, so a
            # client that loads only that page shows every waiting card.
            page_message_ids, has_older_messages = get_chat_message_page_ids(
                chat_session_id=session_id,
                db_session=db_session,
                limit=limit,
                before_message_id=before_message_id,
                waiting_reply_ids=waiting_approval_reply_ids(db_session, session_id)
                if before_message_id is None
                else (),
            )
        chat_message_details, replay_packet_lists = _session_messages_and_packets(
            db_session, session_id, user_id, page_message_ids
        )
        if (
            environment.LOCAL_SEEDING
            and session_id.version == 5
            and user_id is not None
            and not is_shared
        ):
            add_example_steps(
                session_id,
                chat_session.time_created,
                user_id,
                chat_message_details,
                replay_packet_lists,
            )
        # The client keeps the list from a latest-page load, and the shared view
        # from its full load; an older page does not need it. Read after the
        # replay, so the list holds every file that a replayed call published.
        published_files = (
            get_chat_published_files(session_id, db_session)
            if before_message_id is None and (limit is not None or is_shared)
            else None
        )
        if is_shared:
            # A shared view shows no skills the owner picked on questions.
            chat_message_details = [
                detail.model_copy(
                    update={"mentions": _shared_mentions(detail.mentions)}
                )
                for detail in chat_message_details
            ]
            replay_packet_lists = [
                [_redact_shared_packet(packet) for packet in packets]
                for packets in replay_packet_lists
            ]

        return ChatSessionDetailResponse(
            chat_session_id=session_id,
            description=chat_session.description,
            persona_id=chat_session.persona_id,
            persona_name=chat_session.persona.name if chat_session.persona else None,
            personal_icon_name=chat_session.persona.icon_name,
            current_alternate_model=chat_session.current_alternate_model,
            messages=chat_message_details,
            time_created=chat_session.time_created,
            shared_status=chat_session.shared_status,
            current_temperature_override=chat_session.temperature_override,
            current_reasoning_effort_override=chat_session.reasoning_effort_override,
            deleted=chat_session.deleted,
            owner_name=chat_session.user.personal_name if chat_session.user else None,
            # Packets are now directly serialized as Packet Pydantic models
            packets=replay_packet_lists,
            current_stream=current_stream,
            approvals_version=version,
            is_processing=is_processing,
            incognito=chat_session.incognito_record_mode is not None,
            has_older_messages=has_older_messages,
            published_files=published_files,
            # Only the owner's composer reads the options; a shared view shows none.
            tool_options=chat_session.tool_options
            if user_id is not None and chat_session.user_id == user_id
            else None,
        )


@router.post("/create-chat-session", tags=PUBLIC_API_TAGS)
def create_new_chat_session(
    chat_session_creation_request: ChatSessionCreationRequest,
    user: User = Depends(
        require_permission(Permission.WRITE_CHAT, allow_anonymous=True)
    ),
    db_session: Session = Depends(get_session),
) -> CreateChatSessionID:
    try:
        new_chat_session = create_chat_session_from_request(
            chat_session_request=chat_session_creation_request,
            user=user,
            db_session=db_session,
        )
    except OnyxError:
        # Carries its own status and detail (e.g. incognito refused).
        raise
    except ValueError as e:
        # Project or persona access denied
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, str(e))
    except Exception as e:
        logger.exception(e)
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, "Invalid Persona provided.")

    return CreateChatSessionID(
        chat_session_id=new_chat_session.id,
        incognito=new_chat_session.incognito_record_mode is not None,
    )


@router.put("/rename-chat-session")
def rename_chat_session(
    rename_req: ChatRenameRequest,
    request: Request,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> RenameChatSessionResponse:
    name = rename_req.name
    chat_session_id = rename_req.chat_session_id
    user_id = user.id

    if name:
        with get_session_with_current_tenant() as db_session:
            chat_session = update_chat_session(
                db_session=db_session,
                user_id=user_id,
                chat_session_id=chat_session_id,
                description=name,
            )
        # Echo what was stored: a content-free session drops the title, and
        # reporting the requested one would show a rename that did not happen.
        return RenameChatSessionResponse(new_name=chat_session.description or "")

    with get_session_with_current_tenant() as db_session:
        chat_session = get_chat_session_by_id(
            chat_session_id=chat_session_id,
            user_id=user_id,
            db_session=db_session,
        )
        # Auto-naming derives a title from the conversation and writes it to the
        # session row. A non-persisting incognito mode keeps no content in
        # Postgres, so it keeps the fallback name and skips the LLM call.
        if not record_mode_persists_content(chat_session.incognito_record_mode):
            return RenameChatSessionResponse(new_name=DEFAULT_CHAT_SESSION_NAME)

    # Returns a saved name, including one the chat turn is still generating.
    try:
        new_name = name_chat_session(
            chat_session_id=chat_session_id,
            user=user,
            additional_headers=get_relevant_headers(
                request.headers, LITELLM_PASS_THROUGH_HEADERS
            ),
            regenerate=rename_req.regenerate,
        )
    except OnyxError:
        raise
    except Exception as error:
        if not rename_req.regenerate:
            raise
        # A failed regeneration keeps the old name and reports the model failure.
        logger.warning("Failed to regenerate chat session name: %s", error)
        raise OnyxError(
            OnyxErrorCode.LLM_PROVIDER_ERROR,
            "Could not generate a new chat name",
        ) from error
    return RenameChatSessionResponse(new_name=new_name)


@router.patch("/chat-session/{session_id}")
def patch_chat_session(
    session_id: UUID,
    chat_session_update_req: ChatSessionUpdateRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    user_id = user.id
    update_chat_session(
        db_session=db_session,
        user_id=user_id,
        chat_session_id=session_id,
        sharing_status=chat_session_update_req.sharing_status,
    )
    return None


@router.put("/chat-session/{session_id}/pin")
def pin_chat_session(
    session_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Pins a chat that the user owns to their sidebar. A second call changes
    nothing."""
    set_chat_session_pinned(db_session, session_id, user.id, pinned=True)


@router.delete("/chat-session/{session_id}/pin")
def unpin_chat_session(
    session_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """A second call changes nothing."""
    set_chat_session_pinned(db_session, session_id, user.id, pinned=False)


def _teardown_incognito_after_delete(chat_session_id: UUID, user_id: UUID) -> None:
    """The rows are already gone, so a failed teardown is logged rather than
    failing a delete the caller cannot retry. The context TTL is the backstop.

    Uploads are queued here too, so deleting a chat cleans up the same things
    the dedicated teardown endpoint does."""
    try:
        with get_session_with_current_tenant() as db_session:
            mark_incognito_user_files_deleting(db_session, chat_session_id, user_id)
            db_session.commit()
    except Exception:
        logger.exception("Incognito file cleanup failed for %s", chat_session_id)
    try:
        teardown_incognito_session(chat_session_id)
    except Exception:
        logger.exception("Incognito teardown failed for session %s", chat_session_id)


@router.delete("/delete-all-chat-sessions", tags=PUBLIC_API_TAGS)
def delete_all_chat_sessions(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> None:
    # Short sessions: the file store and index deletes hold no database
    # connection.
    with get_session_with_current_tenant() as db_session:
        incognito_session_ids = get_incognito_session_ids_for_user(user.id, db_session)
    # Blobs first, and nothing is deleted while any remain: their ids live on
    # the rows this is about to drop, so the other order strands them.
    if not all(
        delete_incognito_generated_files(incognito_id)
        for incognito_id in incognito_session_ids
    ):
        raise OnyxError(
            OnyxErrorCode.SERVICE_UNAVAILABLE,
            "Some generated files could not be deleted yet. Try again shortly.",
        )
    try:
        with get_session_with_current_tenant() as db_session:
            deleted_ids, artifact_ids = delete_all_chat_sessions_for_user(
                user=user, db_session=db_session
            )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, str(e))
    delete_chat_artifacts_from_index(artifact_ids)
    purge_deleted_chat_sessions(user.id, deleted_ids)
    # Read after the delete commits: a park either commits first or refuses.
    if not HARD_DELETE_CHATS:
        with get_session_with_current_tenant() as db_session:
            parked_ids = parked_response_ids(db_session, user.id)
        _end_parked_responses(parked_ids)
    for incognito_id in incognito_session_ids:
        _teardown_incognito_after_delete(incognito_id, user.id)


def _end_parked_responses(response_ids: list[int]) -> None:
    """End the parked responses of soft-deleted chats, which nothing can
    decide anymore: their requests, checkpoints and program dumps go. A hard
    delete removes them with the chat."""
    if not response_ids:
        return
    cache = get_cache_backend()
    tenant_id = get_current_tenant_id()
    for response_id in response_ids:
        try:
            stop_response(cache, tenant_id, response_id, "user")
        except Exception:
            logger.exception("Could not end parked response %s", response_id)


def _hard_delete_for_request(hard_delete: bool | None) -> bool:
    """Whether a delete removes the chat's rows or only marks the chat deleted.
    The request may choose, except on the playground, where the server
    setting decides: the per-user image limit counts the images of the user's
    chats (`onyx/db/usage.py:count_generated_images`), and a hard delete
    would give those images back."""
    if hard_delete is None or IS_PLAYGROUND:
        return HARD_DELETE_CHATS
    return hard_delete


@router.delete("/delete-chat-session/{session_id}", tags=PUBLIC_API_TAGS)
def delete_chat_session_by_id(
    session_id: UUID,
    hard_delete: bool | None = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> None:
    user_id = user.id
    actual_hard_delete = _hard_delete_for_request(hard_delete)
    # Short sessions: the file store and index deletes hold no database
    # connection.
    try:
        with get_session_with_current_tenant() as db_session:
            session = get_chat_session_by_id(
                chat_session_id=session_id, user_id=user_id, db_session=db_session
            )
        is_incognito = session.incognito_record_mode is not None
        if is_incognito and not delete_incognito_generated_files(session_id):
            raise OnyxError(
                OnyxErrorCode.SERVICE_UNAVAILABLE,
                "Some generated files could not be deleted yet. Try again shortly.",
            )
        with get_session_with_current_tenant() as db_session:
            artifact_ids = delete_chat_session(
                user_id, session_id, db_session, hard_delete=actual_hard_delete
            )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, str(e))
    delete_chat_artifacts_from_index(artifact_ids)
    purge_deleted_chat_sessions(user_id, [session_id])
    # Read after the delete commits: a park either commits first or refuses.
    if not actual_hard_delete:
        with get_session_with_current_tenant() as db_session:
            parked_ids = parked_response_ids(db_session, user.id, session_id)
        _end_parked_responses(parked_ids)
    if is_incognito:
        _teardown_incognito_after_delete(session_id, user.id)


class IncognitoAvailabilityResponse(BaseModel):
    available: bool


@router.get("/incognito-availability")
def get_incognito_availability(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> IncognitoAvailabilityResponse:
    """Whether the acting user may start an incognito chat, so the client can
    hide the toggle. The create endpoint enforces the same rule regardless."""
    return IncognitoAvailabilityResponse(
        available=incognito_allowed_for_user(user, db_session)
    )


@router.post("/end-incognito-session/{session_id}", tags=PUBLIC_API_TAGS)
def end_incognito_session(
    session_id: UUID,
    bg_tasks: BackgroundTasks,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> None:
    """Drop an incognito session's live context the moment the chat closes.

    The context TTL is only the backstop for when this never arrives, such as
    a hard tab close. Uploads are found by session id, so one still in flight
    when the user leaves, or one attached before any message created the
    session, is queued for deletion just the same.
    """
    # A short session: the file store deletes and the teardown hold no
    # database connection.
    with get_session_with_current_tenant() as db_session:
        if not is_incognito_teardown_target(db_session, session_id, user.id):
            return
        # Durable file marking runs before the Redis teardown: the beacon is
        # one-shot, so a failure after this point still leaves the files queued
        # for deletion rather than stored but hidden.
        deletable_ids = mark_incognito_user_files_deleting(
            db_session, session_id, user.id
        )
        db_session.commit()

    # Nothing past the commit may raise. This is a one-shot beacon, so an error
    # reaches nobody who can act on it, and raising would discard the response
    # carrying the in-process drain that a Celery-less deployment relies on.
    enqueue_user_file_deletes(
        deletable_ids, tenant_id=get_current_tenant_id(), bg_tasks=bg_tasks
    )
    for what, step in (
        (
            "delete generated files",
            lambda: delete_incognito_generated_files(session_id),
        ),
        ("end the context", lambda: teardown_incognito_session(session_id)),
    ):
        try:
            if step() is False:
                logger.warning(
                    "Incognito teardown could not %s for %s", what, session_id
                )
        except Exception:
            logger.exception("Incognito teardown could not %s for %s", what, session_id)


def _reject_while_user_input_waits(db_session: Session, chat_session_id: UUID) -> None:
    """The user may draft but not send while the selected response is parked:
    its waits, its own requests and questions or a foreground subtree's
    requests, are on the user. A background agent waits independently and
    does not block. A typed answer to the response's questions goes through
    the question answers route."""
    selected, _ = get_selected_branch(db_session, chat_session_id)
    if selected is not None and selected.response_status == RunStatus.SUSPENDED:
        raise OnyxError(OnyxErrorCode.APPROVAL_PENDING, USER_INPUT_PENDING)


def _limit_mcp_oauth_turn(
    chat_message_req: SendMessageRequest, request: Request
) -> bool:
    """Whether an OAuth provider token, an MCP client, sends the message. The
    consent screen grants such an app new chats only, and never the user's own
    Chrome."""
    if get_oauth_provider_token_info(request) is None:
        return False
    if chat_message_req.chat_session_id is not None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "An app connected through OAuth can only start new chats.",
        )
    chat_message_req.browser = BrowserTarget.SANDBOX
    return True


def _packets_and_pauses(
    packets: AnswerStream, reader_future: Future[ChatStream]
) -> Generator[AnswerStreamPart | StreamPause, None, None]:
    """The packets of a turn, with a pause where the turn has none yet and a
    heartbeat after each pause that no packet ended. The preparation of the
    turn, before its reader exists, blocks."""
    while True:
        if reader_future.done():
            reader = reader_future.result()
            if not reader.is_ready:
                yield reader.pause()
                if not reader.is_ready:
                    yield heartbeat_packet()
                    continue
        try:
            packet = next(packets)
        except StopIteration:
            return
        yield packet


# A turn can wait for a database slot in its preparation (`session_slots.py`).
# In a burst, these waits would take every thread of the API threadpool. The
# number is above the 16 slots of the default pool, so no slot stays empty.
_preparation_threads = CapacityLimiter(20)


def _stream_chat_response(
    packets: AnswerStream,
    reader_future: Future[ChatStream],
    protocol_version: int = 1,
) -> StreamingResponse:
    def stream_generator() -> Generator[str | StreamPause, None, None]:
        # v2 re-shapes each object as an ACP update (acp_stream.py).
        acp = ChatAcpTranslator() if protocol_version == 2 else None
        try:
            for obj in _packets_and_pauses(packets, reader_future):
                if isinstance(obj, StreamPause):
                    yield obj
                elif acp is None:
                    yield get_json_line(obj.model_dump())
                else:
                    for update in acp.translate(obj.model_dump()):
                        yield get_json_line(update)

        except Exception as e:
            logger.exception("Error in chat message streaming")
            error = unhandled_stream_error(e).model_dump()
            if acp is None:
                yield get_json_line(error)
            else:
                for update in acp.translate(error):
                    yield get_json_line(update)

        finally:
            if isinstance(packets, Generator):
                packets.close()
            logger.debug("Stream generator finished")

    return StreamingResponse(
        stream_body(stream_generator(), _preparation_threads),
        media_type="text/event-stream",
    )


# NOTE: This endpoint is extremely central to the application, any changes to it should be reviewed and approved by an experienced
# team member. It is very important to 1. avoid bloat and 2. that this remains backwards compatible across versions.
@router.post(
    "/send-chat-message",
    response_model=ChatFullResponse,  # no-response-model: allow the handler also returns a Response, so the annotation is a union
    tags=PUBLIC_API_TAGS,
    responses={
        200: {
            "description": (
                "If `stream=true`, returns `text/event-stream`.\n"
                "If `stream=false`, returns `application/json` (ChatFullResponse). "
                "When tool calls wait for the user, the response stops and "
                "lists them: approval requests in `pending_tool_approvals`, "
                "and questions in `pending_tool_questions`. After the "
                "decisions and answers it continues in the chat session."
            ),
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                    "examples": {
                        "stream": {
                            "summary": "Stream of NDJSON AnswerStreamPart's",
                            "value": "string",
                        }
                    },
                },
            },
        }
    },
)
def handle_send_chat_message(
    chat_message_req: SendMessageRequest,
    request: Request,
    user: User = Depends(
        require_permission(Permission.WRITE_CHAT, allow_anonymous=True)
    ),
    _rate_limit_check: None = Depends(check_token_rate_limits),
    _api_key_usage_check: None = Depends(check_api_key_usage),
) -> StreamingResponse | ChatFullResponse:
    """
    This endpoint is used to send a new chat message.

    Args:
        chat_message_req (SendMessageRequest): Details about the new chat message.
            - When stream=True (default): Returns StreamingResponse with SSE
            - When stream=False: Returns ChatFullResponse with complete data, or
              with `pending_tool_approvals` and `pending_tool_questions` when
              the response stops because tool calls wait for the user
        request (Request): The current HTTP request context.
        user (User): The current user, obtained via dependency injection.
        _ (None): Rate limit check is run if user/group/global rate limits are enabled.

    Returns:
        StreamingResponse | ChatFullResponse: Either streams or returns complete response.
    """
    # Session id only: the session's incognito mode isn't loaded yet, and a
    # verbatim prompt in the debug log would be exactly the durable message
    # log incognito must never leave behind.
    logger.debug(
        "Received new chat message for session %s", chat_message_req.chat_session_id
    )

    # Check before streaming starts, so the client gets a status, not a packet.
    # Only the session's owner learns that it waits; the turn reports any
    # other caller's access error.
    if chat_message_req.chat_session_id is not None:
        owns_chat = False
        with get_session_with_current_tenant() as db_session:
            try:
                chat_session = get_chat_session_by_id(
                    chat_session_id=chat_message_req.chat_session_id,
                    user_id=user.id,
                    db_session=db_session,
                )
            except ValueError:
                pass
            else:
                _reject_while_user_input_waits(
                    db_session, chat_message_req.chat_session_id
                )
                resolve_agent_mentions(
                    db_session,
                    user,
                    chat_session,
                    chat_message_req.mentions,
                    fetch_api_key_chat_scope(db_session, user),
                )
                owns_chat = True
        # The turn itself claims the chat later. In a burst that can be after
        # the running turn ends, and both messages would get an answer. A turn
        # releases its chat before its stream ends, so the next message of a
        # client that read the whole answer is not refused.
        if owns_chat and is_chat_session_processing(
            chat_message_req.chat_session_id,
            get_cache_backend(operation_timeout_s=ADMISSION_CACHE_TIMEOUT_S),
        ):
            raise OnyxError(OnyxErrorCode.CONFLICT, CHAT_BUSY)

    chat_message_req.tool_options = resolve_action_names(chat_message_req.tool_options)

    tenant_id = get_current_tenant_id()
    mt_cloud_telemetry(
        tenant_id=tenant_id,
        distinct_id=tenant_id if user.is_anonymous else str(user.id),
        event=MilestoneRecordType.RAN_QUERY,
    )

    # Authentication identifies the Discord bot's service API key, not a
    # request field.
    discord_bot = getattr(  # ods: ignore[getattr]
        request.state, "discord_bot_api_key", False
    )
    mcp_oauth_client = _limit_mcp_oauth_turn(chat_message_req, request)
    # Override origin to API when authenticated via API key, PAT or OAuth
    # token to prevent clients from polluting telemetry data
    if (
        get_api_key_from_request(request)
        or get_hashed_pat_from_request(request)
        or mcp_oauth_client
    ):
        chat_message_req.origin = (
            MessageOrigin.DISCORDBOT if discord_bot else MessageOrigin.API
        )

    # Discord and MCP clients cannot show approval requests, so their turns
    # are not offered an action that would ask.
    approval_mode = (
        ApprovalMode.NO_APPROVER
        if discord_bot or mcp_oauth_client
        else ApprovalMode.INTERACTIVE
    )

    validate_session_request(chat_message_req)

    reader_future = Future[ChatStream]()

    # Multi-model streaming path: 2-3 LLMs in parallel (streaming only)
    is_multi_model = (
        chat_message_req.llm_overrides is not None
        and len(chat_message_req.llm_overrides) > 1
    )
    if is_multi_model and chat_message_req.stream:
        # Narrowed here; is_multi_model already checked llm_overrides is not None
        llm_overrides = chat_message_req.llm_overrides or []

        packets = handle_multi_model_stream(
            new_msg_req=chat_message_req,
            user=user,
            llm_overrides=llm_overrides,
            litellm_additional_headers=get_relevant_headers(
                request.headers, LITELLM_PASS_THROUGH_HEADERS
            ),
            custom_tool_additional_headers=get_relevant_headers(
                request.headers, CUSTOM_TOOL_PASS_THROUGH_HEADERS
            ),
            mcp_headers=chat_message_req.mcp_headers,
            request_headers=dict(request.headers),
            approval_mode=approval_mode,
            reader_future=reader_future,
        )
        return _stream_chat_response(packets, reader_future)

    if is_multi_model and not chat_message_req.stream:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Multi-model mode (llm_overrides with >1 entry) requires stream=True.",
        )

    # Non-streaming path: consume all packets and return complete response
    if not chat_message_req.stream:
        if is_usage_limits_enabled():
            with get_session_with_current_tenant() as usage_db_session:
                check_usage_and_raise(
                    db_session=usage_db_session,
                    usage_type=UsageType.NON_STREAMING_API_CALLS,
                    tenant_id=tenant_id,
                    pending_amount=1,
                )
                record_usage(
                    db_session=usage_db_session,
                    usage_type=UsageType.NON_STREAMING_API_CALLS,
                    amount=1,
                    tenant_id=tenant_id,
                )
                usage_db_session.commit()

        result = run_chat_turn(
            new_msg_req=chat_message_req,
            user=user,
            litellm_additional_headers=get_relevant_headers(
                request.headers, LITELLM_PASS_THROUGH_HEADERS
            ),
            custom_tool_additional_headers=get_relevant_headers(
                request.headers, CUSTOM_TOOL_PASS_THROUGH_HEADERS
            ),
            mcp_headers=chat_message_req.mcp_headers,
            request_headers=dict(request.headers),
            additional_context=chat_message_req.additional_context,
            approval_mode=approval_mode,
        )
        # CreateChatSessionID is only yielded for newly-created sessions, so for
        # follow-up messages on an existing session the aggregated response would
        # otherwise omit chat_session_id. Backfill it from the request so the
        # field is always present for non-streaming clients.
        if (
            result.chat_session_id is None
            and chat_message_req.chat_session_id is not None
        ):
            result.chat_session_id = chat_message_req.chat_session_id
        return result

    packets = handle_stream_message_objects(
        new_msg_req=chat_message_req,
        user=user,
        litellm_additional_headers=get_relevant_headers(
            request.headers, LITELLM_PASS_THROUGH_HEADERS
        ),
        custom_tool_additional_headers=get_relevant_headers(
            request.headers, CUSTOM_TOOL_PASS_THROUGH_HEADERS
        ),
        mcp_headers=chat_message_req.mcp_headers,
        request_headers=dict(request.headers),
        additional_context=chat_message_req.additional_context,
        response_future=Future[ChatResponseOutcome](),
        approval_mode=approval_mode,
        reader_future=reader_future,
    )
    return _stream_chat_response(
        packets, reader_future, chat_message_req.protocol_version
    )


@router.put("/set-message-as-latest")
def set_message_as_latest(
    message_identifier: ChatMessageIdentifier,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    user_id = user.id

    chat_message = get_chat_message(
        chat_message_id=message_identifier.message_id,
        user_id=user_id,
        db_session=db_session,
    )

    set_as_latest_chat_message(
        chat_message=chat_message,
        user_id=user_id,
        db_session=db_session,
    )


@router.put("/set-preferred-response")
def set_preferred_response_endpoint(
    request_body: SetPreferredResponseRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Set the preferred assistant response for a multi-model turn."""
    try:
        # Ownership check: get_chat_message raises ValueError if the message
        # doesn't belong to this user, preventing cross-user mutation.
        get_chat_message(
            chat_message_id=request_body.user_message_id,
            user_id=user.id,
            db_session=db_session,
        )
        set_preferred_response(
            db_session=db_session,
            user_message_id=request_body.user_message_id,
            preferred_assistant_message_id=request_body.preferred_response_id,
        )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e))


@router.post(
    "/create-chat-message-feedback",
    dependencies=get_feedback_rate_limiters(),
)
def create_chat_feedback(
    feedback: ChatFeedbackRequest,
    user: User = Depends(
        require_permission(Permission.WRITE_CHAT, allow_anonymous=True)
    ),
    db_session: Session = Depends(get_session),
) -> None:
    user_id = user.id

    create_chat_message_feedback(
        is_positive=feedback.is_positive,
        feedback_text=feedback.feedback_text,
        predefined_feedback=feedback.predefined_feedback,
        chat_message_id=feedback.chat_message_id,
        user_id=user_id,
        db_session=db_session,
    )


@router.delete(
    "/remove-chat-message-feedback",
    dependencies=get_feedback_rate_limiters(),
)
def remove_chat_feedback(
    chat_message_id: int,
    user: User = Depends(
        require_permission(Permission.WRITE_CHAT, allow_anonymous=True)
    ),
    db_session: Session = Depends(get_session),
) -> None:
    user_id = user.id

    remove_chat_message_feedback(
        chat_message_id=chat_message_id,
        user_id=user_id,
        db_session=db_session,
    )


class MaxSelectedDocumentTokens(BaseModel):
    max_tokens: int


@router.get("/max-selected-document-tokens")
def get_max_document_tokens(
    persona_id: int,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> MaxSelectedDocumentTokens:
    try:
        persona = get_persona_by_id(
            persona_id=persona_id,
            user=user,
            db_session=db_session,
            is_for_edit=False,
        )
    except ValueError:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Persona not found")

    return MaxSelectedDocumentTokens(
        max_tokens=_get_available_tokens_for_persona(
            persona=persona,
            user=user,
            db_session=db_session,
        ),
    )


"""Endpoints for chat seeding"""


class SeedChatFromSlackRequest(BaseModel):
    chat_session_id: UUID


class SeedChatFromSlackResponse(BaseModel):
    redirect_url: str


@router.post("/seed-chat-session-from-slack")
def seed_chat_from_slack(
    chat_seed_request: SeedChatFromSlackRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SeedChatFromSlackResponse:
    slack_chat_session_id = chat_seed_request.chat_session_id
    new_chat_session = duplicate_chat_session_for_user_from_slack(
        db_session=db_session,
        user=user,
        chat_session_id=slack_chat_session_id,
    )

    add_chats_to_session_from_slack_thread(
        db_session=db_session,
        slack_chat_session_id=slack_chat_session_id,
        new_chat_session_id=new_chat_session.id,
    )

    return SeedChatFromSlackResponse(
        redirect_url=f"{WEB_DOMAIN}/chat?chatId={new_chat_session.id}"
    )


@router.get("/artifacts/{artifact_id}")
def get_chat_artifact(
    artifact_id: UUID,
    version: int | None = Query(None),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> ChatArtifactFile:
    """A published file's version, by default its newest, and how the user
    may open it: the owner of its chat, a reader of that chat (a public
    share), or, for an explicit version, anyone who can download that
    version (`user_can_access_chat_file`), such as a reader of another chat
    that added it. 404 otherwise, and for a deleted chat; the web opens an
    artifact link with it."""
    found = get_chat_artifact_file(db_session, artifact_id, version)
    if found is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Artifact not found")
    chat, file = found
    access: ChatArtifactAccess
    if chat.user_id == user.id:
        access = "owner"
    elif user_can_read_chat_session(db_session, chat.id, user.id):
        access = "chat_reader"
    elif version is not None and user_can_access_chat_file(
        file.file_id, user, db_session
    ):
        access = "file_only"
    else:
        # The same 404, so callers cannot probe for artifacts of others.
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Artifact not found")
    return ChatArtifactFile(**file.model_dump(exclude={"display_path"}), access=access)


def _own_artifact_for_page(
    artifact_id: UUID, user: User, db_session: Session
) -> PublishedFileView:
    """The newest version of the user's own artifact `artifact_id`.
    FEATURE_DISABLED while hosted pages are off."""
    require_hosted_pages()
    return get_own_page_file(db_session, artifact_id, user.id)


def _page_for_reader(
    artifact_id: UUID, user: User, db_session: Session
) -> HostedPageForReader:
    """Every route that a reader of a page calls checks the share here on
    each call, so a removed share ends the access at once. A user with no
    share gets the 404 of no page, so a link cannot probe."""
    role = get_hosted_page_role(db_session, artifact_id, user)
    found = (
        None if role is None else get_chat_artifact_file(db_session, artifact_id, None)
    )
    owner_id = None if found is None else found[0].user_id
    if role is None or found is None or owner_id is None:
        # The role is also None while hosted pages are off.
        require_hosted_pages()
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Artifact not found")
    return HostedPageForReader(file=found[1], owner_id=owner_id, role=role)


def _own_hosted_page(artifact_id: UUID, user: User, db_session: Session) -> None:
    """Checks that the user owns the hosted page `artifact_id`, for the routes
    that manage its shares and its data requests. INSUFFICIENT_PERMISSIONS
    for a user that the page is shared with."""
    role = _page_for_reader(artifact_id, user, db_session).role
    if role is not HostedPageRole.OWNER:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Only the owner of an artifact manages its shares and its data requests.",
        )


def _require_page_owner_for_versions(
    artifact_id: UUID, user: User, db_session: Session
) -> HostedPageForReader:
    """Checks that the user owns the hosted page `artifact_id`, for the routes
    of its version history. A share opens the page as it is now: an earlier
    version can hold what the owner removed before the share.
    INSUFFICIENT_PERMISSIONS for a user that the page is shared with."""
    page = _page_for_reader(artifact_id, user, db_session)
    if page.role is not HostedPageRole.OWNER:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Only the owner of an artifact has its version history.",
        )
    return page


def _require_page_commenter(artifact_id: UUID, user: User, db_session: Session) -> None:
    """Checks that the user may write and resolve the comments on the hosted
    page `artifact_id`: a commenter, an editor or the owner.
    INSUFFICIENT_PERMISSIONS for a viewer."""
    role = _page_for_reader(artifact_id, user, db_session).role
    if role < HostedPageRole.COMMENTER:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "A viewer of an artifact cannot write or resolve its comments.",
        )


@router.put("/artifacts/{artifact_id}/page")
def host_chat_artifact_as_page(
    artifact_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """A second call changes nothing. INVALID_INPUT for a file that is not
    HTML or is too large."""
    require_hosted_pages()
    host_own_chat_artifact__no_commit(db_session, artifact_id, user.id, chat_id=None)
    db_session.commit()


@router.delete("/artifacts/{artifact_id}/page")
def stop_hosting_chat_artifact(
    artifact_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    _own_artifact_for_page(artifact_id, user, db_session)
    stop_hosting_chat_artifact__no_commit(db_session, artifact_id)
    db_session.commit()


@router.get("/artifacts/{artifact_id}/page")
def get_hosted_page_state(
    artifact_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> HostedPageState:
    _own_artifact_for_page(artifact_id, user, db_session)
    return HostedPageState(hosted=is_hosted_page(db_session, artifact_id))


@router.get("/pages")
def list_editable_hosted_pages(
    page_num: int = Query(default=0, ge=0),
    page_size: int = Query(default=25, ge=1, le=100),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PaginatedReturn[EditableHostedPage]:
    """The hosted pages that the user can edit, their own and those that
    another user shares with them as editor, latest change first: the pages
    that an automation of the user can refresh."""
    require_hosted_pages()
    pages, total = list_pages_editable_by_user(
        db_session, user.id, offset=page_num * page_size, limit=page_size
    )
    return PaginatedReturn(items=pages, total_items=total)


@router.get("/admin/pages")
def list_hosted_pages_as_admin(
    page_num: int = Query(default=0, ge=0),
    page_size: int = Query(default=25, ge=1, le=100),
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PaginatedReturn[AdminHostedPage]:
    """The hosted pages of every user with their shares, latest change first.
    It also answers while hosted pages are off, so that an admin can still
    delete a page."""
    pages, total = list_hosted_pages(
        db_session, offset=page_num * page_size, limit=page_size
    )
    return PaginatedReturn(items=pages, total_items=total)


@router.delete("/admin/pages/{artifact_id}")
def delete_hosted_page_as_admin(
    artifact_id: UUID,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> None:
    """Deletes a hosted page of the admin's list: its file with every
    version. NOT_FOUND for any other file."""
    # A short session: the delete of the files holds no connection of it.
    with get_session_with_current_tenant() as db_session:
        page = get_listed_hosted_page(db_session, artifact_id)
    # The lock makes a stop of the hosting that comes first keep the file.
    if page is None or not delete_chat_artifact(
        artifact_id,
        only_if=partial(
            lock_hosted_page_for_delete__no_commit, artifact_id=artifact_id
        ),
    ):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Artifact not found")
    delete_chat_artifacts_from_index([artifact_id])
    # The page is gone, so the event names it and its owner.
    emit_audit_event(
        AuditAction.HOSTED_PAGE_DELETE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="hosted_page",
        resource_id=str(artifact_id),
        extra={"name": page.name, "owner_email": page.owner_email},
    )


@router.put("/admin/pages/{artifact_id}/owner")
def hand_over_hosted_page_as_admin(
    artifact_id: UUID,
    hand_over: HostedPageHandOver,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Hands a hosted page of the admin's list to another user. Its data
    requests stay off until the new owner turns them on. It also answers
    while hosted pages are off, as the delete does."""
    page = get_listed_hosted_page(db_session, artifact_id)
    if page is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Artifact not found")
    new_owner = fetch_user_by_id(db_session, hand_over.user_id)
    if new_owner is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "User not found")
    if not new_owner.is_active or not has_global_permission(
        new_owner, Permission.BASIC_ACCESS
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Only an active user who can use Onyx can own an artifact.",
        )
    old_owner_id = hand_over_hosted_page__no_commit(
        db_session, artifact_id, new_owner, page.title or page.name
    )
    db_session.commit()
    # The document in the search index names the old owner.
    delete_chat_artifacts_from_index([artifact_id])
    send_chat_artifact_index_tasks([artifact_id])
    emit_audit_event(
        AuditAction.HOSTED_PAGE_HAND_OVER,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="hosted_page",
        resource_id=str(artifact_id),
        extra={
            "name": page.name,
            # Read under the lock: the list can be of before another hand-over.
            "owner_email": fetch_user_email(db_session, old_owner_id),
            "new_owner_email": new_owner.email,
        },
    )


def _audit_share_removal(
    admin: User, page: AdminHostedPage, shared_with: dict[str, str]
) -> None:
    emit_audit_event(
        AuditAction.HOSTED_PAGE_SHARE_REMOVE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(admin),
        resource_type="hosted_page",
        resource_id=str(page.artifact_id),
        extra={"name": page.name, "owner_email": page.owner_email, **shared_with},
    )


@router.delete("/admin/pages/{artifact_id}/shares/users/{user_id}")
def remove_hosted_page_user_share_as_admin(
    artifact_id: UUID,
    user_id: UUID,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Removes a user's share of a hosted page of the admin's list. NOT_FOUND
    for a share that the list does not have."""
    page = get_listed_hosted_page(db_session, artifact_id)
    shares = page.shares.users if page else []
    share = next((share for share in shares if share.user_id == user_id), None)
    if (
        page is None
        or share is None
        or not remove_page_user_share__no_commit(db_session, artifact_id, user_id)
    ):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Share not found")
    db_session.commit()
    _audit_share_removal(user, page, {"user_email": share.email})


@router.delete("/admin/pages/{artifact_id}/shares/groups/{group_id}")
def remove_hosted_page_group_share_as_admin(
    artifact_id: UUID,
    group_id: int,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Removes a group's share of a hosted page of the admin's list.
    NOT_FOUND for a share that the list does not have."""
    page = get_listed_hosted_page(db_session, artifact_id)
    shares = page.shares.groups if page else []
    share = next((share for share in shares if share.group_id == group_id), None)
    if (
        page is None
        or share is None
        or not remove_page_group_share__no_commit(db_session, artifact_id, group_id)
    ):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Share not found")
    db_session.commit()
    _audit_share_removal(user, page, {"group_name": share.name})


@router.get("/shared-pages")
def list_shared_hosted_pages(
    page_num: int = Query(default=0, ge=0),
    page_size: int = Query(default=25, ge=1, le=100),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PaginatedReturn[SharedHostedPage]:
    """The hosted pages of other users that are shared with the user, each
    with the user's highest role, latest change first."""
    require_hosted_pages()
    pages, total = list_pages_shared_with_user(
        db_session, user.id, offset=page_num * page_size, limit=page_size
    )
    return PaginatedReturn(items=pages, total_items=total)


@router.get("/pinned-pages")
def list_pinned_pages(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[PinnedHostedPage]:
    """The hosted pages that the user pinned to their sidebar and can open
    now, earliest pin first."""
    require_hosted_pages()
    return list_pinned_hosted_pages(db_session, user.id)


@router.put("/pages/{artifact_id}/pin")
def pin_hosted_page(
    artifact_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Pins a hosted page that the user can open to their sidebar. A second
    call changes nothing."""
    _page_for_reader(artifact_id, user, db_session)
    pin_hosted_page__no_commit(db_session, artifact_id, user.id)
    db_session.commit()


@router.delete("/pages/{artifact_id}/pin")
def unpin_hosted_page(
    artifact_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """A second call changes nothing. A user who lost access to the page can
    still remove their own pin."""
    require_hosted_pages()
    unpin_hosted_page__no_commit(db_session, artifact_id, user.id)
    db_session.commit()


@router.post("/pages/{artifact_id}/duplicate")
def duplicate_hosted_page(
    artifact_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> HostedPageCopy:
    """Makes the user's own hosted copy of the newest version of a page that
    the user can open. The copy starts with no shares, comments, pins or
    saved data, and its data requests wait for the user unless the user
    approved them as the page's owner."""
    # A short session: the file reads and the copy hold no database connection.
    with get_session_with_current_tenant() as db_session:
        file = _page_for_reader(artifact_id, user, db_session).file
    check_page_size(file)
    file_store = get_default_file_store()
    content = file_store.read_file(file.file_id, mode="b").read()
    thumbnail: bytes | None = None
    if file.thumbnail_file_id is not None:
        try:
            thumbnail = file_store.read_file(file.thumbnail_file_id, mode="b").read()
        except Exception:
            logger.warning(
                "Could not read the thumbnail of hosted page %s for its copy",
                artifact_id,
                exc_info=True,
            )
    copy_id = duplicate_page_for_user(file, content, thumbnail, user.id)
    send_chat_artifact_index_tasks([copy_id])
    return HostedPageCopy(artifact_id=copy_id)


@router.put("/pages/{artifact_id}/details")
def edit_hosted_page_details(
    artifact_id: UUID,
    details: HostedPageDetails,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """The owner gives the page's newest version a title. The page's
    "Updated" time is the time of that version, so it stays."""
    role = _page_for_reader(artifact_id, user, db_session).role
    if role is not HostedPageRole.OWNER:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Only the owner of an artifact changes its details.",
        )
    try:
        set_chat_artifact_title(db_session, artifact_id, details.title)
    except ArtifactNotFound as e:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Artifact not found") from e
    db_session.commit()
    send_chat_artifact_index_tasks([artifact_id])


@router.get("/pages/{artifact_id}/shares")
def list_hosted_page_shares(
    artifact_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> HostedPageShares:
    """The users and the groups that the user's own hosted page is shared
    with. It never lists a group's members."""
    _own_hosted_page(artifact_id, user, db_session)
    return get_page_shares(db_session, [artifact_id])[artifact_id]


@router.put("/pages/{artifact_id}/shares/users/{user_id}")
def share_hosted_page_with_user(
    artifact_id: UUID,
    user_id: UUID,
    share: HostedPageShareRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Shares the user's own hosted page with another user, or changes the
    role of that user's share."""
    _own_hosted_page(artifact_id, user, db_session)
    if user_id == user.id:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "The owner of an artifact needs no share."
        )
    set_page_user_share__no_commit(db_session, artifact_id, user_id, share.role)
    db_session.commit()


@router.delete("/pages/{artifact_id}/shares/users/{user_id}")
def remove_hosted_page_user_share(
    artifact_id: UUID,
    user_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """A second call changes nothing."""
    _own_hosted_page(artifact_id, user, db_session)
    remove_page_user_share__no_commit(db_session, artifact_id, user_id)
    db_session.commit()


@router.put("/pages/{artifact_id}/shares/groups/{group_id}")
def share_hosted_page_with_group(
    artifact_id: UUID,
    group_id: int,
    share: HostedPageShareRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Shares the user's own hosted page with a user group that the user can
    pick, or changes the role of that group's share. FEATURE_NOT_AVAILABLE
    below the Enterprise plan."""
    _own_hosted_page(artifact_id, user, db_session)
    fetch_versioned_implementation(
        "onyx.db.hosted_page", "set_page_group_share__no_commit"
    )(db_session, artifact_id, group_id, share.role, user)
    db_session.commit()


@router.delete("/pages/{artifact_id}/shares/groups/{group_id}")
def remove_hosted_page_group_share(
    artifact_id: UUID,
    group_id: int,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """A second call changes nothing."""
    _own_hosted_page(artifact_id, user, db_session)
    remove_page_group_share__no_commit(db_session, artifact_id, group_id)
    db_session.commit()


@router.get("/pages/{artifact_id}/comments")
def list_hosted_page_comments(
    artifact_id: UUID,
    page_num: int = Query(default=0, ge=0),
    page_size: int = Query(default=25, ge=1, le=100),
    include_resolved: bool = False,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> HostedPageCommentList:
    """The open comments on a hosted page, newest first, for every user who
    can open the page, and the resolved ones too with `include_resolved`. A
    read of them is no open of the page."""
    role = _page_for_reader(artifact_id, user, db_session).role
    return list_page_comments(
        db_session,
        artifact_id,
        user.id,
        role,
        include_resolved=include_resolved,
        offset=page_num * page_size,
        limit=page_size,
    )


@router.post("/pages/{artifact_id}/comments")
def add_hosted_page_comment(
    artifact_id: UUID,
    comment: HostedPageCommentRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> HostedPageCommentView:
    """Adds the user's comment to a hosted page, as a commenter, an editor or
    the owner of the page."""
    _require_page_commenter(artifact_id, user, db_session)
    added = add_page_comment__no_commit(db_session, artifact_id, user, comment.content)
    db_session.commit()
    return added


@router.put("/pages/{artifact_id}/comments/{comment_id}/resolved")
def resolve_hosted_page_comment(
    artifact_id: UUID,
    comment_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """A second call changes nothing: the comment keeps who resolved it first
    and when."""
    _require_page_commenter(artifact_id, user, db_session)
    if not resolve_page_comment__no_commit(
        db_session, artifact_id, comment_id, user.id
    ):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Comment not found")
    db_session.commit()


@router.delete("/pages/{artifact_id}/comments/{comment_id}/resolved")
def reopen_hosted_page_comment(
    artifact_id: UUID,
    comment_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """A second call changes nothing."""
    _require_page_commenter(artifact_id, user, db_session)
    if not reopen_page_comment__no_commit(db_session, artifact_id, comment_id):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Comment not found")
    db_session.commit()


@router.delete("/pages/{artifact_id}/comments/{comment_id}")
def delete_hosted_page_comment(
    artifact_id: UUID,
    comment_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Deletes a comment on a hosted page, for its author and for the owner
    of the page. INSUFFICIENT_PERMISSIONS for any other user who can open the
    page."""
    role = _page_for_reader(artifact_id, user, db_session).role
    if not delete_page_comment__no_commit(
        db_session, artifact_id, comment_id, user.id, role
    ):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Comment not found")
    db_session.commit()


@router.post("/pages/{artifact_id}/open")
def record_hosted_page_open(
    artifact_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Records that the user opened a hosted page, their own or one that is
    shared with them, which keeps the page from the delete of unused pages.
    The web app calls it when it runs the page."""
    _page_for_reader(artifact_id, user, db_session)
    # The record waits for a delete of the page that runs now, so the check
    # comes after it.
    record_page_open__no_commit(db_session, artifact_id)
    if not is_hosted_page(db_session, artifact_id):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Artifact not found")
    db_session.commit()


@router.get("/page-search")
def search_hosted_pages_of_user(
    query: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> HostedPageSearchResponse:
    """The hosted pages that the user owns or has a share of, whose title or
    file name has `query`, latest change first. With no query, the most recent ones."""
    require_hosted_pages()
    pages, has_more = search_hosted_pages(
        db_session,
        user.id,
        query=query,
        offset=(page - 1) * page_size,
        limit=page_size,
    )
    return HostedPageSearchResponse(pages=pages, has_more=has_more)


@router.get("/pages/{artifact_id}")
def get_hosted_page(
    artifact_id: UUID,
    response: Response,
    version: Annotated[int | None, Query(ge=1)] = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> HostedPageView:
    """The newest version of a hosted page, for its owner and for a user
    that it is shared with, or the earlier `version` that the page keeps,
    for its owner only. No cache keeps it, so a page that stops being hosted
    or shared stops being served."""
    # A short session: the file read holds no database connection.
    with get_session_with_current_tenant() as db_session:
        if version is None:
            page = _page_for_reader(artifact_id, user, db_session)
            file = page.file
        else:
            page = _require_page_owner_for_versions(artifact_id, user, db_session)
            found = get_chat_artifact_file(db_session, artifact_id, version)
            if found is None:
                raise OnyxError(OnyxErrorCode.NOT_FOUND, "Version not found")
            file = found[1]
        if file.version is None:
            raise RuntimeError("Bug: a hosted page has no version number")
        owner_email = fetch_user_email(db_session, page.owner_id)
        updated_at = get_chat_artifact_version_time(
            db_session, artifact_id, file.version
        )
        # A reader who is not the owner reads through a share.
        has_shares = page.role is not HostedPageRole.OWNER or page_has_shares(
            db_session, artifact_id
        )
        requests_wait_for_owner = (
            page.role is HostedPageRole.OWNER
            and page_requests_wait_for_owner(
                db_session, artifact_id, file.version, page.owner_id
            )
        )
        published_by_email = get_page_publisher_email(
            db_session, artifact_id, file.version
        )
        pinned = is_hosted_page_pinned(db_session, artifact_id, user.id)
    if owner_email is None:
        raise RuntimeError("Bug: a hosted page has no owner")
    # A newer version can be larger than the one that was hosted.
    check_page_size(file)
    html = get_default_file_store().read_file(file.file_id, mode="b").read()
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"
    return HostedPageView(
        artifact_id=artifact_id,
        chat_id=file.chat_id if page.role is HostedPageRole.OWNER else None,
        name=file.name,
        title=file.title,
        version=file.version,
        updated_at=updated_at,
        published_by_email=published_by_email,
        html=html.decode("utf-8", errors="replace"),
        owner_email=owner_email,
        role=page.role,
        has_shares=has_shares,
        pinned=pinned,
        requests_wait_for_owner=requests_wait_for_owner,
    )


@router.get("/pages/{artifact_id}/versions")
def list_hosted_page_versions(
    artifact_id: UUID,
    page_num: int = Query(default=0, ge=0),
    page_size: int = Query(default=25, ge=1, le=100),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PaginatedReturn[HostedPageVersion]:
    """The versions that a hosted page keeps, newest first, for its owner."""
    page = _require_page_owner_for_versions(artifact_id, user, db_session)
    versions, total = list_page_versions(
        db_session,
        artifact_id,
        page.file.version,
        offset=page_num * page_size,
        limit=page_size,
    )
    return PaginatedReturn(items=versions, total_items=total)


@router.post("/pages/{artifact_id}/versions/{version}/restore")
def restore_hosted_page_version(
    artifact_id: UUID,
    version: int,
    body: HostedPageRestore,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> None:
    """The owner of a hosted page publishes the content of an earlier
    version as the page's next version. CONFLICT when the page's current
    version is not the one that the caller saw."""
    # A short session: the save of the version opens its own.
    with get_session_with_current_tenant() as db_session:
        _require_page_owner_for_versions(artifact_id, user, db_session)
    restored = restore_page_version(
        artifact_id, user.id, version, expected_version=body.expected_current_version
    )
    try:
        note_page_version_published(
            artifact_id, user.id, body.expected_current_version, restored
        )
    except Exception:
        # The version is live: a lost notice must not read as a failed restore.
        logger.exception(
            "Could not tell the owner of page %s of its version", artifact_id
        )
    send_chat_artifact_index_tasks([artifact_id])


# The body of a saved data write: the value's JSON and the revision beside it.
_PAGE_DATA_WRITE_MAX_BYTES = HOSTED_PAGE_DATA_VALUE_MAX_BYTES + 1024


def _page_for_writer(artifact_id: UUID, user: User, db_session: Session) -> None:
    """As `_page_for_reader`, and INSUFFICIENT_PERMISSIONS for a user who can
    open the page through a share but cannot edit it."""
    _page_for_reader(artifact_id, user, db_session)
    if not user_can_edit_hosted_page(db_session, artifact_id, user):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "You can open this artifact, but you cannot change its saved data.",
        )


@router.get("/pages/{artifact_id}/data")
def list_hosted_page_data(
    artifact_id: UUID,
    response: Response,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[HostedPageDataEntry]:
    """Every saved value of the hosted page by name, with its revision and
    size. It leaves out the values, which together can pass what one
    response holds."""
    _page_for_reader(artifact_id, user, db_session)
    response.headers.update(NO_STORE_HEADERS)
    return get_page_data_entries(db_session, artifact_id)


@router.get("/pages/{artifact_id}/data/{name}")
def get_hosted_page_data(
    artifact_id: UUID,
    name: str,
    response: Response,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> HostedPageDataValue | None:
    """A saved value of the hosted page. It returns null when the page has
    no value of this name."""
    _page_for_reader(artifact_id, user, db_session)
    response.headers.update(NO_STORE_HEADERS)
    return get_page_data_value(db_session, artifact_id, name)


def write_hosted_page_data(
    artifact_id: UUID,
    name: str,
    write: HostedPageDataWrite,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> HostedPageDataEntry:
    """Saves a value of the hosted page and returns its new revision. The
    write names the revision that its writer read, null for a new name:
    CONFLICT when the value has another one now."""
    _page_for_writer(artifact_id, user, db_session)
    entry = write_page_data__no_commit(
        db_session,
        artifact_id,
        name,
        write.value,
        revision=write.revision,
        user_id=user.id,
    )
    db_session.commit()
    return entry


# The route class refuses a larger body before FastAPI reads and parses it.
router.add_api_route(
    "/pages/{artifact_id}/data/{name}",
    write_hosted_page_data,
    methods=["PUT"],
    route_class_override=bounded_body_route(_PAGE_DATA_WRITE_MAX_BYTES),
)


@router.delete("/pages/{artifact_id}/data/{name}")
def delete_hosted_page_data(
    artifact_id: UUID,
    name: str,
    revision: int = Query(),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Deletes a saved value of the hosted page. `revision` is the revision
    that the caller read: CONFLICT when the value has another one now. A
    name with no value stays so."""
    _page_for_writer(artifact_id, user, db_session)
    delete_page_data__no_commit(db_session, artifact_id, name, revision=revision)
    db_session.commit()


@router.get("/pages/{artifact_id}/requests")
def review_hosted_page_requests(
    artifact_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PageRequestsReview:
    """For the owner of a hosted page: who the page is shared with, and each
    data request of the newest version with the cause that stops it now."""
    _own_hosted_page(artifact_id, user, db_session)
    return review_page_requests(db_session, artifact_id, user)


@router.post("/pages/{artifact_id}/requests/turn-on")
def turn_on_hosted_page_requests(
    artifact_id: UUID,
    body: PageRequestsTurnOn,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PageRequestsReview:
    """The owner of a hosted page approves the data requests of the version
    that the owner reviewed, when they wait for this owner and each can run
    on this owner's login. The answer is the review after the call."""
    _own_hosted_page(artifact_id, user, db_session)
    turn_on_page_requests__no_commit(
        db_session, artifact_id, user, version=body.version
    )
    db_session.commit()
    return review_page_requests(db_session, artifact_id, user)


@router.post("/pages/{artifact_id}/requests/{name}/run")
def run_hosted_page_request(
    artifact_id: UUID,
    name: str,
    body: PageRequestRun,
    response: Response,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> PageRequestResult:
    """Runs a data request of a hosted page that the user can open, by its
    name, on the login of the page's owner. A user that the page is shared
    with gets the data that the owner's login reads. The error of a request
    that gives no result has a `reason`: `unknown_request`, `stale_version`
    (the page reloads), `stopped` (with a `cause`), `failed`, `too_large` or
    `in_progress` (another run makes the call now, and the caller asks
    again)."""
    # A short session: the call to the integration holds no database connection.
    with get_session_with_current_tenant() as db_session:
        file = _page_for_reader(artifact_id, user, db_session).file
    if file.version is None:
        raise RuntimeError("Bug: a chat artifact has no version number")
    data = run_page_request(
        artifact_id, name, version=body.version, newest_version=file.version
    )
    response.headers.update(NO_STORE_HEADERS)
    return PageRequestResult(
        name=name,
        version=file.version,
        result=data.result,
        fetched_at=data.fetched_at,
    )


def _readable_chat_file_record(
    file_id: str, user: User, db_session: Session
) -> FileRecord:
    """The record of the chat file `file_id`, a stored file's id or a user
    file's id, when `user` can read it. Raises OnyxError NOT_FOUND
    otherwise, also for a file of another user, so callers cannot probe for
    files across ownership boundaries."""
    # For user files, we need to get the file id from the user file id
    file_id_from_user_file = get_file_id_by_user_file_id(file_id, db_session)
    if file_id_from_user_file:
        file_id = file_id_from_user_file
    if not user_can_access_chat_file(file_id, user, db_session):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    try:
        file_record = get_default_file_store().read_file_record(file_id, db_session)
    except FileRecordNotFoundError:
        file_record = None
    if not file_record:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    return file_record


def _chat_file_preview_disposition(file_name: str) -> tuple[str, dict[str, str]]:
    """The media type and security headers of the PDF preview of the chat
    file named `file_name`: inline, named after the file with a .pdf
    extension."""
    return resolve_inline_disposition(
        PDF_MIME_TYPE, filename=f"{posixpath.splitext(file_name)[0]}.pdf"
    )


@router.get("/file/{file_id:path}", tags=PUBLIC_API_TAGS)
def fetch_chat_file(
    file_id: str,
    request: Request,
    parsed: bool = Query(False),
    preview: Annotated[Literal["pdf"] | None, Query()] = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> Response:
    """Download a chat file that you can read. `parsed=true` returns a
    spreadsheet as JSON sheets. `preview=pdf` returns the stored PDF preview
    of a PowerPoint or Word file of a chat upload or a published file, and
    never converts: 422 `PREVIEW_UNAVAILABLE` when the file can have no PDF
    preview (not such a file, or no upload or published file owns it, or its
    upload is being deleted), and 409 `PREVIEW_NOT_READY` when
    no PDF is stored yet: ask for it with `POST /chat/file/{file_id}/preview`.
    A file that you cannot read is 404."""
    # A short session: the file store read and the response stream hold no
    # database connection.
    with get_session_with_current_tenant() as db_session:
        file_record = _readable_chat_file_record(file_id, user, db_session)
    return _chat_file_response(file_record, request, user, parsed, preview)


@router.get("/sessions/{chat_session_id}/files/{file_id}", tags=PUBLIC_API_TAGS)
def fetch_chat_session_file(
    chat_session_id: UUID,
    file_id: str,
    request: Request,
    # A read:chat token can download its owner's chat files. Scoped tokens
    # cannot carry read:mcp_chat_files; that grant is for full-access tokens
    # and API keys.
    user: User = Depends(require_permission(Permission.READ_CHAT)),
) -> Response:
    """Download a file of a chat: an attachment of its messages, a file of its
    project, a file of its agent while the chat's owner can use the agent, or
    a file that a tool of the chat returned. `file_id` is a user file's ID or
    a stored file's ID. You need to be able to read the chat, or to hold
    `read:mcp_chat_files`. Otherwise, and for a file that is not the chat's,
    the answer is 404."""
    with get_session_with_current_tenant() as db_session:
        file_record = _chat_session_file_record(
            chat_session_id, file_id, user, request, db_session
        )
    return _chat_file_response(
        file_record, request, user, chat_session_id=chat_session_id
    )


def _chat_session_file_record(
    chat_session_id: UUID,
    file_id: str,
    user: User,
    request: Request,
    db_session: Session,
) -> FileRecord:
    """The record of `file_id` when it is a file of the chat that `user` can
    read: every file of the chat for its owner and for a holder of
    `read:mcp_chat_files`, and only the attachments for a reader of a
    publicly shared chat, as `fetch_chat_file` allows. Raises OnyxError
    NOT_FOUND otherwise, so callers cannot probe for chats or files."""
    not_found = OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    try:
        chat_session = get_chat_session_by_id(
            chat_session_id, user_id=None, db_session=db_session
        )
    except ValueError as e:
        raise not_found from e
    reads_every_chat = has_explicit_permission(
        user, Permission.READ_MCP_CHAT_FILES
    ) and token_allows(request, Permission.READ_MCP_CHAT_FILES)
    if reads_every_chat or chat_session.user_id == user.id:
        attachments_only = False
    elif user_can_read_chat_session(db_session, chat_session.id, user.id):
        attachments_only = True
    else:
        raise not_found
    stored_file_id = get_file_id_by_user_file_id(file_id, db_session) or file_id
    # A tool output file of the chat is in no message until its turn ends.
    if stored_file_id not in chat_session_stored_file_ids(
        chat_session, db_session, attachments_only=attachments_only
    ) and not is_chat_output_file_of_session(
        db_session, stored_file_id, chat_session.id
    ):
        raise not_found
    try:
        file_record = get_default_file_store().read_file_record(
            stored_file_id, db_session
        )
    except FileRecordNotFoundError as e:
        raise not_found from e
    return file_record


def _chat_file_response(
    file_record: FileRecord,
    request: Request,
    user: User,
    parsed: bool = False,
    preview: Literal["pdf"] | None = None,
    chat_session_id: UUID | None = None,
) -> Response:
    """Serve a chat file that `user` may read, and record the download.
    `chat_session_id`: the chat the file was asked for by, if any."""
    file_id = file_record.file_id
    file_store = get_default_file_store()
    file_name = file_record.display_name or file_id

    # `parsed` only changes behavior for spreadsheet files (xlsx is a binary zip
    # the frontend cannot render); everything else is served raw as usual.
    parse_spreadsheet = parsed and is_spreadsheet_mime_type(file_record.file_type)

    if preview is None:
        media_type, security_headers = resolve_inline_disposition(
            file_record.file_type,
            filename=ensure_filename_extension(file_name, file_record.file_type),
            attachment_types=ATTACHMENT_SAFE_MIME_TYPES,
            # A parsed spreadsheet is served as a JSON preview, not as the stored bytes.
            fallback_disposition=None if parse_spreadsheet else "attachment",
        )
        etag_variant = "-parsed" if parse_spreadsheet else ""
    else:
        media_type, security_headers = _chat_file_preview_disposition(file_name)
        etag_variant = "-preview-pdf"

    # Files served here are immutable (content-addressed by file_id), so allow long-lived caching.
    # Use `private` because this is behind auth / tenant scoping.
    etag: str = f'"{file_id}{etag_variant}-{RESPONSE_POLICY_VERSION}"'
    cache_headers: dict[str, str] = {
        "Cache-Control": "private, max-age=31536000, immutable",
        "ETag": etag,
        "Vary": "Cookie",
        **security_headers,
    }

    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=cache_headers)

    def audit_download() -> None:
        # One event per user, file and form in the dedup window: the browser
        # fetches the same image each time a chat renders. Written once the
        # content is known to be served, so a refused preview claims no window.
        emit_audit_event(
            AuditAction.FILE_DOWNLOAD,
            AuditOutcome.SUCCESS,
            actor=actor_from_user(user),
            resource_type="file",
            resource_id=file_id,
            dedup_key=f"file_download:{user.id}:{file_id}{etag_variant}",
            extra={
                "file_name": file_name,
                "file_type": file_record.file_type,
                "form": preview or ("parsed" if parse_spreadsheet else "original"),
                **(
                    {}
                    if chat_session_id is None
                    else {"chat_session_id": str(chat_session_id)}
                ),
            },
        )

    if preview is not None:
        stored = read_stored_chat_file_preview(file_record)
        if stored is None:
            raise OnyxError(
                OnyxErrorCode.PREVIEW_NOT_READY, "The PDF preview is not made yet"
            )
        audit_download()
        # The link is written once, so the ETag names one PDF.
        return StreamingResponse(
            stored,
            media_type=media_type,
            headers=cache_headers,
        )

    if parse_spreadsheet:
        # Use a tempfile since openpyxl needs a seekable file and the workbook
        # may be large.
        with file_store.read_file(file_id, mode="b", use_tempfile=True) as xlsx_io:
            preview_sheets = parse_spreadsheet_for_preview(
                xlsx_io, file_record.display_name or ""
            )
        audit_download()
        return JSONResponse(content=preview_sheets.model_dump(), headers=cache_headers)

    file_io = file_store.read_file(file_id, mode="b")
    audit_download()
    return StreamingResponse(file_io, media_type=media_type, headers=cache_headers)


@router.post("/file/{file_id:path}/preview", tags=PUBLIC_API_TAGS)
def make_chat_file_preview(
    file_id: str,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> StreamingResponse:
    """The PDF preview of a PowerPoint or Word file of a chat upload or a
    published file that you can read: the stored PDF, else the PDF that the
    sandbox of the file's owner converts, which can take some seconds, and
    which later `GET /chat/file/{file_id}?preview=pdf` requests return.
    Errors: 404 for a file that you cannot read. 422 `PREVIEW_UNAVAILABLE`
    when the file has no PDF preview now (not such a file, no upload or
    published file owns it or its upload is being deleted, larger than the
    conversion limit, a file that the converter rejects or cannot
    convert within its time limit, or no sandbox in the deployment):
    download the file instead. 503 when the sandbox cannot start or be
    reached now: try again."""
    # A short session: the conversion holds no database connection.
    with get_session_with_current_tenant() as db_session:
        file_record = _readable_chat_file_record(file_id, user, db_session)
    media_type, security_headers = _chat_file_preview_disposition(
        file_record.display_name or file_record.file_id
    )
    return StreamingResponse(
        convert_chat_file_preview_pdf(file_record),
        media_type=media_type,
        headers={
            "Cache-Control": "private, no-store",
            "Vary": "Cookie",
            **security_headers,
        },
    )


@router.get("/search", tags=PUBLIC_API_TAGS)
def search_chats(
    query: str | None = Query(None),
    page: int = Query(1),
    page_size: int = Query(10),
    user: User = Depends(require_permission(Permission.READ_CHAT)),
    db_session: Session = Depends(get_session),
) -> ChatSearchResponse:
    """
    Search for chat sessions based on the provided query.
    If no query is provided, returns recent chat sessions.
    """
    require_api_key_chat_history(db_session, user)

    # Use the enhanced database function for chat search
    chat_sessions, has_more = search_chat_sessions(
        user_id=user.id,
        db_session=db_session,
        query=query,
        page=page,
        page_size=page_size,
        include_deleted=False,
    )

    # Group chat sessions by time period
    today = datetime.datetime.now(datetime.UTC).date()
    yesterday = today - timedelta(days=1)
    this_week = today - timedelta(days=7)
    this_month = today - timedelta(days=30)

    today_chats: list[ChatSessionSummary] = []
    yesterday_chats: list[ChatSessionSummary] = []
    this_week_chats: list[ChatSessionSummary] = []
    this_month_chats: list[ChatSessionSummary] = []
    older_chats: list[ChatSessionSummary] = []

    for session in chat_sessions:
        session_date = session.time_created.astimezone(datetime.UTC).date()

        chat_summary = ChatSessionSummary(
            id=session.id,
            name=session.description,
            persona_id=session.persona_id,
            time_created=session.time_created,
            shared_status=session.shared_status,
            current_alternate_model=session.current_alternate_model,
            current_temperature_override=session.temperature_override,
            current_reasoning_effort_override=session.reasoning_effort_override,
        )

        if session_date == today:
            today_chats.append(chat_summary)
        elif session_date == yesterday:
            yesterday_chats.append(chat_summary)
        elif session_date > this_week:
            this_week_chats.append(chat_summary)
        elif session_date > this_month:
            this_month_chats.append(chat_summary)
        else:
            older_chats.append(chat_summary)

    # Create groups
    groups = []
    if today_chats:
        groups.append(ChatSessionGroup(title="Today", chats=today_chats))
    if yesterday_chats:
        groups.append(ChatSessionGroup(title="Yesterday", chats=yesterday_chats))
    if this_week_chats:
        groups.append(ChatSessionGroup(title="This Week", chats=this_week_chats))
    if this_month_chats:
        groups.append(ChatSessionGroup(title="This Month", chats=this_month_chats))
    if older_chats:
        groups.append(ChatSessionGroup(title="Older", chats=older_chats))

    return ChatSearchResponse(
        groups=groups,
        has_more=has_more,
        next_page=page + 1 if has_more else None,
    )


# ~32 KiB decompressed per chunk → ~1 MiB peak per read; a full-buffer replay
# would otherwise materialize up to the whole decompressed buffer at once.
_RESUME_MAX_CHUNKS_PER_READ = 32
# How long a reader waits for the final flush of a writer that released its
# chat; past it, the writer counts as dead.
_WRITER_FINAL_FLUSH_GRACE_S = 10.0
# How long a reader of a shared chat keeps a stream after the owner makes the
# chat private.
_READER_ACCESS_RECHECK_S = 2.0


@router.get("/chat-session/{session_id}/shared-status")
def get_shared_chat_status(
    session_id: UUID,
    user: User = Depends(
        require_permission(Permission.READ_CHAT, allow_anonymous=True)
    ),
) -> SharedChatStatus:
    """The status of a public shared chat, for any reader: 404 for a chat
    that is not shared. It starts no work, unlike the owner's status."""
    with get_session_with_current_tenant() as db_session:
        try:
            chat_session = get_chat_session_by_id(
                chat_session_id=session_id,
                user_id=user.id,
                db_session=db_session,
                is_shared=True,
            )
        except ValueError as error:
            raise OnyxError(OnyxErrorCode.SESSION_NOT_FOUND) from error
        time_updated = chat_session.time_updated
        latest_message_id = get_latest_chat_message_id(session_id, db_session)
    cache = get_cache_backend(operation_timeout_s=ADMISSION_CACHE_TIMEOUT_S)
    return SharedChatStatus(
        is_processing=get_processing_stream(session_id, cache) is not None
        or is_chat_session_processing(session_id, cache),
        time_updated=time_updated,
        latest_message_id=latest_message_id,
    )


@router.get("/chat-session/{session_id}/status", tags=PUBLIC_API_TAGS)
def get_chat_session_processing_status(
    session_id: UUID,
    background_tasks: BackgroundTasks,
    request: Request,
    user: User = Depends(
        require_permission(Permission.READ_CHAT, allow_anonymous=True)
    ),
) -> ChatSessionProcessingStatus:
    with get_session_with_current_tenant() as db_session:
        try:
            chat_session = get_chat_session_by_id(
                chat_session_id=session_id,
                user_id=user.id,
                db_session=db_session,
            )
        except ValueError as error:
            raise OnyxError(OnyxErrorCode.SESSION_NOT_FOUND) from error
        inbox = read_chat_inbox(db_session, session_id)
        # Read admission after input: a turn claims admission before it
        # consumes input, so a starting turn shows as startable input or as
        # processing.
        cache = get_cache_backend(operation_timeout_s=ADMISSION_CACHE_TIMEOUT_S)
        stream = get_processing_stream(session_id, cache)
        busy = stream is not None or is_chat_session_processing(session_id, cache)
        # Read the version after admission: a turn opens its requests before it
        # releases admission, so an idle result carries their version.
        version = approvals_version(db_session, session_id)
    resumes_root = any(run.is_root for run in inbox.resumable_runs)
    # Decided agents wait to resume; a parked agent that still waits for the
    # user does not count.
    resumes_agents = any(not run.is_root for run in inbox.resumable_runs)
    status = ChatSessionProcessingStatus(
        latest_response_id=inbox.selected_response_id,
        latest_response_status=inbox.selected_response_status,
        has_active_subagents=any(result.is_running for result in inbox.results)
        or bool(inbox.child_work)
        or resumes_agents,
        has_startable_input=inbox.next_turn is not None,
        # A decided root that waits to resume, such as after a failed start
        # that retries, keeps the chat processing.
        is_processing=busy or resumes_root,
        current_stream=CurrentStreamInfo(
            stream_id=stream.stream_id, response_ids=stream.response_ids
        )
        if stream is not None
        else None,
        approvals_version=version,
    )

    if (
        not busy
        and chat_session.user_id == user.id
        and user.id is not None
        and (
            inbox.next_turn is not None
            # A parked root response whose waits all ended continues.
            or resumes_root
            # Dispatch saves a response whose owner is gone as interrupted.
            or ownerless_response_ids(cache, inbox.unfinished_response_ids)
            # Agent work needs a host when no running child's store scans.
            or ((inbox.child_work or resumes_agents) and not inbox.running_response_ids)
        )
    ):
        # Queued work can outlive the process that completed its previous response.
        background_tasks.add_task(
            dispatch_pending_chat_messages,
            session_id,
            user.id,
            get_relevant_headers(request.headers, LITELLM_PASS_THROUGH_HEADERS),
            get_relevant_headers(request.headers, CUSTOM_TOOL_PASS_THROUGH_HEADERS),
        )
    return status


def _session_messages_and_packets(
    db_session: Session,
    session_id: UUID,
    user_id: UUID | None,
    message_ids: set[int] | None = None,
    root_session_id: UUID | None = None,
) -> tuple[list[ChatMessageDetail], list[list[Packet]]]:
    """A session's messages and each response's replay packets. The caller
    checked access to the session and opened a `read_snapshot`: a running
    response saves its steps and tool results together, and the replay rejects a
    result that has no step. With `root_session_id`, the session is one
    of that chat's subagents: its approvals live under the root, and its ended
    responses get the stop packet that a root's replay carries."""
    agent_session = root_session_id is not None
    session_messages = get_chat_messages_by_session(
        chat_session_id=session_id,
        user_id=user_id,
        db_session=db_session,
        message_ids=message_ids,
        agent_session=agent_session,
        skip_permission_check=True,
        # we need the tool call objs anyways, so just fetch them in a single call
        prefetch_top_two_level_tool_calls=True,
        prefetch_message_details=True,
        # the replay builds search and fetch packets from these
        prefetch_tool_call_search_docs=True,
    )
    details = [
        translate_db_message_to_chat_message_detail(msg) for msg in session_messages
    ]
    compacted = compacted_response_ids(db_session, session_id)
    for detail in details:
        detail.context_compacted = detail.message_id in compacted
    # Each response replays its tool calls for the frontend.
    tools_by_id = load_session_tools(session_messages, db_session)
    responses = [
        msg for msg in session_messages if msg.message_type == MessageType.ASSISTANT
    ]
    chat_approvals = load_chat_approvals(
        db_session, root_session_id or session_id, [msg.id for msg in responses]
    )
    child_responses = load_child_responses(db_session, responses)
    packets = [
        translate_assistant_message_to_packets(
            chat_message=msg,
            tools_by_id=tools_by_id,
            chat_approvals=chat_approvals,
            child_responses=child_responses,
            db_session=db_session,
        )
        for msg in responses
    ]
    if agent_session:
        # A child's saved output ends without the stop that a root's has; a
        # running response's comes from its live stream.
        for msg, response_packets in zip(responses, packets, strict=True):
            status = msg.response_status
            if (
                status is not None
                and (status.is_terminal or status == RunStatus.SUSPENDED)
                and not any(
                    isinstance(packet.obj, OverallStop) for packet in response_packets
                )
            ):
                response_packets.append(
                    Packet(
                        placement=Placement(turn_index=0),
                        obj=overall_stop(status, msg.response_failure),
                    )
                )
    return details, packets


@router.get("/chat-session/{session_id}/agents")
def get_chat_session_agents(
    session_id: UUID,
    user: User = Depends(
        require_permission(Permission.READ_CHAT, allow_anonymous=True)
    ),
    is_shared: bool = False,
) -> list[ChatSubagent]:
    """The background agents on the selected branch, newest first. With
    ``is_shared``, for any reader of a public shared chat."""
    with get_session_with_current_tenant() as db_session:
        try:
            get_chat_session_by_id(
                chat_session_id=session_id,
                user_id=user.id,
                db_session=db_session,
                is_shared=is_shared,
            )
        except ValueError as error:
            raise OnyxError(OnyxErrorCode.SESSION_NOT_FOUND) from error
        selected, branch = get_selected_branch(db_session, session_id)
    if selected is None:
        return []
    # Each loader opens its own session, so this one is closed first
    agents = [
        agent
        for agent in load_session_agent_metadata(
            selected.id, branch=branch, include_root=False
        )
        # `spawn_agent` children, not the research agents of saved deep research
        if isinstance(agent.restoration_config, ChatConfiguration)
    ]
    with get_session_with_current_tenant() as db_session:
        summaries = agent_run_summaries(
            db_session,
            [int(agent.latest_run_id) for agent in agents if agent.latest_run_id],
        )
        answers = first_response_ids(
            db_session,
            [
                UUID(agent.id)
                for agent in agents
                if mentioned_persona_id(agent.agent_type) is not None
            ],
        )
        votes = latest_feedback_by_response(db_session, list(answers.values()))
        # A called agent's description is the task that Onyx gave it.
        names = get_persona_names(
            db_session,
            {
                persona_id
                for agent in agents
                if (persona_id := called_persona_id(agent.agent_type)) is not None
            },
            user,
        )
    cache = get_cache_backend()
    subagents: list[ChatSubagent] = []
    for agent in agents:
        run_id = int(agent.latest_run_id) if agent.latest_run_id else None
        model, duration = (
            summaries.get(run_id, (None, None)) if run_id is not None else (None, None)
        )
        live = run_id is not None and (
            agent.status is None or not agent.status.is_terminal
        )
        pointer = (
            read_agent_stream_pointer(cache, run_id)
            if live and run_id is not None
            else None
        )
        persona_id = called_persona_id(agent.agent_type)
        answer_run_id = answers.get(UUID(agent.id))
        subagents.append(
            ChatSubagent(
                id=UUID(agent.id),
                path=agent.path,
                status=agent.status,
                stopped_by_user=agent.failure_kind == RunFailureKind.STOPPED_BY_USER,
                started_at=agent.latest_run_started_at,
                latest_run_id=run_id,
                stream_id=pointer.stream_id if pointer else None,
                activity_tool=pointer.activity_tool if pointer else None,
                model=model,
                duration_seconds=duration,
                persona_id=persona_id,
                agent_name=names.get(persona_id, agent.description)
                if persona_id is not None
                else None,
                named_by_user=mentioned_persona_id(agent.agent_type) is not None,
                answer_run_id=answer_run_id,
                current_feedback=votes.get(answer_run_id)
                if answer_run_id is not None
                else None,
            )
        )
    return subagents


def _authorized_agent(
    session_id: UUID, agent_id: UUID, user: User, *, is_shared: bool = False
) -> None:
    """404 unless the agent is below the root of the user's chat or, with
    ``is_shared``, of a public shared chat."""
    with get_session_with_current_tenant() as db_session:
        try:
            get_chat_session_by_id(
                chat_session_id=session_id,
                user_id=user.id,
                db_session=db_session,
                is_shared=is_shared,
            )
        except ValueError as error:
            raise OnyxError(OnyxErrorCode.SESSION_NOT_FOUND) from error
        if not agent_subtree_ids(db_session, session_id, agent_id):
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Agent not found")


def _still_shared(session_id: UUID, user: User) -> bool:
    """A reader of the shared chat may still read it: the owner can make the
    chat private while a reader's stream is open."""
    with get_session_with_current_tenant() as db_session:
        try:
            get_chat_session_by_id(
                chat_session_id=session_id,
                user_id=user.id,
                db_session=db_session,
                is_shared=True,
            )
        except ValueError:
            return False
    return True


def _live_response_id(latest: ChatMessage | None) -> int | None:
    """The response whose stream a subagent view may follow: one that has not
    ended. A worker that died leaves its pointer behind after recovery saves
    the failure, as the agents list knows."""
    if latest is None:
        return None
    status = latest.response_status
    return latest.id if status is None or not status.is_terminal else None


@router.get("/chat-session/{session_id}/agents/{agent_id}/history")
def get_chat_subagent_history(
    session_id: UUID,
    agent_id: UUID,
    user: User = Depends(
        require_permission(Permission.READ_CHAT, allow_anonymous=True)
    ),
    is_shared: bool = False,
) -> ChatSubagentHistory:
    """A background agent's saved conversation, in the chat page's format,
    with the live stream of its running response. With ``is_shared``, any
    reader of a public shared chat gets it, redacted as ``get-chat-session``
    redacts a shared read."""
    _authorized_agent(session_id, agent_id, user, is_shared=is_shared)
    with get_session_with_current_tenant() as db_session:
        # One agent can answer on several branches after an edit; show only
        # the selected one, as the agent list does.
        selected, branch = get_selected_branch(db_session, session_id)
        if selected is None:
            return ChatSubagentHistory(messages=[], packets=[], stream=None)
        latest = latest_agent_response(db_session, branch, str(agent_id))
        response_id = latest.id if latest is not None else None
        live_id = _live_response_id(latest)
        # Read the stream before the messages: a run releases its stream
        # after its terminal save, so a missing stream means saved output.
        pointer = (
            read_agent_stream_pointer(get_cache_backend(), live_id)
            if live_id is not None
            else None
        )
        with read_snapshot(db_session):
            messages, packets = _session_messages_and_packets(
                db_session,
                agent_id,
                user.id,
                message_ids=selected_agent_message_ids(db_session, branch, agent_id),
                root_session_id=session_id,
            )
    if is_shared:
        messages = [
            detail.model_copy(update={"mentions": _shared_mentions(detail.mentions)})
            for detail in messages
        ]
        packets = [
            [_redact_shared_packet(packet) for packet in response_packets]
            for response_packets in packets
        ]
    return ChatSubagentHistory(
        messages=messages,
        packets=packets,
        stream=CurrentStreamInfo(
            stream_id=pointer.stream_id, response_ids=[response_id]
        )
        if pointer is not None and response_id is not None
        else None,
    )


@router.get("/chat-session/{session_id}/agents/{agent_id}/stream")
def stream_chat_subagent(
    session_id: UUID,
    agent_id: UUID,
    stream_id: int = Query(..., gt=0),
    cursor: int = Query(0, ge=0),
    user: User = Depends(
        require_permission(Permission.READ_CHAT, allow_anonymous=True)
    ),
    is_shared: bool = False,
) -> StreamingResponse:
    """Replay a background agent's live stream from ``cursor`` and tail it,
    as ``resume-stream`` does for the root turn, also for a shared reader."""
    _authorized_agent(session_id, agent_id, user, is_shared=is_shared)
    with get_session_with_current_tenant() as db_session:
        selected, branch = get_selected_branch(db_session, session_id)
        latest = (
            latest_agent_response(db_session, branch, str(agent_id))
            if selected is not None
            else None
        )
        response_id = _live_response_id(latest)
    cache = get_cache_backend()

    def live() -> bool:
        pointer = (
            read_agent_stream_pointer(cache, response_id)
            if response_id is not None
            else None
        )
        return pointer is not None and pointer.stream_id == stream_id

    if not live():
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "No live stream for this agent")
    return _tail_stream_buffer(
        cache,
        agent_id,
        stream_id,
        cursor,
        live,
        transform_block=_redact_shared_lines if is_shared else None,
        reader_allowed=(
            (lambda: _still_shared(session_id, user)) if is_shared else None
        ),
    )


@router.get("/chat-session/{session_id}/resume-stream", tags=PUBLIC_API_TAGS)
def resume_chat_stream(
    session_id: UUID,
    cursor: int = Query(0, ge=0),
    expected_stream_id: int | None = Query(None, alias="stream_id", gt=0),
    is_shared: bool = False,
    user: User = Depends(
        require_permission(Permission.READ_CHAT, allow_anonymous=True)
    ),
) -> StreamingResponse:
    """Replay buffered output from ``cursor`` and tail it until the buffer is
    done (``_tail_stream_buffer``). Serves any pod: the buffer lives in the shared cache. 404 when nothing can
    be served at ``cursor``: no running stream, a different ``stream_id``, or
    a buffer that is missing or has a gap there. The client then refetches
    the session. A 200 stream starts with a cursor packet; a stream that ends
    without a stop packet lost its tail, and a resume from its last cursor gets
    output or 404. With ``is_shared``, any reader of a public shared chat
    gets the stream, redacted as ``get-chat-session`` redacts a shared read."""
    # Short-lived session: a Depends(get_session) would stay checked out (idle
    # in transaction) for the lifetime of the SSE response.
    with get_session_with_current_tenant() as db_session:
        try:
            get_chat_session_by_id(
                chat_session_id=session_id,
                user_id=user.id,
                db_session=db_session,
                is_shared=is_shared,
            )
        except ValueError:
            raise OnyxError(OnyxErrorCode.SESSION_NOT_FOUND)

    cache = get_cache_backend()
    stream = get_processing_stream(session_id, cache)
    if stream is None or (
        expected_stream_id is not None and expected_stream_id != stream.stream_id
    ):
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, "No resumable stream for this chat session"
        )
    return _tail_stream_buffer(
        cache,
        session_id,
        stream.stream_id,
        cursor,
        lambda: is_chat_session_processing(session_id, cache),
        replays_response=stream.resumed,
        transform_block=_redact_shared_lines if is_shared else None,
        # The owner can make the chat private while a reader's stream is open.
        reader_allowed=(
            (lambda: _still_shared(session_id, user)) if is_shared else None
        ),
    )


def _tail_stream_buffer(
    cache: CacheBackend,
    buffer_session_id: UUID,
    stream_id: int,
    cursor: int,
    writer_live: Callable[[], bool],
    *,
    replays_response: bool = False,
    transform_block: Callable[[str], str] | None = None,
    reader_allowed: Callable[[], bool] | None = None,
) -> StreamingResponse:
    """Replay a stream buffer from ``cursor`` and tail it until the buffer is
    done, which the writer's final flush marks. A writer releases its chat
    before that flush, so the stream ends only
    ``_WRITER_FINAL_FLUSH_GRACE_S`` after ``writer_live`` turns False with no
    done mark (a dead writer). 404 when the buffer is missing or has a gap at
    ``cursor``.

    A stream that continues a suspended response (``replays_response``) first
    replays the saved output, and the resume can write that replay after a
    reader attaches. Its ``replay_complete`` waits for the end of the replay
    as well as the backlog, so a client never shows the response with less
    than the saved output. A stream that ends first completes the replay at
    its end.

    ``reader_allowed`` is asked again every ``_READER_ACCESS_RECHECK_S``: the
    stream ends, with no further output, once the reader may not read."""
    first_read = read_stream_chunks(
        cache,
        buffer_session_id,
        stream_id,
        cursor,
        max_chunks=_RESUME_MAX_CHUNKS_PER_READ,
        stop_at_replay_end=replays_response,
    )
    if first_read is None or first_read.gap or cursor > first_read.chunk_count:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, "No resumable stream for this chat session"
        )
    # Freeze the restore boundary so new writes cannot prolong replay.
    replay_through = first_read.chunk_count

    def stream_buffered_run(
        read: StreamChunkRead,
    ) -> Generator[str | StreamPause, None, None]:
        chunk_cursor = cursor
        # When the writer stopped being live: it releases the chat before its
        # final flush, which marks the buffer done.
        writer_stopped_at: float | None = None
        last_emit = time.monotonic()
        access_checked_at = time.monotonic()
        restored = False

        def stream_cursor(*, ending: bool = False) -> str:
            nonlocal restored
            restored = restored or (
                chunk_cursor >= replay_through
                and (
                    ending
                    or not replays_response
                    or (read.replay_end is not None and chunk_cursor >= read.replay_end)
                )
            )
            return get_json_line(
                StreamCursor(
                    stream_id=stream_id,
                    next_cursor=chunk_cursor,
                    replay_complete=restored,
                ).model_dump()
            )

        yield stream_cursor()
        while True:
            if (
                reader_allowed is not None
                and time.monotonic() - access_checked_at >= _READER_ACCESS_RECHECK_S
            ):
                if not reader_allowed():
                    return
                access_checked_at = time.monotonic()
            if read.blocks:
                block = "".join(read.blocks)
                yield transform_block(block) if transform_block else block
                chunk_cursor = read.next_cursor
                yield stream_cursor()
                # Drain the backlog before sleeping; done is only trusted once
                # a read comes back empty (a capped read can precede the tail).
                last_emit = time.monotonic()
            elif read.done:
                if not restored:
                    yield stream_cursor(ending=True)
                return
            elif writer_stopped_at is None and not writer_live():
                writer_stopped_at = time.monotonic()
            else:
                now = time.monotonic()
                if now - last_emit >= CHAT_HEARTBEAT_INTERVAL_S:
                    yield get_json_line(heartbeat_packet().model_dump())
                    last_emit = now
                # A writer that never marks the buffer done died; end its stream.
                if (
                    writer_stopped_at is not None
                    and now - writer_stopped_at >= _WRITER_FINAL_FLUSH_GRACE_S
                ):
                    if not restored:
                        yield stream_cursor(ending=True)
                    return
                yield StreamPause(CHAT_RESUME_POLL_INTERVAL_S)
            next_read = read_stream_chunks(
                cache,
                buffer_session_id,
                stream_id,
                chunk_cursor,
                max_chunks=(
                    min(_RESUME_MAX_CHUNKS_PER_READ, replay_through - chunk_cursor)
                    if chunk_cursor < replay_through
                    else _RESUME_MAX_CHUNKS_PER_READ
                ),
                stop_at_replay_end=replays_response,
            )
            # The buffer expired or broke: end the stream. A resume from the
            # last cursor gets 404, and the client refetches the session.
            if (
                next_read is None
                or next_read.gap
                or chunk_cursor > next_read.chunk_count
            ):
                return
            read = next_read

    return StreamingResponse(
        stream_body(stream_buffered_run(first_read)), media_type="text/event-stream"
    )


@router.post("/chat-session/{session_id}/pending-messages")
def submit_pending_chat_message(
    session_id: UUID,
    body: PendingChatMessageRequest,
    request: Request,
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
    _rate_limit_check: None = Depends(check_token_rate_limits),
    _api_key_usage_check: None = Depends(check_api_key_usage),
) -> PendingChatMessage:
    """Submit text for the next step, normal completion, or interruption."""
    if is_mock_chat_id(session_id):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Mock chats run one message at a time."
        )
    chat_session = get_human_input_session(db_session, session_id, user)
    # A running response takes a sent message without a new turn's checks.
    key_scope = fetch_api_key_chat_scope(db_session, user)
    if key_scope is not None:
        key_scope.check_persona(chat_session.persona_id)
        key_scope.check_project(chat_session.project_id)
        key_scope.check_message_input(
            overrides_model=body.llm_override is not None,
            has_mentions=bool(body.mentions) or body.deep_research,
        )
    _reject_while_user_input_waits(db_session, session_id)
    names_agents = bool(
        resolve_agent_mentions(db_session, user, chat_session, body.mentions, key_scope)
    )
    cache = get_cache_backend()
    pending = submit_human_message__no_commit(
        db_session,
        session_id,
        message=process_chat_query(body.message, chat_session, user, db_session),
        # The named agents start at a turn's first step, so the message
        # starts a turn of its own.
        delivery=MessageDelivery.QUEUE
        if names_agents and body.delivery == MessageDelivery.SEND
        else body.delivery,
        target_response_id=body.target_response_id,
        # A turn that holds admission without a stream has no response yet.
        turn_preparing=is_chat_session_processing(session_id, cache)
        and get_processing_stream(session_id, cache) is None,
        deep_research=body.deep_research,
        llm_override=body.llm_override,
        mentions=body.mentions,
        # The turn that takes the message uses this request's values.
        argument_headers=override_header_values(
            db_session,
            chat_session,
            dict(request.headers),
            mentioned_agent_ids(body.mentions),
        )
        if record_mode_persists_content(chat_session.incognito_record_mode)
        else None,
    )
    # The interrupt stops the turn running at commit, never the turn it starts.
    interrupted = current_turn_owner(session_id, cache)
    db_session.commit()
    if pending.delivery == MessageDelivery.INTERRUPT and interrupted is not None:
        stop_current_turn(session_id, cache, owner=interrupted)
    dispatch_pending_chat_messages(
        session_id,
        user.id,
        get_relevant_headers(request.headers, LITELLM_PASS_THROUGH_HEADERS),
        get_relevant_headers(request.headers, CUSTOM_TOOL_PASS_THROUGH_HEADERS),
    )
    return pending


@router.get("/chat-session/{session_id}/pending-messages")
def list_pending_chat_messages(
    session_id: UUID,
    user: User = Depends(require_permission(Permission.READ_CHAT)),
    db_session: Session = Depends(get_session),
) -> list[PendingChatMessage]:
    get_human_input_session(db_session, session_id, user)
    return list_human_messages(db_session, session_id)


@router.delete("/chat-session/{session_id}/pending-messages/{message_id}")
def withdraw_pending_chat_message(
    session_id: UUID,
    message_id: str,
    request: Request,
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
) -> PendingChatMessage:
    """Remove pending input and return its text for local editing or discarding."""
    get_human_input_session(db_session, session_id, user)
    pending = withdraw_human_message__no_commit(db_session, session_id, message_id)
    db_session.commit()
    dispatch_pending_chat_messages(
        session_id,
        user.id,
        get_relevant_headers(request.headers, LITELLM_PASS_THROUGH_HEADERS),
        get_relevant_headers(request.headers, CUSTOM_TOOL_PASS_THROUGH_HEADERS),
    )
    return pending


@router.post("/chat-session/{session_id}/pending-messages/{message_id}/interrupt")
def interrupt_with_pending_chat_message(
    session_id: UUID,
    message_id: str,
    request: Request,
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
    _rate_limit_check: None = Depends(check_token_rate_limits),
    _api_key_usage_check: None = Depends(check_api_key_usage),
) -> PendingChatMessage:
    """Stop current work; the message starts the next turn."""
    get_human_input_session(db_session, session_id, user)
    _reject_while_user_input_waits(db_session, session_id)
    pending = interrupt_human_message__no_commit(db_session, session_id, message_id)
    cache = get_cache_backend()
    # The interrupt stops the turn running at commit, never the turn it starts.
    interrupted = current_turn_owner(session_id, cache)
    db_session.commit()
    if interrupted is not None:
        stop_current_turn(session_id, cache, owner=interrupted)
    dispatch_pending_chat_messages(
        session_id,
        user.id,
        get_relevant_headers(request.headers, LITELLM_PASS_THROUGH_HEADERS),
        get_relevant_headers(request.headers, CUSTOM_TOOL_PASS_THROUGH_HEADERS),
    )
    return pending


@router.patch("/chat-session/{session_id}/tool-options")
def update_chat_tool_options(
    session_id: UUID,
    body: ToolOptions,
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
) -> ToolOptions | None:
    """Save the fields of the chat's tool options that the body sets.

    Returns the stored options, or None for a chat that stores none.
    """
    if user.is_anonymous or user.id is None:
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, "Sign in to save tool options")
    chat_session = get_owned_chat_session(session_id, user.id, db_session)
    if chat_session is None or chat_session.deleted:
        raise OnyxError(OnyxErrorCode.SESSION_NOT_FOUND, "Chat session not found")
    stored = set_chat_session_tool_options__no_commit(
        db_session, session_id, resolve_action_names(body), user
    )
    if db_session.dirty:
        db_session.commit()
    return stored


@router.post("/chat-session/{session_id}/stop-subagents")
def stop_chat_subagents(
    session_id: UUID,
    body: StopSubagentsRequest | None = None,
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
) -> StopSubagentsResponse:
    """Stop every active background agent on the selected branch, parked
    ones included, or only the body's agent and the agents below it.

    The root turn and its foreground workers keep running. Pending work for
    the stopped agents is dropped. The requests that the agents wait on end
    as the user's rejection. A stopped agent's result wakes no agent; its
    parent reads it as a notice at its next step.
    """
    get_human_input_session(db_session, session_id, user)
    cache = get_cache_backend()
    lock_agent(db_session, str(session_id))
    agent_ids: set[UUID] | None = None
    if body is not None and body.agent_id is not None:
        agent_ids = agent_subtree_ids(db_session, session_id, body.agent_id)
        if not agent_ids:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Agent not found")
    _, branch = get_selected_branch(db_session, session_id)
    stopped = active_agent_response_ids(db_session, branch.message_ids, agent_ids)
    drop_agent_work__no_commit(db_session, branch, agent_ids)
    close_pending_approval_requests__no_commit(
        db_session,
        ApprovalDecision.REJECTED,
        ApprovalDecidedVia.USER,
        chat_message_ids=stopped,
    )
    # Spawns check their parent's Stop after the chat lock, so the keys go first.
    for response_id in stopped:
        request_response_stop(cache, response_id, "user")
    db_session.commit()
    for response_id in stopped:
        stop_response(cache, get_current_tenant_id(), response_id, "user")
    return StopSubagentsResponse(stopped_count=len(stopped))


def _chat_choice(
    db_session: Session, approval: ApprovalRequest, choice: ApprovalChoice
) -> ApprovalChoice:
    """The choice that a tool call in the chat can take."""
    if choice == ApprovalChoice.APPROVE_COMMAND:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "A tool call has no command to approve for"
        )
    # An action that asks each time, or a call a plugin hook asked about,
    # takes a chat approval as a single one.
    if choice == ApprovalChoice.APPROVE_SESSION and (
        approval.reason is not None
        or action_always_asks(
            db_session, approval.integration_action_id, approval.builtin_action
        )
    ):
        return ApprovalChoice.APPROVE_ONCE
    return choice


@router.post("/approvals/{approval_id}/decision", tags=PUBLIC_API_TAGS)
def decide_approval(
    approval_id: UUID,
    body: ChatApprovalDecisionRequest,
    request: Request,
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
) -> ApprovalDecisionResponse:
    """Approve or reject an action in a chat that waits for the user.

    The decision is saved. Once no request of its response waits, the response
    continues under a new stream ID. `continuation` names that stream when this
    decision started it or found it running; the chat session's status names
    it too. Only the decision's `mcp_headers` reach the MCP servers of a
    continuation that this route starts; a continuation that another request
    starts, such as a status read, has none. Repeating a saved decision returns it, also after the
    response ends or the action policies change; a different one, or a
    request that is no longer waiting, is a conflict. Approving an action that
    the current action policies block saves a rejection by the policy
    (`decided_via` POLICY). The headers are not saved.

    An app request of a command in the chat's VM takes `approve_once`,
    `approve_command` (also its command's later requests of the same action,
    until the command exits; `decided_via` COMMAND_GRANT) or `reject`. Its
    decision continues no response: the command's call waits on it.
    """
    approval = get_approval_request_for_user(db_session, approval_id, user.id)
    if approval is None:
        command_approval = get_chat_action_approval_for_user(
            db_session, approval_id, user.id
        )
        if command_approval is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Approval request not found")
        return decide_command_approval(
            db_session, command_approval, body.decision, user.id
        )
    choice = _chat_choice(db_session, approval, body.decision)
    if approval.decision is None or choice.upgrades(
        approval.decision, approval.decided_via
    ):
        record_approval_decision__no_commit(
            db_session,
            approval,
            *choice.outcome(
                blocked=action_now_blocked(
                    db_session,
                    scope=approval_scope(approval),
                    user_id=user.id,
                    chat_session_id=approval.chat_session_id,
                    agent=AgentOfResponse(approval.chat_message_id),
                )
            ),
        )
    db_session.refresh(approval)
    # A saved answer also comes from an earlier attempt, a session grant from
    # another request, or a concurrent decision.
    decision, decided_via = saved_answer_or_conflict(
        choice, approval.decision, approval.decided_via
    )
    return ApprovalDecisionResponse(
        approval_id=approval_id,
        decision=decision,
        decided_via=decided_via,
        continuation=_continue_response(
            db_session,
            request,
            user,
            approval.chat_session_id,
            approval.chat_message_id,
            body.mcp_headers,
        ),
    )


def _continue_response(
    db_session: Session,
    request: Request,
    user: User,
    chat_session_id: UUID,
    response_id: int,
    mcp_headers: dict[str, str] | None,
) -> CurrentStreamInfo | None:
    """Commit the user's input to a waiting response and dispatch, so the
    response continues once nothing of it waits. Returns the stream that
    continues it, when this dispatch started it or found it running."""
    db_session.commit()
    dispatch_pending_chat_messages(
        chat_session_id,
        user.id,
        get_relevant_headers(request.headers, LITELLM_PASS_THROUGH_HEADERS),
        get_relevant_headers(request.headers, CUSTOM_TOOL_PASS_THROUGH_HEADERS),
        mcp_headers=mcp_headers,
        decided_response_id=response_id,
    )
    stream = get_processing_stream(
        chat_session_id,
        get_cache_backend(operation_timeout_s=ADMISSION_CACHE_TIMEOUT_S),
    )
    return (
        CurrentStreamInfo(stream_id=stream.stream_id, response_ids=stream.response_ids)
        if stream is not None and stream.resumed and response_id in stream.response_ids
        else None
    )


@router.post("/question-requests/{question_request_id}/answers", tags=PUBLIC_API_TAGS)
def answer_questions(
    question_request_id: UUID,
    body: ChatQuestionAnswersRequest,
    request: Request,
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
) -> QuestionAnswersResponse:
    """Answer the questions that a chat response's agent asked the user.

    `answers` answer this request's questions from its card: each question
    once, with its option labels, a note, or both. A question takes one option
    label at most, or several when its `multi_select` is true. A `message` is text
    that the user typed in the chat instead: it answers every waiting question
    of the turn's root response, or of the background agent that the request
    belongs to, and of its foreground agents. The agent reads it as the user
    typed it, and `answered_question_request_ids` names the questions that
    it answered; the other questions still wait. A message is a conflict
    (APPROVAL_PENDING) while an approval request of those responses waits.

    The questions of an MCP server's form (`elicitation` on the request)
    take values that the form allows: a field question takes its text as
    its `value`, and a question that is not required can stay empty. `decline`
    declines the form.

    A browser switch card only accepts a card answer. Switch changes the
    browser for this chat and starts a follow-up after the response ends.
    Not now dismisses the card.

    A connect card's request (`connect` on its question) does not hold up its
    response, and only its card answers it. "Connect" says that the user
    connected the app: the chat then uses it, and the agent learns of it, a
    running turn at its next step, where the app's functions join the agent,
    else a hidden follow-up turn; a scheduled run that failed for it runs on.
    It is refused while the app does not work for the user or this chat's
    turns do not get its tools. "Not now" dismisses the card.

    The answer is saved. Once nothing of its response waits, the response
    continues under a new stream ID; `continuation` names that stream when
    this answer started it or found it running. Only the answer's
    `mcp_headers` reach the MCP servers of a continuation that this route
    starts; they are not saved. Repeating a saved answer returns it, also
    after the response ends; a different one, or a question that no longer
    waits, is a conflict.
    """
    question = get_question_request_for_user(db_session, question_request_id, user.id)
    if question is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Question request not found")
    chat_session = get_chat_session_by_id(
        chat_session_id=question.chat_session_id,
        user_id=user.id,
        db_session=db_session,
    )
    saved = SavedToolQuestion.model_validate(question)
    response_id = question.chat_message_id
    if body.message is not None:
        # The admin's query hook sees typed text, as it sees a chat message.
        message = chat_message_content(
            process_chat_query(
                sanitize_string(body.message), chat_session, user, db_session
            )
        )

        asked_at = question.created_at
        # A background agent and its invoker do not wait for each other, so
        # the message answers the questions of the nearest run that is a
        # turn's root or a background agent, and of its foreground agents.
        turn_response_ids = foreground_tree_response_ids(
            db_session,
            [
                next(
                    row.message_id
                    for row in response_invocation_chain(db_session, response_id)
                    if row.delivers_result or row.spawned_by_message_id is None
                )
            ],
        )

        def answered_by_message() -> list[UUID]:
            # Only a message saved after this question was asked can be a
            # repeat; the same text for a later question answers it.
            return [
                row.id
                for row in get_response_question_requests(db_session, turn_response_ids)
                if row.answered_via == QuestionAnsweredVia.MESSAGE
                and row.message == message
                and row.resolved_at is not None
                and row.resolved_at >= asked_at
            ]

        # A message answers every question of those responses that waits; a
        # retry of it answers none asked since, and returns the questions
        # that it answered. Either includes the question that it was posted
        # to, so a message to a question that ended answers nothing: the
        # request's session rolls back the answers.
        answered = answered_by_message()
        if not answered:
            answered = resolve_question_requests__no_commit(
                db_session,
                QuestionOutcome.ANSWERED,
                chat_message_ids=turn_response_ids,
                answered_via=QuestionAnsweredVia.MESSAGE,
                message=message,
            )
            if question_request_id in answered and has_pending_approval_requests(
                db_session, turn_response_ids
            ):
                raise OnyxError(
                    OnyxErrorCode.APPROVAL_PENDING,
                    "Approve or reject the pending requests before you answer "
                    "with a message",
                )
            # A message that a concurrent request saved is a repeat.
            answered = answered or answered_by_message()
        conflict = question_request_id not in answered
    elif body.decline:
        if saved.elicitation is None:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT, "Only an MCP server's form can be declined"
            )
        answered = resolve_question_requests__no_commit(
            db_session,
            QuestionOutcome.DECLINED,
            question_request_ids=[question_request_id],
            answered_via=QuestionAnsweredVia.CARD,
        )
        if not answered:
            db_session.refresh(question)
            saved = SavedToolQuestion.model_validate(question)
        conflict = not answered and saved.outcome != QuestionOutcome.DECLINED
    else:
        answers = [
            answer.model_copy(
                update={
                    "user_note": chat_message_content(
                        process_chat_query(
                            sanitize_string(answer.user_note),
                            chat_session,
                            user,
                            db_session,
                        )
                    )
                    if answer.user_note
                    else answer.user_note
                }
            )
            for answer in card_answers(saved.questions, body.answers or [])
        ]
        if saved.elicitation is not None:
            try:
                elicitation_content(saved.elicitation, answers)
            except ValueError as error:
                raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(error)) from error
        saved_answers: list[dict[str, JsonValue]] = [
            # A field's value is saved only for an MCP server's form.
            answer.model_dump(
                mode="json", exclude={"value"} if answer.value is None else None
            )
            for answer in answers
        ]
        browser = saved.questions[0].browser_switch
        switch = browser is not None and answers[0].option_labels == [SWITCH_LABEL]
        if switch:
            lock_agent(db_session, str(chat_session.id))
        target = connect_target(saved.questions)
        if target is not None:
            answered = (
                [question_request_id]
                if saved.outcome is None
                and answer_connect_card__no_commit(
                    db_session,
                    user,
                    chat_session,
                    question_request_id,
                    target,
                    connected=connected(answers),
                    answers=saved_answers,
                )
                else []
            )
        else:
            answered = resolve_question_requests__no_commit(
                db_session,
                QuestionOutcome.ANSWERED,
                question_request_ids=[question_request_id],
                answered_via=QuestionAnsweredVia.CARD,
                answers=saved_answers,
            )
        if switch and answered:
            selected, _ = get_selected_branch(db_session, chat_session.id)
            if selected is None or selected.id != response_id:
                raise OnyxError(
                    OnyxErrorCode.CONFLICT, "This browser offer has expired."
                )
            use_chrome = browser is BrowserTarget.CHROME
            tenant_id = get_current_tenant_id()
            if use_chrome:
                available = load_browser_enabled(chrome=True) and bool(
                    connected_installations(tenant_id, user.id)
                )
            else:
                available = (
                    load_browser_enabled()
                    and sandbox_tools_available()
                    and browser_tools_available(resumed=False)
                )
            if (
                not available
                or chat_session.incognito_record_mode is not None
                or chat_session.spawned_by_message_id is not None
            ):
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT, "This browser is no longer available."
                )
            chat_session.use_chrome = use_chrome
            if not use_chrome:
                end_grant(tenant_id, user.id, chat_session.id, notify=True)
        if not answered:
            # A repeat, also of answers that a concurrent request saved,
            # returns them.
            db_session.refresh(question)
            saved = SavedToolQuestion.model_validate(question)
        conflict = not answered and (saved.answered_via, saved.answers) != (
            QuestionAnsweredVia.CARD,
            answers,
        )
    if conflict:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "This question was already answered or is no longer waiting",
        )
    return QuestionAnswersResponse(
        question_request_id=question_request_id,
        answered_question_request_ids=(
            answered if body.message is not None else [question_request_id]
        ),
        continuation=_continue_response(
            db_session,
            request,
            user,
            question.chat_session_id,
            response_id,
            body.mcp_headers,
        ),
    )


@router.post("/stop-chat-session/{chat_session_id}", tags=PUBLIC_API_TAGS)
def stop_chat_session(
    chat_session_id: UUID,
    stream_id: int | None = Query(default=None, gt=0),
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    db_session: Session = Depends(get_session),
) -> StopChatResponse:
    """Stop one stream, or without `stream_id` the chat's current turn.

    Without `stream_id`, Stop also pauses the queue, whether or not a turn is
    running; saved responses keep their status.
    """
    try:
        get_chat_session_by_id(
            chat_session_id=chat_session_id,
            user_id=user.id,
            db_session=db_session,
        )
    except ValueError as error:
        raise OnyxError(
            OnyxErrorCode.SESSION_NOT_FOUND, "Chat session not found"
        ) from error

    if stream_id is None:

        def pause_queue() -> None:
            pause_chat_queue__no_commit(db_session, chat_session_id)
            db_session.commit()

        stop_current_turn(chat_session_id, get_cache_backend(), pause_queue=pause_queue)
    else:
        request_stop(chat_session_id, get_cache_backend(), stream_id=stream_id)
    return StopChatResponse(message="Chat session stopped")
