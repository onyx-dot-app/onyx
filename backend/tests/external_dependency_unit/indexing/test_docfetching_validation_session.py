"""Connector validation calls the source, and can wait minutes for the
source's API budget. In multi-tenant mode a session holds one connection until
it closes, so the setup session's connection waits idle through validation, and
a database or proxy can drop it. The writes after validation (cancel the
attempt, pause the pair) must not depend on that connection."""

import threading
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from onyx.background.indexing.run_docfetching import connector_document_extraction
from onyx.connectors.interfaces import CheckpointedConnector
from onyx.connectors.models import ConnectorStopSignal
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ConnectorCredentialPairStatus, IndexingStatus
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

_RUN_DOCFETCHING = "onyx.background.indexing.run_docfetching"


@pytest.fixture
def cc_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session)
    try:
        yield pair
    finally:
        db_session.rollback()
        db_session.query(IndexAttempt).filter(
            IndexAttempt.connector_credential_pair_id == pair.id
        ).delete(synchronize_session="fetch")
        db_session.commit()
        cleanup_cc_pair(db_session, pair)


def _terminate_idle(pids: set[int]) -> int:
    """Drops the connections in `pids` that wait idle, as a database or proxy
    idle timeout does. Returns how many it dropped."""
    with get_session_with_current_tenant() as session:
        terminated = session.scalar(
            text(
                "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                "WHERE pid = ANY(:pids) AND state IN ('idle', 'idle in transaction')"
            ),
            {"pids": list(pids)},
        )
    return terminated or 0


def _run_with_validation_failure(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    error: Exception,
) -> tuple[int, list[int]]:
    """Runs docfetching with sessions bound to one connection each, as in
    multi-tenant mode. Validation drops the idle docfetching connections, then
    raises `error`. Returns the attempt id and the drop counts."""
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
    attempt_id = attempt.id

    test_thread = threading.current_thread()
    docfetching_pids: set[int] = set()

    def record_pid(
        dbapi_connection: Any, _connection_record: Any, _connection_proxy: Any
    ) -> None:
        if threading.current_thread() is not test_thread:
            return
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("SELECT pg_backend_pid()")
            docfetching_pids.add(cursor.fetchone()[0])
        finally:
            cursor.close()

    dropped: list[int] = []

    def validate_then_fail() -> None:
        dropped.append(_terminate_idle(docfetching_pids))
        raise error

    connector = MagicMock(spec=CheckpointedConnector)
    connector.validate_connector_settings.side_effect = validate_then_fail

    def run() -> None:
        connector_document_extraction(
            app=MagicMock(),
            index_attempt_id=attempt_id,
            cc_pair_id=cc_pair.id,
            search_settings_id=search_settings_id,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            callback=None,
        )

    engine = db_session.get_bind()
    event.listen(engine, "checkout", record_pid)
    try:
        with (
            patch(
                "onyx.db.engine.sql_engine.requires_schema_translation",
                return_value=True,
            ),
            patch(f"{_RUN_DOCFETCHING}.INTEGRATION_TESTS_MODE", False),
            patch(f"{_RUN_DOCFETCHING}.MemoryTracer"),
            patch(f"{_RUN_DOCFETCHING}.instantiate_connector", return_value=connector),
        ):
            if isinstance(error, ConnectorStopSignal):
                run()
            else:
                with pytest.raises(type(error)):
                    run()
    finally:
        event.remove(engine, "checkout", record_pid)
    return attempt_id, dropped


def test_cancel_after_validation_survives_dropped_connection(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    attempt_id, dropped = _run_with_validation_failure(
        db_session, cc_pair, ConnectorStopSignal("stopped during validation")
    )

    # The setup session's connection was held, so the test dropped it.
    assert dropped[0] >= 1
    db_session.expire_all()
    attempt = db_session.get(IndexAttempt, attempt_id)
    assert attempt is not None
    assert attempt.status == IndexingStatus.CANCELED


def test_pause_after_validation_survives_dropped_connection(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    _, dropped = _run_with_validation_failure(
        db_session, cc_pair, ValueError("invalid connector settings")
    )

    assert dropped[0] >= 1
    db_session.expire_all()
    db_session.refresh(cc_pair)
    assert cc_pair.status == ConnectorCredentialPairStatus.PAUSED
