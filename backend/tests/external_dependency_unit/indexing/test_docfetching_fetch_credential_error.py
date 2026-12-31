"""The source can refuse a personal index user's token after validation
passed: the user revoked it during the run, or the connector's validation does
not call the source. The fetch then raises the credential error, and a USER
pair must stop as INVALID (the member sees Reconnect), as for a refusal at
validation. An admin pause stays, and other pairs keep the attempt failure
rules of before."""

from collections.abc import Callable, Generator
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.background.indexing import run_docfetching
from onyx.background.indexing.run_docfetching import connector_document_extraction
from onyx.connectors.exceptions import CredentialExpiredError, CredentialInvalidError
from onyx.connectors.interfaces import CheckpointedConnector
from onyx.connectors.models import ConnectorCheckpoint
from onyx.connectors.personal_index.token_source import TokenRefreshPendingError
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    AccessType,
    CCPairRole,
    ConnectorCredentialPairStatus,
    IndexingStatus,
)
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair_and_attempts,
    make_cc_pair,
)


@pytest.fixture
def cc_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session)
    try:
        yield pair
    finally:
        cleanup_cc_pair_and_attempts(db_session, pair)


def _wrapped_refusal() -> Exception:
    try:
        raise CredentialExpiredError("Google refused the user's access token.")
    except CredentialExpiredError as error:
        try:
            raise RuntimeError("Listing the inventory failed.") from error
        except RuntimeError as wrapper:
            return wrapper


def _status(db_session: Session, cc_pair_id: int) -> ConnectorCredentialPairStatus:
    db_session.expire_all()
    return db_session.scalars(
        select(ConnectorCredentialPair.status).where(
            ConnectorCredentialPair.id == cc_pair_id
        )
    ).one()


def _fetch_raising(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    error: Exception,
    during_fetch: Callable[[], None] = lambda: None,
) -> MagicMock:
    """Runs docfetching with a connector whose validation passes and whose
    fetch raises ``error``. Returns the mock of ``_report_rejected_token``."""
    search_settings_id = get_current_search_settings(db_session).id
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=search_settings_id,
        from_beginning=False,
        status=IndexingStatus.IN_PROGRESS,
        celery_task_id=f"test_celery_task_{uuid4().hex[:8]}",
    )
    db_session.add(attempt)
    db_session.commit()

    def fetch(_checkpoint: object) -> None:
        during_fetch()
        raise error

    runner = MagicMock()
    runner.connector = MagicMock(spec=CheckpointedConnector)
    runner.connector.build_dummy_checkpoint.return_value = ConnectorCheckpoint(
        has_more=True
    )
    runner.include_permissions = False
    runner.run.side_effect = fetch
    with (
        patch.object(run_docfetching, "_get_connector_runner", return_value=runner),
        patch.object(run_docfetching, "MemoryTracer"),
        patch.object(run_docfetching, "_report_rejected_token") as report,
        pytest.raises(type(error)),
    ):
        connector_document_extraction(
            app=MagicMock(),
            index_attempt_id=attempt.id,
            cc_pair_id=cc_pair.id,
            search_settings_id=search_settings_id,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            callback=None,
        )
    return report


def _make_user_pair(db_session: Session, cc_pair: ConnectorCredentialPair) -> None:
    # ck_cc_pair_role_personal: a user pair is PERSONAL.
    cc_pair.access_type = AccessType.PERSONAL
    cc_pair.role = CCPairRole.USER
    db_session.commit()


@pytest.mark.parametrize(
    "error",
    [
        CredentialExpiredError("The source refused the token (401)."),
        CredentialInvalidError("The token lacks a scope."),
        _wrapped_refusal(),
    ],
    ids=["expired", "invalid", "wrapped"],
)
def test_a_token_refused_during_the_fetch_sets_a_user_pair_invalid(
    db_session: Session, cc_pair: ConnectorCredentialPair, error: Exception
) -> None:
    _make_user_pair(db_session, cc_pair)

    report = _fetch_raising(db_session, cc_pair, error)

    assert _status(db_session, cc_pair.id) == ConnectorCredentialPairStatus.INVALID
    report.assert_called_once()
    assert report.call_args.args[0] is error


def test_a_refresh_that_did_not_complete_leaves_a_user_pair_active(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    _make_user_pair(db_session, cc_pair)

    _fetch_raising(
        db_session, cc_pair, TokenRefreshPendingError("The refresh did not complete.")
    )

    assert _status(db_session, cc_pair.id) == ConnectorCredentialPairStatus.ACTIVE


def test_an_admin_pause_during_the_fetch_stays(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    _make_user_pair(db_session, cc_pair)

    def pause() -> None:
        with get_session_with_current_tenant() as session:
            pair = session.scalars(
                select(ConnectorCredentialPair).where(
                    ConnectorCredentialPair.id == cc_pair.id
                )
            ).one()
            pair.status = ConnectorCredentialPairStatus.PAUSED
            session.commit()

    _fetch_raising(
        db_session,
        cc_pair,
        CredentialExpiredError("The source refused the token (401)."),
        during_fetch=pause,
    )

    assert _status(db_session, cc_pair.id) == ConnectorCredentialPairStatus.PAUSED


def test_a_refused_token_leaves_an_admin_pair_active(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    """Admin pairs keep the rule of before: INVALID only after repeated
    validation errors."""
    _fetch_raising(
        db_session,
        cc_pair,
        CredentialExpiredError("The source refused the token (401)."),
    )

    assert _status(db_session, cc_pair.id) == ConnectorCredentialPairStatus.ACTIVE
