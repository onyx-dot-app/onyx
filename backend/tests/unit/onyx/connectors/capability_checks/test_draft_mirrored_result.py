"""A mirrored check_id emitted for a capability the draft run planned as
NOT_APPLICABLE must not crash the draft task's ``on_result``.

Regression test for onyx#19217: the runner executes a check_id once and
records one result per registered capability, including a mirrored
capability the draft snapshot marked NOT_APPLICABLE (so it is absent from
``pending``). The old bare ``next(...)`` raised StopIteration, the task
marked the run FAILED_TO_RUN, and "List mailboxes" stayed running forever.
"""

from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.background.celery.tasks.capability_checks import (
    tasks as capability_check_tasks,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks import draft_runs, runner
from onyx.connectors.capability_checks.draft_runs import (
    DraftRunStatus,
    load_draft_run,
)
from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
    CredentialCapability,
    DraftCheckStateKind,
)
from onyx.connectors.slack.config import SlackConnectorConfig
from onyx.db.enums import AccessType
from onyx.db.models import Credential, User
from onyx.server.documents import capability_check_runs
from onyx.server.documents.capability_check_runs import (
    start_draft_capability_check_run,
)
from tests.unit.fakes import FakeCache

_SIGN_IN = "sign_in"
_LIST = "list_items"


class _MirroredCheck(CapabilityCheck):
    """One check class registered under two capabilities (mirrored), as
    Outlook's mailbox-listing check is."""

    def __init__(
        self,
        capability: CredentialCapability,
        runs: list[str],
    ) -> None:
        super().__init__(
            capability=capability,
            check_id=_LIST,
            display_name="List mailboxes",
            requires_connector_instance=False,
        )
        self._runs = runs

    def run(self, context: CapabilityCheckContext) -> None:  # noqa: ARG002
        self._runs.append(self.capability.value)


class _SignInCheck(CapabilityCheck):
    def __init__(self, runs: list[str]) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id=_SIGN_IN,
            display_name="Sign in",
            requires_connector_instance=False,
        )
        self._runs = runs

    def run(self, context: CapabilityCheckContext) -> None:  # noqa: ARG002
        self._runs.append(self.check_id)


class _Harness:
    """A PUBLIC-access draft run whose checks include a mirrored check_id:
    INDEXING (applicable, PENDING) and DOC_PERMISSION_SYNC (not applicable
    under PUBLIC access, planned NOT_APPLICABLE, absent from pending)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.runs: list[str] = []
        self.checks: list[CapabilityCheck[Any]] = [
            _SignInCheck(self.runs),
            _MirroredCheck(CredentialCapability.INDEXING, self.runs),
            _MirroredCheck(CredentialCapability.DOC_PERMISSION_SYNC, self.runs),
        ]
        self.cache = FakeCache()
        self.send_task = MagicMock()
        self.user = MagicMock(spec=User)
        self.user.id = uuid4()
        self.credential = Credential(
            id=7,
            source=DocumentSource.SLACK,
            credential_json=None,
            time_updated=datetime(2026, 10, 1, tzinfo=timezone.utc),
        )
        monkeypatch.setattr(draft_runs, "get_cache_backend", lambda: self.cache)
        monkeypatch.setattr(
            capability_check_runs.client_app, "send_task", self.send_task
        )
        monkeypatch.setattr(
            capability_check_runs, "assert_user_can_use_credential", MagicMock()
        )
        for module in (capability_check_runs, runner, capability_check_tasks):
            monkeypatch.setattr(
                module, "get_capability_checks", lambda _source: self.checks
            )
        monkeypatch.setattr(runner, "get_source_operations_class", lambda _: None)
        monkeypatch.setattr(
            capability_check_tasks,
            "get_session_with_current_tenant",
            lambda: nullcontext(MagicMock()),
        )
        monkeypatch.setattr(
            capability_check_tasks,
            "fetch_credential_by_id",
            lambda _id, _session: self.credential,
        )

    def run_task(self) -> Any:
        snapshot = start_draft_capability_check_run(
            MagicMock(),
            user=self.user,
            credential=self.credential,
            source=DocumentSource.SLACK,
            config_class=SlackConnectorConfig,
            access_type=AccessType.PUBLIC,
            draft_key="form-mirrored",
            form_values={},
        )
        assert self.send_task.called
        capability_check_tasks.run_draft_capability_checks_task(
            **self.send_task.call_args.kwargs["kwargs"]
        )
        run = load_draft_run(snapshot.run_id)
        assert run is not None
        return run.snapshot


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> _Harness:
    return _Harness(monkeypatch)


def test_mirrored_not_applicable_result_does_not_crash_draft_run(
    harness: _Harness,
) -> None:
    """The DOC_PERMISSION_SYNC mirror is NOT_APPLICABLE for PUBLIC access,
    so it never enters ``pending``; the runner still emits its (mirrored)
    result. ``on_result`` must skip applying it instead of raising
    StopIteration, and the run must complete with the INDEXING result
    applied and the NOT_APPLICABLE state untouched."""
    snapshot = harness.run_task()

    states = {
        (check.check_id, check.capability): check.state for check in snapshot.checks
    }
    assert (
        states[(_LIST, CredentialCapability.DOC_PERMISSION_SYNC)]
        == DraftCheckStateKind.NOT_APPLICABLE
    )
    assert states[(_LIST, CredentialCapability.INDEXING)] == DraftCheckStateKind.PASSED
    assert (
        states[(_SIGN_IN, CredentialCapability.INDEXING)] == DraftCheckStateKind.PASSED
    )
    assert snapshot.status == DraftRunStatus.COMPLETED
    # The mirrored check executed once (the INDEXING registration).
    assert harness.runs == [_SIGN_IN, CredentialCapability.INDEXING.value]
