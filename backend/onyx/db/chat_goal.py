"""Branch-scoped goal operations. Callers commit changes with the turn or user action."""

from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import TypeAdapter
from sqlalchemy import BigInteger, cast, func, select, type_coerce
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from onyx.chat.goal_models import (
    DEFAULT_GOAL_TOKEN_BUDGET,
    EvidenceText,
    GoalAction,
    GoalBudget,
    GoalReportStatus,
    GoalRunSettings,
    GoalText,
    GoalView,
)
from onyx.chat.models import ChatBranch
from onyx.db.chat import (
    get_selected_branch,
    owned_child_response_ids,
    reconcile_selected_goal__no_commit,
    visible_message_ids,
)
from onyx.db.chat_inputs import (
    active_agent_response_ids,
    drop_agent_work__no_commit,
    lock_agent,
)
from onyx.db.models import (
    ChatGoal,
    ChatGoalTurn,
    ChatMessage,
    ChatResponseItem,
    ChatSession,
    ScheduledTaskRun,
)


def _branch_goal(
    db_session: Session,
    chat_session_id: UUID,
    message_id: int,
    *,
    for_update: bool = False,
) -> ChatGoal | None:
    message = db_session.get(ChatMessage, message_id)
    if message is None or message.chat_session_id != chat_session_id:
        raise ValueError("The message does not belong to this chat.")
    return _latest_goal(
        db_session,
        ChatBranch(
            chat_session_id=chat_session_id,
            message_ids=visible_message_ids(db_session, message),
        ),
        for_update=for_update,
    )


def _latest_goal(
    db_session: Session, branch: ChatBranch, *, for_update: bool = False
) -> ChatGoal | None:
    query = (
        select(ChatGoal)
        .where(
            ChatGoal.chat_session_id == branch.chat_session_id,
            ChatGoal.tip_message_id.in_(branch.message_ids),
        )
        .order_by(ChatGoal.created_at.desc(), ChatGoal.id.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    return db_session.scalar(query.with_for_update() if for_update else query)


def get_branch_goal(db_session: Session, branch: ChatBranch) -> GoalView | None:
    goal = _latest_goal(db_session, branch)
    return GoalView.model_validate(goal) if goal is not None else None


def stop_goal_work__no_commit(
    db_session: Session, chat_session_id: UUID, goal_id: UUID
) -> list[int]:
    """Stop delegated work and unattended roots. Human-requested roots keep running."""
    turns = db_session.execute(
        select(
            ChatGoalTurn.response_id,
            ChatGoalTurn.automatic,
            ChatMessage.response_status,
        )
        .join(ChatMessage, ChatGoalTurn.response_id == ChatMessage.id)
        .where(ChatGoalTurn.goal_id == goal_id)
    ).all()
    roots = [response_id for response_id, _, _ in turns]
    stopped = [
        response_id
        for response_id, automatic, status in turns
        if automatic and (status is None or not status.is_terminal)
    ]
    stopped.extend(active_agent_response_ids(db_session, roots))
    drop_agent_work__no_commit(
        db_session, ChatBranch(chat_session_id=chat_session_id, message_ids=roots)
    )
    return stopped


def get_goal(
    db_session: Session, chat_session_id: UUID, message_id: int
) -> GoalView | None:
    goal = _branch_goal(db_session, chat_session_id, message_id)
    return GoalView.model_validate(goal) if goal is not None else None


def _goal_start_branch(
    db_session: Session, chat: ChatSession, message_id: int
) -> ChatBranch:
    if (
        chat.deleted
        or chat.user_id is None
        or chat.incognito_record_mode is not None
        or chat.spawned_by_message_id is not None
        or chat.onyxbot_flow
        or db_session.scalar(
            select(ScheduledTaskRun.id)
            .where(ScheduledTaskRun.chat_session_id == chat.id)
            .limit(1)
        )
        is not None
    ):
        raise ValueError("Goals are available only in saved, interactive chats.")
    tip, branch = get_selected_branch(db_session, chat.id)
    if tip is None or tip.id != message_id:
        raise ValueError("Start the goal at the end of the selected conversation.")
    if tip.is_multi_model_response or tip.is_deep_research:
        raise ValueError("Goals require a single-model chat response.")
    db_session.execute(
        select(ChatMessage.id).where(ChatMessage.id == message_id).with_for_update()
    )
    return branch


def _bind_goal_response(db_session: Session, goal: ChatGoal, message_id: int) -> None:
    """Adopt an existing turn, including work saved before the goal was bound."""
    binding = db_session.get(ChatGoalTurn, message_id)
    if binding is not None:
        if binding.goal_id != goal.id:
            raise ValueError("The selected response belongs to another goal.")
        return
    response_ids = [
        message_id,
        *owned_child_response_ids(db_session, goal.chat_session_id, message_id),
    ]
    saved_usage = type_coerce(ChatResponseItem.message, JSONB)["usage"][
        "total_tokens"
    ].astext
    generation = db_session.scalar(
        select(func.sum(cast(saved_usage, BigInteger))).where(
            ChatResponseItem.chat_message_id.in_(response_ids)
        )
    )
    compaction = db_session.scalar(
        select(func.sum(ChatMessage.compaction_tokens)).where(
            ChatMessage.id.in_(response_ids)
        )
    )
    goal.tokens_used += (generation or 0) + (compaction or 0)
    db_session.add(
        ChatGoalTurn(goal_id=goal.id, response_id=message_id, automatic=False)
    )


def create_goal(
    db_session: Session,
    chat_session_id: UUID,
    message_id: int,
    objective: str,
    token_budget: int | None = None,
    *,
    settings: GoalRunSettings,
    timezone: str = "UTC",
) -> GoalView:
    objective = TypeAdapter(GoalText).validate_python(objective)
    budget = TypeAdapter(GoalBudget).validate_python(
        DEFAULT_GOAL_TOKEN_BUDGET if token_budget is None else token_budget
    )
    try:
        ZoneInfo(timezone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("Unknown time zone.") from exc

    chat = lock_agent(db_session, str(chat_session_id))
    branch = _goal_start_branch(db_session, chat, message_id)
    existing = _latest_goal(db_session, branch, for_update=True)
    if existing is not None and existing.origin_message_id == message_id:
        if (
            existing.objective == objective
            and existing.token_budget == budget
            and existing.status == "active"
        ):
            return GoalView.model_validate(existing)
    if db_session.get(ChatGoalTurn, message_id) is not None:
        raise ValueError("Start a new message for a different goal.")
    selected_goal = reconcile_selected_goal__no_commit(db_session, chat_session_id)
    if selected_goal is not None and selected_goal.status == "active":
        raise ValueError("This chat already has an active goal.")
    goal = ChatGoal(
        chat_session_id=chat_session_id,
        origin_message_id=message_id,
        tip_message_id=message_id,
        objective=objective,
        status="active",
        revision=1,
        token_budget=budget,
        tokens_used=0,
        reason=None,
        evidence=[],
        timezone=timezone,
        settings=settings,
    )
    chat.queue_paused_at = None
    db_session.add(goal)
    db_session.flush()
    _bind_goal_response(db_session, goal, message_id)
    db_session.flush()
    return GoalView.model_validate(goal)


def control_goal(
    db_session: Session,
    chat_session_id: UUID,
    message_id: int,
    goal_id: UUID,
    revision: int,
    action: GoalAction,
) -> GoalView:
    chat = lock_agent(db_session, str(chat_session_id))
    _, branch = get_selected_branch(db_session, chat_session_id)
    if message_id not in branch.message_ids:
        raise ValueError("The selected chat branch changed.")
    if action == "resume":
        _goal_start_branch(db_session, chat, message_id)
    goal = _latest_goal(db_session, branch, for_update=True)
    if goal is None or goal.id != goal_id or goal.revision != revision:
        raise ValueError("The goal changed. Refresh its status.")
    if action == "resume":
        if (
            goal.status not in {"blocked", "paused"}
            or goal.tokens_used >= goal.token_budget
        ):
            raise ValueError("This goal cannot resume.")
        _bind_goal_response(db_session, goal, message_id)
        selected_goal = reconcile_selected_goal__no_commit(db_session, chat_session_id)
        if selected_goal is not None and selected_goal.status == "active":
            raise ValueError("This chat already has an active goal.")
        chat.queue_paused_at = None
        goal.resume_failed_tip = True
        goal.tip_message_id = message_id
        goal.status = "active"
        goal.reason = None
        goal.evidence = []
    elif action == "pause" and goal.status == "active":
        goal.status = "paused"
    elif action == "clear" and goal.status != "cleared":
        goal.status = "cleared"
    else:
        raise ValueError("This goal cannot accept that action.")
    goal.revision += 1
    db_session.flush()
    return GoalView.model_validate(goal)


def report_goal(
    db_session: Session,
    chat_session_id: UUID,
    response_id: int,
    status: GoalReportStatus,
    reason: str,
    evidence: list[str],
) -> GoalView:
    reason = TypeAdapter(GoalText).validate_python(reason)
    evidence = TypeAdapter(list[EvidenceText]).validate_python(evidence)
    if status == "complete" and not evidence:
        raise ValueError(
            "Supply evidence that verifies the objective before completing this goal."
        )
    lock_agent(db_session, str(chat_session_id))
    goal = _branch_goal(db_session, chat_session_id, response_id, for_update=True)
    if (
        goal is not None
        and goal.tip_message_id == response_id
        and goal.status == status
        and goal.reason == reason
        and goal.evidence == evidence
    ):
        return GoalView.model_validate(goal)
    if goal is None or goal.status != "active" or goal.tip_message_id != response_id:
        raise ValueError("There is no active goal for this response.")
    _, branch = get_selected_branch(db_session, chat_session_id)
    if not branch.message_ids or branch.message_ids[0] != response_id:
        raise ValueError("The conversation moved to another response.")
    goal.status = status
    goal.reason = reason
    goal.evidence = evidence
    goal.revision += 1
    db_session.flush()
    return GoalView.model_validate(goal)
