from unittest.mock import patch
from uuid import UUID, uuid4

from onyx.background.celery.tasks.chat_goals import tasks
from shared_configs.contextvars import CURRENT_USER_ID_CONTEXTVAR


def test_failed_goal_recovery_continues_under_each_chats_owner() -> None:
    goals = [(uuid4(), uuid4()), (uuid4(), uuid4())]
    attempts: list[tuple[UUID, str | None]] = []
    initial_owner = CURRENT_USER_ID_CONTEXTVAR.get()

    def dispatch(chat_id: UUID, owner_id: UUID) -> None:
        attempts.append((chat_id, CURRENT_USER_ID_CONTEXTVAR.get()))
        if owner_id == goals[0][1]:
            raise RuntimeError("The first goal could not start")

    with (
        patch.object(tasks, "get_session_with_current_tenant"),
        patch.object(tasks, "active_goal_owners", return_value=goals),
        patch.object(tasks, "dispatch_pending_chat_messages", side_effect=dispatch),
    ):
        tasks.recover_active_chat_goals(tenant_id="public")

    assert attempts == [(chat, str(owner)) for chat, owner in goals]
    assert CURRENT_USER_ID_CONTEXTVAR.get() == initial_owner
