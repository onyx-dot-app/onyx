"""Automatic Cloud tenant decommission: the control plane route and the Celery
task, against a real database, cache and search index. The control plane HTTP
call and task sends are mocked."""

import time
import uuid
from collections.abc import Callable, Generator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from fastapi import Response
from sqlalchemy import Table, text

from ee.onyx.background.celery.tasks.tenant_decommission.tasks import (
    DECOMMISSION_INDEX_CONTINUE_INTERVAL_S,
    DECOMMISSION_MAX_INDEX_ATTEMPTS,
)
from ee.onyx.background.celery.tasks.tenant_decommission.tasks import (
    decommission_tenant as decommission_tenant_task,
)
from ee.onyx.server.tenants.control_plane_api import decommission_tenant
from ee.onyx.server.tenants.decommission import DecommissionRefusalReason
from ee.onyx.server.tenants.models import TenantDecommissionRequest
from ee.onyx.server.tenants.product_gating import update_tenant_gating
from onyx.access.models import DocumentAccess
from onyx.configs.constants import DocumentSource
from onyx.db.engine.sql_engine import get_session_with_shared_schema
from onyx.db.models import PublicBase, TenantShard, UserTenantMapping
from onyx.document_index.interfaces import TenantState
from onyx.document_index.opensearch.client import (
    OpenSearchIndexClient,
    wait_for_opensearch_with_timeout,
)
from onyx.document_index.opensearch.index_reclaim import ReclaimOutcome
from onyx.document_index.opensearch.opensearch_document_index import (
    generate_opensearch_filtered_access_control_list,
)
from onyx.document_index.opensearch.schema import (
    TENANT_ID_FIELD_NAME,
    DocumentChunk,
    DocumentSchema,
)
from onyx.error_handling.exceptions import OnyxError
from onyx.server.settings.models import ApplicationStatus
from shared_configs.configs import TENANT_ID_PREFIX

_TASKS_MODULE = "ee.onyx.background.celery.tasks.tenant_decommission.tasks"
_DECOMMISSION_MODULE = "ee.onyx.server.tenants.decommission"

# The tables the decommission path reads, copied without foreign keys.
_TENANT_TABLES = (
    "chat_message",
    "build_session",
    "connector_credential_pair",
    "search_settings",
)
_VECTOR_DIM = 8


def _schema_exists(tenant_id: str) -> bool:
    with get_session_with_shared_schema() as session:
        return (
            session.execute(
                text("SELECT 1 FROM pg_namespace WHERE nspname = :schema"),
                {"schema": tenant_id},
            ).first()
            is not None
        )


def _mapping_count(tenant_id: str) -> int:
    with get_session_with_shared_schema() as session:
        return session.execute(
            text(
                "SELECT count(*) FROM public.user_tenant_mapping WHERE tenant_id = :t"
            ),
            {"t": tenant_id},
        ).scalar_one()


def _execute(sql: str, params: dict[str, object] | None = None) -> None:
    with get_session_with_shared_schema() as session:
        session.execute(text(sql), params or {})
        session.commit()


def _add_chat_message(tenant_id: str, sent_at: datetime) -> None:
    _execute(
        f'INSERT INTO "{tenant_id}".chat_message '
        "(message, message_type, token_count, time_sent) "
        "VALUES ('hi', 'USER', 1, :sent_at)",
        {"sent_at": sent_at},
    )


def _add_cc_pair(
    tenant_id: str, connector_id: int = 1, credential_id: int = 1, name: str = "test"
) -> None:
    _execute(
        f'INSERT INTO "{tenant_id}".connector_credential_pair '
        "(connector_id, credential_id, total_docs_indexed, name, status, access_type) "
        "VALUES (:connector_id, :credential_id, 0, :name, 'ACTIVE', 'PUBLIC')",
        {"connector_id": connector_id, "credential_id": credential_id, "name": name},
    )


def _add_search_settings(tenant_id: str, index_name: str) -> None:
    _execute(
        f'INSERT INTO "{tenant_id}".search_settings '
        "(model_name, model_dim, normalize, query_prefix, passage_prefix, "
        "index_name) VALUES ('test-model', :dim, true, '', '', :index_name)",
        {"dim": _VECTOR_DIM, "index_name": index_name},
    )


def _make_chunk(document_id: str, tenant_id: str) -> DocumentChunk:
    access = DocumentAccess.build(
        user_emails=[],
        user_groups=[],
        external_user_emails=[],
        external_user_group_ids=[],
        is_public=True,
    )
    return DocumentChunk(
        document_id=document_id,
        chunk_index=0,
        title=None,
        content="content",
        content_vector=[0.1] * _VECTOR_DIM,
        source_type=DocumentSource.FILE.value,
        metadata_list=None,
        last_updated=None,
        public=access.is_public,
        access_control_list=generate_opensearch_filtered_access_control_list(access),
        hidden=False,
        global_boost=0,
        semantic_identifier=document_id,
        image_file_id=None,
        source_links=None,
        blurb="blurb",
        doc_summary="",
        chunk_context="",
        document_sets=None,
        user_projects=None,
        primary_owners=None,
        secondary_owners=None,
        tenant_id=TenantState(tenant_id=tenant_id, multitenant=True),
    )


def _chunk_count(client: OpenSearchIndexClient, tenant_id: str) -> int:
    return client.count_by_query(
        {"query": {"term": {TENANT_ID_FIELD_NAME: {"value": tenant_id}}}}
    )


def _run_all(steps: list[Callable[[], object]]) -> None:
    """Run every step, then raise the first error, so one failed step does not
    skip the others."""
    errors: list[Exception] = []
    for step in steps:
        try:
            step()
        except Exception as e:
            errors.append(e)
    if errors:
        raise errors[0]


def _missing_catalog_tables() -> list[Table]:
    tables = [
        PublicBase.metadata.tables[f"public.{model.__tablename__}"]
        for model in (TenantShard, UserTenantMapping)
    ]
    with get_session_with_shared_schema() as session:
        return [
            table
            for table in tables
            if session.execute(
                text("SELECT to_regclass(:name)"), {"name": f"public.{table.name}"}
            ).scalar()
            is None
        ]


def _create_catalog_tables(tables: list[Table]) -> None:
    with get_session_with_shared_schema() as session:
        PublicBase.metadata.create_all(session.connection(), tables=tables)
        session.commit()


def _drop_catalog_tables(tables: list[Table]) -> None:
    with get_session_with_shared_schema() as session:
        PublicBase.metadata.drop_all(session.connection(), tables=tables)
        session.commit()


@pytest.fixture
def tenant_id() -> Generator[str, None, None]:
    """A gated tenant schema with the DefaultCCPair, one user mapping and no
    activity."""
    tenant_id = f"{TENANT_ID_PREFIX}{uuid.uuid4()}"
    # Single-tenant test databases have no catalog tables; the task writes both.
    # Drop only the ones this fixture creates.
    created_tables = _missing_catalog_tables()
    try:
        _create_catalog_tables(created_tables)
        _execute(f'CREATE SCHEMA "{tenant_id}"')
        for table in _TENANT_TABLES:
            _execute(
                f'CREATE TABLE "{tenant_id}".{table} '
                f"(LIKE public.{table} INCLUDING DEFAULTS)"
            )
        # Provisioning gives every tenant the DefaultCCPair.
        _add_cc_pair(tenant_id, connector_id=0, credential_id=0, name="DefaultCCPair")
        _execute(
            "INSERT INTO public.user_tenant_mapping (email, tenant_id, active) "
            "VALUES (:email, :tenant_id, true)",
            {"email": f"{uuid.uuid4()}@example.com", "tenant_id": tenant_id},
        )
        update_tenant_gating(tenant_id, ApplicationStatus.GATED_ACCESS)
        yield tenant_id
    finally:
        created_names = {table.name for table in created_tables}
        teardown: list[Callable[[], object]] = [
            lambda: update_tenant_gating(tenant_id, ApplicationStatus.ACTIVE),
            lambda: _execute(f'DROP SCHEMA IF EXISTS "{tenant_id}" CASCADE'),
        ]
        if UserTenantMapping.__tablename__ not in created_names:
            teardown.append(
                lambda: _execute(
                    "DELETE FROM public.user_tenant_mapping "
                    "WHERE tenant_id = :tenant_id",
                    {"tenant_id": tenant_id},
                )
            )
        if TenantShard.__tablename__ not in created_names:
            teardown.append(
                lambda: _execute(
                    "DELETE FROM public.tenant_shard WHERE tenant_id = :tenant_id",
                    {"tenant_id": tenant_id},
                )
            )
        teardown.append(lambda: _drop_catalog_tables(created_tables))
        _run_all(teardown)


@pytest.fixture
def control_plane() -> Generator[MagicMock, None, None]:
    response = MagicMock(status_code=200, text="Tenant does not exist")
    with (
        patch(f"{_DECOMMISSION_MODULE}.requests.delete", return_value=response) as m,
        patch(
            f"{_DECOMMISSION_MODULE}.generate_data_plane_token", return_value="token"
        ),
    ):
        yield m


@pytest.fixture
def sent_tasks() -> Generator[MagicMock, None, None]:
    with patch(f"{_DECOMMISSION_MODULE}.client_app.send_task") as m:
        yield m


@pytest.fixture(autouse=True)
def _multi_tenant() -> Generator[None, None, None]:
    with patch(f"{_TASKS_MODULE}.MULTI_TENANT", True):
        yield


@pytest.fixture
def shared_index() -> Generator[OpenSearchIndexClient, None, None]:
    """A multitenant search index that other tenants share."""
    if not wait_for_opensearch_with_timeout():
        pytest.fail("OpenSearch is not available.")
    with (
        patch("onyx.document_index.opensearch.schema.MULTI_TENANT", True),
        OpenSearchIndexClient(
            index_name=f"test_decommission_{uuid.uuid4().hex[:8]}"
        ) as client,
    ):
        client.create_index(
            mappings=DocumentSchema.get_document_schema(
                vector_dimension=_VECTOR_DIM, multitenant=True
            ),
            settings=DocumentSchema.get_index_settings_based_on_environment(),
        )
        try:
            yield client
        finally:
            client.delete_index()


def _call_endpoint(tenant_id: str, dry_run: bool) -> tuple[Response, str, str | None]:
    response = Response()
    result = decommission_tenant(
        TenantDecommissionRequest(tenant_id=tenant_id, dry_run=dry_run),
        response,
        None,
    )
    return response, result.status, result.reason


def test_never_used_tenant_is_deleted(
    tenant_id: str, control_plane: MagicMock, sent_tasks: MagicMock
) -> None:
    response, status, _ = _call_endpoint(tenant_id, dry_run=False)
    assert (response.status_code, status) == (202, "accepted")
    sent_tasks.assert_called_once()
    assert sent_tasks.call_args.kwargs["kwargs"]["tenant_id"] == tenant_id

    decommission_tenant_task.run(tenant_id=tenant_id)

    assert not _schema_exists(tenant_id)
    assert _mapping_count(tenant_id) == 0
    control_plane.assert_called_once()
    assert control_plane.call_args.kwargs["json"] == {"tenant_id": tenant_id}
    assert control_plane.call_args.kwargs["headers"]["Authorization"] == "Bearer token"


def test_second_run_is_safe(tenant_id: str, control_plane: MagicMock) -> None:
    decommission_tenant_task.run(tenant_id=tenant_id)
    decommission_tenant_task.run(tenant_id=tenant_id)

    assert not _schema_exists(tenant_id)
    assert _mapping_count(tenant_id) == 0
    assert control_plane.call_count == 2


def test_recent_chat_message_is_refused(
    tenant_id: str, control_plane: MagicMock, sent_tasks: MagicMock
) -> None:
    _add_chat_message(tenant_id, datetime.now(UTC) - timedelta(days=5))

    with pytest.raises(OnyxError) as exc_info:
        _call_endpoint(tenant_id, dry_run=False)
    assert exc_info.value.status_code == 409
    assert exc_info.value.extra == {"status": "refused", "reason": "recent_activity"}
    sent_tasks.assert_not_called()

    decommission_tenant_task.run(tenant_id=tenant_id)

    assert _schema_exists(tenant_id)
    assert _mapping_count(tenant_id) == 1
    control_plane.assert_not_called()


def test_old_chat_message_is_eligible(tenant_id: str) -> None:
    _add_chat_message(tenant_id, datetime.now(UTC) - timedelta(days=90))

    _, status, reason = _call_endpoint(tenant_id, dry_run=True)

    assert (status, reason) == ("would_decommission", None)


def test_tenant_not_gated_is_refused(
    tenant_id: str, control_plane: MagicMock, sent_tasks: MagicMock
) -> None:
    update_tenant_gating(tenant_id, ApplicationStatus.ACTIVE)

    _, status, reason = _call_endpoint(tenant_id, dry_run=True)
    assert (status, reason) == ("refused", "not_gated")
    with pytest.raises(OnyxError) as exc_info:
        _call_endpoint(tenant_id, dry_run=False)
    assert exc_info.value.extra == {"status": "refused", "reason": "not_gated"}

    decommission_tenant_task.run(tenant_id=tenant_id)

    assert _schema_exists(tenant_id)
    sent_tasks.assert_not_called()
    control_plane.assert_not_called()


def test_unknown_tenant_is_refused() -> None:
    with pytest.raises(OnyxError) as exc_info:
        _call_endpoint(f"{TENANT_ID_PREFIX}{uuid.uuid4()}", dry_run=False)
    assert exc_info.value.extra == {"status": "refused", "reason": "unknown_tenant"}


def test_dry_run_changes_nothing(
    tenant_id: str, control_plane: MagicMock, sent_tasks: MagicMock
) -> None:
    response, status, reason = _call_endpoint(tenant_id, dry_run=True)

    assert (response.status_code, status, reason) == (200, "would_decommission", None)
    assert _schema_exists(tenant_id)
    assert _mapping_count(tenant_id) == 1
    sent_tasks.assert_not_called()
    control_plane.assert_not_called()


def test_tenant_with_connectors_is_deleted_with_its_chunks(
    tenant_id: str,
    control_plane: MagicMock,
    sent_tasks: MagicMock,
    shared_index: OpenSearchIndexClient,
) -> None:
    other_tenant_id = f"{TENANT_ID_PREFIX}{uuid.uuid4()}"
    _add_cc_pair(tenant_id)
    _add_search_settings(tenant_id, shared_index._index_name)
    for owner, count in ((tenant_id, 3), (other_tenant_id, 2)):
        shared_index.bulk_index_documents(
            documents=[_make_chunk(f"{owner}-doc-{i}", owner) for i in range(count)],
            tenant_state=TenantState(tenant_id=owner, multitenant=True),
        )
    shared_index.refresh_index()

    response, status, _ = _call_endpoint(tenant_id, dry_run=False)
    assert (response.status_code, status) == (202, "accepted")

    decommission_tenant_task.run(tenant_id=tenant_id)

    assert _chunk_count(shared_index, tenant_id) == 0
    assert _chunk_count(shared_index, other_tenant_id) == 2
    assert not _schema_exists(tenant_id)
    assert _mapping_count(tenant_id) == 0
    control_plane.assert_called_once()
    # Only the send from the endpoint: no run again.
    sent_tasks.assert_called_once()


def test_chunks_remaining_keeps_schema_and_runs_again(
    tenant_id: str, control_plane: MagicMock, sent_tasks: MagicMock
) -> None:
    _add_cc_pair(tenant_id)
    _add_search_settings(tenant_id, "test_index_not_used")
    started = time.time()
    with (
        patch(
            f"{_DECOMMISSION_MODULE}.reclaim_index_data",
            return_value=ReclaimOutcome.INCOMPLETE,
        ) as reclaim,
        patch(f"{_TASKS_MODULE}.DECOMMISSION_INDEX_TIME_BUDGET_S", 0),
    ):
        decommission_tenant_task.run(tenant_id=tenant_id, first_attempt_at=started)

    reclaim.assert_called_once()
    index_name, tenant_state = reclaim.call_args.args
    assert index_name == "test_index_not_used"
    assert tenant_state == TenantState(tenant_id=tenant_id, multitenant=True)
    assert _schema_exists(tenant_id)
    assert _mapping_count(tenant_id) == 1
    control_plane.assert_not_called()
    sent_tasks.assert_called_once()
    retry = sent_tasks.call_args.kwargs
    assert retry["countdown"] == DECOMMISSION_INDEX_CONTINUE_INTERVAL_S
    assert retry["expires"] > retry["countdown"]
    assert retry["kwargs"] == {
        "tenant_id": tenant_id,
        "first_attempt_at": started,
        "index_attempts": 1,
    }


def test_chunks_remaining_after_max_attempts_stops(
    tenant_id: str, control_plane: MagicMock, sent_tasks: MagicMock
) -> None:
    _add_search_settings(tenant_id, "test_index_not_used")
    with (
        patch(
            f"{_DECOMMISSION_MODULE}.reclaim_index_data",
            return_value=ReclaimOutcome.INCOMPLETE,
        ),
        patch(f"{_TASKS_MODULE}.DECOMMISSION_INDEX_TIME_BUDGET_S", 0),
    ):
        decommission_tenant_task.run(
            tenant_id=tenant_id,
            index_attempts=DECOMMISSION_MAX_INDEX_ATTEMPTS - 1,
        )

    assert _schema_exists(tenant_id)
    sent_tasks.assert_not_called()
    control_plane.assert_not_called()


def test_dry_run_with_connectors_deletes_nothing(
    tenant_id: str, control_plane: MagicMock, sent_tasks: MagicMock
) -> None:
    _add_cc_pair(tenant_id)
    _add_search_settings(tenant_id, "test_index_not_used")
    with patch(f"{_DECOMMISSION_MODULE}.reclaim_index_data") as reclaim:
        response, status, reason = _call_endpoint(tenant_id, dry_run=True)

    assert (response.status_code, status, reason) == (200, "would_decommission", None)
    reclaim.assert_not_called()
    assert _schema_exists(tenant_id)
    assert _mapping_count(tenant_id) == 1
    sent_tasks.assert_not_called()
    control_plane.assert_not_called()


def test_failure_after_schema_drop_resumes(
    tenant_id: str, control_plane: MagicMock, sent_tasks: MagicMock
) -> None:
    started = time.time()
    with patch(
        f"{_TASKS_MODULE}.delete_tenant_catalog_records",
        side_effect=RuntimeError("catalog down"),
    ):
        decommission_tenant_task.run(tenant_id=tenant_id, first_attempt_at=started)

    assert not _schema_exists(tenant_id)
    assert _mapping_count(tenant_id) == 1
    control_plane.assert_not_called()
    sent_tasks.assert_called_once()
    retry = sent_tasks.call_args.kwargs
    assert retry["countdown"] > 0
    assert retry["kwargs"] == {
        "tenant_id": tenant_id,
        "first_attempt_at": started,
        "index_attempts": 0,
    }

    decommission_tenant_task.run(**retry["kwargs"])

    assert _mapping_count(tenant_id) == 0
    control_plane.assert_called_once()


def test_tenant_ungated_during_run_keeps_schema(
    tenant_id: str, control_plane: MagicMock
) -> None:
    with patch(f"{_TASKS_MODULE}.is_tenant_gated_on_primary", return_value=False):
        decommission_tenant_task.run(tenant_id=tenant_id)

    assert _schema_exists(tenant_id)
    assert _mapping_count(tenant_id) == 1
    control_plane.assert_not_called()


def test_resume_drops_a_schema_the_placement_missed(
    tenant_id: str, control_plane: MagicMock
) -> None:
    with patch(
        f"{_TASKS_MODULE}.check_decommission_eligibility",
        return_value=DecommissionRefusalReason.UNKNOWN_TENANT,
    ):
        decommission_tenant_task.run(tenant_id=tenant_id)

    assert not _schema_exists(tenant_id)
    assert _mapping_count(tenant_id) == 0
    control_plane.assert_called_once()
