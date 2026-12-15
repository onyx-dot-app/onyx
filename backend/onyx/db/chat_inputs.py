"""Pending agent and human messages. Callers own transactions and response leases.

A row is pending until a step or a new run consumes it; consuming deletes it.
"""

from collections.abc import Callable, Collection, Iterable
from uuid import UUID, uuid4

from sqlalchemy import (
    Select,
    and_,
    delete,
    exists,
    func,
    or_,
    select,
    type_coerce,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session, aliased, selectinload
from sqlalchemy.sql.elements import ColumnElement

from onyx.agents.models import (
    AgentInfo,
    AgentMessageReceipt,
    AgentMessageRequest,
    InputMessageMetadata,
    InputSource,
    MessageDelivery,
    RunFailure,
    RunFailureKind,
    RunStatus,
)
from onyx.chat.mention_models import Mention, PickedMentions
from onyx.chat.models import (
    AgentInboxWork,
    AgentResultState,
    AgentWait,
    ChatBranch,
    ChatInbox,
    PendingChatMessage,
    QueuedChatTurn,
)
from onyx.configs.chat_configs import CHAT_EXECUTION_TIMEOUT_S
from onyx.configs.constants import MessageType
from onyx.db.chat import (
    agent_session_path,
    configure_response_transaction__no_commit,
    get_owned_chat_session,
    get_selected_branch,
    parent_session_id,
    response_invocation,
    root_response_id,
    session_ancestors,
    update_chat_session_updated_at_timestamp,
)
from onyx.db.chat_checkpoint import (
    chat_has_checkpoint,
    check_checkpoint_owner__no_commit,
    resumable_parked_runs,
)
from onyx.db.chat_response import reserve_child_response__no_commit
from onyx.db.chat_subagents import (
    agent_metadata,
    latest_agent_response,
    latest_agent_responses,
    visible_agent,
)
from onyx.db.models import (
    ChatInput,
    ChatMessage,
    ChatResponseCheckpoint,
    ChatResponseItem,
    ChatSession,
    ToolCall,
    User,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.models import UserMessage
from onyx.llm.override_models import LLMOverride
from onyx.tools.tool_implementations.subagents.models import AgentWaitDetails
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import sanitize_string

logger = setup_logger()

MAX_PENDING_MESSAGES = 64
MAX_PENDING_MESSAGE_BYTES = 1024 * 1024
START_FAILED_MESSAGE = "The response could not start"
# A root response reserved for a turn has no status until its run starts.
_ACCEPTING_STATUSES = (None, RunStatus.RUNNING, RunStatus.SUSPENDED)


def lock_agent(session: Session, agent_id: str) -> ChatSession:
    configure_response_transaction__no_commit(session)
    # Serialize inbox changes without blocking response and tool foreign keys.
    agent = session.scalar(
        select(ChatSession)
        .where(ChatSession.id == UUID(agent_id))
        .with_for_update(key_share=True)
    )
    if agent is None:
        raise ValueError("Agent is unavailable")
    return agent


def can_start_input(
    delivery: MessageDelivery | None,
    target_response_id: int | None,
    latest_status: RunStatus | None,
    *,
    queue_paused: bool,
) -> bool:
    """Whether pending input starts its recipient's next run.

    A recipient without a previous run has no latest status. Stop pauses the
    queue, and a failed latest run holds it too; a step limit does not. While
    held, interruption and sends to an idle recipient still start.
    """
    if latest_status is not None and not latest_status.is_terminal:
        return False
    return (
        not (queue_paused or latest_status == RunStatus.ERROR)
        or delivery == MessageDelivery.INTERRUPT
        or (delivery == MessageDelivery.SEND and target_response_id is None)
    )


def pause_chat_queue__no_commit(session: Session, chat_session_id: UUID) -> None:
    """Record a Stop: queued turns wait until the next turn starts, and so do
    the integrations connected before the Stop."""
    lock_agent(session, str(chat_session_id)).queue_paused_at = func.now()
    session.execute(
        update(ChatInput)
        .where(
            ChatInput.recipient_session_id == chat_session_id,
            ChatInput.source == InputSource.CONNECTION,
        )
        .values(delivery=MessageDelivery.QUEUE)
    )


def agent_queue_paused(latest_status: RunStatus | None) -> bool:
    """An agent's queue waits after its latest run was stopped or interrupted."""
    return latest_status == RunStatus.CANCELLED


def wakes_for_results(
    latest_status: RunStatus | None,
    results: Iterable[AgentResultState],
    *,
    queue_paused: bool,
    waits: Callable[[], Collection[AgentWait]] | None = None,
) -> bool:
    """Whether unread finished results start an idle recipient's next run.

    A finished result that no wait holds starts it. A wait holds its results
    until none of its runs is active and no message that dispatch would start
    is queued for its agents; a result starts the run once every wait that
    holds it is released. `waits` is read only when a result could wake.
    """
    if (
        latest_status is None
        or not latest_status.is_terminal
        or latest_status == RunStatus.ERROR
        or queue_paused
    ):
        return False
    results = list(results)
    if not any(result.wakes_recipient for result in results):
        return False
    if waits is None:
        return True
    open_waits = waits()
    return any(
        result.wakes_recipient and not _held_by_open_wait(result, results, open_waits)
        for result in results
    )


def _held_by_open_wait(
    result: AgentResultState,
    results: Collection[AgentResultState],
    waits: Collection[AgentWait],
) -> bool:
    return any(
        wait.holds(result.agent_id, result.root_response_id)
        and (
            wait.queued
            or any(
                other.is_active and wait.holds(other.agent_id, other.root_response_id)
                for other in results
            )
        )
        for wait in waits
    )


def _dispatch_would_start(
    delivery: MessageDelivery | None,
    target_response_id: int | None,
    latest: ChatMessage | None,
) -> bool:
    """Whether dispatch would start a pending agent message's run now."""
    status = latest.response_status if latest else None
    return can_start_input(
        delivery, target_response_id, status, queue_paused=agent_queue_paused(status)
    )


def get_human_input_session(
    session: Session, chat_session_id: UUID, user: User
) -> ChatSession:
    """Authorize durable user input without granting shared-session write access."""
    if user.is_anonymous or user.id is None:
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, "Sign in to use queued messages")
    chat_session = get_owned_chat_session(chat_session_id, user.id, session)
    if chat_session is None or chat_session.deleted:
        raise OnyxError(OnyxErrorCode.SESSION_NOT_FOUND, "Chat session not found")
    if chat_session.incognito_record_mode is not None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Pending messages are unavailable in incognito chats",
        )
    return chat_session


def chat_message_content(message: str) -> str:
    """Sanitize and size-check text that the user sends into a running or
    waiting response: a pending message, or an answer to a question."""
    content = sanitize_string(message)
    if len(content.encode()) > MAX_PENDING_MESSAGE_BYTES:
        raise OnyxError(
            OnyxErrorCode.PAYLOAD_TOO_LARGE,
            f"A message can have at most {MAX_PENDING_MESSAGE_BYTES} bytes",
        )
    return content


def _pending_human_inputs(chat_session_id: UUID) -> Select[tuple[ChatInput]]:
    return (
        select(ChatInput)
        .where(
            ChatInput.recipient_session_id == chat_session_id,
            ChatInput.source == InputSource.HUMAN,
        )
        .order_by(ChatInput.id)
    )


def _pending_human_message(row: ChatInput) -> PendingChatMessage:
    if row.delivery is None:
        raise ValueError("Message is no longer pending")
    return PendingChatMessage(
        id=row.message_id,
        message=row.content,
        delivery=row.delivery,
        target_response_id=row.target_response_id,
        deep_research=row.deep_research,
        llm_override=row.llm_override,
        mentions=row.mentions,
    )


def _locked_human_input(
    session: Session, chat_session_id: UUID, message_id: str
) -> ChatInput:
    lock_agent(session, str(chat_session_id))
    row = session.scalar(
        _pending_human_inputs(chat_session_id)
        .where(ChatInput.message_id == message_id)
        .with_for_update(of=ChatInput)
    )
    if row is None:
        raise OnyxError(OnyxErrorCode.CONFLICT, "This message is no longer pending")
    return row


def submit_human_message__no_commit(
    session: Session,
    chat_session_id: UUID,
    *,
    message: str,
    delivery: MessageDelivery,
    target_response_id: int | None,
    turn_preparing: bool,
    deep_research: bool = False,
    llm_override: LLMOverride | None = None,
    mentions: list[Mention],
    argument_headers: dict[str, str] | None = None,
) -> PendingChatMessage:
    """Store text after authorization. Only `send` binds to a running response.

    A send without a target goes to the selected response. A send to a response
    that no longer accepts input waits in the queue instead, unless a turn is
    preparing: then it stays an untargeted send, and the turn's response
    reservation takes it.
    """
    lock_agent(session, str(chat_session_id))
    selected, branch = get_selected_branch(session, chat_session_id)
    target = selected
    if target_response_id is not None and (
        selected is None or target_response_id != selected.id
    ):
        target = session.get(ChatMessage, target_response_id)
        if (
            target is None
            or target.chat_session_id != chat_session_id
            or target.message_type != MessageType.ASSISTANT
        ):
            raise OnyxError(
                OnyxErrorCode.CONFLICT, "The target is not a current response"
            )
        # A running sibling of the selected response can still receive a send;
        # any other target must be on the selected branch.
        if (
            target.response_status in _ACCEPTING_STATUSES
            and (
                selected is None
                or target.parent_message_id != selected.parent_message_id
            )
        ) or (
            target.response_status not in _ACCEPTING_STATUSES
            and target.id not in branch.message_ids
        ):
            raise OnyxError(
                OnyxErrorCode.CONFLICT, "The target is not a current response"
            )
    if delivery == MessageDelivery.SEND and (
        target is None or target.response_status not in _ACCEPTING_STATUSES
    ):
        if turn_preparing:
            target = None
        else:
            delivery = MessageDelivery.QUEUE
    pending_count = session.scalar(
        select(func.count()).select_from(
            _pending_human_inputs(chat_session_id).subquery()
        )
    )
    if pending_count is not None and pending_count >= MAX_PENDING_MESSAGES:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Chat message queue is full")
    row = ChatInput(
        recipient_session_id=chat_session_id,
        message_id=str(uuid4()),
        source=InputSource.HUMAN,
        target_response_id=target.id
        if delivery == MessageDelivery.SEND and target is not None
        else None,
        delivery=delivery,
        content=chat_message_content(message),
        deep_research=deep_research,
        llm_override=llm_override,
        mentions=mentions,
        argument_headers=argument_headers,
    )
    session.add(row)
    update_chat_session_updated_at_timestamp(chat_session_id, session)
    session.flush()
    return _pending_human_message(row)


def queued_argument_headers(
    session: Session, chat_session_id: UUID, message_id: str
) -> dict[str, str] | None:
    """The header values that the request that queued the message sent for
    tool argument overrides. None: the message saved none."""
    return session.scalar(
        select(ChatInput.argument_headers).where(
            ChatInput.recipient_session_id == chat_session_id,
            ChatInput.message_id == message_id,
            ChatInput.source == InputSource.HUMAN,
        )
    )


def has_chat_inputs(session: Session, chat_session_id: UUID) -> bool:
    """Whether any inbox row belongs to this conversation, including its agents.

    Without one, the conversation has no queued turn and no running child.
    """
    addressed = (
        select(ChatInput.id)
        .where(ChatInput.recipient_session_id == chat_session_id)
        .exists()
    )
    descendant = (
        select(ChatInput.id)
        .join(ChatMessage, ChatMessage.id == ChatInput.root_response_id)
        .where(ChatMessage.chat_session_id == chat_session_id)
        .exists()
    )
    return bool(session.scalar(select(or_(addressed, descendant))))


def list_human_messages(
    session: Session, chat_session_id: UUID
) -> list[PendingChatMessage]:
    return [
        _pending_human_message(row)
        for row in session.scalars(_pending_human_inputs(chat_session_id))
    ]


def withdraw_human_message__no_commit(
    session: Session, chat_session_id: UUID, message_id: str
) -> PendingChatMessage:
    """Withdraw before acceptance; callers commit before returning text to an editor."""
    row = _locked_human_input(session, chat_session_id, message_id)
    pending = _pending_human_message(row)
    session.delete(row)
    return pending


def interrupt_human_message__no_commit(
    session: Session, chat_session_id: UUID, message_id: str
) -> PendingChatMessage:
    """Make the message start next, after the caller stops current work."""
    row = _locked_human_input(session, chat_session_id, message_id)
    row.delivery = MessageDelivery.INTERRUPT
    session.flush()
    return _pending_human_message(row)


def next_queued_turn(
    session: Session,
    chat_session_id: UUID,
    selected: ChatMessage | None,
    branch: ChatBranch,
    results: Iterable[AgentResultState],
) -> QueuedChatTurn | None:
    """Read the next root turn on the selected branch from `get_selected_branch`.

    `results` are the branch's unread child results; those for the root wake it,
    subject to the root's waits. Acceptance rechecks the turn under the session
    lock.
    """
    if selected is None and len(branch.message_ids) > 1:
        # Only the root message, or a response, can precede the next question.
        return None
    # Responses saved before status tracking have no status but are finished.
    status = (
        None if selected is None else selected.response_status or RunStatus.COMPLETE
    )
    parent_response_id = selected.id if selected is not None else None
    row = session.scalar(
        _pending_human_inputs(chat_session_id)
        .order_by(None)
        .order_by(
            (ChatInput.delivery == MessageDelivery.INTERRUPT).desc(), ChatInput.id
        )
        .limit(1)
    )
    paused = (
        session.scalar(
            select(ChatSession.queue_paused_at).where(ChatSession.id == chat_session_id)
        )
        is not None
    )
    if row is not None and can_start_input(
        row.delivery, row.target_response_id, status, queue_paused=paused
    ):
        return QueuedChatTurn(
            parent_response_id=parent_response_id,
            message=_pending_human_message(row),
        )
    # A connect card does not pause the turn, so an integration that the user
    # connected after the turn ended starts a hidden follow-up turn. One
    # connected before a Stop (`queue`) waits for the user's next turn, and
    # so does every one after a failed turn, so a failed follow-up does not
    # start again.
    if (
        status is not None
        and status.is_terminal
        and status != RunStatus.ERROR
        and session.scalar(
            select(
                exists().where(
                    ChatInput.recipient_session_id == chat_session_id,
                    ChatInput.source == InputSource.CONNECTION,
                    ChatInput.delivery == MessageDelivery.SEND,
                )
            )
        )
    ):
        return QueuedChatTurn(parent_response_id=parent_response_id, message=None)
    root_results = [
        result for result in results if result.recipient_id == chat_session_id
    ]
    if wakes_for_results(
        status,
        root_results,
        queue_paused=paused,
        waits=lambda: agent_waits(session, chat_session_id, branch),
    ):
        return QueuedChatTurn(parent_response_id=parent_response_id, message=None)
    return None


def _has_checkpoint(session: Session, response_id: int) -> bool:
    return bool(
        session.scalar(
            select(
                exists().where(ChatResponseCheckpoint.chat_message_id == response_id)
            )
        )
    )


def read_chat_inbox(session: Session, chat_session_id: UUID) -> ChatInbox:
    """Read the selected branch's running children and the work that can start.

    The next root turn starts through chat admission. Child work starts in a
    chat turn that hosts agents on the branch.
    """
    selected, branch = get_selected_branch(session, chat_session_id)
    inbox = ChatInbox(
        branch=branch,
        selected_response_id=selected.id if selected else None,
        selected_response_status=selected.response_status if selected else None,
    )
    has_inputs = has_chat_inputs(session, chat_session_id)
    # A parked agent has a result row, so only a parked root response can wait
    # in a chat without inbox rows.
    if has_inputs or chat_has_checkpoint(session, chat_session_id):
        inbox.resumable_runs = resumable_parked_runs(session, chat_session_id)
    if selected is not None and (
        selected.response_status == RunStatus.RUNNING
        or (
            selected.response_status == RunStatus.SUSPENDED
            and not _has_checkpoint(session, selected.id)
        )
    ):
        inbox.running_response_ids.append(selected.id)
    # Only conversations with inbox rows have queued turns or child work.
    if not has_inputs:
        return inbox
    inbox.results = agent_result_states(session, branch.message_ids)
    inbox.running_response_ids.extend(
        result.response_id for result in inbox.results if result.is_running
    )
    inbox.next_turn = next_queued_turn(
        session, chat_session_id, selected, branch, inbox.results
    )
    rows = [
        row
        for row in pending_inputs(session, branch)
        # Agent messages never start a root run.
        if row.recipient_session_id != chat_session_id
    ]
    result_agents = {
        str(result.recipient_id)
        for result in inbox.results
        if result.status.is_terminal and result.recipient_id != chat_session_id
    }
    latest_by_agent = latest_agent_responses(
        session, branch, {str(row.recipient_session_id) for row in rows} | result_agents
    )
    # A message for the agent's latest run waits until that run finishes.
    for row in sorted(rows, key=lambda item: item.target_response_id is not None):
        agent_id = str(row.recipient_session_id)
        latest = latest_by_agent.get(agent_id)
        if agent_id in {work.agent_id for work in inbox.child_work}:
            continue
        if not _dispatch_would_start(row.delivery, row.target_response_id, latest):
            # A parked run has no owner to lose.
            if (
                latest is not None
                and latest.response_status is not None
                and not latest.response_status.is_terminal
                and not (
                    latest.response_status == RunStatus.SUSPENDED
                    and _has_checkpoint(session, latest.id)
                )
            ):
                inbox.waiting_response_ids.append(latest.id)
            continue
        if row.max_steps is None:
            raise ValueError("Pending agent message has no step limit")
        parent_run_id, parent_message_id, parent_tool_call_id = _invocation_ids(
            row.invoking_tool_call
        )
        inbox.child_work.append(
            AgentInboxWork(
                agent_id=agent_id,
                message=UserMessage(id=row.message_id, content=row.content),
                max_steps=row.max_steps,
                total_timeout_s=row.total_timeout_s,
                parent_run_id=parent_run_id,
                parent_message_id=parent_message_id,
                parent_tool_call_id=parent_tool_call_id,
            )
        )
    for agent_id in sorted(
        result_agents - {work.agent_id for work in inbox.child_work}
    ):
        latest = latest_by_agent.get(agent_id)
        if latest is None or not wakes_for_results(
            latest.response_status,
            (
                result
                for result in inbox.results
                if str(result.recipient_id) == agent_id
            ),
            queue_paused=agent_queue_paused(latest.response_status),
        ):
            continue
        parent_run_id, parent_message_id, parent_tool_call_id = _invocation_ids(
            response_invocation(latest)
        )
        inbox.child_work.append(
            AgentInboxWork(
                agent_id=agent_id,
                message=None,
                max_steps=None,
                total_timeout_s=CHAT_EXECUTION_TIMEOUT_S,
                parent_run_id=parent_run_id,
                parent_message_id=parent_message_id,
                parent_tool_call_id=parent_tool_call_id,
            )
        )
    return inbox


def accept_queued_turn__no_commit(
    session: Session, chat_session_id: UUID, turn: QueuedChatTurn
) -> None:
    """Consume the expected turn in the transaction that starts it."""
    lock_agent(session, str(chat_session_id))
    selected, branch = get_selected_branch(session, chat_session_id)
    current = next_queued_turn(
        session,
        chat_session_id,
        selected,
        branch,
        agent_result_states(session, branch.message_ids, chat_session_id),
    )
    if (
        current is None
        or current.parent_response_id != turn.parent_response_id
        or (current.message.id if current.message else None)
        != (turn.message.id if turn.message else None)
    ):
        raise OnyxError(
            OnyxErrorCode.CONFLICT, "The queued chat input is no longer next"
        )
    if turn.message is not None:
        session.execute(
            delete(ChatInput).where(
                ChatInput.recipient_session_id == chat_session_id,
                ChatInput.message_id == turn.message.id,
                ChatInput.source == InputSource.HUMAN,
            )
        )


def _results_on_branch(branch_ids: Collection[int]) -> ColumnElement[bool]:
    """Child result rows whose spawning root response is on the branch."""
    return and_(
        ChatInput.source == InputSource.AGENT_RESULT,
        ChatInput.root_response_id.in_(branch_ids),
    )


def agent_result_states(
    session: Session,
    visible_ids: Collection[int],
    recipient_id: UUID | None = None,
) -> list[AgentResultState]:
    """Unread child results whose spawning root response is on the branch."""
    query = (
        select(
            ChatInput.recipient_session_id.label("recipient_id"),
            ChatMessage.chat_session_id.label("agent_id"),
            ChatMessage.id.label("response_id"),
            ChatInput.root_response_id.label("root_response_id"),
            ChatMessage.response_status.label("status"),
            ChatMessage.response_failure.label("failure"),
            and_(
                ChatMessage.response_status == RunStatus.SUSPENDED,
                ChatResponseCheckpoint.chat_message_id.is_not(None),
            ).label("parked"),
        )
        .join(ChatMessage, ChatMessage.id == ChatInput.source_response_id)
        .outerjoin(
            ChatResponseCheckpoint,
            ChatResponseCheckpoint.chat_message_id == ChatMessage.id,
        )
        .where(_results_on_branch(visible_ids))
        .order_by(ChatInput.id)
    )
    if recipient_id is not None:
        query = query.where(ChatInput.recipient_session_id == recipient_id)
    return [
        AgentResultState.model_validate(row)
        for row in session.execute(query).mappings()
    ]


def agent_waits(
    session: Session, chat_session_id: UUID, branch: ChatBranch
) -> list[AgentWait]:
    """The root's wait calls on the branch that can hold unread results.

    Calls before the oldest unread result's root response hold nothing, so
    they are skipped.
    """
    oldest_result_root = (
        select(func.min(ChatInput.root_response_id))
        .where(
            ChatInput.recipient_session_id == chat_session_id,
            _results_on_branch(branch.message_ids),
        )
        .scalar_subquery()
    )
    calls = session.execute(
        select(ToolCall.parent_chat_message_id, ToolCall.result).where(
            ToolCall.chat_session_id == chat_session_id,
            ToolCall.parent_chat_message_id.in_(branch.message_ids),
            ToolCall.parent_chat_message_id >= oldest_result_root,
            type_coerce(ToolCall.result, JSONB)["details"]["type"].astext
            == AgentWaitDetails.model_fields["type"].default,
        )
    ).all()
    if not calls:
        return []
    # Messages to the root's agents; those that dispatch would start hold a wait.
    spawner = aliased(ChatMessage)
    messages = session.execute(
        select(
            ChatInput.recipient_session_id,
            ChatInput.root_response_id,
            ChatInput.delivery,
            ChatInput.target_response_id,
        )
        .join(ChatSession, ChatSession.id == ChatInput.recipient_session_id)
        .join(spawner, spawner.id == ChatSession.spawned_by_message_id)
        .where(
            ChatInput.source == InputSource.AGENT,
            ChatInput.root_response_id.in_(branch.message_ids),
            spawner.chat_session_id == chat_session_id,
        )
    ).all()
    latest = latest_agent_responses(
        session, branch, {str(recipient) for recipient, *_ in messages}
    )
    starting = [
        (recipient, root_id)
        for recipient, root_id, delivery, target_id in messages
        if _dispatch_would_start(delivery, target_id, latest.get(str(recipient)))
    ]
    waits: list[AgentWait] = []
    for response_id, result in calls:
        if (
            response_id is None
            or result is None
            or not isinstance(result.details, AgentWaitDetails)
        ):
            continue
        wait = AgentWait(
            response_id=response_id,
            agent_ids=frozenset(UUID(agent_id) for agent_id in result.details.agent_ids)
            if result.details.agent_ids is not None
            else None,
            queued=False,
        )
        wait.queued = any(
            wait.holds(recipient, root_id) for recipient, root_id in starting
        )
        waits.append(wait)
    return waits


def active_agent_response_ids(
    session: Session,
    branch_ids: Collection[int],
    agent_ids: Collection[UUID] | None = None,
) -> list[int]:
    """The branch's active background agents, as `AgentResultState.is_active`
    defines them, of `agent_ids` when given."""
    return [
        result.response_id
        for result in agent_result_states(session, branch_ids)
        if result.is_active and (agent_ids is None or result.agent_id in agent_ids)
    ]


def drop_agent_work__no_commit(
    session: Session,
    branch: ChatBranch,
    agent_ids: Collection[UUID] | None = None,
) -> None:
    """Delete the branch's pending work for agents below the root, or for
    `agent_ids` when given.

    Their queued messages and unread child results would start runs after a
    Stop. Results for the root, or for an agent outside `agent_ids`, stay; it
    reads them at its next step. Caller holds the chat lock.
    """
    query = delete(ChatInput).where(
        ChatInput.root_response_id.in_(branch.message_ids),
        ChatInput.recipient_session_id != branch.chat_session_id,
        ChatInput.source.in_((InputSource.AGENT, InputSource.AGENT_RESULT)),
    )
    if agent_ids is not None:
        query = query.where(ChatInput.recipient_session_id.in_(agent_ids))
    session.execute(query)


def withdraw_agent_result__no_commit(session: Session, response_id: int) -> None:
    """Drop an interrupted run's result unless the run already finished.

    The recipient's lock orders this against the step that would accept it.
    """
    recipient_id = session.scalar(
        select(ChatInput.recipient_session_id).where(
            ChatInput.source == InputSource.AGENT_RESULT,
            ChatInput.source_response_id == response_id,
        )
    )
    if recipient_id is None:
        return
    lock_agent(session, str(recipient_id))
    status = session.scalar(
        select(ChatMessage.response_status).where(ChatMessage.id == response_id)
    )
    if status is not None and status.is_terminal:
        return
    session.execute(
        delete(ChatInput).where(
            ChatInput.source == InputSource.AGENT_RESULT,
            ChatInput.source_response_id == response_id,
        )
    )


def _branch_pending_inputs(
    session: Session, branch: ChatBranch, agent_id: str | None = None
) -> Select[tuple[ChatInput]]:
    """Agent messages whose sender's root response is on the branch."""
    query = (
        select(ChatInput)
        .where(
            ChatInput.source == InputSource.AGENT,
            ChatInput.root_response_id.in_(branch.message_ids),
        )
        .order_by(ChatInput.id)
    )
    if agent_id is not None:
        visible_agent(session, branch, agent_id)
        query = query.where(ChatInput.recipient_session_id == UUID(agent_id))
    return query


def pending_inputs(
    session: Session, branch: ChatBranch, agent_id: str | None = None
) -> list[ChatInput]:
    return list(
        session.scalars(
            _branch_pending_inputs(session, branch, agent_id).options(
                selectinload(ChatInput.invoking_tool_call)
            )
        )
    )


def enqueue_message(
    session: Session,
    branch: ChatBranch,
    request: AgentMessageRequest,
    root_message_id: int,
) -> AgentMessageReceipt:
    if not isinstance(request.message.content, str):
        raise ValueError("Agent messages must contain text only")
    if request.agent_id == request.parent_id:
        raise ValueError("An agent cannot message itself")
    recipient = lock_agent(session, request.agent_id)
    pending_count = session.scalar(
        select(func.count()).select_from(
            _branch_pending_inputs(session, branch, request.agent_id).subquery()
        )
    )
    if pending_count is not None and pending_count >= MAX_PENDING_MESSAGES:
        raise ValueError("Agent message queue is full")
    invocation = session.scalar(
        select(ToolCall)
        .join(
            ChatResponseItem,
            (ChatResponseItem.chat_message_id == ToolCall.parent_chat_message_id)
            & (ChatResponseItem.step_index == ToolCall.turn_number),
        )
        .where(
            ToolCall.parent_chat_message_id == int(request.parent_run_id),
            ToolCall.tool_call_id == request.parent_tool_call_id,
            ChatResponseItem.id == request.parent_message_id,
            ToolCall.chat_session_id == UUID(request.parent_id),
        )
    )
    if invocation is None:
        raise ValueError("Agent message has no saved invoking tool")
    latest = latest_agent_response(session, branch, request.agent_id)
    accepting = latest is not None and latest.response_status in _ACCEPTING_STATUSES
    if recipient.spawned_by_message_id is None:
        # The root reads agent messages at its next step and never starts a run for them.
        delivery = MessageDelivery.SEND
        target_id = None
    else:
        delivery = request.delivery
        target_id = (
            latest.id
            if latest is not None and (delivery == MessageDelivery.QUEUE or accepting)
            else None
        )
        if recipient.restoration_config is None and (
            delivery == MessageDelivery.QUEUE or target_id is None
        ):
            raise ValueError(
                "This agent cannot start another run after its resources are released"
            )
    content = chat_message_content(request.message.content)
    if parent_session_id(session, recipient) != UUID(request.parent_id):
        sender = session.get(ChatSession, UUID(request.parent_id))
        if sender is None:
            raise ValueError("Message sender is unavailable")
        content = (
            f"Message from agent {agent_session_path(session, sender)}:\n{content}"
        )
    row = ChatInput(
        recipient_session_id=UUID(request.agent_id),
        message_id=request.message.id or str(uuid4()),
        source=InputSource.AGENT,
        invoking_tool_call_id=invocation.id,
        source_response_id=invocation.parent_chat_message_id,
        target_response_id=target_id,
        root_response_id=root_message_id,
        delivery=delivery,
        content=content,
        max_steps=request.max_steps,
        total_timeout_s=request.total_timeout_s,
    )
    session.add(row)
    session.flush()
    return AgentMessageReceipt(
        id=row.message_id,
        run_id=str(latest.id)
        if latest is not None and (target_id is not None or accepting)
        else None,
    )


def _sends(run_id: int, root_branch: Collection[int] | None) -> ColumnElement[bool]:
    """Messages a running agent reads; the root also reads untargeted agent messages."""
    targeted = and_(
        ChatInput.target_response_id == run_id,
        ChatInput.delivery == MessageDelivery.SEND,
    )
    if root_branch is None:
        return targeted
    return or_(
        targeted,
        and_(
            ChatInput.source == InputSource.AGENT,
            ChatInput.target_response_id.is_(None),
            ChatInput.root_response_id.in_(root_branch),
        ),
    )


def _connections(run_id: int) -> ColumnElement[bool]:
    """The connection inputs that a root run reads: its own, the untargeted
    ones, and those of a root that no longer runs, which the chat's next
    turn reads."""
    target = aliased(ChatMessage)
    return and_(
        ChatInput.source == InputSource.CONNECTION,
        or_(
            ChatInput.target_response_id.is_(None),
            ChatInput.target_response_id == run_id,
            ~exists().where(
                target.id == ChatInput.target_response_id,
                target.response_status == RunStatus.RUNNING,
            ),
        ),
    )


def read_run_inputs(
    session: Session,
    agent_id: str,
    run_id: str,
    root_branch: Collection[int] | None,
    result_branch: Collection[int] | None,
    *,
    follow_up: bool = False,
    with_connections: bool = False,
) -> tuple[list[UserMessage], list[AgentResultState]]:
    """Read messages sent to a run and, with `result_branch`, its unread child results.

    One query reads both. Results are returned as states; the caller reads the
    output of finished ones. A root `follow_up` that answers unread results
    leaves results that an open wait holds for the wait's own follow-up. A
    root `with_connections` also reads the integrations that the user
    connected from a connect card of the chat.
    """
    reads = _sends(int(run_id), root_branch)
    if with_connections and root_branch is not None:
        reads = or_(reads, _connections(int(run_id)))
    if result_branch is not None:
        reads = or_(reads, _results_on_branch(result_branch))
    rows = session.execute(
        select(
            ChatInput,
            ChatMessage.chat_session_id,
            ChatMessage.response_status,
            ChatMessage.response_failure,
        )
        .outerjoin(ChatMessage, ChatMessage.id == ChatInput.source_response_id)
        .where(ChatInput.recipient_session_id == UUID(agent_id), reads)
        .order_by(ChatInput.id)
    ).all()
    messages: list[UserMessage] = []
    results: list[AgentResultState] = []
    for row, source_agent_id, status, failure in rows:
        if row.source == InputSource.AGENT_RESULT:
            if (
                row.source_response_id is None
                or row.root_response_id is None
                or source_agent_id is None
                or status is None
            ):
                raise ValueError("Agent result has no source response")
            results.append(
                AgentResultState(
                    recipient_id=row.recipient_session_id,
                    agent_id=source_agent_id,
                    response_id=row.source_response_id,
                    root_response_id=row.root_response_id,
                    status=status,
                    failure=failure,
                )
            )
            continue
        messages.append(
            UserMessage(
                id=row.message_id,
                content=row.content,
                metadata=InputMessageMetadata(
                    source=row.source,
                    source_run_id=str(row.source_response_id)
                    if row.source_response_id is not None
                    else None,
                    content_metadata=PickedMentions(mentions=row.mentions)
                    if row.mentions
                    else None,
                ),
            )
        )
    if follow_up and root_branch is not None and results:
        waits = agent_waits(
            session,
            UUID(agent_id),
            ChatBranch(chat_session_id=UUID(agent_id), message_ids=list(root_branch)),
        )
        results = [
            result
            for result in results
            if not _held_by_open_wait(result, results, waits)
        ]
    return messages, results


def consume_inputs__no_commit(
    session: Session,
    run_id: int,
    messages: list[UserMessage],
    visible_ids: Collection[int],
    *,
    ownership_version: int | None,
) -> bool:
    """Delete the pending rows of a step's inputs; false when one is gone.

    The caller writes the step's accepted inputs in this transaction, so each
    pending message is accepted exactly once.
    """
    response = session.get(ChatMessage, run_id)
    if response is None:
        raise ValueError("Response is unavailable")
    lock_agent(session, str(response.chat_session_id))
    check_checkpoint_owner__no_commit(session, run_id, ownership_version)
    pending_ids = {
        message.id
        for message in messages
        if isinstance(message.metadata, InputMessageMetadata) and message.id is not None
    }
    if not pending_ids:
        return True
    consumed = session.scalars(
        delete(ChatInput)
        .where(
            ChatInput.recipient_session_id == response.chat_session_id,
            ChatInput.message_id.in_(pending_ids),
            or_(
                _results_on_branch(visible_ids),
                _sends(run_id, visible_ids),
                _connections(run_id),
            ),
        )
        .returning(ChatInput.message_id)
    ).all()
    return set(consumed) == pending_ids


def _invocation_ids(invocation: ToolCall | None) -> tuple[str, str, str]:
    """The parent run, assistant message, and tool call identities of an invocation."""
    if invocation is None or invocation.parent_chat_message_id is None:
        raise ValueError("Agent input has no invoking execution")
    return (
        str(invocation.parent_chat_message_id),
        f"{invocation.parent_chat_message_id}:{invocation.turn_number}",
        invocation.tool_call_id,
    )


def reserve_inbox_run__no_commit(
    session: Session,
    branch: ChatBranch,
    agent: AgentInfo,
    *,
    message_id: str | None,
    previous_run_id: str | None,
    parent_ids: tuple[str, str, str] | None,
) -> tuple[int, int] | None:
    """Start an idle child's next run from its inbox; None when that work changed.

    A message becomes the run's USER question and leaves the inbox. Without a
    message, the run answers its unread results under a hidden AGENT_RESULTS
    question, and its first step consumes them. The run belongs to the newer
    root response of its sender's turn and its predecessor's turn.
    """
    lock_agent(session, agent.id)
    latest = latest_agent_response(session, branch, agent.id)
    if (str(latest.id) if latest else None) != previous_run_id:
        return None
    instruction: UserMessage | None = None
    row: ChatInput | None = None
    if message_id is not None:
        row = session.scalar(
            _branch_pending_inputs(session, branch, agent.id)
            .where(ChatInput.message_id == message_id)
            .options(selectinload(ChatInput.invoking_tool_call))
        )
        latest_status = latest.response_status if latest else None
        if row is None or not can_start_input(
            row.delivery,
            row.target_response_id,
            latest_status,
            queue_paused=agent_queue_paused(latest_status),
        ):
            return None
        ids = _invocation_ids(row.invoking_tool_call)
        instruction = UserMessage(id=row.message_id, content=row.content)
    else:
        if latest is None or not wakes_for_results(
            latest.response_status,
            agent_result_states(session, branch.message_ids, UUID(agent.id)),
            queue_paused=agent_queue_paused(latest.response_status),
        ):
            return None
        ids = _invocation_ids(response_invocation(latest))
    if parent_ids is not None and parent_ids != ids:
        raise ValueError("Agent input changed its invocation")
    parent = session.get(ChatMessage, int(ids[0]))
    if parent is None:
        raise ValueError("Message sender is unavailable")
    roots = {root_response_id(session, parent)}
    if latest is not None:
        roots.add(root_response_id(session, latest))
    if not roots <= set(branch.message_ids):
        return None
    # Both roots are on this branch, newest first, so the first is their descendant.
    root_id = min(roots, key=branch.message_ids.index)
    response_id = reserve_child_response__no_commit(
        session,
        root_id,
        agent=agent,
        instruction=instruction,
        previous_response_id=latest.id if latest else None,
        parent_response_id=int(ids[0]),
        parent_message_id=ids[1],
        parent_tool_call_id=ids[2],
        # Nothing waits on an inbox run, so its spawner receives the result.
        delivers_result=True,
    )
    if row is not None:
        session.delete(row)
    return response_id, root_id


def fail_response_start__no_commit(
    session: Session,
    response_id: int,
    failure_message: str = START_FAILED_MESSAGE,
) -> None:
    """Record that reserved work could not start, so it does not retry forever.
    An answer that never started is no deep research run, so its mark goes."""
    response = session.get(ChatMessage, response_id)
    if (
        response is None
        or response.response_items
        or response.response_status not in (None, RunStatus.RUNNING)
    ):
        return
    response.response_status = RunStatus.ERROR
    response.response_failure = RunFailure(
        kind=RunFailureKind.EXECUTION, message=failure_message
    )
    response.is_deep_research = False


def fail_inbox_start__no_commit(
    session: Session,
    branch: ChatBranch,
    agent_id: str,
    message_id: str | None,
    failure_message: str = START_FAILED_MESSAGE,
) -> None:
    """Consume inbox work that could not start, so it does not retry.

    The work becomes a failed run. When even that reservation fails, the work is
    dropped: the message, or the agent's finished results on the branch.
    """
    agent = lock_agent(session, agent_id)
    try:
        with session.begin_nested():
            latest = latest_agent_response(session, branch, agent_id)
            reserved = reserve_inbox_run__no_commit(
                session,
                branch,
                agent_metadata(
                    agent,
                    session_ancestors(session, [agent.id]),
                    latest.id if latest else None,
                    latest.response_status if latest else None,
                ),
                message_id=message_id,
                previous_run_id=str(latest.id) if latest else None,
                parent_ids=None,
            )
            if reserved is not None:
                fail_response_start__no_commit(session, reserved[0], failure_message)
        return
    except ValueError:
        logger.exception("Could not record failed inbox work; dropping it")
    work = (
        and_(
            ChatInput.source == InputSource.AGENT,
            ChatInput.message_id == message_id,
        )
        if message_id is not None
        else and_(
            _results_on_branch(branch.message_ids),
            ChatInput.source_response_id.in_(
                select(ChatMessage.id).where(
                    ChatMessage.response_status.in_(
                        [status for status in RunStatus if status.is_terminal]
                    )
                )
            ),
        )
    )
    session.execute(
        delete(ChatInput).where(
            ChatInput.recipient_session_id == UUID(agent_id),
            ChatInput.root_response_id.in_(branch.message_ids),
            work,
        )
    )


CONNECTION_MESSAGE_PREFIX = "connection:"


def connected_integration_id(message_id: str | None) -> int | None:
    """The integration of a connection input's message ID
    (`connection:<integration id>:<unique suffix>`); None for another input."""
    if message_id is None or not message_id.startswith(CONNECTION_MESSAGE_PREFIX):
        return None
    integration, _, _ = message_id.removeprefix(CONNECTION_MESSAGE_PREFIX).partition(
        ":"
    )
    return int(integration) if integration.isdigit() else None


def enqueue_connection__no_commit(
    session: Session, chat_session_id: UUID, integration_id: int, content: str
) -> None:
    """Tell the chat's root agent that the user connected the integration.
    Each running root reads its own input at its next step, so each model of
    a multi-model turn learns of it; with no running root, the input starts a
    hidden follow-up turn. It replaces an input of the integration that still
    waits."""
    lock_agent(session, str(chat_session_id))
    prefix = f"{CONNECTION_MESSAGE_PREFIX}{integration_id}:"
    session.execute(
        delete(ChatInput).where(
            ChatInput.recipient_session_id == chat_session_id,
            ChatInput.source == InputSource.CONNECTION,
            ChatInput.message_id.startswith(prefix, autoescape=True),
        )
    )
    running: list[int | None] = list(
        session.scalars(
            select(ChatMessage.id).where(
                ChatMessage.chat_session_id == chat_session_id,
                ChatMessage.message_type == MessageType.ASSISTANT,
                ChatMessage.response_status == RunStatus.RUNNING,
            )
        )
    )
    session.add_all(
        ChatInput(
            recipient_session_id=chat_session_id,
            # Unique, so a reader can delete it by ID alone.
            message_id=f"{prefix}{uuid4().hex}",
            source=InputSource.CONNECTION,
            delivery=MessageDelivery.SEND,
            target_response_id=root_id,
            content=content,
        )
        for root_id in running or [None]
    )
    session.flush()


def drop_connection_inputs__no_commit(
    session: Session, message_ids: Collection[str]
) -> None:
    """Delete connection inputs that the agent reads and ignores: it was
    already told of the integration, or its sign-in no longer works."""
    session.execute(
        delete(ChatInput).where(
            ChatInput.source == InputSource.CONNECTION,
            ChatInput.message_id.in_(message_ids),
        )
    )
