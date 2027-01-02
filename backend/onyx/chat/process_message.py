"""
IMPORTANT: familiarize yourself with the design concepts prior to contributing to this file.
An overview can be found in the README.md file in this directory.
"""

import re
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from functools import partial
from uuid import UUID

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from onyx.agents.compaction import is_input_context
from onyx.agents.models import RunStatus
from onyx.auth.permissions import has_global_permission, request_token_allows
from onyx.browser_extension.relay import (
    bind_chat,
    connected_installations,
    end_grant,
    load_grant,
    revoked_since,
)
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.chat.agent_mentions import (
    mention_task_text,
    mentioned_agent_ids,
    resolve_agent_mentions,
    with_mention_answers,
)
from onyx.chat.argument_headers import (
    turn_argument_headers__no_commit,
)
from onyx.chat.chat_processing_checker import (
    ADMISSION_CACHE_TIMEOUT_S,
    ChatTurnAdmission,
    is_chat_session_processing,
)
from onyx.chat.chat_utils import (
    capture_chat_history,
    convert_chat_history,
    create_chat_session_from_request,
)
from onyx.chat.delegation import chat_can_delegate, delegated_agent_definitions
from onyx.chat.errors import chat_error
from onyx.chat.execution import chat_turn_work, host_agent_work, start_chat_turn
from onyx.chat.files import (
    build_session_files_prompt,
    collect_available_file_ids,
    convert_loaded_files_to_chat_files,
    determine_search_params,
    extract_context_files,
    list_session_files,
    load_chat_files,
    place_chat_files,
    resolve_context_user_files,
)
from onyx.chat.history_store import RedisChatHistoryStore
from onyx.chat.incognito import (
    content_free_file_descriptors,
    incognito_llm_request_policy,
)
from onyx.chat.incognito_context import incognito_session_ended
from onyx.chat.mention_history import thread_before_question
from onyx.chat.mention_models import (
    AcceptedPicks,
)
from onyx.chat.models import (
    AnswerStream,
    ChatFullResponse,
    ChatInbox,
    ChatResponseOutcome,
    ChatTurnSetup,
    CreateChatSessionID,
    MentionedAgentRun,
    ParkedRun,
    PersonaPromptConfig,
    QueuedChatTurn,
    ReservedChatResponse,
    ToolCallResponse,
    mention_messages,
)
from onyx.chat.prompt_formatting import prompt_metadata
from onyx.chat.prompt_utils import (
    calculate_reserved_tokens,
    combine_chat_instructions,
    get_default_base_system_prompt,
)
from onyx.chat.run_store import (
    RETRYABLE_RESUME_ERRORS,
    fail_suspended_response,
    interrupt_ownerless_responses,
    resume_failure,
)
from onyx.chat.session_model import allows_external_processing, session_model
from onyx.chat.stream_buffer import ChatStream
from onyx.configs.chat_configs import CHAT_RESPONSE_WAIT_TIMEOUT_S, CODE_MODE_ENABLED
from onyx.configs.constants import (
    DEFAULT_PERSONA_ID,
    MessageType,
    MilestoneRecordType,
)
from onyx.db.api_key import fetch_api_key_chat_scope
from onyx.db.chat import (
    chat_approval_options,
    checkpoint_from_summary,
    create_new_chat_message,
    find_summary_for_branch,
    get_chat_session_by_id,
    get_chat_session_file_descriptors,
    get_chat_session_user_files,
    load_message_branch,
    reserve_chat_response_ids,
    reserve_stream_id,
    save_chat_session_argument_headers__no_commit,
    saved_tool_options,
    set_chat_session_use_chrome,
    set_response_model_names__no_commit,
)
from onyx.db.chat_checkpoint import parked_response_browser, parked_response_settings
from onyx.db.chat_inputs import (
    START_FAILED_MESSAGE,
    accept_queued_turn__no_commit,
    fail_inbox_start__no_commit,
    fail_response_start__no_commit,
    queued_argument_headers,
    read_chat_inbox,
)
from onyx.db.document_set import require_document_set_access
from onyx.db.engine.sql_engine import (
    get_session_with_current_tenant,
    nested_session_slot,
)
from onyx.db.enums import (
    DefaultBrowser,
    HookPoint,
    Permission,
    UsageType,
    record_mode_persists_content,
)
from onyx.db.memory import get_memories
from onyx.db.model_configuration import fetch_model_configuration_by_id
from onyx.db.models import ChatMessage, ChatSession, Persona, User
from onyx.db.question_request import accepted_browser_switch
from onyx.db.scheduled_task import get_run_of_chat_session
from onyx.db.skill import list_chat_skills
from onyx.db.tools import capture_persona_tool_configuration, get_tools
from onyx.db.user_file import capture_user_file_metadata, prepare_chat_file_inputs
from onyx.db.user_preferences import fetch_user_preferences
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError, log_onyx_error
from onyx.file_store.utils import verify_user_files
from onyx.hooks.executor import HookSkipped, HookSoftFailed, execute_hook
from onyx.hooks.points.query_processing import (
    QueryProcessingPayload,
    QueryProcessingResponse,
)
from onyx.integrations.access import mentionable_integrations
from onyx.integrations.models import ApprovalMode
from onyx.llm.factory import (
    get_llm_for_persona,
    get_llm_token_counter,
)
from onyx.llm.interfaces import LLM, LLMUserIdentity
from onyx.llm.models import ReasoningEffort, UserChatDefaults
from onyx.llm.override_models import LLMOverride
from onyx.llm.well_known_providers.llm_provider_options import starter_display_name
from onyx.microvm.availability import (
    browser_tools_available,
    sandbox_tools_available,
    sandbox_tools_configured,
)
from onyx.natural_language_processing.utils import get_tokenizer
from onyx.onyxbot.slack.models import SlackContext
from onyx.prompts.browser_tools import BROWSER_SWITCH_ACCEPTED_MESSAGE
from onyx.prompts.chat_prompts import MENTION_ONLY_FIRST_TASK, MENTION_ONLY_TASK
from onyx.prompts.prompt_utils import substitute_user_placeholders
from onyx.prompts.sandbox_tools import (
    FILES_NEED_ADMIN_SECTION,
    FILES_NEED_REGULAR_CHAT_SECTION,
)
from onyx.server.query_and_chat.models import (
    OTHER_SURFACE_ORIGINS,
    MessageOrigin,
    MessageResponseIDInfo,
    ModelResponseSlot,
    MultiModelMessageResponseIDInfo,
    SendMessageRequest,
    response_id_info,
)
from onyx.server.query_and_chat.streaming_models import (
    AWAITING_USER,
    OverallStop,
    Packet,
    StreamingError,
    ToolApprovalRequest,
    ToolApprovalResolved,
    ToolQuestionRequest,
    ToolQuestionResolved,
)
from onyx.server.query_and_chat.token_limit import (
    check_model_spend_limits,
    check_token_rate_limits,
)
from onyx.server.settings.store import (
    load_browser_enabled,
    load_hosted_pages_enabled,
    load_memory_enabled,
)
from onyx.server.usage_limits import (
    check_llm_cost_limit_for_provider,
    check_usage_and_raise,
    limited_user_id,
)
from onyx.skills.built_in import built_in_agent_definitions, skills_for_tools
from onyx.skills.chat import (
    accept_picks,
    picks_deep_research,
    regenerated_research_pick,
    render_skills_catalog,
    require_deep_research_available,
    require_skill_picks,
    with_deep_research_pick,
)
from onyx.tools.constants import (
    FILE_READER_TOOL_ID,
    SEARCH_TOOL_ID,
)
from onyx.tools.models import CapabilityEntry, SearchToolUsage
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from onyx.tools.tool_implementations.skills.skill_tools import SKILL_READ_SHAPES
from onyx.tracing.framework.scope import Scope
from onyx.tracing.framework.util import derive_trace_id
from onyx.utils.fleet_query_telemetry import QueryObservation, telemetry_chat
from onyx.utils.logger import setup_logger
from onyx.utils.telemetry import mt_cloud_telemetry
from onyx.utils.threadpool_concurrency import call_later, start_thread_future
from onyx.utils.timing import log_function_time, log_generator_function_time
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()
USER_INPUT_PENDING = (
    "Answer the pending requests or questions before you send a message"
)
# Delays before each retry of a resume whose start failed for a moment.
RESUME_RETRY_DELAYS_S = (1.0, 2.0, 4.0, 8.0, 16.0)


def _load_session(
    request: SendMessageRequest, user: User, db_session: Session
) -> ChatSession:
    filters = request.internal_search_filters
    require_document_set_access(
        db_session, filters.document_set if filters else None, user
    )

    session_id = request.chat_session_id
    if session_id is None:
        if request.chat_session_info is None:
            raise ValueError("Must specify a chat session id or chat session info")
        session_id = create_chat_session_from_request(
            request.chat_session_info, user, db_session
        ).id
    chat_session = get_chat_session_by_id(
        chat_session_id=session_id,
        user_id=user.id,
        db_session=db_session,
        eager_load_persona=True,
    )
    verify_user_files(
        user_files=request.file_descriptors,
        user_id=user.id,
        db_session=db_session,
        project_id=chat_session.project_id,
    )

    return chat_session


def _claim_saved_chat(
    admission: ChatTurnAdmission, chat_session_id: UUID, user: User
) -> None:
    with get_session_with_current_tenant() as db_session:
        # Only the owner of a chat can claim it.
        get_chat_session_by_id(
            chat_session_id=chat_session_id, user_id=user.id, db_session=db_session
        )
    admission.claim(chat_session_id)


def _select_models(
    new_msg_req: SendMessageRequest,
    chat_session: ChatSession,
    persona: Persona,
    user: User,
    user_defaults: UserChatDefaults,
    llm_overrides: list[LLMOverride] | None,
    litellm_additional_headers: dict[str, str] | None,
    db_session: Session,
    *,
    agent_model_only: bool = False,
) -> list[tuple[LLM, str]]:
    bound = session_model(chat_session, new_msg_req)
    if bound is not None:
        return [(bound, bound.config.model_name)]
    # Check managed-provider cost limits before accepting each client.
    selected_models: list[tuple[LLM, str]] = []
    selected_overrides: list[LLMOverride | None] = (
        [None]
        if agent_model_only
        else list(llm_overrides or [])
        if llm_overrides
        else [new_msg_req.llm_override or chat_session.llm_override]
    )
    # Apply overrides after persona selection resolves the provider.
    incognito_policy_fn = partial(
        incognito_llm_request_policy, chat_session.incognito_record_mode
    )
    for override in selected_overrides:
        llm = get_llm_for_persona(
            persona=persona,
            user=user,
            user_defaults=user_defaults,
            llm_override=override,
            additional_headers=litellm_additional_headers,
            policy_fn=incognito_policy_fn,
        )
        check_llm_cost_limit_for_provider(
            db_session=db_session,
            tenant_id=get_current_tenant_id(),
            llm_provider_api_key=llm.config.api_key,
            provider=llm.config.model_provider,
            custom_config=llm.config.custom_config,
        )
        check_model_spend_limits(user, llm.config.model_configuration_id)
        # The name that the model picker shows, also for a turn whose
        # override names none, such as a turn that the server starts.
        configuration = fetch_model_configuration_by_id(
            db_session, llm.config.model_configuration_id
        )
        display_name = (
            (override.display_name if override is not None else None)
            or (
                configuration.display_name
                or starter_display_name(
                    configuration.llm_provider.provider, configuration.name
                )
                if configuration is not None
                else None
            )
            or (override.model_version if override is not None else None)
            or llm.config.model_name
        )
        selected_models.append((llm, display_name))
    return selected_models


def process_chat_query(
    message_text: str,
    chat_session: ChatSession,
    user: User,
    db_session: Session,
) -> str:
    """Apply query hooks before user text enters chat history or the pending queue."""
    # The hook sends query text and email externally; respect content egress policy.
    mode = chat_session.incognito_record_mode
    if (
        not message_text.strip()
        or (mode is not None and not mode.fires_hooks)
        or not allows_external_processing(chat_session.id)
    ):
        return message_text
    hook_result = execute_hook(
        db_session=db_session,
        hook_point=HookPoint.QUERY_PROCESSING,
        payload=QueryProcessingPayload(
            query=message_text,
            user_email=None if user.is_anonymous else user.email,
            chat_session_id=str(chat_session.id),
        ).model_dump(),
        response_type=QueryProcessingResponse,
    )
    if isinstance(hook_result, (HookSkipped, HookSoftFailed)):
        return message_text
    if not (hook_result.query and hook_result.query.strip()):
        raise OnyxError(
            OnyxErrorCode.QUERY_REJECTED,
            hook_result.rejection_message
            or "The hook extension for query processing did not return a valid query. No rejection reason was provided.",
        )
    return hook_result.query.strip()


def _asked_message_id(
    chat_history: list[ChatMessage], response_id: int | None = None
) -> int | None:
    asked_id = None
    for message in chat_history:
        if message.id == response_id:
            break
        if message.message_type == MessageType.USER:
            asked_id = message.id
    return asked_id


def prepare_chat_turn(
    new_msg_req: SendMessageRequest,
    user: User,
    llm_overrides: list[LLMOverride] | None,
    *,
    litellm_additional_headers: dict[str, str] | None = None,
    custom_tool_additional_headers: dict[str, str] | None = None,
    mcp_headers: dict[str, str] | None = None,
    request_headers: Mapping[str, str] | None = None,
    slack_context: SlackContext | None = None,
    additional_context: str | None = None,
    queued_turn: QueuedChatTurn | None = None,
    agent_host: bool = False,
    request_rebuild: bool = False,
    approval_mode: ApprovalMode = ApprovalMode.INTERACTIVE,
    resumed_response_id: int | None = None,
    parked_agents: Sequence[ParkedRun] = (),
    handed_admission: ChatTurnAdmission | None = None,
    on_reserved: Callable[
        [CreateChatSessionID | MessageResponseIDInfo | MultiModelMessageResponseIDInfo],
        None,
    ]
    | None = None,
) -> ChatTurnSetup:
    """Capture configuration, load files, then reserve responses before execution.

    A queued turn starts from its accepted question: a submitted message, or a
    hidden AGENT_RESULTS message whose response's first step receives the results.
    It accepts the question and reserves its response right after admission, so a
    later failure saves an error response that pauses the queue.

    An agent host adds no messages. Its setup belongs to the selected response,
    the request's parent, and its agents run with that configuration.

    A `request_rebuild` prepares the root turn that would follow the
    request's parent, without running it: like an agent host, it adds no
    messages, and the parent's conversation is all history. It claims no
    admission, so the chat stays free to send.

    A turn that continues the suspended `resumed_response_id`, the request's
    parent, adds no messages either. It prepares that response's question
    again, and streams under a new stream ID.

    A parked run continues with the model, tools and search filters that its
    checkpoint saved: the resumed response, or the first of `parked_agents`,
    the agent runs that the agent host resumes.

    `handed_admission` is the admission that the previous turn handed over
    when it ended (`ChatTurnAdmission.release`); the turn claims none.

    `on_reserved` receives a send's ID packets, a created session first, once
    its question and responses are saved with their content, so a later
    preparation failure can still name the saved turn.
    """
    if request_rebuild and (
        agent_host
        or queued_turn is not None
        or resumed_response_id is not None
        or handed_admission is not None
    ):
        raise ValueError(
            "A request rebuild starts nothing, so it takes no queued turn, "
            "agent host, resume or admission"
        )
    # An agent host and a request rebuild accept no question: the parent's
    # conversation is all history.
    parent_is_history = agent_host or request_rebuild
    results_turn = queued_turn is not None and queued_turn.message is None
    server_started = (
        queued_turn is not None or parent_is_history or resumed_response_id is not None
    )
    admission = handed_admission or ChatTurnAdmission(
        get_cache_backend(operation_timeout_s=ADMISSION_CACHE_TIMEOUT_S)
    )
    response_ids: list[int] = []
    # A switch choice that a regeneration saves at its reservation, and when
    # the turn read the switch
    changed_use_chrome: bool | None = None
    chrome_read_at = 0.0
    # Whether the turn's accepted picks start a deep research run.
    researching = False
    asked_deep_research = new_msg_req.deep_research
    if asked_deep_research:
        # The option is a second way to send the pick, so the turn has one
        # deep research path: a chat turn with the skill.
        new_msg_req = new_msg_req.model_copy(
            update={
                "mentions": with_deep_research_pick(new_msg_req.mentions),
                "deep_research": False,
            }
        )

    def refresh_admission() -> None:
        if not request_rebuild:
            admission.refresh()

    try:
        # A saved chat is claimed before the wait for a slot: a second message
        # in that wait is refused, and a Stop reaches the turn.
        claimed = handed_admission is not None
        if new_msg_req.chat_session_id and not claimed and not request_rebuild:
            _claim_saved_chat(admission, new_msg_req.chat_session_id, user)
            claimed = True
        with (
            nested_session_slot(admission.refresh_while_waiting if claimed else None),
            get_session_with_current_tenant() as db_session,
        ):
            chat_session = _load_session(new_msg_req, user, db_session)
            # The key behind a service account decides its agents, and
            # whether its chats may read what earlier chats left.
            key_scope = fetch_api_key_chat_scope(db_session, user)
            # The message's own values: the turn adds a saved model later.
            overrides_model = (
                bool(llm_overrides) or new_msg_req.llm_override is not None
            )
            has_mentions = bool(new_msg_req.mentions)

            def check_key_scope() -> None:
                if key_scope is not None:
                    key_scope.check_persona(chat_session.persona_id)
                    key_scope.check_project(chat_session.project_id)
                    key_scope.check_message_input(
                        overrides_model=overrides_model, has_mentions=has_mentions
                    )

            # A queued message is checked after the turn takes it from the
            # queue: a refusal is then its error response, and the queue does
            # not wait behind it.
            if queued_turn is None:
                check_key_scope()
            # A restricted key's turn is a basic chat with the agent's search
            # tool: the agent's model, no other tool, and no request headers.
            search_only = key_scope is not None and key_scope.is_restricted
            keeps_history_private = (
                key_scope is not None and key_scope.keeps_history_private
            )
            if search_only:
                litellm_additional_headers = None
                custom_tool_additional_headers = None
                mcp_headers = None
            # A run that cannot wait for a decision is not offered an Ask
            # action: an anonymous user cannot decide, and a usage-only
            # incognito turn has no run store to wait in.
            if approval_mode is ApprovalMode.INTERACTIVE and (
                user.is_anonymous
                or not record_mode_persists_content(chat_session.incognito_record_mode)
            ):
                approval_mode = ApprovalMode.NO_APPROVER
            # Reserve the session before model setup or changes to its message tree.
            if claimed:
                admission.check_owner(chat_session.id)
            elif not request_rebuild:
                admission.claim(chat_session.id)
            parked_response_id = (
                resumed_response_id
                if resumed_response_id is not None
                else parked_agents[0].response_id
                if parked_agents
                else None
            )
            parked_model, parked_options = (
                parked_response_settings(db_session, parked_response_id)
                if parked_response_id is not None
                else (None, None)
            )
            if parked_options is not None:
                filters = parked_options.internal_search_filters
                require_document_set_access(
                    db_session, filters.document_set if filters else None, user
                )
            runs_parked_model = (
                new_msg_req.llm_override is None and parked_model is not None
            )
            if runs_parked_model:
                new_msg_req = new_msg_req.model_copy(
                    update={"llm_override": parked_model}
                )
            alternate_model = (
                (chat_session.current_alternate_model or "").split("__")
                if server_started and new_msg_req.llm_override is None
                else []
            )
            if len(alternate_model) >= 3:
                # Without its own model, a turn the server starts uses the model
                # the picker last sent with: name__provider__model[__mc:id].
                provider_name, _provider, *model_parts = alternate_model
                configuration_id = (
                    int(model_parts.pop()[3:])
                    if len(model_parts) > 1 and re.fullmatch(r"mc:\d+", model_parts[-1])
                    else None
                )
                new_msg_req = new_msg_req.model_copy(
                    update={
                        "llm_override": LLMOverride(
                            model_provider=provider_name,
                            model_version="__".join(model_parts),
                            model_configuration_id=configuration_id,
                        )
                    }
                )
            chat_history, parent_message = load_message_branch(
                chat_session.id,
                new_msg_req.parent_message_id,
                db_session,
                any_branch=resumed_response_id is not None or agent_host,
            )
            if (
                not server_started
                and parent_message.response_status == RunStatus.SUSPENDED
            ):
                # The route checked before the response parked and released
                # admission; a send does not attach under a parked response.
                raise OnyxError(OnyxErrorCode.APPROVAL_PENDING, USER_INPUT_PENDING)
            # A parked run keeps the options its checkpoint saved.
            saved_options = parked_options or chat_session.tool_options
            if server_started and saved_options is not None:
                new_msg_req = new_msg_req.model_copy(
                    update={"tool_options": saved_options}
                )
            # The agent's knowledge is the only search scope of a restricted
            # key: request filters (document sets included) and tool choices
            # do not apply.
            if search_only:
                new_msg_req = new_msg_req.model_copy(update={"tool_options": None})
            stream_id: int | None = None
            if resumed_response_id is not None:
                if parent_message.id != resumed_response_id or len(chat_history) < 2:
                    raise ValueError("The resumed response is not the request's parent")
                chat_history.pop()
                parent_message = chat_history[-1]
                check_token_rate_limits(user)
                response_ids = [resumed_response_id]
                stream_id = reserve_stream_id(db_session)
            # The agents of the message and, for a regeneration or a resumed
            # response, of its saved question: their header values apply.
            named_agent_ids = mentioned_agent_ids(
                [
                    *new_msg_req.mentions,
                    *(
                        parent_message.mentions
                        if parent_message.message_type == MessageType.USER
                        else []
                    ),
                ]
            )
            # A queued message runs with the values of the request that
            # queued it.
            queued_headers = (
                queued_argument_headers(
                    db_session, chat_session.id, queued_turn.message.id
                )
                if queued_turn is not None and queued_turn.message is not None
                else None
            )
            saved_headers = chat_session.tool_argument_headers
            argument_headers = (
                {}
                if search_only
                else turn_argument_headers__no_commit(
                    db_session,
                    chat_session,
                    request_headers if queued_headers is None else queued_headers,
                    user_id=user.id,
                    named_agent_ids=named_agent_ids,
                    save=record_mode_persists_content(
                        chat_session.incognito_record_mode
                    ),
                    complete=queued_headers is not None,
                )
            )
            # A regeneration commits nothing here; its reservation saves these.
            headers_changed = chat_session.tool_argument_headers != saved_headers
            headers_to_save = chat_session.tool_argument_headers
            accepted_text = None
            auto_name = False
            if results_turn and accepted_browser_switch(db_session, parent_message.id):
                additional_context = BROWSER_SWITCH_ACCEPTED_MESSAGE
            if queued_turn is not None:
                # Submitted input already passed the hook before entering the queue.
                accepted_text = new_msg_req.message
                accept_queued_turn__no_commit(db_session, chat_session.id, queued_turn)
                chat_history.append(
                    create_new_chat_message(
                        chat_session_id=chat_session.id,
                        parent_message=parent_message,
                        message=accepted_text,
                        # Use one tokenizer for stored counts, including after model switches.
                        token_count=len(
                            get_tokenizer(None, None).encode(accepted_text)
                        ),
                        message_type=MessageType.AGENT_RESULTS
                        if results_turn
                        else MessageType.USER,
                        db_session=db_session,
                        commit=False,
                        update_recency=False,
                    )
                )
                # The model name is known after selection.
                response_ids = reserve_chat_response_ids(
                    db_session=db_session,
                    chat_session_id=chat_session.id,
                    parent_message_id=chat_history[-1].id,
                    model_display_names=[""],
                    # The picks are accepted later. A refused pick fails the
                    # answer, which takes the mark off.
                    deep_research=picks_deep_research(new_msg_req.mentions),
                )
                # Write access can end while a message waits; the error response
                # pauses the queue instead of retrying the turn.
                if not has_global_permission(user, Permission.WRITE_CHAT):
                    raise OnyxError(OnyxErrorCode.INSUFFICIENT_PERMISSIONS)
                # The key's scope can change too.
                check_key_scope()
                # Document-set access can end too; check the saved filters again.
                filters = new_msg_req.internal_search_filters
                require_document_set_access(
                    db_session, filters.document_set if filters else None, user
                )
                check_token_rate_limits(user)
            elif parent_is_history:
                check_token_rate_limits(user)
                response_ids = [parent_message.id]
            persona = chat_session.persona
            if (
                not results_turn
                and not parent_is_history
                and resumed_response_id is None
            ):
                tenant_id = get_current_tenant_id()
                # Record the user's first chat for milestone tracking.
                mt_cloud_telemetry(
                    tenant_id=tenant_id,
                    distinct_id=str(user.id) if not user.is_anonymous else tenant_id,
                    event=MilestoneRecordType.MULTIPLE_ASSISTANTS,
                )
                mt_cloud_telemetry(
                    tenant_id=tenant_id,
                    distinct_id=str(user.id) if not user.is_anonymous else tenant_id,
                    event=MilestoneRecordType.USER_MESSAGE_SENT,
                    properties={
                        "origin": new_msg_req.origin.value,
                        "has_files": len(new_msg_req.file_descriptors) > 0,
                        "has_project": chat_session.project_id is not None,
                        "has_persona": persona is not None
                        and persona.id != DEFAULT_PERSONA_ID,
                        "deep_research": picks_deep_research(new_msg_req.mentions),
                    },
                )
            preferences = fetch_user_preferences(user, db_session)
            # The admin's memory switch overrides the user's.
            memory_enabled = load_memory_enabled()
            use_memories = (
                memory_enabled
                and preferences.use_memories
                and not keeps_history_private
            )
            enable_memory_tool = (
                memory_enabled
                and preferences.enable_memory_tool
                and not keeps_history_private
            )
            search_past_chats = (
                preferences.search_past_chats and not keeps_history_private
            )
            selected_models = _select_models(
                new_msg_req,
                chat_session,
                persona,
                user,
                preferences.chat_defaults,
                llm_overrides,
                litellm_additional_headers,
                db_session,
                agent_model_only=search_only,
            )
            if (
                runs_parked_model
                and parked_model is not None
                and selected_models[0][0].config.model_configuration_id
                != parked_model.model_configuration_id
            ):
                # Selection falls back to the default model when the saved one
                # is gone or its provider is no longer available to the user;
                # a parked run continues only on its own model.
                raise OnyxError(
                    OnyxErrorCode.NOT_FOUND,
                    "The model that this response ran on is no longer available",
                )
            # Each model would run the named agents again. Validate before
            # the message is saved.
            if len(selected_models) > 1 and named_agent_ids:
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    "A message that names agents runs with one model",
                )
            if asked_deep_research:
                # Validate before the user message is saved.
                if chat_session.incognito_record_mode is not None:
                    raise OnyxError(
                        OnyxErrorCode.BAD_REQUEST,
                        "Deep research is not available in incognito. Start a normal chat to use it.",
                    )
                if chat_session.project_id:
                    raise OnyxError(
                        OnyxErrorCode.BAD_REQUEST,
                        "Deep research is not supported for projects",
                    )
            # One sandbox serves one user, and anonymous visitors share one
            # user. Incognito cleanup does not reach the sandbox's files. Two
            # models must not change one session directory at once, so a
            # multi-model turn has no sandbox tools and publishes no files;
            # the web's file cards rely on it. Bots get no sandbox until they
            # have service-account sandboxes.
            # Only the chat's owner gets it: the session directory and the
            # published files belong to the owner's chat (a chat without an
            # owner, which any user can open, gets none).
            # A resumed turn has no origin, so a bot session marks it.
            bot_turn = new_msg_req.origin in (
                MessageOrigin.SLACKBOT,
                MessageOrigin.DISCORDBOT,
            ) or (resumed_response_id is not None and chat_session.onyxbot_flow)
            owned_turn = (
                selected_models[0][0].config.supports_tools
                and not user.is_anonymous
                and not search_only
                and chat_session.user_id == user.id
                and not bot_turn
                and chat_session.incognito_record_mode is None
                and len(selected_models) == 1
            )
            # Last: with `auto` it reads the node registry (cached). A resumed
            # run skips the node check, so its saved sandbox calls keep their
            # tools.
            sandbox_tools = owned_turn and (
                sandbox_tools_configured()
                if parked_response_id is not None
                else sandbox_tools_available()
            )
            if sandbox_tools:
                files_section = None
            elif not owned_turn and sandbox_tools_available():
                files_section = FILES_NEED_REGULAR_CHAT_SECTION
            else:
                files_section = FILES_NEED_ADMIN_SECTION
            # The browser tools drive the user's own Chrome (browser_extension/
            # relay.py) or the sandbox's browser. The side panel binds the chat
            # to its window. Elsewhere the chat's "Your Chrome" switch
            # (`ChatSession.use_chrome`) decides; the request's `browser` sets
            # it, and a chat's first turn takes a grant it already has or the
            # owner's default browser. Chrome needs no sandbox, and extension
            # surfaces never get the sandbox's browser. Nobody watches an
            # automation run, so it never gets the owner's Chrome.
            scheduled_run = get_run_of_chat_session(
                db_session, chat_session.id, user.id
            )
            scheduled_run_chat = scheduled_run is not None
            page_run = scheduled_run is not None and scheduled_run.page_id is not None
            tenant_id = get_current_tenant_id()
            chrome_ok = (
                owned_turn
                and not scheduled_run_chat
                and load_browser_enabled(chrome=True)
            )
            installations = (
                connected_installations(tenant_id, user.id) if chrome_ok else []
            )
            from_extension = new_msg_req.origin == MessageOrigin.CHROME_EXTENSION
            panel = new_msg_req.chrome_context if from_extension else None
            panel_presence = next(
                (
                    presence
                    for presence in installations
                    if panel and presence.installation_id == panel.installation_id
                ),
                None,
            )
            chat_title = chat_session.description or "Untitled chat"
            browser_target: BrowserTarget | None = None
            # A parked response resumes on the browser that it used
            resumed_browser = (
                parked_response_browser(db_session, parked_response_id)
                if parked_response_id is not None
                else None
            )
            # Read again: the user can turn the switch off while the turn
            # prepares.
            # Before the read: a stop after it ends a grant that this turn binds
            chrome_read_at = time.time()
            if sa_inspect(chat_session).persistent:
                db_session.refresh(chat_session, attribute_names=["use_chrome"])
            use_chrome = chat_session.use_chrome
            bound = False
            # The chat keeps its switch even on a turn without browser tools
            # (multi-model); the side panel always uses Chrome.
            # A resumed response sets nothing: it continues on its browser.
            if (
                panel is None
                and resumed_browser is None
                and not user.is_anonymous
                and chat_session.user_id == user.id
                and chat_session.incognito_record_mode is None
                and not scheduled_run_chat
                and load_browser_enabled(chrome=True)
            ):
                if new_msg_req.browser is not None:
                    use_chrome = new_msg_req.browser is BrowserTarget.CHROME
                elif use_chrome is None:
                    use_chrome = (
                        load_grant(tenant_id, chat_session.id, user.id) is not None
                        or preferences.default_browser == DefaultBrowser.CHROME
                    )
                # Saved with the turn; an unchanged value writes nothing, so it
                # cannot undo a later change
                if use_chrome != chat_session.use_chrome:
                    chat_session.use_chrome = use_chrome
                    if not request_rebuild:
                        changed_use_chrome = use_chrome
            if panel is not None and panel_presence is not None:
                if not request_rebuild:
                    bind_chat(
                        tenant_id,
                        user.id,
                        chat_session.id,
                        panel_presence,
                        chat_title=chat_title,
                        window_id=panel.window_id,
                        tab_id=panel.tab_id,
                        side_panel=True,
                    )
                    # A stop since the turn started ends the bind it just made
                    if revoked_since(
                        tenant_id, user.id, chat_session.id, chrome_read_at
                    ):
                        end_grant(tenant_id, user.id, chat_session.id, notify=True)
                browser_target = BrowserTarget.CHROME
            elif panel is not None:
                # The panel's own Chrome is not connected: no other Chrome
                # stands in for it.
                pass
            elif resumed_browser is BrowserTarget.CHROME or (
                resumed_browser is None and chrome_ok and use_chrome
            ):
                # A resumed response keeps its browser: with the switch off
                # its Chrome calls fail instead of moving to the sandbox.
                grant = load_grant(tenant_id, chat_session.id, user.id)
                if request_rebuild:
                    # A rebuild for compaction only computes the turn: it
                    # binds and ends no grant.
                    pass
                elif chrome_ok and use_chrome and grant is None and installations:
                    bound = True
                    bind_chat(
                        tenant_id,
                        user.id,
                        chat_session.id,
                        installations[0],
                        chat_title=chat_title,
                    )
                elif chrome_ok and use_chrome and grant is not None:
                    # The extension can lose its grant while Onyx keeps it
                    # (Chrome restarted, or the admin switch closed the
                    # socket): bind again, with the grant's own end.
                    grant_presence = next(
                        (
                            presence
                            for presence in installations
                            if presence.installation_id == grant.installation_id
                        ),
                        None,
                    )
                    if grant_presence is not None:
                        bound = True
                        bind_chat(
                            tenant_id,
                            user.id,
                            chat_session.id,
                            grant_presence,
                            chat_title=chat_title,
                            window_id=grant.window_id,
                            side_panel=grant.side_panel,
                            keep_expiry=True,
                        )
                # Without a connected Chrome, each call tells the agent to ask
                # the user to connect it.
                browser_target = BrowserTarget.CHROME
                # A stop while the turn prepared can come before this bind:
                # the grant from the older value ends here. A resumed response
                # keeps its Chrome target, so its calls fail without access.
                if bound and revoked_since(
                    tenant_id, user.id, chat_session.id, chrome_read_at
                ):
                    end_grant(tenant_id, user.id, chat_session.id, notify=True)
                    use_chrome = False
                    chat_session.use_chrome = False
            # Off ends the chat's access, also on a turn without browser
            # tools (multi-model).
            if (
                panel is None
                and not request_rebuild
                and resumed_browser is not BrowserTarget.CHROME
                and use_chrome is False
                and chat_session.user_id == user.id
            ):
                end_grant(tenant_id, user.id, chat_session.id, notify=True)
            sandbox_browser = (
                sandbox_tools
                and not from_extension
                and browser_tools_available(resumed=parked_response_id is not None)
                and load_browser_enabled()
            )
            if (
                browser_target is None
                and resumed_browser is not BrowserTarget.CHROME
                and sandbox_browser
            ):
                browser_target = BrowserTarget.SANDBOX
            approval_options = chat_approval_options(
                saved_tool_options(chat_session), new_msg_req.tool_options
            )
            chat_auto = approval_options is not None and approval_options.chat_auto()
            # The root agent can ask the user questions where approval
            # requests can wait: a signed-in user's saved, single-model turn.
            # Its run parks while it waits. An
            # agent host runs no root; a resumed root gets the tool when its
            # saved step declared it (restoration.py:restore_chat_agent).
            # Of the bots, only Slack shows questions. A Slack turn as the
            # anonymous user has no one to answer them, and one without a
            # thread (a slash command) has no place for a reply.
            question_tool = (
                approval_mode == ApprovalMode.INTERACTIVE
                and not search_only
                and (
                    not bot_turn
                    or (
                        new_msg_req.origin == MessageOrigin.SLACKBOT
                        and not user.is_anonymous
                        and chat_session.slack_thread_id is not None
                    )
                )
                and not agent_host
                and len(selected_models) == 1
            )
            # The scheduled task tools; only a turn with a person to ask gets
            # the create and update tools, whose calls can ask
            # (chat/execution.py). The chat of a scheduled run gets none, so a
            # run makes no tasks.
            schedule_tools = (
                not user.is_anonymous
                and not search_only
                and not agent_host
                and len(selected_models) == 1
                and not scheduled_run_chat
            )
            browser_switch = (
                question_tool
                and new_msg_req.origin in (MessageOrigin.WEBAPP, MessageOrigin.UNSET)
                and chrome_ok
                and sandbox_browser
                and (browser_target is BrowserTarget.CHROME or bool(installations))
            )
            # The connector directory functions show cards for a person to
            # act on: a signed-in user's interactive chat gets them, and so
            # does the chat of a scheduled run, whose owner connects later.
            connector_tools = (
                not user.is_anonymous
                and not search_only
                and approval_mode == ApprovalMode.INTERACTIVE
            )
            # The skill authoring tools change the user's skills: only the
            # owner's own turn gets them (as the sandbox tools), and the chat
            # of a scheduled run, which no person watches, does not. Chat
            # needs only WRITE_CHAT; the skill editor (server/features/skill/
            # api.py) needs BASIC_ACCESS from the user and the request's token,
            # and so do the tools.
            skill_authoring = (
                owned_turn
                and not scheduled_run_chat
                and has_global_permission(user, Permission.BASIC_ACCESS)
                and request_token_allows(Permission.BASIC_ACCESS)
            )
            # The turn's skills; each model run keeps those that its tools
            # can use (chat/execution.py). The pickers and mentions take only
            # the skills that every run can use.
            turn_skills = (
                []
                if search_only
                else list_chat_skills(db_session, user, with_sandbox=sandbox_tools)
            )
            chat_skills = skills_for_tools(turn_skills, ())
            # A question records its picks when it is accepted, after the
            # checks that can reject it; regeneration reuses the record.
            accepts_question = queued_turn is not None or (
                not parent_is_history
                and parent_message.message_type != MessageType.USER
            )
            # A regeneration answers the saved question again. It takes the
            # question's recorded picks, and the request can add deep research
            # for this response only.
            regenerates = (
                queued_turn is None
                and not parent_is_history
                and resumed_response_id is None
                and parent_message.message_type == MessageType.USER
            )
            picked = (
                new_msg_req.mentions
                if accepts_question
                else regenerated_research_pick(
                    new_msg_req.mentions, parent_message.mentions
                )
                if regenerates
                else []
            )
            # An incognito chat runs no research agents, and its regeneration
            # reads the question back from temporary history, which holds no
            # pick added for one response. So that pick is refused below.
            accepts_picks = accepts_question or (
                bool(picked) and chat_session.incognito_record_mode is None
            )
            picks = (
                accept_picks(
                    [picked],
                    chat_skills,
                    mentionable_integrations(
                        user,
                        persona.id,
                        [picked],
                        db_session,
                        chat_session_id=chat_session.id,
                    ),
                    user.id,
                    db_session,
                    tenant_id=get_current_tenant_id(),
                    with_sandbox=sandbox_tools,
                )[0]
                if accepts_picks
                else AcceptedPicks()
            )
            # The agents that the question names run as subagents of this
            # response. A regeneration runs them again, after the same checks;
            # a resumed response keeps its first step's calls of them.
            agent_mentions = (
                resolve_agent_mentions(
                    db_session,
                    user,
                    chat_session,
                    picked if accepts_question else parent_message.mentions,
                    key_scope,
                )
                if accepts_question
                or regenerates
                or (
                    resumed_response_id is not None
                    and parent_message.message_type == MessageType.USER
                )
                else []
            )
            # A restricted key's turn offers only search, so it runs no agents.
            if agent_mentions and search_only:
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT, "This key cannot run other agents"
                )
            if accepts_question:
                picks.mentions[0:0] = agent_mentions
            # A regeneration of a deep research question is a run of its own,
            # so it needs deep research on now, whenever the pick was saved.
            regenerates_research = regenerates and picks_deep_research(
                parent_message.mentions
            )
            if accepts_question or picked:
                require_skill_picks(picked, picks, db_session)
            elif regenerates_research:
                require_deep_research_available(db_session)
            researching = picks_deep_research(picks.mentions) or regenerates_research
            if researching and not agent_host and resumed_response_id is None:
                # The playground's deep research allowance, checked before the
                # question is saved. A queued turn's answer is reserved
                # already, so it counts and nothing is pending.
                check_usage_and_raise(
                    db_session=db_session,
                    usage_type=UsageType.DEEP_RESEARCH_RUNS,
                    tenant_id=get_current_tenant_id(),
                    pending_amount=0 if queued_turn is not None else 1,
                    user_id=limited_user_id(user),
                )
            mentions = (
                picks.mentions
                if accepts_question
                else [*parent_message.mentions, *picks.mentions]
            )
            if queued_turn is not None:
                # A queued question is saved before its checks, so that a
                # failed check answers it.
                if picks.mentions:
                    chat_history[-1].mentions = picks.mentions
                    chat_history[-1].skill_messages = picks.skill_messages
                set_response_model_names__no_commit(
                    db_session,
                    {
                        response_id: display_name
                        for response_id, (_, display_name) in zip(
                            response_ids, selected_models, strict=True
                        )
                    },
                )
                db_session.commit()
                if chat_history[-1].message_type == MessageType.USER:
                    # The saved question is counted already, so nothing is
                    # pending. Over the limit, the error answers it.
                    check_usage_and_raise(
                        db_session=db_session,
                        usage_type=UsageType.MESSAGES,
                        tenant_id=get_current_tenant_id(),
                        user_id=limited_user_id(user),
                    )
            token_counter = get_llm_token_counter(selected_models[0][0])
            if (
                queued_turn is None
                and not parent_is_history
                and resumed_response_id is None
                and parent_message.message_type != MessageType.USER
            ):
                # The playground's message allowance, checked before the
                # question is saved so a refused question leaves no row.
                check_usage_and_raise(
                    db_session=db_session,
                    usage_type=UsageType.MESSAGES,
                    tenant_id=get_current_tenant_id(),
                    pending_amount=1,
                    user_id=limited_user_id(user),
                )
                accepted_text = process_chat_query(
                    new_msg_req.message, chat_session, user, db_session
                )
                # Use one tokenizer for stored counts, including after model switches.
                user_token_count = len(get_tokenizer(None, None).encode(accepted_text))
                keeps_content = record_mode_persists_content(
                    chat_session.incognito_record_mode
                )
                refresh_admission()
                user_message = create_new_chat_message(
                    chat_session_id=chat_session.id,
                    parent_message=parent_message,
                    message=accepted_text if keeps_content else "",
                    token_count=user_token_count,
                    message_type=MessageType.USER,
                    files=(
                        new_msg_req.file_descriptors
                        if keeps_content
                        else content_free_file_descriptors(new_msg_req.file_descriptors)
                    ),
                    mentions=picks.mentions,
                    skill_messages=picks.skill_messages if keeps_content else None,
                    db_session=db_session,
                    commit=False,
                )
                # A chat that keeps content and has no name yet gets one from
                # its first question.
                auto_name = (
                    keeps_content
                    and not chat_session.description
                    and not any(
                        message.message_type == MessageType.USER
                        for message in chat_history
                    )
                )
                chat_history.append(user_message)
                # The question and its responses are saved together, so a later
                # preparation failure saves an error response that queued input
                # can follow.
                response_ids = reserve_chat_response_ids(
                    db_session=db_session,
                    chat_session_id=chat_session.id,
                    parent_message_id=user_message.id,
                    model_display_names=[name for _, name in selected_models],
                    deep_research=researching,
                )
                # A content-free question has no saved text to continue from,
                # so its failure stays a rejected send.
                if on_reserved is not None and keeps_content:
                    if new_msg_req.chat_session_id is None:
                        on_reserved(
                            CreateChatSessionID(
                                chat_session_id=chat_session.id,
                                incognito=chat_session.incognito_record_mode
                                is not None,
                            )
                        )
                    on_reserved(
                        response_id_info(
                            user_message.id,
                            [
                                ModelResponseSlot(
                                    message_id=response_id, model_name=name
                                )
                                for response_id, (_, name) in zip(
                                    response_ids, selected_models, strict=True
                                )
                            ],
                            mentions,
                        )
                    )
            elif queued_turn is None and not agent_host and resumed_response_id is None:
                # Regeneration saves no question but answers one. A refused
                # queued question stays saved, so the user may be over the
                # allowance; then no answer is made.
                check_usage_and_raise(
                    db_session=db_session,
                    usage_type=UsageType.MESSAGES,
                    tenant_id=get_current_tenant_id(),
                    user_id=limited_user_id(user),
                )
            response_parent_id = chat_history[-1].id
            user_message_id = (
                None
                if results_turn or parent_is_history or resumed_response_id is not None
                else response_parent_id
            )
            # A follow-up and its resume both take the message above them. A
            # host runs agents' own work, so it takes their message if they share one.
            host_asked_ids = {
                _asked_message_id(chat_history, run.root_response_id)
                for run in parked_agents
            }
            asked_message_id = (
                (host_asked_ids.pop() if len(host_asked_ids) == 1 else None)
                if agent_host
                else _asked_message_id(chat_history)
            )
            message_trace_id = (
                derive_trace_id(chat_session.id, str(asked_message_id))
                if asked_message_id is not None
                else None
            )
            # A regeneration continues the trace that the first answer opened:
            # a second root row with the same span ID breaks Braintrust.
            opens_message_trace = user_message_id is not None and not regenerates
            context_files = resolve_context_user_files(
                persona, chat_session.project_id, user.id, db_session
            )
            context_user_files = capture_user_file_metadata(
                [*context_files.project, *context_files.agent]
            )
            placed_chat_files = (
                place_chat_files(
                    get_chat_session_user_files(chat_session.id, db_session),
                    context_files,
                    get_chat_session_file_descriptors(chat_session.id, db_session),
                )
                if sandbox_tools
                else None
            )
            # Collect file IDs for the file reader tool *before* summary truncation so
            # that files attached to older (summarized-away) messages are still accessible
            # via the FileReaderTool.
            available_files = collect_available_file_ids(
                chat_history, context_user_files
            )
            session_files = list_session_files(
                chat_history, context_files, new_msg_req.file_descriptors
            )
            session_files_prompt = build_session_files_prompt(
                chat_session.id, session_files
            )
            memory = get_memories(user, preferences, db_session)
            if keeps_history_private:
                memory = memory.without_memories()
            project_instructions = (
                chat_session.project.instructions if chat_session.project else None
            )
            agent_instructions = (
                persona.system_prompt if persona.id != DEFAULT_PERSONA_ID else None
            )
            custom_prompt = combine_chat_instructions(
                project_instructions,
                agent_instructions,
                persona.replace_base_system_prompt,
            )
            base_system_prompt = get_default_base_system_prompt(db_session)
            # The estimate names the tools of the first model's shapes.
            tool_family = selected_models[0][0].config.tool_family
            # Reserve against the placeholder-substituted text sent to the model,
            # so long directory values cannot invalidate the reservation.
            reserved_tokens = calculate_reserved_tokens(
                db_session=db_session,
                persona_system_prompt=substitute_user_placeholders(
                    (
                        (persona.system_prompt or "")
                        if persona.replace_base_system_prompt
                        else ""
                    )
                    + (custom_prompt or "")
                    + (session_files_prompt or "")
                    + (
                        render_skills_catalog(
                            chat_skills,
                            min(
                                llm.config.max_input_tokens
                                for llm, _ in selected_models
                            ),
                            read_tool_name=SKILL_READ_SHAPES[tool_family].name,
                            called_name=str,
                        )
                        or ""
                    ),
                    memory.user_info.placeholder_values,
                ),
                token_counter=token_counter,
                tool_family=tool_family,
                sandbox_tools=sandbox_tools,
                files_section=files_section,
                browser_target=browser_target,
                files=new_msg_req.file_descriptors,
                user_memory_context=memory
                if use_memories
                else memory.without_memories(),
                base_system_prompt=base_system_prompt,
            )
            tools = get_tools(db_session)
            tool_names = {tool.id: tool.name for tool in tools}
            summary_message = find_summary_for_branch(db_session, chat_history)
            checkpoint = checkpoint_from_summary(summary_message)
            descriptors = {
                descriptor["id"]: descriptor
                for message in chat_history
                for descriptor in message.files or []
            }
            # Only user attachments enter the prompt as text; tools reach the
            # files of assistant messages, such as published files.
            text_file_ids: set[str] = {
                descriptor["id"]
                for message in chat_history
                if message.message_type == MessageType.USER
                for descriptor in message.files or []
            }
            chat_session_id = chat_session.id
            project_id = chat_session.project_id
            incognito_record_mode = chat_session.incognito_record_mode
            # Rich answers belong to the Onyx chat session, whichever Onyx
            # client sent the turn; a bot's session lives in Slack.
            renders_rich_answers = (
                not chat_session.onyxbot_flow
                and new_msg_req.origin not in OTHER_SURFACE_ORIGINS
            )
            persona_id = persona.id
            persona_prompt = PersonaPromptConfig(
                system_prompt=persona.system_prompt,
                task_prompt=persona.task_prompt,
                datetime_aware=persona.datetime_aware,
                replace_base_system_prompt=persona.replace_base_system_prompt,
            )
            tool_configuration = capture_persona_tool_configuration(persona, db_session)
            if search_only:
                tool_configuration = tool_configuration.model_copy(
                    update={
                        "tools": [
                            tool
                            for tool in tool_configuration.tools
                            if tool.in_code_tool_id == SEARCH_TOOL_ID
                        ],
                        "integration_links": [],
                    }
                )
            # A search-only turn offers no agents to call.
            delegated_agents = (
                ()
                if search_only
                else delegated_agent_definitions(
                    db_session, user, persona.id, chat_session.project_id
                )
            )
            previous_run_id = (
                next(
                    (
                        str(message.id)
                        for message in reversed(chat_history)
                        if message.message_type == MessageType.ASSISTANT
                        and message.response_status is not None
                    ),
                    None,
                )
                if record_mode_persists_content(incognito_record_mode)
                else None
            )
            captured_history = capture_chat_history(
                chat_history,
                tool_names,
                token_counter,
                checkpoint,
                turn_agent_id=persona.id,
            )
            # Each named agent gets the same conversation, labelled for it.
            mention_histories = {
                mention.persona_id: capture_chat_history(
                    chat_history,
                    tool_names,
                    token_counter,
                    checkpoint,
                    turn_agent_id=mention.persona_id,
                )
                for mention in agent_mentions
            }
            mention_task = (
                # The question as the query hooks left it.
                mention_task_text(
                    accepted_text
                    if accepts_question and accepted_text is not None
                    else parent_message.message,
                    agent_mentions,
                    # No answer before the question: a new chat's first message.
                    starts_chat=not any(
                        message.message_type == MessageType.ASSISTANT
                        for message in chat_history
                    ),
                )
                if agent_mentions
                else ""
            )
            if regenerates and picks.skill_messages:
                # The added pick belongs to this response, not to the saved
                # question, so only the captured history holds its message.
                captured_history[-1].skill_messages = [
                    *captured_history[-1].skill_messages,
                    *mention_messages(
                        f"chat:{response_parent_id}",
                        picks.mentions,
                        picks.skill_messages,
                    ),
                ]
            if accepted_text is not None and not record_mode_persists_content(
                incognito_record_mode
            ):
                captured_history[-1].skill_messages = mention_messages(
                    f"chat:{response_parent_id}", picks.mentions, picks.skill_messages
                )
                descriptors.update(
                    {
                        descriptor["id"]: descriptor
                        for descriptor in new_msg_req.file_descriptors
                    }
                )
            file_inputs = prepare_chat_file_inputs(
                list(descriptors.values()), db_session
            )
            reasoning_effort = (
                chat_session.reasoning_effort_override or ReasoningEffort.AUTO
            )
        # File loading can be slow; release the preparation DB session first.
        refresh_admission()
        # Temporary history already owns earlier attachment text. Only new inputs need extraction.
        if not record_mode_persists_content(incognito_record_mode):
            text_file_ids = (
                {descriptor["id"] for descriptor in new_msg_req.file_descriptors}
                if accepted_text is not None
                else set()
            )
        loaded_files = load_chat_files(file_inputs, text_file_ids=text_file_ids)
        chat_files_for_tools = convert_loaded_files_to_chat_files(loaded_files)
        history = convert_chat_history(
            chat_history=captured_history,
            files=loaded_files,
            vm_paths={}
            if placed_chat_files is None
            else placed_chat_files.upload_paths,
        )
        mention_runs = tuple(
            MentionedAgentRun(
                persona_id=mention.persona_id,
                name=mention.name,
                task=mention_task,
                messages=thread_before_question(
                    mention_histories[mention.persona_id],
                    loaded_files,
                    {} if placed_chat_files is None else placed_chat_files.upload_paths,
                ),
            )
            for mention in agent_mentions
        )
        if not any(
            tool.in_code_tool_id == FILE_READER_TOOL_ID
            for tool in tool_configuration.tools
        ):
            history.all_injected_file_metadata = {}
        history_store: RedisChatHistoryStore | None = None
        if not record_mode_persists_content(incognito_record_mode):
            refresh_admission()
            history_store = RedisChatHistoryStore(
                message_id=response_parent_id,
                chat_session_id=chat_session_id,
                admission=admission,
            )
            history, previous_run_id, checkpoint = history_store.prepare_messages(
                history, accepted_text
            )
        # A rebuild's whole conversation is history, as the next turn reads it.
        input_start = len(history.messages) if request_rebuild else history.input_start
        refresh_admission()
        extracted_files = extract_context_files(
            user_files=context_user_files,
            llm_max_context_window=min(
                llm.config.max_input_tokens for llm, _ in selected_models
            ),
            reserved_token_count=reserved_tokens
            + sum(
                prompt_metadata(message).token_count or 0
                for message in history.messages[input_start:]
                if is_input_context(message)
            ),
        )
        refresh_admission()
        search_params = determine_search_params(
            persona_id, project_id, extracted_files, code_mode=CODE_MODE_ENABLED
        )
        preferred_tool = (
            new_msg_req.tool_options.preferred if new_msg_req.tool_options else None
        )
        if (
            search_params.search_usage == SearchToolUsage.DISABLED
            and isinstance(preferred_tool, CapabilityEntry)
            and (
                new_msg_req.tool_options is None
                or new_msg_req.tool_options.allows_tool(preferred_tool.tool_id)
            )
            and any(
                tool.id == preferred_tool.tool_id
                and tool.in_code_tool_id == SEARCH_TOOL_ID
                and tool.enabled
                for tool in tool_configuration.tools
            )
        ):
            preferred_tool = None
        # Temporary history is saved after the work that can reject the turn.
        if history_store is not None:
            refresh_admission()
            history_store.save_user_messages(history)
            if incognito_session_ended(chat_session_id):
                raise RuntimeError("Incognito session ended")
        refresh_admission()
        # Reserve assistant message IDs so each model response has a saved identity.
        with get_session_with_current_tenant() as db_session:
            regeneration = not response_ids
            if regeneration:
                if headers_changed:
                    save_chat_session_argument_headers__no_commit(
                        db_session, chat_session_id, headers_to_save
                    )
                response_ids = reserve_chat_response_ids(
                    db_session=db_session,
                    chat_session_id=chat_session_id,
                    parent_message_id=response_parent_id,
                    model_display_names=[name for _, name in selected_models],
                    deep_research=researching,
                )
            if changed_use_chrome is not None:
                tenant_id = get_current_tenant_id()
                if regeneration:
                    # A regeneration saved nothing before
                    set_chat_session_use_chrome(
                        db_session, chat_session_id, user.id, changed_use_chrome
                    )
                # Checked after the turn's own save of "on": a stop since the
                # turn read the switch wins, also one that came between the
                # save and this check, and a later stop saves "off" last. Off
                # needs no check: the turn's own grant end is no stop.
                if changed_use_chrome and revoked_since(
                    tenant_id, user.id, chat_session_id, chrome_read_at
                ):
                    set_chat_session_use_chrome(
                        db_session, chat_session_id, user.id, False
                    )
                    end_grant(tenant_id, user.id, chat_session_id, notify=True)
        models = [
            ReservedChatResponse(llm=llm, display_name=name, message_id=message_id)
            for (llm, name), message_id in zip(
                selected_models, response_ids, strict=True
            )
        ]
        is_multi = bool(llm_overrides)
        hosted_pages = sandbox_tools and load_hosted_pages_enabled()
        return ChatTurnSetup(
            new_msg_req=new_msg_req,
            chat_session_id=chat_session_id,
            chat_session_project_id=project_id,
            incognito_record_mode=incognito_record_mode,
            persona_id=persona_id,
            persona=persona_prompt,
            base_system_prompt=base_system_prompt,
            tool_configuration=tool_configuration,
            sandbox_tools=sandbox_tools,
            files_section=files_section,
            browser_target=browser_target,
            browser_switch=browser_switch,
            host_page=hosted_pages and not page_run,
            publish_page=hosted_pages and page_run,
            chat_auto=chat_auto,
            vm_chat_files=[] if placed_chat_files is None else placed_chat_files.files,
            copy_vm_chat_files=placed_chat_files is not None,
            question_tool=question_tool,
            schedule_tools=schedule_tools,
            renders_rich_answers=renders_rich_answers,
            connector_tools=connector_tools,
            checkpoint=checkpoint,
            user_message_id=user_message_id,
            trace_id=message_trace_id if opens_message_trace else None,
            root_trace_id=None if opens_message_trace else message_trace_id,
            auto_name=auto_name,
            mentions=mentions,
            user_identity=LLMUserIdentity(
                user_id="anonymous_user"
                if user.is_anonymous
                else user.email or str(user.id),
                session_id=str(chat_session_id),
            ),
            responses=models,
            messages=history.messages[:input_start],
            input_messages=history.messages[input_start:],
            previous_run_id=previous_run_id,
            additional_context=additional_context or new_msg_req.additional_context,
            extracted_context_files=extracted_files,
            stream_id=stream_id
            if stream_id is not None
            else response_parent_id
            if is_multi
            else models[0].message_id,
            reasoning_effort=reasoning_effort,
            search_params=search_params,
            all_injected_file_metadata=history.all_injected_file_metadata,
            available_files=available_files,
            preferred_tool=preferred_tool,
            preferred_tool_saved=server_started and saved_options is not None,
            chat_files_for_tools=chat_files_for_tools,
            custom_agent_prompt=custom_prompt,
            session_files_prompt=session_files_prompt,
            session_files=session_files,
            user_memory_context=memory,
            use_memories=use_memories,
            enable_memory_tool=enable_memory_tool,
            search_past_chats=search_past_chats,
            search_only=search_only,
            chat_skills=turn_skills,
            skill_authoring=skill_authoring,
            delegated_agents=delegated_agents,
            agent_mentions=mention_runs,
            mentions_only=bool(mention_runs)
            and mention_task in (MENTION_ONLY_TASK, MENTION_ONLY_FIRST_TASK)
            and not (
                new_msg_req.file_descriptors
                if accepts_question
                else parent_message.files
            ),
            can_delegate=not search_only
            and chat_can_delegate(persona.id, chat_session.project_id),
            agent_definitions=built_in_agent_definitions(
                skill.built_in_skill_id
                for skill in chat_skills
                if skill.built_in_skill_id is not None
            ),
            cache=get_cache_backend(),
            admission=admission,
            slack_context=slack_context,
            litellm_additional_headers=litellm_additional_headers,
            custom_tool_additional_headers=custom_tool_additional_headers,
            mcp_headers=mcp_headers,
            argument_headers=argument_headers,
            approval_mode=approval_mode,
            resumed_response_id=resumed_response_id,
            request_rebuild=request_rebuild,
        )
    except BaseException as error:
        try:
            # A suspended response keeps its saved state for another attempt.
            # A refusal is the saved answer, so its sentence is what is kept.
            if response_ids and resumed_response_id is None:
                # A refusal's detail is written for the user, so the response
                # shows it where a direct send would return it.
                failure_message = (
                    error.detail
                    if isinstance(error, OnyxError)
                    else START_FAILED_MESSAGE
                )
                with get_session_with_current_tenant() as db_session:
                    for response_id in response_ids:
                        fail_response_start__no_commit(
                            db_session, response_id, failure_message
                        )
                    db_session.commit()
        except Exception:
            logger.exception("Could not save chat preparation failure")
        finally:
            admission.release()
        raise


def read_repaired_chat_inbox(chat_session_id: UUID, cache: CacheBackend) -> ChatInbox:
    """Read the inbox after saving running responses that lost their owner.

    An ownerless response never finishes, so the agent waiting for it would not
    wake, and a running root response would block the queue.
    """
    with get_session_with_current_tenant() as db_session:
        inbox = read_chat_inbox(db_session, chat_session_id)
    if interrupt_ownerless_responses(
        cache, get_current_tenant_id(), inbox.unfinished_response_ids
    ):
        with get_session_with_current_tenant() as db_session:
            inbox = read_chat_inbox(db_session, chat_session_id)
    return inbox


def dispatch_pending_chat_messages(
    chat_session_id: UUID,
    user_id: UUID,
    litellm_additional_headers: dict[str, str] | None = None,
    custom_tool_additional_headers: dict[str, str] | None = None,
    *,
    mcp_headers: dict[str, str] | None = None,
    decided_response_id: int | None = None,
    admission: ChatTurnAdmission | None = None,
    retry_resume: bool = False,
    resume_retries: int = 0,
    timezone: str = "UTC",
) -> None:
    """Start the chat's next queued work through chat admission.

    A parked root response whose waits all ended continues first, on any
    branch. Admission runs one turn at a time, so the parked responses of a
    multi-model turn continue one after another: each turn's release
    dispatches the next. A decision passes its response as
    `decided_response_id`: that response continues first, and its turn
    publishes its stream ID before this returns, so the decision can name it;
    its admission claim, not an earlier processing check, decides whether a
    turn that is still ending starts it instead. Other callers start work on
    a thread. A turn or agent host that ends while a parked root response can
    continue hands its `admission` over, so the chat never shows idle in
    between.

    A resume whose start fails for a moment (`RETRYABLE_RESUME_ERRORS`) asks
    for `retry_resume`: the dispatch then runs after the next of
    `RESUME_RETRY_DELAYS_S`, and `resume_retries` counts the retries in a row.
    After the last one, the response waits for a later dispatch, such as a
    status read's.

    Then the selected branch's next root turn starts. Otherwise, parked agent
    runs whose waits ended and idle agents' work start in an agent host when
    no running child keeps a run store scanning; the host serves the selected
    branch, or the branch of a parked run. Started work, and the work that it dispatches when it ends, uses the
    pass-through headers of the request that led to it, such as a decision's
    `mcp_headers`. Work that a status read starts has none.

    A queued turn uses `timezone`, the time zone of the turn that ends and
    dispatches it. A resumed response uses the zone saved with it. Work that
    another caller starts, such as a status read or a message submitted to
    an idle chat, uses UTC: the server keeps no zone after a response ends.
    """
    # Released here unless a thread that starts the work takes it over.
    handed = admission
    try:
        if retry_resume:
            if resume_retries >= len(RESUME_RETRY_DELAYS_S):
                logger.warning("A parked response could not continue; retries ended")
                return
            retry = partial(
                dispatch_pending_chat_messages,
                chat_session_id,
                user_id,
                litellm_additional_headers,
                custom_tool_additional_headers,
                mcp_headers=mcp_headers,
                resume_retries=resume_retries + 1,
            )

            def start_retry() -> None:
                # The shared timer thread only starts the dispatch, which reads.
                start_thread_future(retry, name="chat-resume-retry")

            call_later(RESUME_RETRY_DELAYS_S[resume_retries], start_retry)
            return
        cache = get_cache_backend(operation_timeout_s=ADMISSION_CACHE_TIMEOUT_S)
        if (
            admission is None
            and decided_response_id is None
            and is_chat_session_processing(chat_session_id, cache)
        ):
            return
        inbox = read_repaired_chat_inbox(chat_session_id, cache)
        resumable = min(
            (run.response_id for run in inbox.resumable_runs if run.is_root),
            key=lambda response_id: response_id != decided_response_id,
            default=None,
        )
        parked_agents = [run for run in inbox.resumable_runs if not run.is_root]
        queued_turn = inbox.next_turn
        if (
            resumable is None
            and queued_turn is None
            and not (
                (inbox.child_work or parked_agents) and not inbox.running_response_ids
            )
        ):
            return
        on_selected_branch = bool(
            inbox.child_work
            or not parked_agents
            or {run.root_response_id for run in parked_agents}
            & set(inbox.branch.message_ids)
        )
        host_response_id = (
            inbox.selected_response_id
            if on_selected_branch
            else parked_agents[0].root_response_id
        )
        host_roots = (
            set(inbox.branch.message_ids)
            if on_selected_branch
            else {parked_agents[0].root_response_id}
        )
        hosted_agents = [
            run for run in parked_agents if run.root_response_id in host_roots
        ]

        def start_pending_work() -> None:
            # Released unless a preparation takes it over.
            unused = admission
            trace_token = Scope.set_current_trace(None)
            span_token = Scope.set_current_span(None)
            try:
                with get_session_with_current_tenant() as db_session:
                    user = fetch_user_by_id(db_session, user_id)
                if user is None or not user.is_active:
                    logger.info("Queued chat work has no active owner")
                    return
                dispatch = partial(
                    dispatch_pending_chat_messages,
                    chat_session_id,
                    user_id,
                    litellm_additional_headers,
                    custom_tool_additional_headers,
                    mcp_headers=mcp_headers,
                    # A resume that fails again retries after a longer delay.
                    resume_retries=resume_retries if resumable is not None else 0,
                )
                if resumable is not None:
                    if not has_global_permission(user, Permission.WRITE_CHAT):
                        logger.info("A suspended response waits for write access")
                        return
                    unused = None
                    try:
                        setup = prepare_chat_turn(
                            new_msg_req=SendMessageRequest(
                                message="",
                                chat_session_id=chat_session_id,
                                parent_message_id=resumable,
                                accepts_follow_ups=True,
                            ),
                            user=user,
                            llm_overrides=None,
                            litellm_additional_headers=litellm_additional_headers,
                            custom_tool_additional_headers=custom_tool_additional_headers,
                            mcp_headers=mcp_headers,
                            resumed_response_id=resumable,
                            handed_admission=admission,
                        )
                    except Exception as error:
                        # Storage failed for a moment: the resume retries after
                        # a backoff. Another turn holds the chat, which hands
                        # it over when it ends, or the owner's budget is
                        # spent: a later dispatch tries again. Otherwise it
                        # cannot continue, for example because its model or
                        # agent is gone.
                        if isinstance(error, RETRYABLE_RESUME_ERRORS):
                            dispatch(retry_resume=True)
                        elif not (
                            isinstance(error, OnyxError)
                            and error.error_code
                            in (OnyxErrorCode.CONFLICT, OnyxErrorCode.RATE_LIMITED)
                        ):
                            fail_suspended_response(
                                cache,
                                get_current_tenant_id(),
                                resumable,
                                resume_failure(error),
                            )
                        raise
                    start_chat_turn(
                        setup, user, dispatch_pending_messages=dispatch
                    ).close()
                    return
                if queued_turn is None:
                    if not has_global_permission(user, Permission.WRITE_CHAT):
                        logger.info("Agent work waits for its owner's write access")
                        return
                    host_run = hosted_agents[0] if hosted_agents else None
                    unused = None
                    try:
                        host_setup = prepare_chat_turn(
                            new_msg_req=SendMessageRequest(
                                message="",
                                chat_session_id=chat_session_id,
                                parent_message_id=host_response_id,
                            ),
                            user=user,
                            llm_overrides=None,
                            litellm_additional_headers=litellm_additional_headers,
                            custom_tool_additional_headers=custom_tool_additional_headers,
                            mcp_headers=mcp_headers,
                            agent_host=True,
                            parked_agents=hosted_agents,
                            handed_admission=admission,
                        )
                    except Exception as error:
                        if isinstance(error, RETRYABLE_RESUME_ERRORS) or (
                            isinstance(error, OnyxError)
                            and error.error_code is OnyxErrorCode.CONFLICT
                        ):
                            raise
                        # Like a queued turn's error response, failed runs keep
                        # the work from retrying on every poll; their results
                        # reach the agents that sent it.
                        with get_session_with_current_tenant() as db_session:
                            for work in inbox.child_work:
                                fail_inbox_start__no_commit(
                                    db_session,
                                    inbox.branch,
                                    work.agent_id,
                                    work.message.id if work.message else None,
                                    error.detail
                                    if isinstance(error, OnyxError)
                                    else START_FAILED_MESSAGE,
                                )
                            db_session.commit()
                        if (
                            isinstance(error, OnyxError)
                            and error.error_code is OnyxErrorCode.RATE_LIMITED
                        ):
                            # The decided agents stay parked: a later dispatch,
                            # such as a release's or a status read's, resumes
                            # them once the limit allows.
                            return
                        # The parked agents saved with the settings that the host
                        # tried end, as a root response that cannot continue
                        # does; others wait for a host with their own settings.
                        if host_run is not None:
                            for run in hosted_agents:
                                if run.matches_host_settings(
                                    model_configuration_id=host_run.model_configuration_id,
                                    temperature=host_run.temperature,
                                    tool_options=host_run.tool_options,
                                ):
                                    fail_suspended_response(
                                        cache,
                                        get_current_tenant_id(),
                                        run.response_id,
                                        resume_failure(error),
                                    )
                        raise
                    host_agent_work(host_setup, user, dispatch)
                    return
                unused = None
                setup = prepare_chat_turn(
                    new_msg_req=SendMessageRequest(
                        message=queued_turn.message.message
                        if queued_turn.message is not None
                        else "",
                        chat_session_id=chat_session_id,
                        parent_message_id=queued_turn.parent_response_id,
                        deep_research=queued_turn.message is not None
                        and queued_turn.message.deep_research,
                        llm_override=queued_turn.message.llm_override
                        if queued_turn.message is not None
                        else None,
                        mentions=queued_turn.message.mentions
                        if queued_turn.message is not None
                        else [],
                        timezone=timezone,
                        # Turns the server starts deliver their follow-ups through
                        # the chat, so they offer agent tools. The pending route
                        # does not check the client's `accepts_follow_ups`.
                        accepts_follow_ups=True,
                    ),
                    user=user,
                    llm_overrides=None,
                    litellm_additional_headers=litellm_additional_headers,
                    custom_tool_additional_headers=custom_tool_additional_headers,
                    queued_turn=queued_turn,
                    handed_admission=admission,
                )
                stream = start_chat_turn(
                    setup, user, dispatch_pending_messages=dispatch
                )
                # Delivery and persistence continue without a browser reader.
                stream.close()
            except OnyxError as error:
                if error.error_code is OnyxErrorCode.CONFLICT:
                    logger.debug("Queued chat work was claimed elsewhere")
                else:
                    log_onyx_error(error)
            except Exception:
                logger.exception("Could not start queued chat work")
            finally:
                try:
                    if unused is not None:
                        unused.release()
                except Exception:
                    logger.exception("Could not release a handed-over chat admission")
                Scope.reset_current_span(span_token)
                Scope.reset_current_trace(trace_token)

        if resumable is not None and decided_response_id is not None:
            handed = None
            start_pending_work()
            return
        chat_turn_work.started()
        try:
            worker = start_thread_future(
                start_pending_work, name="chat-queued-message", daemon=False
            )
        except BaseException:
            chat_turn_work.finished()
            raise
        handed = None
        worker.add_done_callback(lambda _future: chat_turn_work.finished())
    except Exception:
        logger.exception("Could not dispatch queued chat input")
    finally:
        if handed is not None:
            try:
                handed.release()
            except Exception:
                logger.exception("Could not release a handed-over chat admission")


def streaming_error_as_onyx(error: StreamingError) -> OnyxError:
    """A preparation failure as an HTTP status for callers that read one response."""
    return OnyxError(
        OnyxErrorCode.for_code(error.error_code),
        error.error,
        extra=error.details,
    )


def _stream_chat_turn(
    new_msg_req: SendMessageRequest,
    user: User,
    llm_overrides: list[LLMOverride] | None = None,
    litellm_additional_headers: dict[str, str] | None = None,
    custom_tool_additional_headers: dict[str, str] | None = None,
    mcp_headers: dict[str, str] | None = None,
    request_headers: Mapping[str, str] | None = None,
    additional_context: str | None = None,
    slack_context: SlackContext | None = None,
    response_future: Future[ChatResponseOutcome] | None = None,
    query_observation: QueryObservation | None = None,
    approval_mode: ApprovalMode = ApprovalMode.INTERACTIVE,
) -> AnswerStream:
    """Prepare one request, then read its independently owned agent stream.

    When the turn ends, it starts the chat's queued work, such as a response
    whose approvals were decided while it handed off.
    """
    setup: ChatTurnSetup | None = None
    stream: ChatStream | None = None
    saved_turn_packets: list[
        CreateChatSessionID | MessageResponseIDInfo | MultiModelMessageResponseIDInfo
    ] = []
    try:
        setup = prepare_chat_turn(
            new_msg_req=new_msg_req,
            user=user,
            llm_overrides=llm_overrides,
            litellm_additional_headers=litellm_additional_headers,
            custom_tool_additional_headers=custom_tool_additional_headers,
            mcp_headers=mcp_headers,
            request_headers=request_headers,
            slack_context=slack_context,
            additional_context=additional_context,
            approval_mode=approval_mode,
            on_reserved=saved_turn_packets.append,
        )
        stream = start_chat_turn(
            setup,
            user,
            response_future,
            query_observation=query_observation,
            dispatch_pending_messages=partial(
                dispatch_pending_chat_messages,
                setup.chat_session_id,
                user.id,
                litellm_additional_headers,
                custom_tool_additional_headers,
                mcp_headers=mcp_headers,
            )
            if setup.incognito_record_mode is None
            else None,
        )
        yield from stream
    except Exception as error:
        if isinstance(error, OnyxError):
            if error.error_code is not OnyxErrorCode.QUERY_REJECTED:
                log_onyx_error(error)
        else:
            logger.exception("Chat request failed")
        streaming_error = chat_error(error, setup.responses[0].llm if setup else None)
        if stream is None and saved_turn_packets:
            if setup is not None:
                # Preparation records its own failure; a failed start does not.
                with get_session_with_current_tenant() as db_session:
                    for response in setup.responses:
                        fail_response_start__no_commit(db_session, response.message_id)
                    db_session.commit()
            yield from saved_turn_packets
            if response_future is not None and not response_future.done():
                response_future.set_exception(streaming_error_as_onyx(streaming_error))
        yield streaming_error
    finally:
        if stream is not None:
            stream.close()


@log_generator_function_time()
@telemetry_chat
def handle_stream_message_objects(
    new_msg_req: SendMessageRequest,
    user: User,
    litellm_additional_headers: dict[str, str] | None = None,
    custom_tool_additional_headers: dict[str, str] | None = None,
    mcp_headers: dict[str, str] | None = None,
    request_headers: Mapping[str, str] | None = None,
    additional_context: str | None = None,
    slack_context: SlackContext | None = None,
    response_future: Future[ChatResponseOutcome] | None = None,
    query_observation: QueryObservation | None = None,
    approval_mode: ApprovalMode = ApprovalMode.INTERACTIVE,
) -> AnswerStream:
    """Single-model streaming entrypoint. For multi-model comparison, use ``handle_multi_model_stream``.

    Emits one fleet ``query`` record when server execution ends, including after
    client disconnects. Callers pass ``new_msg_req`` as a keyword argument
    so the record names the request channel.
    """
    yield from _stream_chat_turn(
        new_msg_req=new_msg_req,
        user=user,
        llm_overrides=None,
        litellm_additional_headers=litellm_additional_headers,
        custom_tool_additional_headers=custom_tool_additional_headers,
        mcp_headers=mcp_headers,
        request_headers=request_headers,
        additional_context=additional_context,
        slack_context=slack_context,
        response_future=response_future,
        query_observation=query_observation,
        approval_mode=approval_mode,
    )


@log_generator_function_time()
@telemetry_chat
def handle_multi_model_stream(
    new_msg_req: SendMessageRequest,
    user: User,
    llm_overrides: list[LLMOverride],
    litellm_additional_headers: dict[str, str] | None = None,
    custom_tool_additional_headers: dict[str, str] | None = None,
    mcp_headers: dict[str, str] | None = None,
    request_headers: Mapping[str, str] | None = None,
    query_observation: QueryObservation | None = None,
    approval_mode: ApprovalMode = ApprovalMode.INTERACTIVE,
) -> AnswerStream:
    """Stream independent responses from two or three selected models."""
    n_models = len(llm_overrides)
    if n_models < 2 or n_models > 3:
        yield StreamingError(
            error="Multi-model requires 2-3 overrides, got %d" % n_models,
            error_code="VALIDATION_ERROR",
            is_retryable=False,
        )
        return
    if new_msg_req.deep_research:
        yield StreamingError(
            error="Multi-model is not supported with deep research",
            error_code="VALIDATION_ERROR",
            is_retryable=False,
        )
        return
    yield from _stream_chat_turn(
        new_msg_req=new_msg_req,
        user=user,
        llm_overrides=llm_overrides,
        query_observation=query_observation,
        litellm_additional_headers=litellm_additional_headers,
        custom_tool_additional_headers=custom_tool_additional_headers,
        mcp_headers=mcp_headers,
        request_headers=request_headers,
        approval_mode=approval_mode,
    )


_CITATION_LINK_START_PATTERN = re.compile(r"\s*\[\[\d+\]\]\(")


def _find_markdown_link_end(text: str, destination_start: int) -> int | None:
    depth = 0
    i = destination_start

    while i < len(text):
        curr = text[i]
        if curr == "\\":
            i += 2
            continue

        if curr == "(":
            depth += 1
        elif curr == ")":
            if depth == 0:
                return i
            depth -= 1

        i += 1

    return None


def remove_answer_citations(answer: str) -> str:
    stripped_parts: list[str] = []
    cursor = 0

    while match := _CITATION_LINK_START_PATTERN.search(answer, cursor):
        stripped_parts.append(answer[cursor : match.start()])
        link_end = _find_markdown_link_end(answer, match.end())
        if link_end is None:
            stripped_parts.append(answer[match.start() :])
            return "".join(stripped_parts)

        cursor = link_end + 1

    stripped_parts.append(answer[cursor:])
    return "".join(stripped_parts)


@log_function_time()
def gather_stream_full(
    packets: AnswerStream,
    response_future: Future[ChatResponseOutcome],
) -> ChatFullResponse:
    """Read delivery metadata and project accepted execution content.

    A response that stops because tool calls wait for the user returns the
    approval requests that still wait in `pending_tool_approvals`, and the
    questions in `pending_tool_questions`.
    """
    error: StreamingError | None = None
    message_id: int | None = None
    chat_session_id: UUID | None = None
    incognito = False
    # Requests read from the stream, by ID; resolved ones are removed.
    waiting: dict[str, ToolApprovalRequest] = {}
    asking: dict[str, ToolQuestionRequest] = {}
    awaiting_user = False

    for packet in packets:
        if isinstance(packet, StreamingError):
            error = packet
        elif isinstance(packet, MessageResponseIDInfo):
            message_id = packet.reserved_assistant_message_id
        elif isinstance(packet, CreateChatSessionID):
            chat_session_id = packet.chat_session_id
            incognito = packet.incognito
        elif isinstance(packet, Packet):
            if isinstance(packet.obj, ToolApprovalRequest):
                waiting[packet.obj.approval_id] = packet.obj
            elif isinstance(packet.obj, ToolApprovalResolved):
                waiting.pop(packet.obj.approval_id, None)
            elif isinstance(packet.obj, ToolQuestionRequest):
                asking[packet.obj.question_request_id] = packet.obj
            elif isinstance(packet.obj, ToolQuestionResolved):
                asking.pop(packet.obj.question_request_id, None)
            elif isinstance(packet.obj, OverallStop):
                awaiting_user = packet.obj.stop_reason == AWAITING_USER

    if message_id is None:
        if error is not None:
            # The turn failed before it reserved a message; surface the
            # original error as an HTTP status instead of a 500.
            raise streaming_error_as_onyx(error)
        raise ValueError("Message ID is required")

    outcome = response_future.result(timeout=CHAT_RESPONSE_WAIT_TIMEOUT_S)
    snapshot = outcome.response
    # The saved text: the named agents' answers, under their names, before
    # the response's own text.
    final_answer = with_mention_answers(snapshot, response_id=message_id).answer or ""

    reasoning = snapshot.reasoning

    tool_call_responses = [
        ToolCallResponse(
            tool_name=tc.tool_name,
            tool_arguments=tc.tool_call_arguments,
            tool_result=tc.tool_call_response,
            search_docs=tc.search_docs,
            generated_images=tc.generated_images,
            published_files=tc.published_files,
            pre_reasoning=tc.reasoning_tokens,
        )
        for tc in snapshot.tool_calls
    ]

    return ChatFullResponse(
        answer=final_answer,
        answer_citationless=remove_answer_citations(final_answer),
        pre_answer_reasoning=reasoning,
        tool_calls=tool_call_responses,
        top_documents=snapshot.top_documents,
        citation_info=snapshot.citation_info,
        message_id=message_id,
        chat_session_id=chat_session_id,
        incognito=incognito,
        error_msg=outcome.error or (error.error if error else None),
        pending_tool_approvals=list(waiting.values()) if awaiting_user else [],
        pending_tool_questions=list(asking.values()) if awaiting_user else [],
    )


def run_chat_turn(
    new_msg_req: SendMessageRequest,
    user: User,
    litellm_additional_headers: dict[str, str] | None = None,
    custom_tool_additional_headers: dict[str, str] | None = None,
    mcp_headers: dict[str, str] | None = None,
    request_headers: Mapping[str, str] | None = None,
    additional_context: str | None = None,
    slack_context: SlackContext | None = None,
    approval_mode: ApprovalMode = ApprovalMode.INTERACTIVE,
) -> ChatFullResponse:
    """Run one chat turn for in-process, non-streaming callers, to completion
    or until tool calls wait for the user.

    These callers read one response, so the turn offers no agent tools, and
    a VM command's app request that asks is refused, not held for a card.
    """
    response_future = Future[ChatResponseOutcome]()
    packets = handle_stream_message_objects(
        new_msg_req=new_msg_req.model_copy(
            update={"accepts_follow_ups": False, "stream": False}
        ),
        user=user,
        litellm_additional_headers=litellm_additional_headers,
        custom_tool_additional_headers=custom_tool_additional_headers,
        mcp_headers=mcp_headers,
        request_headers=request_headers,
        additional_context=additional_context,
        slack_context=slack_context,
        response_future=response_future,
        approval_mode=approval_mode,
    )
    return gather_stream_full(packets, response_future)
