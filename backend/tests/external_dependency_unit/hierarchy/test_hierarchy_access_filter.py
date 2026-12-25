"""Tests hierarchy node and document visibility through connector permissions."""

import re
from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, delete, select, text, update
from sqlalchemy.orm import Session

from ee.onyx.db.hierarchy import (
    _filter_accessible_hierarchy_node_ids,
    _get_accessible_hierarchy_nodes_for_source,
    _search_accessible_hierarchy_nodes,
)
from onyx.configs.constants import DocumentSource
from onyx.db.document import get_accessible_documents_for_hierarchy_node_paginated
from onyx.db.enums import (
    AccessType,
    AccountType,
    ConnectorCredentialPairStatus,
    ConnectorManageRole,
    HierarchyNodeType,
)
from onyx.db.hierarchy import get_source_hierarchy_node
from onyx.db.models import (
    ConnectorCredentialPair,
    Credential,
    Document,
    DocumentByConnectorCredentialPair,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
    User__UserGroup,
    UserGroup,
    UserGroup__CCPairDataAccess,
    UserGroup__ConnectorCredentialPair,
)
from onyx.kg.models import KGStage
from onyx.utils.variable_functionality import (
    fetch_versioned_implementation,
    global_version,
)
from tests.external_dependency_unit.indexing_helpers import make_cc_pair


class ConnectorAccessSeed(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    node: HierarchyNode
    document_id: str
    owner_id: UUID
    owner_email: str
    member_id: UUID
    member_email: str
    outsider_id: UUID
    outsider_email: str


class UserSeed(BaseModel):
    id: UUID
    email: str
    hashed_password: str
    is_active: bool
    is_superuser: bool
    is_verified: bool
    account_type: AccountType


def _make_node(
    raw_node_id: str,
    display_name: str,
    *,
    is_public: bool = False,
    external_user_emails: list[str] | None = None,
    external_user_group_ids: list[str] | None = None,
) -> HierarchyNode:
    return HierarchyNode(
        raw_node_id=raw_node_id,
        display_name=display_name,
        source=DocumentSource.GOOGLE_DRIVE,
        node_type=HierarchyNodeType.FOLDER,
        is_public=is_public,
        external_user_emails=external_user_emails,
        external_user_group_ids=external_user_group_ids,
    )


@pytest.fixture
def ee(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """User-group rows grant connector access only in EE."""
    fetch_versioned_implementation.cache_clear()
    monkeypatch.setattr(global_version, "is_ee_version", lambda: True)
    yield
    fetch_versioned_implementation.cache_clear()


@pytest.fixture()
def seeded_nodes(db_session: Session) -> Generator[list[HierarchyNode], None, None]:
    """Seed nodes covering external ACL variants."""
    tag = uuid4().hex[:8]
    nodes = [
        _make_node(
            f"public_{tag}",
            f"Public Folder {tag}",
            is_public=True,
        ),
        _make_node(
            f"email_only_{tag}",
            f"Email-Only Folder {tag}",
            external_user_emails=["alice@example.com"],
        ),
        _make_node(
            f"group_only_{tag}",
            f"Group-Only Folder {tag}",
            external_user_group_ids=["group_engineering", "group_design"],
        ),
        _make_node(
            f"private_{tag}",
            f"Private Folder {tag}",
        ),
    ]
    for node in nodes:
        db_session.add(node)
    db_session.flush()

    yield nodes

    for node in nodes:
        db_session.delete(node)
    db_session.commit()


@pytest.fixture()
def connector_access_seed(
    db_session: Session,
) -> Generator[ConnectorAccessSeed, None, None]:
    tag = uuid4().hex[:8]
    user_rows = [
        UserSeed(
            id=uuid4(),
            email=f"{kind}_{tag}@example.com",
            hashed_password="unused",
            is_active=True,
            is_superuser=False,
            is_verified=True,
            account_type=AccountType.STANDARD,
        )
        for kind in ("owner", "member", "outsider")
    ]
    db_session.execute(
        text(
            'INSERT INTO "user" '
            "(id, email, hashed_password, is_active, is_superuser, is_verified, "
            "account_type) "
            "VALUES (:id, :email, :hashed_password, :is_active, :is_superuser, "
            ":is_verified, :account_type)"
        ),
        [user.model_dump(mode="json") for user in user_rows],
    )
    owner, member, outsider = user_rows

    cc_pair = make_cc_pair(
        db_session,
        source=DocumentSource.GOOGLE_DRIVE,
        commit=False,
    )
    cc_pair.access_type = AccessType.PRIVATE
    db_session.execute(
        update(Credential)
        .where(Credential.id == cc_pair.credential_id)
        .values(user_id=owner.id)
    )

    node = _make_node(
        raw_node_id=f"connector_private_{tag}",
        display_name=f"Connector Private Folder {tag}",
    )
    document = Document(
        id=f"connector_private_document_{tag}",
        semantic_id=f"Connector Private Document {tag}",
        parent_hierarchy_node_id=None,
        kg_stage=KGStage.NOT_STARTED,
    )
    group = UserGroup(name=f"hierarchy-access-group-{tag}")
    db_session.add_all([node, document, group])
    db_session.flush()
    document.parent_hierarchy_node_id = node.id
    db_session.add_all(
        [
            DocumentByConnectorCredentialPair(
                id=document.id,
                connector_id=cc_pair.connector_id,
                credential_id=cc_pair.credential_id,
                has_been_indexed=True,
            ),
            HierarchyNodeByConnectorCredentialPair(
                hierarchy_node_id=node.id,
                connector_id=cc_pair.connector_id,
                credential_id=cc_pair.credential_id,
            ),
            User__UserGroup(user_group_id=group.id, user_id=member.id),
            UserGroup__ConnectorCredentialPair(
                user_group_id=group.id,
                cc_pair_id=cc_pair.id,
                role=ConnectorManageRole.EDITOR,
                is_current=True,
            ),
            UserGroup__CCPairDataAccess(
                user_group_id=group.id,
                cc_pair_id=cc_pair.id,
                access_type=cc_pair.access_type,
            ),
        ]
    )
    db_session.flush()

    yield ConnectorAccessSeed(
        node=node,
        document_id=document.id,
        owner_id=owner.id,
        owner_email=owner.email,
        member_id=member.id,
        member_email=member.email,
        outsider_id=outsider.id,
        outsider_email=outsider.email,
    )
    db_session.rollback()


def test_group_overlap_filter(
    db_session: Session,
    seeded_nodes: list[HierarchyNode],
) -> None:
    """External group overlap grants node access."""
    results = _get_accessible_hierarchy_nodes_for_source(
        db_session,
        source=DocumentSource.GOOGLE_DRIVE,
        user_email="",
        external_group_ids=["group_engineering"],
    )
    result_ids = {n.id for n in results}

    public_node, _, group_node, private_node = seeded_nodes
    assert public_node.id in result_ids
    assert group_node.id in result_ids
    assert private_node.id not in result_ids


def test_connector_credential_owner_can_access_node(
    db_session: Session,
    connector_access_seed: ConnectorAccessSeed,
) -> None:
    seed = connector_access_seed
    owner_results = _get_accessible_hierarchy_nodes_for_source(
        db_session,
        source=DocumentSource.GOOGLE_DRIVE,
        user_email=seed.owner_email,
        external_group_ids=[],
        user_id=seed.owner_id,
    )
    outsider_results = _get_accessible_hierarchy_nodes_for_source(
        db_session,
        source=DocumentSource.GOOGLE_DRIVE,
        user_email=seed.outsider_email,
        external_group_ids=[],
        user_id=seed.outsider_id,
    )

    assert seed.node.id in {node.id for node in owner_results}
    assert seed.node.id not in {node.id for node in outsider_results}


@pytest.mark.usefixtures("ee")
def test_connector_user_group_member_can_access_node(
    db_session: Session,
    connector_access_seed: ConnectorAccessSeed,
) -> None:
    seed = connector_access_seed
    member_results = _get_accessible_hierarchy_nodes_for_source(
        db_session,
        source=DocumentSource.GOOGLE_DRIVE,
        user_email=seed.member_email,
        external_group_ids=[],
        user_id=seed.member_id,
    )
    outsider_results = _get_accessible_hierarchy_nodes_for_source(
        db_session,
        source=DocumentSource.GOOGLE_DRIVE,
        user_email=seed.outsider_email,
        external_group_ids=[],
        user_id=seed.outsider_id,
    )

    assert seed.node.id in {node.id for node in member_results}
    assert seed.node.id not in {node.id for node in outsider_results}


@pytest.mark.usefixtures("ee")
@pytest.mark.parametrize(
    ("access_type", "status", "in_node_acl", "expected"),
    [
        (
            AccessType.PUBLIC,
            ConnectorCredentialPairStatus.ACTIVE,
            False,
            {"owner", "member", "outsider"},
        ),
        (
            AccessType.PRIVATE,
            ConnectorCredentialPairStatus.ACTIVE,
            False,
            {"owner", "member"},
        ),
        (AccessType.PRIVATE, ConnectorCredentialPairStatus.DELETING, False, set()),
        (AccessType.SYNC, ConnectorCredentialPairStatus.ACTIVE, False, set()),
        (
            AccessType.SYNC,
            ConnectorCredentialPairStatus.ACTIVE,
            True,
            {"owner", "member", "outsider"},
        ),
        (
            AccessType.SYNC_RESTRICTED,
            ConnectorCredentialPairStatus.ACTIVE,
            False,
            set(),
        ),
        (
            AccessType.SYNC_RESTRICTED,
            ConnectorCredentialPairStatus.ACTIVE,
            True,
            {"member"},
        ),
    ],
)
def test_pair_access_decides_node_visibility(
    db_session: Session,
    connector_access_seed: ConnectorAccessSeed,
    access_type: AccessType,
    status: ConnectorCredentialPairStatus,
    in_node_acl: bool,
    expected: set[str],
) -> None:
    """The list, the search and the id check agree on who can see the node.
    A second node with no pair and no ACL stays hidden from each user."""
    seed = connector_access_seed
    users = {
        "owner": (seed.owner_id, seed.owner_email),
        "member": (seed.member_id, seed.member_email),
        "outsider": (seed.outsider_id, seed.outsider_email),
    }
    pair_id = db_session.scalars(
        select(ConnectorCredentialPair.id)
        .join(
            HierarchyNodeByConnectorCredentialPair,
            and_(
                HierarchyNodeByConnectorCredentialPair.connector_id
                == ConnectorCredentialPair.connector_id,
                HierarchyNodeByConnectorCredentialPair.credential_id
                == ConnectorCredentialPair.credential_id,
            ),
        )
        .where(HierarchyNodeByConnectorCredentialPair.hierarchy_node_id == seed.node.id)
    ).one()
    if access_type not in (AccessType.PRIVATE, AccessType.SYNC_RESTRICTED):
        # Only these access types can have data-access groups.
        db_session.execute(
            delete(UserGroup__CCPairDataAccess).where(
                UserGroup__CCPairDataAccess.cc_pair_id == pair_id
            )
        )
    db_session.execute(
        update(ConnectorCredentialPair)
        .where(ConnectorCredentialPair.id == pair_id)
        .values(access_type=access_type, status=status)
    )
    if in_node_acl:
        seed.node.external_user_emails = [email for _, email in users.values()]
    unlinked = _make_node(f"unlinked_{uuid4().hex}", seed.node.display_name)
    db_session.add(unlinked)
    db_session.flush()

    listed: set[str] = set()
    found: set[str] = set()
    allowed: set[str] = set()
    for name, (user_id, email) in users.items():
        list_ids = {
            node.id
            for node in _get_accessible_hierarchy_nodes_for_source(
                db_session, DocumentSource.GOOGLE_DRIVE, email, [], user_id
            )
        }
        search_ids = {
            node.id
            for node in _search_accessible_hierarchy_nodes(
                db_session, seed.node.display_name, None, email, [], user_id=user_id
            )
        }
        checked_ids = _filter_accessible_hierarchy_node_ids(
            db_session, [seed.node.id, unlinked.id], email, [], user_id
        )
        for ids, visible in (
            (list_ids, listed),
            (search_ids, found),
            (checked_ids, allowed),
        ):
            assert unlinked.id not in ids
            if seed.node.id in ids:
                visible.add(name)
    assert listed == found == allowed == expected


def test_folder_list_reads_only_the_columns_it_shows(
    db_session: Session,
    connector_access_seed: ConnectorAccessSeed,
    executed_sql: list[str],
) -> None:
    """A list can hold every folder of a source. Full rows, or a pair check
    that Postgres prices for each node, make it slow."""
    seed = connector_access_seed
    executed_sql.clear()
    _get_accessible_hierarchy_nodes_for_source(
        db_session, DocumentSource.GOOGLE_DRIVE, seed.owner_email, [], seed.owner_id
    )
    _search_accessible_hierarchy_nodes(
        db_session,
        seed.node.display_name,
        None,
        seed.owner_email,
        [],
        user_id=seed.owner_id,
    )

    reads = [sql for sql in executed_sql if "hierarchy_node.display_name" in sql]
    assert len(reads) == 2
    for sql in reads:
        assert "external_user_emails" not in sql.split("FROM", 1)[0]
        assert not re.search(r"hierarchy_node_id = hierarchy_node\.id", sql)


def test_id_check_reads_only_the_links_of_its_nodes(
    db_session: Session,
    connector_access_seed: ConnectorAccessSeed,
    executed_sql: list[str],
) -> None:
    seed = connector_access_seed
    executed_sql.clear()
    _filter_accessible_hierarchy_node_ids(
        db_session, [seed.node.id], seed.owner_email, [], seed.owner_id
    )

    (check,) = [sql for sql in executed_sql if "FROM hierarchy_node" in sql]
    assert re.search(
        r"hierarchy_node_by_connector_credential_pair\.hierarchy_node_id IN \(%\(",
        check,
    )


def test_connector_credential_owner_can_access_hierarchy_document(
    db_session: Session,
    connector_access_seed: ConnectorAccessSeed,
) -> None:
    seed = connector_access_seed
    owner_results = get_accessible_documents_for_hierarchy_node_paginated(
        db_session=db_session,
        parent_hierarchy_node_id=seed.node.id,
        user_email=seed.owner_email,
        external_group_ids=[],
        user_id=seed.owner_id,
        limit=10,
    )
    outsider_results = get_accessible_documents_for_hierarchy_node_paginated(
        db_session=db_session,
        parent_hierarchy_node_id=seed.node.id,
        user_email=seed.outsider_email,
        external_group_ids=[],
        user_id=seed.outsider_id,
        limit=10,
    )

    assert seed.document_id in {document.id for document in owner_results}
    assert seed.document_id not in {document.id for document in outsider_results}


@pytest.mark.usefixtures("ee")
def test_connector_user_group_member_can_access_hierarchy_document(
    db_session: Session,
    connector_access_seed: ConnectorAccessSeed,
) -> None:
    seed = connector_access_seed
    member_results = get_accessible_documents_for_hierarchy_node_paginated(
        db_session=db_session,
        parent_hierarchy_node_id=seed.node.id,
        user_email=seed.member_email,
        external_group_ids=[],
        user_id=seed.member_id,
        limit=10,
    )
    outsider_results = get_accessible_documents_for_hierarchy_node_paginated(
        db_session=db_session,
        parent_hierarchy_node_id=seed.node.id,
        user_email=seed.outsider_email,
        external_group_ids=[],
        user_id=seed.outsider_id,
        limit=10,
    )

    assert seed.document_id in {document.id for document in member_results}
    assert seed.document_id not in {document.id for document in outsider_results}


def test_email_filter(
    db_session: Session,
    seeded_nodes: list[HierarchyNode],
) -> None:
    """User email matching should return the email-permissioned node."""
    results = _get_accessible_hierarchy_nodes_for_source(
        db_session,
        source=DocumentSource.GOOGLE_DRIVE,
        user_email="alice@example.com",
        external_group_ids=[],
    )
    result_ids = {n.id for n in results}

    public_node, email_node, group_node, private_node = seeded_nodes
    assert public_node.id in result_ids
    assert email_node.id in result_ids
    assert group_node.id not in result_ids
    assert private_node.id not in result_ids


def test_no_credentials_returns_only_public(
    db_session: Session,
    seeded_nodes: list[HierarchyNode],
) -> None:
    """With no email and no groups, only public nodes should be returned."""
    results = _get_accessible_hierarchy_nodes_for_source(
        db_session,
        source=DocumentSource.GOOGLE_DRIVE,
        user_email="",
        external_group_ids=[],
    )
    result_ids = {n.id for n in results}

    public_node, email_node, group_node, private_node = seeded_nodes
    assert public_node.id in result_ids
    assert email_node.id not in result_ids
    assert group_node.id not in result_ids
    assert private_node.id not in result_ids


def test_combined_email_and_group(
    db_session: Session,
    seeded_nodes: list[HierarchyNode],
) -> None:
    """Both email and group filters should apply together via OR."""
    results = _get_accessible_hierarchy_nodes_for_source(
        db_session,
        source=DocumentSource.GOOGLE_DRIVE,
        user_email="alice@example.com",
        external_group_ids=["group_design"],
    )
    result_ids = {n.id for n in results}

    public_node, email_node, group_node, private_node = seeded_nodes
    assert public_node.id in result_ids
    assert email_node.id in result_ids
    assert group_node.id in result_ids
    assert private_node.id not in result_ids


def test_source_node_always_accessible(
    db_session: Session,
) -> None:
    """SOURCE roots are always returned, even when is_public is false."""
    source_node = get_source_hierarchy_node(db_session, DocumentSource.SLACK)
    assert source_node is not None
    original_is_public = source_node.is_public
    source_node.is_public = False

    tag = uuid4().hex[:8]
    private_child = HierarchyNode(
        raw_node_id=f"private_child_{tag}",
        display_name=f"Private Child {tag}",
        source=DocumentSource.SLACK,
        node_type=HierarchyNodeType.CHANNEL,
        is_public=False,
    )
    db_session.add(private_child)
    db_session.flush()

    try:
        results = _get_accessible_hierarchy_nodes_for_source(
            db_session,
            source=DocumentSource.SLACK,
            user_email="",
            external_group_ids=[],
        )
        result_ids = {n.id for n in results}
        assert source_node.id in result_ids
        assert private_child.id not in result_ids
    finally:
        source_node.is_public = original_is_public
        db_session.delete(private_child)
        db_session.commit()
