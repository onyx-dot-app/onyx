"""Recorder tests: blocking validation outcomes become persisted reports.

Runs the two hook sites (``validate_ccpair_for_user`` and docfetching's
``_get_connector_runner``) against real Postgres with the connector
instantiation mocked: the subject is the recording side effect and its
guarantees (fallback shape, no-clobber, never breaking validation), not the
per-connector validation logic.
"""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
import requests
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docprocessing.utils import (
    NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE,
    is_in_repeated_error_state,
    should_index,
)
from onyx.background.indexing import run_docfetching
from onyx.configs.constants import DocumentSource
from onyx.connectors import factory
from onyx.connectors.capabilities import CredentialCapability
from onyx.connectors.capability_checks import recorder
from onyx.connectors.capability_checks.models import (
    CapabilityCheckResult,
    CapabilityCheckStatus,
    CapabilityVerdict,
    CredentialCapabilityReport,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    CredentialInvalidError,
    UnexpectedValidationError,
)
from onyx.connectors.factory import validate_ccpair_for_user
from onyx.connectors.interfaces import BaseConnector
from onyx.connectors.models import ConnectorStopSignal
from onyx.connectors.personal_index.token_source import TokenRefreshPendingError
from onyx.db.credential_capability import (
    get_capability_report_row,
    upsert_completed_capability_report,
)
from onyx.db.enums import (
    AccessType,
    CapabilityCheckTrigger,
    CapabilityReportRunStatus,
    CCPairRole,
    ConnectorCredentialPairStatus,
    IndexingStatus,
)
from onyx.db.index_attempt import mark_attempt_failed
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)


@pytest.fixture
def blocking_validation(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[ConnectorCredentialPair, MagicMock], None, None]:
    """A Box cc-pair plus a mocked connector behind the blocking
    validation. The source has no named checks, so creation keeps the legacy
    validation and its fallback-shaped record.

    Committed on purpose: the recorder reads and writes through its own session,
    which cannot see this session's uncommitted rows. Teardown removes the pair;
    report rows cascade with the credential.
    """
    cc_pair = make_cc_pair(db_session, source=DocumentSource.BOX)
    connector_mock = MagicMock(spec=BaseConnector)
    monkeypatch.setattr(
        factory, "instantiate_connector", MagicMock(return_value=connector_mock)
    )
    # The early return would skip validation (and thus recording) entirely.
    monkeypatch.setattr(factory, "INTEGRATION_TESTS_MODE", False)
    yield cc_pair, connector_mock
    cleanup_cc_pair(db_session, cc_pair)


@pytest.mark.usefixtures("tenant_context")
def test_success_records_a_fallback_shaped_passed_report(
    db_session: Session,
    blocking_validation: tuple[ConnectorCredentialPair, MagicMock],
) -> None:
    cc_pair, _ = blocking_validation

    result = validate_ccpair_for_user(
        cc_pair.connector_id,
        cc_pair.credential_id,
        AccessType.PUBLIC,
        db_session,
        user=None,
    )

    assert result is True
    row = get_capability_report_row(
        db_session, cc_pair.credential_id, cc_pair.connector_id
    )
    assert row is not None
    assert row.trigger == CapabilityCheckTrigger.CC_PAIR_VALIDATION
    assert row.run_status == CapabilityReportRunStatus.COMPLETED
    assert row.connector_config_hash is not None
    assert row.report is not None
    assert row.report["verdicts"]["indexing"] == "passed"
    (check_result,) = row.report["check_results"]
    assert check_result["check_id"] == "box_connector_settings"
    assert check_result["is_fallback"] is True
    assert check_result["status"] == "passed"


@pytest.mark.usefixtures("tenant_context")
def test_caller_supplied_trigger_lands_on_the_report_row(
    db_session: Session,
    blocking_validation: tuple[ConnectorCredentialPair, MagicMock],
) -> None:
    """
    Verifies non-creation callers (the perm-sync task) can relabel their
    recordings.
    """
    cc_pair, _ = blocking_validation

    validate_ccpair_for_user(
        cc_pair.connector_id,
        cc_pair.credential_id,
        AccessType.PUBLIC,
        db_session,
        trigger=CapabilityCheckTrigger.PERM_SYNC_ATTEMPT,
        user=None,
    )

    row = get_capability_report_row(
        db_session, cc_pair.credential_id, cc_pair.connector_id
    )
    assert row is not None
    assert row.trigger == CapabilityCheckTrigger.PERM_SYNC_ATTEMPT


@pytest.mark.usefixtures("tenant_context")
def test_validation_failure_records_failed_and_still_raises(
    db_session: Session,
    blocking_validation: tuple[ConnectorCredentialPair, MagicMock],
) -> None:
    cc_pair, connector_mock = blocking_validation
    connector_mock.validate_connector_settings.side_effect = ConnectorValidationError(
        "missing scope"
    )

    with pytest.raises(ConnectorValidationError, match="missing scope"):
        validate_ccpair_for_user(
            cc_pair.connector_id,
            cc_pair.credential_id,
            AccessType.PUBLIC,
            db_session,
            user=None,
        )

    row = get_capability_report_row(
        db_session, cc_pair.credential_id, cc_pair.connector_id
    )
    assert row is not None
    assert row.report is not None
    assert row.report["verdicts"]["indexing"] == "failed"
    (check_result,) = row.report["check_results"]
    assert check_result["status"] == "failed"
    assert check_result["message"] == "missing scope"
    assert check_result["error_type"] == "ConnectorValidationError"


@pytest.mark.usefixtures("tenant_context")
def test_unexpected_failure_records_incomplete(
    db_session: Session,
    blocking_validation: tuple[ConnectorCredentialPair, MagicMock],
) -> None:
    """
    Verifies the exception contract carries over: a transient failure is never
    recorded as proof of a broken credential.
    """
    cc_pair, connector_mock = blocking_validation
    connector_mock.validate_connector_settings.side_effect = UnexpectedValidationError(
        "source hiccup"
    )

    with pytest.raises(UnexpectedValidationError):
        validate_ccpair_for_user(
            cc_pair.connector_id,
            cc_pair.credential_id,
            AccessType.PUBLIC,
            db_session,
            user=None,
        )

    row = get_capability_report_row(
        db_session, cc_pair.credential_id, cc_pair.connector_id
    )
    assert row is not None
    assert row.report is not None
    assert row.report["verdicts"]["indexing"] == "indeterminate"


@pytest.mark.usefixtures("tenant_context")
def test_wrapped_creation_failure_records_the_original_exception(
    db_session: Session,
    blocking_validation: tuple[ConnectorCredentialPair, MagicMock],
) -> None:
    """
    Verifies the creation gate raises its wrapper while the report keeps the
    original exception: an unexpected error is INCOMPLETE, never FAILED.
    """
    cc_pair, connector_mock = blocking_validation
    connector_mock.validate_connector_settings.side_effect = RuntimeError("boom")

    with pytest.raises(ConnectorValidationError, match="boom"):
        validate_ccpair_for_user(
            cc_pair.connector_id,
            cc_pair.credential_id,
            AccessType.PUBLIC,
            db_session,
            user=None,
        )

    row = get_capability_report_row(
        db_session, cc_pair.credential_id, cc_pair.connector_id
    )
    assert row is not None
    assert row.report is not None
    assert row.report["verdicts"]["indexing"] == "indeterminate"
    (check_result,) = row.report["check_results"]
    assert check_result["error_type"] == "RuntimeError"


@pytest.mark.usefixtures("tenant_context", "enable_ee")
def test_sync_success_mirrors_the_outcome_onto_perm_sync(
    db_session: Session,
    blocking_validation: tuple[ConnectorCredentialPair, MagicMock],
) -> None:
    """
    Verifies a SYNC-access success also claims the applicable perm-sync
    capability (EE resolution on: applicability comes from the EE hook).
    """
    cc_pair, _ = blocking_validation

    validate_ccpair_for_user(
        cc_pair.connector_id,
        cc_pair.credential_id,
        AccessType.SYNC,
        db_session,
        user=None,
    )

    row = get_capability_report_row(
        db_session, cc_pair.credential_id, cc_pair.connector_id
    )
    assert row is not None
    assert row.report is not None
    rows = sorted(
        (result["check_id"], result["capability"])
        for result in row.report["check_results"]
    )
    assert rows == [
        ("box_connector_settings", "indexing"),
        ("box_perm_sync", "doc_permission_sync"),
        ("box_perm_sync", "external_group_sync"),
    ]
    assert row.report["verdicts"]["doc_permission_sync"] == "passed"


@pytest.mark.usefixtures("tenant_context")
def test_no_clobber_of_a_granular_report(
    db_session: Session,
    blocking_validation: tuple[ConnectorCredentialPair, MagicMock],
) -> None:
    """
    Verifies the coarse recorder never overwrites a named-checks report.
    """
    cc_pair, _ = blocking_validation
    granular = CredentialCapabilityReport(
        credential_id=cc_pair.credential_id,
        source=DocumentSource.BOX,
        connector_id=cc_pair.connector_id,
        checked_at=datetime.now(timezone.utc),
        trigger=CapabilityCheckTrigger.MANUAL,
        verdicts={CredentialCapability.INDEXING: CapabilityVerdict.FAILED},
        check_results=[
            CapabilityCheckResult(
                capability=CredentialCapability.INDEXING,
                check_id="box_named_check",
                display_name="Bot token is valid",
                required=True,
                status=CapabilityCheckStatus.FAILED,
                is_fallback=False,
            )
        ],
    )
    upsert_completed_capability_report(
        db_session,
        credential_id=cc_pair.credential_id,
        connector_id=cc_pair.connector_id,
        source=DocumentSource.BOX,
        trigger=CapabilityCheckTrigger.MANUAL,
        report=granular,
        # Connector-scoped writes must carry the config hash they ran with.
        connector_config_hash="seeded-hash",
    )
    # Commit the seed: the recorder's own session cannot see it uncommitted, and
    # its upsert would block on this transaction's index lock.
    db_session.commit()

    validate_ccpair_for_user(
        cc_pair.connector_id,
        cc_pair.credential_id,
        AccessType.PUBLIC,
        db_session,
        user=None,
    )

    row = get_capability_report_row(
        db_session, cc_pair.credential_id, cc_pair.connector_id
    )
    assert row is not None
    assert row.trigger == CapabilityCheckTrigger.MANUAL
    assert row.report is not None
    (check_result,) = row.report["check_results"]
    assert check_result["check_id"] == "box_named_check"


@pytest.mark.usefixtures("tenant_context")
def test_recorder_failure_never_breaks_validation(
    db_session: Session,
    blocking_validation: tuple[ConnectorCredentialPair, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cc_pair, _ = blocking_validation
    monkeypatch.setattr(
        recorder,
        "upsert_completed_capability_report_unless_granular",
        MagicMock(side_effect=RuntimeError("db down")),
    )

    assert (
        validate_ccpair_for_user(
            cc_pair.connector_id,
            cc_pair.credential_id,
            AccessType.PUBLIC,
            db_session,
            user=None,
        )
        is True
    )


@pytest.fixture
def docfetching_validation(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[IndexAttempt, MagicMock], None, None]:
    """A committed Slack index attempt with docfetching's instantiation mocked.

    Mirrors ``blocking_validation`` for the ``_get_connector_runner`` hook.
    """
    cc_pair = make_cc_pair(db_session, source=DocumentSource.SLACK)
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=None,
        from_beginning=False,
        status=IndexingStatus.NOT_STARTED,
    )
    db_session.add(attempt)
    db_session.commit()
    db_session.refresh(attempt)
    instantiate_mock = MagicMock()
    monkeypatch.setattr(run_docfetching, "instantiate_connector", instantiate_mock)
    monkeypatch.setattr(run_docfetching, "INTEGRATION_TESTS_MODE", False)
    yield attempt, instantiate_mock
    # The attempt does not cascade from the pair; its stage-metric rows cascade
    # from the attempt.
    db_session.query(IndexAttempt).filter(IndexAttempt.id == attempt.id).delete(
        synchronize_session="fetch"
    )
    db_session.commit()
    cleanup_cc_pair(db_session, cc_pair)


@pytest.mark.usefixtures("tenant_context")
def test_docfetching_failure_records_through_the_indexing_attempt_hook(
    db_session: Session,
    docfetching_validation: tuple[IndexAttempt, MagicMock],
) -> None:
    """
    Verifies the second hook site: a validation failure at docfetching start
    lands as an INDEXING_ATTEMPT-triggered report and still propagates.
    """
    attempt, instantiate_mock = docfetching_validation
    instantiate_mock.side_effect = RuntimeError("source down")
    cc_pair = attempt.connector_credential_pair

    with pytest.raises(RuntimeError, match="source down"):
        run_docfetching._get_connector_runner(
            db_session=db_session,
            attempt=attempt,
            batch_size=16,
            start_time=datetime.now(timezone.utc),
            end_time=datetime.now(timezone.utc),
            include_permissions=False,
            leave_connector_active=True,
        )

    row = get_capability_report_row(
        db_session, cc_pair.credential_id, cc_pair.connector_id
    )
    assert row is not None
    assert row.trigger == CapabilityCheckTrigger.INDEXING_ATTEMPT
    assert row.report is not None
    assert row.report["verdicts"]["indexing"] == "indeterminate"
    (check_result,) = row.report["check_results"]
    assert check_result["is_fallback"] is True
    assert check_result["error_type"] == "RuntimeError"


@pytest.mark.usefixtures("tenant_context")
def test_a_stop_during_docfetching_validation_leaves_the_pair_active(
    db_session: Session,
    docfetching_validation: tuple[IndexAttempt, MagicMock],
) -> None:
    """A canceled attempt can stop while validation waits for the source-API
    limiter. The stop is no validation outcome: the pair stays active and no
    report is recorded."""
    attempt, instantiate_mock = docfetching_validation
    instantiate_mock.return_value.validate_connector_settings.side_effect = (
        ConnectorStopSignal("canceled")
    )
    cc_pair = attempt.connector_credential_pair
    assert cc_pair.status == ConnectorCredentialPairStatus.ACTIVE

    with pytest.raises(ConnectorStopSignal):
        run_docfetching._get_connector_runner(
            db_session=db_session,
            attempt=attempt,
            batch_size=16,
            start_time=datetime.now(timezone.utc),
            end_time=datetime.now(timezone.utc),
            include_permissions=False,
            leave_connector_active=False,
        )

    db_session.expire_all()
    assert cc_pair.status == ConnectorCredentialPairStatus.ACTIVE
    assert (
        get_capability_report_row(
            db_session, cc_pair.credential_id, cc_pair.connector_id
        )
        is None
    )


@pytest.mark.usefixtures("tenant_context")
def test_a_stop_during_docfetching_validation_cancels_the_attempt(
    db_session: Session,
    docfetching_validation: tuple[IndexAttempt, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stop while validation waits for the source-API limiter ends the
    attempt as canceled, as a stop during extraction does, not as failed."""
    attempt, instantiate_mock = docfetching_validation
    instantiate_mock.return_value.validate_connector_settings.side_effect = (
        ConnectorStopSignal("canceled")
    )
    attempt.search_settings_id = get_current_search_settings(db_session).id
    attempt.status = IndexingStatus.IN_PROGRESS
    db_session.commit()
    monkeypatch.setattr(run_docfetching, "get_document_batch_storage", MagicMock())

    run_docfetching.connector_document_extraction(
        app=MagicMock(),
        index_attempt_id=attempt.id,
        cc_pair_id=attempt.connector_credential_pair_id,
        search_settings_id=attempt.search_settings_id,
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        callback=None,
    )

    db_session.expire_all()
    refreshed = db_session.get(IndexAttempt, attempt.id)
    assert refreshed is not None
    assert refreshed.status == IndexingStatus.CANCELED
    assert (
        refreshed.connector_credential_pair.status
        == ConnectorCredentialPairStatus.ACTIVE
    )


@pytest.mark.usefixtures("tenant_context")
def test_pass_without_a_settings_probe_replaces_an_earlier_failure(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verifies a later pass on a source with no settings probe replaces the
    failed fallback report that an earlier pass wrote.
    """
    cc_pair = make_cc_pair(db_session, source=DocumentSource.GITLAB)
    instantiate_mock = MagicMock(side_effect=RuntimeError("bad url"))
    monkeypatch.setattr(factory, "instantiate_connector", instantiate_mock)
    monkeypatch.setattr(factory, "INTEGRATION_TESTS_MODE", False)
    try:
        with pytest.raises(ConnectorValidationError):
            validate_ccpair_for_user(
                cc_pair.connector_id,
                cc_pair.credential_id,
                AccessType.PUBLIC,
                db_session,
                user=None,
            )
        failed_row = get_capability_report_row(
            db_session, cc_pair.credential_id, cc_pair.connector_id
        )
        assert failed_row is not None
        assert failed_row.report is not None
        assert failed_row.report["check_results"]
        instantiate_mock.side_effect = None
        instantiate_mock.return_value = MagicMock(spec=BaseConnector)

        validate_ccpair_for_user(
            cc_pair.connector_id,
            cc_pair.credential_id,
            AccessType.PUBLIC,
            db_session,
            user=None,
        )

        db_session.expire_all()
        row = get_capability_report_row(
            db_session, cc_pair.credential_id, cc_pair.connector_id
        )
        assert row is not None
        assert row.report is not None
        assert row.report["check_results"] == []
        assert row.report["verdicts"]["indexing"] != "failed"
    finally:
        cleanup_cc_pair(db_session, cc_pair)


@pytest.mark.usefixtures("tenant_context")
@pytest.mark.parametrize(
    ("role", "error", "expected_status"),
    [
        (
            CCPairRole.STANDARD,
            CredentialExpiredError("The source refused the token (401)."),
            ConnectorCredentialPairStatus.PAUSED,
        ),
        (
            CCPairRole.USER,
            CredentialExpiredError("The source refused the token (401)."),
            ConnectorCredentialPairStatus.INVALID,
        ),
        (
            CCPairRole.USER,
            CredentialInvalidError("The token lacks a scope."),
            ConnectorCredentialPairStatus.INVALID,
        ),
        (
            CCPairRole.USER,
            TokenRefreshPendingError("The refresh did not complete."),
            ConnectorCredentialPairStatus.ACTIVE,
        ),
        (
            CCPairRole.USER,
            RuntimeError("bad config"),
            ConnectorCredentialPairStatus.PAUSED,
        ),
    ],
)
def test_a_refused_token_sets_a_personal_index_user_pair_invalid(
    db_session: Session,
    docfetching_validation: tuple[IndexAttempt, MagicMock],
    role: CCPairRole,
    error: Exception,
    expected_status: ConnectorCredentialPairStatus,
) -> None:
    """A credential error at validation stops a USER pair as INVALID: the
    member sees Reconnect, and a new sign-in sets it ACTIVE again. A refresh
    that did not complete leaves it active. Any other pair or error pauses,
    as before."""
    attempt, instantiate_mock = docfetching_validation
    instantiate_mock.return_value.validate_connector_settings.side_effect = error
    cc_pair = attempt.connector_credential_pair
    if role == CCPairRole.USER:
        # ck_cc_pair_role_personal: a user pair is PERSONAL.
        cc_pair.access_type = AccessType.PERSONAL
    cc_pair.role = role
    db_session.commit()
    assert cc_pair.status == ConnectorCredentialPairStatus.ACTIVE

    with pytest.raises(type(error)):
        run_docfetching._get_connector_runner(
            db_session=db_session,
            attempt=attempt,
            batch_size=16,
            start_time=datetime.now(timezone.utc),
            end_time=datetime.now(timezone.utc),
            include_permissions=False,
            leave_connector_active=False,
        )

    db_session.refresh(cc_pair)
    assert cc_pair.status == expected_status


def _start_run(db_session: Session, attempt: IndexAttempt) -> None:
    run_docfetching._get_connector_runner(
        db_session=db_session,
        attempt=attempt,
        batch_size=16,
        start_time=datetime.now(timezone.utc),
        end_time=datetime.now(timezone.utc),
        include_permissions=False,
        leave_connector_active=False,
    )


@pytest.mark.usefixtures("tenant_context")
@pytest.mark.parametrize("fails_at", ["instantiation", "validation"])
@pytest.mark.parametrize(
    ("error", "handled", "expected_status"),
    [
        (
            ConnectorValidationError("DNS resolution failed"),
            requests.ConnectionError("name resolution"),
            ConnectorCredentialPairStatus.ACTIVE,
        ),
        (
            CredentialInvalidError("The source refused the token."),
            requests.ConnectionError("name resolution"),
            ConnectorCredentialPairStatus.PAUSED,
        ),
        (
            ConnectorValidationError("No spaces found"),
            None,
            ConnectorCredentialPairStatus.PAUSED,
        ),
    ],
)
def test_only_an_unavailable_source_leaves_the_pair_active(
    db_session: Session,
    docfetching_validation: tuple[IndexAttempt, MagicMock],
    fails_at: str,
    error: Exception,
    handled: Exception | None,
    expected_status: ConnectorCredentialPairStatus,
) -> None:
    attempt, instantiate_mock = docfetching_validation
    error.__context__ = handled
    if fails_at == "instantiation":
        instantiate_mock.side_effect = error
    else:
        instantiate_mock.return_value.validate_connector_settings.side_effect = error
    cc_pair = attempt.connector_credential_pair
    assert cc_pair.status == ConnectorCredentialPairStatus.ACTIVE

    with pytest.raises(type(error)):
        _start_run(db_session, attempt)

    db_session.refresh(cc_pair)
    assert cc_pair.status == expected_status


@pytest.mark.usefixtures("tenant_context")
def test_a_source_that_stays_away_reaches_the_repeated_error_state(
    db_session: Session,
    docfetching_validation: tuple[IndexAttempt, MagicMock],
) -> None:
    """An address that is wrong for ever: each refresh tries one time, and the
    failed runs flag the pair, which raises the admin alert."""
    first_attempt, instantiate_mock = docfetching_validation
    instantiate_mock.side_effect = requests.ConnectionError("name resolution")
    cc_pair = first_attempt.connector_credential_pair
    refresh_freq = 3600
    cc_pair.connector.refresh_freq = refresh_freq
    search_settings = get_current_search_settings(db_session)
    db_session.commit()

    def is_due() -> bool:
        return should_index(cc_pair, search_settings, False, db_session)

    def is_flagged() -> bool:
        return is_in_repeated_error_state(cc_pair, search_settings.id, db_session)

    attempts: list[IndexAttempt] = []
    try:
        for _ in range(NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE):
            assert is_due()
            assert not is_flagged()
            attempt = IndexAttempt(
                connector_credential_pair_id=cc_pair.id,
                search_settings_id=search_settings.id,
                from_beginning=False,
                status=IndexingStatus.IN_PROGRESS,
            )
            db_session.add(attempt)
            db_session.commit()
            attempts.append(attempt)
            with pytest.raises(requests.ConnectionError):
                _start_run(db_session, attempt)
            mark_attempt_failed(attempt.id, db_session, failure_reason="unreachable")

            db_session.refresh(cc_pair)
            assert cc_pair.status == ConnectorCredentialPairStatus.ACTIVE
            assert not is_due()
            attempt.time_updated = datetime.now(timezone.utc) - timedelta(
                seconds=refresh_freq + 1
            )
            db_session.commit()

        assert is_flagged()
    finally:
        db_session.rollback()
        for attempt in attempts:
            db_session.delete(attempt)
        db_session.commit()
