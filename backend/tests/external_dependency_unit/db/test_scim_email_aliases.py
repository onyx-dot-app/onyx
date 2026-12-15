"""An address the IdP lists for a SCIM user, other than the one they sign in
with, is stored under the user in synced permissions, so the user gets the
access the source grants that address."""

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
from onyx.db.enums import AccessType, AccountType, ConnectorCredentialPairStatus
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
    # Paused, so a running stack's beat does not index or sync it.
    cc_pair.status = ConnectorCredentialPairStatus.PAUSED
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


@pytest.fixture(params=[DocumentSource.CONFLUENCE, DocumentSource.GOOGLE_DRIVE])
def seed(
    db_session: Session, request: pytest.FixtureRequest
) -> Generator[Seed, None, None]:
    yield from _seed(db_session, request.param)


def test_an_address_the_idp_lists_is_stored_under_the_user_until_it_stops(
    seed: Seed,
) -> None:
    address = _address()
    user = seed.new_user(address.upper())

    doc_id = seed.index_doc_naming(address)
    assert seed.stored_emails(doc_id) == {user.email}

    seed.list_addresses(user)
    seed.index_doc_naming(address, doc_id)
    assert seed.stored_emails(doc_id) == {address}


def test_an_address_two_users_list_or_an_account_signs_in_with_is_not_matched(
    seed: Seed,
) -> None:
    shared, owned, placeholder_address = _address(), _address(), _address()
    signs_in = seed.new_user()
    first = seed.new_user(shared, owned)
    second = seed.new_user(shared, signs_in.email, placeholder_address)
    placeholder = seed.new_user()
    placeholder.email = placeholder_address
    placeholder.account_type = AccountType.EXT_PERM_USER
    seed.db_session.commit()

    aliases = fetch_scim_email_aliases(seed.db_session)

    assert shared not in aliases
    assert signs_in.email.lower() not in aliases
    assert aliases[owned] == first.email
    assert aliases[placeholder_address] == second.email


def test_a_renamed_users_only_address_is_not_given_to_another_user(
    seed: Seed,
) -> None:
    renamed = seed.new_user()
    old_address = renamed.email
    renamed.email = _address()
    seed.new_user(old_address)
    seed.db_session.commit()

    assert old_address.lower() not in fetch_scim_email_aliases(seed.db_session)
