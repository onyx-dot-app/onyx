"""Personal index pre-download gate (F5). A user pair's listing drops a stub
whose document another pair indexed at the same version, and adds the user
pair's row for it, so docconversion never downloads it. STANDARD pairs keep
the gate that matches only their own rows."""

from collections.abc import Generator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docprocessing.tasks import _kickoff_indexing_tasks
from onyx.background.indexing.run_docfetching import (
    drop_unchanged_stubs,
    pair_uses_match_any_gate,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import InputType, SlimDocumentStub
from onyx.db.connector import mark_ccpair_with_indexing_trigger
from onyx.db.enums import (
    AccessType,
    CCPairRole,
    ConnectorCredentialPairStatus,
    IndexingMode,
    IndexingStatus,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationKind,
    PairingMode,
)
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    DocumentByConnectorCredentialPair,
    IndexAttempt,
    IndexAttemptError,
    Integration,
    User,
)
from onyx.db.models import Document as DbDocument
from onyx.db.search_settings import get_current_search_settings
from onyx.kg.models import KGStage
from onyx.redis.redis_pool import get_redis_client
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

_UPDATED_AT = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
_SIZE = 1234


@dataclass
class Pairs:
    # Another user's pair on the same template.
    other: ConnectorCredentialPair
    user_pair: ConnectorCredentialPair
    # A pair of another connector.
    other_connector: ConnectorCredentialPair
    doc_prefix: str


def _make_template(db_session: Session, integration: Integration) -> Connector:
    template = Connector(
        name=f"pi-ix-template-{uuid4().hex[:8]}",
        source=DocumentSource.MOCK_CONNECTOR,
        input_type=InputType.LOAD_STATE,
        connector_specific_config={},
        refresh_freq=3600,
        pairing_mode=PairingMode.PER_USER,
        integration_id=integration.id,
    )
    db_session.add(template)
    db_session.flush()
    return template


def _make_user_pair(
    db_session: Session, user: User, template: Connector
) -> ConnectorCredentialPair:
    suffix = uuid4().hex[:8]
    credential = Credential(
        source=DocumentSource.MOCK_CONNECTOR,
        credential_json=None,
        user_id=user.id,
        admin_public=False,
    )
    db_session.add(credential)
    db_session.flush()
    pair = ConnectorCredentialPair(
        connector_id=template.id,
        credential_id=credential.id,
        name=f"pi-ix-user-pair-{suffix}",
        status=ConnectorCredentialPairStatus.ACTIVE,
        access_type=AccessType.PERSONAL,
        role=CCPairRole.USER,
        creator_id=user.id,
        auto_sync_options=None,
    )
    db_session.add(pair)
    db_session.commit()
    db_session.refresh(pair)
    return pair


@pytest.fixture
def pairs(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[Pairs, None, None]:
    user = create_test_user(db_session, "pi_ix")
    integration = Integration(
        kind=IntegrationKind.MCP,
        name=f"pi-ix-{uuid4().hex[:8]}",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
    )
    db_session.add(integration)
    db_session.commit()
    other_user = create_test_user(db_session, "pi_ix_other")
    other_connector = make_cc_pair(db_session)
    template = _make_template(db_session, integration)
    other = _make_user_pair(db_session, other_user, template)
    user_pair = _make_user_pair(db_session, user, template)
    created = Pairs(
        other=other,
        user_pair=user_pair,
        other_connector=other_connector,
        doc_prefix=f"pi-ix-{uuid4().hex[:8]}-",
    )
    yield created

    db_session.rollback()
    db_session.execute(
        delete(IndexAttemptError).where(
            IndexAttemptError.connector_credential_pair_id == user_pair.id
        )
    )
    db_session.execute(
        delete(IndexAttempt).where(
            IndexAttempt.connector_credential_pair_id == user_pair.id
        )
    )
    db_session.commit()
    # The two user pairs share the template, which cleanup_cc_pair deletes
    # with the first one.
    db_session.execute(
        delete(DocumentByConnectorCredentialPair).where(
            DocumentByConnectorCredentialPair.connector_id == template.id,
            DocumentByConnectorCredentialPair.credential_id == other.credential_id,
        )
    )
    db_session.execute(
        delete(ConnectorCredentialPair).where(ConnectorCredentialPair.id == other.id)
    )
    db_session.execute(delete(Credential).where(Credential.id == other.credential_id))
    db_session.commit()
    cleanup_cc_pair(db_session, user_pair)
    cleanup_cc_pair(db_session, other_connector)
    db_session.execute(
        delete(DbDocument).where(DbDocument.id.startswith(created.doc_prefix))
    )
    db_session.execute(delete(Integration).where(Integration.id == integration.id))
    delete_test_user(db_session, user)
    delete_test_user(db_session, other_user)
    db_session.commit()


def _seed_document(
    db_session: Session,
    pair: ConnectorCredentialPair,
    doc_id: str,
    *,
    chunk_count: int | None = 3,
    has_been_indexed: bool = True,
) -> datetime:
    """A document that `pair` indexed at (_UPDATED_AT, _SIZE). Returns its
    last_modified."""
    last_modified = datetime.now(timezone.utc) - timedelta(days=1)
    db_session.add(
        DbDocument(
            id=doc_id,
            semantic_id=doc_id,
            kg_stage=KGStage.NOT_STARTED,
            doc_updated_at=_UPDATED_AT,
            source_size_bytes=_SIZE,
            content_hash="hash-v1",
            chunk_count=chunk_count,
            last_modified=last_modified,
            last_synced=last_modified,
        )
    )
    db_session.flush()
    db_session.add(
        DocumentByConnectorCredentialPair(
            id=doc_id,
            connector_id=pair.connector_id,
            credential_id=pair.credential_id,
            has_been_indexed=has_been_indexed,
        )
    )
    db_session.commit()
    return last_modified


def _stub(
    doc_id: str, updated_at: datetime = _UPDATED_AT, size: int | None = _SIZE
) -> SlimDocumentStub:
    return SlimDocumentStub(id=doc_id, doc_updated_at=updated_at, size_bytes=size)


def _attempt(db_session: Session, pair: ConnectorCredentialPair) -> IndexAttempt:
    attempt = IndexAttempt(
        connector_credential_pair_id=pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        status=IndexingStatus.IN_PROGRESS,
        from_beginning=False,
    )
    db_session.add(attempt)
    db_session.commit()
    return attempt


def _gate(
    pair: ConnectorCredentialPair,
    stubs: list[SlimDocumentStub],
    index_attempt_id: int = 0,
) -> list[SlimDocumentStub]:
    """The gate as docfetching runs it for this pair."""
    return drop_unchanged_stubs(
        stubs,
        pair.connector_id,
        pair.credential_id,
        cc_pair_id=pair.id,
        index_attempt_id=index_attempt_id,
        match_any_pair=pair_uses_match_any_gate(pair),
    )


def _row(
    db_session: Session, pair: ConnectorCredentialPair, doc_id: str
) -> DocumentByConnectorCredentialPair | None:
    db_session.expire_all()
    return db_session.scalar(
        select(DocumentByConnectorCredentialPair).where(
            DocumentByConnectorCredentialPair.id == doc_id,
            DocumentByConnectorCredentialPair.connector_id == pair.connector_id,
            DocumentByConnectorCredentialPair.credential_id == pair.credential_id,
        )
    )


def _last_modified(db_session: Session, doc_id: str) -> datetime:
    db_session.expire_all()
    value = db_session.scalar(
        select(DbDocument.last_modified).where(DbDocument.id == doc_id)
    )
    assert value is not None
    return value


def test_user_pair_adds_its_row_for_a_document_another_pair_indexed(
    db_session: Session, pairs: Pairs
) -> None:
    doc_id = f"{pairs.doc_prefix}same"
    before = _seed_document(db_session, pairs.other, doc_id)

    kept = _gate(pairs.user_pair, [_stub(doc_id)])

    assert kept == []
    row = _row(db_session, pairs.user_pair, doc_id)
    assert row is not None and row.has_been_indexed is True
    # The metadata sync gives the user access on the chunks.
    assert _last_modified(db_session, doc_id) > before

    # The next listing matches the pair's own row and writes nothing.
    bumped = _last_modified(db_session, doc_id)
    assert _gate(pairs.user_pair, [_stub(doc_id)]) == []
    assert _last_modified(db_session, doc_id) == bumped


def test_user_pair_downloads_a_document_that_only_another_connector_indexed(
    db_session: Session, pairs: Pairs
) -> None:
    """Another connector's conversion did not apply this template's filters
    (e.g. Drive's exclude_domain_link_only), so its row is not reused."""
    doc_id = f"{pairs.doc_prefix}other-connector"
    _seed_document(db_session, pairs.other_connector, doc_id)

    stub = _stub(doc_id)
    assert _gate(pairs.user_pair, [stub]) == [stub]
    assert _row(db_session, pairs.user_pair, doc_id) is None


def test_user_pair_finishes_its_own_row_of_an_unfinished_attempt(
    db_session: Session, pairs: Pairs
) -> None:
    doc_id = f"{pairs.doc_prefix}unfinished"
    _seed_document(db_session, pairs.other, doc_id)
    db_session.add(
        DocumentByConnectorCredentialPair(
            id=doc_id,
            connector_id=pairs.user_pair.connector_id,
            credential_id=pairs.user_pair.credential_id,
            has_been_indexed=False,
        )
    )
    db_session.commit()

    assert _gate(pairs.user_pair, [_stub(doc_id)]) == []
    row = _row(db_session, pairs.user_pair, doc_id)
    assert row is not None and row.has_been_indexed is True


def test_user_pair_closes_its_open_error_for_a_matched_document(
    db_session: Session, pairs: Pairs
) -> None:
    doc_id = f"{pairs.doc_prefix}failed-before"
    _seed_document(db_session, pairs.other, doc_id)
    failed = _attempt(db_session, pairs.user_pair)
    error = IndexAttemptError(
        index_attempt_id=failed.id,
        connector_credential_pair_id=pairs.user_pair.id,
        document_id=doc_id,
        failure_message="download failed",
    )
    db_session.add(error)
    db_session.commit()
    current = _attempt(db_session, pairs.user_pair)

    assert _gate(pairs.user_pair, [_stub(doc_id)], current.id) == []
    db_session.refresh(error)
    assert error.is_resolved is True
    assert error.resolved_by_index_attempt_id == current.id


@pytest.mark.parametrize(
    "stub_updated_at,stub_size",
    [
        (_UPDATED_AT + timedelta(minutes=1), _SIZE),
        (_UPDATED_AT, _SIZE + 1),
        (_UPDATED_AT, None),
    ],
    ids=["modified_time", "size", "no_size"],
)
def test_user_pair_downloads_another_version(
    db_session: Session,
    pairs: Pairs,
    stub_updated_at: datetime,
    stub_size: int | None,
) -> None:
    doc_id = f"{pairs.doc_prefix}changed"
    _seed_document(db_session, pairs.other, doc_id)
    stub = _stub(doc_id, stub_updated_at, stub_size)

    assert _gate(pairs.user_pair, [stub]) == [stub]
    assert _row(db_session, pairs.user_pair, doc_id) is None


def test_a_newer_stub_listed_before_a_matching_one_of_the_same_id_is_kept(
    db_session: Session, pairs: Pairs
) -> None:
    doc_id = f"{pairs.doc_prefix}twice"
    _seed_document(db_session, pairs.other, doc_id)
    newer = _stub(doc_id, _UPDATED_AT + timedelta(hours=1))

    assert _gate(pairs.user_pair, [newer, _stub(doc_id)]) == [newer]


@pytest.mark.parametrize(
    "chunk_count,has_been_indexed",
    [(None, True), (3, False)],
    ids=["no_chunk_count", "not_indexed"],
)
def test_user_pair_downloads_a_document_not_in_the_index(
    db_session: Session,
    pairs: Pairs,
    chunk_count: int | None,
    has_been_indexed: bool,
) -> None:
    doc_id = f"{pairs.doc_prefix}absent"
    _seed_document(
        db_session,
        pairs.other,
        doc_id,
        chunk_count=chunk_count,
        has_been_indexed=has_been_indexed,
    )
    stub = _stub(doc_id)

    assert _gate(pairs.user_pair, [stub]) == [stub]
    assert _row(db_session, pairs.user_pair, doc_id) is None


def test_standard_pair_matches_only_its_own_rows(
    db_session: Session,
    pairs: Pairs,
    tenant_context: None,  # noqa: ARG001
) -> None:
    standard = make_cc_pair(db_session)
    try:
        assert not pair_uses_match_any_gate(standard)
        shared_id = f"{pairs.doc_prefix}shared"
        own_id = f"{pairs.doc_prefix}own"
        _seed_document(db_session, pairs.other, shared_id)
        _seed_document(db_session, standard, own_id)
        shared_stub = _stub(shared_id)

        assert _gate(standard, [shared_stub, _stub(own_id)]) == [shared_stub]
        assert _row(db_session, standard, shared_id) is None
    finally:
        cleanup_cc_pair(db_session, standard)


def test_first_attempt_of_a_user_pair_keeps_the_gate(
    db_session: Session, pairs: Pairs
) -> None:
    """Docfetching turns the gate off only for a run from the beginning
    (`skip_unchanged_stubs`). The first attempt of a newly connected user pair,
    which the connect flow requests with an UPDATE trigger, is not one."""
    user_pair = pairs.user_pair
    assert user_pair.last_successful_index_time is None
    mark_ccpair_with_indexing_trigger(user_pair.id, IndexingMode.UPDATE, db_session)

    _kickoff_indexing_tasks(
        celery_app=MagicMock(),
        db_session=db_session,
        search_settings=get_current_search_settings(db_session),
        cc_pair_ids=[user_pair.id],
        secondary_index_building=False,
        redis_client=get_redis_client(),
        lock_beat=MagicMock(),
        tenant_id=get_current_tenant_id(),
    )

    db_session.expire_all()
    attempts = db_session.scalars(
        select(IndexAttempt).where(
            IndexAttempt.connector_credential_pair_id == user_pair.id
        )
    ).all()
    assert len(attempts) == 1
    assert attempts[0].from_beginning is False
