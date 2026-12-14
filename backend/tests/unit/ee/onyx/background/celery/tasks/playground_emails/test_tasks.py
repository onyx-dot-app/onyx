"""The task that emails refused sign-ups: one run at a time, and one summary
line per run."""

from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest

from ee.onyx.background.celery.tasks.playground_emails import tasks
from ee.onyx.background.celery.tasks.playground_emails.tasks import (
    tell_refused_signups_task,
)
from ee.onyx.server.playground_emails.signups import ToldSignups
from onyx.cache.interface import CacheLockAcquisitionError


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
