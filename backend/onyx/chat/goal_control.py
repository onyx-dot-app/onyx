"""Commit a chat goal change and stop the work it interrupted."""

from sqlalchemy.orm import Session

from onyx.chat.goal_models import GoalView
from onyx.chat.run_store import commit_stopping_responses
from onyx.db.chat_goal import stop_goal_work__no_commit
from onyx.db.models import ChatGoal


def commit_goal_control(db_session: Session, goal: ChatGoal | GoalView | None) -> None:
    stopped = (
        stop_goal_work__no_commit(db_session, goal.chat_session_id, goal.id)
        if goal is not None and goal.status in {"paused", "cleared", "budget_limited"}
        else []
    )
    commit_stopping_responses(
        db_session,
        stopped,
        reason="requested"
        if goal is not None and goal.status == "budget_limited"
        else "user",
    )
