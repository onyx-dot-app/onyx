"""External-dependency-unit tests for the ``action_approval`` query module.

Runs real ORM/SQL against Postgres so schema/query regressions (race arbiter,
refresh-after-UPDATE, filter inclusivity) actually fail.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.db.action_approval import (
    get_action_approval,
    insert_action_approval,
    try_record_decision,
)
from onyx.db.chat import create_chat_session
from onyx.db.enums import (
    ActionPolicy,
    ApprovalDecidedVia,
    ApprovalDecision,
)
from onyx.db.models import (
    ActionApproval,
)
from tests.common.craft.payloads import action_entry, default_action_entries
from tests.external_dependency_unit.craft.db_helpers import (
    make_user,
)
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    make_app_integration,
)


def _chat_session_id(db_session: Session) -> UUID:
    """A chat of a new user: every approval row belongs to a chat command."""
    user = make_user(db_session)
    return create_chat_session(db_session, "approval", user.id, None).id


def _seed_pending(
    db_session: Session,
    chat_session_id: UUID,
    *,
    actions: list[dict[str, Any]] | None = None,
    app_name: str = "Shell",
    payload: dict[str, Any] | None = None,
) -> ActionApproval:
    """Seed a pending row via the public insert helper so the non-empty +
    strictest-first invariants are enforced on the seeded data too."""
    row = insert_action_approval(
        db_session,
        chat_session_id=chat_session_id,
        command_id=uuid4(),
        actions=actions if actions is not None else default_action_entries(),
        app_name=app_name,
        payload=payload if payload is not None else {"cmd": "ls"},
    )
    db_session.commit()
    db_session.refresh(row)
    return row


def test_insert_action_approval_sorts_actions_strictest_first(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    """Every reader assumes ``actions[0]`` is strictest, so the helper
    re-sorts defensively — callers that pass a catalog-ordered list still
    end up with strictest-first on the row."""
    chat_session_id = _chat_session_id(db_session)
    laxest_first = [
        action_entry("x.read", policy=ActionPolicy.ALWAYS),
        action_entry("x.write", policy=ActionPolicy.ASK),
    ]
    row = insert_action_approval(
        db_session,
        chat_session_id=chat_session_id,
        command_id=uuid4(),
        actions=laxest_first,
        app_name="X",
        payload={},
    )
    assert [a["policy"] for a in row.actions] == ["ASK", "ALWAYS"]


def test_insert_action_approval_rejects_empty_actions(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    """At least one catalog action must drive a gated approval row."""
    chat_session_id = _chat_session_id(db_session)

    with pytest.raises(ValueError, match="actions must be non-empty"):
        insert_action_approval(
            db_session,
            chat_session_id=chat_session_id,
            command_id=uuid4(),
            actions=[],
            app_name="Shell",
            payload={"cmd": "ls"},
        )


def test_try_record_decision_lost_race_returns_none_and_preserves_decision(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    chat_session_id = _chat_session_id(db_session)
    row = _seed_pending(db_session, chat_session_id)

    first = try_record_decision(
        db_session,
        approval_id=row.approval_id,
        decision=ApprovalDecision.APPROVED,
    )
    db_session.commit()
    assert first is not None
    assert first.decision == ApprovalDecision.APPROVED
    decided_at_initial = first.decided_at

    # Second call loses the race against the already-decided row.
    second = try_record_decision(
        db_session,
        approval_id=row.approval_id,
        decision=ApprovalDecision.REJECTED,
    )
    db_session.commit()
    assert second is None

    fetched = get_action_approval(db_session, row.approval_id)
    assert fetched is not None
    assert fetched.decision == ApprovalDecision.APPROVED
    assert fetched.decided_at == decided_at_initial


@pytest.mark.parametrize("case", ["known_id", "unknown_id"])
def test_get_action_approval(
    case: str,
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    if case == "known_id":
        row = _seed_pending(db_session, _chat_session_id(db_session))
        fetched = get_action_approval(db_session, row.approval_id)
        assert fetched is not None
        assert fetched.approval_id == row.approval_id
    else:
        assert get_action_approval(db_session, uuid4()) is None


@pytest.mark.parametrize("pre_decided", [False, True])
def test_deleting_an_integration_preserves_action_approval(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    pre_decided: bool,
) -> None:
    chat_session_id = _chat_session_id(db_session)
    integration, _ = make_app_integration(db_session, name="Audit test")
    row = insert_action_approval(
        db_session,
        chat_session_id=chat_session_id,
        command_id=uuid4(),
        actions=default_action_entries(),
        app_name=integration.name,
        payload={},
        integration_id=integration.id,
        decision=ApprovalDecision.APPROVED if pre_decided else None,
        decided_via=ApprovalDecidedVia.COMMAND_GRANT if pre_decided else None,
    )
    db_session.commit()
    assert row.integration_id == integration.id
    if pre_decided:
        assert row.decision == ApprovalDecision.APPROVED
        assert row.decided_via == ApprovalDecidedVia.COMMAND_GRANT
        assert row.decided_at is not None and row.decided_at.tzinfo is not None
    else:
        assert row.decision is None
        assert row.decided_via is None
        assert row.decided_at is None
    delete_integrations(db_session, [integration.id])
    db_session.refresh(row)
    assert row.integration_id is None
    assert row.app_name == "Audit test"
