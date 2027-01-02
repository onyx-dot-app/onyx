"""Deleting all chats of a user reads ids, not chat objects."""

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from onyx.db.chat import create_chat_session, delete_all_chat_sessions_for_user
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ChatSession
from tests.external_dependency_unit.conftest import MakeTestUser


@pytest.mark.parametrize("hard_delete", [False, True])
def test_delete_all_chats_loads_no_chat_objects(
    db_session: Session, make_test_user: MakeTestUser, hard_delete: bool
) -> None:
    user = make_test_user("bulk-delete")
    other_user = make_test_user("bulk-delete-other")
    live_ids = {
        create_chat_session(db_session, "live", user.id, persona_id=None).id
        for _ in range(3)
    }
    deleted = create_chat_session(db_session, "deleted", user.id, persona_id=None)
    deleted.deleted = True
    slack_chat = create_chat_session(db_session, "slack", user.id, persona_id=None)
    slack_chat.onyxbot_flow = True
    other_chat = create_chat_session(
        db_session, "other", other_user.id, persona_id=None
    )
    db_session.commit()
    kept_ids = {slack_chat.id, other_chat.id}
    loaded: list[ChatSession] = []

    def record_load(chat_session: ChatSession, _context: object) -> None:
        loaded.append(chat_session)

    with get_session_with_current_tenant() as session:
        # An object that the caller loaded before must see the delete.
        held_chat = session.get_one(ChatSession, next(iter(live_ids)))
        event.listen(ChatSession, "load", record_load)
        try:
            newly_deleted_ids, _ = delete_all_chat_sessions_for_user(
                user, session, hard_delete=hard_delete
            )
        finally:
            event.remove(ChatSession, "load", record_load)
        assert (held_chat not in session) if hard_delete else held_chat.deleted

    assert loaded == []
    assert set(newly_deleted_ids) == live_ids
    rows = db_session.execute(
        select(ChatSession.id, ChatSession.deleted).where(
            ChatSession.user_id.in_([user.id, other_user.id])
        )
    ).tuples()
    expected = dict.fromkeys(kept_ids, False)
    if not hard_delete:
        expected |= dict.fromkeys([*live_ids, deleted.id], True)
    assert dict(rows.all()) == expected
