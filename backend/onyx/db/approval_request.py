"""Approval requests of chat actions and the user's decisions."""

from collections.abc import Collection
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import (
    ColumnElement,
    and_,
    exists,
    func,
    insert,
    or_,
    select,
    union_all,
    update,
)
from sqlalchemy.orm import Session

from onyx.db.enums import ApprovalDecidedVia, ApprovalDecision
from onyx.db.models import (
    ApprovalRequest,
    ChatSession,
    QuestionRequest,
)
from onyx.tools.models import ToolApprovalScope
from onyx.utils.postgres_sanitization import sanitize_json_like, sanitize_string


def lock_session_grants__no_commit(db_session: Session, chat_session_id: UUID) -> None:
    """Serialize session grants with new requests of the chat until commit, so
    a request is not opened for an action that a grant now approves."""
    db_session.execute(
        select(ChatSession.id)
        .where(ChatSession.id == chat_session_id)
        # FOR NO KEY UPDATE: inserts that reference the chat do not wait.
        .with_for_update(key_share=True)
    )


def create_approval_request__no_commit(
    db_session: Session,
    *,
    chat_session_id: UUID,
    chat_message_id: int,
    scope: ToolApprovalScope,
    tool_call_id: str,
    tool_name: str,
    display_name: str,
    arguments: dict[str, JsonValue],
    reason: str | None = None,
    auto_approval_reason: str | None = None,
    auto_approved: bool = False,
) -> UUID:
    """A pending request, or with `auto_approved` a request that the Auto
    Approve Model approved, with its reason."""
    decided = (
        {
            "decision": ApprovalDecision.APPROVED,
            "decided_via": ApprovalDecidedVia.AUTO_MODEL,
            "decided_at": func.now(),
            "decision_reason": (
                sanitize_string(auto_approval_reason)
                if auto_approval_reason is not None
                else None
            ),
        }
        if auto_approved
        else {}
    )
    return db_session.execute(
        insert(ApprovalRequest)
        .values(
            **decided,
            chat_session_id=chat_session_id,
            chat_message_id=chat_message_id,
            integration_id=scope.integration_id,
            integration_action_id=scope.integration_action_id,
            builtin_action=scope.builtin_action,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            # The card's copy of the call; PostgreSQL stores no NUL or
            # surrogate characters.
            display_name=sanitize_string(display_name),
            arguments=sanitize_json_like(arguments),
            reason=sanitize_string(reason) if reason is not None else None,
        )
        .returning(ApprovalRequest.id)
    ).scalar_one()


def get_approval_request_for_user(
    db_session: Session, approval_id: UUID, user_id: UUID
) -> ApprovalRequest | None:
    return db_session.scalar(
        select(ApprovalRequest)
        .join(ChatSession, ChatSession.id == ApprovalRequest.chat_session_id)
        .where(
            ApprovalRequest.id == approval_id,
            ChatSession.user_id == user_id,
            ChatSession.deleted.is_(False),
        )
    )


def _same_action(scope: ToolApprovalScope) -> ColumnElement[bool]:
    if scope.builtin_action is not None:
        return ApprovalRequest.builtin_action == scope.builtin_action
    return ApprovalRequest.integration_action_id == scope.integration_action_id


def approval_scope(approval: ApprovalRequest) -> ToolApprovalScope | None:
    """The action of a saved request; None once its action is deleted."""
    if approval.builtin_action is not None:
        return ToolApprovalScope(builtin_action=approval.builtin_action)
    if approval.integration_id is None or approval.integration_action_id is None:
        return None
    return ToolApprovalScope(
        integration_id=approval.integration_id,
        integration_action_id=approval.integration_action_id,
    )


def approved_call_request(
    db_session: Session, response_id: int, tool_call_id: str, scope: ToolApprovalScope
) -> ApprovalRequest | None:
    """The approved request of a call of the response for the action, with
    the card that the user approved; None when the call has no approved
    request."""
    return db_session.scalars(
        select(ApprovalRequest)
        .where(
            ApprovalRequest.chat_message_id == response_id,
            ApprovalRequest.tool_call_id == tool_call_id,
            _same_action(scope),
            ApprovalRequest.decision == ApprovalDecision.APPROVED,
        )
        .order_by(ApprovalRequest.created_at.desc())
        .limit(1)
    ).first()


def approved_card_in_chat(
    db_session: Session,
    chat_session_id: UUID,
    tool_call_id: str,
    scope: ToolApprovalScope,
    approval_id: str | None = None,
) -> JsonValue | None:
    """The card the user approved for a call in the chat; None when the call
    has no approved request. A program's call gives its request's ID
    (`ToolInvocation.approval_id`), as the request belongs to the program's
    call. Another tool that does not know its response finds the call by its
    ID, which the model makes unique."""
    return db_session.scalar(
        select(ApprovalRequest.arguments)
        .where(
            ApprovalRequest.chat_session_id == chat_session_id,
            ApprovalRequest.id == UUID(approval_id)
            if approval_id is not None
            else ApprovalRequest.tool_call_id == tool_call_id,
            _same_action(scope),
            ApprovalRequest.decision == ApprovalDecision.APPROVED,
        )
        .order_by(ApprovalRequest.created_at.desc())
        .limit(1)
    )


def record_approval_decision__no_commit(
    db_session: Session,
    approval: ApprovalRequest,
    decision: ApprovalDecision,
    decided_via: ApprovalDecidedVia,
) -> None:
    """Decide a pending request. A session grant also approves the action's
    other pending requests in the chat that no plugin hook asked about, and
    turns the user's earlier approval of this request into a grant. A request
    that is no longer pending stays as it is. A grant of a deleted
    integration's request approves no other request."""
    decidable = ApprovalRequest.decision.is_(None)
    if decided_via == ApprovalDecidedVia.SESSION_GRANT:
        lock_session_grants__no_commit(db_session, approval.chat_session_id)
        decidable = or_(
            decidable,
            and_(
                ApprovalRequest.decision == ApprovalDecision.APPROVED,
                ApprovalRequest.decided_via == ApprovalDecidedVia.USER,
            ),
        )
    decided = db_session.scalar(
        update(ApprovalRequest)
        .where(ApprovalRequest.id == approval.id, decidable)
        .values(decision=decision, decided_via=decided_via, decided_at=func.now())
        .returning(ApprovalRequest.id)
    )
    if decided is not None and decided_via == ApprovalDecidedVia.SESSION_GRANT:
        grant_session_to_pending_requests__no_commit(db_session, approval)


def grant_session_to_pending_requests__no_commit(
    db_session: Session, approval: ApprovalRequest
) -> None:
    """Approve, by the session grant of `approval`, the other pending
    requests of its action in the chat that no plugin hook asked about. The
    request of a deleted action matches none."""
    scope = approval_scope(approval)
    if scope is None:
        return
    db_session.execute(
        update(ApprovalRequest)
        .where(
            ApprovalRequest.chat_session_id == approval.chat_session_id,
            _same_action(scope),
            ApprovalRequest.decision.is_(None),
            ApprovalRequest.reason.is_(None),
        )
        .values(
            decision=ApprovalDecision.APPROVED,
            decided_via=ApprovalDecidedVia.SESSION_GRANT,
            decided_at=func.now(),
        )
    )


def get_approval_requests(
    db_session: Session, approval_ids: Collection[UUID]
) -> dict[UUID, ApprovalRequest]:
    """The saved requests by ID; a deleted request is absent. Deleting its
    chat or response deletes a request."""
    if not approval_ids:
        return {}
    return {
        row.id: row
        for row in db_session.scalars(
            select(ApprovalRequest)
            .where(ApprovalRequest.id.in_(approval_ids))
            .execution_options(populate_existing=True)
        )
    }


def has_pending_approval_requests(
    db_session: Session, chat_message_ids: Collection[int]
) -> bool:
    """Whether a request of the responses waits for its decision."""
    return bool(
        db_session.scalar(
            select(
                exists().where(
                    ApprovalRequest.chat_message_id.in_(chat_message_ids),
                    ApprovalRequest.decision.is_(None),
                )
            )
        )
    )


def close_pending_approval_requests__no_commit(
    db_session: Session,
    decision: ApprovalDecision,
    decided_via: ApprovalDecidedVia | None,
    *,
    approval_ids: Collection[UUID] | None = None,
    chat_message_ids: Collection[int] | None = None,
) -> list[UUID]:
    """Decide the given requests and the responses' requests that are still
    pending: EXPIRED when nothing waits for them anymore, or the user's
    rejection when the user stops the responses. Returns the decided IDs."""
    return list(
        db_session.scalars(
            update(ApprovalRequest)
            .where(
                ApprovalRequest.decision.is_(None),
                or_(
                    ApprovalRequest.id.in_(approval_ids or []),
                    ApprovalRequest.chat_message_id.in_(chat_message_ids or []),
                ),
            )
            .values(decision=decision, decided_via=decided_via, decided_at=func.now())
            .returning(ApprovalRequest.id)
        ).all()
    )


def approvals_version(db_session: Session, chat_session_id: UUID) -> str:
    """A marker that changes when an approval request or a question of the
    chat opens, ends or is deleted, for clients that show the requests of a
    saved chat. It is empty while the chat has neither, so a client that
    loaded nothing takes the empty marker as its baseline."""
    requests = union_all(
        select(
            ApprovalRequest.created_at.label("created_at"),
            ApprovalRequest.decided_at.label("ended_at"),
        ).where(ApprovalRequest.chat_session_id == chat_session_id),
        select(QuestionRequest.created_at, QuestionRequest.resolved_at).where(
            QuestionRequest.chat_session_id == chat_session_id
        ),
    ).subquery()
    marker = db_session.execute(
        select(
            func.count(),
            func.count(requests.c.ended_at),
            func.max(requests.c.created_at),
            func.max(requests.c.ended_at),
        )
    ).one()
    return "/".join(str(value) for value in marker) if marker[0] else ""
