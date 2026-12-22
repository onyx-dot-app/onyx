"""The window before a user's first listing (stack B, F13), on Postgres and
Redis, with the fake re-check connector as the source. Until the user pair's
first successful listing, every document of the template's content pair is a
candidate for the user: the index query ORs the content pair in, and the
re-check asks the source with the user's connection token. REVOKED goes to
the exclusion set only."""

from collections.abc import Generator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.personal_index.check_target import CheckKind
from ee.onyx.personal_index.exclusion import exclusion_key, get_excluded_documents
from ee.onyx.personal_index.recheck.filters import (
    get_recheck_candidate_cc_pair_ids,
)
from ee.onyx.personal_index.recheck.run import run_personal_index_recheck
from ee.onyx.personal_index.recheck.selection import select_check_targets
from onyx.auth.users import get_anonymous_user
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import InputType
from onyx.connectors.personal_index.models import AccessResult
from onyx.context.search.models import (
    InferenceChunk,
    RecheckNotice,
    RecheckNoticeReason,
)
from onyx.context.search.preprocessing.access_filters import (
    build_access_filters_for_user,
)
from onyx.db.enums import AccessType, ConnectorCredentialPairStatus
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    Document,
    DocumentByConnectorCredentialPair,
    User,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    FakeRecheckConnector,
    connect_user,
    create_content_pair,
    create_oauth_integration,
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
    template: Connector
    admin: User
    alice: User
    bob: User
    content_pair: ConnectorCredentialPair
    alice_pair: ConnectorCredentialPair
    sent_tasks: list[dict[str, Any]]
    fake: type[FakeRecheckConnector]
    doc_ids: list[str]
    db_session: Session

    def doc(self, *pairs: ConnectorCredentialPair) -> str:
        doc_id = f"pi-rq13-{uuid4().hex[:8]}"
        self.db_session.add(
            Document(
                id=doc_id,
                semantic_id=doc_id,
                chunk_count=1,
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

    def candidates(self, user: User) -> list[int]:
        self.db_session.expire_all()
        return get_recheck_candidate_cc_pair_ids(user, self.db_session)


@pytest.fixture
def setup(
    db_session: Session,
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> Generator[Setup, None, None]:
    admin = make_test_user("pi_rq13_admin", is_admin=True)
    alice = make_test_user("pi_rq13_alice")
    bob = make_test_user("pi_rq13_bob")
    integration_id = create_oauth_integration(db_session).id
    sent_tasks: list[dict[str, Any]] = []
    doc_ids: list[str] = []
    template: Connector | None = None
    try:
        create_user_connection(
            db_session, integration_id, alice.id, access_token=user_token(alice.email)
        )
        template = create_template(db_session, integration_id, name="Team Notion")
        content_pair = create_content_pair(db_session, template, admin.id)
        alice_pair = connect_user(db_session, template, alice.id, alice.email)
        db_session.commit()
        with (
            fake_recheck_connector() as fake,
            patch(
                "ee.onyx.personal_index.revocation._send_revoke_task",
                side_effect=lambda _name, kwargs: sent_tasks.append(kwargs),
            ),
        ):
            yield Setup(
                template=template,
                admin=admin,
                alice=alice,
                bob=bob,
                content_pair=content_pair,
                alice_pair=alice_pair,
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


def _run(user: User, *doc_ids: str) -> list[str]:
    notices: list[RecheckNotice] = []
    kept = run_personal_index_recheck(
        [_chunk(doc_id) for doc_id in doc_ids], user, notices
    )
    return [chunk.document_id for chunk in kept]


def test_window_candidates_last_until_the_first_listing(setup: Setup) -> None:
    content = setup.content_pair.id
    assert setup.candidates(setup.alice) == [content]
    assert build_access_filters_for_user(
        setup.alice, setup.db_session
    ).recheck_candidate_cc_pair_ids == [content]

    # No user pair, the anonymous user: no window.
    assert setup.candidates(setup.bob) == []
    assert setup.candidates(get_anonymous_user()) == []

    # A user pair hidden from chat has no window.
    setup.alice_pair.hidden_from_chat = True
    setup.db_session.commit()
    assert setup.candidates(setup.alice) == []
    setup.alice_pair.hidden_from_chat = False

    # A content pair that is being deleted grants nothing.
    setup.content_pair.status = ConnectorCredentialPairStatus.DELETING
    setup.db_session.commit()
    assert setup.candidates(setup.alice) == []
    setup.content_pair.status = ConnectorCredentialPairStatus.ACTIVE

    # The first successful listing ends the window.
    setup.alice_pair.last_successful_index_time = datetime.now(timezone.utc)
    setup.db_session.commit()
    assert setup.candidates(setup.alice) == []


def test_window_documents_are_checked_with_the_users_token(setup: Setup) -> None:
    granted = setup.doc(setup.content_pair)
    revoked = setup.doc(setup.content_pair)
    token = user_token(setup.alice.email)
    setup.fake.set_access(
        token, {granted: AccessResult.GRANTED, revoked: AccessResult.REVOKED}
    )

    selection = select_check_targets(setup.db_session, setup.alice, [granted])
    assert selection.targets[granted].kind == CheckKind.CONTENT_WINDOW

    assert _run(setup.alice, granted, revoked) == [granted]
    assert [call[0] for call in setup.fake.calls] == [token]
    # REVOKED goes to the exclusion set only: no pair row, no revoke task.
    assert get_excluded_documents(TENANT_ID, setup.alice.id) == [revoked]
    assert setup.sent_tasks == []


def test_content_documents_drop_outside_the_window(setup: Setup) -> None:
    doc = setup.doc(setup.content_pair)
    setup.fake.set_access(user_token(setup.alice.email), {doc: AccessResult.GRANTED})
    setup.alice_pair.last_successful_index_time = datetime.now(timezone.utc)
    setup.db_session.commit()

    # The window ended after the index query (or the user never had one):
    # the content pair grants no one, so the document drops with no call.
    assert _run(setup.alice, doc) == []
    assert _run(setup.bob, doc) == []
    assert _run(get_anonymous_user(), doc) == []
    assert setup.fake.calls == []

    # After the listing, the user's own row grants it (USER_PAIR).
    setup.db_session.add(
        DocumentByConnectorCredentialPair(
            id=doc,
            connector_id=setup.alice_pair.connector_id,
            credential_id=setup.alice_pair.credential_id,
            has_been_indexed=True,
        )
    )
    setup.db_session.commit()
    assert _run(setup.alice, doc) == [doc]


def test_a_document_that_grants_the_user_nothing_drops_in_the_window(
    setup: Setup,
) -> None:
    """A stale index (the content pair dropped the document, or its pairs
    changed) can return a document through the window clause while its
    Postgres rows grant the user nothing. For a user in the window it drops
    with no source call. For a user with no window the index query decided
    (rule 3), as before."""
    connector = Connector(
        name=f"pi-rq13-private-{uuid4().hex[:8]}",
        source=DocumentSource.MOCK_CONNECTOR,
        input_type=InputType.POLL,
        connector_specific_config={},
    )
    setup.db_session.add(connector)
    setup.db_session.flush()
    credential = Credential(
        source=DocumentSource.MOCK_CONNECTOR, credential_json={}, admin_public=True
    )
    setup.db_session.add(credential)
    setup.db_session.flush()
    private_pair = ConnectorCredentialPair(
        connector_id=connector.id,
        credential_id=credential.id,
        name=connector.name,
        status=ConnectorCredentialPairStatus.ACTIVE,
        access_type=AccessType.PRIVATE,
        total_docs_indexed=0,
    )
    setup.db_session.add(private_pair)
    setup.db_session.commit()
    try:
        doc = setup.doc(private_pair)
        setup.fake.set_access(
            user_token(setup.alice.email), {doc: AccessResult.GRANTED}
        )

        assert setup.candidates(setup.alice) == [setup.content_pair.id]
        assert _run(setup.alice, doc) == []
        assert setup.fake.calls == []
        # Postgres decides, in a window or not.
        assert _run(setup.bob, doc) == []

        # The first listing ended before the re-check.
        setup.alice_pair.last_successful_index_time = datetime.now(timezone.utc)
        setup.db_session.commit()
        assert setup.candidates(setup.alice) == []
        assert _run(setup.alice, doc) == []
        assert setup.fake.calls == []
    finally:
        setup.db_session.rollback()
        setup.db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.connector_id == connector.id
            )
        )
        setup.db_session.execute(
            delete(ConnectorCredentialPair).where(
                ConnectorCredentialPair.id == private_pair.id
            )
        )
        setup.db_session.execute(
            delete(Credential).where(Credential.id == credential.id)
        )
        setup.db_session.execute(delete(Connector).where(Connector.id == connector.id))
        setup.db_session.commit()


def test_window_notices_come_from_the_window_state(setup: Setup) -> None:
    """A search with no window document and a search with window documents
    (one revoked, one granted) give the same notices: the notices do not
    tell whether a document the user cannot read matched the query."""
    granted = setup.doc(setup.content_pair)
    revoked = setup.doc(setup.content_pair)
    setup.fake.set_access(
        user_token(setup.alice.email),
        {granted: AccessResult.GRANTED, revoked: AccessResult.REVOKED},
    )

    def notices_for(*doc_ids: str) -> list[RecheckNotice]:
        notices: list[RecheckNotice] = []
        run_personal_index_recheck(
            [_chunk(doc_id) for doc_id in doc_ids], setup.alice, notices
        )
        return notices

    no_match = notices_for()
    matches = notices_for(granted, revoked)

    assert no_match == matches
    assert [(n.connector_id, n.reason, n.document_count) for n in no_match] == [
        (setup.template.id, RecheckNoticeReason.FIRST_LISTING, None)
    ]
    # Bob has no window: no notice.
    notices: list[RecheckNotice] = []
    run_personal_index_recheck([], setup.bob, notices)
    assert notices == []
