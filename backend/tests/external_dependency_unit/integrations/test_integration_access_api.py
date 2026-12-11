"""The access settings of an integration, called through the route functions
against the database: the integrations an agent runs, the user's on/off
switch, the install setting, the shares, publishing and the member states."""

import json
from collections.abc import Generator
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    PluginInstallationPolicy,
)
from onyx.db.integration import get_openapi_tool_for_integration
from onyx.db.integration_connection import delete_connection__no_commit
from onyx.db.models import Integration, Persona, User, User__UserGroup, UserGroup
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import github_auth
from onyx.integrations.models import ActionSettings, LinkValue
from onyx.integrations.policy import agent_link_settings_by_integration
from onyx.server.features.integrations import admin_api, api
from onyx.server.features.integrations.models import (
    ConnectionFieldsRequest,
    IntegrationAccess,
    IntegrationCreate,
    IntegrationEnableRequest,
    IntegrationGroupSettingChange,
    IntegrationGroupSettingsUpdate,
    IntegrationInstallationPolicy,
    IntegrationSharesUpdate,
    MemberIntegrationState,
    OpenApiConfigInput,
)
from onyx.server.features.tool.api import (
    update_custom_tool,
    update_tool_user_preferences,
)
from onyx.server.features.tool.models import CustomToolUpdate, ToolUserPreferences
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.craft.db_helpers import (
    add_user_to_group,
    make_group,
)
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    link_persona,
)

OPENAPI_SPEC: dict[str, Any] = {
    "openapi": "3.0.0",
    "info": {"title": "Weather", "description": "Weather", "version": "1.0"},
    "servers": [{"url": "https://weather.example.com"}],
    "paths": {
        "/forecast": {"get": {"operationId": "get_forecast", "summary": "Forecast"}}
    },
}


@pytest.fixture
def admin(make_test_user: MakeTestUser) -> User:
    return make_test_user("u15-admin", is_admin=True)


@pytest.fixture
def scoped(make_test_user: MakeTestUser, db_session: Session) -> User:
    user = make_test_user("u15-scoped")
    user.is_group_manager = True
    db_session.commit()
    return user


@pytest.fixture
def member(make_test_user: MakeTestUser) -> User:
    return make_test_user("u15-member")


@pytest.fixture
def other(make_test_user: MakeTestUser) -> User:
    return make_test_user("u15-other")


@pytest.fixture
def created(
    db_session: Session,
    admin: User,  # noqa: ARG001
    scoped: User,  # noqa: ARG001
    member: User,  # noqa: ARG001
    other: User,  # noqa: ARG001
) -> Generator[list[int], None, None]:
    ids: list[int] = []
    try:
        yield ids
    finally:
        delete_integrations(db_session, ids)


def _create(
    user: User,
    db_session: Session,
    created: list[int],
    *,
    for_organization: bool,
    sign_in: bool = False,
    own_key: bool = False,
    installation_policy: PluginInstallationPolicy | None = None,
) -> int:
    """An OpenAPI integration. ``sign_in``: it needs an organization key,
    which no one saved. ``own_key``: each user signs in with a key."""
    auth_mode = IntegrationAuthMode.NONE
    if sign_in:
        auth_mode = IntegrationAuthMode.SHARED
    elif own_key:
        auth_mode = IntegrationAuthMode.INDIVIDUAL
    keyed = sign_in or own_key
    detail = admin_api.create_integration(
        IntegrationCreate(
            for_organization=for_organization,
            installation_policy=installation_policy,
            name=f"weather-{uuid4().hex[:8]}",
            auth_mode=auth_mode,
            auth_method=IntegrationAuthMethod.API_KEY if keyed else None,
            header_template={"X-Api-Key": "{api_key}"} if keyed else None,
            config=OpenApiConfigInput(openapi_document=json.dumps(OPENAPI_SPEC)),
        ),
        user,
        db_session,
    )
    created.append(detail.id)
    return detail.id


def test_the_github_credential_needs_access_to_the_integration(
    db_session: Session,
    admin: User,
    member: User,
    created: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The organization connection of an integration that is Not available
    is not for a user with no access."""
    detail = admin_api.create_integration(
        IntegrationCreate(
            for_organization=True,
            name=f"github-{uuid4().hex[:8]}",
            auth_mode=IntegrationAuthMode.SHARED,
            auth_method=IntegrationAuthMethod.API_KEY,
            header_template={"Authorization": "Bearer {api_key}"},
            config=OpenApiConfigInput(openapi_document=json.dumps(OPENAPI_SPEC)),
        ),
        admin,
        db_session,
    )
    created.append(detail.id)
    admin_api.save_organization_connection(
        detail.id, ConnectionFieldsRequest(fields={"api_key": "k"}), admin, db_session
    )
    integration = db_session.get(Integration, detail.id)
    monkeypatch.setattr(
        github_auth, "get_built_in_external_app", lambda *_: SimpleNamespace(id=1)
    )
    monkeypatch.setattr(
        github_auth, "get_integration_by_kind_row", lambda *_: integration
    )

    _set_policy(admin, detail.id, PluginInstallationPolicy.NOT_AVAILABLE, db_session)
    assert github_auth.github_authorization_for(member.id, db_session) is None

    _set_policy(admin, detail.id, PluginInstallationPolicy.AVAILABLE, db_session)
    assert github_auth.github_authorization_for(member.id, db_session) == "Bearer k"


def _member_access(
    user: User, integration_id: int, db_session: Session
) -> IntegrationAccess | None:
    """The access facts in the member list. None: the list leaves the
    integration out."""
    for integration in api.list_integrations_for_member(user, db_session):
        if integration.id == integration_id:
            return integration.access
    return None


def _enabled_in_member_list(
    user: User, integration_id: int, db_session: Session
) -> bool | None:
    access = _member_access(user, integration_id, db_session)
    return access.user_enabled if access is not None else None


def _status(call: Any) -> int:
    with pytest.raises(OnyxError) as error:
        call()
    return error.value.status_code


def _set_enabled(
    user: User, integration_id: int, enabled: bool, db_session: Session
) -> IntegrationAccess:
    return api.set_integration_enabled(
        integration_id, IntegrationEnableRequest(enabled=enabled), user, db_session
    ).access


def _set_policy(
    admin: User,
    integration_id: int,
    policy: PluginInstallationPolicy,
    db_session: Session,
) -> None:
    admin_api.set_integration_installation_policy(
        integration_id,
        IntegrationInstallationPolicy(installation_policy=policy),
        admin,
        db_session,
    )


def _installation_policy(
    db_session: Session, integration_id: int
) -> PluginInstallationPolicy:
    db_session.expire_all()
    return db_session.get_one(Integration, integration_id).installation_policy


@pytest.fixture
def personas(db_session: Session) -> Generator[list[Persona], None, None]:
    made: list[Persona] = []
    try:
        yield made
    finally:
        db_session.rollback()
        for persona in made:
            persona.deleted = True
        db_session.commit()


def _persona(
    owner: User, db_session: Session, personas: list[Persona], *, is_public: bool
) -> Persona:
    persona = Persona(
        name=f"Integration agent {uuid4().hex[:8]}",
        description="Agent with integrations",
        system_prompt="You are a helpful assistant",
        task_prompt="",
        tools=[],
        document_sets=[],
        user_id=owner.id,
        groups=[],
        is_listed=True,
        is_public=is_public,
        display_priority=None,
        starter_messages=None,
        deleted=False,
    )
    db_session.add(persona)
    db_session.commit()
    personas.append(persona)
    return persona


@pytest.mark.parametrize("for_everyone_only", [False, True])
def test_agent_integrations_keep_the_settings_of_their_links(
    db_session: Session,
    admin: User,
    scoped: User,
    created: list[int],
    for_everyone_only: bool,
) -> None:
    """The default agent uses the integrations that the user turned on. A
    custom agent uses the linked integrations that the user has access to.
    Each one keeps the settings of its link."""
    available_id = _create(admin, db_session, created, for_organization=True)
    private_id = _create(scoped, db_session, created, for_organization=False)
    _create(admin, db_session, created, for_organization=True)
    blocked = ActionSettings(default=LinkValue.BLOCKED)
    links = {available_id: blocked, private_id: ActionSettings(), -1: blocked}

    def settings(persona_id: int) -> dict[int, ActionSettings]:
        held = agent_link_settings_by_integration(
            db_session,
            scoped.id,
            persona_id,
            links,
            for_everyone_only=for_everyone_only,
        )
        return {
            integration_id: agent_integration.settings
            for integration_id, agent_integration in held.items()
            if integration_id in created
        }

    private = {} if for_everyone_only else {private_id: ActionSettings()}
    assert settings(DEFAULT_PERSONA_ID) == private
    assert settings(7) == {available_id: blocked, **private}


def test_default_agent_runs_the_integrations_the_user_turned_on(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created, for_organization=True)
    assert integration_id not in api.get_agent_integration_ids(
        DEFAULT_PERSONA_ID, member, db_session
    )

    _set_enabled(member, integration_id, True, db_session)
    assert integration_id in api.get_agent_integration_ids(
        DEFAULT_PERSONA_ID, member, db_session
    )
    assert str(integration_id) in api.get_agent_integration_ids_for_mobile(
        DEFAULT_PERSONA_ID, member, db_session
    )

    _set_enabled(member, integration_id, False, db_session)
    assert integration_id not in api.get_agent_integration_ids(
        DEFAULT_PERSONA_ID, member, db_session
    )


def test_agent_runs_the_linked_integrations_the_user_has_access_to(
    db_session: Session,
    admin: User,
    scoped: User,
    member: User,
    created: list[int],
    personas: list[Persona],
) -> None:
    """An agent gives no access. A user who turned an integration off still
    gets it on a custom agent."""
    visible_id = _create(admin, db_session, created, for_organization=True)
    private_id = _create(scoped, db_session, created, for_organization=False)
    _create(admin, db_session, created, for_organization=True)
    agent = _persona(admin, db_session, personas, is_public=True)
    link_persona(db_session, agent.id, visible_id)
    link_persona(db_session, agent.id, private_id)

    assert _enabled_in_member_list(member, visible_id, db_session) is False
    assert api.get_agent_integration_ids(agent.id, member, db_session) == [visible_id]
    assert api.get_agent_integration_ids(agent.id, scoped, db_session) == sorted(
        [visible_id, private_id]
    )


def test_agent_integrations_of_a_hidden_agent_are_not_found(
    db_session: Session,
    admin: User,
    member: User,
    created: list[int],  # noqa: ARG001
    personas: list[Persona],
) -> None:
    agent = _persona(admin, db_session, personas, is_public=False)
    assert (
        _status(lambda: api.get_agent_integration_ids(agent.id, member, db_session))
        == 404
    )


def test_member_turns_an_organization_integration_on_and_off(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created, for_organization=True)
    assert _enabled_in_member_list(member, integration_id, db_session) is False

    access = _set_enabled(member, integration_id, True, db_session)
    assert (access.user_enabled, access.user_choice, access.installation_policy) == (
        True,
        True,
        PluginInstallationPolicy.AVAILABLE,
    )
    assert _enabled_in_member_list(member, integration_id, db_session) is True

    _set_enabled(member, integration_id, False, db_session)
    assert _enabled_in_member_list(member, integration_id, db_session) is False


def test_a_required_integration_cannot_be_turned_off(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created, for_organization=True)
    _set_policy(admin, integration_id, PluginInstallationPolicy.REQUIRED, db_session)

    assert (
        _status(lambda: _set_enabled(member, integration_id, False, db_session)) == 400
    )
    db_session.rollback()
    assert _enabled_in_member_list(member, integration_id, db_session) is True


def test_the_old_tool_route_cannot_turn_off_a_required_integration(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created, for_organization=True)
    _set_policy(admin, integration_id, PluginInstallationPolicy.REQUIRED, db_session)
    tool = get_openapi_tool_for_integration(integration_id, db_session)
    assert tool is not None

    def set_preference(enabled: bool) -> None:
        update_tool_user_preferences(
            tool.id, ToolUserPreferences(enabled_in_chat=enabled), db_session, member
        )

    assert _status(lambda: set_preference(False)) == 400
    db_session.rollback()
    # The refused choice was not saved, so a lower setting leaves it on.
    _set_policy(admin, integration_id, PluginInstallationPolicy.DEFAULT, db_session)
    assert _enabled_in_member_list(member, integration_id, db_session) is True


def _lose_organization_connection(integration_id: int, db_session: Session) -> None:
    """A connection that goes away with no admin action, as when the provider
    revokes it. The route refuses this for a Required integration."""
    delete_connection__no_commit(db_session, integration_id, None)
    db_session.commit()


@pytest.mark.parametrize("required_for", ["company", "group"])
def test_a_required_integration_keeps_its_organization_connection(
    db_session: Session, admin: User, created: list[int], required_for: str
) -> None:
    integration_id = _create(
        admin, db_session, created, for_organization=True, sign_in=True
    )
    admin_api.save_organization_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": "k"}),
        admin,
        db_session,
    )
    group = make_group(db_session)
    if required_for == "company":
        _set_policy(
            admin, integration_id, PluginInstallationPolicy.REQUIRED, db_session
        )
    else:
        admin_api.set_integration_group_settings(
            integration_id,
            IntegrationGroupSettingsUpdate(
                group_settings=[
                    IntegrationGroupSettingChange(
                        group_id=group.id,
                        installation_policy=PluginInstallationPolicy.REQUIRED,
                    )
                ]
            ),
            admin,
            db_session,
        )

    with pytest.raises(OnyxError, match="Lower its install setting"):
        admin_api.delete_organization_connection(integration_id, admin, db_session)
    db_session.rollback()
    assert not admin_api.get_integration_admin(
        integration_id, admin, db_session
    ).needs_setup

    _set_policy(admin, integration_id, PluginInstallationPolicy.AVAILABLE, db_session)
    if required_for == "group":
        admin_api.set_integration_group_settings(
            integration_id,
            IntegrationGroupSettingsUpdate(
                group_settings=[
                    IntegrationGroupSettingChange(
                        group_id=group.id, installation_policy=None
                    )
                ]
            ),
            admin,
            db_session,
        )
    admin_api.delete_organization_connection(integration_id, admin, db_session)
    assert admin_api.get_integration_admin(
        integration_id, admin, db_session
    ).needs_setup


def test_a_sign_in_keeps_the_integration_on_under_a_lower_setting(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(
        admin, db_session, created, for_organization=True, own_key=True
    )
    _set_policy(admin, integration_id, PluginInstallationPolicy.DEFAULT, db_session)
    api.save_member_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": "member-key"}),
        member,
        db_session,
    )

    _set_policy(admin, integration_id, PluginInstallationPolicy.AVAILABLE, db_session)

    assert _enabled_in_member_list(member, integration_id, db_session) is True
    # A user who did not sign in has no saved choice, so Available is off.
    assert _enabled_in_member_list(admin, integration_id, db_session) is False


def test_a_sign_in_keeps_a_saved_off_choice(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(
        admin, db_session, created, for_organization=True, own_key=True
    )
    _set_policy(admin, integration_id, PluginInstallationPolicy.DEFAULT, db_session)
    _set_enabled(member, integration_id, False, db_session)

    api.save_member_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": "member-key"}),
        member,
        db_session,
    )

    assert _enabled_in_member_list(member, integration_id, db_session) is False


def test_a_required_integration_that_lost_its_setup_takes_a_lower_setting(
    db_session: Session, admin: User, created: list[int]
) -> None:
    integration_id = _create(
        admin, db_session, created, for_organization=True, sign_in=True
    )
    admin_api.save_organization_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": "k"}),
        admin,
        db_session,
    )
    _set_policy(admin, integration_id, PluginInstallationPolicy.REQUIRED, db_session)
    _lose_organization_connection(integration_id, db_session)
    assert admin_api.get_integration_admin(
        integration_id, admin, db_session
    ).needs_setup

    _set_policy(admin, integration_id, PluginInstallationPolicy.AVAILABLE, db_session)

    assert _installation_policy(db_session, integration_id) is (
        PluginInstallationPolicy.AVAILABLE
    )


def test_an_integration_that_needs_setup_takes_only_a_lower_setting(
    db_session: Session, admin: User, created: list[int]
) -> None:
    integration_id = _create(
        admin,
        db_session,
        created,
        for_organization=True,
        sign_in=True,
        installation_policy=PluginInstallationPolicy.DEFAULT,
    )
    assert admin_api.get_integration_admin(
        integration_id, admin, db_session
    ).needs_setup

    def refused(policy: PluginInstallationPolicy) -> bool:
        status = _status(lambda: _set_policy(admin, integration_id, policy, db_session))
        db_session.rollback()
        return status == 400

    assert refused(PluginInstallationPolicy.REQUIRED)
    _set_policy(admin, integration_id, PluginInstallationPolicy.AVAILABLE, db_session)
    assert _installation_policy(db_session, integration_id) is (
        PluginInstallationPolicy.AVAILABLE
    )
    assert refused(PluginInstallationPolicy.DEFAULT)
    _set_policy(
        admin, integration_id, PluginInstallationPolicy.NOT_AVAILABLE, db_session
    )
    assert _installation_policy(db_session, integration_id) is (
        PluginInstallationPolicy.NOT_AVAILABLE
    )


def test_the_old_tool_route_does_not_install_one_that_needs_setup(
    db_session: Session, admin: User, created: list[int]
) -> None:
    integration_id = _create(
        admin, db_session, created, for_organization=True, sign_in=True
    )
    tool = get_openapi_tool_for_integration(integration_id, db_session)
    assert tool is not None

    def install() -> None:
        update_custom_tool(
            tool.id, CustomToolUpdate(default_chat_enabled=True), db_session, admin
        )

    assert _status(install) == 400
    db_session.rollback()
    assert _installation_policy(db_session, integration_id) is (
        PluginInstallationPolicy.AVAILABLE
    )


def test_a_required_integration_that_needs_setup_is_not_created(
    db_session: Session, admin: User, created: list[int]
) -> None:
    def create() -> int:
        return _create(
            admin,
            db_session,
            created,
            for_organization=True,
            sign_in=True,
            installation_policy=PluginInstallationPolicy.REQUIRED,
        )

    before = len(admin_api.list_integrations_admin(admin, db_session))
    assert _status(create) == 400
    db_session.rollback()
    assert len(admin_api.list_integrations_admin(admin, db_session)) == before
    # One with no sign-in needs no setup, so Required is accepted.
    integration_id = _create(
        admin,
        db_session,
        created,
        for_organization=True,
        installation_policy=PluginInstallationPolicy.REQUIRED,
    )
    assert _installation_policy(db_session, integration_id) is (
        PluginInstallationPolicy.REQUIRED
    )


def test_member_cannot_switch_an_integration_with_no_access(
    db_session: Session,
    admin: User,
    scoped: User,
    member: User,
    created: list[int],
) -> None:
    private_id = _create(scoped, db_session, created, for_organization=False)
    hidden_id = _create(admin, db_session, created, for_organization=True)
    _set_policy(admin, hidden_id, PluginInstallationPolicy.NOT_AVAILABLE, db_session)

    for integration_id in (private_id, hidden_id, -1):
        with pytest.raises(OnyxError) as error:
            _set_enabled(member, integration_id, True, db_session)
        assert error.value.status_code == 404
        db_session.rollback()


def test_a_row_gives_each_of_the_four_states(
    db_session: Session,
    admin: User,
    scoped: User,
    member: User,
    created: list[int],
) -> None:
    def state(integration_id: int) -> MemberIntegrationState | None:
        access = _member_access(member, integration_id, db_session)
        return access.state if access is not None else None

    no_sign_in = _create(admin, db_session, created, for_organization=True)
    needs_key = _create(admin, db_session, created, for_organization=True, sign_in=True)
    private_id = _create(scoped, db_session, created, for_organization=False)

    assert state(no_sign_in) is MemberIntegrationState.TURN_ON
    assert _set_enabled(member, no_sign_in, True, db_session).state is (
        MemberIntegrationState.ON
    )
    assert _set_enabled(member, needs_key, True, db_session).state is (
        MemberIntegrationState.SIGN_IN
    )

    assert state(private_id) is None
    admin_rows = {
        row.id: row for row in admin_api.list_integrations_admin(admin, db_session)
    }
    private = admin_rows[private_id]
    assert private.access.state is MemberIntegrationState.NO_ACCESS
    assert private.access.can_manage is True
    assert private.access.is_owner is False
    assert private.access.shared_with_everyone is False
    assert private.access.owner_email == scoped.email
    assert private.installation_policy is PluginInstallationPolicy.NOT_AVAILABLE
    assert admin_rows[needs_key].access.shared_with_everyone is True
    assert admin_rows[needs_key].access.is_owner is True
    owner_rows = {
        row.id: row for row in api.list_integrations_for_member(scoped, db_session)
    }
    assert owner_rows[private_id].access.state is MemberIntegrationState.ON
    assert owner_rows[private_id].access.is_owner is True


def test_admin_sets_each_install_setting(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created, for_organization=True)

    _set_policy(admin, integration_id, PluginInstallationPolicy.DEFAULT, db_session)
    assert _enabled_in_member_list(member, integration_id, db_session) is True
    _set_policy(
        admin, integration_id, PluginInstallationPolicy.NOT_AVAILABLE, db_session
    )
    assert _enabled_in_member_list(member, integration_id, db_session) is None
    for policy in PluginInstallationPolicy:
        _set_policy(admin, integration_id, policy, db_session)
        assert _installation_policy(db_session, integration_id) is policy


def test_install_setting_opens_a_private_integration(
    db_session: Session, admin: User, scoped: User, member: User, created: list[int]
) -> None:
    integration_id = _create(scoped, db_session, created, for_organization=False)
    assert _enabled_in_member_list(member, integration_id, db_session) is None

    _set_policy(admin, integration_id, PluginInstallationPolicy.DEFAULT, db_session)
    assert _enabled_in_member_list(member, integration_id, db_session) is True


def _share(
    user: User, integration_id: int, user_ids: list[UUID], db_session: Session
) -> None:
    api.set_integration_shares(
        integration_id,
        IntegrationSharesUpdate(user_ids=user_ids, group_ids=[]),
        user,
        db_session,
    )


def test_owner_shares_a_private_integration(
    db_session: Session,
    scoped: User,
    member: User,
    other: User,
    created: list[int],
) -> None:
    integration_id = _create(scoped, db_session, created, for_organization=False)
    assert _enabled_in_member_list(member, integration_id, db_session) is None

    _share(scoped, integration_id, [member.id], db_session)
    shares = api.get_integration_shares(integration_id, scoped, db_session)
    assert [(share.user_id, share.email) for share in shares.user_shares] == [
        (member.id, member.email)
    ]
    assert _enabled_in_member_list(member, integration_id, db_session) is False

    assert _status(lambda: _share(member, integration_id, [], db_session)) == 403
    db_session.rollback()
    assert (
        _status(lambda: api.get_integration_shares(integration_id, member, db_session))
        == 403
    )
    db_session.rollback()
    assert _status(lambda: _share(other, integration_id, [], db_session)) == 404
    db_session.rollback()

    _share(scoped, integration_id, [], db_session)
    assert _enabled_in_member_list(member, integration_id, db_session) is None


def test_a_scoped_manager_shares_only_its_own_integration(
    db_session: Session,
    admin: User,
    scoped: User,
    member: User,
    created: list[int],
) -> None:
    of_admin = _create(admin, db_session, created, for_organization=False)
    _share(admin, of_admin, [scoped.id], db_session)

    assert _status(lambda: _share(scoped, of_admin, [member.id], db_session)) == 403
    db_session.rollback()

    of_scoped = _create(scoped, db_session, created, for_organization=False)
    _share(admin, of_scoped, [member.id], db_session)
    assert _enabled_in_member_list(member, of_scoped, db_session) is False


def test_sharing_setting_off_stops_a_new_share(
    db_session: Session, scoped: User, member: User, created: list[int]
) -> None:
    integration_id = _create(scoped, db_session, created, for_organization=False)
    with patch(
        "onyx.db.plugin.load_settings",
        return_value=type("S", (), {"plugin_sharing": False})(),
    ):
        assert (
            _status(lambda: _share(scoped, integration_id, [member.id], db_session))
            == 403
        )


def test_making_a_private_integration_available_keeps_its_shares(
    db_session: Session,
    admin: User,
    scoped: User,
    member: User,
    created: list[int],
) -> None:
    integration_id = _create(scoped, db_session, created, for_organization=False)
    _share(scoped, integration_id, [member.id], db_session)

    _set_policy(admin, integration_id, PluginInstallationPolicy.AVAILABLE, db_session)
    assert (
        _installation_policy(db_session, integration_id)
        is PluginInstallationPolicy.AVAILABLE
    )
    assert _enabled_in_member_list(member, integration_id, db_session) is False

    assert (
        _status(lambda: _share(admin, integration_id, [member.id], db_session)) == 400
    )


@pytest.fixture
def group(db_session: Session, member: User) -> Generator[UserGroup, None, None]:
    """A group with ``member`` in it, deleted after the test."""
    made = make_group(db_session)
    add_user_to_group(db_session, member, made)
    db_session.commit()
    try:
        yield made
    finally:
        db_session.rollback()
        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_group_id == made.id)
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id == made.id))
        db_session.commit()


def _set_group_setting(
    user: User,
    integration_id: int,
    group_id: int,
    policy: PluginInstallationPolicy | None,
    db_session: Session,
) -> None:
    admin_api.set_integration_group_settings(
        integration_id,
        IntegrationGroupSettingsUpdate(
            group_settings=[
                IntegrationGroupSettingChange(
                    group_id=group_id, installation_policy=policy
                )
            ]
        ),
        user,
        db_session,
    )


def _member_state(
    user: User, integration_id: int, db_session: Session
) -> MemberIntegrationState | None:
    access = _member_access(user, integration_id, db_session)
    return access.state if access is not None else None


def test_a_group_setting_gives_the_group_access_and_others_see_no_access(
    db_session: Session,
    admin: User,
    member: User,
    other: User,
    group: UserGroup,
    created: list[int],
) -> None:
    integration_id = _create(admin, db_session, created, for_organization=False)
    assert _member_state(member, integration_id, db_session) is None
    assert _member_state(other, integration_id, db_session) is None

    _set_group_setting(
        admin, integration_id, group.id, PluginInstallationPolicy.AVAILABLE, db_session
    )
    detail = admin_api.get_integration_admin(integration_id, admin, db_session)
    assert [
        (setting.group_id, setting.installation_policy)
        for setting in detail.group_settings
    ] == [(group.id, PluginInstallationPolicy.AVAILABLE)]
    assert (
        _member_state(member, integration_id, db_session)
        is MemberIntegrationState.TURN_ON
    )
    [row] = [
        row
        for row in api.list_integrations_for_member(other, db_session)
        if row.id == integration_id
    ]
    assert row.access.state is MemberIntegrationState.NO_ACCESS
    assert (row.access.owner_email, row.credential_fields, row.server_url) == (
        None,
        [],
        None,
    )

    _set_group_setting(admin, integration_id, group.id, None, db_session)
    assert (
        admin_api.get_integration_admin(
            integration_id, admin, db_session
        ).group_settings
        == []
    )
    assert _member_state(member, integration_id, db_session) is None
    assert _member_state(other, integration_id, db_session) is None


def test_a_group_setting_keeps_the_shares(
    db_session: Session,
    admin: User,
    other: User,
    group: UserGroup,
    created: list[int],
) -> None:
    integration_id = _create(admin, db_session, created, for_organization=False)
    _share(admin, integration_id, [other.id], db_session)

    _set_group_setting(
        admin, integration_id, group.id, PluginInstallationPolicy.DEFAULT, db_session
    )

    assert [
        share.user_id
        for share in api.get_integration_shares(
            integration_id, admin, db_session
        ).user_shares
    ] == [other.id]
    assert (
        _member_state(other, integration_id, db_session)
        is MemberIntegrationState.TURN_ON
    )


def test_a_group_share_of_a_private_integration_stays_hidden(
    db_session: Session,
    admin: User,
    other: User,
    group: UserGroup,
    created: list[int],
) -> None:
    integration_id = _create(admin, db_session, created, for_organization=False)
    api.set_integration_shares(
        integration_id,
        IntegrationSharesUpdate(user_ids=[], group_ids=[group.id]),
        admin,
        db_session,
    )
    assert _member_state(other, integration_id, db_session) is None


def test_only_an_organization_wide_manager_sets_a_group_setting(
    db_session: Session,
    scoped: User,
    group: UserGroup,
    created: list[int],
) -> None:
    integration_id = _create(scoped, db_session, created, for_organization=False)
    assert (
        _status(
            lambda: _set_group_setting(
                scoped,
                integration_id,
                group.id,
                PluginInstallationPolicy.AVAILABLE,
                db_session,
            )
        )
        == 403
    )


def test_a_group_setting_of_one_that_needs_setup_only_goes_down(
    db_session: Session, admin: User, group: UserGroup, created: list[int]
) -> None:
    integration_id = _create(
        admin,
        db_session,
        created,
        for_organization=True,
        sign_in=True,
        installation_policy=PluginInstallationPolicy.DEFAULT,
    )

    def refused(policy: PluginInstallationPolicy | None) -> bool:
        status = _status(
            lambda: _set_group_setting(
                admin, integration_id, group.id, policy, db_session
            )
        )
        db_session.rollback()
        return status == 400

    assert refused(PluginInstallationPolicy.REQUIRED)
    _set_group_setting(
        admin, integration_id, group.id, PluginInstallationPolicy.AVAILABLE, db_session
    )
    # No own setting gives the group the company setting, which is higher.
    assert refused(None)
    detail = admin_api.get_integration_admin(integration_id, admin, db_session)
    assert [setting.installation_policy for setting in detail.group_settings] == [
        PluginInstallationPolicy.AVAILABLE
    ]


def test_a_private_one_that_needs_setup_takes_no_group_setting(
    db_session: Session, admin: User, group: UserGroup, created: list[int]
) -> None:
    integration_id = _create(
        admin, db_session, created, for_organization=False, sign_in=True
    )

    status = _status(
        lambda: _set_group_setting(
            admin,
            integration_id,
            group.id,
            PluginInstallationPolicy.AVAILABLE,
            db_session,
        )
    )
    db_session.rollback()

    assert status == 400
    # A removal of a setting that the group does not have raises nothing.
    _set_group_setting(admin, integration_id, group.id, None, db_session)


def test_lower_company_and_group_settings_save_in_one_request(
    db_session: Session, admin: User, group: UserGroup, created: list[int]
) -> None:
    """Installed by default for the group is lower than the stored Required,
    and higher than the new Available of the company."""
    integration_id = _create(
        admin, db_session, created, for_organization=True, sign_in=True
    )
    admin_api.save_organization_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": "k"}),
        admin,
        db_session,
    )
    _set_policy(admin, integration_id, PluginInstallationPolicy.REQUIRED, db_session)
    _lose_organization_connection(integration_id, db_session)

    detail = admin_api.set_integration_group_settings(
        integration_id,
        IntegrationGroupSettingsUpdate(
            installation_policy=PluginInstallationPolicy.AVAILABLE,
            group_settings=[
                IntegrationGroupSettingChange(
                    group_id=group.id,
                    installation_policy=PluginInstallationPolicy.DEFAULT,
                )
            ],
        ),
        admin,
        db_session,
    )

    assert detail.installation_policy is PluginInstallationPolicy.AVAILABLE
    assert [setting.installation_policy for setting in detail.group_settings] == [
        PluginInstallationPolicy.DEFAULT
    ]


def test_admin_list_returns_group_summaries_for_shares_and_settings(
    db_session: Session, admin: User, group: UserGroup, created: list[int]
) -> None:
    shared_id = _create(admin, db_session, created, for_organization=False)
    policy_id = _create(admin, db_session, created, for_organization=True)
    plain_id = _create(admin, db_session, created, for_organization=True)

    api.set_integration_shares(
        shared_id,
        IntegrationSharesUpdate(user_ids=[], group_ids=[group.id]),
        admin,
        db_session,
    )
    _set_group_setting(
        admin, policy_id, group.id, PluginInstallationPolicy.REQUIRED, db_session
    )

    by_id = {
        row.id: row for row in admin_api.list_integrations_admin(admin, db_session)
    }
    assert [
        (summary.group_id, summary.group_name, summary.installation_policy)
        for summary in by_id[shared_id].group_summaries
    ] == [(group.id, group.name, None)]
    assert [
        (summary.group_id, summary.group_name, summary.installation_policy)
        for summary in by_id[policy_id].group_summaries
    ] == [(group.id, group.name, PluginInstallationPolicy.REQUIRED)]
    assert by_id[plain_id].group_summaries == []
