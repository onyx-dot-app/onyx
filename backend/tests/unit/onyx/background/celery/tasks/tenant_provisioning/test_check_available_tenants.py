"""
Unit tests for the check_available_tenants task.

Tests verify:
- Provisioning loop calls pre_provision_tenant the correct number of times
- Batch size is capped at _MAX_TENANTS_PER_RUN
- A failure in one provisioning call does not stop subsequent calls
- No provisioning happens when pool is already full
- TARGET_AVAILABLE_TENANTS is respected
"""

from unittest.mock import MagicMock

import pytest

from ee.onyx.background.celery.tasks.tenant_provisioning.tasks import (
    _MAX_TENANTS_PER_RUN,
    check_available_tenants,
)
from onyx.configs.constants import OnyxCeleryQueues, OnyxCeleryTask

# Access the underlying function directly, bypassing Celery's task wrapper
# which injects `self` as the first argument when bind=True.
_check_available_tenants = check_available_tenants.run


@pytest.fixture()
def _enable_multi_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "ee.onyx.background.celery.tasks.tenant_provisioning.tasks.MULTI_TENANT",
        True,
    )


@pytest.fixture()
def mock_redis(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock_lock = MagicMock()
    mock_lock.acquire.return_value = True

    mock_client = MagicMock()
    mock_client.lock.return_value = mock_lock

    monkeypatch.setattr(
        "ee.onyx.background.celery.tasks.tenant_provisioning.tasks.get_redis_client",
        lambda tenant_id: mock_client,  # noqa: ARG005
    )
    return mock_client


@pytest.fixture()
def mock_pre_provision(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock = MagicMock(return_value=True)
    monkeypatch.setattr(
        "ee.onyx.background.celery.tasks.tenant_provisioning.tasks.pre_provision_tenant",
        mock,
    )
    return mock


def _mock_available_count(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    """Set up the DB session mock to return a specific available tenant count."""
    mock_session = MagicMock()
    mock_session.__enter__ = MagicMock(return_value=mock_session)
    mock_session.__exit__ = MagicMock(return_value=False)
    mock_session.query.return_value.count.return_value = count

    monkeypatch.setattr(
        "ee.onyx.background.celery.tasks.tenant_provisioning.tasks.get_session_with_shared_schema",
        lambda: mock_session,
    )


@pytest.mark.usefixtures("_enable_multi_tenant", "mock_redis")
class TestCheckAvailableTenants:
    def test_provisions_all_needed_tenants(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mock_pre_provision: MagicMock,
    ) -> None:
        """When pool has 2 and target is 5, should provision 3."""
        monkeypatch.setattr(
            "ee.onyx.background.celery.tasks.tenant_provisioning.tasks.TARGET_AVAILABLE_TENANTS",
            5,
        )
        _mock_available_count(monkeypatch, 2)

        _check_available_tenants()

        assert mock_pre_provision.call_count == 3

    def test_batch_capped_at_max_per_run(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mock_pre_provision: MagicMock,
    ) -> None:
        """When pool needs more than _MAX_TENANTS_PER_RUN, cap the batch."""
        monkeypatch.setattr(
            "ee.onyx.background.celery.tasks.tenant_provisioning.tasks.TARGET_AVAILABLE_TENANTS",
            20,
        )
        _mock_available_count(monkeypatch, 0)

        _check_available_tenants()

        assert mock_pre_provision.call_count == _MAX_TENANTS_PER_RUN

    def test_no_provisioning_when_pool_full(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mock_pre_provision: MagicMock,
    ) -> None:
        """When pool already meets target, should not provision anything."""
        monkeypatch.setattr(
            "ee.onyx.background.celery.tasks.tenant_provisioning.tasks.TARGET_AVAILABLE_TENANTS",
            5,
        )
        _mock_available_count(monkeypatch, 5)

        _check_available_tenants()

        assert mock_pre_provision.call_count == 0

    def test_no_provisioning_when_pool_exceeds_target(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mock_pre_provision: MagicMock,
    ) -> None:
        """When pool exceeds target, should not provision anything."""
        monkeypatch.setattr(
            "ee.onyx.background.celery.tasks.tenant_provisioning.tasks.TARGET_AVAILABLE_TENANTS",
            5,
        )
        _mock_available_count(monkeypatch, 8)

        _check_available_tenants()

        assert mock_pre_provision.call_count == 0

    def test_failure_does_not_stop_remaining(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mock_pre_provision: MagicMock,
    ) -> None:
        """If one provisioning fails, the rest should still be attempted."""
        monkeypatch.setattr(
            "ee.onyx.background.celery.tasks.tenant_provisioning.tasks.TARGET_AVAILABLE_TENANTS",
            5,
        )
        _mock_available_count(monkeypatch, 0)

        call_count = 0

        def side_effect() -> bool:
            nonlocal call_count
            call_count += 1
            if call_count in (2, 4):
                raise RuntimeError("provisioning failed")
            return True

        mock_pre_provision.side_effect = side_effect

        _check_available_tenants()

        assert mock_pre_provision.call_count == 5

    def test_skips_when_not_multi_tenant(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mock_pre_provision: MagicMock,
    ) -> None:
        """Should not provision when multi-tenancy is disabled."""
        monkeypatch.setattr(
            "ee.onyx.background.celery.tasks.tenant_provisioning.tasks.MULTI_TENANT",
            False,
        )

        _check_available_tenants()

        assert mock_pre_provision.call_count == 0

    def test_skips_when_lock_not_acquired(
        self,
        mock_redis: MagicMock,
        mock_pre_provision: MagicMock,
    ) -> None:
        """Should skip when another instance holds the lock."""
        mock_redis.lock.return_value.acquire.return_value = False

        _check_available_tenants()

        assert mock_pre_provision.call_count == 0

    def test_lock_release_failure_does_not_raise(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mock_redis: MagicMock,
        mock_pre_provision: MagicMock,
    ) -> None:
        """LockNotOwnedError on release should be caught, not propagated."""
        from redis.exceptions import LockNotOwnedError

        monkeypatch.setattr(
            "ee.onyx.background.celery.tasks.tenant_provisioning.tasks.TARGET_AVAILABLE_TENANTS",
            5,
        )
        _mock_available_count(monkeypatch, 4)

        mock_redis.lock.return_value.release.side_effect = LockNotOwnedError("expired")

        _check_available_tenants()

        assert mock_pre_provision.call_count == 1


_TASKS = "ee.onyx.background.celery.tasks.tenant_provisioning.tasks"


@pytest.fixture()
def send_task(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock = MagicMock()
    # The app of the task behind ``_check_available_tenants``; the task proxy
    # resolves the current app, which another test may have changed.
    monkeypatch.setattr(_check_available_tenants.__self__.app, "send_task", mock)
    return mock


@pytest.fixture()
def playground_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    """Playground emails on, and a pool that already has a tenant."""
    monkeypatch.setattr(f"{_TASKS}.PLAYGROUND_EMAILS_ON", True)
    monkeypatch.setattr(f"{_TASKS}.TARGET_AVAILABLE_TENANTS", 1)
    _mock_available_count(monkeypatch, 1)


@pytest.mark.usefixtures("_enable_multi_tenant", "mock_redis", "mock_pre_provision")
class TestRefusedSignupEmails:
    """After a run that leaves tenants in the pool, the playground's emails to
    refused sign-ups go to the light worker."""

    @pytest.mark.parametrize(
        ("emails_on", "available", "target", "sends"),
        [
            (True, 3, 3, True),
            (True, 0, 2, True),
            (True, 0, 0, False),
            (False, 3, 3, False),
        ],
    )
    def test_sent_only_with_emails_on_and_tenants_in_the_pool(
        self,
        monkeypatch: pytest.MonkeyPatch,
        send_task: MagicMock,
        emails_on: bool,
        available: int,
        target: int,
        sends: bool,
    ) -> None:
        monkeypatch.setattr(f"{_TASKS}.PLAYGROUND_EMAILS_ON", emails_on)
        monkeypatch.setattr(f"{_TASKS}.TARGET_AVAILABLE_TENANTS", target)
        _mock_available_count(monkeypatch, available)

        _check_available_tenants()

        assert send_task.called is sends

    @pytest.mark.usefixtures("playground_pool")
    def test_goes_to_the_light_worker_with_an_expiry(
        self, send_task: MagicMock
    ) -> None:
        _check_available_tenants()

        send_task.assert_called_once()
        assert send_task.call_args.args == (
            OnyxCeleryTask.CLOUD_PLAYGROUND_TELL_REFUSED_SIGNUPS,
        )
        assert send_task.call_args.kwargs["queue"] == OnyxCeleryQueues.PLAYGROUND_EMAILS
        assert send_task.call_args.kwargs["expires"] > 0

    @pytest.mark.usefixtures("playground_pool")
    def test_sent_after_the_pool_lock_is_released(
        self, mock_redis: MagicMock, send_task: MagicMock
    ) -> None:
        order: list[str] = []
        mock_redis.lock.return_value.release.side_effect = lambda: order.append(
            "release"
        )
        send_task.side_effect = lambda *_, **__: order.append("send")

        _check_available_tenants()

        assert order == ["release", "send"]
