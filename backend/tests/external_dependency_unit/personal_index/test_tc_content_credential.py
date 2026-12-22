"""A template with an admin content credential (F11): creation makes the
content pair, the credential is checked and fixed, and template delete and
edit fan-out reach the content pair. Postgres only; the source is the fake
listing re-check connector."""

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from ee.onyx.personal_index.templates import (
    create_template__no_commit,
    delete_template__no_commit,
)
from ee.onyx.server.personal_index.models import TemplateCreateRequest
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import InputType
from onyx.db.connector import fetch_live_template_pairs
from onyx.db.credentials import swap_cc_pair_credential__no_commit
from onyx.db.enums import AccessType, CCPairRole, ConnectorCredentialPairStatus
from onyx.db.models import Connector, ConnectorCredentialPair, Credential, User
from onyx.db.personal_index import get_content_pair
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    MOCK_RECHECK_SOURCE,
    FakeListingRecheckConnector,
    connect_user,
    create_oauth_integration,
    delete_integration_rows,
    fake_listing_connector,
    fake_recheck_connector,
)

TENANT_ID = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
_ALLOWED = "ee.onyx.personal_index.templates.validate_connector_allowed"


@dataclass
class Setup:
    integration_id: int
    admin: User
    alice: User
    admin_credential: Credential
    credential_ids: list[int]

    def request(self, **overrides: Any) -> TemplateCreateRequest:
        fields: dict[str, Any] = {
            "name": f"pi-tc11-{uuid4().hex[:8]}",
            "source": MOCK_RECHECK_SOURCE,
            "input_type": InputType.POLL,
            "connector_specific_config": {},
            "integration_id": self.integration_id,
            "connect_public": True,
            "content_credential_id": self.admin_credential.id,
        }
        return TemplateCreateRequest(**(fields | overrides))


def _credential(
    db_session: Session,
    setup_ids: list[int],
    owner: User,
    source: DocumentSource = MOCK_RECHECK_SOURCE,
    credential_json: dict[str, Any] | None = None,
) -> Credential:
    credential = Credential(
        source=source,
        credential_json=(
            {"admin_token": "x"} if credential_json is None else credential_json
        ),
        user_id=owner.id,
        admin_public=False,
    )
    db_session.add(credential)
    db_session.flush()
    setup_ids.append(credential.id)
    return credential


@pytest.fixture
def setup(
    db_session: Session,
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> Generator[Setup, None, None]:
    admin = make_test_user("pi_tc11_admin", is_admin=True)
    alice = make_test_user("pi_tc11_alice")
    integration_id = create_oauth_integration(db_session).id
    credential_ids: list[int] = []
    try:
        admin_credential = _credential(db_session, credential_ids, admin)
        db_session.commit()
        with patch(_ALLOWED):
            yield Setup(
                integration_id=integration_id,
                admin=admin,
                alice=alice,
                admin_credential=admin_credential,
                credential_ids=credential_ids,
            )
    finally:
        db_session.rollback()
        delete_integration_rows(db_session, integration_id)
        for credential in db_session.scalars(
            select(Credential).where(Credential.id.in_(credential_ids))
        ):
            db_session.delete(credential)
        db_session.commit()


def _refusal(
    db_session: Session, setup: Setup, request: TemplateCreateRequest
) -> OnyxError:
    with pytest.raises(OnyxError) as exc:
        create_template__no_commit(db_session, request, setup.admin)
    db_session.rollback()
    return exc.value


def test_create_makes_the_content_pair(db_session: Session, setup: Setup) -> None:
    with fake_listing_connector():
        template = create_template__no_commit(
            db_session, setup.request(relist_freq=3600), setup.admin
        )
    db_session.commit()

    assert template.relist_freq == 3600
    content_pair = get_content_pair(db_session, template.id)
    assert content_pair is not None
    assert content_pair.role == CCPairRole.CONTENT
    assert content_pair.access_type == AccessType.PERSONAL
    assert content_pair.credential_id == setup.admin_credential.id
    assert content_pair.creator_id == setup.admin.id
    assert content_pair.status == ConnectorCredentialPairStatus.SCHEDULED
    assert content_pair.name == f"{template.name} (content)"


def test_create_stores_the_content_credential_workspace(
    db_session: Session, setup: Setup
) -> None:
    """A user pair whose sign-in reads another workspace is refused later
    (``ensure_listing_workspace``)."""
    with (
        fake_listing_connector(),
        patch.object(
            FakeListingRecheckConnector,
            "personal_index_workspace",
            lambda _self: "workspace-a",
        ),
    ):
        template = create_template__no_commit(db_session, setup.request(), setup.admin)
    db_session.commit()
    assert template.content_workspace == "workspace-a"


def test_create_without_a_content_credential_makes_no_content_pair(
    db_session: Session, setup: Setup
) -> None:
    with fake_recheck_connector():
        template = create_template__no_commit(
            db_session, setup.request(content_credential_id=None), setup.admin
        )
    db_session.commit()
    assert get_content_pair(db_session, template.id) is None
    assert template.relist_freq is None


def test_create_refuses_relist_freq_without_a_content_credential(
    db_session: Session, setup: Setup
) -> None:
    with fake_listing_connector():
        error = _refusal(
            db_session,
            setup,
            setup.request(content_credential_id=None, relist_freq=3600),
        )
    assert error.error_code == OnyxErrorCode.INVALID_INPUT


def test_create_refuses_a_source_that_cannot_list_with_the_user_token(
    db_session: Session, setup: Setup
) -> None:
    with fake_recheck_connector():
        error = _refusal(db_session, setup, setup.request())
    assert error.error_code == OnyxErrorCode.INVALID_INPUT
    assert "cannot take an admin content credential" in error.detail


def test_create_refuses_a_bad_content_credential(
    db_session: Session, setup: Setup
) -> None:
    other_source = _credential(
        db_session, setup.credential_ids, setup.admin, DocumentSource.WEB
    )
    # A user's sign-in: no credential_json.
    sign_in = Credential(
        source=MOCK_RECHECK_SOURCE,
        credential_json=None,
        user_id=setup.admin.id,
        admin_public=False,
    )
    db_session.add(sign_in)
    db_session.flush()
    setup.credential_ids.append(sign_in.id)
    alices = _credential(db_session, setup.credential_ids, setup.alice)
    db_session.commit()

    with fake_listing_connector():
        for credential_id, code in (
            (other_source.id, OnyxErrorCode.INVALID_INPUT),
            (sign_in.id, OnyxErrorCode.INVALID_INPUT),
            (alices.id, OnyxErrorCode.NOT_FOUND),
            (-1, OnyxErrorCode.NOT_FOUND),
        ):
            error = _refusal(
                db_session, setup, setup.request(content_credential_id=credential_id)
            )
            assert error.error_code == code, credential_id
    assert (
        db_session.scalar(
            select(Connector.id).where(Connector.integration_id == setup.integration_id)
        )
        is None
    )


def test_content_pair_is_a_template_child(db_session: Session, setup: Setup) -> None:
    """Edit fan-out reaches the content pair; its credential cannot be
    swapped; template delete sets it to DELETING."""
    with fake_listing_connector():
        template = create_template__no_commit(db_session, setup.request(), setup.admin)
    alice_pair = connect_user(db_session, template, setup.alice.id, setup.alice.email)
    db_session.commit()
    content_pair = get_content_pair(db_session, template.id)
    assert content_pair is not None

    assert {pair.id for pair in fetch_live_template_pairs(db_session, template.id)} == {
        alice_pair.id,
        content_pair.id,
    }

    with pytest.raises(OnyxError) as exc:
        swap_cc_pair_credential__no_commit(
            db_session,
            content_pair,
            _credential(db_session, setup.credential_ids, setup.admin),
        )
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
    db_session.rollback()

    with patch("onyx.db.deletion_attempt.RedisConnector"):
        assert delete_template__no_commit(db_session, TENANT_ID, template.id) is False
    db_session.commit()
    db_session.expire_all()
    statuses = {
        pair.id: pair.status
        for pair in db_session.scalars(
            select(ConnectorCredentialPair).where(
                ConnectorCredentialPair.connector_id == template.id
            )
        )
    }
    assert statuses == {
        alice_pair.id: ConnectorCredentialPairStatus.DELETING,
        content_pair.id: ConnectorCredentialPairStatus.DELETING,
    }
