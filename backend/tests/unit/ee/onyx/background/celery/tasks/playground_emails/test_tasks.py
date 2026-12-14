"""The playground email tasks: the next-day emails to refused sign-ups, one run
at a time with one summary line, and the per-tenant trial email job."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from ee.onyx.background.celery.tasks.playground_emails import tasks
from ee.onyx.background.celery.tasks.playground_emails.tasks import (
    playground_send_due_email,
    tell_refused_signups_task,
)
from ee.onyx.server.playground_emails.models import ToldSignups
from ee.onyx.server.tenants.models import TenantUsageLimitState
from onyx.cache.interface import CacheLockAcquisitionError
from onyx.server.features.lifecycle_emails.models import Period
from onyx.server.features.playground_onboarding.models import PlaygroundOnboarding
from onyx.server.features.suggested_questions.models import UseCase

FIELDS = {"domain": "@acme.com"}


@pytest.fixture
def tell(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    tell = MagicMock(return_value=ToldSignups())
    monkeypatch.setattr(tasks, "tell_refused_signups", tell)
    monkeypatch.setattr(tasks, "PLAYGROUND_EMAILS_ON", True)
    return tell


@pytest.fixture
def logger(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    logger = MagicMock()
    monkeypatch.setattr(tasks, "task_logger", logger)
    return logger


@pytest.fixture
def lock_free(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def free(**_: object) -> Iterator[None]:
        yield

    monkeypatch.setattr(tasks, "cache_shared_lock", free)


@pytest.mark.usefixtures("lock_free")
def test_tells_before_the_lock_runs_out(tell: MagicMock) -> None:
    tell_refused_signups_task()

    deadline = tell.call_args.kwargs["deadline"]
    lead = deadline - tasks.monotonic()
    assert 0 < lead <= tasks._LOCK_TIMEOUT_S - tasks._LOCK_MARGIN_S


def test_another_run_holding_the_lock_skips_this_one(
    tell: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    @contextmanager
    def held(**_: object) -> Iterator[None]:
        raise CacheLockAcquisitionError("held")
        yield

    monkeypatch.setattr(tasks, "cache_shared_lock", held)

    tell_refused_signups_task()

    tell.assert_not_called()


@pytest.mark.usefixtures("lock_free")
def test_nothing_runs_while_emails_are_off(
    tell: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tasks, "PLAYGROUND_EMAILS_ON", False)

    tell_refused_signups_task()

    tell.assert_not_called()


@pytest.mark.usefixtures("lock_free")
@pytest.mark.parametrize(
    ("told", "infos", "warnings"),
    [
        (ToldSignups(), 0, 0),
        (ToldSignups(sent=2), 1, 0),
        (ToldSignups(sent=1, failed=3, last_error="ConnectionError()"), 0, 1),
    ],
)
def test_one_summary_line_per_run(
    tell: MagicMock, logger: MagicMock, told: ToldSignups, infos: int, warnings: int
) -> None:
    tell.return_value = told

    tell_refused_signups_task()

    assert logger.info.call_count == infos
    assert logger.warning.call_count == warnings


class TestPlaygroundSendDueEmail:
    """The trial email job: the creator and the trial set the person and the
    period, and most runs stop early."""

    TRIAL_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
    TRIAL_END = TRIAL_START + timedelta(days=14)
    DELETE_AT = TRIAL_END + timedelta(days=7)

    @pytest.fixture
    def creator(self) -> MagicMock:
        person = MagicMock()
        person.id = uuid4()
        person.email = "ada@acme.com"
        person.is_active = True
        return person

    @pytest.fixture
    def fields(self) -> MagicMock:
        return MagicMock(return_value=FIELDS)

    @pytest.fixture
    def run(
        self, monkeypatch: pytest.MonkeyPatch, creator: MagicMock, fields: MagicMock
    ) -> MagicMock:
        """Wires the job to fakes; returns the engine run."""
        run = MagicMock(return_value=None)

        @contextmanager
        def session() -> Iterator[MagicMock]:
            yield MagicMock()

        monkeypatch.setattr(tasks, "PLAYGROUND_EMAILS_ON", True)
        monkeypatch.setattr(
            tasks,
            "load_onboarding",
            lambda: PlaygroundOnboarding(
                owner_user_id=creator.id, use_case=UseCase.SALES
            ),
        )
        monkeypatch.setattr(tasks, "lifecycle_emails_due", lambda *_: True)
        monkeypatch.setattr(
            tasks,
            "cached_tenant_usage_limit_state",
            lambda _tenant_id: TenantUsageLimitState(
                trial_start=self.TRIAL_START,
                trial_end=self.TRIAL_END,
                delete_at=self.DELETE_AT,
            ),
        )
        monkeypatch.setattr(tasks, "get_session_with_current_tenant", session)
        monkeypatch.setattr(tasks, "fetch_user_by_id", lambda *_: creator)
        monkeypatch.setattr(tasks, "trial_email_fields", fields)
        monkeypatch.setattr(tasks, "run_lifecycle_emails", run)
        return run

    def test_runs_the_engine_for_the_creator_over_the_trial(
        self, run: MagicMock, creator: MagicMock, fields: MagicMock
    ) -> None:
        playground_send_due_email(tenant_id="tenant")

        _db, person, emails, period, _now, values = run.call_args.args
        assert person is creator
        assert emails is tasks.TRIAL_EMAILS
        assert period == Period(start=self.TRIAL_START, end=self.TRIAL_END)
        assert values is FIELDS
        fields.assert_called_once_with(creator, self.TRIAL_END, self.DELETE_AT)

    @pytest.mark.parametrize(
        "change",
        [
            ("PLAYGROUND_EMAILS_ON", False),
            ("load_onboarding", lambda: None),
            ("lifecycle_emails_due", lambda *_: False),
            (
                "cached_tenant_usage_limit_state",
                lambda _tenant_id: TenantUsageLimitState(),
            ),
        ],
        ids=["emails off", "no onboarding", "not due", "no trial dates"],
    )
    def test_stops_early(
        self,
        run: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        change: tuple[str, object],
    ) -> None:
        monkeypatch.setattr(tasks, *change)

        playground_send_due_email(tenant_id="tenant")

        run.assert_not_called()

    def test_an_inactive_creator_gets_nothing(
        self, run: MagicMock, creator: MagicMock
    ) -> None:
        creator.is_active = False

        playground_send_due_email(tenant_id="tenant")

        run.assert_not_called()

    def test_a_failure_is_logged_once(self, run: MagicMock, logger: MagicMock) -> None:
        run.side_effect = ConnectionError("smtp down")

        playground_send_due_email(tenant_id="tenant")

        logger.exception.assert_called_once()
        logger.info.assert_not_called()

    def test_a_send_is_logged_once(self, run: MagicMock, logger: MagicMock) -> None:
        run.return_value = "day1_questions"

        playground_send_due_email(tenant_id="tenant")

        logger.info.assert_called_once()
