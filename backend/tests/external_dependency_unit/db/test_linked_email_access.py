"""Synced ACLs and external group memberships that name a user's linked
address grant the user access, and stop granting it when the link goes, also
when another account starts to sign in with the address. SCIM keeps a user's
links in step with the addresses the IdP lists."""

import contextvars
import threading
from collections.abc import Generator
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.db.external_perm import ExternalUserGroup, upsert_external_groups
from ee.onyx.db.scim import ScimDAL
from ee.onyx.db.user_linked_email import (
    fetch_linked_emails,
    replace_linked_emails__no_commit,
)
from ee.onyx.server.scim.models import ScimEmail, ScimMappingFields
from ee.onyx.server.scim.providers.base import serialize_emails
from onyx.access.access import get_acl_for_user
from onyx.access.hierarchy_access import get_user_external_group_ids
from onyx.access.models import ExternalAccess
from onyx.access.utils import (
    build_ext_group_name_for_onyx,
    prefix_external_group,
    prefix_user_email,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document as ConnectorDocument
from onyx.connectors.models import IndexAttemptMetadata
from onyx.db.document import upsert_document_by_connector_credential_pair
from onyx.db.document_access import get_accessible_documents_by_ids
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccessType, AccountType, LinkedEmailSource
from onyx.db.models import (
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
    ScimUserMapping,
    User,
    User__ExternalUserGroupId,
)
from onyx.db.users import get_user_by_email
from onyx.indexing.indexing_pipeline import _upsert_documents_in_db
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

pytestmark = pytest.mark.usefixtures("enable_ee", "tenant_context")

SOURCE = DocumentSource.BOX


def _linked_address() -> str:
    return f"alex.smith.{uuid4().hex[:8]}@atlassian.example.com"


@dataclass
class Seed:
    db_session: Session
    cc_pair: ConnectorCredentialPair
    owner: User
    linked_address: str
    users: list[User] = field(default_factory=list)
    doc_ids: list[str] = field(default_factory=list)

    def new_user(self, prefix: str) -> User:
        user = create_test_user(self.db_session, prefix, assign_default_group=False)
        self.users.append(user)
        return user

    def link(self, user: User, *addresses: str) -> None:
        replace_linked_emails__no_commit(
            self.db_session, user.id, LinkedEmailSource.SCIM, addresses
        )
        self.db_session.commit()

    def links(self, user: User) -> set[str]:
        return set(fetch_linked_emails(self.db_session, user.id))

    def index_doc_for(self, email: str) -> str:
        doc_id = f"linked-email-doc-{uuid4().hex}"
        self.doc_ids.append(doc_id)
        _upsert_documents_in_db(
            [
                ConnectorDocument(
                    id=doc_id,
                    source=SOURCE,
                    sections=[],
                    semantic_identifier=doc_id,
                    metadata={},
                    external_access=ExternalAccess(
                        external_user_emails={email},
                        external_user_group_ids=set(),
                        is_public=False,
                    ),
                )
            ],
            IndexAttemptMetadata(
                connector_id=self.cc_pair.connector_id,
                credential_id=self.cc_pair.credential_id,
            ),
            self.db_session,
        )
        upsert_document_by_connector_credential_pair(
            self.db_session,
            self.cc_pair.connector_id,
            self.cc_pair.credential_id,
            [doc_id],
        )
        self.db_session.commit()
        return doc_id

    def can_read(self, user: User, doc_id: str) -> bool:
        return bool(
            get_accessible_documents_by_ids(
                self.db_session,
                [doc_id],
                user.email,
                get_user_external_group_ids(self.db_session, user),
                user_id=user.id,
                prior_emails=user.prior_emails,
            )
        )


@pytest.fixture
def seed(db_session: Session) -> Generator[Seed, None, None]:
    cc_pair = make_cc_pair(db_session, source=SOURCE)
    cc_pair.access_type = AccessType.SYNC
    owner = create_test_user(db_session, "linked_owner", assign_default_group=False)
    seed = Seed(db_session, cc_pair, owner, _linked_address(), users=[owner])
    seed.link(owner, seed.linked_address)
    try:
        yield seed
    finally:
        db_session.rollback()
        db_session.execute(
            delete(User__ExternalUserGroupId).where(
                User__ExternalUserGroupId.cc_pair_id == cc_pair.id
            )
        )
        db_session.execute(
            delete(DocumentByConnectorCredentialPair).where(
                DocumentByConnectorCredentialPair.id.in_(seed.doc_ids)
            )
        )
        db_session.execute(delete(Document).where(Document.id.in_(seed.doc_ids)))
        db_session.execute(
            delete(ScimUserMapping).where(
                ScimUserMapping.user_id.in_([user.id for user in seed.users])
            )
        )
        placeholder = get_user_by_email(seed.linked_address, db_session)
        delete_test_user(
            db_session, *seed.users, *([placeholder] if placeholder else [])
        )
        db_session.commit()
        cleanup_cc_pair(db_session, cc_pair)


def test_a_linked_address_grants_access_until_the_link_goes(seed: Seed) -> None:
    doc_id = seed.index_doc_for(seed.linked_address)
    group_id = f"Linked-Group-{uuid4().hex[:8]}"
    upsert_external_groups(
        seed.db_session,
        seed.cc_pair.id,
        [ExternalUserGroup(id=group_id, user_emails=[seed.linked_address])],
        SOURCE,
    )
    seed.db_session.commit()
    stored_group = prefix_external_group(
        build_ext_group_name_for_onyx(group_id, SOURCE)
    )

    acl = get_acl_for_user(seed.owner, seed.db_session)
    assert prefix_user_email(seed.linked_address) in acl
    assert stored_group in acl
    assert seed.can_read(seed.owner, doc_id)

    seed.link(seed.owner)

    acl = get_acl_for_user(seed.owner, seed.db_session)
    assert prefix_user_email(seed.linked_address) not in acl
    assert stored_group not in acl
    assert not seed.can_read(seed.owner, doc_id)


def test_a_linked_address_grants_nothing_to_other_users(seed: Seed) -> None:
    doc_id = seed.index_doc_for(seed.linked_address)
    other = seed.new_user("linked_other")

    assert prefix_user_email(seed.linked_address) not in get_acl_for_user(
        other, seed.db_session
    )
    assert not seed.can_read(other, doc_id)


def test_replacing_links_skips_addresses_another_account_holds(seed: Seed) -> None:
    other = seed.new_user("linked_other")
    placeholder = create_test_user(
        seed.db_session, "linked_placeholder", account_type=AccountType.EXT_PERM_USER
    )
    seed.users.append(placeholder)
    new_address = _linked_address()

    seed.link(
        other, seed.linked_address, seed.owner.email, placeholder.email, new_address
    )

    # Addresses the owner holds stay the owner's. A placeholder's address is
    # not held.
    assert seed.links(other) == {placeholder.email.lower(), new_address}
    assert seed.links(seed.owner) == {seed.linked_address}

    seed.link(other, new_address)
    assert seed.links(other) == {new_address}


def test_scim_links_every_listed_address_but_the_login_email(seed: Seed) -> None:
    user = seed.new_user("linked_scim")
    first_address, second_address = _linked_address(), _linked_address()
    dal = ScimDAL(seed.db_session)

    def provision(*addresses: str) -> None:
        emails = [ScimEmail(value=user.email, type="work", primary=True)] + [
            ScimEmail(value=address, type="other") for address in addresses
        ]
        dal.sync_user_external_id(
            user.id,
            f"ext-{user.id}",
            fields=ScimMappingFields(scim_emails_json=serialize_emails(emails)),
        )
        dal.commit()

    provision(first_address)
    assert seed.links(user) == {first_address}

    provision(second_address)
    assert seed.links(user) == {second_address}

    mapping = dal.get_user_mapping_by_user_id(user.id)
    assert mapping is not None
    adopter = seed.new_user("linked_adopter")
    dal.reassign_user_mapping(mapping, adopter.id)
    dal.commit()
    assert seed.links(user) == set()
    assert seed.links(adopter) == {second_address}

    dal.delete_user_mapping(mapping.id)
    dal.commit()
    assert seed.links(adopter) == set()


def test_an_account_that_signs_in_with_a_linked_address_releases_it(
    seed: Seed,
) -> None:
    placeholder = create_test_user(
        seed.db_session, "linked_placeholder", account_type=AccountType.EXT_PERM_USER
    )
    seed.users.append(placeholder)
    seed.link(seed.owner, seed.linked_address, placeholder.email)
    seed.db_session.commit()

    # Permission sync makes placeholders for linked addresses. They keep the link.
    sync_placeholder = create_test_user(
        seed.db_session, "linked_sync", account_type=AccountType.EXT_PERM_USER
    )
    seed.users.append(sync_placeholder)
    sync_placeholder.email = seed.linked_address
    seed.db_session.commit()
    assert seed.links(seed.owner) == {seed.linked_address, placeholder.email}

    sync_placeholder.email = f"released-{uuid4().hex[:8]}@example.com"
    seed.db_session.commit()
    signed_up = seed.new_user("linked_signup")
    signed_up.email = seed.linked_address
    seed.db_session.commit()
    assert seed.links(seed.owner) == {placeholder.email}

    placeholder.account_type = AccountType.STANDARD
    seed.db_session.commit()
    assert seed.links(seed.owner) == set()


def test_a_claim_waits_for_a_link_in_flight_and_then_releases_it(
    seed: Seed,
) -> None:
    address = _linked_address()
    claimant_ids: list[UUID] = []

    def claim() -> None:
        with get_session_with_current_tenant() as session:
            claimant = create_test_user(
                session, "linked_claimant", assign_default_group=False
            )
            claimant_ids.append(claimant.id)
            claimant.email = address
            session.commit()

    with get_session_with_current_tenant() as linker:
        replace_linked_emails__no_commit(
            linker, seed.owner.id, LinkedEmailSource.SCIM, [address]
        )
        claimer = threading.Thread(target=contextvars.copy_context().run, args=(claim,))
        claimer.start()
        claimer.join(timeout=2)
        claim_waited = claimer.is_alive()
        linker.commit()
    claimer.join(timeout=30)
    seed.users.extend(
        user
        for user_id in claimant_ids
        if (user := seed.db_session.get(User, user_id)) is not None
    )
    seed.db_session.expire_all()

    # The claim holds until the link commits, so it cannot miss the link.
    assert claim_waited
    assert not claimer.is_alive()
    assert address not in seed.links(seed.owner)


def test_concurrent_link_writes_for_one_user_do_not_both_stick(
    seed: Seed,
) -> None:
    first_address, second_address = _linked_address(), _linked_address()

    def replace_with_second() -> None:
        with get_session_with_current_tenant() as session:
            replace_linked_emails__no_commit(
                session, seed.owner.id, LinkedEmailSource.SCIM, [second_address]
            )
            session.commit()

    with get_session_with_current_tenant() as writer:
        replace_linked_emails__no_commit(
            writer, seed.owner.id, LinkedEmailSource.SCIM, [first_address]
        )
        second_writer = threading.Thread(
            target=contextvars.copy_context().run, args=(replace_with_second,)
        )
        second_writer.start()
        second_writer.join(timeout=2)
        second_waited = second_writer.is_alive()
        writer.commit()
    second_writer.join(timeout=30)
    seed.db_session.expire_all()

    # The second write holds until the first commits, then replaces it.
    assert second_waited
    assert not second_writer.is_alive()
    assert seed.links(seed.owner) == {second_address}
