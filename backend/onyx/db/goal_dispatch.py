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
    ownership_root_id,
    reconcile_selected_goal__no_commit,
)
from onyx.db.chat_inputs import lock_agent, read_chat_inbox
from onyx.db.models import ChatGoal, ChatGoalTurn, ChatMessage, ChatSession
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

# Bound unattended work even when a provider omits token counts.
MAX_GOAL_AUTOMATIC_TURNS = 50


def goal_continuation(session: Session, inbox: ChatInbox) -> QueuedChatTurn | None:
    """Only the selected unfinished goal can start work, after higher-priority input."""
    branch = inbox.branch
    goal = reconcile_selected_goal__no_commit(session, branch.chat_session_id)
    if (
        goal is None
        or not branch.message_ids
        or goal.tip_message_id != branch.message_ids[0]
    ):
        return None
    if (
        inbox.next_turn is not None
        or inbox.running_response_ids
        or inbox.child_work
        or inbox.waiting_response_ids
        or inbox.resumable_runs
        or any(not result.status.is_terminal for result in inbox.results)
    ):
        return None
    chat = session.get(ChatSession, branch.chat_session_id)
    tip = session.get(ChatMessage, goal.tip_message_id)
    if chat is None or tip is None:
        return None
    if chat.queue_paused_at is not None:
        status, reason = "paused", "The user stopped chat work."
    elif tip.response_status == RunStatus.SUSPENDED:
        return None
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
            return None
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
        )
    goal.status = status
    goal.reason = reason
    goal.revision += 1
    return None


def claim_goal_turn(
    session: Session, chat_session_id: UUID, turn: QueuedChatTurn
) -> ChatGoal:
    lock_agent(session, str(chat_session_id))
    inbox = read_chat_inbox(session, chat_session_id)
    if goal_continuation(session, inbox) != turn:
        raise OnyxError(OnyxErrorCode.CONFLICT, "Goal work is no longer next")
    goal = session.get(ChatGoal, turn.goal_id)
    if goal is None:
        raise OnyxError(OnyxErrorCode.CONFLICT, "The goal was cleared")
    return goal


def attach_goal_turn__no_commit(
    session: Session,
    chat_session_id: UUID,
    predecessor_id: int,
    response_id: int,
    *,
    automatic: bool,
) -> None:
    goal = session.scalar(
        select(ChatGoal)
        .where(
            ChatGoal.chat_session_id == chat_session_id,
            ChatGoal.status == "active",
            ChatGoal.tip_message_id == predecessor_id,
        )
        .with_for_update()
    )
    if goal is None:
        if automatic:
            raise OnyxError(OnyxErrorCode.CONFLICT, "Goal changed before admission")
        return
    goal.tip_message_id = response_id
    goal.resume_failed_tip = False
    session.add(
        ChatGoalTurn(goal_id=goal.id, response_id=response_id, automatic=automatic)
    )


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
    """A goal keeps the settings of its originating run or its first recorded run."""
    response_ids = (
        select(ChatGoal.origin_message_id)
        .where(ChatGoal.id == goal_id)
        .union_all(
            select(ChatGoalTurn.response_id).where(ChatGoalTurn.goal_id == goal_id)
        )
    )
    return session.scalar(
        select(ChatMessage.goal_settings)
        .where(ChatMessage.id.in_(response_ids), ChatMessage.goal_settings.is_not(None))
        .order_by(ChatMessage.id)
        .limit(1)
    )


def save_goal_run_settings__no_commit(
    session: Session, response_id: int, settings: GoalRunSettings
) -> None:
    session.execute(
        update(ChatMessage)
        .where(ChatMessage.id == response_id)
        .values(goal_settings=settings)
    )


def charge_goal_compaction__no_commit(
    session: Session, response_id: int, tokens: int
) -> None:
    root_id = ownership_root_id(session, response_id)
    if root_id is not None:
        goal_id = (
            select(ChatGoalTurn.goal_id)
            .where(ChatGoalTurn.response_id == root_id)
            .scalar_subquery()
        )
        session.execute(
            update(ChatGoal)
            .where(ChatGoal.id == goal_id)
            .values(tokens_used=ChatGoal.tokens_used + tokens)
        )
