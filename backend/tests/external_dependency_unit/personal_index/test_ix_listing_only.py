"""Listing-only user pairs (F12): a user pair on a template with a content
pair runs only the slim listing with the user's token, adds its rows for the
documents the content pair indexed, and never downloads. It lists again on
the template's relist_freq, after the content pair's first index. Postgres,
Redis and the file store."""

from collections.abc import Generator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docprocessing.utils import should_index
from onyx.background.celery.tasks.pruning.tasks import has_scheduled_prune
from onyx.background.indexing import run_docfetching
from onyx.background.indexing.run_docfetching import (
    add_rows_for_listed_documents,
    connector_document_extraction,
)
from onyx.configs.constants import OnyxCeleryTask
from onyx.connectors.exceptions import CredentialExpiredError
from onyx.connectors.interfaces import BaseConnector
from onyx.connectors.models import (
    ConnectorCheckpoint,
    ConnectorFailure,
    EntityFailure,
    SlimDocumentStub,
)
from onyx.db.connector import mark_ccpair_with_indexing_trigger
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    IndexingMode,
    IndexingStatus,
    IndexModelStatus,
)
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
    IndexAttempt,
    IndexAttemptError,
    User,
)
from onyx.db.search_settings import get_current_search_settings
from onyx.file_store.document_batch_storage import get_document_batch_storage
from onyx.redis.redis_docprocessing import RedisDocprocessing
from onyx.redis.redis_pool import get_redis_client
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    FakeListingRecheckConnector,
    FakeRecheckConnector,
    StaticTokenSource,
    connect_user,
    create_content_pair,
    create_oauth_integration,
    create_template,
    create_user_connection,
    delete_integration_rows,
    fake_listing_connector,
    user_token,
)

_OLD = datetime(2026, 1, 1, tzinfo=timezone.utc)
_INDEXED_AT = datetime(2026, 6, 1, tzinfo=timezone.utc)


@dataclass
class Setup:
    integration_id: int
    template: Connector
    admin: User
    alice: User
    content_pair: ConnectorCredentialPair
    alice_pair: ConnectorCredentialPair
    other_pair: ConnectorCredentialPair
    fake: type[FakeListingRecheckConnector]
    prefix: str
    search_settings_id: int
    attempt_ids: list[int]
    db_session: Session

    def doc(
        self,
        name: str,
        holders: list[tuple[ConnectorCredentialPair, bool]],
        chunk_count: int | None = 1,
    ) -> str:
        """A committed document; ``holders`` are (pair, has_been_indexed)."""
        doc_id = f"{self.prefix}-{name}"
        self.db_session.add(
            Document(
                id=doc_id,
                semantic_id=doc_id,
                chunk_count=chunk_count,
                doc_updated_at=_INDEXED_AT,
                last_modified=_OLD,
                last_synced=_OLD,
            )
        )
        self.db_session.flush()
        for pair, indexed in holders:
            self.db_session.add(
                DocumentByConnectorCredentialPair(
                    id=doc_id,
                    connector_id=pair.connector_id,
                    credential_id=pair.credential_id,
                    has_been_indexed=indexed,
                )
            )
        self.db_session.commit()
        return doc_id

    def holders(self, doc_id: str) -> dict[int, bool]:
        self.db_session.expire_all()
        return dict(
            self.db_session.execute(
                select(
                    DocumentByConnectorCredentialPair.credential_id,
                    DocumentByConnectorCredentialPair.has_been_indexed,
                ).where(DocumentByConnectorCredentialPair.id == doc_id)
            )
            .tuples()
            .all()
        )

    def attempt(
        self, pair: ConnectorCredentialPair | None = None, **fields: Any
    ) -> IndexAttempt:
        fields.setdefault("status", IndexingStatus.NOT_STARTED)
        attempt = IndexAttempt(
            connector_credential_pair_id=(pair or self.alice_pair).id,
            search_settings_id=self.search_settings_id,
            celery_task_id=f"task_{uuid4().hex[:8]}",
            from_beginning=False,
            **fields,
        )
        self.db_session.add(attempt)
        self.db_session.commit()
        self.attempt_ids.append(attempt.id)
        return attempt


@pytest.fixture
def setup(
    db_session: Session,
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> Generator[Setup, None, None]:
    admin = make_test_user("pi_ix12_admin", is_admin=True)
    alice = make_test_user("pi_ix12_alice")
    integration_id = create_oauth_integration(db_session).id
    other_pair = make_cc_pair(db_session)
    prefix = f"pi-ix12-{uuid4().hex[:8]}"
    attempt_ids: list[int] = []
    alice_pair_id: int | None = None
    try:
        create_user_connection(
            db_session, integration_id, alice.id, access_token=user_token(alice.email)
        )
        template = create_template(db_session, integration_id)
        content_pair = create_content_pair(db_session, template, admin.id)
        content_pair.last_successful_index_time = _INDEXED_AT
        alice_pair = connect_user(
            db_session,
            template,
            alice.id,
            alice.email,
            status=ConnectorCredentialPairStatus.ACTIVE,
        )
        db_session.commit()
        alice_pair_id = alice_pair.id
        with fake_listing_connector() as fake:
            yield Setup(
                integration_id=integration_id,
                template=template,
                admin=admin,
                alice=alice,
                content_pair=content_pair,
                alice_pair=alice_pair,
                other_pair=other_pair,
                fake=fake,
                prefix=prefix,
                search_settings_id=get_current_search_settings(db_session).id,
                attempt_ids=attempt_ids,
                db_session=db_session,
            )
    finally:
        db_session.rollback()
        for attempt_id in attempt_ids:
            RedisDocprocessing(attempt_id, get_redis_client()).cleanup()
            if alice_pair_id is not None:
                get_document_batch_storage(
                    alice_pair_id, attempt_id, is_backfill=False
                ).cleanup_all_batches()
        db_session.execute(
            delete(IndexAttemptError).where(
                IndexAttemptError.index_attempt_id.in_(attempt_ids)
            )
        )
        db_session.execute(delete(IndexAttempt).where(IndexAttempt.id.in_(attempt_ids)))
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
        db_session.commit()
        delete_integration_rows(db_session, integration_id)
        cleanup_cc_pair(db_session, other_pair)


def _stub(doc_id: str, updated_at: datetime | None = None) -> SlimDocumentStub:
    return SlimDocumentStub(
        id=doc_id, doc_updated_at=updated_at or datetime.now(timezone.utc)
    )


def test_listed_documents_get_rows_only_when_the_content_pair_indexed_them(
    setup: Setup,
) -> None:
    content = setup.content_pair
    indexed = setup.doc("indexed", [(content, True)])
    not_yet = setup.doc("not-yet", [(content, False)])
    other_connector = setup.doc("other", [(setup.other_pair, True)])
    no_chunks = setup.doc("no-chunks", [(content, True)], chunk_count=None)
    unknown = f"{setup.prefix}-unknown"

    # The listed modified time differs from the stored one: the version is
    # not compared, the user pair never downloads.
    matched = add_rows_for_listed_documents(
        [
            _stub(indexed),
            _stub(not_yet),
            _stub(other_connector),
            _stub(no_chunks),
            _stub(unknown),
        ],
        setup.alice_pair.connector_id,
        setup.alice_pair.credential_id,
        cc_pair_id=setup.alice_pair.id,
        index_attempt_id=0,
    )

    alice = setup.alice_pair.credential_id
    assert matched == {indexed}
    assert setup.holders(indexed) == {content.credential_id: True, alice: True}
    for doc_id in (not_yet, other_connector, no_chunks):
        assert alice not in setup.holders(doc_id)
    assert setup.db_session.get(Document, unknown) is None
    refreshed = setup.db_session.get(Document, indexed)
    assert refreshed is not None
    assert refreshed.last_modified is not None
    assert refreshed.last_modified > _OLD

    # A second listing finds nothing to add.
    assert (
        add_rows_for_listed_documents(
            [_stub(indexed)],
            setup.alice_pair.connector_id,
            setup.alice_pair.credential_id,
            cc_pair_id=setup.alice_pair.id,
            index_attempt_id=0,
        )
        == set()
    )


def _extract(setup: Setup, connector: BaseConnector) -> MagicMock:
    attempt = setup.attempt(status=IndexingStatus.IN_PROGRESS)
    runner = MagicMock()
    runner.connector = connector
    runner.include_permissions = False
    # The fetch path, which a listing-only attempt must not take: one run
    # that yields nothing.
    runner.run.side_effect = lambda _checkpoint: iter(
        [(None, None, None, ConnectorCheckpoint(has_more=False))]
    )
    app = MagicMock()
    with (
        patch.object(run_docfetching, "_get_connector_runner", return_value=runner),
        patch.object(run_docfetching, "MemoryTracer"),
    ):
        connector_document_extraction(
            app=app,
            index_attempt_id=attempt.id,
            cc_pair_id=setup.alice_pair.id,
            search_settings_id=setup.search_settings_id,
            tenant_id=get_current_tenant_id(),
            callback=None,
        )
    return app


def test_listing_only_attempt_adds_rows_and_downloads_nothing(setup: Setup) -> None:
    content = setup.content_pair
    indexed = setup.doc("indexed", [(content, True)])
    unknown = f"{setup.prefix}-unknown"
    token = user_token(setup.alice.email)
    setup.fake.set_listing(token, [_stub(indexed), _stub(unknown)])
    connector = FakeListingRecheckConnector()
    connector.set_integration_token_source(
        StaticTokenSource(setup.integration_id, token)
    )

    app = _extract(setup, connector)

    assert setup.fake.listing_calls == [token]
    assert setup.holders(indexed)[setup.alice_pair.credential_id] is True
    assert setup.db_session.get(Document, unknown) is None
    app.send_task.assert_not_called()
    attempt = setup.db_session.get(IndexAttempt, setup.attempt_ids[-1])
    assert attempt is not None
    assert attempt.total_batches == 0
    assert attempt.stub_batches_stored == 0
    assert attempt.uses_conversion_stage is True
    assert (attempt.stubs_listed, attempt.stubs_skipped) == (2, 2)


def test_listing_only_attempt_after_a_success_lists_the_full_window(
    setup: Setup,
) -> None:
    """A new share does not change a file's modified time, so a listing-only
    attempt lists from the indexing start, not from its last success."""
    setup.attempt(
        status=IndexingStatus.SUCCESS,
        poll_range_start=_OLD,
        poll_range_end=_INDEXED_AT,
    )
    setup.alice_pair.last_successful_index_time = _INDEXED_AT
    setup.db_session.commit()
    token = user_token(setup.alice.email)
    setup.fake.set_listing(token, [])
    connector = FakeListingRecheckConnector()
    connector.set_integration_token_source(
        StaticTokenSource(setup.integration_id, token)
    )

    _extract(setup, connector)

    setup.db_session.expire_all()
    attempt = setup.db_session.get(IndexAttempt, setup.attempt_ids[-1])
    assert attempt is not None
    assert attempt.poll_range_start == datetime.fromtimestamp(0, tz=timezone.utc)


def test_listing_only_attempt_fails_when_the_connector_cannot_list(
    setup: Setup,
) -> None:
    connector = FakeRecheckConnector()
    with pytest.raises(RuntimeError, match="must list only"):
        _extract(setup, connector)
    setup.db_session.expire_all()
    attempt = setup.db_session.get(IndexAttempt, setup.attempt_ids[-1])
    assert attempt is not None
    assert attempt.status == IndexingStatus.FAILED


def _listing_connector(setup: Setup, listing: list[Any]) -> FakeListingRecheckConnector:
    token = user_token(setup.alice.email)
    setup.fake.set_listing(token, listing)
    connector = FakeListingRecheckConnector()
    connector.set_integration_token_source(
        StaticTokenSource(setup.integration_id, token)
    )
    return connector


def _cleanup_calls(app: MagicMock) -> list[dict[str, Any]]:
    return [
        call.kwargs["kwargs"]
        for call in app.send_task.call_args_list
        if call.args[0] == OnyxCeleryTask.DOCUMENT_BATCH_BY_CC_PAIR_CLEANUP_TASK
    ]


def test_a_complete_listing_removes_the_rows_it_did_not_list(setup: Setup) -> None:
    content, alice = setup.content_pair, setup.alice_pair
    kept = setup.doc("kept", [(content, True), (alice, True)])
    gone = setup.doc("gone", [(content, True), (alice, True)])
    assert alice.last_pruned is None

    app = _extract(setup, _listing_connector(setup, [_stub(kept)]))

    calls = _cleanup_calls(app)
    assert [call["document_ids"] for call in calls] == [[gone]]
    assert calls[0]["connector_id"] == alice.connector_id
    assert calls[0]["credential_id"] == alice.credential_id
    assert calls[0]["prune_cc_pair_id"] is None
    setup.db_session.expire_all()
    refreshed = setup.db_session.scalars(
        select(ConnectorCredentialPair).where(ConnectorCredentialPair.id == alice.id)
    ).one()
    assert refreshed.last_pruned is not None


def test_a_listing_with_a_failure_removes_nothing(setup: Setup) -> None:
    content, alice = setup.content_pair, setup.alice_pair
    kept = setup.doc("kept", [(content, True), (alice, True)])
    setup.doc("maybe", [(content, True), (alice, True)])
    failure = ConnectorFailure(
        failed_entity=EntityFailure(entity_id="folder-1"),
        failure_message="could not list a folder",
    )

    app = _extract(setup, _listing_connector(setup, [_stub(kept), failure]))

    assert _cleanup_calls(app) == []
    setup.db_session.expire_all()
    refreshed = setup.db_session.scalars(
        select(ConnectorCredentialPair).where(ConnectorCredentialPair.id == alice.id)
    ).one()
    assert refreshed.last_pruned is None


def test_a_resumed_listing_removes_nothing(setup: Setup) -> None:
    """A run that continues the checkpoint of an earlier attempt did not list
    the documents of that attempt."""
    content, alice = setup.content_pair, setup.alice_pair
    kept = setup.doc("kept", [(content, True), (alice, True)])
    setup.doc("listed-before", [(content, True), (alice, True)])
    setup.attempt(status=IndexingStatus.FAILED)

    with patch.object(
        run_docfetching,
        "get_latest_valid_checkpoint",
        return_value=(ConnectorCheckpoint(has_more=True), True),
    ):
        app = _extract(setup, _listing_connector(setup, [_stub(kept)]))

    assert _cleanup_calls(app) == []


def test_a_listing_only_pair_has_no_scheduled_prune(setup: Setup) -> None:
    assert not has_scheduled_prune(setup.db_session, setup.alice_pair)
    # Without a live content pair, the user pair indexes content and keeps
    # its scheduled prune.
    setup.content_pair.status = ConnectorCredentialPairStatus.DELETING
    setup.db_session.commit()
    assert has_scheduled_prune(setup.db_session, setup.alice_pair)


def test_a_token_refused_during_the_listing_sets_the_pair_invalid(
    setup: Setup,
) -> None:
    """The lister path: the user revoked the grant after validation passed."""
    connector = FakeListingRecheckConnector()
    connector.set_integration_token_source(
        StaticTokenSource(
            setup.integration_id,
            error=CredentialExpiredError("The source refused the token (401)."),
        )
    )

    with pytest.raises(CredentialExpiredError):
        _extract(setup, connector)

    setup.db_session.expire_all()
    status = setup.db_session.scalars(
        select(ConnectorCredentialPair.status).where(
            ConnectorCredentialPair.id == setup.alice_pair.id
        )
    ).one()
    assert status == ConnectorCredentialPairStatus.INVALID


def _due(setup: Setup) -> bool:
    setup.db_session.expire_all()
    cc_pair = setup.db_session.scalars(
        select(ConnectorCredentialPair).where(
            ConnectorCredentialPair.id == setup.alice_pair.id
        )
    ).one()
    return should_index(
        cc_pair,
        get_current_search_settings(setup.db_session),
        secondary_index_building=False,
        db_session=setup.db_session,
    )


def test_user_pair_waits_for_the_content_pair_first_index(setup: Setup) -> None:
    setup.content_pair.last_successful_index_time = None
    setup.db_session.commit()
    mark_ccpair_with_indexing_trigger(
        setup.alice_pair.id, IndexingMode.UPDATE, setup.db_session
    )
    assert not _due(setup)

    setup.content_pair.last_successful_index_time = _INDEXED_AT
    setup.db_session.commit()
    assert _due(setup)


def test_future_index_listing_waits_for_the_content_pair_on_those_settings(
    setup: Setup,
) -> None:
    """A legacy FUTURE reindex lists the user pair once. That listing must
    come after the content pair's index for the same search settings, or it
    matches nothing and the swap leaves the user with no grant."""
    setup.db_session.expire_all()
    cc_pair = setup.db_session.scalars(
        select(ConnectorCredentialPair).where(
            ConnectorCredentialPair.id == setup.alice_pair.id
        )
    ).one()
    future = MagicMock(
        status=IndexModelStatus.FUTURE,
        use_port_flow=False,
        id=setup.search_settings_id,
    )

    def _due_future() -> bool:
        return should_index(
            cc_pair, future, secondary_index_building=True, db_session=setup.db_session
        )

    # The content pair indexed the PRESENT settings before, not these.
    assert not _due_future()
    setup.attempt(setup.content_pair, status=IndexingStatus.SUCCESS)
    assert _due_future()


def test_user_pair_lists_again_on_relist_freq(setup: Setup) -> None:
    now = datetime.now(timezone.utc)
    setup.attempt(status=IndexingStatus.SUCCESS, time_updated=now - timedelta(hours=2))
    template = setup.template
    # The template's refresh_freq does not apply to a listing-only pair.
    template.refresh_freq = 60
    setup.db_session.commit()
    assert not _due(setup)  # default relist_freq: one day

    template.relist_freq = 3600
    setup.db_session.commit()
    assert _due(setup)

    template.relist_freq = None
    template.refresh_freq = None
    setup.db_session.commit()
    setup.attempt(status=IndexingStatus.SUCCESS, time_updated=now - timedelta(days=2))
    assert _due(setup)
