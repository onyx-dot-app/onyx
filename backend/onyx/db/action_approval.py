"""Database operations for the action_approval table.

`try_record_decision`'s conditional UPDATE is the only race arbiter.
"""

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from onyx.configs.sandbox_configs import SANDBOX_APPROVAL_WAIT_TIMEOUT_SECONDS
from onyx.db.enums import (
    POLICY_SEVERITY,
    ActionPolicy,
    ApprovalDecidedVia,
    ApprovalDecision,
)
from onyx.db.models import ActionApproval, ChatSession
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import sanitize_string

logger = setup_logger()


def waiting_cutoff() -> datetime:
    """Pending rows created before this wait on no proxy (the proxy's wait
    timeout)."""
    return datetime.now(timezone.utc) - timedelta(
        seconds=SANDBOX_APPROVAL_WAIT_TIMEOUT_SECONDS
    )


def wait_deadline(created_at: datetime) -> datetime:
    """When the proxy stops waiting on a pending row created at `created_at`."""
    return created_at + timedelta(seconds=SANDBOX_APPROVAL_WAIT_TIMEOUT_SECONDS)


def insert_action_approval(
    db_session: Session,
    *,
    actions: list[dict[str, Any]],
    app_name: str,
    payload: dict[str, Any],
    integration_id: int | None = None,
    decision: ApprovalDecision | None = None,
    decided_via: ApprovalDecidedVia | None = None,
    decision_reason: str | None = None,
    chat_session_id: UUID,
    command_id: UUID,
) -> ActionApproval:
    """Commit an approval row. ``actions`` is the JSONB list of
    ``MatchedAction``-shaped dicts; must be non-empty. Re-sorted
    strictest-policy-first so every reader can rely on ``actions[0]``.
    ``integration_id`` attributes the row to an integration; a row with no
    integration (e.g. a bash gate) leaves it NULL.

    The row belongs to the chat VM command ``command_id`` of
    ``chat_session_id``.

    Defaults to a pending row (``decision IS NULL``). Passing ``decision``
    inserts it pre-decided — safe to bypass ``try_record_decision``'s
    arbiter because nothing parks on a pre-decided row.
    """
    if not actions:
        raise ValueError("actions must be non-empty")
    sorted_actions = sorted(
        actions,
        key=lambda a: POLICY_SEVERITY[ActionPolicy(a["policy"])],
        reverse=True,
    )
    row = ActionApproval(
        chat_session_id=chat_session_id,
        command_id=command_id,
        actions=sorted_actions,
        app_name=app_name,
        payload=payload,
        integration_id=integration_id,
        decision=decision,
        decided_at=datetime.now(timezone.utc) if decision is not None else None,
        decided_via=decided_via,
        decision_reason=(
            sanitize_string(decision_reason) if decision_reason is not None else None
        ),
    )
    db_session.add(row)
    db_session.flush()
    return row


def try_record_decision(
    db_session: Session,
    *,
    approval_id: UUID,
    decision: ApprovalDecision,
    decided_via: ApprovalDecidedVia | None = None,
    created_after: datetime | None = None,
) -> ActionApproval | None:
    """Conditional UPDATE that succeeds only while `decision IS NULL`.

    Returns the updated row, or `None` if a decision was already recorded.
    """
    stmt = (
        update(ActionApproval)
        .where(ActionApproval.approval_id == approval_id)
        .where(ActionApproval.decision.is_(None))
        .values(
            decision=decision,
            decided_at=datetime.now(timezone.utc),
            decided_via=decided_via,
        )
        .returning(ActionApproval)
        .execution_options(synchronize_session=False)
    )
    if created_after is not None:
        stmt = stmt.where(ActionApproval.created_at >= created_after)
    row = db_session.execute(stmt).scalar_one_or_none()
    db_session.flush()
    if row is not None:
        # synchronize_session=False + expire_on_commit=False: without this
        # refresh the caller sees the stale identity-mapped row (decision=None).
        db_session.refresh(row)
    return row


def get_action_approval(
    db_session: Session, approval_id: UUID
) -> ActionApproval | None:
    return db_session.get(ActionApproval, approval_id)


def get_chat_action_approval_for_user(
    db_session: Session, approval_id: UUID, user_id: UUID
) -> ActionApproval | None:
    """A chat command's row, only if the caller owns its chat, which is not
    deleted. `None` for a missing row and for another user's row."""
    return db_session.scalar(
        select(ActionApproval)
        .join(ChatSession, ChatSession.id == ActionApproval.chat_session_id)
        .where(ActionApproval.approval_id == approval_id)
        .where(ChatSession.user_id == user_id)
        .where(ChatSession.deleted.is_(False))
    )


def list_pending_command_action_approvals(
    db_session: Session,
    *,
    chat_session_id: UUID,
    command_id: UUID,
    created_after: datetime | None = None,
) -> list[ActionApproval]:
    """The pending rows of one chat command, oldest first, optionally only
    the rows created at or after `created_after`."""
    stmt = select(ActionApproval).where(
        ActionApproval.chat_session_id == chat_session_id,
        ActionApproval.command_id == command_id,
        ActionApproval.decision.is_(None),
    )
    if created_after is not None:
        stmt = stmt.where(ActionApproval.created_at >= created_after)
    return list(
        db_session.scalars(
            stmt.order_by(ActionApproval.created_at, ActionApproval.approval_id)
        )
    )
