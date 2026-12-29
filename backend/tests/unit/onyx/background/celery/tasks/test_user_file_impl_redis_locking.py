"""Tests for the _impl functions' redis_locking parameter.

Verifies that:
- redis_locking=True acquires/releases Redis locks and clears queued keys
- redis_locking=False skips all Redis operations entirely
- Both paths execute the same business logic (DB lookup, status check)
"""

from unittest.mock import MagicMock, patch
from uuid import uuid4

from onyx.background.celery.tasks.user_file_processing.tasks import (
    delete_user_file_impl,
    process_user_file_impl,
    project_sync_user_file_impl,
)

TASKS_MODULE = "onyx.background.celery.tasks.user_file_processing.tasks"


def _mock_session_returning_none() -> MagicMock:
    """Return a mock session whose .get() returns None (file not found)."""
    session = MagicMock()
    session.get.return_value = None
    return session


class TestProcessUserFileImpl:
    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.get_cache_backend")
    @patch(f"{TASKS_MODULE}.get_redis_client")
    def test_redis_locking_true_acquires_and_releases_lock(
        self,
        mock_get_redis: MagicMock,
        mock_get_cache: MagicMock,
        mock_get_session: MagicMock,
    ) -> None:
        cache = mock_get_cache.return_value
        cache.set_if_absent.return_value = True
        cache.exists.return_value = False
        mock_get_session.return_value.__enter__.return_value = (
            _mock_session_returning_none()
        )

        process_user_file_impl(
            user_file_id=str(uuid4()),
            tenant_id="test-tenant",
            redis_locking=True,
        )

        mock_get_redis.assert_called_once_with(tenant_id="test-tenant")
        mock_get_redis.return_value.delete.assert_called_once()
        mock_get_cache.assert_called_once_with(tenant_id="test-tenant")
        (key, token), _ = cache.set_if_absent.call_args
        cache.delete_if_value.assert_called_once_with(key, token)

    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.get_cache_backend")
    @patch(f"{TASKS_MODULE}.get_redis_client")
    def test_redis_locking_true_skips_when_lock_held(
        self,
        mock_get_redis: MagicMock,  # noqa: ARG002
        mock_get_cache: MagicMock,
        mock_get_session: MagicMock,
    ) -> None:
        cache = mock_get_cache.return_value
        cache.set_if_absent.return_value = False

        process_user_file_impl(
            user_file_id=str(uuid4()),
            tenant_id="test-tenant",
            redis_locking=True,
        )

        cache.set_if_absent.assert_called_once()
        cache.delete_if_value.assert_not_called()
        mock_get_session.assert_not_called()

    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.get_redis_client")
    def test_redis_locking_false_skips_redis_entirely(
        self,
        mock_get_redis: MagicMock,
        mock_get_session: MagicMock,
    ) -> None:
        session = _mock_session_returning_none()
        mock_get_session.return_value.__enter__.return_value = session

        process_user_file_impl(
            user_file_id=str(uuid4()),
            tenant_id="test-tenant",
            redis_locking=False,
        )

        mock_get_redis.assert_not_called()
        mock_get_session.assert_called_once()

    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.get_cache_backend")
    @patch(f"{TASKS_MODULE}.get_redis_client")
    def test_both_paths_call_db_get(
        self,
        mock_get_redis: MagicMock,  # noqa: ARG002
        mock_get_cache: MagicMock,
        mock_get_session: MagicMock,
    ) -> None:
        """Both redis_locking=True and False should call db_session.get(UserFile, ...)."""
        mock_get_cache.return_value.set_if_absent.return_value = True
        mock_get_cache.return_value.exists.return_value = False

        session = _mock_session_returning_none()
        mock_get_session.return_value.__enter__.return_value = session

        uid = str(uuid4())

        process_user_file_impl(user_file_id=uid, tenant_id="t", redis_locking=True)
        call_count_true = session.get.call_count

        session.reset_mock()
        mock_get_session.reset_mock()
        mock_get_session.return_value.__enter__.return_value = session

        process_user_file_impl(user_file_id=uid, tenant_id="t", redis_locking=False)
        call_count_false = session.get.call_count

        assert call_count_true == call_count_false == 1


class TestDeleteUserFileImpl:
    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.get_redis_client")
    def test_redis_locking_true_acquires_and_releases_lock(
        self,
        mock_get_redis: MagicMock,
        mock_get_session: MagicMock,
    ) -> None:
        redis_client = MagicMock()
        lock = MagicMock()
        lock.acquire.return_value = True
        lock.owned.return_value = True
        redis_client.lock.return_value = lock
        mock_get_redis.return_value = redis_client

        session = _mock_session_returning_none()
        mock_get_session.return_value.__enter__.return_value = session

        delete_user_file_impl(
            user_file_id=str(uuid4()),
            tenant_id="test-tenant",
            redis_locking=True,
        )

        mock_get_redis.assert_called_once()
        lock.acquire.assert_called_once_with(blocking=False)
        lock.release.assert_called_once()

    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.get_redis_client")
    def test_redis_locking_true_skips_when_lock_held(
        self,
        mock_get_redis: MagicMock,
        mock_get_session: MagicMock,
    ) -> None:
        redis_client = MagicMock()
        lock = MagicMock()
        lock.acquire.return_value = False
        redis_client.lock.return_value = lock
        mock_get_redis.return_value = redis_client

        delete_user_file_impl(
            user_file_id=str(uuid4()),
            tenant_id="test-tenant",
            redis_locking=True,
        )

        lock.acquire.assert_called_once()
        mock_get_session.assert_not_called()

    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.get_redis_client")
    def test_redis_locking_false_skips_redis_entirely(
        self,
        mock_get_redis: MagicMock,
        mock_get_session: MagicMock,
    ) -> None:
        session = _mock_session_returning_none()
        mock_get_session.return_value.__enter__.return_value = session

        delete_user_file_impl(
            user_file_id=str(uuid4()),
            tenant_id="test-tenant",
            redis_locking=False,
        )

        mock_get_redis.assert_not_called()
        mock_get_session.assert_called_once()


@patch(
    f"{TASKS_MODULE}.fetch_user_files_with_access_relationships",
    return_value=[],
)
class TestProjectSyncUserFileImpl:
    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.get_redis_client")
    def test_redis_locking_true_acquires_and_releases_lock(
        self,
        mock_get_redis: MagicMock,
        mock_get_session: MagicMock,
        _mock_fetch: MagicMock,
    ) -> None:
        redis_client = MagicMock()
        lock = MagicMock()
        lock.acquire.return_value = True
        lock.owned.return_value = True
        redis_client.lock.return_value = lock
        mock_get_redis.return_value = redis_client

        session = _mock_session_returning_none()
        mock_get_session.return_value.__enter__.return_value = session

        project_sync_user_file_impl(
            user_file_id=str(uuid4()),
            tenant_id="test-tenant",
            redis_locking=True,
        )

        mock_get_redis.assert_called_once()
        redis_client.delete.assert_called_once()
        lock.acquire.assert_called_once_with(blocking=False)
        lock.release.assert_called_once()

    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.get_redis_client")
    def test_redis_locking_true_skips_when_lock_held(
        self,
        mock_get_redis: MagicMock,
        mock_get_session: MagicMock,
        _mock_fetch: MagicMock,
    ) -> None:
        redis_client = MagicMock()
        lock = MagicMock()
        lock.acquire.return_value = False
        redis_client.lock.return_value = lock
        mock_get_redis.return_value = redis_client

        project_sync_user_file_impl(
            user_file_id=str(uuid4()),
            tenant_id="test-tenant",
            redis_locking=True,
        )

        lock.acquire.assert_called_once()
        mock_get_session.assert_not_called()

    @patch(f"{TASKS_MODULE}.get_session_with_current_tenant")
    @patch(f"{TASKS_MODULE}.get_redis_client")
    def test_redis_locking_false_skips_redis_entirely(
        self,
        mock_get_redis: MagicMock,
        mock_get_session: MagicMock,
        _mock_fetch: MagicMock,
    ) -> None:
        session = _mock_session_returning_none()
        mock_get_session.return_value.__enter__.return_value = session

        project_sync_user_file_impl(
            user_file_id=str(uuid4()),
            tenant_id="test-tenant",
            redis_locking=False,
        )

        mock_get_redis.assert_not_called()
        mock_get_session.assert_called_once()
