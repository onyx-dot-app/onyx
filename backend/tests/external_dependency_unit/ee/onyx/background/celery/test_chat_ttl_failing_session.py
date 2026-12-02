"""One chat session that fails to delete does not stop retention from
deleting the rest of its batch."""

import uuid
from unittest.mock import patch
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from ee.onyx.background.celery.tasks.ttl_management import tasks as ttl_tasks
from onyx.configs.constants import CELERY_CHAT_TTL_DELETE_TASK_EXPIRES, OnyxRedisLocks
from onyx.db.chat import create_chat_session, delete_chat_session
from onyx.db.models import ChatSession
from onyx.redis.redis_pool import get_redis_client
from onyx.server.settings.models import Settings
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user

_TASKS = "ee.onyx.background.celery.tasks.ttl_management.tasks"
_RETENTION_DAYS = 30


def test_retention_continues_past_a_session_that_fails_to_delete(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = create_test_user(db_session, "chat_ttl_failing_session")
    session_ids = [
        create_chat_session(db_session, None, user.id, None).id for _ in range(4)
    ]
    failing_id = session_ids[0]

    def delete_or_fail(
        user_id: UUID | None,
        chat_session_id: UUID,
        db_session: Session,
        include_deleted: bool = False,
        hard_delete: bool = False,
    ) -> list[UUID]:
        if chat_session_id == failing_id:
            raise RuntimeError("Simulated delete failure")
        return delete_chat_session(
            user_id,
            chat_session_id,
            db_session,
            include_deleted=include_deleted,
            hard_delete=hard_delete,
        )

    monkeypatch.setattr(ttl_tasks, "delete_chat_session", delete_or_fail)
    tenant_id = get_current_tenant_id()
    redis_client = get_redis_client(tenant_id=tenant_id)
    chain_token = uuid.uuid4().hex
    redis_client.set(
        OnyxRedisLocks.CHAT_TTL_CHAIN_ACTIVE,
        chain_token,
        ex=CELERY_CHAT_TTL_DELETE_TASK_EXPIRES,
    )
    try:
        with (
            patch(
                f"{_TASKS}.load_settings",
                return_value=Settings(maximum_chat_retention_days=_RETENTION_DAYS),
            ),
            patch(
                f"{_TASKS}.get_chat_sessions_older_than",
                return_value=[(user.id, session_id) for session_id in session_ids],
            ),
        ):
            run_batch = ttl_tasks.perform_ttl_management_task.run
            run_batch(_RETENTION_DAYS, chain_token, tenant_id=tenant_id)  # ty: ignore[invalid-argument-type]

        db_session.expire_all()
        assert db_session.get(ChatSession, failing_id) is not None
        for session_id in session_ids[1:]:
            assert db_session.get(ChatSession, session_id) is None
    finally:
        redis_client.delete(OnyxRedisLocks.CHAT_TTL_CHAIN_ACTIVE)
        delete_chat_session(
            user.id, failing_id, db_session, include_deleted=True, hard_delete=True
        )
        delete_test_user(db_session, user)
        db_session.commit()
