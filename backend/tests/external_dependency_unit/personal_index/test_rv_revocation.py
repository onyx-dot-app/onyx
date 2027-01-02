"""The personal index REVOKED path on Postgres and Redis: handle_revoked, the
revoke task (check again, then the batch cleanup), hierarchy claim removal,
and the node revoke task. The document index is a mock; the batch cleanup's
index writes have their own tests."""

from collections.abc import Generator
from dataclasses import dataclass
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ee.onyx.background.celery.tasks.personal_index.tasks import (
    personal_index_revoke_documents_task,
    personal_index_revoke_nodes_task,
)
from ee.onyx.personal_index.check_target import CheckKind, CheckTarget
from ee.onyx.personal_index.exclusion import (
    add_excluded_documents,
    get_excluded_documents,
    remove_excluded_documents,
)
from ee.onyx.personal_index.revocation import (
    RECHECK_REVOKED,
    forget_revoked_answers_for_new_rows,
    handle_revoked,
    handle_revoked_hierarchy_nodes,
    recheck_document_cache_key,
    recheck_node_cache_key,
    revoke_node_pending_key,
    revoke_pending_key,
)
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import DocumentSource
from onyx.connectors.personal_index.models import AccessResult
from onyx.db.document import upsert_document_by_connector_credential_pair
from onyx.db.enums import ConnectorCredentialPairStatus, HierarchyNodeType
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
    User,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    MOCK_RECHECK_SOURCE,
    FakeRecheckConnector,
    connect_user,
    create_oauth_integration,
    create_template,
    create_user_connection,
    delete_integration_rows,
    fake_recheck_connector,
    user_token,
)

TENANT_ID = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
SEND_TASK = "ee.onyx.personal_index.revocation._send_revoke_task"
_TASKS_MODULE = "ee.onyx.background.celery.tasks.personal_index.tasks"
DOCUMENT_INDEX = "onyx.background.celery.tasks.shared.tasks.get_default_document_index"


@dataclass
class Setup:
    integration_id: int
    template: Connector
    alice: User
    bob: User
    alice_pair: ConnectorCredentialPair
    bob_pair: ConnectorCredentialPair
    fake: type[FakeRecheckConnector]
    index: MagicMock
    prefix: str
    node_ids: list[int]

    def target(self, kind: CheckKind = CheckKind.USER_PAIR) -> CheckTarget:
        return CheckTarget(
            kind=kind,
            connector_id=self.template.id,
            integration_id=self.integration_id,
            cc_pair_id=self.alice_pair.id if kind == CheckKind.USER_PAIR else None,
            credential_id=(
                self.alice_pair.credential_id if kind == CheckKind.USER_PAIR else None
            ),
        )

    def alice_answers(
        self,
        results: dict[str, AccessResult],
        *,
        kind: str = "document",
        auth_error: bool = False,
    ) -> None:
        self.fake.set_access(
            user_token(self.alice.email), results, kind=kind, auth_error=auth_error
        )


@pytest.fixture
def setup(
    db_session: Session,
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> Generator[Setup, None, None]:
    alice = make_test_user("pi_rv_alice")
    bob = make_test_user("pi_rv_bob")
    user_ids = [alice.id, bob.id]
    integration_id = create_oauth_integration(db_session).id
    prefix = f"pi-rv-{uuid4().hex[:8]}"
    node_ids: list[int] = []
    cleanup_ids: list[int] = []
    try:
        for user in (alice, bob):
            create_user_connection(
                db_session,
                integration_id,
                user.id,
                access_token=user_token(user.email),
            )
        template = create_template(db_session, integration_id)
        alice_pair = connect_user(
            db_session,
            template,
            alice.id,
            alice.email,
            status=ConnectorCredentialPairStatus.ACTIVE,
        )
        bob_pair = connect_user(
            db_session,
            template,
            bob.id,
            bob.email,
            status=ConnectorCredentialPairStatus.ACTIVE,
        )
        db_session.commit()
        cleanup_ids.extend([alice_pair.id, template.id])
        index = MagicMock()
        with (
            fake_recheck_connector() as fake,
            patch(DOCUMENT_INDEX, return_value=index),
        ):
            yield Setup(
                integration_id=integration_id,
                template=template,
                alice=alice,
                bob=bob,
                alice_pair=alice_pair,
                bob_pair=bob_pair,
                fake=fake,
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
        cache = get_cache_backend(tenant_id=TENANT_ID)
        for user_id in user_ids:
            remove_excluded_documents(TENANT_ID, user_id, doc_ids)
        if cleanup_ids:
            pair_id, template_id = cleanup_ids
            for prefix_key in (
                f"personal_index:revoke_pending:{pair_id}:",
                f"personal_index:revoke_node_pending:{pair_id}:",
                f"personal_index:recheck:{template_id}:",
                f"personal_index:recheck_node:{template_id}:",
            ):
                cache.delete_prefix(prefix_key)


def _add_document(
    db_session: Session,
    setup: Setup,
    name: str,
    pairs: list[ConnectorCredentialPair],
    parent_node_id: int | None = None,
) -> str:
    doc_id = f"{setup.prefix}-{name}"
    db_session.add(
        Document(
            id=doc_id,
            semantic_id=doc_id,
            chunk_count=1,
            parent_hierarchy_node_id=parent_node_id,
        )
    )
    db_session.commit()
    for pair in pairs:
        upsert_document_by_connector_credential_pair(
            db_session, pair.connector_id, pair.credential_id, [doc_id]
        )
    return doc_id


def _add_node(
    db_session: Session,
    setup: Setup,
    name: str,
    parent_id: int | None,
    claimed_by: list[ConnectorCredentialPair],
) -> HierarchyNode:
    node = HierarchyNode(
        raw_node_id=f"{setup.prefix}-{name}",
        display_name=name,
        source=MOCK_RECHECK_SOURCE,
        node_type=HierarchyNodeType.FOLDER,
        parent_id=parent_id,
    )
    db_session.add(node)
    db_session.flush()
    setup.node_ids.append(node.id)
    for pair in claimed_by:
        db_session.add(
            HierarchyNodeByConnectorCredentialPair(
                hierarchy_node_id=node.id,
                connector_id=pair.connector_id,
                credential_id=pair.credential_id,
            )
        )
    db_session.commit()
    return node


def _holders(db_session: Session, doc_id: str) -> set[int]:
    db_session.expire_all()
    return set(
        db_session.scalars(
            select(DocumentByConnectorCredentialPair.credential_id).where(
                DocumentByConnectorCredentialPair.id == doc_id
            )
        )
    )


def _claimants(db_session: Session, node_id: int) -> set[int]:
    db_session.expire_all()
    return set(
        db_session.scalars(
            select(HierarchyNodeByConnectorCredentialPair.credential_id).where(
                HierarchyNodeByConnectorCredentialPair.hierarchy_node_id == node_id
            )
        )
    )


def _node_exists(db_session: Session, node_id: int) -> bool:
    db_session.expire_all()
    return db_session.get(HierarchyNode, node_id) is not None


def _revoke_from_search(setup: Setup, doc_ids: list[str]) -> None:
    """What the retrieval re-check does on REVOKED: cache the answer and call
    handle_revoked. Returns after the task is sent (here: recorded)."""
    cache = get_cache_backend(tenant_id=TENANT_ID)
    for doc_id in doc_ids:
        cache.set(
            recheck_document_cache_key(setup.template.id, setup.alice.id, doc_id),
            RECHECK_REVOKED,
            ex=600,
        )
    with patch(SEND_TASK) as send:
        handle_revoked(
            TENANT_ID, setup.alice.id, [(setup.target(), doc_id) for doc_id in doc_ids]
        )
    assert send.call_count == 1


def _run_revoke_task(setup: Setup, doc_ids: list[str]) -> None:
    result = personal_index_revoke_documents_task.apply(
        kwargs={
            "cc_pair_id": setup.alice_pair.id,
            "document_ids": doc_ids,
            "tenant_id": TENANT_ID,
        }
    )
    assert result.successful(), result.traceback


def _assert_keys_cleared(setup: Setup, doc_ids: list[str]) -> None:
    cache = get_cache_backend(tenant_id=TENANT_ID)
    for doc_id in doc_ids:
        assert not cache.exists(revoke_pending_key(setup.alice_pair.id, doc_id))
        assert not cache.exists(
            recheck_document_cache_key(setup.template.id, setup.alice.id, doc_id)
        )
    assert not set(doc_ids) & set(get_excluded_documents(TENANT_ID, setup.alice.id))


def test_handle_revoked_sends_one_task_per_pair_once(setup: Setup) -> None:
    cache = get_cache_backend(tenant_id=TENANT_ID)
    a, b, c, d = (f"{setup.prefix}-{name}" for name in "abcd")
    window = setup.target(CheckKind.CONTENT_WINDOW)

    with patch(SEND_TASK) as send:
        handle_revoked(
            TENANT_ID,
            setup.alice.id,
            [(setup.target(), a), (setup.target(), b), (window, c)],
        )
    assert send.call_count == 1
    assert send.call_args.args[1] == {
        "cc_pair_id": setup.alice_pair.id,
        "document_ids": [a, b],
        "tenant_id": TENANT_ID,
    }
    assert set(get_excluded_documents(TENANT_ID, setup.alice.id)) == {a, b, c}
    assert cache.exists(revoke_pending_key(setup.alice_pair.id, a))

    # A second REVOKED while the task waits sends only the new document.
    with patch(SEND_TASK) as send:
        handle_revoked(
            TENANT_ID, setup.alice.id, [(setup.target(), a), (setup.target(), d)]
        )
    assert send.call_args.args[1]["document_ids"] == [d]
    with patch(SEND_TASK) as send:
        handle_revoked(TENANT_ID, setup.alice.id, [(setup.target(), a)])
    send.assert_not_called()


def test_a_failed_send_releases_the_pending_keys(setup: Setup) -> None:
    doc_id = f"{setup.prefix}-a"
    with patch(SEND_TASK, side_effect=RuntimeError("broker down")):
        handle_revoked(TENANT_ID, setup.alice.id, [(setup.target(), doc_id)])
    cache = get_cache_backend(tenant_id=TENANT_ID)
    assert not cache.exists(revoke_pending_key(setup.alice_pair.id, doc_id))
    # The exclusion still applies, and the next REVOKED sends a task.
    assert get_excluded_documents(TENANT_ID, setup.alice.id) == [doc_id]
    with patch(SEND_TASK) as send:
        handle_revoked(TENANT_ID, setup.alice.id, [(setup.target(), doc_id)])
    assert send.call_count == 1


def test_still_revoked_removes_the_pair_rows(db_session: Session, setup: Setup) -> None:
    only_alice = _add_document(db_session, setup, "only-alice", [setup.alice_pair])
    shared = _add_document(
        db_session, setup, "shared", [setup.alice_pair, setup.bob_pair]
    )
    _revoke_from_search(setup, [only_alice, shared])
    setup.alice_answers(
        {only_alice: AccessResult.REVOKED, shared: AccessResult.REVOKED}
    )

    _run_revoke_task(setup, [only_alice, shared])

    db_session.expire_all()
    assert db_session.get(Document, only_alice) is None
    setup.index.delete_documents.assert_called_once_with([only_alice])
    assert _holders(db_session, shared) == {setup.bob_pair.credential_id}
    setup.index.update.assert_called_once()
    cache = get_cache_backend(tenant_id=TENANT_ID)
    for doc_id in (only_alice, shared):
        assert not cache.exists(revoke_pending_key(setup.alice_pair.id, doc_id))
    # The removed documents stay excluded for a full TTL: the chunks can keep
    # Alice's access until the index update is visible, and with her row gone
    # the re-check no longer selects them.
    assert set(get_excluded_documents(TENANT_ID, setup.alice.id)) == {
        only_alice,
        shared,
    }


def test_a_regrant_row_clears_the_revoked_answer_and_the_exclusion(
    db_session: Session, setup: Setup
) -> None:
    """After a revoke removed Alice's row, the next index after a re-grant
    writes it again. The cached REVOKED answer and the exclusion entry go
    with that write, so the next search asks the source instead of hiding
    the document for up to 600 s. Bob's pair holds the document all along,
    so his write adds no row and clears nothing of Alice's."""
    shared = _add_document(
        db_session, setup, "regrant", [setup.alice_pair, setup.bob_pair]
    )
    _revoke_from_search(setup, [shared])
    setup.alice_answers({shared: AccessResult.REVOKED})
    _run_revoke_task(setup, [shared])
    cache = get_cache_backend(tenant_id=TENANT_ID)
    answer_key = recheck_document_cache_key(setup.template.id, setup.alice.id, shared)
    assert cache.get(answer_key) == RECHECK_REVOKED
    assert shared in get_excluded_documents(TENANT_ID, setup.alice.id)

    assert (
        upsert_document_by_connector_credential_pair(
            db_session, setup.template.id, setup.bob_pair.credential_id, [shared]
        )
        == []
    )
    new_rows = upsert_document_by_connector_credential_pair(
        db_session, setup.template.id, setup.alice_pair.credential_id, [shared]
    )
    assert new_rows == [shared]
    forget_revoked_answers_for_new_rows(
        db_session, setup.template.id, setup.alice_pair.credential_id, new_rows
    )

    assert cache.get(answer_key) is None
    assert shared not in get_excluded_documents(TENANT_ID, setup.alice.id)


def test_a_retry_after_a_partial_cleanup_finishes_the_index_update(
    db_session: Session, setup: Setup
) -> None:
    """The first run unlinks Alice's row and then the index update fails.
    The retry finds the document not held by her pair: it keeps the
    exclusion and writes the index update again."""
    shared = _add_document(
        db_session, setup, "retry", [setup.alice_pair, setup.bob_pair]
    )
    _revoke_from_search(setup, [shared])
    setup.alice_answers({shared: AccessResult.REVOKED})
    setup.index.update.side_effect = [RuntimeError("index down"), None]

    # Eager Celery runs the retry inline, then the first run raises Retry.
    personal_index_revoke_documents_task.apply(
        kwargs={
            "cc_pair_id": setup.alice_pair.id,
            "document_ids": [shared],
            "tenant_id": TENANT_ID,
        }
    )

    assert _holders(db_session, shared) == {setup.bob_pair.credential_id}
    assert setup.index.update.call_count == 2
    assert get_excluded_documents(TENANT_ID, setup.alice.id) == [shared]
    cache = get_cache_backend(tenant_id=TENANT_ID)
    assert not cache.exists(revoke_pending_key(setup.alice_pair.id, shared))


def test_a_failed_exclusion_write_unlinks_nothing_and_retries(
    db_session: Session, setup: Setup
) -> None:
    doc_id = _add_document(db_session, setup, "no-cache", [setup.alice_pair])
    _revoke_from_search(setup, [doc_id])
    setup.alice_answers({doc_id: AccessResult.REVOKED})

    with patch(
        "ee.onyx.background.celery.tasks.personal_index.tasks.add_excluded_documents",
        return_value=False,
    ) as add:
        result = personal_index_revoke_documents_task.apply(
            kwargs={
                "cc_pair_id": setup.alice_pair.id,
                "document_ids": [doc_id],
                "tenant_id": TENANT_ID,
            }
        )

    # Eager Celery runs each retry inline until the retries run out.
    assert not result.successful()
    assert add.call_count > 1
    assert _holders(db_session, doc_id) == {setup.alice_pair.credential_id}
    setup.index.delete_documents.assert_not_called()
    setup.index.update.assert_not_called()
    # Alice's pair still holds the document: the next search checks it again.
    _assert_keys_cleared(setup, [doc_id])


def test_a_document_the_pair_no_longer_holds_stays_excluded(
    db_session: Session, setup: Setup
) -> None:
    """A task that finds the row already gone keeps the exclusion: the
    chunks can still name Alice until the index update is visible."""
    doc_id = _add_document(db_session, setup, "unheld", [setup.bob_pair])
    _revoke_from_search(setup, [doc_id])

    _run_revoke_task(setup, [doc_id])

    setup.index.update.assert_not_called()
    assert get_excluded_documents(TENANT_ID, setup.alice.id) == [doc_id]


def test_stale_task_keeps_a_document_the_user_got_back(
    db_session: Session, setup: Setup
) -> None:
    """Alice loses access, a search sends the revoke task, and the task waits
    in the queue. Alice is added back at the source and an index run writes
    her pair row again. The stale task must check again and keep the row."""
    doc_id = f"{setup.prefix}-regained"
    _revoke_from_search(setup, [doc_id])
    # Alice is added back; her pair's next index run picks the document up.
    setup.alice_answers({doc_id: AccessResult.GRANTED})
    _add_document(db_session, setup, "regained", [setup.alice_pair])

    _run_revoke_task(setup, [doc_id])

    assert _holders(db_session, doc_id) == {setup.alice_pair.credential_id}
    setup.index.delete_documents.assert_not_called()
    setup.index.update.assert_not_called()
    # The next search uses the source's new answer.
    _assert_keys_cleared(setup, [doc_id])


@pytest.mark.parametrize("failure", ["unknown", "credential_error"])
def test_no_second_revoked_keeps_the_rows(
    db_session: Session, setup: Setup, failure: str
) -> None:
    doc_id = _add_document(db_session, setup, "kept", [setup.alice_pair])
    _revoke_from_search(setup, [doc_id])
    if failure == "unknown":
        setup.alice_answers({})  # left out of the answer
    else:
        setup.alice_answers({doc_id: AccessResult.REVOKED}, auth_error=True)

    _run_revoke_task(setup, [doc_id])

    assert _holders(db_session, doc_id) == {setup.alice_pair.credential_id}
    setup.index.delete_documents.assert_not_called()
    _assert_keys_cleared(setup, [doc_id])


def test_deleting_pair_is_left_to_its_deletion(
    db_session: Session, setup: Setup
) -> None:
    doc_id = _add_document(db_session, setup, "deleting", [setup.alice_pair])
    _revoke_from_search(setup, [doc_id])
    setup.alice_pair.status = ConnectorCredentialPairStatus.DELETING
    db_session.commit()
    setup.alice_answers({doc_id: AccessResult.REVOKED})

    _run_revoke_task(setup, [doc_id])

    assert setup.fake.calls == []
    assert _holders(db_session, doc_id) == {setup.alice_pair.credential_id}
    cache = get_cache_backend(tenant_id=TENANT_ID)
    assert not cache.exists(revoke_pending_key(setup.alice_pair.id, doc_id))


def test_revoke_removes_the_claims_of_emptied_folders(
    db_session: Session, setup: Setup
) -> None:
    alice, bob = setup.alice_pair, setup.bob_pair
    root = _add_node(db_session, setup, "root", None, [alice])
    emptied = _add_node(db_session, setup, "emptied", root.id, [alice])
    shared_folder = _add_node(db_session, setup, "shared", root.id, [alice, bob])
    kept = _add_node(db_session, setup, "kept", root.id, [alice])
    gone = _add_document(db_session, setup, "gone", [alice], emptied.id)
    gone_shared = _add_document(db_session, setup, "gone2", [alice], shared_folder.id)
    _add_document(db_session, setup, "stays", [alice], kept.id)
    setup.alice_answers({gone: AccessResult.REVOKED, gone_shared: AccessResult.REVOKED})

    emptied_id = emptied.id

    _run_revoke_task(setup, [gone, gone_shared])

    # No pair claims "emptied" any more, so the node goes.
    assert not _node_exists(db_session, emptied_id)
    # Bob still claims "shared"; only Alice's claim goes.
    assert _claimants(db_session, shared_folder.id) == {bob.credential_id}
    # Alice still holds a document under "root" (in "kept").
    assert _claimants(db_session, root.id) == {alice.credential_id}
    assert _claimants(db_session, kept.id) == {alice.credential_id}


def test_node_revoke_task_checks_again_then_removes_claims(
    db_session: Session, setup: Setup
) -> None:
    alice, bob = setup.alice_pair, setup.bob_pair
    revoked = _add_node(db_session, setup, "revoked", None, [alice])
    revoked_shared = _add_node(db_session, setup, "revoked-shared", None, [alice, bob])
    granted = _add_node(db_session, setup, "granted", None, [alice])
    node_ids = [revoked.id, revoked_shared.id, granted.id]
    revoked_id, revoked_raw_id = revoked.id, revoked.raw_node_id
    cache = get_cache_backend(tenant_id=TENANT_ID)
    cache.set(
        recheck_node_cache_key(setup.template.id, setup.alice.id, revoked_raw_id),
        RECHECK_REVOKED,
        ex=600,
    )
    with patch(SEND_TASK) as send:
        handle_revoked_hierarchy_nodes(TENANT_ID, setup.alice.id, alice.id, node_ids)
    assert send.call_args.args[1]["hierarchy_node_ids"] == sorted(node_ids)
    setup.alice_answers(
        {
            revoked_raw_id: AccessResult.REVOKED,
            revoked_shared.raw_node_id: AccessResult.REVOKED,
            granted.raw_node_id: AccessResult.GRANTED,
        },
        kind="node",
    )

    result = personal_index_revoke_nodes_task.apply(
        kwargs={
            "cc_pair_id": alice.id,
            "hierarchy_node_ids": node_ids,
            "tenant_id": TENANT_ID,
        }
    )

    assert result.successful(), result.traceback
    assert not _node_exists(db_session, revoked_id)
    assert _claimants(db_session, revoked_shared.id) == {bob.credential_id}
    assert _claimants(db_session, granted.id) == {alice.credential_id}
    for node_id in node_ids:
        assert not cache.exists(revoke_node_pending_key(alice.id, node_id))
    assert not cache.exists(
        recheck_node_cache_key(setup.template.id, setup.alice.id, revoked_raw_id)
    )


def test_a_partial_cleanup_still_removes_the_claims_of_emptied_folders(
    db_session: Session, setup: Setup
) -> None:
    """The first run deletes the exclusive document and then the index update
    fails. The retry no longer reads that document, so the first run removes
    the claims of its folder."""
    alice = setup.alice_pair
    exclusive_folder = _add_node(db_session, setup, "partial-f", None, [alice])
    shared_folder = _add_node(db_session, setup, "partial-g", None, [alice])
    exclusive = _add_document(
        db_session, setup, "partial-a", [alice], exclusive_folder.id
    )
    shared = _add_document(
        db_session, setup, "partial-b", [alice, setup.bob_pair], shared_folder.id
    )
    setup.alice_answers({exclusive: AccessResult.REVOKED, shared: AccessResult.REVOKED})
    folder_ids = [exclusive_folder.id, shared_folder.id]
    setup.index.update.side_effect = [RuntimeError("index down"), None, None]

    personal_index_revoke_documents_task.apply(
        kwargs={
            "cc_pair_id": alice.id,
            "document_ids": [exclusive, shared],
            "tenant_id": TENANT_ID,
        }
    )

    for folder_id in folder_ids:
        assert alice.credential_id not in _claimants(db_session, folder_id)


def test_node_checks_respect_the_batch_size(db_session: Session, setup: Setup) -> None:
    alice = setup.alice_pair
    nodes = [
        _add_node(db_session, setup, f"batch-{i}", None, [alice]) for i in range(3)
    ]
    node_ids = [node.id for node in nodes]
    setup.alice_answers(
        {node.raw_node_id: AccessResult.GRANTED for node in nodes}, kind="node"
    )

    with patch.object(setup.fake, "recheck_batch_size", 2):
        result = personal_index_revoke_nodes_task.apply(
            kwargs={
                "cc_pair_id": alice.id,
                "hierarchy_node_ids": node_ids,
                "tenant_id": TENANT_ID,
            }
        )

    assert result.successful(), result.traceback
    sizes = [len(ids) for _token, kind, ids in setup.fake.calls if kind == "node"]
    assert sorted(sizes) == [1, 2]


def test_revoke_keeps_the_claim_of_a_page_the_pair_holds(
    db_session: Session, setup: Setup
) -> None:
    """A Confluence page whose node came after its document has no
    document_id link; the raw id still names the page document."""
    alice = setup.alice_pair
    page = _add_document(db_session, setup, "page", [alice])
    page_node = _add_node(db_session, setup, "page-node", None, [alice])
    page_node.raw_node_id = page
    page_node.source = DocumentSource.CONFLUENCE
    db_session.commit()
    child = _add_document(db_session, setup, "child", [alice], page_node.id)
    setup.alice_answers({child: AccessResult.REVOKED})

    _run_revoke_task(setup, [child])

    assert _claimants(db_session, page_node.id) == {alice.credential_id}


def test_exclusion_set_round_trip(setup: Setup) -> None:
    ids = [f"{setup.prefix}-x{index}" for index in range(3)]
    add_excluded_documents(TENANT_ID, setup.alice.id, ids)
    assert get_excluded_documents(TENANT_ID, setup.alice.id) == ids[::-1]
    assert get_excluded_documents(TENANT_ID, setup.bob.id) == []
    remove_excluded_documents(TENANT_ID, setup.alice.id, ids[:2])
    assert get_excluded_documents(TENANT_ID, setup.alice.id) == [ids[2]]


def test_a_spent_check_budget_keeps_the_claims(
    db_session: Session, setup: Setup
) -> None:
    """Celery time limits do not stop a thread: the task stops calling the
    source when its budget is spent, and an unchecked node counts as
    UNKNOWN."""
    alice = setup.alice_pair
    node = _add_node(db_session, setup, "budget", None, [alice])
    setup.alice_answers({node.raw_node_id: AccessResult.REVOKED}, kind="node")

    with patch(f"{_TASKS_MODULE}._SOURCE_CHECK_BUDGET_S", 0):
        result = personal_index_revoke_nodes_task.apply(
            kwargs={
                "cc_pair_id": alice.id,
                "hierarchy_node_ids": [node.id],
                "tenant_id": TENANT_ID,
            }
        )

    assert result.successful(), result.traceback
    assert not [call for call in setup.fake.calls if call[1] == "node"]
    assert _claimants(db_session, node.id) == {alice.credential_id}


def test_a_failed_hierarchy_cache_invalidation_is_tried_again_and_logged(
    db_session: Session, setup: Setup
) -> None:
    alice = setup.alice_pair
    node = _add_node(db_session, setup, "inval", None, [alice])
    node_id = node.id
    setup.alice_answers({node.raw_node_id: AccessResult.REVOKED}, kind="node")

    with patch(
        f"{_TASKS_MODULE}.invalidate_hierarchy_cache_for_source",
        side_effect=RuntimeError("redis down"),
    ) as invalidate:
        result = personal_index_revoke_nodes_task.apply(
            kwargs={
                "cc_pair_id": alice.id,
                "hierarchy_node_ids": [node_id],
                "tenant_id": TENANT_ID,
            }
        )

    assert result.successful(), result.traceback
    assert invalidate.call_count == 3
    assert not _node_exists(db_session, node_id)


def test_a_cleanup_that_unlinks_nothing_leaves_the_document_checkable(
    db_session: Session, setup: Setup
) -> None:
    """The cleanup stopped before it unlinked the document: Alice's pair
    still holds it, so it loses its keys and the next search checks it."""
    doc_id = _add_document(db_session, setup, "not-cleaned", [setup.alice_pair])
    _revoke_from_search(setup, [doc_id])
    setup.alice_answers({doc_id: AccessResult.REVOKED})

    with patch(f"{_TASKS_MODULE}.cleanup_documents_for_cc_pair", return_value=False):
        _run_revoke_task(setup, [doc_id])

    assert _holders(db_session, doc_id) == {setup.alice_pair.credential_id}
    _assert_keys_cleared(setup, [doc_id])


def test_a_revoked_page_loses_the_claim_on_its_own_node(
    db_session: Session, setup: Setup
) -> None:
    alice = setup.alice_pair
    page = _add_document(db_session, setup, "own-page", [alice])
    page_node = _add_node(db_session, setup, "own-page-node", None, [alice])
    page_node.document_id = page
    db_session.commit()
    page_node_id = page_node.id
    setup.alice_answers({page: AccessResult.REVOKED})

    _run_revoke_task(setup, [page])

    assert alice.credential_id not in _claimants(db_session, page_node_id)
