"""A personal index content pair (role CONTENT) grants no one (F10): the ACL
write path, the cc-pair access sets and the hierarchy access filter skip it.
When the content pair lets a document go, the template's user pairs let it go
too (contracts 6.6). Postgres and Redis; the document index is a mock."""

from collections.abc import Generator
from dataclasses import dataclass
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ee.onyx.db.hierarchy import build_hierarchy_access_filter
from ee.onyx.db.personal_index_recheck import (
    get_document_grant_rows,
    get_personal_only_document_ids,
)
from ee.onyx.personal_index.check_target import CheckKind
from ee.onyx.personal_index.recheck.selection import select_check_targets
from onyx.background.celery.tasks.shared.tasks import (
    _hand_batch_to_reconciliation,
    cleanup_documents_for_cc_pair,
)
from onyx.configs.constants import DocumentSource
from onyx.db.connector_credential_pair import get_cc_pair_access_sets_for_user
from onyx.db.document import (
    get_access_info_for_documents,
    upsert_document_by_connector_credential_pair,
)
from onyx.db.enums import ConnectorCredentialPairStatus, HierarchyNodeType
from onyx.db.models import (
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
    User,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    connect_user,
    create_content_pair,
    create_oauth_integration,
    create_template,
    create_user_connection,
    delete_integration_rows,
    user_token,
)

TENANT_ID = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
DOCUMENT_INDEX = "onyx.background.celery.tasks.shared.tasks.get_default_document_index"


@dataclass
class Setup:
    admin: User
    alice: User
    content_pair: ConnectorCredentialPair
    alice_pair: ConnectorCredentialPair
    other_pair: ConnectorCredentialPair
    index: MagicMock
    prefix: str
    node_ids: list[int]


@pytest.fixture
def setup(
    db_session: Session,
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> Generator[Setup, None, None]:
    admin = make_test_user("pi_ix10_admin", is_admin=True)
    alice = make_test_user("pi_ix10_alice")
    integration_id = create_oauth_integration(db_session).id
    other_pair = make_cc_pair(db_session)
    prefix = f"pi-ix10-{uuid4().hex[:8]}"
    node_ids: list[int] = []
    try:
        create_user_connection(
            db_session, integration_id, alice.id, access_token=user_token(alice.email)
        )
        template = create_template(db_session, integration_id)
        content_pair = create_content_pair(db_session, template, admin.id)
        alice_pair = connect_user(
            db_session,
            template,
            alice.id,
            alice.email,
            status=ConnectorCredentialPairStatus.ACTIVE,
        )
        db_session.commit()
        index = MagicMock()
        with patch(DOCUMENT_INDEX, return_value=index):
            yield Setup(
                admin=admin,
                alice=alice,
                content_pair=content_pair,
                alice_pair=alice_pair,
                other_pair=other_pair,
                index=index,
                prefix=prefix,
                node_ids=node_ids,
            )
    finally:
        db_session.rollback()
        doc_ids = list(
            db_session.scalars(
                select(Document.id).where(Document.id.startswith(prefix))
            )
        )
        db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.id.in_(doc_ids)
            )
        )
        db_session.execute(delete(Document).where(Document.id.in_(doc_ids)))
        db_session.execute(delete(HierarchyNode).where(HierarchyNode.id.in_(node_ids)))
        db_session.commit()
        delete_integration_rows(db_session, integration_id)
        cleanup_cc_pair(db_session, other_pair)


def _add_document(
    db_session: Session, setup: Setup, name: str, pairs: list[ConnectorCredentialPair]
) -> str:
    doc_id = f"{setup.prefix}-{name}"
    db_session.add(Document(id=doc_id, semantic_id=doc_id, chunk_count=1))
    db_session.commit()
    for pair in pairs:
        upsert_document_by_connector_credential_pair(
            db_session, pair.connector_id, pair.credential_id, [doc_id]
        )
    return doc_id


def _holders(db_session: Session, doc_id: str) -> set[int]:
    db_session.expire_all()
    return set(
        db_session.scalars(
            select(DocumentByConnectorCredentialPair.credential_id).where(
                DocumentByConnectorCredentialPair.id == doc_id
            )
        )
    )


def _exists(db_session: Session, doc_id: str) -> bool:
    db_session.expire_all()
    return db_session.get(Document, doc_id) is not None


def _emails(db_session: Session, doc_id: str) -> tuple[set[str], bool]:
    rows = get_access_info_for_documents(db_session, [doc_id])
    assert len(rows) == 1
    _, emails, is_public = rows[0]
    return {email for email in emails if email}, is_public


def _task() -> MagicMock:
    task = MagicMock()
    task.max_retries = 3
    task.request.retries = 0
    return task


def test_content_pair_gives_no_user_email(db_session: Session, setup: Setup) -> None:
    shared = _add_document(
        db_session, setup, "shared", [setup.content_pair, setup.alice_pair]
    )
    content_only = _add_document(db_session, setup, "content", [setup.content_pair])

    assert _emails(db_session, shared) == ({setup.alice.email}, False)
    assert _emails(db_session, content_only) == (set(), False)


def test_content_pair_is_in_no_access_set(db_session: Session, setup: Setup) -> None:
    admin_sets = get_cc_pair_access_sets_for_user(db_session, setup.admin)
    assert setup.content_pair.id not in admin_sets.open_cc_pair_ids
    assert setup.content_pair.id not in admin_sets.acl_cc_pair_ids
    assert setup.content_pair.id not in admin_sets.hidden_restricted_cc_pair_ids

    alice_sets = get_cc_pair_access_sets_for_user(db_session, setup.alice)
    assert setup.alice_pair.id in alice_sets.open_cc_pair_ids
    assert setup.content_pair.id not in alice_sets.open_cc_pair_ids


def test_content_pair_claim_shows_no_node(db_session: Session, setup: Setup) -> None:
    node = HierarchyNode(
        raw_node_id=f"{setup.prefix}-folder",
        display_name="folder",
        source=DocumentSource.MOCK_CONNECTOR,
        node_type=HierarchyNodeType.FOLDER,
    )
    db_session.add(node)
    db_session.flush()
    setup.node_ids.append(node.id)
    db_session.add(
        HierarchyNodeByConnectorCredentialPair(
            hierarchy_node_id=node.id,
            connector_id=setup.content_pair.connector_id,
            credential_id=setup.content_pair.credential_id,
        )
    )
    db_session.commit()

    def visible(user: User) -> bool:
        return (
            db_session.scalar(
                select(HierarchyNode.id).where(
                    HierarchyNode.id == node.id,
                    build_hierarchy_access_filter(db_session, user.email, [], user.id),
                )
            )
            is not None
        )

    assert not visible(setup.admin)
    assert not visible(setup.alice)

    db_session.add(
        HierarchyNodeByConnectorCredentialPair(
            hierarchy_node_id=node.id,
            connector_id=setup.alice_pair.connector_id,
            credential_id=setup.alice_pair.credential_id,
        )
    )
    db_session.commit()
    assert visible(setup.alice)
    assert not visible(setup.admin)


def test_content_pair_cleanup_removes_user_pair_rows(
    db_session: Session, setup: Setup
) -> None:
    """A document the content pair lets go is deleted although Alice's user
    pair holds it. A pair of another connector keeps it alive, with only that
    pair's row. A document the content pair does not hold is not touched."""
    with_alice = _add_document(
        db_session, setup, "with-alice", [setup.content_pair, setup.alice_pair]
    )
    with_other = _add_document(
        db_session,
        setup,
        "with-other",
        [setup.content_pair, setup.alice_pair, setup.other_pair],
    )
    alice_only = _add_document(db_session, setup, "alice-only", [setup.alice_pair])

    assert cleanup_documents_for_cc_pair(
        _task(),
        [with_alice, with_other, alice_only],
        setup.content_pair.connector_id,
        setup.content_pair.credential_id,
        TENANT_ID,
        prune_cc_pair_id=setup.content_pair.id,
    )

    assert not _exists(db_session, with_alice)
    setup.index.delete_documents.assert_called_once_with([with_alice])
    assert _holders(db_session, with_other) == {setup.other_pair.credential_id}
    assert _holders(db_session, alice_only) == {setup.alice_pair.credential_id}


def test_user_pair_cleanup_keeps_the_content_row(
    db_session: Session, setup: Setup
) -> None:
    doc_id = _add_document(
        db_session, setup, "revoked", [setup.content_pair, setup.alice_pair]
    )

    assert cleanup_documents_for_cc_pair(
        _task(),
        [doc_id],
        setup.alice_pair.connector_id,
        setup.alice_pair.credential_id,
        TENANT_ID,
        prune_cc_pair_id=None,
    )

    assert _holders(db_session, doc_id) == {setup.content_pair.credential_id}
    setup.index.delete_documents.assert_not_called()


def test_content_pair_last_retry_fallback_unlinks_user_pairs(
    db_session: Session, setup: Setup
) -> None:
    doc_id = _add_document(
        db_session, setup, "fallback", [setup.content_pair, setup.alice_pair]
    )

    _hand_batch_to_reconciliation(
        [doc_id],
        setup.content_pair.connector_id,
        setup.content_pair.credential_id,
        TENANT_ID,
        prune_cc_pair_id=None,
    )

    assert _holders(db_session, doc_id) == set()


@pytest.mark.parametrize(
    "content_status, grants",
    [
        (ConnectorCredentialPairStatus.ACTIVE, True),
        # An admin's pause keeps access, as on any connector.
        (ConnectorCredentialPairStatus.PAUSED, True),
        (ConnectorCredentialPairStatus.INVALID, False),
    ],
)
def test_a_failed_content_pair_stops_the_templates_grants(
    db_session: Session,
    setup: Setup,
    content_status: ConnectorCredentialPairStatus,
    grants: bool,
) -> None:
    """The admin's content credential read the documents. While the content
    pair is INVALID (a failed validation can mean that the source now hides
    part of that content), no pair of the template grants: the
    document needs the re-check, and the re-check drops it with no source
    call. Other connectors' pairs keep their grants."""
    shared = _add_document(
        db_session, setup, "shared", [setup.content_pair, setup.alice_pair]
    )
    other = _add_document(db_session, setup, "other", [setup.other_pair])
    setup.content_pair.status = content_status
    db_session.commit()

    rows = get_document_grant_rows(
        db_session,
        {shared, other},
        user_id=setup.alice.id,
        user_emails=[setup.alice.email],
        external_group_ids=[],
        censoring_only_sources=[],
    )
    granting = {(row.document_id, row.cc_pair_id): row.is_granting for row in rows}
    assert granting[(shared, setup.content_pair.id)] is grants
    assert granting[(shared, setup.alice_pair.id)] is grants
    assert granting[(other, setup.other_pair.id)] is True
    assert get_personal_only_document_ids(db_session, [shared, other]) == (
        set() if grants else {shared}
    )
    target = select_check_targets(db_session, setup.alice, [shared]).targets.get(shared)
    if grants:
        assert target is not None and target.kind == CheckKind.USER_PAIR
    else:
        assert target is not None and target.kind == CheckKind.HIDDEN
