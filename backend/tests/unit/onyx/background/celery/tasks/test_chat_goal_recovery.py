from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from onyx.background.celery.tasks.chat_goals import tasks
from onyx.chat.chat_processing_checker import ChatTurnAdmission
from onyx.chat.execution import DispatchPendingMessages
from shared_configs.contextvars import CURRENT_USER_ID_CONTEXTVAR


def test_recovery_submits_independent_expiring_worker_jobs() -> None:
    owners = [(uuid4(), uuid4()), (uuid4(), uuid4())]
    with (
        patch.object(tasks, "get_session_with_current_tenant"),
        patch.object(tasks, "active_goal_owners", return_value=owners),
        patch.object(tasks.recover_chat_goal_turn, "apply_async") as enqueue,
    ):
        tasks.recover_active_chat_goals(tenant_id="public")

    assert [
        (job.kwargs["kwargs"], job.kwargs["expires"]) for job in enqueue.call_args_list
    ] == [
        ({"tenant_id": "public", "chat_id": str(chat), "user_id": str(user)}, 60)
        for chat, user in owners
    ]


def test_recovered_turn_enqueues_its_successor_and_releases_admission() -> None:
    owner, chat = str(uuid4()), str(uuid4())
    initial = CURRENT_USER_ID_CONTEXTVAR.get()
    admission = Mock(spec=ChatTurnAdmission)

    def dispatch(
        *_args: object, timezone: str, worker_successor: DispatchPendingMessages
    ) -> None:
        assert timezone == "America/Los_Angeles"
        assert CURRENT_USER_ID_CONTEXTVAR.get() == owner
        worker_successor(admission=admission, timezone=timezone, retry_resume=True)
        raise RuntimeError("worker failed")

    with (
        patch.object(tasks.recover_chat_goal_turn, "apply_async") as enqueue,
        patch.object(tasks, "dispatch_pending_chat_messages", side_effect=dispatch),
        pytest.raises(RuntimeError, match="worker failed"),
    ):
        tasks.recover_chat_goal_turn(
            tenant_id="public",
            chat_id=chat,
            user_id=owner,
            timezone="America/Los_Angeles",
        )
    admission.release.assert_called_once_with()
    assert enqueue.call_args.kwargs["kwargs"] == {
        "tenant_id": "public",
        "chat_id": chat,
        "user_id": owner,
        "timezone": "America/Los_Angeles",
        "resume_retries": 1,
    }
    assert enqueue.call_args.kwargs["countdown"] == tasks.RESUME_RETRY_DELAYS_S[0]
    assert CURRENT_USER_ID_CONTEXTVAR.get() == initial
