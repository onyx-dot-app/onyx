"""A source that is away for five refreshes: the runs are FAILED, the pair
stays ACTIVE and reaches the repeated-error state, which raises the alert. Five
CANCELED validation errors would set the pair INVALID, which no refresh ends.

The start of a run fails outside the extraction's error handler and the fetch
fails inside it, so both are run here, through the docfetching task."""

import socket
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
import requests
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docfetching.tasks import _docfetching_task
from onyx.background.celery.tasks.docprocessing.utils import (
    NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE,
    is_in_repeated_error_state,
    should_index,
)
from onyx.background.indexing import run_docfetching
from onyx.background.indexing.job_client import SimpleJobException
from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.interfaces import CheckpointedConnector
from onyx.connectors.models import ConnectorCheckpoint, InputType
from onyx.db.enums import ConnectorCredentialPairStatus, IndexingStatus
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair_and_attempts,
    make_cc_pair,
)

_REFRESH_FREQ = 3600
_LOST_HOST = "docs.example.com"


@pytest.fixture
def web_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session, source=DocumentSource.WEB)
    pair.connector.input_type = InputType.LOAD_STATE
    pair.connector.refresh_freq = _REFRESH_FREQ
    pair.connector.connector_specific_config = {
        "base_url": f"https://{_LOST_HOST}/",
        "web_connector_type": "single",
    }
    db_session.commit()
    try:
        yield pair
    finally:
        cleanup_cc_pair_and_attempts(db_session, pair)


@pytest.fixture(autouse=True)
def validation_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_docfetching, "INTEGRATION_TESTS_MODE", False)


def _wrapped(error: Exception) -> ConnectorValidationError:
    """As connectors wrap it: with no ``from``."""
    try:
        try:
            raise error
        except Exception as e:
            raise ConnectorValidationError(f"Unexpected error: {e}")
    except ConnectorValidationError as wrapper:
        return wrapper


def _run(db_session: Session, pair: ConnectorCredentialPair) -> IndexAttempt:
    """One run through the docfetching task, one refresh interval ago."""
    attempt = IndexAttempt(
        connector_credential_pair_id=pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        from_beginning=False,
        status=IndexingStatus.NOT_STARTED,
        celery_task_id=f"test_celery_task_{uuid4().hex[:8]}",
    )
    db_session.add(attempt)
    db_session.commit()
    # The task ends its process after a good run, so a run must raise here.
    with pytest.raises(SimpleJobException):
        _docfetching_task(
            app=MagicMock(),
            index_attempt_id=attempt.id,
            cc_pair_id=pair.id,
            search_settings_id=attempt.search_settings_id,
            is_ee=False,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        )
    db_session.expire_all()
    return attempt


def _is_due(db_session: Session, pair: ConnectorCredentialPair) -> bool:
    return should_index(
        pair, get_current_search_settings(db_session), False, db_session
    )


def _is_flagged(db_session: Session, pair: ConnectorCredentialPair) -> bool:
    return is_in_repeated_error_state(
        pair, get_current_search_settings(db_session).id, db_session
    )


def _assert_stays_active_and_is_flagged(
    db_session: Session, pair: ConnectorCredentialPair
) -> None:
    for _ in range(NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE):
        assert _is_due(db_session, pair)
        assert not _is_flagged(db_session, pair)

        attempt = _run(db_session, pair)

        assert attempt.status == IndexingStatus.FAILED
        assert pair.status == ConnectorCredentialPairStatus.ACTIVE
        assert not _is_due(db_session, pair)
        attempt.time_updated = datetime.now(timezone.utc) - timedelta(
            seconds=_REFRESH_FREQ + 1
        )
        db_session.commit()

    assert _is_flagged(db_session, pair)
    assert _is_due(db_session, pair)


def test_a_name_that_does_not_resolve_at_the_start(
    db_session: Session, web_pair: ConnectorCredentialPair
) -> None:
    resolve = socket.getaddrinfo

    def without_source(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host == _LOST_HOST:
            raise socket.gaierror(-3, "Temporary failure in name resolution")
        return resolve(host, *args, **kwargs)

    with patch("socket.getaddrinfo", side_effect=without_source) as lookups:
        _assert_stays_active_and_is_flagged(db_session, web_pair)

    assert any(call.args[0] == _LOST_HOST for call in lookups.call_args_list)


def _connector_failing_in_the_fetch(error: Exception) -> MagicMock:
    connector = MagicMock(spec=CheckpointedConnector)
    connector.build_dummy_checkpoint.return_value = ConnectorCheckpoint(has_more=True)
    connector.validate_checkpoint_json.return_value = ConnectorCheckpoint(has_more=True)
    connector.load_from_checkpoint.side_effect = error
    return connector


@pytest.mark.parametrize(
    "error",
    [requests.ConnectionError("refused"), socket.gaierror(-3, "no name")],
    ids=["refused", "no-name"],
)
def test_a_wrapped_network_error_during_the_fetch(
    db_session: Session, web_pair: ConnectorCredentialPair, error: Exception
) -> None:
    web_pair.connector.input_type = InputType.POLL
    db_session.commit()
    connector = _connector_failing_in_the_fetch(_wrapped(error))

    with patch.object(run_docfetching, "instantiate_connector", return_value=connector):
        _assert_stays_active_and_is_flagged(db_session, web_pair)

    assert connector.load_from_checkpoint.called


def test_a_rejection_during_the_fetch_still_ends_as_invalid(
    db_session: Session, web_pair: ConnectorCredentialPair
) -> None:
    web_pair.connector.input_type = InputType.POLL
    db_session.commit()
    connector = _connector_failing_in_the_fetch(
        ConnectorValidationError("The project does not exist")
    )

    with patch.object(run_docfetching, "instantiate_connector", return_value=connector):
        for _ in range(NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE):
            assert web_pair.status == ConnectorCredentialPairStatus.ACTIVE
            attempt = _run(db_session, web_pair)
            assert attempt.status == IndexingStatus.CANCELED

    assert web_pair.status == ConnectorCredentialPairStatus.INVALID
