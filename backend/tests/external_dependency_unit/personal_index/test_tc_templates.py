"""Personal index templates (F3): creation, user pairs, document sets,
template delete, the deletion rule, credential association, and template
edits. Rows are committed (edit apply commits) and deleted after each test.
"""

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from ee.onyx.db.community_downgrade import make_all_cc_pairs_public__no_commit
from ee.onyx.db.connector_manage_access import (
    lock_cc_pairs_for_manage_access__no_commit,
)
from ee.onyx.personal_index import templates as templates_module
from ee.onyx.personal_index.templates import (
    create_template__no_commit,
    create_template_user_pair__no_commit,
    delete_all_personal_index_data__no_commit,
    delete_template__no_commit,
    template_child_pair_ids,
    update_connect_settings__no_commit,
)
from ee.onyx.server.personal_index.models import (
    ConnectSettingsUpdateRequest,
    TemplateCreateRequest,
)
from onyx.background.celery.tasks.connector_deletion.tasks import (
    connector_goes_with_last_pair,
)
from onyx.configs.constants import PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S, DocumentSource
from onyx.connectors.capability_checks.models import ProposedPairingValidation
from onyx.connectors.edit_plan.models import (
    EditPlanChoices,
    EditStepKind,
    ProposedTemplateState,
    ReconciliationOption,
)
from onyx.connectors.edit_plan.state import fetch_current_pair_state
from onyx.connectors.edit_plan.template import (
    apply_template_edit,
    plan_template_edit,
)
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.mock_connector.connector import MockConnector
from onyx.connectors.models import InputType
from onyx.connectors.personal_index import build as personal_index_build
from onyx.connectors.personal_index.token_source import IntegrationTokenSource
from onyx.db.connector import (
    connector_by_name_source_exists,
    fetch_connector_names_for_integration,
    rename_template_user_pairs__no_commit,
    user_pair_name,
)
from onyx.db.connector_credential_pair import add_credential_to_connector
from onyx.db.credentials import (
    swap_cc_pair_credential__no_commit,
    swap_credentials_connector,
)
from onyx.db.document_set import (
    check_if_cc_pairs_are_owned_by_groups,
    insert_document_set,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    AccessType,
    AccountType,
    CCPairRole,
    ConnectorCredentialPairStatus,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationKind,
)
from onyx.db.models import (
    Connector,
    Connector__ConnectGroup,
    ConnectorCredentialPair,
    Credential,
    DocumentSet,
    DocumentSet__Connector,
    DocumentSet__ConnectorCredentialPair,
    Integration,
    IntegrationConnection,
    User,
    UserGroup,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.service import delete_integration_for_user__no_commit
from onyx.server.features.document_set.models import (
    DocumentSetCreationRequest,
    DocumentSetSummary,
)
from tests.external_dependency_unit.indexing_helpers import make_cc_pair
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    create_content_pair,
)

_TEMPLATE_MODULE = "onyx.connectors.edit_plan.template"
_TEMPLATES_MODULE = "ee.onyx.personal_index.templates"
_CONFLUENCE_CONFIG: dict[str, Any] = {
    "wiki_base": "https://pi-tc.atlassian.net/wiki",
    "is_cloud": True,
}
_DRIVE_CONFIG: dict[str, Any] = {"include_my_drives": True}


@dataclass
class Rows:
    integration: Integration
    alice: User
    bob: User
    group: UserGroup


class Cleanup:
    def __init__(self) -> None:
        self.connector_ids: list[int] = []
        self.document_set_ids: list[int] = []
        self.credential_ids: list[int] = []

    def run(self, db_session: Session, rows: Rows) -> None:
        db_session.rollback()
        db_session.execute(
            delete(DocumentSet__ConnectorCredentialPair).where(
                DocumentSet__ConnectorCredentialPair.document_set_id.in_(
                    self.document_set_ids
                )
            )
        )
        db_session.execute(
            delete(DocumentSet).where(DocumentSet.id.in_(self.document_set_ids))
        )
        db_session.execute(
            delete(ConnectorCredentialPair).where(
                ConnectorCredentialPair.connector_id.in_(self.connector_ids)
            )
        )
        db_session.execute(
            delete(Connector).where(Connector.id.in_(self.connector_ids))
        )
        db_session.execute(
            delete(Credential).where(Credential.id.in_(self.credential_ids))
        )
        db_session.execute(
            delete(IntegrationConnection).where(
                IntegrationConnection.integration_id == rows.integration.id
            )
        )
        db_session.execute(
            delete(Integration).where(Integration.id == rows.integration.id)
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id == rows.group.id))
        db_session.execute(
            delete(User).where(
                User.id.in_(  # ty: ignore[unresolved-attribute]
                    [rows.alice.id, rows.bob.id]
                )
            )
        )
        db_session.commit()


def _user(db_session: Session, prefix: str) -> User:
    user = User(
        id=uuid4(),
        email=f"{prefix}_{uuid4().hex[:8]}@example.com",
        hashed_password="unused",
        is_active=True,
        is_superuser=False,
        is_verified=True,
        account_type=AccountType.STANDARD,
    )
    db_session.add(user)
    return user


@pytest.fixture
def rows(db_session: Session) -> Generator[tuple[Rows, Cleanup], None, None]:
    db_session.rollback()
    integration = Integration(
        kind=IntegrationKind.MCP,
        name=f"pi-tc-{uuid4().hex[:8]}",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
    )
    group = UserGroup(name=f"pi-tc-{uuid4().hex[:8]}")
    db_session.add_all([integration, group])
    created = Rows(
        integration=integration,
        alice=_user(db_session, "pi_tc_alice"),
        bob=_user(db_session, "pi_tc_bob"),
        group=group,
    )
    db_session.commit()
    cleanup = Cleanup()
    try:
        yield created, cleanup
    finally:
        cleanup.run(db_session, created)


def _template(
    db_session: Session, rows: Rows, cleanup: Cleanup, **overrides: Any
) -> Connector:
    fields: dict[str, Any] = {
        "name": f"pi-tc-{uuid4().hex[:8]}",
        "source": DocumentSource.GOOGLE_DRIVE,
        "input_type": InputType.POLL,
        "connector_specific_config": _DRIVE_CONFIG,
        "integration_id": rows.integration.id,
        "connect_group_ids": [rows.group.id],
    }
    request = TemplateCreateRequest(**(fields | overrides))
    # Drive and Confluence get the re-check interface in later PRs; the
    # template rules under test do not depend on it.
    with patch(f"{_TEMPLATES_MODULE}.is_personal_index_eligible", return_value=True):
        template = create_template__no_commit(db_session, request, rows.alice)
    db_session.commit()
    cleanup.connector_ids.append(template.id)
    return template


def _user_pair(
    db_session: Session, template: Connector, user: User, cleanup: Cleanup
) -> ConnectorCredentialPair:
    connection = IntegrationConnection(
        integration_id=template.integration_id,
        user_id=user.id,
        secret={"access_token": "unused"},
        status=IntegrationConnectionStatus.CONNECTED,
    )
    db_session.add(connection)
    db_session.flush()
    credential = Credential(
        source=template.source,
        credential_json=None,
        user_id=user.id,
        admin_public=False,
        integration_connection_id=connection.id,
    )
    db_session.add(credential)
    db_session.flush()
    cleanup.credential_ids.append(credential.id)
    cc_pair = create_template_user_pair__no_commit(
        db_session, template, user, credential
    )
    db_session.commit()
    return cc_pair


def _document_set(
    db_session: Session,
    cleanup: Cleanup,
    *,
    cc_pair_ids: list[int],
    template_connector_ids: list[int],
) -> DocumentSet:
    document_set, _ = insert_document_set(
        DocumentSetCreationRequest(
            name=f"pi-tc-{uuid4().hex[:8]}",
            description="",
            cc_pair_ids=cc_pair_ids,
            template_connector_ids=template_connector_ids,
            is_public=True,
        ),
        user_id=None,
        db_session=db_session,
    )
    cleanup.document_set_ids.append(document_set.id)
    return document_set


def _set_pair_ids(db_session: Session, document_set_id: int) -> set[int]:
    return set(
        db_session.scalars(
            select(
                DocumentSet__ConnectorCredentialPair.connector_credential_pair_id
            ).where(
                DocumentSet__ConnectorCredentialPair.document_set_id == document_set_id,
                DocumentSet__ConnectorCredentialPair.is_current.is_(True),
            )
        )
    )


def test_create_template(db_session: Session, rows: tuple[Rows, Cleanup]) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)

    assert template.pairing_mode.value == "PER_USER"
    assert template.integration_id == created.integration.id
    assert template.connect_enabled is True
    assert template.connect_public is False
    assert template.prune_freq == PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S
    assert list(
        db_session.scalars(
            select(Connector__ConnectGroup.user_group_id).where(
                Connector__ConnectGroup.connector_id == template.id
            )
        )
    ) == [created.group.id]
    assert fetch_connector_names_for_integration(
        db_session, created.integration.id
    ) == [template.name]


def test_create_template_refuses_a_shared_sign_in(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    created.integration.auth_mode = IntegrationAuthMode.SHARED
    db_session.commit()

    with pytest.raises(OnyxError) as exc:
        _template(db_session, created, cleanup)
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT


def test_create_template_refuses_an_unknown_group(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    with pytest.raises(OnyxError) as exc:
        _template(db_session, created, cleanup, connect_group_ids=[-1])
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert exc.value.detail == "User groups [-1] do not exist."
    db_session.rollback()


def test_integration_delete_refuses_an_integration_a_template_uses(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)

    # The shared service, so the MCP, tool and member routes refuse too.
    with (
        patch("onyx.integrations.service.manages_integration", return_value=True),
        pytest.raises(OnyxError) as exc,
    ):
        delete_integration_for_user__no_commit(
            created.alice, created.integration.id, db_session
        )
    assert exc.value.error_code == OnyxErrorCode.CONFLICT
    assert template.name in exc.value.detail
    db_session.rollback()


def test_user_pair_and_connect_settings(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    alice_pair = _user_pair(db_session, template, created.alice, cleanup)

    assert alice_pair.role == CCPairRole.USER
    assert alice_pair.access_type == AccessType.PERSONAL
    assert alice_pair.creator_id == created.alice.id
    assert alice_pair.status == ConnectorCredentialPairStatus.SCHEDULED
    assert alice_pair.name == f"{template.name} ({created.alice.email})"
    assert template_child_pair_ids(db_session, template.id) == [alice_pair.id]

    update_connect_settings__no_commit(
        db_session,
        template.id,
        ConnectSettingsUpdateRequest(connect_enabled=False, connect_group_ids=[]),
    )
    db_session.commit()
    db_session.refresh(template)
    assert template.connect_enabled is False
    assert template.connect_public is False
    assert (
        db_session.scalar(
            select(Connector__ConnectGroup.user_group_id).where(
                Connector__ConnectGroup.connector_id == template.id
            )
        )
        is None
    )
    # The pair stays: turning connect off stops new connections only.
    assert template_child_pair_ids(db_session, template.id) == [alice_pair.id]


def test_document_set_links_the_template(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    alice_pair = _user_pair(db_session, template, created.alice, cleanup)

    document_set = _document_set(
        db_session, cleanup, cc_pair_ids=[], template_connector_ids=[template.id]
    )
    assert _set_pair_ids(db_session, document_set.id) == {alice_pair.id}
    assert list(
        db_session.scalars(
            select(DocumentSet__Connector.connector_id).where(
                DocumentSet__Connector.document_set_id == document_set.id
            )
        )
    ) == [template.id]

    # A user who connects later joins the set, and the set syncs again.
    document_set.is_up_to_date = True
    db_session.commit()
    bob_pair = _user_pair(db_session, template, created.bob, cleanup)
    db_session.refresh(document_set)
    assert _set_pair_ids(db_session, document_set.id) == {alice_pair.id, bob_pair.id}
    assert document_set.is_up_to_date is False


def test_document_set_refuses_a_user_pair_without_its_template(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    alice_pair = _user_pair(db_session, template, created.alice, cleanup)

    with pytest.raises(ValueError, match="Add their template"):
        _document_set(
            db_session, cleanup, cc_pair_ids=[alice_pair.id], template_connector_ids=[]
        )
    db_session.rollback()

    # The frontend may send the template's pairs back with the template.
    document_set = _document_set(
        db_session,
        cleanup,
        cc_pair_ids=[alice_pair.id],
        template_connector_ids=[template.id],
    )
    assert _set_pair_ids(db_session, document_set.id) == {alice_pair.id}


def test_document_set_refuses_a_user_pair_that_is_being_deleted(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    alice_pair = _user_pair(db_session, template, created.alice, cleanup)
    alice_pair.status = ConnectorCredentialPairStatus.DELETING
    db_session.commit()

    with pytest.raises(ValueError, match="being deleted"):
        _document_set(
            db_session,
            cleanup,
            cc_pair_ids=[alice_pair.id],
            template_connector_ids=[template.id],
        )
    db_session.rollback()


def test_document_set_refuses_a_connector_that_is_not_a_template(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    template.deleting_at = template.time_created
    db_session.commit()

    with pytest.raises(ValueError, match="not personal index templates"):
        _document_set(
            db_session, cleanup, cc_pair_ids=[], template_connector_ids=[template.id]
        )
    db_session.rollback()


def test_group_check_skips_user_pairs(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    alice_pair = _user_pair(db_session, template, created.alice, cleanup)

    # A group-restricted set may hold a user pair: it grants only its user.
    check_if_cc_pairs_are_owned_by_groups(
        db_session, cc_pair_ids=[alice_pair.id], group_ids=[created.group.id]
    )


def test_credential_cannot_be_added_to_a_template(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)

    with pytest.raises(OnyxError) as exc:
        add_credential_to_connector(
            db_session,
            user=created.alice,
            connector_id=template.id,
            credential_id=0,
            cc_pair_name="no",
            access_type=AccessType.PERSONAL,
            manage_access={},
        )
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert "personal index template" in exc.value.detail


def test_delete_template_without_pairs_deletes_the_row(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    template_id = template.id

    assert delete_template__no_commit(db_session, "public", template_id) is True
    db_session.commit()
    assert db_session.get(Connector, template_id) is None


def test_delete_template_marks_its_document_sets_for_a_sync(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    """The link cascades with the template row. The sync then deletes a set
    that links nothing else; marked up to date, it would stay forever."""
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    document_set = _document_set(
        db_session, cleanup, cc_pair_ids=[], template_connector_ids=[template.id]
    )
    document_set.is_up_to_date = True
    db_session.commit()

    assert delete_template__no_commit(db_session, "public", template.id) is True
    db_session.commit()
    db_session.refresh(document_set)

    assert document_set.is_up_to_date is False


def test_delete_template_commits_nothing(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    """The caller commits or rolls back the template and every pair as one
    transaction."""
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    alice_pair = _user_pair(db_session, template, created.alice, cleanup)
    bob_pair = _user_pair(db_session, template, created.bob, cleanup)

    assert delete_template__no_commit(db_session, "public", template.id) is False
    db_session.rollback()

    for pair in (alice_pair, bob_pair):
        db_session.refresh(pair)
        assert pair.status != ConnectorCredentialPairStatus.DELETING
    db_session.refresh(template)
    assert template.deleting_at is None


def test_delete_template_with_pairs_deletes_them_first(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    alice_pair = _user_pair(db_session, template, created.alice, cleanup)
    assert connector_goes_with_last_pair(template) is False

    assert delete_template__no_commit(db_session, "public", template.id) is False
    db_session.commit()
    db_session.refresh(template)
    db_session.refresh(alice_pair)

    assert template.deleting_at is not None
    assert template.connect_enabled is False
    assert alice_pair.status == ConnectorCredentialPairStatus.DELETING
    assert connector_goes_with_last_pair(template) is True
    with pytest.raises(OnyxError) as exc:
        update_connect_settings__no_commit(
            db_session, template.id, ConnectSettingsUpdateRequest(connect_enabled=True)
        )
    assert exc.value.error_code == OnyxErrorCode.CONFLICT
    db_session.rollback()


def test_pair_edit_plan_refuses_a_user_pair(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    alice_pair = _user_pair(db_session, template, created.alice, cleanup)

    with pytest.raises(OnyxError) as exc:
        fetch_current_pair_state(db_session, alice_pair.id)
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT


def test_rename_leaves_a_deleting_pair_alone(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    """The deletion task holds a DELETING pair's row and then waits for the
    template row, which a template apply holds: a write to that pair could
    deadlock."""
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    alice_pair = _user_pair(db_session, template, created.alice, cleanup)
    bob_pair = _user_pair(db_session, template, created.bob, cleanup)
    alice_pair.status = ConnectorCredentialPairStatus.DELETING
    db_session.commit()
    old_name = alice_pair.name
    new_name = f"pi-tc-renamed-{uuid4().hex[:8]}"

    rename_template_user_pairs__no_commit(db_session, template.id, new_name)
    db_session.flush()

    assert alice_pair.name == old_name
    assert bob_pair.name == user_pair_name(new_name, created.bob.email)
    db_session.rollback()


def test_template_edit_fans_out_to_every_user_pair(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(
        db_session,
        created,
        cleanup,
        connector_specific_config={
            "include_my_drives": True,
            "shared_folder_urls": "https://drive.google.com/drive/folders/a",
        },
    )
    alice_pair = _user_pair(db_session, template, created.alice, cleanup)
    bob_pair = _user_pair(db_session, template, created.bob, cleanup)
    new_name = f"pi-tc-renamed-{uuid4().hex[:8]}"
    proposed = ProposedTemplateState(
        connector_specific_config=_DRIVE_CONFIG,
        name=new_name,
        prune_freq=template.prune_freq,
    )

    with patch(
        f"{_TEMPLATE_MODULE}.validate_proposed_pairing",
        return_value=ProposedPairingValidation(),
    ) as validate:
        stored = plan_template_edit(
            db_session, connector_id=template.id, proposed=proposed, user=created.alice
        )
    assert validate.call_count == 2
    assert {child.cc_pair_id for child in stored.child_validations} == {
        alice_pair.id,
        bob_pair.id,
    }
    assert stored.validation_blocks_apply is False
    assert stored.plan.field_changes

    with patch(
        f"{_TEMPLATE_MODULE}.validate_and_record_pairing", return_value=True
    ) as record:
        applied = apply_template_edit(
            db_session,
            stored=stored,
            choices=EditPlanChoices(reconciliation=ReconciliationOption.PRUNE),
            user=created.alice,
        )
    assert record.call_count == 2
    assert applied.cc_pair_ids == sorted([alice_pair.id, bob_pair.id])
    assert applied.background_check_cc_pair_ids == []

    db_session.expire_all()
    edited = db_session.get(Connector, template.id)
    assert edited is not None
    assert edited.connector_specific_config == _DRIVE_CONFIG
    assert edited.name == new_name
    assert EditStepKind.PRUNE in {step.kind for step in applied.steps}
    for cc_pair_id, user in (
        (alice_pair.id, created.alice),
        (bob_pair.id, created.bob),
    ):
        cc_pair = db_session.scalars(
            select(ConnectorCredentialPair).where(
                ConnectorCredentialPair.id == cc_pair_id
            )
        ).one()
        assert cc_pair.name == f"{new_name} ({user.email})"
        assert cc_pair.prune_requested_at is not None


def test_template_edit_refuses_a_name_another_connector_has(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    other = _template(db_session, created, cleanup)
    stored = plan_template_edit(
        db_session,
        connector_id=template.id,
        proposed=ProposedTemplateState(
            connector_specific_config=_DRIVE_CONFIG,
            name=other.name,
            prune_freq=template.prune_freq,
        ),
        user=created.alice,
    )

    with pytest.raises(OnyxError) as exc:
        apply_template_edit(
            db_session,
            stored=stored,
            choices=EditPlanChoices(),
            user=created.alice,
        )
    assert exc.value.error_code == OnyxErrorCode.CONFLICT
    db_session.rollback()
    unchanged = db_session.get(Connector, template.id)
    assert unchanged is not None
    assert unchanged.name == template.name


def test_template_edit_blocks_when_every_sampled_pair_fails(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    _user_pair(db_session, template, created.alice, cleanup)
    proposed = ProposedTemplateState(
        connector_specific_config={"include_shared_drives": True},
        name=template.name,
        prune_freq=template.prune_freq,
    )
    failed = ProposedPairingValidation(validation_error="token expired")

    with patch(f"{_TEMPLATE_MODULE}.validate_proposed_pairing", return_value=failed):
        stored = plan_template_edit(
            db_session, connector_id=template.id, proposed=proposed, user=created.alice
        )
    assert stored.validation_blocks_apply is True

    with (
        patch(f"{_TEMPLATE_MODULE}.validate_and_record_pairing", return_value=False),
        pytest.raises(OnyxError) as exc,
    ):
        apply_template_edit(
            db_session, stored=stored, choices=EditPlanChoices(), user=created.alice
        )
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
    db_session.expire_all()
    unchanged = db_session.get(Connector, template.id)
    assert unchanged is not None
    assert unchanged.connector_specific_config == _DRIVE_CONFIG


def test_create_template_refuses_a_source_without_the_recheck_interface(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, _ = rows
    with pytest.raises(OnyxError) as exc:
        create_template__no_commit(
            db_session,
            TemplateCreateRequest(
                name=f"pi-tc-{uuid4().hex[:8]}",
                source=DocumentSource.WEB,
                input_type=InputType.LOAD_STATE,
                connector_specific_config={"base_url": "https://example.com"},
                integration_id=created.integration.id,
            ),
            created.alice,
        )
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert "cannot be a personal index template" in exc.value.detail
    db_session.rollback()


def test_create_template_refuses_a_disabled_source(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    with (
        patch("onyx.connectors.factory.ENABLED_CONNECTOR_TYPES", "confluence"),
        pytest.raises(OnyxError) as exc,
    ):
        _template(db_session, created, cleanup)
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert "disabled" in exc.value.detail
    db_session.rollback()


def _confluence_template(
    db_session: Session, rows: Rows, cleanup: Cleanup
) -> Connector:
    return _template(
        db_session,
        rows,
        cleanup,
        source=DocumentSource.CONFLUENCE,
        connector_specific_config=_CONFLUENCE_CONFIG,
    )


def _moved_site() -> ProposedTemplateState:
    return ProposedTemplateState(
        connector_specific_config=_CONFLUENCE_CONFIG
        | {"wiki_base": "https://elsewhere.atlassian.net/wiki"},
        name=f"pi-tc-{uuid4().hex[:8]}",
        prune_freq=PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S,
    )


def test_template_edit_refuses_a_credential_bound_change_at_plan(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _confluence_template(db_session, created, cleanup)
    _user_pair(db_session, template, created.alice, cleanup)

    with (
        patch(f"{_TEMPLATE_MODULE}.validate_proposed_pairing") as validate,
        pytest.raises(OnyxError) as exc,
    ):
        plan_template_edit(
            db_session,
            connector_id=template.id,
            proposed=_moved_site(),
            user=created.alice,
        )
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert "wiki_base" in exc.value.detail
    # Refused before any user's token is used.
    validate.assert_not_called()


def test_template_edit_refuses_a_credential_bound_change_at_apply(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _confluence_template(db_session, created, cleanup)
    # No user has connected yet, so the plan is allowed.
    stored = plan_template_edit(
        db_session, connector_id=template.id, proposed=_moved_site(), user=created.alice
    )
    _user_pair(db_session, template, created.alice, cleanup)

    with (
        patch(f"{_TEMPLATE_MODULE}.validate_and_record_pairing") as record,
        pytest.raises(OnyxError) as exc,
    ):
        apply_template_edit(
            db_session,
            stored=stored,
            choices=EditPlanChoices(reconciliation=ReconciliationOption.PRUNE),
            user=created.alice,
        )
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
    record.assert_not_called()
    db_session.expire_all()
    unchanged = db_session.get(Connector, template.id)
    assert unchanged is not None
    assert unchanged.connector_specific_config == _CONFLUENCE_CONFIG


def test_credential_swap_refuses_templates_and_user_pairs(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    alice_pair = _user_pair(db_session, template, created.alice, cleanup)
    other = Credential(
        source=template.source,
        credential_json=None,
        user_id=created.alice.id,
        admin_public=False,
    )
    db_session.add(other)
    db_session.commit()
    cleanup.credential_ids.append(other.id)

    with (
        patch(
            "onyx.db.credentials.fetch_credential_by_id_for_user", return_value=other
        ),
        pytest.raises(OnyxError) as exc,
    ):
        swap_credentials_connector(other.id, template.id, created.alice, db_session)
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
    db_session.rollback()

    with pytest.raises(OnyxError) as exc:
        swap_cc_pair_credential__no_commit(db_session, alice_pair, other)
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
    db_session.rollback()


def test_document_set_summary_hides_user_pairs(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    alice_pair = _user_pair(db_session, template, created.alice, cleanup)
    document_set = _document_set(
        db_session, cleanup, cc_pair_ids=[], template_connector_ids=[template.id]
    )
    db_session.refresh(document_set)

    hidden = DocumentSetSummary.from_model(document_set)
    assert hidden.cc_pair_summaries == []
    # The Slack bot privacy alert still sees the private content.
    assert hidden.has_personal_index_content
    shown = DocumentSetSummary.from_model(document_set, include_user_pairs=True)
    assert [summary.id for summary in shown.cc_pair_summaries] == [alice_pair.id]


@pytest.fixture
def downgrade_sees_only_this_test(
    rows: tuple[Rows, Cleanup],
) -> Generator[None, None, None]:
    """The downgrade locks every template and personal index pair. Other
    tests run at the same time on the same database, so a test downgrade
    that locked their rows could deadlock with their teardown. It sees only
    this test's templates and their pairs."""
    _, cleanup = rows
    real_templates = templates_module.fetch_all_template_ids
    real_pairs = templates_module.fetch_live_personal_index_pair_ids

    def _templates(session: Session) -> list[int]:
        return [i for i in real_templates(session) if i in cleanup.connector_ids]

    def _pairs(session: Session) -> list[int]:
        own = set(
            session.scalars(
                select(ConnectorCredentialPair.id).where(
                    ConnectorCredentialPair.connector_id.in_(cleanup.connector_ids)
                )
            )
        )
        return [i for i in real_pairs(session) if i in own]

    with (
        patch.object(
            templates_module, "fetch_all_template_ids", side_effect=_templates
        ),
        patch.object(
            templates_module, "fetch_live_personal_index_pair_ids", side_effect=_pairs
        ),
    ):
        yield


def test_community_downgrade_locks_every_document_set_before_a_template(
    db_session: Session,
    rows: tuple[Rows, Cleanup],
    downgrade_sees_only_this_test: None,  # noqa: ARG001
) -> None:
    """The downgrade keeps each template lock until its one commit. It locks
    the document sets of every template first, in one id order, so it cannot
    wait on a set while it holds a template that a document set edit waits
    on. Rolled back at the end."""
    created, cleanup = rows
    first = _template(db_session, created, cleanup)
    second = _template(db_session, created, cleanup)
    events: list[tuple[str, list[int]]] = []
    real_mark = templates_module.mark_template_document_sets_dirty__no_commit
    real_fetch = templates_module.fetch_template

    def _mark(session: Session, connector_ids: list[int]) -> None:
        events.append(("mark", sorted(connector_ids)))
        real_mark(session, connector_ids)

    def _fetch(session: Session, connector_id: int, **kwargs: Any) -> Any:
        if kwargs.get("for_update"):
            events.append(("lock", [connector_id]))
        return real_fetch(session, connector_id, **kwargs)

    try:
        with (
            patch.object(
                templates_module,
                "mark_template_document_sets_dirty__no_commit",
                side_effect=_mark,
            ),
            patch.object(templates_module, "fetch_template", side_effect=_fetch),
        ):
            delete_all_personal_index_data__no_commit(db_session, "public")
        first_lock = next(i for i, (kind, _) in enumerate(events) if kind == "lock")
        marked_first = {
            connector_id
            for kind, ids in events[:first_lock]
            if kind == "mark"
            for connector_id in ids
        }
        assert {first.id, second.id} <= marked_first
    finally:
        db_session.rollback()


def test_manage_access_does_not_lock_a_user_pair(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    """The downgrade locks the personal index pairs, then the membership
    lock. The manage-access lock takes the membership lock, then the pairs,
    so it must not wait for a personal index pair: that closes a deadlock.
    A personal index pair has no manage access, so it reads as missing."""
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    user_pair = _user_pair(db_session, template, created.alice, cleanup)
    db_session.execute(
        select(ConnectorCredentialPair.id)
        .where(ConnectorCredentialPair.id == user_pair.id)
        .with_for_update()
    )
    try:
        with get_session_with_current_tenant() as other:
            other.execute(text("SET LOCAL lock_timeout = '300ms'"))
            assert (
                lock_cc_pairs_for_manage_access__no_commit(other, [user_pair.id])
                == set()
            )
            other.rollback()
    finally:
        db_session.rollback()


def test_community_downgrade_skips_a_template_deleted_meanwhile(
    db_session: Session,
    rows: tuple[Rows, Cleanup],
    downgrade_sees_only_this_test: None,  # noqa: ARG001
) -> None:
    """An admin delete can remove a template with no pairs after the
    downgrade read the template ids. The downgrade goes on with the others.
    Rolled back at the end."""
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    user_pair = _user_pair(db_session, template, created.alice, cleanup)
    db_session.flush()
    deleted_template_id = template.id + 1_000_000

    try:
        with patch.object(
            templates_module,
            "fetch_all_template_ids",
            return_value=[deleted_template_id, template.id],
        ):
            assert delete_all_personal_index_data__no_commit(db_session, "public")
        db_session.refresh(user_pair)
        assert user_pair.status == ConnectorCredentialPairStatus.DELETING
    finally:
        db_session.rollback()


def test_community_downgrade_deletes_personal_index_pairs_and_makes_none_public(
    db_session: Session,
    rows: tuple[Rows, Cleanup],
    downgrade_sees_only_this_test: None,  # noqa: ARG001
) -> None:
    """The personal index is Enterprise only. The downgrade sets its pairs to
    DELETING and makes only STANDARD pairs public. Rolled back at the end."""
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    user_pair = _user_pair(db_session, template, created.alice, cleanup)
    content_pair = create_content_pair(db_session, template, created.alice.id)
    standard_pair = make_cc_pair(db_session, commit=False)
    standard_pair.access_type = AccessType.PRIVATE
    db_session.flush()

    try:
        assert delete_all_personal_index_data__no_commit(db_session, "public")
        made_public = make_all_cc_pairs_public__no_commit(db_session)
        db_session.flush()

        assert standard_pair.id in made_public
        assert user_pair.id not in made_public
        assert content_pair.id not in made_public
        for pair in (user_pair, content_pair):
            db_session.refresh(pair)
            assert pair.status == ConnectorCredentialPairStatus.DELETING
            assert pair.access_type == AccessType.PERSONAL
        db_session.refresh(standard_pair)
        assert standard_pair.access_type == AccessType.PUBLIC
        db_session.refresh(template)
        assert template.deleting_at is not None
    finally:
        db_session.rollback()


class _IntegrationRefusingConnector(MockConnector):
    """Refuses every integration, as a connector whose instance URL is not
    the host of the integration's OAuth URLs does."""

    def __init__(self, **_config: Any) -> None:
        pass

    def set_integration_token_source(
        self, token_source: IntegrationTokenSource
    ) -> None:
        raise ConnectorValidationError(
            f"Integration {token_source.integration_id} signs in on another host."
        )


def test_create_template_refuses_a_config_the_connector_refuses(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    name = f"pi-tc-{uuid4().hex[:8]}"
    with (
        patch.object(
            personal_index_build,
            "identify_connector_class",
            return_value=_IntegrationRefusingConnector,
        ),
        pytest.raises(OnyxError) as exc,
    ):
        _template(db_session, created, cleanup, name=name)
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert "signs in on another host" in exc.value.detail
    db_session.rollback()
    assert not connector_by_name_source_exists(
        name, DocumentSource.GOOGLE_DRIVE, db_session
    )


def test_template_edit_refuses_a_config_the_connector_refuses(
    db_session: Session, rows: tuple[Rows, Cleanup]
) -> None:
    created, cleanup = rows
    template = _template(db_session, created, cleanup)
    with (
        patch.object(
            personal_index_build,
            "identify_connector_class",
            return_value=_IntegrationRefusingConnector,
        ),
        pytest.raises(OnyxError) as exc,
    ):
        plan_template_edit(
            db_session,
            connector_id=template.id,
            proposed=ProposedTemplateState(
                connector_specific_config=_DRIVE_CONFIG
                | {"include_shared_drives": True},
                name=template.name,
                prune_freq=template.prune_freq,
            ),
            user=created.alice,
        )
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert "signs in on another host" in exc.value.detail
