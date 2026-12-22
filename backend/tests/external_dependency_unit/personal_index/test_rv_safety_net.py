"""The prune of a personal index user pair is the safety net for hierarchy
claims too: a folder that the user's listing no longer returns (the user lost
access, and the node revoke task never ran) loses the pair's claim, and a
node that no pair claims goes."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.pruning import tasks as pruning_tasks
from onyx.connectors.interfaces import (
    GenerateSlimDocumentOutput,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.models import HierarchyNode as PydanticHierarchyNode
from onyx.connectors.models import SlimDocument
from onyx.db.connector_credential_pair import get_connector_credential_pair_from_id
from onyx.db.document import upsert_document_by_connector_credential_pair
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    HierarchyNodeType,
    IndexingStatus,
)
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    Document,
    DocumentByConnectorCredentialPair,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
    IndexAttempt,
)
from onyx.db.search_settings import get_current_search_settings
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.redis.redis_connector import RedisConnector
from onyx.redis.redis_connector_prune import RedisConnectorPrunePayload
from onyx.redis.redis_hierarchy import invalidate_hierarchy_cache_for_source
from onyx.redis.redis_pool import get_redis_client
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    MOCK_RECHECK_SOURCE,
    connect_user,
    create_oauth_integration,
    create_template,
    create_user_connection,
    delete_integration_rows,
    user_token,
)


class _UserListing(SlimConnector):
    """What the source lists with the user's token: one folder, one file."""

    def __init__(self, folder_raw_id: str, doc_id: str) -> None:
        self.folder_raw_id = folder_raw_id
        self.doc_id = doc_id

    def load_credentials(self, credentials: dict[str, Any]) -> None:  # noqa: ARG002
        return None

    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        end: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        callback: IndexingHeartbeatInterface | None = None,  # noqa: ARG002
    ) -> GenerateSlimDocumentOutput:
        yield [
            PydanticHierarchyNode(
                raw_node_id=self.folder_raw_id,
                raw_parent_id=None,
                display_name="Still shared",
                node_type=HierarchyNodeType.FOLDER,
            ),
            SlimDocument(
                id=self.doc_id, parent_hierarchy_raw_node_id=self.folder_raw_id
            ),
        ]


@pytest.fixture
def user_pair(
    db_session: Session,
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> Generator[tuple[ConnectorCredentialPair, str], None, None]:
    alice = make_test_user("pi_rv_prune")
    integration_id = create_oauth_integration(db_session).id
    prefix = f"pi-rv-prune-{uuid4().hex[:8]}"
    try:
        create_user_connection(
            db_session, integration_id, alice.id, access_token=user_token(alice.email)
        )
        template = create_template(db_session, integration_id)
        pair = connect_user(
            db_session,
            template,
            alice.id,
            alice.email,
            status=ConnectorCredentialPairStatus.ACTIVE,
        )
        db_session.commit()
        yield pair, prefix
    finally:
        db_session.rollback()
        db_session.execute(
            delete(IndexAttempt).where(
                IndexAttempt.connector_credential_pair_id.in_(
                    select(ConnectorCredentialPair.id)
                    .join(Connector)
                    .where(Connector.integration_id == integration_id)
                )
            )
        )
        db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.id.startswith(prefix)
            )
        )
        db_session.execute(delete(Document).where(Document.id.startswith(prefix)))
        db_session.execute(
            delete(HierarchyNode).where(HierarchyNode.raw_node_id.startswith(prefix))
        )
        db_session.commit()
        delete_integration_rows(db_session, integration_id)
        invalidate_hierarchy_cache_for_source(
            get_redis_client(tenant_id=get_current_tenant_id()), MOCK_RECHECK_SOURCE
        )


def _claimed_raw_ids(db_session: Session, pair: ConnectorCredentialPair) -> set[str]:
    db_session.expire_all()
    link = HierarchyNodeByConnectorCredentialPair
    return set(
        db_session.scalars(
            select(HierarchyNode.raw_node_id)
            .join(link, link.hierarchy_node_id == HierarchyNode.id)
            .where(
                link.connector_id == pair.connector_id,
                link.credential_id == pair.credential_id,
            )
        )
    )


def test_user_pair_prune_removes_claims_on_folders_the_user_lost(
    db_session: Session,
    user_pair: tuple[ConnectorCredentialPair, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pair, prefix = user_pair
    still_shared, lost = f"{prefix}-still-shared", f"{prefix}-lost"
    doc_id = f"{prefix}-doc"
    nodes = [
        HierarchyNode(
            raw_node_id=raw_id,
            display_name=raw_id,
            source=MOCK_RECHECK_SOURCE,
            node_type=HierarchyNodeType.FOLDER,
        )
        for raw_id in (still_shared, lost)
    ]
    db_session.add_all(nodes)
    db_session.flush()
    for node in nodes:
        db_session.add(
            HierarchyNodeByConnectorCredentialPair(
                hierarchy_node_id=node.id,
                connector_id=pair.connector_id,
                credential_id=pair.credential_id,
            )
        )
    db_session.add(Document(id=doc_id, semantic_id=doc_id, chunk_count=1))
    db_session.commit()
    upsert_document_by_connector_credential_pair(
        db_session, pair.connector_id, pair.credential_id, [doc_id]
    )
    lost_node_id = nodes[1].id
    assert _claimed_raw_ids(db_session, pair) == {still_shared, lost}

    listing = _UserListing(still_shared, doc_id)
    monkeypatch.setattr(
        pruning_tasks, "instantiate_connector", lambda *_args, **_kwargs: listing
    )
    tenant_id = get_current_tenant_id()
    redis_connector = RedisConnector(tenant_id, pair.id)
    redis_connector.prune.set_fence(
        RedisConnectorPrunePayload(
            id="pi-rv-prune",
            submitted=datetime.now(timezone.utc),
            started=None,
            celery_task_id="pi-rv-prune-task",
        )
    )
    try:
        result = pruning_tasks.connector_pruning_generator_task.apply(
            kwargs={
                "cc_pair_id": pair.id,
                "connector_id": pair.connector_id,
                "credential_id": pair.credential_id,
                "tenant_id": tenant_id,
            },
            task_id="pi-rv-prune-task",
        )
        assert result.successful(), result.traceback
    finally:
        redis_connector.prune.reset()

    assert _claimed_raw_ids(db_session, pair) == {still_shared}
    db_session.expire_all()
    assert db_session.get(HierarchyNode, lost_node_id) is None


@pytest.mark.parametrize(
    ("connected_ago", "indexed", "due"),
    [
        # The user connected a minute ago and the first index just finished:
        # it listed everything, so no prune yet, though the template is old.
        (timedelta(minutes=1), True, False),
        # Connected 61 days ago (past 30 days plus any offset under 30 days).
        # Index-attempt cleanup removed the old attempts; only a recent one is
        # left. That must not push the first prune out.
        (timedelta(days=61), True, True),
        # A pair that has never indexed is not due.
        (timedelta(days=61), False, False),
    ],
)
def test_first_prune_counts_from_the_user_connecting(
    db_session: Session,
    user_pair: tuple[ConnectorCredentialPair, str],
    connected_ago: timedelta,
    indexed: bool,
    due: bool,
) -> None:
    pair, _ = user_pair
    now = datetime.now(timezone.utc)
    template = db_session.get(Connector, pair.connector_id)
    credential = db_session.get(Credential, pair.credential_id)
    assert template is not None and credential is not None
    # The template is older than one interval plus any offset.
    template.time_created = now - timedelta(days=90)
    credential.time_created = now - connected_ago
    if indexed:
        pair.last_successful_index_time = now - timedelta(minutes=1)
        db_session.add(
            IndexAttempt(
                connector_credential_pair_id=pair.id,
                search_settings_id=get_current_search_settings(db_session).id,
                status=IndexingStatus.SUCCESS,
                from_beginning=False,
                time_finished=now - timedelta(minutes=1),
            )
        )
    db_session.commit()
    db_session.expire_all()
    loaded = get_connector_credential_pair_from_id(db_session, pair.id)
    assert loaded is not None
    assert loaded.last_pruned is None

    assert pruning_tasks._is_pruning_due(loaded) is due
