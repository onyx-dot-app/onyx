"""Run chat turns independently of browser connections."""

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Any, Protocol
from uuid import UUID

from onyx.agents.agent_coordination import AgentCoordinator, RunStore
from onyx.agents.concurrency import WorkTracker
from onyx.agents.models import (
    AgentInfo,
    AgentState,
    RunFailure,
    RunFailureKind,
    RunState,
    RunStatus,
    cancellation_failure,
)
from onyx.agents.runtime import Agent, Run, RunFailed
from onyx.browser_extension.relay import ChromeBrowser
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheLockLostError
from onyx.chat.agent import (
    ChatFeature,
    build_chat_agent,
    chat_agent_types,
    chat_subagent_factory,
    mentioned_agents_tool,
)
from onyx.chat.auto_approval import AUTO_APPROVAL_TIMEOUT_S
from onyx.chat.cache_expiry import schedule_compaction_before_expiry
from onyx.chat.chat_processing_checker import (
    PROCESSING_REFRESH_INTERVAL_S,
    ChatTurnAdmission,
)
from onyx.chat.connections import ChatConnections
from onyx.chat.delegation import (
    DelegateBuilder,
    delegate_slot_wait_check,
    delegated_child_setup,
)
from onyx.chat.emitter import Emitter
from onyx.chat.errors import chat_error
from onyx.chat.files import session_files_fit_in_prompt
from onyx.chat.history_store import get_chat_history_store
from onyx.chat.incognito import incognito_llm_request_policy
from onyx.chat.incognito_context import incognito_session_ended
from onyx.chat.models import (
    ChatResponseOutcome,
    ChatSessionNameInfo,
    ChatTurnSetup,
    CreateChatSessionID,
    DelegatedChild,
)
from onyx.chat.persistence import ChatResponsePersistence
from onyx.chat.plugin_hook_events import run_turn_start_hooks
from onyx.chat.presentation import ResponsePresenter, overall_stop
from onyx.chat.prompt_utils import callable_tools
from onyx.chat.restoration import restore_chat_agent, restore_subagent
from onyx.chat.run_store import (
    RETRYABLE_RESUME_ERRORS,
    ChatRunStore,
    cancel_parked_response,
    fail_suspended_response,
    resume_failure,
)
from onyx.chat.session_model import allows_external_processing
from onyx.chat.session_naming import name_new_chat_session
from onyx.chat.stop_signal_checker import clear_stop, is_stop_requested
from onyx.chat.stream_buffer import ChatDelivery, ChatStream, StreamBufferWriter
from onyx.chat.tool_approvals import StorelessAutoApprovals
from onyx.configs.chat_configs import (
    CHAT_EXECUTION_TIMEOUT_S,
    CODE_MODE_ENABLED,
    MAX_LLM_CYCLES,
)
from onyx.configs.constants import DEFAULT_PERSONA_ID, DocumentSource
from onyx.db.chat_checkpoint import chat_has_checkpoint, resumable_parked_runs
from onyx.db.chat_inputs import has_unread_agent_result, pause_chat_queue__no_commit
from onyx.db.chat_response import read_suspended_response_replay
from onyx.db.chat_subagents import delegated_owners, load_chat_branch
from onyx.db.engine.sql_engine import (
    get_session_with_current_tenant,
    get_session_with_tenant,
)
from onyx.db.enums import record_mode_persists_content
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import ApprovalMode
from onyx.llm.cancellation import (
    AgentCancelled,
    CancellationSignal,
    cancellation_scope,
    check_cancelled,
)
from onyx.llm.factory import (
    get_auto_approval_client,
    get_search_selection_llm,
)
from onyx.llm.interfaces import LLM
from onyx.server.query_and_chat.models import (
    ModelResponseSlot,
    response_id_info,
)
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    OverallStop,
    Packet,
    ReplayEnd,
    StreamingError,
    ToolApprovalResolved,
    ToolQuestionResolved,
)
from onyx.server.settings.store import load_settings
from onyx.skills.built_in import skills_for_tools
from onyx.skills.hook_runtime import (
    active_plugin_hooks,
    plugin_servers,
    tool_presets,
)
from onyx.skills.models import PluginServers
from onyx.tools.constants import INTERNAL_SEARCH_TOOL_NAME
from onyx.tools.interface import Tool
from onyx.tools.models import ToolOptions
from onyx.tools.plugin_hooks import (
    POST_TOOL_USE,
    PRE_TOOL_USE,
    TOOL_EVENTS,
    ToolPostToolUse,
    ToolPreToolUse,
    TurnPluginHooks,
    claude_input_fields,
    claude_tool_names,
    preset_argument_overrides,
)
from onyx.tools.tool_constructor import (
    CustomToolConfig,
    FileReaderToolConfig,
    SearchToolConfig,
    construct_tools,
    integration_chat_request,
)
from onyx.tools.tool_implementations.connectors.connector_tools import (
    CONNECTOR_SHAPES,
    ConnectorTurn,
)
from onyx.tools.tool_implementations.list_files.list_files_tool import ListFilesTool
from onyx.tools.tool_implementations.memory.past_chat_tools import PAST_CHAT_TOOLS
from onyx.tools.tool_implementations.question.question_tool import QuestionTool
from onyx.tools.tool_implementations.sandbox.browser_tools import (
    BrowserBackend,
    BrowserSwitchTool,
    SandboxBrowser,
    build_browser_tools,
)
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from onyx.tools.tool_implementations.sandbox.page_data_tools import (
    build_page_data_tools,
)
from onyx.tools.tool_implementations.sandbox.page_tools import build_page_tools
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    SANDBOX_TOOLS,
    LoadSkillTool,
    SandboxTool,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from onyx.tools.tool_implementations.scheduled_tasks.scheduled_task_tools import (
    scheduled_task_tools,
)
from onyx.tools.tool_implementations.scheduled_tasks.shapes import ScheduleShape
from onyx.tools.tool_implementations.skills.authoring_tools import (
    skill_authoring_tools,
)
from onyx.tools.tool_implementations.skills.skill_tools import (
    SKILL_READ_SHAPES,
    SkillsListTool,
    SkillsReadTool,
)
from onyx.tools.tool_implementations.widgets.shapes import WIDGET_SHAPES
from onyx.tools.tool_implementations.widgets.widget_tools import (
    ShowWidgetTool,
    WidgetGuideTool,
)
from onyx.tracing.framework.create import ChatTraceMetadata, trace
from onyx.tracing.framework.traces import Trace
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    document_id_fields,
    emit_audit_event,
)
from onyx.utils.fleet_query_telemetry import CURRENT_QUERY_OBSERVATION, QueryObservation
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import (
    start_thread_future,
    start_thread_with_context,
)
from shared_configs.contextvars import (
    CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR,
    CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR,
    get_current_tenant_id,
)

logger = setup_logger()

# Gives tools the PreToolUse and PostToolUse plugin hooks of a turn.
ToolHookAttacher = Callable[[Sequence[Tool]], None]
_CANCEL_POLL_INTERVAL_S = 0.25
# Each response run ends itself at the turn deadline. The turn cancels later only
# when work outlives that, e.g. preparation that never started a run.
_DEADLINE_BACKSTOP = timedelta(seconds=30)
# Count work across tenants without retaining their turns or request data.
chat_turn_work = WorkTracker()


class DispatchPendingMessages(Protocol):
    """Start the chat's queued work (`dispatch_pending_chat_messages`), with
    the admission that an ending turn hands over, if any. With `retry_resume`,
    a resume failed to start for a moment, and the dispatch runs after a
    backoff. `timezone` is the time zone of the turn that dispatches."""

    def __call__(
        self,
        *,
        admission: ChatTurnAdmission | None = None,
        retry_resume: bool = False,
        timezone: str = "UTC",
    ) -> None: ...


def root_response_resumes(chat_session_id: UUID) -> bool:
    """Whether a parked root response of the chat waits only to continue."""
    try:
        with get_session_with_current_tenant() as session:
            return chat_has_checkpoint(session, chat_session_id) and any(
                run.is_root for run in resumable_parked_runs(session, chat_session_id)
            )
    except Exception:
        logger.exception("Could not read the chat's parked responses")
        return False


def start_chat_turn(
    setup: ChatTurnSetup,
    user: User,
    response_future: Future[ChatResponseOutcome] | None = None,
    *,
    query_observation: QueryObservation | None = None,
    dispatch_pending_messages: DispatchPendingMessages | None = None,
) -> ChatStream:
    """Publish response identity and launch work that outlives its stream reader."""
    mode = setup.incognito_record_mode
    content_free = not record_mode_persists_content(mode)
    mode_token = CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR.set(
        mode.value if mode else None
    )
    session_token = CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR.set(
        str(setup.chat_session_id) if content_free else None
    )
    turn: ChatTurnExecution | None = None
    chat_turn_work.started()
    try:
        stream_buffer = StreamBufferWriter(
            cache=setup.cache,
            chat_session_id=setup.chat_session_id,
            stream_id=setup.stream_id,
            delete_on_done=content_free,
            session_ended=(
                partial(incognito_session_ended, setup.chat_session_id)
                if content_free
                else None
            ),
        )
        turn = ChatTurnExecution(
            setup,
            user,
            response_future,
            stream_buffer,
            query_observation=query_observation,
            dispatch_pending_messages=dispatch_pending_messages,
        )
        startup_error: Exception | None = None
        try:
            turn._auto_filters = load_settings().auto_detect_search_filters is not False
            clear_stop(setup.chat_session_id, setup.cache, stream_id=setup.stream_id)
            stream_buffer.open()
            # Stop must identify this response before the client receives its IDs.
            setup.admission.publish(
                setup.stream_id,
                [response.message_id for response in setup.responses],
                resumed=setup.resumed_response_id is not None,
            )
        except Exception as error:
            startup_error = error
        if setup.new_msg_req.chat_session_id is None:
            turn.delivery.publish(
                CreateChatSessionID(
                    chat_session_id=setup.chat_session_id,
                    incognito=mode is not None,
                )
            )
        turn.delivery.publish(
            response_id_info(
                setup.user_message_id,
                [
                    ModelResponseSlot(
                        message_id=response.message_id, model_name=response.display_name
                    )
                    for response in setup.responses
                ],
                setup.mentions,
            )
        )
        if setup.auto_name:
            # In parallel with the answer; a failure never touches the turn.
            start_thread_with_context(
                _name_new_chat_session,
                name="chat-naming",
                args=(setup, user, turn.delivery),
            )
        if query_observation is not None:
            query_observation.writer_owned = True
        control = start_thread_future(
            lambda: turn.run(startup_error=startup_error),
            name="chat-control",
            daemon=False,
        )
        control.add_done_callback(lambda _future: chat_turn_work.finished())
        return turn.delivery.reader
    except BaseException as error:
        if query_observation is not None:
            query_observation.writer_owned = False
        if turn is None:
            try:
                setup.admission.release()
            finally:
                chat_turn_work.finished()
        else:
            turn.reject(error)
        raise
    finally:
        CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR.reset(session_token)
        CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR.reset(mode_token)


def _name_new_chat_session(
    setup: ChatTurnSetup, user: User, delivery: ChatDelivery
) -> None:
    """Name a new chat from its first question, and send the name on the
    turn's stream. A stream that already ended drops the packet; the saved name
    reaches the client on its next session fetch."""
    try:
        name = name_new_chat_session(
            chat_session_id=setup.chat_session_id,
            user=user,
            chat_llm=setup.responses[0].llm,
            additional_headers=setup.litellm_additional_headers,
        )
    except Exception:
        logger.exception("Could not name the new chat session")
        return
    # Only a client that asked for it reads this line.
    if name is not None and setup.new_msg_req.accepts_chat_session_name:
        delivery.publish(
            ChatSessionNameInfo(
                chat_session_id=setup.chat_session_id, chat_session_name=name
            )
        )


def _chat_trace(setup: ChatTurnSetup) -> Trace:
    return trace(
        "chat",
        trace_id=setup.trace_id,
        disabled=not allows_external_processing(setup.chat_session_id),
        root_trace_id=setup.root_trace_id,
        group_id=str(setup.chat_session_id),
        metadata=ChatTraceMetadata(
            chat_session_id=str(setup.chat_session_id),
            user_id=setup.user_identity.user_id,
        ).model_dump(),
    )


class ChatTurnExecution:
    """Own chat response execution, Stop control, and delivery."""

    def __init__(
        self,
        setup: ChatTurnSetup,
        user: User,
        response_future: Future[ChatResponseOutcome] | None = None,
        stream_buffer: StreamBufferWriter | None = None,
        *,
        query_observation: QueryObservation | None = None,
        dispatch_pending_messages: DispatchPendingMessages | None = None,
    ) -> None:
        self.setup = setup
        self.user = user
        # Built here, in the request, so it carries the request's credential.
        self._audit_actor = actor_from_user(user)
        self.delivery = ChatDelivery(stream_buffer, query_observation=query_observation)
        self._query_observation = query_observation
        self._dispatch_pending_messages = dispatch_pending_messages
        self._timezone = setup.new_msg_req.timezone
        self._stores: list[ChatRunStore] = []
        self.cancellation = CancellationSignal()
        self._response_future = response_future
        self._response_workers: dict[Future[Run | None], ChatResponsePersistence] = {}
        self._lock = threading.Lock()
        self._completion_changed = threading.Event()
        self.delivery.finished.add_done_callback(
            lambda _future: self._completion_changed.set()
        )
        self._auto_filters = False
        self._admission_released = False
        # A resume that storage failed to start retries after a backoff.
        self._resume_deferred = False
        self._stopped_by_user = False
        self._stopped_models: set[int] = set()
        # Models whose saved output this turn replays now.
        self._replaying_models: set[int] = set()
        self._response_stops: dict[int, OverallStop] = {}
        self._last_refresh = self._last_stop_check = time.monotonic()
        self._deadline_at = datetime.now(timezone.utc) + timedelta(
            seconds=CHAT_EXECUTION_TIMEOUT_S
        )

    def reject(self, error: BaseException) -> None:
        if self._query_observation is not None:
            self._query_observation.failed(error)
        self.cancellation.cancel()
        if self._response_future is not None:
            self._response_future.set_exception(error)

        def clear_status_then_finish() -> None:
            # The chat is released before its stream ends, so a client that sees
            # the end can send again at once.
            try:
                self._clear_processing_status()
            finally:
                try:
                    self.delivery.finish()
                finally:
                    self.delivery.finished.add_done_callback(
                        lambda _future: chat_turn_work.finished()
                    )

        try:
            start_thread_future(
                clear_status_then_finish, name="chat-status-cleanup", daemon=False
            )
        except Exception:
            logger.exception("Rejected chat processing status cleanup could not start")
            clear_status_then_finish()

    def _publish(self, packet: Packet) -> None:
        # After a Stop, only saved outcomes still go out: a resolution, such as
        # the rejection or cancellation of a Stop, so the card shows it; and
        # the replay of a resumed response with its end, which readers wait
        # for.
        if self.cancellation.cancelled and not isinstance(
            packet.obj, (ToolApprovalResolved, ToolQuestionResolved, ReplayEnd)
        ):
            with self._lock:
                if (packet.placement.model_index or 0) not in self._replaying_models:
                    return
        self.delivery.publish(packet)
        if isinstance(packet.obj, OverallStop):
            with self._lock:
                self._stopped_models.add(packet.placement.model_index or 0)

    def run(self, *, startup_error: BaseException | None = None) -> None:
        with _chat_trace(self.setup):
            try:
                self.delivery.events.start()
            except Exception as error:
                startup_error = error
            if startup_error is not None:
                self.cancellation.cancel()
                self.delivery.publish(
                    chat_error(startup_error)
                    if isinstance(startup_error, OnyxError)
                    else StreamingError(
                        error="The response could not be started. Please try again.",
                        error_code="CHAT_STARTUP_ERROR",
                        is_retryable=True,
                    )
                )
            for index, response in enumerate(self.setup.responses):
                persistence = ChatResponsePersistence(
                    coordinator=AgentCoordinator(),
                    history_store=get_chat_history_store(
                        message_id=response.message_id,
                        chat_session_id=self.setup.chat_session_id,
                        admission=self.setup.admission,
                        persist_content=record_mode_persists_content(
                            self.setup.incognito_record_mode
                        ),
                    ),
                    model_index=index,
                    llm=response.llm,
                    delivery=self.delivery,
                    outcome=self._response_future
                    if index == 0 and self._response_future is not None
                    else Future[ChatResponseOutcome](),
                )
                emitter = Emitter(
                    self._publish, persistence.model_index, self._query_observation
                )
                try:
                    worker = start_thread_future(
                        lambda persistence=persistence, emitter=emitter: (
                            self._run_response(
                                persistence,
                                emitter,
                                startup_error=startup_error,
                            )
                        ),
                        name="chat-response",
                    )
                except Exception as error:
                    worker = Future[Run | None]()
                    worker.set_result(
                        self._run_response(persistence, emitter, startup_error=error)
                    )
                self._response_workers[worker] = persistence
                worker.add_done_callback(lambda _future: self._completion_changed.set())

            while True:
                # Clear before checking state so a concurrent completion cannot be lost.
                self._completion_changed.clear()
                try:
                    self._poll_control()
                except Exception:
                    self.cancellation.cancel()
                    logger.exception("Chat turn control failed; draining active work")
                try:
                    self._poll_responses()
                except Exception:
                    self.cancellation.cancel()
                    logger.exception(
                        "Chat response polling failed; draining active work"
                    )
                with self._lock:
                    stores = tuple(self._stores)
                # Saves have drained; release the chat before the stream ends,
                # so a client that sees the end can send again at once.
                if not self._response_workers and not self._admission_released:
                    self._clear_processing_status()
                if self._admission_released:
                    if not self.delivery.is_closing:
                        stop = self._turn_stop()
                        if stop is not None:
                            with self._lock:
                                pending = (
                                    set(range(len(self.setup.responses)))
                                    - self._stopped_models
                                )
                            for index in sorted(pending):
                                self.delivery.publish(
                                    Packet(
                                        placement=Placement(
                                            turn_index=0, model_index=index
                                        ),
                                        obj=self._response_stops.get(index, stop),
                                    )
                                )
                        self.delivery.finish()
                    if self.delivery.finished.done() and not any(
                        store.has_owned_work for store in stores
                    ):
                        return
                self._completion_changed.wait(_CANCEL_POLL_INTERVAL_S)

    def _poll_responses(self) -> None:
        for worker, persistence in tuple(self._response_workers.items()):
            run: Run | None = None
            worker_done = worker.done()
            try:
                if worker_done:
                    failure = worker.exception()
                    if failure is not None:
                        if isinstance(failure, Exception):
                            raise failure
                        raise RuntimeError("Chat response worker failed") from failure
                    run = worker.result()
                if not persistence.outcome.done():
                    persistence.expire_save()
                if not worker_done:
                    continue
                if run is not None:
                    if not run.status.is_terminal and not persistence.outcome.done():
                        continue
                    try:
                        if not run.wait_for_idle(timeout=0):
                            continue
                    except Exception:
                        # An exceptional idle future reports failed cleanup after workers drain.
                        logger.exception("Chat response cleanup failed")
                        self.delivery.report_gap()
                    if run.delivery_failed:
                        self.delivery.report_gap()
                if not persistence.outcome.done():
                    raise RuntimeError(
                        "Chat response worker finished without an outcome"
                    )
            except Exception as failure:
                logger.exception("Chat response completion failed")
                self.cancellation.cancel()
                persistence.report_worker_failure(failure)
                if run is not None:
                    run.cancel()
                    continue
                if not worker_done:
                    continue
            if persistence.outcome.done() and persistence.outcome.exception() is None:
                outcome = persistence.outcome.result()
                snapshot = outcome.response.response
                if snapshot is not None:
                    self._response_stops[persistence.model_index] = overall_stop(
                        snapshot.status, snapshot.failure
                    )
                schedule_compaction_before_expiry(
                    self.setup, persistence.llm, outcome, run
                )
                if snapshot is None or snapshot.status != RunStatus.SUSPENDED:
                    self._emit_message_audit(persistence, outcome)
            elif persistence.outcome.done() and not (
                self._resume_deferred
                and self.setup.resumed_response_id is not None
                and isinstance(persistence.outcome.exception(), RETRYABLE_RESUME_ERRORS)
            ):
                # A failed worker has no response, but the message was sent. A
                # deferred resume stays parked and writes its event on retry.
                self._emit_message_audit(persistence, None)
            del self._response_workers[worker]

    def _emit_message_audit(
        self,
        persistence: ChatResponsePersistence,
        outcome: ChatResponseOutcome | None,
    ) -> None:
        """One ``chat.message_send`` event per finished response. ``None`` is a
        response whose worker failed: the event has no response details. A
        response that failed to save counts as an error too."""
        response = outcome.response if outcome is not None else None
        extra: dict[str, Any] = {
            "chat_session_id": str(self.setup.chat_session_id),
            "user_message_id": self.setup.user_message_id,
            "assistant_message_id": persistence.message_id,
            "model_index": persistence.model_index,
            "persona_id": self.setup.persona_id,
            "model_provider": persistence.llm.config.model_provider,
            "model_name": persistence.llm.config.model_name,
            "origin": self.setup.new_msg_req.origin,
            "resumed": self.setup.resumed_response_id is not None,
            "error": outcome is None or outcome.error is not None,
        }
        if response is not None:
            extra["tool_names"] = sorted(
                {call.tool_name for call in response.tool_calls}
            )
            extra["cancelled"] = response.cancelled
        query_text: str | None = None
        # An incognito chat that keeps no content shows no content here either.
        if not record_mode_persists_content(self.setup.incognito_record_mode):
            extra["incognito"] = True
        elif response is not None:
            extra.update(
                document_id_fields(
                    "retrieved_document_ids", response.all_search_docs.keys()
                )
            )
            extra.update(
                document_id_fields(
                    "cited_document_ids",
                    (citation.document_id for citation in response.citation_info),
                )
            )
            # A resumed run carries an empty request; its prompt was sent earlier.
            query_text = self.setup.new_msg_req.message or None
        emit_audit_event(
            AuditAction.CHAT_MESSAGE_SEND,
            AuditOutcome.FAILURE if extra["error"] else AuditOutcome.SUCCESS,
            actor=self._audit_actor,
            resource_type="chat_session",
            resource_id=str(self.setup.chat_session_id),
            extra=extra,
            query_text=query_text,
        )

    def _root_parked(self, persistence: ChatResponsePersistence, run: Run) -> None:
        """End a response whose run handed off to wait for people: the turn
        stops it with `awaiting_user`, and the decisions and answers resume it
        on any pod."""
        persistence.report_suspended(run)
        # The stream keeps naming it, so `model_index` still indexes the
        # stream's responses; its decisions continue it in a new stream.
        self._publish(
            Packet(
                placement=Placement(turn_index=0, model_index=persistence.model_index),
                obj=overall_stop(RunStatus.SUSPENDED, None),
            )
        )

    def _clear_processing_status(self) -> None:
        def save_late_stop() -> None:
            # A Stop of this turn, even after its answer finished, pauses the queue.
            if not (
                self._stopped_by_user
                or is_stop_requested(
                    self.setup.chat_session_id,
                    self.setup.admission.cache,
                    stream_id=self.setup.stream_id,
                )
            ):
                return
            self._stopped_by_user = True
            with get_session_with_current_tenant() as session:
                pause_chat_queue__no_commit(session, self.setup.chat_session_id)
                session.commit()

        try:
            successor = self.setup.admission.release(
                settle=save_late_stop,
                # The resume of a parked root response takes admission over,
                # whichever turn parked it, so the chat does not show idle in
                # between. A deferred resume retries after a backoff instead.
                hand_off=partial(root_response_resumes, self.setup.chat_session_id)
                if not self._resume_deferred
                and self._dispatch_pending_messages is not None
                else None,
            )
            self._admission_released = True
        except Exception:
            logger.exception("Failed to clear chat processing status; will retry")
            return
        self._dispatch_after_release(successor)

    def _dispatch_after_release(
        self, admission: ChatTurnAdmission | None = None
    ) -> None:
        """Start queued input or a follow-up on child results once the chat is
        idle, or with the `admission` that this turn handed over."""
        if not self._admission_released or self._dispatch_pending_messages is None:
            return
        try:
            self._dispatch_pending_messages(
                admission=admission,
                retry_resume=self._resume_deferred,
                timezone=self._timezone,
            )
        except Exception:
            logger.exception("Could not dispatch queued chat input")

    def _run_response(
        self,
        persistence: ChatResponsePersistence,
        emitter: Emitter,
        *,
        startup_error: BaseException | None = None,
    ) -> Run | None:
        index = persistence.model_index
        resumed_id = self.setup.resumed_response_id
        run: Run | None = None
        replayed = False
        cancellation = CancellationSignal()
        links = ExitStack()
        links.enter_context(
            self.cancellation.on_cancel(
                lambda: cancellation.cancel(self.cancellation.reason or "requested")
            )
        )
        observation_token = CURRENT_QUERY_OBSERVATION.set(self._query_observation)
        try:
            if startup_error is not None:
                raise startup_error
            cancellation.check()
            # Agent tools need a caller that delivers follow-up responses and a
            # client that shows them. A multi-model turn has no single answer for
            # results to follow.
            with_subagents = (
                self._dispatch_pending_messages is not None
                and not self.setup.search_only
                and self.setup.new_msg_req.accepts_follow_ups
                and len(self.setup.responses) == 1
            )

            def adopt_root(feature: ChatFeature) -> None:
                """Adopt a new or restored root, once its run store is bound."""
                if store is not None:
                    store.add_tool_identities(callable_tools(feature.application_tools))
                # Persistence saves only the calls of the tools the root offers.
                persistence.tool_ids = {
                    tool.name: tool.id for tool in feature.application_tools
                }
                persistence.initial_citations = dict(feature.initial_citations)
                self._timezone = feature.timezone

            new_root = (
                create_chat_agent(
                    self.setup,
                    self.user,
                    index,
                    cancellation,
                    self._auto_filters,
                    with_subagents=with_subagents,
                    on_delegated_tools=lambda owner, child_tools: (
                        store.add_tool_identities(callable_tools(child_tools), owner)
                        if store is not None
                        else None
                    ),
                )
                if resumed_id is None
                else None
            )
            if new_root is not None:
                _, feature = new_root
                tools = feature.configured_tools
                attach_tool_hooks = feature.attach_tool_hooks
                on_root_drained = None
            else:
                tools, sandbox, attach_tool_hooks = construct_chat_tools(
                    self.setup, self.user, index, cancellation, self._auto_filters
                )
                on_root_drained = sandbox.end if sandbox is not None else None
            # The presenter and the run store use the configured tools for
            # display ids only.
            presenter = ResponsePresenter(
                emitter,
                tool_ids={tool.name: tool.id for tool in tools},
                mention_names={
                    run.persona_id: run.name for run in self.setup.agent_mentions
                },
            )
            store: ChatRunStore | None = None
            if record_mode_persists_content(self.setup.incognito_record_mode):
                store, coordinator = bind_run_store(
                    self.setup,
                    self.user,
                    response_id=persistence.message_id,
                    llm=persistence.llm,
                    tools=tools,
                    coordinator=persistence.coordinator,
                    follow_up_steps=MAX_LLM_CYCLES,
                    root_response=persistence,
                    on_child_released=self._dispatch_after_release,
                    on_root_drained=on_root_drained,
                    on_root_restored=adopt_root,
                    on_root_parked=partial(self._root_parked, persistence),
                    attach_tool_hooks=attach_tool_hooks,
                )
                with self._lock:
                    self._stores.append(store)
            else:
                # Incognito chats have no child agents to find, restore, or
                # own, and nothing waits: only the Auto Approve Model decides.
                coordinator = persistence.coordinator.view(
                    store=persistence,
                    approvals=StorelessAutoApprovals(
                        tenant_id=get_current_tenant_id(),
                        user_id=self.user.id,
                        chat_session_id=self.setup.chat_session_id,
                        agent_id=self.setup.persona_id,
                        auto_approval_llm=partial(
                            get_auto_approval_client,
                            additional_headers=self.setup.litellm_additional_headers,
                            timeout=AUTO_APPROVAL_TIMEOUT_S,
                        ),
                        tool_options=self.setup.new_msg_req.tool_options,
                    ),
                )
            if new_root is not None:
                chat_agent, feature = new_root
                adopt_root(feature)
                coordinator.register(
                    AgentInfo(
                        id=chat_agent.id,
                        path="/root",
                        parent_id=None,
                        description="",
                        restoration_config=None,
                        latest_run_id=self.setup.previous_run_id,
                    )
                )
                # The first response of a turn for a user message runs its
                # plugin hooks; a resumed turn and the other models do not.
                if (
                    isinstance(feature, ChatFeature)
                    and index == 0
                    and self.setup.user_message_id is not None
                    and allows_external_processing(self.setup.chat_session_id)
                ):
                    with get_session_with_current_tenant() as db_session:
                        hooks = active_plugin_hooks(self.user.id, db_session)
                    run_turn_start_hooks(self.setup, hooks, feature, cancellation)
                _check_before_root_start(feature, cancellation)
                run = chat_agent.start(
                    background=False,
                    messages=self.setup.input_messages,
                    max_steps=feature.max_steps,
                    cancellation=cancellation,
                    deadline_at=self._deadline_at,
                    coordinator=coordinator,
                    event_dispatcher=self.delivery.events,
                    on_event=presenter.consume,
                )
            elif resumed_id is not None and store is not None:
                # The saved output first, then the run with the saved decisions.
                with get_session_with_current_tenant() as db_session:
                    execution, replay = read_suspended_response_replay(
                        db_session, resumed_id
                    )
                with self._lock:
                    self._replaying_models.add(index)
                try:
                    presenter.replay(execution.response, replay, execution.presentation)
                finally:
                    with self._lock:
                        self._replaying_models.discard(index)
                replayed = True
                resumed = store.resume(
                    str(resumed_id),
                    context=AgentState(
                        messages=list(self.setup.messages),
                        checkpoint=self.setup.checkpoint,
                    ),
                    deadline_at=self._deadline_at,
                    on_event=presenter.consume,
                    event_dispatcher=self.delivery.events,
                )
                if resumed is None:
                    raise RuntimeError("The response no longer waits to continue")
                run = resumed
                links.enter_context(
                    cancellation.on_cancel(
                        lambda: resumed.cancel(cancellation.reason or "requested")
                    )
                )
            else:
                raise ValueError("Only a saved chat response can continue")

            def response_saved(completion: Future[RunState]) -> None:
                try:
                    if (
                        completion.exception() is not None
                        and not persistence.outcome.done()
                    ):
                        persistence.report_save_failure(run)
                finally:
                    links.close()
                    self._completion_changed.set()

            coordinator.completion(run.id).add_done_callback(response_saved)
            run.add_idle_callback(self._completion_changed.set)
            return run
        except BaseException as failure:
            try:
                if resumed_id is not None and run is None:
                    if not replayed:
                        emitter.emit(
                            Packet(placement=Placement(turn_index=0), obj=ReplayEnd())
                        )
                    stopped = self._stopped_by_user or cancellation.reason == "deadline"
                    # It ends as a Stop of the parked response ends it, unless
                    # another turn has the response.
                    if (
                        isinstance(failure, AgentCancelled)
                        and stopped
                        and cancel_parked_response(
                            self.setup.cache,
                            get_current_tenant_id(),
                            resumed_id,
                            cancellation_failure(
                                "user" if self._stopped_by_user else "deadline"
                            ),
                        )
                    ):
                        persistence.report_stopped()
                        return None
                    if isinstance(failure, AgentCancelled):
                        failure = CacheLockLostError(
                            "The turn lost the chat before its response continued"
                        )
                    if isinstance(failure, RETRYABLE_RESUME_ERRORS):
                        # The response stays suspended, and this turn's
                        # release dispatches it again after a backoff.
                        self._resume_deferred = True
                        persistence.report_worker_failure(failure)
                    else:
                        # The response ends as failed, so no later dispatch
                        # tries it again. The stream shows the saved failure.
                        ended = resume_failure(failure)
                        fail_suspended_response(
                            self.setup.cache,
                            get_current_tenant_id(),
                            resumed_id,
                            ended,
                        )
                        persistence.report_worker_failure(RunFailed(ended))
                else:
                    persistence.save_failure(failure, cancellation.reason)
            except Exception:
                logger.exception(
                    "Response startup finalization failed for model %d", index
                )
            finally:
                links.close()
            return None
        finally:
            CURRENT_QUERY_OBSERVATION.reset(observation_token)

    def _turn_stop(self) -> OverallStop | None:
        """The stop packet the turn sends when it, not a response run, ended the work."""
        if self.cancellation.reason == "deadline":
            return overall_stop(
                RunStatus.CANCELLED,
                RunFailure(
                    kind=RunFailureKind.DEADLINE,
                    message="The chat turn reached its time limit.",
                ),
            )
        if self._stopped_by_user:
            return overall_stop(RunStatus.CANCELLED, None)
        return None

    def _poll_control(self) -> None:
        with self._lock:
            stores = tuple(self._stores)
        for store in stores:
            try:
                store.poll_control()
            except Exception:
                self.cancellation.cancel()
                logger.exception("Chat ownership control failed; will retry")

        # Background children keep their leases after this response releases the chat.
        if self._admission_released:
            return

        if (
            not self.cancellation.cancelled
            and datetime.now(timezone.utc) >= self._deadline_at + _DEADLINE_BACKSTOP
        ):
            logger.warning("Chat turn passed its deadline; cancelling remaining work")
            self.cancellation.cancel("deadline")

        now = time.monotonic()
        if (
            not self.cancellation.cancelled
            and now - self._last_stop_check >= _CANCEL_POLL_INTERVAL_S
        ):
            self._last_stop_check = now
            try:
                if is_stop_requested(
                    self.setup.chat_session_id,
                    self.setup.admission.cache,
                    stream_id=self.setup.stream_id,
                ):
                    self._stopped_by_user = True
                    # Before the runs stop, so their requests end rejected
                    # and their questions cancelled.
                    for store in stores:
                        store.reject_waiting_inputs()
                    self.cancellation.cancel()
            except Exception:
                logger.exception("Failed to read chat Stop request; will retry")
        if now - self._last_refresh >= PROCESSING_REFRESH_INTERVAL_S:
            self._last_refresh = now
            try:
                self.setup.admission.refresh()
            except CacheLockLostError:
                self.cancellation.cancel()
                logger.exception(
                    "Chat session admission was lost; draining active work"
                )
            except Exception:
                logger.exception("Failed to refresh chat processing status; will retry")


def bind_run_store(
    setup: ChatTurnSetup,
    user: User,
    *,
    response_id: int,
    llm: LLM,
    tools: list[Tool],
    coordinator: AgentCoordinator,
    follow_up_steps: int,
    root_response: RunStore | None,
    on_child_released: Callable[[], None] | None,
    on_root_drained: Callable[[], None] | None,
    on_root_restored: Callable[[ChatFeature], None] | None = None,
    on_root_parked: Callable[[Run], None] | None = None,
    attach_tool_hooks: ToolHookAttacher | None = None,
) -> tuple[ChatRunStore, AgentCoordinator]:
    """Bind the run store of a response's branch and register the visible
    agents. A restored root gets `on_root_drained` as its on_drained hook, and
    the question tool and the scheduled task tools when its saved step
    declared them; `on_root_restored` receives its feature."""
    tenant_id = get_current_tenant_id()
    connections = _chat_connections(setup, user, response_id)
    delegate = _delegate_builder(
        setup,
        user,
        response_id,
        tools,
        lambda owner, child_tools: store.add_tool_identities(
            callable_tools(child_tools), owner
        ),
    )
    branch = load_chat_branch(response_id)
    if branch.chat_session_id != setup.chat_session_id:
        raise ValueError("Response belongs to another chat session")
    store = ChatRunStore(
        tenant_id=tenant_id,
        chat_session_id=setup.chat_session_id,
        response_id=response_id,
        visible_response_ids=branch.message_ids,
        cache=get_cache_backend(),
        follow_up_steps=follow_up_steps,
        user=user,
        persona_id=setup.persona_id,
        restore_subagent=partial(
            restore_subagent,
            setup=setup,
            llm=llm,
            tools=tools,
            inject_memories=setup.use_memories,
            attach_tool_hooks=attach_tool_hooks,
            connections=connections,
            delegate=delegate,
        ),
        root_response=root_response,
        on_child_released=on_child_released,
        tools=tools,
        answers_agent_results=setup.user_message_id is None,
        on_root_parked=on_root_parked,
        model_configuration_id=llm.config.model_configuration_id,
        temperature=llm.config.temperature,
        # Explicit defaults: a turn that the server starts later compares
        # them with its own, and None would fall back to the chat's options.
        tool_options=setup.new_msg_req.tool_options or ToolOptions(),
        tool_family=llm.config.tool_family,
        browser_target=setup.browser_target,
        approval_mode=setup.approval_mode,
        auto_approval_llm=partial(
            get_auto_approval_client,
            additional_headers=setup.litellm_additional_headers,
            timeout=AUTO_APPROVAL_TIMEOUT_S,
        ),
    )

    view = store.bind(
        coordinator,
        build_agent=partial(
            restore_chat_agent,
            llm=llm,
            tools=tools,
            mention_tool=mentioned_agents_tool(
                setup, delegate, inject_memories=setup.use_memories
            ),
            chat_session_id=setup.chat_session_id,
            user_identity=setup.user_identity,
            use_memories=setup.use_memories,
            on_root_drained=on_root_drained,
            on_root_restored=on_root_restored,
            question_tool=None
            if setup.search_only
            else lambda response_id, shape: QuestionTool(
                shape,
                tenant_id=tenant_id,
                chat_session_id=setup.chat_session_id,
                response_id=response_id,
            ),
            has_unread_agent_result=partial(
                _has_unread_agent_result, tenant_id, setup.chat_session_id
            ),
            schedule_tools=None if setup.search_only else _schedule_tools(setup, user),
            chat_skills=setup.chat_skills,
            attach_tool_hooks=attach_tool_hooks,
            connections=connections,
            # A run saved before its key was restricted continues restricted.
            with_subagents=not setup.search_only,
            subagent_factory=lambda depth: chat_subagent_factory(
                setup=setup,
                llm=llm,
                tools=tools,
                inject_memories=setup.use_memories,
                depth=depth,
                attach_tool_hooks=attach_tool_hooks,
                connections=connections,
            ),
            agent_types=lambda depth: chat_agent_types(
                setup=setup,
                llm=llm,
                tools=tools,
                inject_memories=setup.use_memories,
                depth=depth,
                attach_tool_hooks=attach_tool_hooks,
                connections=connections,
                delegate=delegate if depth == 1 else None,
            ),
            delegate=delegate,
            delegated_owner=_delegated_owner,
            can_delegate=setup.can_delegate,
        ),
    )
    for info in store.list_agents():
        view.register(info)
    return store, view


def host_agent_work(
    setup: ChatTurnSetup,
    user: User,
    dispatch_pending_messages: DispatchPendingMessages,
) -> None:
    """Start agents' queued work on the selected branch when no chat turn hosts it.

    The host starts no root run. It holds chat admission through its first
    scan, so hosts and turns do not start the same work, then hands it to the
    resume of a parked root response that can continue. It runs on the calling
    thread until the agents it started release their leases.
    """
    # The trace makes hosted model calls count toward usage records and limits.
    with _chat_trace(setup):
        try:
            response = setup.responses[0]
            # The host restores only child agents, so no root ends the
            # sandbox turn.
            tools, _, attach_tool_hooks = construct_chat_tools(
                setup,
                user,
                0,
                CancellationSignal(),
                load_settings().auto_detect_search_filters is not False,
                # No control thread renews the admission of a host yet.
                wait_check=setup.admission.refresh_while_waiting,
            )
            store, _ = bind_run_store(
                setup,
                user,
                response_id=response.message_id,
                llm=response.llm,
                tools=tools,
                coordinator=AgentCoordinator(),
                follow_up_steps=MAX_LLM_CYCLES,
                root_response=None,
                on_child_released=dispatch_pending_messages,
                on_root_drained=None,
                attach_tool_hooks=attach_tool_hooks,
            )
            store.poll_control()
        except BaseException:
            setup.admission.release()
            raise
        successor = setup.admission.release(
            hand_off=partial(root_response_resumes, setup.chat_session_id)
        )
        # A child that finished during the first scan dispatched while the host
        # held admission, so its results wait for this dispatch.
        try:
            dispatch_pending_messages(admission=successor)
        except Exception:
            logger.exception("Could not dispatch queued chat input")
        while store.has_owned_work:
            time.sleep(_CANCEL_POLL_INTERVAL_S)
            try:
                store.poll_control()
            except Exception:
                logger.exception("Agent host control failed; will retry")


def _custom_tool_config(setup: ChatTurnSetup) -> CustomToolConfig:
    return CustomToolConfig(
        chat_session_id=setup.chat_session_id,
        message_id=setup.user_message_id,
        session_files=setup.session_files,
        additional_headers=setup.custom_tool_additional_headers,
        mcp_headers=setup.mcp_headers,
        argument_headers=setup.argument_headers,
    )


def _chat_connections(
    setup: ChatTurnSetup, user: User, response_id: int, *, delegated: bool = False
) -> ChatConnections | None:
    """What the turn's agents read the chat's Connect answers and load the
    connected integrations with; None for a turn with no connect cards.
    `delegated`: `setup` is the setup of an agent that Onyx called, whose
    links pick the integrations."""
    if not setup.connector_tools:
        return None
    return ChatConnections(
        setup.chat_session_id,
        response_id,
        user,
        partial(
            integration_chat_request,
            configuration=setup.tool_configuration,
            custom_tool_config=_custom_tool_config(setup),
            tool_options=setup.new_msg_req.tool_options,
            approval_mode=setup.approval_mode,
        ),
        agent_id=setup.persona_id if delegated else None,
    )


def construct_chat_tools(
    setup: ChatTurnSetup,
    user: User,
    response_index: int,
    cancellation: CancellationSignal,
    auto_detect_search_filters: bool,
    sandbox_turn: SandboxTurn | None = None,
    *,
    delegated: bool = False,
    wait_check: Callable[[], None] = check_cancelled,
) -> tuple[list[Tool], SandboxTurn | None, ToolHookAttacher | None]:
    """The configured tools of one response, the sandbox turn that its
    root agent's runs end (its on_drained hook) when the turn offers the
    sandbox tools, and what gives the PreToolUse plugin hooks to tools that
    an agent adds (None: no hook matches a tool). Restored and child agents
    receive the same tools. A delegated agent's child gets its own tools, on
    the root's `sandbox_turn`, and with `delegated` its connect cards use
    its agent's links."""
    llm = setup.responses[response_index].llm
    if not llm.config.supports_tools:
        return [], None, None
    with cancellation_scope(cancellation):
        cancellation.check()
        filters = setup.new_msg_req.internal_search_filters
        source_types = filters.source_type if filters else None
        # Tools open DB sessions on demand, so model I/O cannot retain a connection.
        tools = construct_tools(
            configuration=setup.tool_configuration,
            user=user,
            llm=llm,
            enable_memory_tool=setup.enable_memory_tool,
            read_memories=setup.use_memories,
            selection_llm_factory=partial(
                get_search_selection_llm,
                fallback=llm,
                additional_headers=setup.litellm_additional_headers,
                policy_fn=partial(
                    incognito_llm_request_policy, setup.incognito_record_mode
                ),
            ),
            search_tool_config=SearchToolConfig(
                user_selected_filters=setup.new_msg_req.internal_search_filters,
                project_id_filter=setup.search_params.project_id_filter,
                persona_id_filter=setup.search_params.persona_id_filter,
                slack_context=setup.slack_context,
                enable_slack_search=(
                    source_types is not None and DocumentSource.SLACK in source_types
                )
                or (setup.persona_id == DEFAULT_PERSONA_ID and source_types is None),
                auto_detect_filters=auto_detect_search_filters,
            ),
            custom_tool_config=_custom_tool_config(setup),
            file_reader_tool_config=FileReaderToolConfig(
                user_file_ids=setup.available_files.user_file_ids,
                chat_file_ids=setup.available_files.chat_file_ids,
                chat_has_tool_files=setup.available_files.chat_has_tool_files,
            ),
            tool_options=setup.new_msg_req.tool_options,
            search_usage_forcing_setting=setup.search_params.search_usage,
            approval_mode=setup.approval_mode,
            wait_check=wait_check,
        )
        # A restricted API key's turn gets the agent's search tool and
        # nothing else: none of the tools below and no sandbox. The plugin
        # hooks of the organization still run around the search.
        if setup.search_only:
            search_tools = [
                tool for tool in tools if tool.name == INTERNAL_SEARCH_TOOL_NAME
            ]
            attach = _plugin_hook_attacher(user, None, setup.argument_headers)
            if attach is not None:
                attach(search_tools)
            return search_tools, None, attach
        # The agent searches the apps that this chat does not load, and
        # offers them on a connect card.
        if setup.connector_tools:
            turn_directory = ConnectorTurn(
                user,
                setup.chat_session_id,
                setup.persona_id if delegated else None,
            )
            tools += [
                connector_tool(turn_directory)
                for connector_tool in CONNECTOR_SHAPES[llm.config.tool_family].tools
            ]
        # A user's own setting offers the past-chat tools, whatever the
        # agent's tool selection and the memory settings.
        if setup.search_past_chats and not user.is_anonymous:
            tools += [
                tool(
                    user.id,
                    setup.chat_session_id,
                    setup.responses[response_index].message_id,
                    setup.new_msg_req.timezone,
                )
                for tool in PAST_CHAT_TOOLS[llm.config.tool_family]
            ]
        # The prompt lists the chat's files inside its budget; above it, this
        # tool does.
        if not session_files_fit_in_prompt(setup.session_files):
            tools.append(ListFilesTool(setup.chat_session_id, setup.session_files))
        # An Onyx chat session shows visuals, whatever the agent's tool
        # selection.
        if setup.renders_rich_answers:
            widget_shape = WIDGET_SHAPES[llm.config.tool_family]
            tools += [WidgetGuideTool(widget_shape), ShowWidgetTool(widget_shape)]
        # Every user with a chat skill when the turn starts gets the skill
        # tools, whatever the agent's tool selection; each call reads the
        # user's current skills. In code mode every signed-in user's chat has
        # them, so a first skill does not change the functions that the run
        # tool lists. An anonymous user never has skills. A built-in that
        # requires a tool, such as plugin-management, comes with that tool.
        tool_names = frozenset(tool.name for tool in tools)
        run_has_skills = bool(skills_for_tools(setup.chat_skills, tool_names))
        if run_has_skills or (CODE_MODE_ENABLED and not user.is_anonymous):
            tools += [
                SkillsListTool(
                    user,
                    SKILL_READ_SHAPES[llm.config.tool_family],
                    with_sandbox=setup.sandbox_tools,
                    tool_names=tool_names,
                ),
                SkillsReadTool(
                    user,
                    SKILL_READ_SHAPES[llm.config.tool_family],
                    with_sandbox=setup.sandbox_tools,
                    tool_names=tool_names,
                ),
            ]
        # The user's own turn can create and change the user's skills, in the
        # file tool shape of the model's family, whatever the agent's tool
        # selection.
        if setup.skill_authoring:
            tools += skill_authoring_tools(user.id, llm.config.tool_family)
        # The chat agent and its subagents share one sandbox turn. Deep
        # research turns never offer the sandbox tools.
        turn: SandboxTurn | None = None
        sandbox_tools: list[Tool] = []
        if setup.sandbox_tools:
            sandbox = SANDBOX_TOOLS[llm.config.tool_family]
            turn = sandbox_turn or SandboxTurn(
                tenant_id=get_current_tenant_id(),
                user_id=user.id,
                chat_session_id=setup.chat_session_id,
                vm_chat_files=setup.vm_chat_files,
                copy_vm_chat_files=setup.copy_vm_chat_files,
                shell=sandbox.shell,
                takes_copy_generation=not setup.request_rebuild,
            )
            sandbox_tools = [tool(turn, setup.persona_id) for tool in sandbox.tools]
        browser: BrowserBackend | None = None
        if setup.browser_target is BrowserTarget.CHROME:
            browser = ChromeBrowser(
                tenant_id=get_current_tenant_id(),
                user_id=user.id,
                chat_session_id=setup.chat_session_id,
                response_id=setup.responses[response_index].message_id,
            )
        elif setup.browser_target is BrowserTarget.SANDBOX and turn is not None:
            browser = SandboxBrowser(
                turn,
                asks_sites=setup.approval_mode is not ApprovalMode.RUN_WITHOUT_ASKING,
                auto=setup.chat_auto,
            )
        if browser is not None:
            sandbox_tools += build_browser_tools(browser)
            if setup.browser_switch:
                sandbox_tools.append(
                    BrowserSwitchTool(setup.chat_session_id, browser.target)
                )
        page_tools: list[Tool] = []
        if turn is not None:
            page_tools += build_page_tools(
                turn, host=setup.host_page, publish=setup.publish_page
            )
            page_tools += build_page_data_tools(
                turn, host=setup.host_page, publish=setup.publish_page
            )
        # A turn that runs without asking (evals) gates no built-in action,
        # as integration policies allow its Ask actions.
        if setup.approval_mode is ApprovalMode.RUN_WITHOUT_ASKING:
            for tool in [*sandbox_tools, *page_tools]:
                tool.approval = None
        tools += sandbox_tools
        if run_has_skills and turn is not None:
            tools.append(LoadSkillTool(turn, setup.persona_id))
        tools += page_tools
        attach = _plugin_hook_attacher(user, turn, setup.argument_headers)
        if attach is not None:
            attach(tools)
        return tools, turn, attach


def _check_before_root_start(
    feature: ChatFeature, cancellation: CancellationSignal
) -> None:
    """Raise when the turn was stopped before its new root starts. That agent
    does not start, so its drain does not end the sandbox turn that the
    turn's hooks started: this ends it."""
    try:
        cancellation.check()
    except BaseException:
        if feature.sandbox_turn is not None:
            feature.sandbox_turn.end()
        raise


def _plugin_hook_attacher(
    user: User,
    sandbox_turn: SandboxTurn | None,
    argument_headers: Mapping[str, str],
) -> ToolHookAttacher | None:
    """What gives each tool that a PreToolUse or PostToolUse hook of the
    user's plugins matches the hooks to run around its calls, and the
    argument values of the plugins' preset hooks, or None when the user has
    no such hook. A turn without a sandbox runs no command hook;
    onyx/tools/plugin_hooks.py says what that means."""
    with get_session_with_current_tenant() as db_session:
        # Without the setting, a preset's arguments are unknown: the turn
        # fails rather than run its tools with the model's arguments.
        hooks = active_plugin_hooks(
            user.id, db_session, raise_on_unreadable_setting=True
        )
        if not any(hook.hook.event in TOOL_EVENTS for hook in hooks):
            return None
        servers = plugin_servers(user, db_session, hooks)
    turn_hooks = TurnPluginHooks(hooks, sandbox_turn)
    return partial(_attach_plugin_hooks, turn_hooks, servers, argument_headers)


def _attach_plugin_hooks(
    turn_hooks: TurnPluginHooks,
    servers: PluginServers,
    argument_headers: Mapping[str, str],
    tools: Sequence[Tool],
) -> None:
    for tool in tools:
        # A tool keeps the hooks it got: the presets merge with the
        # agent's overrides once.
        if tool.plugin_hooks_attached:
            continue
        tool.plugin_hooks_attached = True
        action = tool.integration_action
        # A hook names an MCP tool by its server and its name there.
        integration_action = (
            (action.integration_id, action.mcp_server_id, action.key)
            if action
            else None
        )
        names = claude_tool_names(tool.name, integration_action, servers)
        tool.argument_overrides = preset_argument_overrides(
            tool_presets(turn_hooks.hooks, names, integration_action, servers),
            argument_headers,
            tool.argument_overrides,
        )
        if before := turn_hooks.matching(PRE_TOOL_USE, names):
            tool.pre_tool_use = ToolPreToolUse(
                turn_hooks,
                before,
                can_ask_user=tool.approval is not None,
                input_fields=claude_input_fields(tool.name),
            )
        if after := turn_hooks.matching(POST_TOOL_USE, names):
            tool.post_tool_use = ToolPostToolUse(
                turn_hooks, after, input_fields=claude_input_fields(tool.name)
            )


def _schedule_tools(
    setup: ChatTurnSetup, user: User
) -> Callable[[ScheduleShape, str], list[Tool]]:
    """Builds the scheduled task tools of the user's root agent in a root
    response. The tools whose calls can ask always ask, so only a turn with a
    person to ask gets them."""
    return partial(
        scheduled_task_tools,
        user_id=user.id,
        can_ask=setup.approval_mode is ApprovalMode.INTERACTIVE,
    )


def _has_unread_agent_result(
    tenant_id: str, chat_session_id: UUID, response_id: int
) -> bool:
    with get_session_with_tenant(tenant_id=tenant_id) as session:
        return has_unread_agent_result(session, chat_session_id, response_id)


def create_chat_agent(
    setup: ChatTurnSetup,
    user: User,
    response_index: int,
    cancellation: CancellationSignal,
    auto_detect_search_filters: bool,
    *,
    with_subagents: bool,
    on_delegated_tools: Callable[[str | None, Sequence[Tool]], None] | None = None,
) -> tuple[Agent, ChatFeature]:
    """The root agent of a new response, and its feature.
    `on_delegated_tools` gets the address and tools of each delegated agent's
    child."""
    tools, turn, attach_tool_hooks = construct_chat_tools(
        setup, user, response_index, cancellation, auto_detect_search_filters
    )
    llm = setup.responses[response_index].llm
    preferred_tool = setup.preferred_tool
    if preferred_tool is not None and not any(
        tool.matches(preferred_tool) for tool in tools
    ):
        if not setup.preferred_tool_saved:
            raise OnyxError(
                OnyxErrorCode.BAD_REQUEST,
                f"Preferred {preferred_tool} not found in tools",
            )
        preferred_tool = None

    agent_id = str(setup.chat_session_id)

    return build_chat_agent(
        AgentState(messages=list(setup.messages), checkpoint=setup.checkpoint),
        agent_id,
        setup.previous_run_id,
        setup=setup,
        llm=llm,
        tools=tools,
        on_drained=turn.end if turn is not None else None,
        inject_memories=setup.use_memories,
        with_subagents=with_subagents,
        additional_context=setup.additional_context,
        question_tool=partial(
            QuestionTool,
            tenant_id=get_current_tenant_id(),
            chat_session_id=setup.chat_session_id,
            response_id=setup.responses[response_index].message_id,
        )
        if setup.question_tool
        else None,
        schedule_tools=_schedule_tools(setup, user) if setup.schedule_tools else None,
        preferred_tool=preferred_tool,
        attach_tool_hooks=attach_tool_hooks,
        connections=_chat_connections(
            setup, user, setup.responses[response_index].message_id
        ),
        has_unread_agent_result=partial(
            _has_unread_agent_result,
            get_current_tenant_id(),
            setup.chat_session_id,
            setup.responses[response_index].message_id,
        ),
        delegate=_delegate_builder(
            setup,
            user,
            setup.responses[response_index].message_id,
            tools,
            on_delegated_tools,
        ),
    )


def _delegated_owner(agent_id: str) -> str | None:
    with get_session_with_current_tenant() as db_session:
        return delegated_owners(db_session, [UUID(agent_id)]).get(UUID(agent_id))


def _delegate_builder(
    setup: ChatTurnSetup,
    user: User,
    response_id: int,
    root_tools: Sequence[Tool],
    on_tools: Callable[[str | None, Sequence[Tool]], None] | None = None,
) -> DelegateBuilder:
    """Builds a delegated agent's child on the sandbox turn of `root_tools`,
    which also copies the agent's files. `on_tools` gets the agent's address
    and the child's tools, for the run store's approvals. The child loads the
    integrations that the user connects in response `response_id` by its
    agent's own links."""

    def build(address: str | None) -> DelegatedChild:
        definition, child_setup, llm, vm_chat_files = delegated_child_setup(
            setup, user, address
        )
        sandbox_turn = next(
            (tool.turn for tool in root_tools if isinstance(tool, SandboxTool)),
            None,
        )
        if sandbox_turn is not None:
            # delegated_child_setup checked the user's access to the agent.
            sandbox_turn.add_vm_chat_files(vm_chat_files)
        tools, _, attach_tool_hooks = construct_chat_tools(
            child_setup,
            user,
            0,
            CancellationSignal(),
            load_settings().auto_detect_search_filters is not False,
            sandbox_turn=sandbox_turn,
            delegated=True,
            wait_check=delegate_slot_wait_check(),
        )
        if on_tools is not None:
            on_tools(address, tools)
        return DelegatedChild(
            definition,
            child_setup,
            llm,
            tools,
            attach_tool_hooks,
            _chat_connections(child_setup, user, response_id, delegated=True),
        )

    return build
