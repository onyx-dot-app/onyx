"""Stack C settings: "Check access when searching" (``search_time_check``)
and its integration on a SYNC connector, at creation and through the edit
plan."""

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ee.onyx.personal_index.revocation import recheck_document_cache_key
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.models import ProposedPairingValidation
from onyx.connectors.edit_plan import apply as apply_module
from onyx.connectors.edit_plan import orchestration
from onyx.connectors.edit_plan.apply import apply_connector_edit, load_plan_for_user
from onyx.connectors.edit_plan.models import (
    EditPlanChoices,
    ProposedPairState,
    StoredEditPlan,
)
from onyx.connectors.edit_plan.orchestration import plan_connector_edit
from onyx.connectors.edit_plan.state import fetch_current_pair_state
from onyx.connectors.models import InputType
from onyx.connectors.personal_index import search_time_check as search_time_check_module
from onyx.connectors.personal_index.models import AccessResult
from onyx.connectors.personal_index.search_time_check import (
    validate_search_time_check,
)
from onyx.db.connector import fetch_connector_names_for_integration
from onyx.db.connector_edit_requests import lock_cc_pair_for_edit__no_commit
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccessType, IntegrationAuthMode
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    Integration,
    User,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import service as integration_service
from onyx.server.documents import cc_pair as cc_pair_routes
from onyx.server.documents import connector as connector_routes
from onyx.server.documents.connector import create_connector_from_model
from onyx.server.documents.connector_edit import _proposed_state
from onyx.server.documents.connector_edit_models import ConnectorEditProposal
from onyx.server.documents.models import (
    ConnectorCredentialPairMetadata,
    ConnectorSnapshot,
    ConnectorUpdateRequest,
)
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    MOCK_RECHECK_SOURCE,
    create_oauth_integration,
    create_sync_pair,
    delete_integration_rows,
    fake_recheck_connector,
)


@dataclass
class Setup:
    admin: User
    integration: Integration
    pair: ConnectorCredentialPair
    created_connector_ids: list[int]
    db_session: Session


def _delete_connectors(db_session: Session, connector_ids: list[int]) -> None:
    credential_ids = list(
        db_session.scalars(
            select(ConnectorCredentialPair.credential_id).where(
                ConnectorCredentialPair.connector_id.in_(connector_ids)
            )
        )
    )
    db_session.execute(
        delete(ConnectorCredentialPair).where(
            ConnectorCredentialPair.connector_id.in_(connector_ids)
        )
    )
    db_session.execute(delete(Credential).where(Credential.id.in_(credential_ids)))
    db_session.execute(delete(Connector).where(Connector.id.in_(connector_ids)))
    db_session.commit()


@pytest.fixture
def setup(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
    tenant_context: None,  # noqa: ARG001
) -> Generator[Setup, None, None]:
    monkeypatch.setattr(
        orchestration,
        "validate_proposed_pairing",
        MagicMock(return_value=ProposedPairingValidation()),
    )
    monkeypatch.setattr(
        orchestration, "get_cc_pair_dry_run_results", MagicMock(return_value=[])
    )
    monkeypatch.setattr(
        apply_module, "validate_and_record_pairing", MagicMock(return_value=True)
    )
    admin = make_test_user("pi_tc_sync_admin", is_admin=True)
    integration = create_oauth_integration(db_session)
    # No integration yet: the edit adds it.
    pair = create_sync_pair(db_session, None, search_time_check=False)
    db_session.commit()
    connector_ids = [pair.connector_id]
    try:
        with fake_recheck_connector():
            yield Setup(
                admin=admin,
                integration=integration,
                pair=pair,
                created_connector_ids=connector_ids,
                db_session=db_session,
            )
    finally:
        db_session.rollback()
        _delete_connectors(db_session, connector_ids)
        delete_integration_rows(db_session, integration.id)


def _validate(
    setup: Setup,
    *,
    access_type: AccessType = AccessType.SYNC,
    search_time_check: bool = True,
    integration_id: int | None = -1,
    source: DocumentSource = MOCK_RECHECK_SOURCE,
) -> None:
    validate_search_time_check(
        setup.db_session,
        user=setup.admin,
        source=source,
        access_type=access_type,
        search_time_check=search_time_check,
        integration_id=(
            setup.integration.id if integration_id == -1 else integration_id
        ),
    )


def test_validator_accepts_a_sync_connector_with_an_oauth_integration(
    setup: Setup,
) -> None:
    _validate(setup)
    _validate(setup, search_time_check=False)
    _validate(
        setup,
        access_type=AccessType.PUBLIC,
        search_time_check=False,
        integration_id=None,
    )


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"access_type": AccessType.PUBLIC}, "SYNC access type"),
        ({"access_type": AccessType.SYNC_RESTRICTED}, "SYNC access type"),
        (
            {"access_type": AccessType.PRIVATE, "search_time_check": False},
            "SYNC access type",
        ),
        ({"integration_id": None}, "needs an integration"),
        ({"integration_id": 2_000_000_000}, "does not exist or you cannot manage it"),
        ({"source": DocumentSource.WEB}, "cannot check access"),
    ],
)
def test_validator_refusals(setup: Setup, kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _validate(setup, **kwargs)


def test_validator_refuses_a_shared_sign_in(setup: Setup) -> None:
    setup.integration.auth_mode = IntegrationAuthMode.SHARED
    setup.db_session.commit()

    with pytest.raises(ValueError, match="individual sign-in"):
        _validate(setup)


def _proposed(setup: Setup, **changes: Any) -> ProposedPairState:
    current = fetch_current_pair_state(setup.db_session, setup.pair.id)
    return ProposedPairState.model_validate(
        current.model_dump(
            exclude={"cc_pair_id", "connector_id", "status"}
            | set(changes.pop("_omit", ()))
        )
        | changes
    )


def _plan(setup: Setup, **changes: Any) -> StoredEditPlan:
    return plan_connector_edit(
        setup.db_session,
        cc_pair_id=setup.pair.id,
        proposed=_proposed(setup, **changes),
        user=setup.admin,
    )


def _apply(setup: Setup, stored: StoredEditPlan) -> None:
    apply_connector_edit(
        setup.db_session,
        stored=load_plan_for_user(stored.plan_id, stored.cc_pair_id, setup.admin),
        choices=EditPlanChoices(),
        user=setup.admin,
    )


def _connector(setup: Setup) -> Connector:
    setup.db_session.expire_all()
    connector = setup.db_session.get(Connector, setup.pair.connector_id)
    assert connector is not None
    return connector


def test_edit_plan_turns_the_check_on_and_off(setup: Setup) -> None:
    stored = _plan(setup, search_time_check=True, integration_id=setup.integration.id)
    assert set(stored.plan.changed_settings) == {"search_time_check", "integration_id"}
    assert stored.plan.steps == []

    _apply(setup, stored)

    connector = _connector(setup)
    assert connector.search_time_check is True
    assert connector.integration_id == setup.integration.id
    # The integration delete route refuses while the connector uses it.
    assert fetch_connector_names_for_integration(
        setup.db_session, setup.integration.id
    ) == [connector.name]

    _apply(setup, _plan(setup, search_time_check=False))

    connector = _connector(setup)
    assert connector.search_time_check is False
    assert connector.integration_id == setup.integration.id


def test_a_new_integration_forgets_the_cached_answers(setup: Setup) -> None:
    """An answer of the old integration's token must not keep a document for
    the rest of its TTL."""
    cache = get_cache_backend(tenant_id=get_current_tenant_id())
    key = recheck_document_cache_key(
        setup.pair.connector_id, setup.admin.id, f"doc-{uuid4().hex[:8]}"
    )
    cache.set(key, AccessResult.GRANTED.value, ex=60)

    _apply(
        setup, _plan(setup, search_time_check=True, integration_id=setup.integration.id)
    )

    assert cache.get(key) is None


def test_an_apply_locks_the_shared_connector(setup: Setup) -> None:
    """Two pairs of one connector share its integration_id and
    search_time_check, so an apply through either one locks the connector
    until its commit: the second apply then reads the first one's state."""
    lock_cc_pair_for_edit__no_commit(setup.db_session, setup.pair.id)
    try:
        with get_session_with_current_tenant() as other:
            other.execute(text("SET LOCAL lock_timeout = '200ms'"))
            with pytest.raises(OperationalError):
                other.execute(
                    select(Connector.id)
                    .where(Connector.id == setup.pair.connector_id)
                    .with_for_update()
                )
    finally:
        setup.db_session.rollback()


def test_edit_plan_keeps_the_check_when_the_proposal_leaves_it_out(
    setup: Setup,
) -> None:
    _apply(
        setup, _plan(setup, search_time_check=True, integration_id=setup.integration.id)
    )

    stored = _plan(setup, name="renamed", _omit=("search_time_check", "integration_id"))

    assert stored.proposed.search_time_check is True
    assert stored.proposed.integration_id == setup.integration.id
    assert stored.plan.changed_settings == ["name"]


def test_a_plan_computed_before_the_check_was_turned_on_is_stale(
    setup: Setup,
) -> None:
    """Security review: plan A (a rename) took the check from the state it
    was computed on (off). Applying it after plan B turned the check on
    must not turn the check off again."""
    rename = _plan(setup, name="renamed", _omit=("search_time_check", "integration_id"))
    _apply(
        setup, _plan(setup, search_time_check=True, integration_id=setup.integration.id)
    )

    with pytest.raises(OnyxError) as refused:
        _apply(setup, rename)

    assert refused.value.error_code == OnyxErrorCode.EDIT_PLAN_STALE
    connector = _connector(setup)
    assert connector.search_time_check is True
    assert connector.integration_id == setup.integration.id


def test_apply_checks_the_integration_access_again(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user may lose the right to manage the integration between plan
    and apply."""
    stored = _plan(setup, search_time_check=True, integration_id=setup.integration.id)

    def no_longer_manages(*_args: Any, **_kwargs: Any) -> Integration:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Integration not found.")

    monkeypatch.setattr(
        integration_service, "get_manageable_integration", no_longer_manages
    )
    with pytest.raises(OnyxError, match="does not exist or you cannot manage it"):
        _apply(setup, stored)

    connector = _connector(setup)
    assert connector.search_time_check is False
    assert connector.integration_id is None


@pytest.mark.parametrize(
    "changes",
    [
        {"search_time_check": True, "integration_id": None},
        {"search_time_check": True, "access_type": AccessType.PUBLIC},
    ],
)
def test_edit_plan_refuses_an_invalid_check(
    setup: Setup, changes: dict[str, Any]
) -> None:
    if "integration_id" not in changes:
        changes["integration_id"] = setup.integration.id
    with pytest.raises(OnyxError, match="access type|needs an integration"):
        _plan(setup, **changes)


def test_edit_plan_refuses_leaving_sync_while_the_check_stays(setup: Setup) -> None:
    _apply(
        setup, _plan(setup, search_time_check=True, integration_id=setup.integration.id)
    )

    with pytest.raises(OnyxError, match="SYNC access type"):
        _plan(
            setup,
            access_type=AccessType.PUBLIC,
            _omit=("search_time_check", "integration_id"),
        )


def _create_request(access_type: AccessType, **fields: Any) -> ConnectorUpdateRequest:
    return ConnectorUpdateRequest(
        name=f"pi-tc-sync-{uuid4().hex[:8]}",
        source=MOCK_RECHECK_SOURCE,
        input_type=InputType.POLL,
        connector_specific_config={},
        access_type=access_type,
        **fields,
    )


def test_create_accepts_the_check_for_sync_only(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The mock connector source is allowed only in integration test mode.
    monkeypatch.setattr(connector_routes, "_validate_connector_request", lambda _: None)
    with pytest.raises(OnyxError, match="SYNC access type"):
        create_connector_from_model(
            _create_request(
                AccessType.PUBLIC,
                search_time_check=True,
                integration_id=setup.integration.id,
            ),
            user=setup.admin,
            db_session=setup.db_session,
        )

    created = create_connector_from_model(
        _create_request(
            AccessType.SYNC,
            search_time_check=True,
            integration_id=setup.integration.id,
        ),
        user=setup.admin,
        db_session=setup.db_session,
    )
    setup.created_connector_ids.append(created.id)

    connector = setup.db_session.get(Connector, created.id)
    assert connector is not None
    assert connector.search_time_check is True
    assert connector.integration_id == setup.integration.id


def test_a_user_who_cannot_manage_the_integration_gets_the_missing_id_message(
    setup: Setup, make_test_user: MakeTestUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Security review: the check binds every user's sign-in on the
    integration, so only a manager of the integration may set it, and the
    refusal must not tell which integration IDs exist."""
    member = make_test_user("pi_tc_sync_member")
    missing_id = 2_000_000_000

    def message(user: User, integration_id: int) -> str:
        with pytest.raises(ValueError) as refused:
            validate_search_time_check(
                setup.db_session,
                user=user,
                source=MOCK_RECHECK_SOURCE,
                access_type=AccessType.SYNC,
                search_time_check=True,
                integration_id=integration_id,
            )
        return str(refused.value).replace(str(integration_id), "<id>")

    assert message(member, setup.integration.id) == message(setup.admin, missing_id)

    monkeypatch.setattr(connector_routes, "_validate_connector_request", lambda _: None)
    with pytest.raises(OnyxError, match="does not exist or you cannot manage it"):
        create_connector_from_model(
            _create_request(
                AccessType.SYNC,
                search_time_check=True,
                integration_id=setup.integration.id,
            ),
            user=member,
            db_session=setup.db_session,
        )


def test_the_edit_plan_api_model_carries_the_check(setup: Setup) -> None:
    current = fetch_current_pair_state(setup.db_session, setup.pair.id)
    base: dict[str, Any] = {
        "name": current.name,
        "access_type": current.access_type,
        "connector_specific_config": current.connector_specific_config,
        "credential_id": current.credential_id,
    }

    turned_on = _proposed_state(
        current,
        ConnectorEditProposal(
            **base, search_time_check=True, integration_id=setup.integration.id
        ),
        None,
    )
    assert turned_on.search_time_check is True
    assert turned_on.integration_id == setup.integration.id

    left_out = _proposed_state(current, ConnectorEditProposal(**base), None)
    assert left_out.search_time_check is current.search_time_check
    assert left_out.integration_id == current.integration_id


def test_get_returns_the_check(setup: Setup) -> None:
    _apply(
        setup, _plan(setup, search_time_check=True, integration_id=setup.integration.id)
    )

    snapshot = connector_routes.get_connector_by_id(
        setup.pair.connector_id, _=setup.admin, db_session=setup.db_session
    )

    assert isinstance(snapshot, ConnectorSnapshot)
    assert snapshot.search_time_check is True
    assert snapshot.integration_id == setup.integration.id


def test_patch_refuses_a_check_change(setup: Setup) -> None:
    """Connector edits go through the edit plan; the PATCH route only takes
    back the values it read."""
    request = _create_request(
        AccessType.SYNC, search_time_check=True, integration_id=setup.integration.id
    )

    with pytest.raises(OnyxError, match="edit/plan"):
        connector_routes.update_connector_from_model(
            setup.pair.connector_id,
            request,
            user=setup.admin,
            db_session=setup.db_session,
        )
    assert _connector(setup).search_time_check is False


def test_a_tenant_outside_the_rollout_cannot_turn_the_check_on(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    flag = {"on": False}
    monkeypatch.setattr(
        search_time_check_module,
        "fetch_ee_implementation_or_noop",
        lambda *_args, **_kwargs: lambda _user: flag["on"],
    )
    monkeypatch.setattr(connector_routes, "_validate_connector_request", lambda _: None)
    with pytest.raises(OnyxError, match="not available"):
        create_connector_from_model(
            _create_request(
                AccessType.SYNC,
                search_time_check=True,
                integration_id=setup.integration.id,
            ),
            user=setup.admin,
            db_session=setup.db_session,
        )
    with pytest.raises(OnyxError, match="not available"):
        _plan(setup, search_time_check=True, integration_id=setup.integration.id)

    flag["on"] = True
    _apply(
        setup, _plan(setup, search_time_check=True, integration_id=setup.integration.id)
    )
    flag["on"] = False

    # Turning the check off stays allowed.
    _apply(setup, _plan(setup, search_time_check=False))
    assert _connector(setup).search_time_check is False


def test_a_pairing_does_not_check_who_manages_the_stored_integration(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pairing keeps the stored integration; it was checked against its
    manager when it was set. An editor who cannot manage it may still pair."""
    validate = MagicMock(side_effect=RuntimeError("stop"))
    monkeypatch.setattr(cc_pair_routes, "authorize_pairing", MagicMock())
    monkeypatch.setattr(
        cc_pair_routes, "get_cc_pair_ids_for_connector", MagicMock(return_value=[])
    )
    monkeypatch.setattr(cc_pair_routes, "fetch_credential_by_id_for_user", MagicMock())
    monkeypatch.setattr(cc_pair_routes, "validate_pairing_access", MagicMock())
    monkeypatch.setattr(cc_pair_routes, "validate_search_time_check", validate)

    with pytest.raises(RuntimeError, match="stop"):
        cc_pair_routes.associate_credential_to_connector(
            setup.pair.connector_id,
            setup.pair.credential_id,
            ConnectorCredentialPairMetadata(name="pair", access_type=AccessType.SYNC),
            user=setup.admin,
            db_session=setup.db_session,
            tenant_id="public",
        )

    assert validate.call_args.kwargs["user"] is None
