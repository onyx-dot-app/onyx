"""The personal index re-check runs only when the tenant needs it: a tenant
with no user or content pair and no connector with search_time_check searches
as before the personal index. The conftest clears the cached gate before
and after each test."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.db.personal_index_templates import insert_user_pair__no_commit
from ee.onyx.personal_index.recheck import run as recheck_run
from ee.onyx.personal_index.recheck.run import run_personal_index_recheck
from onyx.access.personal_index_gate import personal_index_recheck_needed
from onyx.configs.constants import DocumentSource
from onyx.context.search.models import InferenceChunk
from onyx.db.models import Credential, Document, User
from onyx.db.personal_index import any_pair_or_connector_needs_recheck
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    create_oauth_integration,
    create_template,
    delete_integration_rows,
)

_OLD = datetime.now(timezone.utc) - timedelta(days=1)


@pytest.fixture
def stale_document(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[str, None, None]:
    """A document that no pair holds: its chunks can stay in the index after
    a cleanup. The re-check drops it when it runs."""
    doc_id = f"pi-gate-{uuid4().hex[:8]}"
    db_session.add(
        Document(
            id=doc_id,
            semantic_id=doc_id,
            chunk_count=1,
            last_modified=_OLD,
            last_synced=_OLD,
        )
    )
    db_session.commit()
    try:
        yield doc_id
    finally:
        db_session.rollback()
        db_session.execute(delete(Document).where(Document.id == doc_id))
        db_session.commit()


def _chunk(doc_id: str) -> InferenceChunk:
    return InferenceChunk(
        document_id=doc_id,
        chunk_id=0,
        content=f"{doc_id} content",
        source_type=DocumentSource.MOCK_CONNECTOR,
        semantic_identifier=doc_id,
        title=doc_id,
        boost=1,
        score=1.0,
        hidden=False,
        metadata={},
        match_highlights=[],
        doc_summary="",
        chunk_context="",
        updated_at=None,
        image_file_id=None,
        source_links={},
        section_continuation=False,
        blurb=doc_id,
    )


def _search(user: User, doc_id: str) -> tuple[list[str], MagicMock]:
    with patch.object(
        recheck_run,
        "select_check_targets",
        wraps=recheck_run.select_check_targets,
    ) as selection:
        kept = run_personal_index_recheck([_chunk(doc_id)], user, [])
    return [chunk.document_id for chunk in kept], selection


def test_a_tenant_without_personal_index_searches_as_before(
    db_session: Session,
    make_test_user: MakeTestUser,
    stale_document: str,
) -> None:
    assert not any_pair_or_connector_needs_recheck(db_session), (
        "The test database holds a user or content pair, or a connector with "
        "search_time_check, that another test left behind."
    )
    user = make_test_user("pi_gate_off")

    kept, selection = _search(user, stale_document)

    assert kept == [stale_document]
    selection.assert_not_called()


def test_a_new_user_pair_turns_the_recheck_on_at_once(
    db_session: Session,
    make_test_user: MakeTestUser,
    stale_document: str,
) -> None:
    user = make_test_user("pi_gate_on")
    integration_id = create_oauth_integration(db_session).id
    try:
        template = create_template(db_session, integration_id, name="Gate")
        db_session.commit()
        # The tenant has a template but no pair yet: False is cached.
        assert not personal_index_recheck_needed()

        credential = Credential(
            source=template.source,
            credential_json=None,
            user_id=user.id,
            admin_public=False,
        )
        db_session.add(credential)
        db_session.flush()
        insert_user_pair__no_commit(
            db_session,
            connector_id=template.id,
            credential_id=credential.id,
            user_id=user.id,
            name="Gate (user)",
        )
        db_session.commit()

        kept, selection = _search(user, stale_document)

        assert kept == []
        selection.assert_called_once()
    finally:
        db_session.rollback()
        delete_integration_rows(db_session, integration_id)
