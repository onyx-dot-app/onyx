from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import datetime, timezone
from threading import Event, current_thread
from uuid import uuid4

import pytest
from sqlalchemy import delete, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ee.onyx.background.celery.tasks.doc_permission_syncing.tasks import (
    element_update_permissions,
)
from onyx.access.models import DocExternalAccess, ExternalAccess
from onyx.access.utils import build_ext_group_name_for_onyx
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document as ConnectorDocument
from onyx.connectors.models import IndexAttemptMetadata, InputType, TextSection
from onyx.db.document import (
    get_document_ids_claimed_by_other_sources,
    get_document_source_types,
    upsert_document_by_connector_credential_pair,
)
from onyx.db.enums import AccessType, ConnectorCredentialPairStatus
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    Document,
    DocumentByConnectorCredentialPair,
)
from onyx.db.permission_sync_attempt import (
    create_doc_permission_sync_attempt,
    delete_doc_permission_sync_attempts__no_commit,
    get_open_doc_permission_sync_attempt,
    mark_doc_permission_sync_attempt_in_progress,
)
from onyx.indexing.indexing_pipeline import (
    _upsert_documents_in_db,
    index_doc_batch_prepare,
)
from onyx.kg.models import KGStage
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE

TEST_METADATA_KEY = "permission-owner"


def _add_cc_pair(
    db_session: Session,
    source: DocumentSource,
    status: ConnectorCredentialPairStatus,
    unique: str,
    access_type: AccessType = AccessType.PUBLIC,
) -> ConnectorCredentialPair:
    connector = Connector(
        name=f"multi-source-{source.value}-{unique}",
        source=source,
        input_type=InputType.POLL,
        connector_specific_config={},
        refresh_freq=None,
        prune_freq=None,
        indexing_start=None,
    )
    credential = Credential(
        source=source,
        credential_json={"token": unique},
        admin_public=True,
    )
    db_session.add_all([connector, credential])
    db_session.flush()
    cc_pair = ConnectorCredentialPair(
        connector_id=connector.id,
        credential_id=credential.id,
        name=f"multi-source-{source.value}",
        status=status,
        access_type=access_type,
        auto_sync_options=None,
    )
    db_session.add(cc_pair)
    db_session.flush()
    return cc_pair


def _running_attempt_id(db_session: Session, cc_pair_id: int) -> int:
    """Permission writes happen only under the cc_pair's running sync attempt."""
    attempt = get_open_doc_permission_sync_attempt(cc_pair_id, db_session)
    if attempt is not None:
        return attempt.id
    attempt_id = create_doc_permission_sync_attempt(cc_pair_id, db_session)
    mark_doc_permission_sync_attempt_in_progress(attempt_id, db_session)
    return attempt_id


def _run_permission_update(
    attempt_id: int,
    connector_id: int,
    credential_id: int,
    source: DocumentSource,
    document_id: str,
    group_id: str,
) -> None:
    assert element_update_permissions(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        attempt_id=attempt_id,
        permissions=DocExternalAccess(
            external_access=ExternalAccess(
                external_user_emails=set(),
                external_user_group_ids={group_id},
                is_public=False,
            ),
            doc_id=document_id,
        ),
        source_type_str=source.value,
        connector_id=connector_id,
        credential_id=credential_id,
    )


def _write_permissions(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    source: DocumentSource,
    document_id: str,
    group_id: str,
) -> None:
    _run_permission_update(
        _running_attempt_id(db_session, cc_pair.id),
        cc_pair.connector_id,
        cc_pair.credential_id,
        source,
        document_id,
        group_id,
    )
    db_session.expire_all()


def _add_document_relationship(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    document_id: str,
    *,
    has_been_indexed: bool,
) -> None:
    db_session.add(
        DocumentByConnectorCredentialPair(
            id=document_id,
            connector_id=cc_pair.connector_id,
            credential_id=cc_pair.credential_id,
            has_been_indexed=has_been_indexed,
        )
    )
    db_session.commit()


def _assert_document_group(
    db_session: Session,
    document_id: str,
    source: DocumentSource,
    group_id: str,
) -> None:
    db_session.expire_all()
    document = db_session.get(Document, document_id)
    assert document is not None
    assert document.external_user_group_ids == [
        build_ext_group_name_for_onyx(group_id, source)
    ]


def _index_sharepoint_document(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    document_id: str,
    semantic_identifier: str,
    group_id: str,
) -> None:
    _upsert_documents_in_db(
        [
            ConnectorDocument(
                id=document_id,
                source=DocumentSource.SHAREPOINT,
                sections=[],
                semantic_identifier=semantic_identifier,
                metadata={},
                external_access=ExternalAccess(
                    external_user_emails={"sharepoint@example.com"},
                    external_user_group_ids={group_id},
                    is_public=True,
                ),
                doc_metadata={TEST_METADATA_KEY: semantic_identifier},
            )
        ],
        IndexAttemptMetadata(
            connector_id=cc_pair.connector_id, credential_id=cc_pair.credential_id
        ),
        db_session,
    )


def _add_document_with_onedrive_acl(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    document_id: str,
    *,
    has_been_indexed: bool,
) -> None:
    db_session.add(
        Document(
            id=document_id,
            semantic_id=document_id,
            kg_stage=KGStage.NOT_STARTED,
            external_user_emails=[],
            external_user_group_ids=[
                build_ext_group_name_for_onyx("onedrive", DocumentSource.ONEDRIVE)
            ],
            is_public=False,
        )
    )
    db_session.flush()
    _add_document_relationship(
        db_session,
        cc_pair,
        document_id,
        has_been_indexed=has_been_indexed,
    )


def _delete_test_data(
    db_session: Session,
    document_ids: list[str],
    cc_pairs: list[ConnectorCredentialPair],
) -> None:
    connector_ids = [cc_pair.connector_id for cc_pair in cc_pairs]
    credential_ids = [cc_pair.credential_id for cc_pair in cc_pairs]
    db_session.execute(
        delete(DocumentByConnectorCredentialPair).where(
            DocumentByConnectorCredentialPair.id.in_(document_ids)
        )
    )
    db_session.execute(delete(Document).where(Document.id.in_(document_ids)))
    for cc_pair in cc_pairs:
        delete_doc_permission_sync_attempts__no_commit(db_session, cc_pair.id)
    db_session.execute(
        delete(ConnectorCredentialPair).where(
            ConnectorCredentialPair.connector_id.in_(connector_ids)
        )
    )
    db_session.execute(delete(Credential).where(Credential.id.in_(credential_ids)))
    db_session.execute(delete(Connector).where(Connector.id.in_(connector_ids)))
    db_session.commit()


def test_document_sources_follow_relationship_rows_and_add_marks_stale(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    unique = uuid4().hex
    document_id = f"multi-source-doc-{unique}"
    old_modified = datetime(2020, 1, 1, tzinfo=timezone.utc)
    cc_pairs = [
        _add_cc_pair(
            db_session,
            DocumentSource.WEB,
            ConnectorCredentialPairStatus.ACTIVE,
            unique,
        ),
        _add_cc_pair(
            db_session,
            DocumentSource.SHAREPOINT,
            ConnectorCredentialPairStatus.PAUSED,
            unique,
        ),
        _add_cc_pair(
            db_session,
            DocumentSource.GOOGLE_DRIVE,
            ConnectorCredentialPairStatus.INVALID,
            unique,
        ),
        _add_cc_pair(
            db_session,
            DocumentSource.GOOGLE_DRIVE,
            ConnectorCredentialPairStatus.INITIAL_INDEXING,
            unique,
        ),
    ]
    document = Document(
        id=document_id,
        semantic_id=document_id,
        kg_stage=KGStage.NOT_STARTED,
        chunk_count=1,
        last_modified=old_modified,
    )
    db_session.add(document)
    db_session.flush()
    for cc_pair in cc_pairs[:3]:
        db_session.add(
            DocumentByConnectorCredentialPair(
                id=document_id,
                connector_id=cc_pair.connector_id,
                credential_id=cc_pair.credential_id,
                has_been_indexed=True,
            )
        )
    db_session.commit()

    try:
        assert get_document_source_types(db_session, [document_id]) == {
            document_id: (
                DocumentSource.GOOGLE_DRIVE,
                DocumentSource.SHAREPOINT,
                DocumentSource.WEB,
            )
        }

        upsert_document_by_connector_credential_pair(
            db_session,
            cc_pairs[3].connector_id,
            cc_pairs[3].credential_id,
            [document_id],
        )
        db_session.refresh(document)

        assert document.last_modified is not None
        assert document.last_modified > old_modified
        assert get_document_source_types(db_session, [document_id]) == {
            document_id: (
                DocumentSource.GOOGLE_DRIVE,
                DocumentSource.SHAREPOINT,
                DocumentSource.WEB,
            )
        }
    finally:
        connector_ids = [cc_pair.connector_id for cc_pair in cc_pairs]
        credential_ids = [cc_pair.credential_id for cc_pair in cc_pairs]
        db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.id == document_id
            )
        )
        db_session.execute(delete(Document).where(Document.id == document_id))
        db_session.execute(
            delete(ConnectorCredentialPair).where(
                ConnectorCredentialPair.connector_id.in_(connector_ids)
            )
        )
        db_session.execute(delete(Credential).where(Credential.id.in_(credential_ids)))
        db_session.execute(delete(Connector).where(Connector.id.in_(connector_ids)))
        db_session.commit()


def test_onedrive_permission_write_takes_ownership_from_sharepoint(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    unique = uuid4().hex
    document_id = f"permission-owner-{unique}"
    sharepoint = _add_cc_pair(
        db_session,
        DocumentSource.SHAREPOINT,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    onedrive = _add_cc_pair(
        db_session,
        DocumentSource.ONEDRIVE,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    db_session.commit()

    try:
        _write_permissions(
            db_session,
            sharepoint,
            DocumentSource.SHAREPOINT,
            document_id,
            "sharepoint-initial",
        )
        _assert_document_group(
            db_session,
            document_id,
            DocumentSource.SHAREPOINT,
            "sharepoint-initial",
        )

        _add_document_relationship(
            db_session,
            onedrive,
            document_id,
            has_been_indexed=True,
        )
        _write_permissions(
            db_session,
            onedrive,
            DocumentSource.ONEDRIVE,
            document_id,
            "onedrive",
        )
        _write_permissions(
            db_session,
            sharepoint,
            DocumentSource.SHAREPOINT,
            document_id,
            "sharepoint-later",
        )
        _assert_document_group(
            db_session,
            document_id,
            DocumentSource.ONEDRIVE,
            "onedrive",
        )
    finally:
        _delete_test_data(db_session, [document_id], [sharepoint, onedrive])


def test_sharepoint_never_overwrites_indexed_onedrive_permissions(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    unique = uuid4().hex
    document_id = f"onedrive-first-{unique}"
    sharepoint = _add_cc_pair(
        db_session,
        DocumentSource.SHAREPOINT,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    onedrive = _add_cc_pair(
        db_session,
        DocumentSource.ONEDRIVE,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    document = Document(
        id=document_id,
        semantic_id=document_id,
        kg_stage=KGStage.NOT_STARTED,
    )
    db_session.add(document)
    db_session.flush()
    _add_document_relationship(
        db_session,
        onedrive,
        document_id,
        has_been_indexed=True,
    )
    _add_document_relationship(
        db_session,
        sharepoint,
        document_id,
        has_been_indexed=True,
    )

    try:
        _write_permissions(
            db_session,
            onedrive,
            DocumentSource.ONEDRIVE,
            document_id,
            "onedrive-first",
        )
        _write_permissions(
            db_session,
            sharepoint,
            DocumentSource.SHAREPOINT,
            document_id,
            "sharepoint",
        )
        _assert_document_group(
            db_session,
            document_id,
            DocumentSource.ONEDRIVE,
            "onedrive-first",
        )
    finally:
        _delete_test_data(db_session, [document_id], [sharepoint, onedrive])


def test_sharepoint_indexing_preserves_owned_onedrive_permissions(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    unique = uuid4().hex
    document_id = f"indexed-permission-owner-{unique}"
    sharepoint = _add_cc_pair(
        db_session,
        DocumentSource.SHAREPOINT,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    onedrive = _add_cc_pair(
        db_session,
        DocumentSource.ONEDRIVE,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    db_session.commit()

    try:
        _add_document_with_onedrive_acl(
            db_session,
            onedrive,
            document_id,
            has_been_indexed=True,
        )

        _index_sharepoint_document(
            db_session,
            sharepoint,
            document_id,
            "updated-by-sharepoint",
            "sharepoint",
        )

        db_session.expire_all()
        document = db_session.get(Document, document_id)
        assert document is not None
        assert document.semantic_id == "updated-by-sharepoint"
        assert document.doc_metadata == {TEST_METADATA_KEY: "updated-by-sharepoint"}
        assert document.external_user_emails == []
        assert document.external_user_group_ids == [
            build_ext_group_name_for_onyx("onedrive", DocumentSource.ONEDRIVE)
        ]
        assert document.is_public is False
    finally:
        _delete_test_data(db_session, [document_id], [sharepoint, onedrive])


@pytest.mark.parametrize(
    ("onedrive_access_type", "has_been_indexed"),
    [
        (AccessType.PUBLIC, True),
        (AccessType.SYNC, False),
    ],
)
def test_sharepoint_indexing_writes_acls_without_owned_onedrive_permissions(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    onedrive_access_type: AccessType,
    has_been_indexed: bool,
) -> None:
    unique = uuid4().hex
    document_id = f"index-non-owner-{unique}"
    sharepoint = _add_cc_pair(
        db_session,
        DocumentSource.SHAREPOINT,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    onedrive = _add_cc_pair(
        db_session,
        DocumentSource.ONEDRIVE,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        onedrive_access_type,
    )
    db_session.commit()

    try:
        _add_document_with_onedrive_acl(
            db_session,
            onedrive,
            document_id,
            has_been_indexed=has_been_indexed,
        )

        _index_sharepoint_document(
            db_session,
            sharepoint,
            document_id,
            "updated-by-sharepoint",
            "sharepoint",
        )

        db_session.expire_all()
        document = db_session.get(Document, document_id)
        assert document is not None
        assert document.external_user_emails == ["sharepoint@example.com"]
        assert document.external_user_group_ids == [
            build_ext_group_name_for_onyx("sharepoint", DocumentSource.SHAREPOINT)
        ]
        assert document.is_public is True
    finally:
        _delete_test_data(db_session, [document_id], [sharepoint, onedrive])


def test_unchanged_sharepoint_document_with_onedrive_permissions_is_skipped(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    """SharePoint's access never replaces OneDrive's on a row OneDrive owns, so
    it must not count as a change, or the document re-indexes every run."""
    unique = uuid4().hex
    document_id = f"reindex-loop-{unique}"
    sharepoint = _add_cc_pair(
        db_session,
        DocumentSource.SHAREPOINT,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    onedrive = _add_cc_pair(
        db_session,
        DocumentSource.ONEDRIVE,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    db_session.commit()
    sharepoint_document = ConnectorDocument(
        id=document_id,
        source=DocumentSource.SHAREPOINT,
        sections=[TextSection(text="unchanged content")],
        semantic_identifier=document_id,
        metadata={},
        external_access=ExternalAccess(
            external_user_emails={"sharepoint@example.com"},
            external_user_group_ids={"sharepoint"},
            is_public=False,
        ),
    )

    try:
        _add_document_with_onedrive_acl(
            db_session, onedrive, document_id, has_been_indexed=True
        )
        stored = db_session.get(Document, document_id)
        assert stored is not None
        stored.content_hash = sharepoint_document.content_hash()
        db_session.commit()

        context = index_doc_batch_prepare(
            [sharepoint_document],
            IndexAttemptMetadata(
                connector_id=sharepoint.connector_id,
                credential_id=sharepoint.credential_id,
            ),
            db_session,
        )

        assert context is None
    finally:
        _delete_test_data(db_session, [document_id], [sharepoint, onedrive])


def test_onedrive_owned_document_does_not_suppress_other_sharepoint_documents(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    unique = uuid4().hex
    onedrive_document_id = f"onedrive-owned-{unique}"
    sharepoint_document_id = f"sharepoint-only-{unique}"
    sharepoint = _add_cc_pair(
        db_session,
        DocumentSource.SHAREPOINT,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    onedrive = _add_cc_pair(
        db_session,
        DocumentSource.ONEDRIVE,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    db_session.commit()

    try:
        _add_document_with_onedrive_acl(
            db_session,
            onedrive,
            onedrive_document_id,
            has_been_indexed=True,
        )
        _index_sharepoint_document(
            db_session,
            sharepoint,
            sharepoint_document_id,
            "sharepoint-initial",
            "sharepoint-initial",
        )

        _index_sharepoint_document(
            db_session,
            sharepoint,
            sharepoint_document_id,
            "sharepoint-later",
            "sharepoint-later",
        )

        db_session.expire_all()
        document = db_session.get(Document, sharepoint_document_id)
        assert document is not None
        assert document.external_user_group_ids == [
            build_ext_group_name_for_onyx("sharepoint-later", DocumentSource.SHAREPOINT)
        ]
    finally:
        _delete_test_data(
            db_session,
            [onedrive_document_id, sharepoint_document_id],
            [sharepoint, onedrive],
        )


def test_sharepoint_indexing_preserves_onedrive_permissions_in_tenant_schema(
    db_session: Session,
    isolated_engine: Engine,
    tenant_context: None,  # noqa: ARG001
) -> None:
    """Multi-tenant sessions address tables only through `schema_translate_map`.
    An empty search_path makes any table name without a schema fail."""
    unique = uuid4().hex
    document_id = f"tenant-schema-owner-{unique}"
    sharepoint = _add_cc_pair(
        db_session,
        DocumentSource.SHAREPOINT,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    onedrive = _add_cc_pair(
        db_session,
        DocumentSource.ONEDRIVE,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    db_session.commit()

    try:
        _add_document_with_onedrive_acl(
            db_session,
            onedrive,
            document_id,
            has_been_indexed=True,
        )

        with isolated_engine.connect().execution_options(
            schema_translate_map={None: POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE}
        ) as connection:
            connection.execute(text("SET search_path TO pg_catalog"))
            connection.commit()
            with Session(bind=connection, expire_on_commit=False) as tenant_session:
                _index_sharepoint_document(
                    tenant_session,
                    sharepoint,
                    document_id,
                    "updated-by-sharepoint",
                    "sharepoint",
                )

        db_session.expire_all()
        document = db_session.get(Document, document_id)
        assert document is not None
        assert document.semantic_id == "updated-by-sharepoint"
        assert document.external_user_group_ids == [
            build_ext_group_name_for_onyx("onedrive", DocumentSource.ONEDRIVE)
        ]
    finally:
        _delete_test_data(db_session, [document_id], [sharepoint, onedrive])


@pytest.mark.parametrize(
    ("onedrive_access_type", "has_been_indexed"),
    [
        (AccessType.PUBLIC, True),
        (AccessType.SYNC, False),
    ],
)
def test_nonqualifying_onedrive_relationship_does_not_suppress_sharepoint(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    onedrive_access_type: AccessType,
    has_been_indexed: bool,
) -> None:
    unique = uuid4().hex
    document_id = f"nonqualifying-onedrive-{unique}"
    sharepoint = _add_cc_pair(
        db_session,
        DocumentSource.SHAREPOINT,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    onedrive = _add_cc_pair(
        db_session,
        DocumentSource.ONEDRIVE,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        onedrive_access_type,
    )
    db_session.commit()

    try:
        _write_permissions(
            db_session,
            sharepoint,
            DocumentSource.SHAREPOINT,
            document_id,
            "sharepoint-initial",
        )
        _add_document_relationship(
            db_session,
            onedrive,
            document_id,
            has_been_indexed=has_been_indexed,
        )
        _write_permissions(
            db_session,
            sharepoint,
            DocumentSource.SHAREPOINT,
            document_id,
            "sharepoint-later",
        )
        _assert_document_group(
            db_session,
            document_id,
            DocumentSource.SHAREPOINT,
            "sharepoint-later",
        )
    finally:
        _delete_test_data(db_session, [document_id], [sharepoint, onedrive])


def test_removing_onedrive_relationship_restores_sharepoint_writes(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    unique = uuid4().hex
    document_id = f"permission-owner-removal-{unique}"
    sharepoint = _add_cc_pair(
        db_session,
        DocumentSource.SHAREPOINT,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    onedrive = _add_cc_pair(
        db_session,
        DocumentSource.ONEDRIVE,
        ConnectorCredentialPairStatus.DELETING,
        unique,
        AccessType.SYNC,
    )
    db_session.commit()

    try:
        _write_permissions(
            db_session,
            sharepoint,
            DocumentSource.SHAREPOINT,
            document_id,
            "sharepoint-initial",
        )
        _add_document_relationship(
            db_session,
            onedrive,
            document_id,
            has_been_indexed=True,
        )
        _write_permissions(
            db_session,
            sharepoint,
            DocumentSource.SHAREPOINT,
            document_id,
            "sharepoint-skipped",
        )
        _assert_document_group(
            db_session,
            document_id,
            DocumentSource.SHAREPOINT,
            "sharepoint-initial",
        )

        db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.id == document_id,
                DocumentByConnectorCredentialPair.connector_id == onedrive.connector_id,
                DocumentByConnectorCredentialPair.credential_id
                == onedrive.credential_id,
            )
        )
        db_session.commit()
        _write_permissions(
            db_session,
            sharepoint,
            DocumentSource.SHAREPOINT,
            document_id,
            "sharepoint-restored",
        )
        _assert_document_group(
            db_session,
            document_id,
            DocumentSource.SHAREPOINT,
            "sharepoint-restored",
        )
    finally:
        _delete_test_data(db_session, [document_id], [sharepoint, onedrive])


def test_other_source_claims_document_ids(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    unique = uuid4().hex
    jira_doc = f"jira-{unique}"
    shared_doc = f"shared-{unique}"
    sharepoint_doc = f"sharepoint-{unique}"
    jira = _add_cc_pair(
        db_session, DocumentSource.JIRA, ConnectorCredentialPairStatus.ACTIVE, unique
    )
    imap = _add_cc_pair(
        db_session, DocumentSource.IMAP, ConnectorCredentialPairStatus.ACTIVE, unique
    )
    sharepoint = _add_cc_pair(
        db_session,
        DocumentSource.SHAREPOINT,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
    )
    onedrive = _add_cc_pair(
        db_session,
        DocumentSource.ONEDRIVE,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
    )
    document_ids = [jira_doc, shared_doc, sharepoint_doc]
    for document_id in document_ids:
        db_session.add(
            Document(
                id=document_id, semantic_id=document_id, kg_stage=KGStage.NOT_STARTED
            )
        )
    db_session.commit()
    _add_document_relationship(db_session, jira, jira_doc, has_been_indexed=True)
    _add_document_relationship(db_session, jira, shared_doc, has_been_indexed=True)
    _add_document_relationship(db_session, imap, shared_doc, has_been_indexed=True)
    _add_document_relationship(
        db_session, sharepoint, sharepoint_doc, has_been_indexed=True
    )

    def claimed(cc_pair: ConnectorCredentialPair, source: DocumentSource) -> set[str]:
        return get_document_ids_claimed_by_other_sources(
            db_session,
            [*document_ids, f"new-{unique}"],
            cc_pair.connector_id,
            cc_pair.credential_id,
            source,
        )

    try:
        # A link that already exists stays; a new cross-source link is refused.
        assert claimed(imap, DocumentSource.IMAP) == {jira_doc, sharepoint_doc}
        assert claimed(jira, DocumentSource.JIRA) == {sharepoint_doc}
        assert claimed(onedrive, DocumentSource.ONEDRIVE) == {jira_doc, shared_doc}
    finally:
        _delete_test_data(db_session, document_ids, [jira, imap, sharepoint, onedrive])


def test_same_source_permissions_remain_last_writer_wins(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    unique = uuid4().hex
    document_id = f"same-source-{unique}"
    first_sharepoint = _add_cc_pair(
        db_session,
        DocumentSource.SHAREPOINT,
        ConnectorCredentialPairStatus.ACTIVE,
        f"first-{unique}",
        AccessType.SYNC,
    )
    second_sharepoint = _add_cc_pair(
        db_session,
        DocumentSource.SHAREPOINT,
        ConnectorCredentialPairStatus.ACTIVE,
        f"second-{unique}",
        AccessType.SYNC,
    )
    db_session.commit()

    try:
        _write_permissions(
            db_session,
            first_sharepoint,
            DocumentSource.SHAREPOINT,
            document_id,
            "first",
        )
        _write_permissions(
            db_session,
            second_sharepoint,
            DocumentSource.SHAREPOINT,
            document_id,
            "second",
        )
        _assert_document_group(
            db_session,
            document_id,
            DocumentSource.SHAREPOINT,
            "second",
        )
    finally:
        _delete_test_data(
            db_session,
            [document_id],
            [first_sharepoint, second_sharepoint],
        )


def test_document_lock_prevents_concurrent_sharepoint_final_write(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    unique = uuid4().hex
    document_id = f"concurrent-permissions-{unique}"
    sharepoint = _add_cc_pair(
        db_session,
        DocumentSource.SHAREPOINT,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    onedrive = _add_cc_pair(
        db_session,
        DocumentSource.ONEDRIVE,
        ConnectorCredentialPairStatus.ACTIVE,
        unique,
        AccessType.SYNC,
    )
    document = Document(
        id=document_id,
        semantic_id=document_id,
        kg_stage=KGStage.NOT_STARTED,
    )
    db_session.add(document)
    db_session.flush()
    _add_document_relationship(
        db_session,
        onedrive,
        document_id,
        has_been_indexed=True,
    )
    _add_document_relationship(
        db_session,
        sharepoint,
        document_id,
        has_been_indexed=True,
    )
    onedrive_ids = (
        _running_attempt_id(db_session, onedrive.id),
        onedrive.connector_id,
        onedrive.credential_id,
    )
    sharepoint_ids = (
        _running_attempt_id(db_session, sharepoint.id),
        sharepoint.connector_id,
        sharepoint.credential_id,
    )

    lock_acquired = Event()
    release_onedrive = Event()

    def pause_first_locked_writer(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        if lock_acquired.is_set() or "FOR UPDATE" not in statement:
            return
        if "document" not in statement or current_thread().name != "onedrive-writer_0":
            return
        lock_acquired.set()
        if not release_onedrive.wait(timeout=5):
            raise TimeoutError("Timed out while holding the document lock")

    engine = db_session.get_bind()
    event.listen(engine, "after_cursor_execute", pause_first_locked_writer)
    try:
        with ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="onedrive-writer",
        ) as onedrive_executor:
            onedrive_result = onedrive_executor.submit(
                _run_permission_update,
                *onedrive_ids,
                DocumentSource.ONEDRIVE,
                document_id,
                "onedrive-concurrent",
            )
            assert lock_acquired.wait(timeout=5)

            with ThreadPoolExecutor(max_workers=1) as sharepoint_executor:
                sharepoint_result = sharepoint_executor.submit(
                    _run_permission_update,
                    *sharepoint_ids,
                    DocumentSource.SHAREPOINT,
                    document_id,
                    "sharepoint-concurrent",
                )
                with pytest.raises(FutureTimeoutError):
                    sharepoint_result.result(timeout=0.2)

                release_onedrive.set()
                onedrive_result.result(timeout=5)
                sharepoint_result.result(timeout=5)

        _assert_document_group(
            db_session,
            document_id,
            DocumentSource.ONEDRIVE,
            "onedrive-concurrent",
        )
    finally:
        release_onedrive.set()
        event.remove(engine, "after_cursor_execute", pause_first_locked_writer)
        _delete_test_data(db_session, [document_id], [sharepoint, onedrive])
