"""A document permission sync writes a batch of known documents in one
transaction. The other elements keep their own transactions."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ee.onyx.background.celery.tasks.doc_permission_syncing.tasks import (
    PermissionSyncResult,
    update_element_permissions_batch,
)
from onyx.access.models import DocExternalAccess, ElementExternalAccess, ExternalAccess
from onyx.configs.constants import DocumentSource
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccessType, AccountType
from onyx.db.models import (
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
    User,
)
from onyx.db.permission_sync_attempt import (
    create_doc_permission_sync_attempt,
    mark_doc_permission_sync_attempt_in_progress,
)
from onyx.kg.models import KGStage
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA
from tests.external_dependency_unit.conftest import wait_for_lock_waiter
from tests.external_dependency_unit.permission_sync.conftest import (
    create_test_connector_credential_pair,
)

SOURCE = DocumentSource.GOOGLE_DRIVE
EARLIER = datetime(2020, 1, 1, tzinfo=timezone.utc)


class _Sync:
    """One running permission sync, and the ids that only this test uses."""

    def __init__(
        self, db_session: Session, cc_pair: ConnectorCredentialPair, attempt_id: int
    ) -> None:
        self.db_session = db_session
        self.connector_id = cc_pair.connector_id
        self.credential_id = cc_pair.credential_id
        self.attempt_id = attempt_id
        self.unique = f"perm-batch-{uuid4().hex}"
        self.known_email = f"known@{self.unique}.example.com"

    def add_documents(self, count: int) -> list[str]:
        doc_ids = [f"{self.unique}-{index}" for index in range(count)]
        self.db_session.add_all(
            Document(
                id=doc_id,
                semantic_id=doc_id,
                kg_stage=KGStage.NOT_STARTED,
                last_modified=EARLIER,
            )
            for doc_id in doc_ids
        )
        self.db_session.commit()
        return doc_ids

    def write(self, elements: list[ElementExternalAccess]) -> PermissionSyncResult:
        return update_element_permissions_batch(
            tenant_id=POSTGRES_DEFAULT_SCHEMA,
            attempt_id=self.attempt_id,
            new_permissions=elements,
            source_string=SOURCE.value,
            connector_id=self.connector_id,
            credential_id=self.credential_id,
        )

    def documents(self) -> dict[str, Document]:
        self.db_session.expire_all()
        documents = self.db_session.scalars(
            select(Document).where(Document.id.startswith(self.unique))
        )
        return {document.id: document for document in documents}


@pytest.fixture
def sync(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Iterator[_Sync]:
    cc_pair = create_test_connector_credential_pair(db_session, SOURCE, AccessType.SYNC)
    attempt_id = create_doc_permission_sync_attempt(cc_pair.id, db_session)
    mark_doc_permission_sync_attempt_in_progress(attempt_id, db_session)
    sync = _Sync(db_session, cc_pair, attempt_id)
    db_session.add(
        User(
            email=sync.known_email,
            hashed_password="",
            account_type=AccountType.EXT_PERM_USER,
        )
    )
    db_session.commit()
    yield sync
    db_session.rollback()
    db_session.execute(
        delete(DocumentByConnectorCredentialPair).where(
            DocumentByConnectorCredentialPair.id.startswith(sync.unique)
        )
    )
    db_session.execute(delete(Document).where(Document.id.startswith(sync.unique)))
    db_session.execute(
        delete(User).where(User.email.contains(sync.unique))  # ty: ignore[unresolved-attribute]
    )
    db_session.commit()


def _access(doc_id: str, *emails: str, is_public: bool = False) -> DocExternalAccess:
    return DocExternalAccess(
        doc_id=doc_id,
        external_access=ExternalAccess(
            external_user_emails=set(emails),
            external_user_group_ids={"Folder"},
            is_public=is_public,
        ),
    )


def test_unchanged_batch_costs_the_same_sql_for_all_sizes(
    sync: _Sync, executed_sql: list[str]
) -> None:
    elements: list[ElementExternalAccess] = [
        _access(doc_id, sync.known_email) for doc_id in sync.add_documents(5)
    ]
    assert sync.write(elements) == PermissionSyncResult(num_updated=5, num_errors=0)

    def sql_count(batch: list[ElementExternalAccess]) -> int:
        executed_sql.clear()
        assert sync.write(batch).num_errors == 0
        return len(executed_sql)

    one_document = sql_count(elements[:1])
    assert one_document > 0
    assert sql_count(elements) == one_document


def test_only_a_changed_document_is_marked_modified(sync: _Sync) -> None:
    changed_id, unchanged_id = sync.add_documents(2)
    sync.write([_access(doc_id, sync.known_email) for doc_id in sync.documents()])
    sync.db_session.execute(
        update(Document)
        .where(Document.id.startswith(sync.unique))
        .values(last_modified=EARLIER)
    )
    sync.db_session.commit()

    sync.write(
        [
            _access(changed_id, is_public=True),
            _access(unchanged_id, sync.known_email),
        ]
    )

    documents = sync.documents()
    changed, unchanged = documents[changed_id], documents[unchanged_id]
    assert changed.last_modified is not None and changed.last_modified > EARLIER
    assert changed.external_user_emails == []
    assert changed.is_public
    assert unchanged.last_modified == EARLIER
    assert unchanged.external_user_emails == [sync.known_email]
    assert not unchanged.is_public


def test_new_document_and_new_person_are_added(sync: _Sync) -> None:
    (known_id,) = sync.add_documents(1)
    new_id = f"{sync.unique}-new"
    new_email = f"new@{sync.unique}.example.com"

    result = sync.write(
        [
            _access(known_id, sync.known_email),
            _access(new_id, new_email),
            _access(known_id, new_email.upper()),
        ]
    )

    assert result == PermissionSyncResult(num_updated=3, num_errors=0)
    documents = sync.documents()
    assert documents[new_id].external_user_emails == [new_email]
    # The last permissions of a repeated document count
    assert documents[known_id].external_user_emails == [new_email.upper()]
    account_types = sync.db_session.scalars(
        select(User.account_type).where(User.email == new_email)  # ty: ignore[invalid-argument-type]
    ).all()
    assert account_types == [AccountType.EXT_PERM_USER]
    linked_ids = sync.db_session.scalars(
        select(DocumentByConnectorCredentialPair.id).where(
            DocumentByConnectorCredentialPair.connector_id == sync.connector_id
        )
    ).all()
    assert linked_ids == [new_id]


def test_bad_document_does_not_stop_the_others(sync: _Sync) -> None:
    good_id, bad_id, other_good_id = sync.add_documents(3)

    # Postgres text cannot hold a NUL character
    result = sync.write(
        [
            _access(good_id, sync.known_email),
            _access(bad_id, f"bad\x00@{sync.unique}.example.com"),
            _access(other_good_id, sync.known_email),
        ]
    )

    assert result == PermissionSyncResult(num_updated=2, num_errors=1)
    documents = sync.documents()
    assert documents[good_id].external_user_emails == [sync.known_email]
    assert documents[other_good_id].external_user_emails == [sync.known_email]
    assert documents[bad_id].external_user_emails is None
    assert documents[bad_id].last_modified == EARLIER


def test_batch_holds_no_lock_while_it_waits_for_a_document(sync: _Sync) -> None:
    """Indexing locks documents in the order of its own batch, so a sync that
    waited for one document and held another could deadlock with it."""
    first_id, second_id = sync.add_documents(2)

    with (
        get_session_with_current_tenant() as indexing,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):

        def lock_document(doc_id: str) -> None:
            indexing.execute(
                select(Document.id).where(Document.id == doc_id).with_for_update()
            )

        lock_document(second_id)
        written = executor.submit(
            sync.write,
            [
                _access(first_id, sync.known_email),
                _access(second_id, sync.known_email),
            ],
        )
        wait_for_lock_waiter(indexing)
        lock_document(first_id)
        indexing.commit()

        assert written.result(timeout=30) == PermissionSyncResult(
            num_updated=2, num_errors=0
        )

    assert all(
        document.external_user_emails == [sync.known_email]
        for document in sync.documents().values()
    )
