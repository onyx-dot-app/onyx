"""The personal index retrieval re-check on Postgres and Redis, with the fake
re-check connector as the source. The re-check and the token source open their
own sessions, so the rows are committed and deleted at the end, with the
cache keys the tests wrote."""

import time
from collections.abc import Generator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.personal_index.check_target import CheckKind
from ee.onyx.personal_index.exclusion import exclusion_key, get_excluded_documents
from ee.onyx.personal_index.recheck.filters import (
    get_excluded_document_ids_for_search,
)
from ee.onyx.personal_index.recheck.run import (
    recheck_document_ids,
    run_personal_index_recheck,
)
from ee.onyx.personal_index.recheck.selection import select_check_targets
from ee.onyx.personal_index.revocation import revoke_pending_key
from onyx.access.access import user_can_access_chat_file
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
from onyx.db.enums import AccessType, ConnectorCredentialPairStatus
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
    PublicExternalUserGroup,
    User,
)
from onyx.db.postgres_tool_models import DocumentScope
from onyx.server.query_and_chat.models import AdminSearchRequest
from onyx.server.query_and_chat.query_backend import admin_search
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.postgres import (
    postgres_tool as postgres_tool_module,
)
from onyx.tools.tool_implementations.postgres.models import (
    PostgresQueryArgs,
    PostgresToolTable,
)
from onyx.tools.tool_implementations.postgres.postgres_tool import PostgresTool
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)
from tests.external_dependency_unit.personal_index.pi_fixtures import (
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
_QUERY_BACKEND = "onyx.server.query_and_chat.query_backend"
_OLD = datetime.now(timezone.utc) - timedelta(days=1)


@dataclass
class Setup:
    template: Connector
    alice: User
    bob: User
    alice_pair: ConnectorCredentialPair
    bob_pair: ConnectorCredentialPair
    public_pair: ConnectorCredentialPair
    sent_tasks: list[dict[str, Any]]
    fake: type[FakeRecheckConnector]
    doc_ids: list[str]
    db_session: Session

    def doc(self, *pairs: ConnectorCredentialPair) -> str:
        """A committed document that these pairs hold."""
        return _new_doc(self, pairs)


def _new_doc(setup: Setup, pairs: tuple[ConnectorCredentialPair, ...]) -> str:
    doc_id = f"pi-rq-{uuid4().hex[:8]}"
    setup.db_session.add(
        Document(
            id=doc_id,
            semantic_id=doc_id,
            chunk_count=1,
            last_modified=_OLD,
            last_synced=_OLD,
        )
    )
    setup.db_session.flush()
    for pair in pairs:
        setup.db_session.add(
            DocumentByConnectorCredentialPair(
                id=doc_id,
                connector_id=pair.connector_id,
                credential_id=pair.credential_id,
                has_been_indexed=True,
            )
        )
    setup.db_session.commit()
    setup.doc_ids.append(doc_id)
    return doc_id


def _chunk(
    doc_id: str, source: DocumentSource = DocumentSource.MOCK_CONNECTOR
) -> InferenceChunk:
    return InferenceChunk(
        document_id=doc_id,
        chunk_id=0,
        content=f"{doc_id} content",
        source_type=source,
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


def _ids(chunks: list[InferenceChunk]) -> list[str]:
    return [chunk.document_id for chunk in chunks]


@pytest.fixture
def setup(
    db_session: Session,
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> Generator[Setup, None, None]:
    alice = make_test_user("pi_rq_alice")
    bob = make_test_user("pi_rq_bob")
    integration_id = create_oauth_integration(db_session).id
    public_pair = make_cc_pair(db_session)
    sent_tasks: list[dict[str, Any]] = []
    doc_ids: list[str] = []
    template: Connector | None = None
    user_pair_ids: list[int] = []
    try:
        create_user_connection(
            db_session,
            integration_id,
            alice.id,
            access_token=user_token(alice.email),
        )
        template = create_template(db_session, integration_id, name="Team Drive")
        alice_pair = connect_user(db_session, template, alice.id, alice.email)
        # Bob has no connection: his credential is unlinked (Reconnect).
        bob_pair = connect_user(db_session, template, bob.id, bob.email)
        db_session.commit()
        user_pair_ids = [alice_pair.id, bob_pair.id]
        with (
            fake_recheck_connector() as fake,
            patch(
                "ee.onyx.personal_index.revocation._send_revoke_task",
                side_effect=lambda _name, kwargs: sent_tasks.append(kwargs),
            ),
        ):
            yield Setup(
                template=template,
                alice=alice,
                bob=bob,
                alice_pair=alice_pair,
                bob_pair=bob_pair,
                public_pair=public_pair,
                sent_tasks=sent_tasks,
                fake=fake,
                doc_ids=doc_ids,
                db_session=db_session,
            )
    finally:
        db_session.rollback()
        cache = get_cache_backend(tenant_id=TENANT_ID)
        if template is not None:
            cache.delete_prefix(f"personal_index:recheck:{template.id}:")
        for user in (alice, bob):
            cache.delete(exclusion_key(user.id))
        for doc_id in doc_ids:
            for pair_id in user_pair_ids:
                cache.delete(revoke_pending_key(pair_id, doc_id))
        db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.id.in_(doc_ids)
            )
        )
        db_session.execute(delete(Document).where(Document.id.in_(doc_ids)))
        db_session.commit()
        cleanup_cc_pair(db_session, public_pair)
        delete_integration_rows(db_session, integration_id)


def _run(user: User, *doc_ids: str) -> tuple[list[str], list[RecheckNotice]]:
    notices: list[RecheckNotice] = []
    kept = run_personal_index_recheck(
        [_chunk(doc_id) for doc_id in doc_ids], user, notices
    )
    return _ids(kept), notices


def _document_calls(setup: Setup) -> list[list[str]]:
    return [ids for _token, kind, ids in setup.fake.calls if kind == "document"]


def _notice(setup: Setup, reason: RecheckNoticeReason, count: int) -> RecheckNotice:
    return RecheckNotice(
        source=DocumentSource.MOCK_CONNECTOR,
        connector_id=setup.template.id,
        connector_name=setup.template.name,
        integration_id=setup.template.integration_id or 0,
        reason=reason,
        document_count=count,
    )


def test_granted_is_kept_and_cached(setup: Setup) -> None:
    doc = setup.doc(setup.alice_pair)
    setup.fake.set_access(user_token(setup.alice.email), {doc: AccessResult.GRANTED})

    assert _run(setup.alice, doc) == ([doc], [])
    assert _run(setup.alice, doc) == ([doc], [])
    assert _document_calls(setup) == [[doc]]


def test_revoked_is_dropped_excluded_and_handed_to_the_revoke_task(
    setup: Setup,
) -> None:
    revoked = setup.doc(setup.alice_pair)
    granted = setup.doc(setup.alice_pair)
    setup.fake.set_access(
        user_token(setup.alice.email),
        {revoked: AccessResult.REVOKED, granted: AccessResult.GRANTED},
    )

    kept, notices = _run(setup.alice, revoked, granted)

    assert kept == [granted]
    assert notices == [_notice(setup, RecheckNoticeReason.REVOKED, 1)]
    assert setup.sent_tasks == [
        {
            "cc_pair_id": setup.alice_pair.id,
            "document_ids": [revoked],
            "tenant_id": TENANT_ID,
        }
    ]
    assert get_excluded_documents(TENANT_ID, setup.alice.id) == [revoked]
    assert get_excluded_document_ids_for_search(setup.alice) == [revoked]
    assert get_excluded_document_ids_for_search(setup.bob) is None

    # The cached REVOKED drops it again with no call and no second task.
    assert _run(setup.alice, revoked) == (
        [],
        [_notice(setup, RecheckNoticeReason.REVOKED, 1)],
    )
    assert len(_document_calls(setup)) == 1
    assert len(setup.sent_tasks) == 1


def test_unknown_is_dropped_and_not_cached(setup: Setup) -> None:
    doc = setup.doc(setup.alice_pair)

    for _ in range(2):
        assert _run(setup.alice, doc) == (
            [],
            [_notice(setup, RecheckNoticeReason.UNKNOWN, 1)],
        )
    assert _document_calls(setup) == [[doc], [doc]]
    assert setup.sent_tasks == []
    assert get_excluded_documents(TENANT_ID, setup.alice.id) == []


def test_past_the_budget_is_unknown(setup: Setup) -> None:
    doc = setup.doc(setup.alice_pair)
    setup.fake.set_access(user_token(setup.alice.email), {doc: AccessResult.GRANTED})
    setup.fake.delay_s = 1.0

    with patch("ee.onyx.personal_index.recheck.run.RECHECK_BUDGET_S", 0.2):
        start = time.monotonic()
        result = _run(setup.alice, doc)
        elapsed = time.monotonic() - start

    assert result == ([], [_notice(setup, RecheckNoticeReason.UNKNOWN, 1)])
    assert elapsed < 0.9


def test_credential_error_drops_the_pairs_documents(setup: Setup) -> None:
    alice_doc = setup.doc(setup.alice_pair)
    setup.fake.set_access(
        user_token(setup.alice.email),
        {alice_doc: AccessResult.GRANTED},
        auth_error=True,
    )
    bob_docs = [setup.doc(setup.bob_pair), setup.doc(setup.bob_pair)]

    assert _run(setup.alice, alice_doc) == (
        [],
        [_notice(setup, RecheckNoticeReason.CREDENTIAL_ERROR, 1)],
    )
    # Bob's credential has no connection: the token source refuses before
    # any source call.
    assert _run(setup.bob, *bob_docs) == (
        [],
        [_notice(setup, RecheckNoticeReason.CREDENTIAL_ERROR, 2)],
    )
    assert setup.sent_tasks == []


def test_hidden_from_chat_drops_with_no_call(setup: Setup) -> None:
    doc = setup.doc(setup.alice_pair)
    setup.alice_pair.hidden_from_chat = True
    setup.db_session.commit()

    assert _run(setup.alice, doc) == ([], [])
    assert setup.fake.calls == []


def test_own_deleting_pair_drops_with_no_call(setup: Setup) -> None:
    """Fail closed: a DELETING pair grants nothing, but its chunks still carry
    the user's access until the deletion writes the index."""
    doc = setup.doc(setup.alice_pair)
    setup.alice_pair.status = ConnectorCredentialPairStatus.DELETING
    setup.db_session.commit()

    assert _run(setup.alice, doc) == ([], [])
    assert setup.fake.calls == []


def test_a_public_grant_skips_the_check(setup: Setup) -> None:
    doc = setup.doc(setup.alice_pair, setup.public_pair)

    assert _run(setup.alice, doc) == ([doc], [])
    assert setup.fake.calls == []


def test_another_users_documents_drop_with_no_call(setup: Setup) -> None:
    """Only Alice's user pair holds the document: for Bob it drops with no
    call, whatever the index returned."""
    alice_doc = setup.doc(setup.alice_pair)

    selection = select_check_targets(setup.db_session, setup.bob, [alice_doc])

    assert selection.targets == {}
    assert selection.ungranted == {alice_doc}
    assert _run(setup.bob, alice_doc) == ([], [])
    assert setup.fake.calls == []
    own = select_check_targets(setup.db_session, setup.alice, [alice_doc])
    assert own.targets[alice_doc].kind == CheckKind.USER_PAIR
    assert own.targets[alice_doc].cc_pair_id == setup.alice_pair.id


def _sync_pair(setup: Setup, source: DocumentSource) -> ConnectorCredentialPair:
    pair = make_cc_pair(setup.db_session, source)
    pair.access_type = AccessType.SYNC
    setup.db_session.commit()
    return pair


def test_a_censoring_only_sync_document_is_granted(setup: Setup) -> None:
    """Salesforce has no document permission sync: the index opens its
    synced documents and the censor decides, before the re-check runs."""
    pair = _sync_pair(setup, DocumentSource.SALESFORCE)
    try:
        doc = setup.doc(pair)

        selection = select_check_targets(setup.db_session, setup.bob, [doc])

        assert selection.ungranted == set()
        assert selection.targets == {}
    finally:
        setup.db_session.rollback()
        setup.db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.connector_id == pair.connector_id
            )
        )
        setup.db_session.commit()
        cleanup_cc_pair(setup.db_session, pair)


def test_a_public_external_group_grants_every_user(setup: Setup) -> None:
    pair = _sync_pair(setup, DocumentSource.GOOGLE_DRIVE)
    group_id = f"pi_rq_pub_{uuid4().hex[:8]}"
    try:
        doc = setup.doc(pair)
        document = setup.db_session.get(Document, doc)
        assert document is not None
        document.external_user_group_ids = [group_id]
        setup.db_session.add(
            PublicExternalUserGroup(external_user_group_id=group_id, cc_pair_id=pair.id)
        )
        setup.db_session.commit()

        for user in (setup.bob, get_anonymous_user()):
            selection = select_check_targets(setup.db_session, user, [doc])
            assert selection.ungranted == set()
            assert selection.targets == {}
        assert _run(setup.bob, doc) == ([doc], [])
    finally:
        setup.db_session.rollback()
        setup.db_session.execute(
            delete(PublicExternalUserGroup).where(
                PublicExternalUserGroup.external_user_group_id == group_id
            )
        )
        setup.db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.connector_id == pair.connector_id
            )
        )
        setup.db_session.commit()
        cleanup_cc_pair(setup.db_session, pair)


def test_anonymous_user_gets_no_target_and_no_call(setup: Setup) -> None:
    alice_doc = setup.doc(setup.alice_pair)
    public_doc = setup.doc(setup.public_pair)
    anonymous = get_anonymous_user()

    selection = select_check_targets(
        setup.db_session, anonymous, [alice_doc, public_doc]
    )
    assert selection.targets == {}
    assert selection.ungranted == {alice_doc}
    assert _run(anonymous, alice_doc, public_doc) == ([public_doc], [])
    assert get_excluded_document_ids_for_search(anonymous) is None
    assert setup.fake.calls == []


def test_a_revoked_users_stale_chunk_drops_after_the_exclusion_ends(
    setup: Setup,
) -> None:
    """The revoke task removed Alice's row from a document that Bob's user
    pair also holds, and her exclusion entry expired. The index still
    returns the chunk with her old access: it drops with no call."""
    shared = setup.doc(setup.bob_pair)
    get_cache_backend(tenant_id=TENANT_ID).delete(exclusion_key(setup.alice.id))
    assert get_excluded_documents(TENANT_ID, setup.alice.id) == []

    assert _run(setup.alice, shared) == ([], [])
    assert setup.fake.calls == []
    assert setup.sent_tasks == []
    # A grant in Postgres keeps it.
    with_public = setup.doc(setup.bob_pair, setup.public_pair)
    assert _run(setup.alice, with_public) == ([with_public], [])


def test_a_standard_held_document_drops_after_the_user_pair_row_is_gone(
    setup: Setup,
) -> None:
    """A private standard pair that grants Alice nothing also holds the
    document. Her user pair row is gone, the exclusion entry too, and the
    index still has her access on the chunk: Postgres decides, it drops."""
    private_pair = make_cc_pair(setup.db_session)
    try:
        private_pair.access_type = AccessType.PRIVATE
        setup.db_session.commit()
        doc = setup.doc(private_pair)
        assert get_excluded_documents(TENANT_ID, setup.alice.id) == []

        assert _run(setup.alice, doc) == ([], [])
        assert setup.fake.calls == []
    finally:
        setup.db_session.rollback()
        setup.db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.connector_id
                == private_pair.connector_id
            )
        )
        setup.db_session.commit()
        cleanup_cc_pair(setup.db_session, private_pair)


def test_admin_search_hides_personal_documents(setup: Setup) -> None:
    """Admin search leaves out each document that only user pairs hold,
    even the admin's own and a GRANTED one, with no source call. A document
    that a standard pair also holds stays, and so does one that only a
    standard pair holds."""
    own = setup.doc(setup.alice_pair)
    others = setup.doc(setup.bob_pair)
    shared = setup.doc(setup.alice_pair, setup.public_pair)
    standard = setup.doc(setup.public_pair)
    setup.fake.set_access(user_token(setup.alice.email), {own: AccessResult.GRANTED})
    index = MagicMock()
    index.keyword_retrieval.return_value = [
        _chunk(doc_id) for doc_id in (own, others, shared, standard)
    ]
    with (
        patch(f"{_QUERY_BACKEND}.get_default_document_index", return_value=index),
        patch(f"{_QUERY_BACKEND}.get_current_search_settings"),
    ):
        result = admin_search(
            AdminSearchRequest(query="find it", filters=BaseFilters()),
            user=setup.alice,
            db_session=setup.db_session,
        )

    assert [doc.document_id for doc in result.documents] == [shared, standard]
    assert setup.fake.calls == []


def test_a_document_that_no_pair_holds_drops(setup: Setup) -> None:
    """Fail closed: the document row stays, its last pair row is gone (a
    cleanup that ran out of retries), and its chunks are still in the index.
    A user file has no pair row by design and stays."""
    orphan = setup.doc()
    user_file_id = str(uuid4())
    chunks = [_chunk(orphan), _chunk(user_file_id, DocumentSource.USER_FILE)]
    notices: list[RecheckNotice] = []

    kept = run_personal_index_recheck(chunks, setup.alice, notices)

    assert _ids(kept) == [user_file_id]
    assert notices == []
    assert setup.fake.calls == []


def test_recheck_document_ids_for_node_document_lists(setup: Setup) -> None:
    """The entry point that hierarchy (F8) calls on a page of node documents
    applies the same rules as the chunk path."""
    granted = setup.doc(setup.alice_pair)
    revoked = setup.doc(setup.alice_pair)
    public = setup.doc(setup.alice_pair, setup.public_pair)
    orphan = setup.doc()
    setup.fake.set_access(
        user_token(setup.alice.email),
        {granted: AccessResult.GRANTED, revoked: AccessResult.REVOKED},
    )
    notices: list[RecheckNotice] = []

    kept = recheck_document_ids(
        setup.alice, [granted, revoked, public, orphan], notices
    )

    assert kept == {granted, public}
    assert notices == [_notice(setup, RecheckNoticeReason.REVOKED, 1)]
    assert get_excluded_documents(TENANT_ID, setup.alice.id) == [revoked]
    assert [task["document_ids"] for task in setup.sent_tasks] == [[revoked]]


def _stored_file(setup: Setup, doc_id: str) -> str:
    """Give the document a stored file, as a connector that keeps the
    original file does."""
    file_id = f"pi-rq-file-{uuid4().hex[:8]}"
    setup.db_session.get_one(Document, doc_id).file_id = file_id
    setup.db_session.commit()
    return file_id


@pytest.mark.parametrize(
    ("result", "served"),
    [
        (AccessResult.GRANTED, True),
        (AccessResult.REVOKED, False),
        (AccessResult.UNKNOWN, False),
    ],
)
def test_a_stored_file_of_a_user_pair_document_needs_the_check(
    setup: Setup, result: AccessResult, served: bool
) -> None:
    """The file routes serve a document's stored file by the same re-check
    as search: only GRANTED serves it."""
    doc = setup.doc(setup.alice_pair)
    file_id = _stored_file(setup, doc)
    setup.fake.set_access(user_token(setup.alice.email), {doc: result})

    assert user_can_access_chat_file(file_id, setup.alice, setup.db_session) is served
    assert _document_calls(setup) == [[doc]]


def test_a_stored_file_with_a_credential_error_is_refused(setup: Setup) -> None:
    # Bob has no connection: the check is a credential error.
    file_id = _stored_file(setup, setup.doc(setup.bob_pair))

    assert not user_can_access_chat_file(file_id, setup.bob, setup.db_session)


def test_a_stored_file_of_a_public_document_needs_no_check(setup: Setup) -> None:
    file_id = _stored_file(setup, setup.doc(setup.public_pair))

    assert user_can_access_chat_file(file_id, setup.alice, setup.db_session)
    assert _document_calls(setup) == []


def _postgres_tool_count(setup: Setup, *doc_ids: str, **kwargs: Any) -> str:
    return (
        PostgresTool(user=setup.alice, scope=DocumentScope())
        ._execute_document(
            setup.db_session,
            PostgresQueryArgs(
                table=PostgresToolTable.DOCUMENT,
                title_contains=list(doc_ids),
                count=True,
                **kwargs,
            ),
            "documents",
            ToolContext(),
            0,
        )
        .content
    )


def test_postgres_tool_count_leaves_out_a_revoked_document(setup: Setup) -> None:
    """The count adds the documents that need the check only when the source
    confirms them, as the listing shows them."""
    revoked = setup.doc(setup.alice_pair)
    granted = setup.doc(setup.alice_pair)
    public = setup.doc(setup.public_pair)
    setup.fake.set_access(
        user_token(setup.alice.email),
        {revoked: AccessResult.REVOKED, granted: AccessResult.GRANTED},
    )

    assert _postgres_tool_count(setup, revoked, granted, public).startswith(
        "2 matching documents"
    )
    assert sorted(_document_calls(setup)[0]) == sorted([revoked, granted])


def test_postgres_tool_count_past_the_check_limit_is_a_lower_bound(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(postgres_tool_module, "_COUNT_RECHECK_LIMIT", 1)
    first, second = sorted([setup.doc(setup.alice_pair), setup.doc(setup.alice_pair)])
    public = setup.doc(setup.public_pair)
    setup.fake.set_access(
        user_token(setup.alice.email),
        {first: AccessResult.GRANTED, second: AccessResult.GRANTED},
    )

    assert _postgres_tool_count(setup, first, second, public).startswith(
        "At least 2 matching documents."
    )
    assert _document_calls(setup) == [[first]]
