"""The search-time check of synced grants (SYNC_CHECK) on Postgres and Redis:
a document that a SYNC pair with search_time_check grants the user is kept only
when the source confirms with the user's own connection."""

from collections.abc import Generator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.background.celery.tasks.personal_index.tasks import (
    personal_index_revoke_sync_grant_task,
)
from ee.onyx.personal_index.exclusion import exclusion_key
from ee.onyx.personal_index.recheck.hierarchy import (
    hidden_node_document_ids,
    recheck_hierarchy_nodes,
)
from ee.onyx.personal_index.recheck.run import run_personal_index_recheck
from onyx.auth.users import get_anonymous_user
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import DocumentSource
from onyx.connectors.personal_index.models import AccessResult
from onyx.context.search.models import (
    BaseFilters,
    InferenceChunk,
    RecheckNotice,
    RecheckNoticeReason,
)
from onyx.db.enums import HierarchyNodeType
from onyx.db.models import (
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
    User,
)
from onyx.server.query_and_chat.models import AdminSearchRequest
from onyx.server.query_and_chat.query_backend import admin_search
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    FakeRecheckConnector,
    create_content_pair,
    create_oauth_integration,
    create_sync_pair,
    create_template,
    create_user_connection,
    delete_integration_rows,
    fake_recheck_connector,
    user_token,
)

TENANT_ID = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
_OLD = datetime.now(timezone.utc) - timedelta(days=1)


@dataclass
class Setup:
    integration_id: int
    checked: ConnectorCredentialPair
    unchecked: ConnectorCredentialPair
    alice: User
    bob: User
    fake: type[FakeRecheckConnector]
    sent_tasks: list[dict[str, Any]]
    doc_ids: list[str]
    db_session: Session

    def doc(
        self,
        *pairs: ConnectorCredentialPair,
        emails: list[str] | None = None,
        is_public: bool = False,
    ) -> str:
        doc_id = f"pi-rq-sync-{uuid4().hex[:8]}"
        self.db_session.add(
            Document(
                id=doc_id,
                semantic_id=doc_id,
                chunk_count=1,
                external_user_emails=(
                    emails if emails is not None else [self.alice.email, self.bob.email]
                ),
                is_public=is_public,
                last_modified=_OLD,
                last_synced=_OLD,
            )
        )
        self.db_session.flush()
        for pair in pairs:
            self.db_session.add(
                DocumentByConnectorCredentialPair(
                    id=doc_id,
                    connector_id=pair.connector_id,
                    credential_id=pair.credential_id,
                    has_been_indexed=True,
                )
            )
        self.db_session.commit()
        self.doc_ids.append(doc_id)
        return doc_id

    def alice_answers(self, results: dict[str, AccessResult]) -> None:
        self.fake.set_access(user_token(self.alice.email), results)

    def notice(self, reason: RecheckNoticeReason, count: int) -> RecheckNotice:
        connector = self.checked.connector
        return RecheckNotice(
            source=DocumentSource.MOCK_CONNECTOR,
            connector_id=connector.id,
            connector_name=connector.name,
            integration_id=self.integration_id,
            reason=reason,
            document_count=count,
        )


@pytest.fixture
def setup(
    db_session: Session,
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> Generator[Setup, None, None]:
    alice = make_test_user("pi_rq_sync_alice")
    # Bob has no connection on the integration.
    bob = make_test_user("pi_rq_sync_bob")
    integration_id = create_oauth_integration(db_session).id
    doc_ids: list[str] = []
    sent_tasks: list[dict[str, Any]] = []
    connector_ids: list[int] = []
    try:
        create_user_connection(
            db_session, integration_id, alice.id, access_token=user_token(alice.email)
        )
        checked = create_sync_pair(db_session, integration_id, name="Checked Drive")
        # Stays with the integration so delete_integration_rows removes it.
        unchecked = create_sync_pair(
            db_session, integration_id, search_time_check=False, name="Plain Drive"
        )
        db_session.commit()
        connector_ids = [checked.connector_id, unchecked.connector_id]
        with (
            fake_recheck_connector() as fake,
            patch(
                "ee.onyx.personal_index.revocation._send_revoke_task",
                side_effect=lambda _name, kwargs: sent_tasks.append(kwargs),
            ),
        ):
            yield Setup(
                integration_id=integration_id,
                checked=checked,
                unchecked=unchecked,
                alice=alice,
                bob=bob,
                fake=fake,
                sent_tasks=sent_tasks,
                doc_ids=doc_ids,
                db_session=db_session,
            )
    finally:
        db_session.rollback()
        cache = get_cache_backend(tenant_id=TENANT_ID)
        for connector_id in connector_ids:
            cache.delete_prefix(f"personal_index:recheck:{connector_id}:")
            cache.delete_prefix(f"personal_index:revoke_sync_pending:{connector_id}:")
        for user in (alice, bob):
            cache.delete(exclusion_key(user.id))
        db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.id.in_(doc_ids)
            )
        )
        db_session.execute(delete(Document).where(Document.id.in_(doc_ids)))
        db_session.commit()
        delete_integration_rows(db_session, integration_id)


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


def _run(user: User, *doc_ids: str) -> tuple[list[str], list[RecheckNotice]]:
    notices: list[RecheckNotice] = []
    kept = run_personal_index_recheck([_chunk(d) for d in doc_ids], user, notices)
    return [chunk.document_id for chunk in kept], notices


def _calls(setup: Setup) -> list[list[str]]:
    return [ids for _token, kind, ids in setup.fake.calls if kind == "document"]


def test_granted_is_kept_and_revoked_is_dropped_and_revoked(setup: Setup) -> None:
    granted = setup.doc(setup.checked)
    revoked = setup.doc(setup.checked)
    setup.alice_answers({granted: AccessResult.GRANTED, revoked: AccessResult.REVOKED})

    kept, notices = _run(setup.alice, granted, revoked)

    assert kept == [granted]
    assert notices == [setup.notice(RecheckNoticeReason.REVOKED, 1)]
    assert setup.sent_tasks == [
        {
            "connector_id": setup.checked.connector_id,
            "user_id": str(setup.alice.id),
            "document_ids": [revoked],
            "tenant_id": TENANT_ID,
        }
    ]


def test_admin_search_still_checks_a_synced_grant(setup: Setup) -> None:
    """Admin search hides personal documents, not the search-time check: a
    synced grant of a connector with the check is kept only when the source
    confirms."""
    granted = setup.doc(setup.checked)
    revoked = setup.doc(setup.checked)
    setup.alice_answers({granted: AccessResult.GRANTED, revoked: AccessResult.REVOKED})
    index = MagicMock()
    index.keyword_retrieval.return_value = [_chunk(granted), _chunk(revoked)]
    module = "onyx.server.query_and_chat.query_backend"
    with (
        patch(f"{module}.get_default_document_index", return_value=index),
        patch(f"{module}.get_current_search_settings"),
    ):
        result = admin_search(
            AdminSearchRequest(query="find it", filters=BaseFilters()),
            user=setup.alice,
            db_session=setup.db_session,
        )

    assert [doc.document_id for doc in result.documents] == [granted]


def test_a_document_that_a_pair_without_the_check_also_holds_is_not_checked(
    setup: Setup,
) -> None:
    doc = setup.doc(setup.checked, setup.unchecked)
    setup.alice_answers({doc: AccessResult.REVOKED})

    assert _run(setup.alice, doc) == ([doc], [])
    assert _calls(setup) == []


def test_a_user_with_no_connection_gets_nothing_and_a_connect_notice(
    setup: Setup,
) -> None:
    doc = setup.doc(setup.checked)

    assert _run(setup.bob, doc) == (
        [],
        [setup.notice(RecheckNoticeReason.NOT_CONNECTED, 1)],
    )
    assert _calls(setup) == []


def test_anonymous_user_drops_checked_synced_documents(setup: Setup) -> None:
    doc = setup.doc(setup.checked, emails=[], is_public=True)

    assert _run(get_anonymous_user(), doc) == ([], [])
    assert _calls(setup) == []


def test_stale_chunks_stay_hidden_after_the_exclusion_entry_goes(
    setup: Setup,
) -> None:
    """Security review: the revoke task removes Alice's email in Postgres,
    but the chunks keep it until the metadata sync writes the index. After
    the exclusion entry expires, the stale chunk must still drop."""
    doc = setup.doc(setup.checked)
    setup.alice_answers({doc: AccessResult.REVOKED})
    assert _run(setup.alice, doc)[0] == []
    result = personal_index_revoke_sync_grant_task.apply(kwargs=setup.sent_tasks[0])
    assert result.successful(), result.traceback
    setup.db_session.expire_all()
    document = setup.db_session.get(Document, doc)
    assert document is not None
    assert document.external_user_emails == [setup.bob.email]
    cache = get_cache_backend(tenant_id=TENANT_ID)
    cache.delete(exclusion_key(setup.alice.id))
    cache.delete_prefix(f"personal_index:recheck:{setup.checked.connector_id}:")
    setup.fake.calls.clear()

    # The index still returns the chunk with the old ACL.
    assert _run(setup.alice, doc) == ([], [])
    assert _calls(setup) == []


def test_hierarchy_checks_a_synced_document_instead_of_hiding_it(
    setup: Setup,
) -> None:
    granted = setup.doc(setup.checked)
    revoked = setup.doc(setup.checked)
    setup.alice_answers({granted: AccessResult.GRANTED, revoked: AccessResult.REVOKED})
    notices: list[RecheckNotice] = []

    hidden = hidden_node_document_ids(
        setup.db_session, setup.alice, 0, [granted, revoked], notices
    )

    assert hidden == {revoked}
    assert notices == [setup.notice(RecheckNoticeReason.REVOKED, 1)]


def test_a_synced_node_grant_through_checked_connectors_is_checked(
    setup: Setup,
) -> None:
    """Nodes get the same rule as documents: a node ACL synced only through
    connectors with search_time_check is a SYNC_CHECK target, shown only
    when the source confirms with the user's own connection. A claim of a
    connector without the check grants the node outright."""
    tag = uuid4().hex[:8]
    emails = [setup.alice.email, setup.bob.email]
    # A content pair on a template without the check: it grants no one, so
    # its claim does not make the synced ACL an outright grant.
    template = create_template(setup.db_session, setup.integration_id)
    content = create_content_pair(setup.db_session, template, setup.bob.id)
    setup.db_session.commit()
    nodes: dict[str, HierarchyNode] = {}
    for name, pairs in (
        ("granted", [setup.checked]),
        ("revoked", [setup.checked]),
        ("plain", [setup.checked, setup.unchecked]),
        ("viacontent", [setup.checked, content]),
        ("ungranted", [content]),
    ):
        node = HierarchyNode(
            raw_node_id=f"{name}-{tag}",
            display_name=f"{name} {tag}",
            source=DocumentSource.MOCK_CONNECTOR,
            node_type=HierarchyNodeType.FOLDER,
            external_user_emails=emails,
        )
        setup.db_session.add(node)
        setup.db_session.flush()
        for pair in pairs:
            setup.db_session.add(
                HierarchyNodeByConnectorCredentialPair(
                    hierarchy_node_id=node.id,
                    connector_id=pair.connector_id,
                    credential_id=pair.credential_id,
                )
            )
        nodes[name] = node
    setup.db_session.commit()
    setup.fake.set_access(
        user_token(setup.alice.email),
        {
            f"granted-{tag}": AccessResult.GRANTED,
            f"revoked-{tag}": AccessResult.REVOKED,
            f"viacontent-{tag}": AccessResult.REVOKED,
        },
        kind="node",
    )
    try:
        alice_kept, alice_notices = recheck_hierarchy_nodes(
            setup.db_session, setup.alice, list(nodes.values())
        )
        bob_kept, bob_notices = recheck_hierarchy_nodes(
            setup.db_session, setup.bob, list(nodes.values())
        )

        assert [node.raw_node_id for node in alice_kept] == [
            f"granted-{tag}",
            f"plain-{tag}",
        ]
        assert alice_notices == [setup.notice(RecheckNoticeReason.REVOKED, 2)]
        # The ungranted node is hidden with no call and no notice.
        assert sorted(
            raw_id
            for _token, kind, ids in setup.fake.calls
            if kind == "node"
            for raw_id in ids
        ) == [f"granted-{tag}", f"revoked-{tag}", f"viacontent-{tag}"]
        assert [node.raw_node_id for node in bob_kept] == [f"plain-{tag}"]
        assert bob_notices == [setup.notice(RecheckNoticeReason.NOT_CONNECTED, 3)]
    finally:
        setup.db_session.rollback()
        node_ids = [node.id for node in nodes.values()]
        get_cache_backend(tenant_id=TENANT_ID).delete_prefix(
            f"personal_index:recheck_node:{setup.checked.connector_id}:"
        )
        setup.db_session.execute(
            delete(HierarchyNodeByConnectorCredentialPair).where(
                HierarchyNodeByConnectorCredentialPair.hierarchy_node_id.in_(node_ids)
            )
        )
        setup.db_session.execute(
            delete(HierarchyNode).where(HierarchyNode.id.in_(node_ids))
        )
        setup.db_session.commit()
