"""The personal index hierarchy re-check and folder picker, on Postgres and
Redis, with the fake re-check connector as the source. The routes are called
as functions in EE mode. The re-check opens its own sessions for the token,
so the rows are committed and deleted at the end, with the cache keys the
tests wrote."""

from collections.abc import Generator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.personal_index.exclusion import add_excluded_documents, exclusion_key
from ee.onyx.personal_index.recheck import hierarchy as hierarchy_recheck
from ee.onyx.personal_index.recheck.hierarchy import (
    hidden_node_document_ids,
    recheck_hierarchy_nodes,
)
from ee.onyx.personal_index.recheck.selection import CheckSelection
from ee.onyx.personal_index.revocation import (
    revoke_node_pending_key,
    revoke_pending_key,
)
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import DocumentSource
from onyx.connectors.personal_index.models import AccessResult
from onyx.context.search.models import RecheckNotice, RecheckNoticeReason
from onyx.db.enums import HierarchyNodeType, IntegrationConnectionStatus
from onyx.db.hierarchy import ensure_source_node_exists
from onyx.db.integration_connection import get_connection
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
    User,
)
from onyx.db.postgres_tool_models import DocumentScope
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.hierarchy import api as hierarchy_api
from onyx.server.features.hierarchy.api import (
    get_hierarchy_node,
    list_accessible_hierarchy_node_documents,
    list_accessible_hierarchy_nodes,
    search_hierarchy_nodes,
)
from onyx.server.features.hierarchy.models import (
    DocumentSortDirection,
    DocumentSortField,
    HierarchyNodeDocumentsRequest,
    HierarchyNodeDocumentsResponse,
)
from onyx.tools.tool_implementations.postgres import (
    postgres_tool as postgres_tool_module,
)
from onyx.tools.tool_implementations.postgres.models import (
    PostgresQueryArgs,
    PostgresToolTable,
)
from onyx.tools.tool_implementations.postgres.postgres_tool import PostgresTool
from onyx.utils.variable_functionality import (
    fetch_versioned_implementation,
    global_version,
)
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
SOURCE = DocumentSource.MOCK_CONNECTOR
_OLD = datetime.now(timezone.utc) - timedelta(days=1)


@dataclass
class Setup:
    template: Connector
    alice: User
    bob: User
    carol: User
    alice_pair: ConnectorCredentialPair
    bob_pair: ConnectorCredentialPair
    public_pair: ConnectorCredentialPair
    sent_tasks: list[dict[str, Any]]
    fake: type[FakeRecheckConnector]
    db_session: Session
    tag: str
    node_ids: list[int] = field(default_factory=list)
    doc_ids: list[str] = field(default_factory=list)

    def node(
        self, name: str, *pairs: ConnectorCredentialPair, is_public: bool = False
    ) -> HierarchyNode:
        """A committed folder that these pairs claim."""
        node = HierarchyNode(
            raw_node_id=f"{name}-{self.tag}",
            display_name=f"PI HA {name} {self.tag}",
            source=SOURCE,
            node_type=HierarchyNodeType.FOLDER,
            is_public=is_public,
        )
        self.db_session.add(node)
        self.db_session.flush()
        for pair in pairs:
            self.db_session.add(
                HierarchyNodeByConnectorCredentialPair(
                    hierarchy_node_id=node.id,
                    connector_id=pair.connector_id,
                    credential_id=pair.credential_id,
                )
            )
        self.db_session.commit()
        self.node_ids.append(node.id)
        return node

    def doc(self, parent: HierarchyNode, *pairs: ConnectorCredentialPair) -> str:
        doc_id = f"pi-ha-{uuid4().hex[:8]}"
        self.db_session.add(
            Document(
                id=doc_id,
                semantic_id=doc_id,
                chunk_count=1,
                last_modified=_OLD,
                last_synced=_OLD,
                parent_hierarchy_node_id=parent.id,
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

    def grant(self, user: User, results: dict[str, AccessResult]) -> None:
        """Node answers of the fake source for the user's token, by node
        name."""
        self.fake.set_access(
            user_token(user.email),
            {f"{name}-{self.tag}": result for name, result in results.items()},
            kind="node",
        )

    def grant_documents(self, user: User, results: dict[str, AccessResult]) -> None:
        """Document answers of the fake source for the user's token."""
        self.fake.set_access(user_token(user.email), results, kind="document")

    def document_calls(self) -> list[list[str]]:
        return [ids for _token, kind, ids in self.fake.calls if kind == "document"]

    def node_calls(self) -> list[list[str]]:
        return [ids for _token, kind, ids in self.fake.calls if kind == "node"]

    def notice(self, reason: RecheckNoticeReason, count: int) -> RecheckNotice:
        return RecheckNotice(
            source=SOURCE,
            connector_id=self.template.id,
            connector_name=self.template.name,
            integration_id=self.template.integration_id or 0,
            reason=reason,
            document_count=count,
        )


@pytest.fixture
def ee(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    fetch_versioned_implementation.cache_clear()
    monkeypatch.setattr(global_version, "is_ee_version", lambda: True)
    yield
    fetch_versioned_implementation.cache_clear()


@pytest.fixture
def setup(
    db_session: Session,
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
    ee: None,  # noqa: ARG001
) -> Generator[Setup, None, None]:
    alice = make_test_user("pi_ha_alice")
    bob = make_test_user("pi_ha_bob")
    carol = make_test_user("pi_ha_carol")
    integration_id = create_oauth_integration(db_session).id
    public_pair = make_cc_pair(db_session)
    sent_tasks: list[dict[str, Any]] = []
    template: Connector | None = None
    state: Setup | None = None
    try:
        for user in (alice, bob):
            create_user_connection(
                db_session, integration_id, user.id, access_token=user_token(user.email)
            )
        template = create_template(db_session, integration_id, name="Team Drive")
        alice_pair = connect_user(db_session, template, alice.id, alice.email)
        bob_pair = connect_user(db_session, template, bob.id, bob.email)
        db_session.commit()
        with (
            fake_recheck_connector() as fake,
            patch(
                "ee.onyx.personal_index.revocation._send_revoke_task",
                side_effect=lambda _name, kwargs: sent_tasks.append(kwargs),
            ),
        ):
            state = Setup(
                template=template,
                alice=alice,
                bob=bob,
                carol=carol,
                alice_pair=alice_pair,
                bob_pair=bob_pair,
                public_pair=public_pair,
                sent_tasks=sent_tasks,
                fake=fake,
                db_session=db_session,
                tag=uuid4().hex[:8],
            )
            yield state
    finally:
        db_session.rollback()
        cache = get_cache_backend(tenant_id=TENANT_ID)
        if template is not None:
            cache.delete_prefix(f"personal_index:recheck_node:{template.id}:")
            cache.delete_prefix(f"personal_index:recheck:{template.id}:")
        for user in (alice, bob, carol):
            cache.delete(exclusion_key(user.id))
        node_ids = state.node_ids if state else []
        doc_ids = state.doc_ids if state else []
        if state is not None:
            for pair in (state.alice_pair, state.bob_pair):
                for node_id in node_ids:
                    cache.delete(revoke_node_pending_key(pair.id, node_id))
                for doc_id in doc_ids:
                    cache.delete(revoke_pending_key(pair.id, doc_id))
        db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.id.in_(doc_ids)
            )
        )
        db_session.execute(delete(Document).where(Document.id.in_(doc_ids)))
        db_session.execute(
            delete(HierarchyNodeByConnectorCredentialPair).where(
                HierarchyNodeByConnectorCredentialPair.hierarchy_node_id.in_(node_ids)
            )
        )
        db_session.execute(delete(HierarchyNode).where(HierarchyNode.id.in_(node_ids)))
        db_session.commit()
        cleanup_cc_pair(db_session, public_pair)
        delete_integration_rows(db_session, integration_id)


def _listed(setup: Setup, user: User) -> tuple[set[str], list[RecheckNotice]]:
    """Names of this test's nodes in the user's folder list, and the notices."""
    response = list_accessible_hierarchy_nodes(
        source=SOURCE, user=user, db_session=setup.db_session
    )
    names = {
        node.title.split(" ")[2]
        for node in response.nodes
        if node.title.endswith(setup.tag)
    }
    return names, response.recheck_notices


def _searched(setup: Setup, user: User) -> set[str]:
    response = search_hierarchy_nodes(
        query=setup.tag, source=[SOURCE], user=user, db_session=setup.db_session
    )
    return {node.title.split(" ")[2] for node in response.nodes}


def _get(setup: Setup, user: User, node: HierarchyNode) -> bool:
    try:
        get_hierarchy_node(node_id=node.id, user=user, db_session=setup.db_session)
    except OnyxError:
        return False
    return True


def test_picker_shows_only_own_user_pair_nodes(setup: Setup) -> None:
    setup.node("alicefolder", setup.alice_pair)
    bob_folder = setup.node("bobfolder", setup.bob_pair)
    # Alice's source would say GRANTED for Bob's folder too: the access
    # filter, not the source, keeps it out of her list.
    setup.grant(setup.alice, {"alicefolder": AccessResult.GRANTED})
    setup.grant(setup.alice, {"bobfolder": AccessResult.GRANTED})
    setup.grant(setup.bob, {"bobfolder": AccessResult.GRANTED})

    assert _listed(setup, setup.alice) == ({"alicefolder"}, [])
    assert _listed(setup, setup.bob) == ({"bobfolder"}, [])
    assert _listed(setup, setup.carol) == (set(), [])
    assert _searched(setup, setup.alice) == {"alicefolder"}
    assert _searched(setup, setup.carol) == set()
    assert not _get(setup, setup.alice, bob_folder)
    assert not _get(setup, setup.carol, bob_folder)
    assert _get(setup, setup.bob, bob_folder)
    # No check of Bob's folder ever ran with Alice's token.
    alice_token = user_token(setup.alice.email)
    assert all(
        f"bobfolder-{setup.tag}" not in ids
        for token, kind, ids in setup.fake.calls
        if token == alice_token and kind == "node"
    )


def test_granted_node_is_kept_and_cached(setup: Setup) -> None:
    setup.node("granted", setup.alice_pair)
    setup.grant(setup.alice, {"granted": AccessResult.GRANTED})

    assert _listed(setup, setup.alice) == ({"granted"}, [])
    assert _listed(setup, setup.alice) == ({"granted"}, [])
    assert setup.node_calls() == [[f"granted-{setup.tag}"]]


def test_revoked_node_is_hidden_and_handed_to_the_node_revoke_task(
    setup: Setup,
) -> None:
    revoked = setup.node("revoked", setup.alice_pair)
    setup.node("granted", setup.alice_pair)
    setup.grant(
        setup.alice,
        {"revoked": AccessResult.REVOKED, "granted": AccessResult.GRANTED},
    )

    assert _listed(setup, setup.alice) == (
        {"granted"},
        [setup.notice(RecheckNoticeReason.REVOKED, 1)],
    )
    assert setup.sent_tasks == [
        {
            "cc_pair_id": setup.alice_pair.id,
            "hierarchy_node_ids": [revoked.id],
            "tenant_id": TENANT_ID,
        }
    ]
    # The cached REVOKED hides it again with no call and no second task.
    calls = len(setup.node_calls())
    assert _searched(setup, setup.alice) == {"granted"}
    assert not _get(setup, setup.alice, revoked)
    assert len(setup.node_calls()) == calls
    assert len(setup.sent_tasks) == 1


def test_unknown_node_is_hidden_and_not_cached(setup: Setup) -> None:
    setup.node("silent", setup.alice_pair)

    assert _listed(setup, setup.alice) == (
        set(),
        [setup.notice(RecheckNoticeReason.UNKNOWN, 1)],
    )
    assert _listed(setup, setup.alice)[0] == set()
    assert len(setup.node_calls()) == 2
    assert setup.sent_tasks == []


def test_node_of_a_connector_deleted_during_the_request_is_hidden(
    setup: Setup,
) -> None:
    setup.node("gone", setup.alice_pair)

    with patch(
        "ee.onyx.personal_index.recheck.hierarchy.get_connectors_for_recheck",
        return_value={},
    ):
        assert _listed(setup, setup.alice) == (set(), [])


def test_node_past_the_budget_is_hidden(setup: Setup) -> None:
    setup.node("slow", setup.alice_pair)
    setup.grant(setup.alice, {"slow": AccessResult.GRANTED})
    setup.fake.delay_s = 1.0

    with patch("ee.onyx.personal_index.recheck.run.RECHECK_BUDGET_S", 0.2):
        assert _listed(setup, setup.alice) == (
            set(),
            [setup.notice(RecheckNoticeReason.UNKNOWN, 1)],
        )


def test_credential_error_hides_every_node_of_the_pair(setup: Setup) -> None:
    setup.node("cached", setup.alice_pair)
    setup.grant(setup.alice, {"cached": AccessResult.GRANTED})
    assert _listed(setup, setup.alice)[0] == {"cached"}

    setup.node("fresh", setup.alice_pair)
    setup.fake.set_access(
        user_token(setup.alice.email), {}, kind="node", auth_error=True
    )

    assert _listed(setup, setup.alice) == (
        set(),
        [setup.notice(RecheckNoticeReason.CREDENTIAL_ERROR, 2)],
    )
    # The source refused a token that cannot be refreshed, so Alice's
    # connection needs a reconnect.
    connection = get_connection(
        setup.db_session, setup.template.integration_id or 0, setup.alice.id
    )
    assert connection is not None
    setup.db_session.refresh(connection)
    assert connection.status is IntegrationConnectionStatus.NEEDS_RECONNECT
    # The cached GRANTED answer is gone: the next request, after a new
    # sign-in, asks the source instead of keeping the node from cache.
    connection.status = IntegrationConnectionStatus.CONNECTED
    setup.db_session.commit()
    setup.fake.set_access(user_token(setup.alice.email), {}, kind="node")
    calls = len(setup.node_calls())
    # The source still grants "cached" and has no answer for "fresh".
    assert _listed(setup, setup.alice)[0] == {"cached"}
    assert any(f"cached-{setup.tag}" in ids for ids in setup.node_calls()[calls:])


def test_search_reads_past_hidden_candidates(setup: Setup) -> None:
    """The search has no cursor. Hidden candidates must not use up the
    result: later readable matches still show."""
    setup.node("aaone", setup.alice_pair)
    setup.node("aatwo", setup.alice_pair)
    setup.node("zzlast", setup.alice_pair)
    setup.grant(
        setup.alice,
        {
            "aaone": AccessResult.REVOKED,
            "aatwo": AccessResult.REVOKED,
            "zzlast": AccessResult.GRANTED,
        },
    )

    with patch.object(hierarchy_api, "HIERARCHY_NODE_SEARCH_LIMIT", 2):
        assert _searched(setup, setup.alice) == {"zzlast"}


def test_other_grants_skip_the_check(setup: Setup) -> None:
    setup.node("shared", setup.alice_pair, setup.public_pair)
    setup.node("publicacl", setup.alice_pair, is_public=True)

    assert _listed(setup, setup.alice) == ({"shared", "publicacl"}, [])
    assert setup.node_calls() == []


def test_postgres_tool_lists_and_counts_only_confirmed_nodes(setup: Setup) -> None:
    """The postgres tool reads nodes from Postgres, as the hierarchy API
    does: a node whose only grant is the user's user pair is listed only when
    the source confirms it, read-ahead keeps hidden nodes from using up the
    rows, and the count adds the nodes that the source confirms, so that it
    agrees with the listing."""
    setup.node("aarevoked", setup.alice_pair)
    setup.node("bbgranted", setup.alice_pair)
    setup.node("ccshared", setup.alice_pair, setup.public_pair)
    setup.grant(
        setup.alice,
        {"aarevoked": AccessResult.REVOKED, "bbgranted": AccessResult.GRANTED},
    )
    tool = PostgresTool(user=setup.alice, scope=DocumentScope())

    def _run(**kwargs: Any) -> str:
        return tool._execute_hierarchy_node(
            setup.db_session,
            PostgresQueryArgs(
                table=PostgresToolTable.HIERARCHY_NODE,
                name_contains=[setup.tag],
                **kwargs,
            ),
            "folders",
        )

    listed = _run(limit=2)
    assert "aarevoked" not in listed
    assert "bbgranted" in listed and "ccshared" in listed
    assert _run(count=True).startswith("2 ")


def test_postgres_tool_count_past_the_check_limit_is_a_lower_bound(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(postgres_tool_module, "_COUNT_RECHECK_LIMIT", 1)
    setup.node("aagranted", setup.alice_pair)
    setup.node("bbgranted", setup.alice_pair)
    setup.node("ccshared", setup.alice_pair, setup.public_pair)
    setup.grant(
        setup.alice,
        {"aagranted": AccessResult.GRANTED, "bbgranted": AccessResult.GRANTED},
    )
    tool = PostgresTool(user=setup.alice, scope=DocumentScope())

    counted = tool._execute_hierarchy_node(
        setup.db_session,
        PostgresQueryArgs(
            table=PostgresToolTable.HIERARCHY_NODE,
            name_contains=[setup.tag],
            count=True,
        ),
        "folders",
    )

    assert counted.startswith("At least 2 matching folders.")
    assert setup.node_calls() == [[f"aagranted-{setup.tag}"]]


def test_hidden_from_chat_pair_hides_its_nodes_with_no_call(setup: Setup) -> None:
    setup.node("hidden", setup.alice_pair)
    setup.alice_pair.hidden_from_chat = True
    setup.db_session.commit()
    setup.grant(setup.alice, {"hidden": AccessResult.GRANTED})

    assert _listed(setup, setup.alice) == (set(), [])
    assert setup.node_calls() == []


def test_a_user_with_no_pair_is_not_checked(setup: Setup) -> None:
    node = setup.node("alicefolder", setup.alice_pair)

    assert recheck_hierarchy_nodes(setup.db_session, setup.carol, [node]) == (
        [node],
        [],
    )
    assert setup.node_calls() == []


def _documents(
    setup: Setup, user: User, node: HierarchyNode
) -> tuple[set[str], list[RecheckNotice]]:
    response = list_accessible_hierarchy_node_documents(
        documents_request=HierarchyNodeDocumentsRequest(
            parent_hierarchy_node_id=node.id
        ),
        user=user,
        db_session=setup.db_session,
    )
    return {document.id for document in response.documents}, response.recheck_notices


def test_node_documents_leave_out_the_exclusion_set(setup: Setup) -> None:
    folder = setup.node("folder", setup.alice_pair)
    setup.grant(setup.alice, {"folder": AccessResult.GRANTED})
    kept = setup.doc(folder, setup.alice_pair)
    excluded = setup.doc(folder, setup.alice_pair)
    add_excluded_documents(TENANT_ID, setup.alice.id, [excluded])
    setup.grant_documents(setup.alice, {kept: AccessResult.GRANTED})

    assert _documents(setup, setup.alice, folder) == ({kept}, [])
    # The excluded document is not sent to the source.
    assert setup.document_calls() == [[kept]]
    # Bob's exclusion set is his own; he cannot read Alice's documents.
    assert _documents(setup, setup.bob, folder) == (set(), [])


def test_node_documents_of_an_unconfirmed_folder_are_not_listed(
    setup: Setup,
) -> None:
    folder = setup.node("folder", setup.alice_pair)
    setup.doc(folder, setup.alice_pair)
    setup.grant(setup.alice, {"folder": AccessResult.REVOKED})

    assert _documents(setup, setup.alice, folder) == (
        set(),
        [setup.notice(RecheckNoticeReason.REVOKED, 1)],
    )


def test_node_documents_of_a_hidden_pair_are_hidden(setup: Setup) -> None:
    folder = setup.node("folder", setup.public_pair)
    own = setup.doc(folder, setup.alice_pair)
    public = setup.doc(folder, setup.public_pair)
    setup.alice_pair.hidden_from_chat = True
    setup.db_session.commit()

    assert hidden_node_document_ids(
        setup.db_session, setup.alice, folder.id, [own, public], []
    ) == {own}
    assert _documents(setup, setup.alice, folder) == ({public}, [])
    assert setup.document_calls() == []


def test_node_documents_that_no_pair_grants_are_hidden(setup: Setup) -> None:
    """A document whose pair rows grant the user nothing now (a pair that
    waits for its first permission sync, with a stale document ACL) is hidden
    with no source call, as the retrieval re-check drops it."""
    folder = setup.node("folder", setup.public_pair)
    stale = setup.doc(folder, setup.public_pair)
    real_select = hierarchy_recheck.select_check_targets

    def _select(*args: Any, **kwargs: Any) -> CheckSelection:
        selection = real_select(*args, **kwargs)
        return selection.model_copy(update={"ungranted": {stale}})

    with patch.object(hierarchy_recheck, "select_check_targets", side_effect=_select):
        assert hidden_node_document_ids(
            setup.db_session, setup.alice, folder.id, [stale], []
        ) == {stale}
    assert setup.document_calls() == []


def test_node_documents_that_no_pair_holds_are_hidden(setup: Setup) -> None:
    """A cleanup can remove a document's last pair row after the route read
    its page. The retrieval re-check drops such a document, so the node list
    hides it too, with no source call."""
    folder = setup.node("orphan-folder", setup.alice_pair)
    orphan = setup.doc(folder)

    assert hidden_node_document_ids(
        setup.db_session, setup.alice, folder.id, [orphan], []
    ) == {orphan}
    assert setup.document_calls() == []


def test_stored_parent_of_another_reader_is_not_revealed(setup: Setup) -> None:
    # Bob's listing saw the shared document under his folder, so the document
    # stores that parent. Alice reads the document through her own pair, but
    # her pair does not claim Bob's folder.
    bob_folder = setup.node("bobfolder", setup.bob_pair)
    shared = setup.doc(bob_folder, setup.alice_pair, setup.bob_pair)
    setup.grant(setup.alice, {"bobfolder": AccessResult.GRANTED})
    setup.grant(setup.bob, {"bobfolder": AccessResult.GRANTED})
    setup.grant_documents(setup.bob, {shared: AccessResult.GRANTED})

    assert _documents(setup, setup.alice, bob_folder) == (set(), [])
    assert not _get(setup, setup.alice, bob_folder)
    assert _listed(setup, setup.alice)[0] == set()
    assert _documents(setup, setup.bob, bob_folder) == ({shared}, [])


def test_documents_under_the_source_root_need_no_claim(setup: Setup) -> None:
    """The SOURCE root is not a folder, so a document listed under it shows
    the user no folder: the user pair need not claim the root."""
    root = ensure_source_node_exists(setup.db_session, SOURCE)
    setup.db_session.commit()
    own = setup.doc(root, setup.alice_pair)
    setup.fake.set_access(
        user_token(setup.alice.email),
        {root.raw_node_id: AccessResult.GRANTED},
        kind="node",
    )
    setup.grant_documents(setup.alice, {own: AccessResult.GRANTED})

    assert _documents(setup, setup.alice, root) == ({own}, [])


def test_revoked_document_inside_a_confirmed_folder_is_not_listed(
    setup: Setup,
) -> None:
    folder = setup.node("folder", setup.alice_pair)
    setup.grant(setup.alice, {"folder": AccessResult.GRANTED})
    kept = setup.doc(folder, setup.alice_pair)
    revoked = setup.doc(folder, setup.alice_pair)
    public = setup.doc(folder, setup.alice_pair, setup.public_pair)
    setup.grant_documents(
        setup.alice,
        {kept: AccessResult.GRANTED, revoked: AccessResult.REVOKED},
    )

    assert _documents(setup, setup.alice, folder) == (
        {kept, public},
        [setup.notice(RecheckNoticeReason.REVOKED, 1)],
    )
    # The public pair grants its document outright: only the user-pair-only
    # documents go to the source.
    assert [sorted(ids) for ids in setup.document_calls()] == [sorted([kept, revoked])]
    assert [task["document_ids"] for task in setup.sent_tasks] == [[revoked]]


def _name_sorted_page(
    setup: Setup, node: HierarchyNode
) -> HierarchyNodeDocumentsResponse:
    return list_accessible_hierarchy_node_documents(
        documents_request=HierarchyNodeDocumentsRequest(
            parent_hierarchy_node_id=node.id,
            sort_field=DocumentSortField.NAME,
            sort_direction=DocumentSortDirection.ASC,
        ),
        user=setup.alice,
        db_session=setup.db_session,
    )


def _confirmed_folder_with_docs(
    setup: Setup, monkeypatch: pytest.MonkeyPatch, results: list[AccessResult]
) -> tuple[HierarchyNode, list[str]]:
    """A folder the source confirms, with one Alice-only document per result,
    in name order. Pages hold two documents."""
    monkeypatch.setattr(hierarchy_api, "DOCUMENT_PAGE_SIZE", 2)
    folder = setup.node("folder", setup.alice_pair)
    setup.grant(setup.alice, {"folder": AccessResult.GRANTED})
    doc_ids = sorted(setup.doc(folder, setup.alice_pair) for _ in results)
    setup.grant_documents(setup.alice, dict(zip(doc_ids, results, strict=True)))
    return folder, doc_ids


def test_cursor_has_no_field_of_a_hidden_last_document(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The second raw page ends with a hidden document after the page fills.
    folder, (first, _hidden, third, hidden, _fifth) = _confirmed_folder_with_docs(
        setup,
        monkeypatch,
        [
            AccessResult.GRANTED,
            AccessResult.REVOKED,
            AccessResult.GRANTED,
            AccessResult.REVOKED,
            AccessResult.GRANTED,
        ],
    )

    response = _name_sorted_page(setup, folder)

    assert [document.id for document in response.documents] == [first, third]
    assert response.next_cursor is not None
    assert response.next_cursor.document_id == third
    assert response.next_cursor.name == third
    assert hidden not in response.next_cursor.model_dump_json()
    assert not response.more_results_hidden


def test_a_page_short_of_visible_documents_reads_the_next_page(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, (first, _hidden, third) = _confirmed_folder_with_docs(
        setup,
        monkeypatch,
        [AccessResult.GRANTED, AccessResult.REVOKED, AccessResult.GRANTED],
    )

    response = _name_sorted_page(setup, folder)

    assert [document.id for document in response.documents] == [first, third]
    assert response.next_cursor is None
    assert not response.more_results_hidden


def test_a_page_of_only_hidden_documents_reads_the_next_page(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, (_first, _second, third) = _confirmed_folder_with_docs(
        setup,
        monkeypatch,
        [AccessResult.REVOKED, AccessResult.REVOKED, AccessResult.GRANTED],
    )

    response = _name_sorted_page(setup, folder)

    assert [document.id for document in response.documents] == [third]
    assert response.next_cursor is None
    assert not response.more_results_hidden


def test_the_page_limit_stops_with_no_cursor(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hierarchy_api, "_MAX_RAW_PAGES_PER_REQUEST", 1)
    folder, _doc_ids = _confirmed_folder_with_docs(
        setup,
        monkeypatch,
        [AccessResult.REVOKED, AccessResult.REVOKED, AccessResult.GRANTED],
    )

    response = _name_sorted_page(setup, folder)

    assert response.documents == []
    assert response.next_cursor is None
    assert response.more_results_hidden
