"""Admission and accounting for a conversation's goal-driven follow-ups."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from onyx.agents.models import RunStatus
from onyx.chat.goal_models import GoalRunSettings
from onyx.chat.models import ChatInbox, QueuedChatTurn
from onyx.configs.constants import MessageType
from onyx.db.chat import (
    RESERVED_RESPONSE_TEXT,
    reconcile_selected_goal__no_commit,
)
from onyx.db.chat_inputs import lock_agent, read_chat_inbox
from onyx.db.models import ChatGoal, ChatGoalTurn, ChatMessage, ChatSession
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

# Bound unattended work even when a provider omits token counts.
MAX_GOAL_AUTOMATIC_TURNS = 50


def next_root_turn(
    session: Session, inbox: ChatInbox
) -> tuple[QueuedChatTurn | None, ChatGoal | None]:
    """Choose the next root turn. Human input wins; a goal owns result-driven work at its tip."""
    candidate = inbox.next_turn
    if candidate is not None and candidate.message is not None:
        return candidate, None
    branch = inbox.branch
    # Goal controls and agent spawns take the chat lock first. A chat without
    # an active goal needs no lock or branch reconciliation.
    chat = session.scalar(
        select(ChatSession)
        .join(ChatGoal, ChatGoal.chat_session_id == ChatSession.id)
        .where(ChatSession.id == branch.chat_session_id, ChatGoal.status == "active")
        .with_for_update(of=ChatSession, key_share=True)
        .execution_options(populate_existing=True)
    )
    if chat is None:
        return candidate, None
    goal = reconcile_selected_goal__no_commit(session, branch.chat_session_id)
    if goal is None:
        return candidate, None
    # The inbox can predate a branch change. Discard stale deliveries and
    # return the newly paused row so the caller cancels work after reservation.
    if (
        goal.status != "active"
        or not branch.message_ids
        or goal.tip_message_id != branch.message_ids[0]
    ):
        return None, goal
    if candidate is None and (
        inbox.running_response_ids
        or inbox.child_work
        or inbox.waiting_response_ids
        or inbox.resumable_runs
        or any(not result.status.is_terminal for result in inbox.results)
    ):
        return None, goal
    tip = session.get(ChatMessage, goal.tip_message_id)
    if tip is None:
        return None, goal
    if chat.queue_paused_at is not None:
        status, reason = "paused", "The user stopped chat work."
    elif tip.response_status == RunStatus.SUSPENDED:
        return None, goal
    elif tip.response_status == RunStatus.CANCELLED and not goal.resume_failed_tip:
        status, reason = "paused", "The preceding response was interrupted."
    elif tip.response_status == RunStatus.ERROR and not goal.resume_failed_tip:
        status, reason = "blocked", tip.error or "The preceding response failed."
    elif (
        tip.message_type == MessageType.ASSISTANT
        and tip.response_status is None
        and tip.message == RESERVED_RESPONSE_TEXT
        and not goal.resume_failed_tip
    ):
        # A newly reserved answer can briefly have no status before it starts.
        if tip.time_sent > datetime.now(timezone.utc) - timedelta(minutes=5):
            return None, goal
        status, reason = "blocked", "The reserved response did not start."
    elif goal.tokens_used >= goal.token_budget:
        status, reason = "budget_limited", "The goal reached its token budget."
    elif (
        session.scalar(
            select(func.count())
            .select_from(ChatGoalTurn)
            .where(ChatGoalTurn.goal_id == goal.id, ChatGoalTurn.automatic.is_(True))
        )
        or 0
    ) >= MAX_GOAL_AUTOMATIC_TURNS:
        status, reason = "budget_limited", "The goal reached its automatic turn limit."
    else:
        return QueuedChatTurn(
            parent_response_id=goal.tip_message_id,
            message=None,
            goal_id=goal.id,
            goal_timezone=goal.timezone,
            goal_revision=goal.revision,
        ), goal
    goal.status = status
    goal.reason = reason
    goal.revision += 1
    return None, goal


def claim_automatic_turn(
    session: Session, chat_session_id: UUID, turn: QueuedChatTurn
) -> None:
    lock_agent(session, str(chat_session_id))
    inbox = read_chat_inbox(session, chat_session_id)
    candidate, _ = next_root_turn(session, inbox)
    if candidate != turn:
        raise OnyxError(OnyxErrorCode.CONFLICT, "Goal work is no longer next")


def attach_goal_turn__no_commit(
    session: Session,
    chat_session_id: UUID,
    predecessor_id: int,
    response_id: int,
    *,
    automatic: bool,
    eligible: bool = True,
) -> ChatGoal | None:
    """Attach an eligible successor or pause a goal displaced by this reservation."""
    goal = session.scalar(
        select(ChatGoal)
        .where(
            ChatGoal.chat_session_id == chat_session_id,
            ChatGoal.status == "active",
        )
        .with_for_update()
    )
    if goal is None or goal.tip_message_id != predecessor_id or not eligible:
        if automatic:
            raise OnyxError(OnyxErrorCode.CONFLICT, "Goal changed before admission")
        return (
            reconcile_selected_goal__no_commit(session, chat_session_id)
            if goal is not None
            else None
        )
    goal.tip_message_id = response_id
    goal.resume_failed_tip = False
    session.add(
        ChatGoalTurn(goal_id=goal.id, response_id=response_id, automatic=automatic)
    )
    return goal


def active_response_goal(session: Session, response_id: int) -> ChatGoal | None:
    return session.scalar(
        select(ChatGoal)
        .join(ChatGoalTurn, ChatGoalTurn.goal_id == ChatGoal.id)
        .where(ChatGoalTurn.response_id == response_id, ChatGoal.status == "active")
    )


def automatic_goal_for_response(session: Session, response_id: int) -> ChatGoal | None:
    return session.scalar(
        select(ChatGoal)
        .join(ChatGoalTurn, ChatGoalTurn.goal_id == ChatGoal.id)
        .where(
            ChatGoalTurn.response_id == response_id, ChatGoalTurn.automatic.is_(True)
        )
    )


def active_goal_owners(session: Session) -> list[tuple[UUID, UUID]]:
    return [
        (chat_id, user_id)
        for chat_id, user_id in session.execute(
            select(ChatGoal.chat_session_id, ChatSession.user_id)
            .join(ChatSession, ChatGoal.chat_session_id == ChatSession.id)
            .where(ChatGoal.status == "active", ChatSession.deleted.is_(False))
        )
        if user_id is not None
    ]


def block_unstarted_goal__no_commit(
    session: Session, turn: QueuedChatTurn, reason: str
) -> None:
    """Only the original reservation candidate can be blocked by its start error."""
    session.execute(
        update(ChatGoal)
        .where(
            ChatGoal.id == turn.goal_id,
            ChatGoal.revision == turn.goal_revision,
            ChatGoal.tip_message_id == turn.parent_response_id,
            ChatGoal.status == "active",
        )
        .values(status="blocked", reason=reason, revision=ChatGoal.revision + 1)
    )


def goal_run_settings(session: Session, goal_id: UUID) -> GoalRunSettings | None:
    return session.scalar(select(ChatGoal.settings).where(ChatGoal.id == goal_id))


def charge_goal_compaction__no_commit(
    session: Session, root_response_id: int, tokens: int
) -> bool:
    goal_id = session.scalar(
        select(ChatGoalTurn.goal_id).where(ChatGoalTurn.response_id == root_response_id)
    )
    if goal_id is None:
        return False
    session.execute(
        update(ChatGoal)
        .where(ChatGoal.id == goal_id)
        .values(tokens_used=ChatGoal.tokens_used + tokens)
    )
    return True
