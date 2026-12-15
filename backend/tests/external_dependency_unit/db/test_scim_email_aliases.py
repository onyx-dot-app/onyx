"""An address the IdP lists for a SCIM user, other than the one they sign in
with, is stored under the user in Confluence and Jira permissions, so the
user gets the access the source grants that address."""

from collections.abc import Generator
from dataclasses import dataclass, field
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ee.onyx.db.scim import fetch_scim_email_aliases
from ee.onyx.server.scim.models import ScimEmail
from ee.onyx.server.scim.providers.base import serialize_emails
from onyx.access.models import ExternalAccess
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document as ConnectorDocument
from onyx.connectors.models import IndexAttemptMetadata, TextSection
from onyx.db.enums import AccessType, AccountType
from onyx.db.models import (
    ConnectorCredentialPair,
    Document,
    DocumentByConnectorCredentialPair,
    ScimUserMapping,
    User,
)
from onyx.indexing.indexing_pipeline import index_doc_batch_prepare
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    get_doc_row,
    make_cc_pair,
)

pytestmark = pytest.mark.usefixtures("enable_ee", "tenant_context")


def _address() -> str:
    return f"alex.smith.{uuid4().hex[:8]}@atlassian.example.com"


@dataclass
class Seed:
    db_session: Session
    cc_pair: ConnectorCredentialPair
    users: list[User] = field(default_factory=list)
    doc_ids: list[str] = field(default_factory=list)

    def new_user(self, *other_addresses: str) -> User:
        user = create_test_user(
            self.db_session, "scim_alias", assign_default_group=False
        )
        self.users.append(user)
        self.list_addresses(user, *other_addresses)
        return user

    def list_addresses(self, user: User, *other_addresses: str) -> None:
        """Store what an IdP sends: the sign-in email first, then the others."""
        emails = serialize_emails(
            [
                ScimEmail(value=user.email, type="work", primary=True),
                *(
                    ScimEmail(value=address, type="other")
                    for address in other_addresses
                ),
            ]
        )
        mapping = (
            self.db_session.query(ScimUserMapping)
            .filter_by(user_id=user.id)
            .one_or_none()
        )
        if mapping is None:
            mapping = ScimUserMapping(
                external_id=f"idp-{uuid4().hex}",
                user_id=user.id,
                scim_username=user.email,
            )
            self.db_session.add(mapping)
        mapping.scim_emails_json = emails
        self.db_session.commit()

    def index_doc_naming(self, address: str, doc_id: str | None = None) -> str:
        doc_id = doc_id or f"scim-alias-doc-{uuid4().hex}"
        if doc_id not in self.doc_ids:
            self.doc_ids.append(doc_id)
        index_doc_batch_prepare(
            documents=[
                ConnectorDocument(
                    id=doc_id,
                    source=self.cc_pair.connector.source,
                    semantic_identifier=doc_id,
                    sections=[TextSection(text="content", link=None)],
                    metadata={},
                    external_access=ExternalAccess(
                        external_user_emails={address},
                        external_user_group_ids=set(),
                        is_public=False,
                    ),
                )
            ],
            index_attempt_metadata=IndexAttemptMetadata(
                connector_id=self.cc_pair.connector_id,
                credential_id=self.cc_pair.credential_id,
            ),
            db_session=self.db_session,
        )
        self.db_session.commit()
        return doc_id

    def stored_emails(self, doc_id: str) -> set[str]:
        row = get_doc_row(self.db_session, doc_id)
        assert row is not None
        return set(row.external_user_emails or [])


def _seed(db_session: Session, source: DocumentSource) -> Generator[Seed, None, None]:
    cc_pair = make_cc_pair(db_session, source=source)
    cc_pair.access_type = AccessType.SYNC
    db_session.commit()
    seed = Seed(db_session, cc_pair)
    try:
        yield seed
    finally:
        db_session.rollback()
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
        delete_test_user(db_session, *seed.users)
        db_session.commit()
        cleanup_cc_pair(db_session, cc_pair)


@pytest.fixture
def confluence(db_session: Session) -> Generator[Seed, None, None]:
    yield from _seed(db_session, DocumentSource.CONFLUENCE)


@pytest.fixture
def google_drive(db_session: Session) -> Generator[Seed, None, None]:
    yield from _seed(db_session, DocumentSource.GOOGLE_DRIVE)


def test_an_address_the_idp_lists_is_stored_under_the_user_until_it_stops(
    confluence: Seed,
) -> None:
    address = _address()
    user = confluence.new_user(address.upper())

    doc_id = confluence.index_doc_naming(address)
    assert confluence.stored_emails(doc_id) == {user.email}

    confluence.list_addresses(user)
    confluence.index_doc_naming(address, doc_id)
    assert confluence.stored_emails(doc_id) == {address}


def test_only_sources_that_resync_everything_use_the_idp_addresses(
    google_drive: Seed,
) -> None:
    address = _address()
    google_drive.new_user(address)

    assert (
        fetch_scim_email_aliases(google_drive.db_session, DocumentSource.GOOGLE_DRIVE)
        == {}
    )
    doc_id = google_drive.index_doc_naming(address)
    assert google_drive.stored_emails(doc_id) == {address}


def test_an_address_two_users_list_or_an_account_signs_in_with_is_not_matched(
    confluence: Seed,
) -> None:
    shared, owned, placeholder_address = _address(), _address(), _address()
    signs_in = confluence.new_user()
    first = confluence.new_user(shared, owned)
    second = confluence.new_user(shared, signs_in.email, placeholder_address)
    placeholder = confluence.new_user()
    placeholder.email = placeholder_address
    placeholder.account_type = AccountType.EXT_PERM_USER
    confluence.db_session.commit()

    aliases = fetch_scim_email_aliases(confluence.db_session, DocumentSource.CONFLUENCE)

    assert shared not in aliases
    assert signs_in.email.lower() not in aliases
    assert aliases[owned] == first.email
    assert aliases[placeholder_address] == second.email
