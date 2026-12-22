"""The REVOKED path of a synced grant checked at search time (SYNC_CHECK), on
Postgres and Redis: handle_revoked sends one task per connector, and the task
checks again with the user's own sign-in before it removes the user's emails
from the document's ACL."""

from collections.abc import Generator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.background.celery.tasks.personal_index.tasks import (
    personal_index_revoke_sync_grant_task,
)
from ee.onyx.personal_index.check_target import CheckKind, CheckTarget
from ee.onyx.personal_index.exclusion import (
    get_excluded_documents,
    remove_excluded_documents,
)
from ee.onyx.personal_index.revocation import (
    RECHECK_REVOKED,
    handle_revoked,
    recheck_document_cache_key,
    sync_revoke_pending_key,
)
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import OnyxCeleryTask
from onyx.connectors.personal_index.models import AccessResult
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
    User,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    FakeRecheckConnector,
    create_oauth_integration,
    create_sync_pair,
    create_user_connection,
    delete_integration_rows,
    fake_recheck_connector,
    user_token,
)

TENANT_ID = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
SEND_TASK = "ee.onyx.personal_index.revocation._send_revoke_task"
_OLD = datetime.now(timezone.utc) - timedelta(days=1)


@dataclass
class Setup:
    integration_id: int
    sync_pair: ConnectorCredentialPair
    connector: Connector
    alice: User
    bob: User
    alice_prior_email: str
    fake: type[FakeRecheckConnector]
    doc_ids: list[str]
    db_session: Session

    def target(self) -> CheckTarget:
        return CheckTarget(
            kind=CheckKind.SYNC_CHECK,
            connector_id=self.connector.id,
            integration_id=self.integration_id,
            cc_pair_id=None,
            credential_id=None,
        )

    def doc(self, emails: list[str], *, held: bool = True) -> str:
        doc_id = f"pi-rv-sync-{uuid4().hex[:8]}"
        self.db_session.add(
            Document(
                id=doc_id,
                semantic_id=doc_id,
                chunk_count=1,
                external_user_emails=emails,
                last_modified=_OLD,
                last_synced=_OLD,
            )
        )
        self.db_session.flush()
        if held:
            self.db_session.add(
                DocumentByConnectorCredentialPair(
                    id=doc_id,
                    connector_id=self.sync_pair.connector_id,
                    credential_id=self.sync_pair.credential_id,
                    has_been_indexed=True,
                )
            )
        self.db_session.commit()
        self.doc_ids.append(doc_id)
        return doc_id

    def alice_answers(
        self, results: dict[str, AccessResult], *, auth_error: bool = False
    ) -> None:
        self.fake.set_access(
            user_token(self.alice.email), results, auth_error=auth_error
        )

    def read(self, doc_id: str) -> Document:
        self.db_session.expire_all()
        document = self.db_session.get(Document, doc_id)
        assert document is not None
        return document


@pytest.fixture
def setup(
    db_session: Session,
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> Generator[Setup, None, None]:
    alice = make_test_user("pi_rv_sync_alice")
    bob = make_test_user("pi_rv_sync_bob")
    alice_prior_email = f"Old-{alice.email}"
    alice.prior_emails = [alice_prior_email]
    integration_id = create_oauth_integration(db_session).id
    doc_ids: list[str] = []
    connector_id: int | None = None
    try:
        create_user_connection(
            db_session, integration_id, alice.id, access_token=user_token(alice.email)
        )
        sync_pair = create_sync_pair(db_session, integration_id)
        db_session.commit()
        connector_id = sync_pair.connector_id
        with fake_recheck_connector() as fake:
            yield Setup(
                integration_id=integration_id,
                sync_pair=sync_pair,
                connector=sync_pair.connector,
                alice=alice,
                bob=bob,
                alice_prior_email=alice_prior_email,
                fake=fake,
                doc_ids=doc_ids,
                db_session=db_session,
            )
    finally:
        db_session.rollback()
        cache = get_cache_backend(tenant_id=TENANT_ID)
        remove_excluded_documents(TENANT_ID, alice.id, doc_ids)
        if connector_id is not None:
            cache.delete_prefix(f"personal_index:revoke_sync_pending:{connector_id}:")
            cache.delete_prefix(f"personal_index:recheck:{connector_id}:")
        db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.id.in_(doc_ids)
            )
        )
        db_session.execute(delete(Document).where(Document.id.in_(doc_ids)))
        db_session.commit()
        delete_integration_rows(db_session, integration_id)


def _revoke_from_search(setup: Setup, doc_ids: list[str]) -> None:
    """What the retrieval re-check does on REVOKED: cache the answer and call
    handle_revoked (the send is recorded)."""
    cache = get_cache_backend(tenant_id=TENANT_ID)
    for doc_id in doc_ids:
        cache.set(
            recheck_document_cache_key(setup.connector.id, setup.alice.id, doc_id),
            RECHECK_REVOKED,
            ex=600,
        )
    with patch(SEND_TASK) as send:
        handle_revoked(
            TENANT_ID, setup.alice.id, [(setup.target(), doc_id) for doc_id in doc_ids]
        )
    assert send.call_count == 1


def _run_task(setup: Setup, doc_ids: list[str]) -> None:
    result = personal_index_revoke_sync_grant_task.apply(
        kwargs={
            "connector_id": setup.connector.id,
            "user_id": str(setup.alice.id),
            "document_ids": doc_ids,
            "tenant_id": TENANT_ID,
        }
    )
    assert result.successful(), result.traceback


def _pending(setup: Setup, doc_id: str) -> bool:
    return get_cache_backend(tenant_id=TENANT_ID).exists(
        sync_revoke_pending_key(setup.connector.id, setup.alice.id, doc_id)
    )


def _cached_revoked(setup: Setup, doc_id: str) -> bool:
    return get_cache_backend(tenant_id=TENANT_ID).exists(
        recheck_document_cache_key(setup.connector.id, setup.alice.id, doc_id)
    )


def _excluded(setup: Setup, doc_id: str) -> bool:
    return doc_id in get_excluded_documents(TENANT_ID, setup.alice.id)


def _assert_checks_again(setup: Setup, doc_id: str) -> None:
    """The next search asks the source again."""
    assert not _pending(setup, doc_id)
    assert not _cached_revoked(setup, doc_id)
    assert not _excluded(setup, doc_id)


def _document_calls(setup: Setup) -> list[list[str]]:
    return [ids for _token, kind, ids in setup.fake.calls if kind == "document"]


def test_handle_revoked_sends_one_sync_task_per_connector_once(setup: Setup) -> None:
    a, b, c = (f"pi-rv-sync-{name}-{uuid4().hex[:6]}" for name in "abc")
    setup.doc_ids.extend([a, b, c])

    with patch(SEND_TASK) as send:
        handle_revoked(
            TENANT_ID, setup.alice.id, [(setup.target(), a), (setup.target(), b)]
        )
    assert send.call_count == 1
    assert send.call_args.args[0] == OnyxCeleryTask.PERSONAL_INDEX_REVOKE_SYNC_GRANT
    assert send.call_args.args[1] == {
        "connector_id": setup.connector.id,
        "user_id": str(setup.alice.id),
        "document_ids": [a, b],
        "tenant_id": TENANT_ID,
    }
    assert set(get_excluded_documents(TENANT_ID, setup.alice.id)) == {a, b}

    # A second REVOKED while the task waits sends only the new document.
    with patch(SEND_TASK) as send:
        handle_revoked(
            TENANT_ID, setup.alice.id, [(setup.target(), a), (setup.target(), c)]
        )
    assert send.call_args.args[1]["document_ids"] == [c]


def test_failed_send_releases_the_sync_pending_keys(setup: Setup) -> None:
    doc = f"pi-rv-sync-send-{uuid4().hex[:6]}"
    setup.doc_ids.append(doc)
    cache = get_cache_backend(tenant_id=TENANT_ID)

    with patch(SEND_TASK, side_effect=RuntimeError("broker down")):
        handle_revoked(TENANT_ID, setup.alice.id, [(setup.target(), doc)])

    assert not cache.exists(
        sync_revoke_pending_key(setup.connector.id, setup.alice.id, doc)
    )


def test_still_revoked_removes_every_email_of_the_user(setup: Setup) -> None:
    doc = setup.doc(
        [setup.alice.email.upper(), setup.alice_prior_email.lower(), setup.bob.email]
    )
    _revoke_from_search(setup, [doc])
    setup.alice_answers({doc: AccessResult.REVOKED})

    _run_task(setup, [doc])

    document = setup.read(doc)
    assert document.external_user_emails == [setup.bob.email]
    # Marked modified, so the metadata sync writes the new ACL to the index.
    assert document.last_modified is not None and document.last_modified > _OLD
    assert not _pending(setup, doc)
    # The chunks keep the old ACL until the metadata sync runs.
    assert _excluded(setup, doc)
    assert _document_calls(setup) == [[doc]]


def test_stale_task_keeps_a_user_who_was_granted_again(setup: Setup) -> None:
    """Alice loses access, a search sends the task, then the source grants
    her again. The task checks again and keeps her email."""
    doc = setup.doc([setup.alice.email, setup.bob.email])
    _revoke_from_search(setup, [doc])
    setup.alice_answers({doc: AccessResult.GRANTED})

    _run_task(setup, [doc])

    document = setup.read(doc)
    assert document.external_user_emails == [setup.alice.email, setup.bob.email]
    assert document.last_modified == _OLD
    _assert_checks_again(setup, doc)


@pytest.mark.parametrize("auth_error", [False, True])
def test_unknown_or_credential_error_keeps_the_acl(
    setup: Setup, auth_error: bool
) -> None:
    doc = setup.doc([setup.alice.email])
    _revoke_from_search(setup, [doc])
    # No answer for the document is UNKNOWN.
    setup.alice_answers({}, auth_error=auth_error)

    _run_task(setup, [doc])

    assert setup.read(doc).external_user_emails == [setup.alice.email]
    _assert_checks_again(setup, doc)


def test_no_source_call_when_nothing_to_remove(setup: Setup) -> None:
    """The ACL no longer names Alice (a permission sync ran), or no
    perm-synced pair of the connector holds the document."""
    unnamed = setup.doc([setup.bob.email])
    unheld = setup.doc([setup.alice.email], held=False)
    setup.alice_answers({unnamed: AccessResult.REVOKED, unheld: AccessResult.REVOKED})

    _run_task(setup, [unnamed, unheld])

    assert _document_calls(setup) == []
    assert setup.read(unheld).external_user_emails == [setup.alice.email]


def test_check_turned_off_removes_nothing(setup: Setup) -> None:
    doc = setup.doc([setup.alice.email])
    _revoke_from_search(setup, [doc])
    setup.alice_answers({doc: AccessResult.REVOKED})
    setup.connector.search_time_check = False
    setup.db_session.commit()

    _run_task(setup, [doc])

    assert _document_calls(setup) == []
    assert setup.read(doc).external_user_emails == [setup.alice.email]
    # Nothing was checked: the answers expire on their own.
    assert not _pending(setup, doc)
    assert _cached_revoked(setup, doc)
    assert _excluded(setup, doc)
