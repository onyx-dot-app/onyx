"""The access settings of an integration, called through the route functions
against the database: the integrations an agent runs, the user's on/off
switch, who gets an integration (the install settings and the user grants)
and the member states."""

import json
from collections.abc import Generator
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    Permission,
    PluginInstallationPolicy,
)
from onyx.db.integration import get_openapi_tool_for_integration
from onyx.db.integration_access import (
    load_integration_group_settings,
    load_integration_user_grants,
    set_integration_preferences__no_commit,
)
from onyx.db.integration_connection import (
    delete_connection__no_commit,
    get_connection,
    mark_connection_needs_reconnect__no_commit,
)
from onyx.db.models import Integration, Persona, User, User__UserGroup, UserGroup
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import (
    ONYX_LOGIN_UNAVAILABLE_REASON,
    ConnectionState,
)
from onyx.integrations.models import ActionSettings, LinkValue
from onyx.integrations.policy import agent_link_settings_by_integration
from onyx.integrations.service import save_connection_fields__no_commit
from onyx.server.features.integrations import admin_api, api
from onyx.server.features.integrations.models import (
    AVAILABILITY_OF_POLICY,
    AdminIntegrationDetail,
    ConnectionFieldsRequest,
    IntegrationAccess,
    IntegrationAvailability,
    IntegrationAvailabilityUpdate,
    IntegrationCreate,
    IntegrationEnableRequest,
    IntegrationGroupSettingChange,
    IntegrationStateReason,
    IntegrationUpdate,
    MemberIntegrationState,
    OpenApiConfigInput,
    ServerUrlRequest,
)
from onyx.server.features.tool.api import (
    update_custom_tool,
    update_tool_user_preferences,
)
from onyx.server.features.tool.models import CustomToolUpdate, ToolUserPreferences
from onyx.server.manage import users as users_api
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.craft.db_helpers import (
    add_user_to_group,
    make_group,
)
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    link_persona,
)
from tests.external_dependency_unit.permission_grants import manage_default_groups

NOT_AVAILABLE_POLICY = PluginInstallationPolicy.NOT_AVAILABLE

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
    manage_default_groups(db_session, user)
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
    state: IntegrationAvailability | None = None,
    sign_in: bool = False,
    own_key: bool = False,
    group_settings: list[IntegrationGroupSettingChange] | None = None,
    user_ids: list[UUID] | None = None,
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
            state=state,
            name=f"weather-{uuid4().hex[:8]}",
            auth_mode=auth_mode,
            auth_method=IntegrationAuthMethod.API_KEY if keyed else None,
            header_template={"X-Api-Key": "{api_key}"} if keyed else None,
            config=OpenApiConfigInput(openapi_document=json.dumps(OPENAPI_SPEC)),
            group_settings=group_settings or [],
            added_user_ids=user_ids or [],
        ),
        user,
        db_session,
    )
    created.append(detail.id)
    return detail.id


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
    admin_api.set_integration_availability(
        integration_id,
        IntegrationAvailabilityUpdate(state=AVAILABILITY_OF_POLICY[policy]),
        admin,
        db_session,
    )


def _group_settings(
    db_session: Session, integration_id: int
) -> dict[int, PluginInstallationPolicy]:
    return {
        setting.group_id: setting.installation_policy
        for setting in load_integration_group_settings(integration_id, db_session)
    }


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
    available_id = _create(admin, db_session, created)
    off_id = _create(scoped, db_session, created, state=IntegrationAvailability.OFF)
    _create(admin, db_session, created)
    blocked = ActionSettings(default=LinkValue.BLOCKED)
    links = {available_id: blocked, off_id: ActionSettings(), -1: blocked}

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

    off_one = {} if for_everyone_only else {off_id: ActionSettings()}
    assert settings(DEFAULT_PERSONA_ID) == off_one
    assert settings(7) == {available_id: blocked, **off_one}


def test_default_agent_runs_the_integrations_the_user_turned_on(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created)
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
    visible_id = _create(admin, db_session, created)
    off_id = _create(scoped, db_session, created, state=IntegrationAvailability.OFF)
    _create(admin, db_session, created)
    agent = _persona(admin, db_session, personas, is_public=True)
    link_persona(db_session, agent.id, visible_id)
    link_persona(db_session, agent.id, off_id)

    assert _enabled_in_member_list(member, visible_id, db_session) is False
    assert api.get_agent_integration_ids(agent.id, member, db_session) == [visible_id]
    assert api.get_agent_integration_ids(agent.id, scoped, db_session) == sorted(
        [visible_id, off_id]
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
    integration_id = _create(admin, db_session, created)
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
    integration_id = _create(admin, db_session, created)
    _set_policy(admin, integration_id, PluginInstallationPolicy.REQUIRED, db_session)

    assert (
        _status(lambda: _set_enabled(member, integration_id, False, db_session)) == 400
    )
    db_session.rollback()
    assert _enabled_in_member_list(member, integration_id, db_session) is True


def test_member_cannot_switch_an_integration_with_no_access(
    db_session: Session,
    admin: User,
    scoped: User,
    member: User,
    created: list[int],
) -> None:
    off_id = _create(scoped, db_session, created, state=IntegrationAvailability.OFF)
    hidden_id = _create(admin, db_session, created)
    _set_policy(admin, hidden_id, PluginInstallationPolicy.NOT_AVAILABLE, db_session)

    for integration_id in (off_id, hidden_id, -1):
        with pytest.raises(OnyxError) as error:
            _set_enabled(member, integration_id, True, db_session)
        assert error.value.status_code == 404
        db_session.rollback()


def test_a_row_gives_each_member_state(
    db_session: Session,
    admin: User,
    scoped: User,
    member: User,
    created: list[int],
) -> None:
    def state(integration_id: int) -> MemberIntegrationState | None:
        access = _member_access(member, integration_id, db_session)
        return access.state if access is not None else None

    no_sign_in = _create(admin, db_session, created)
    needs_key = _create(admin, db_session, created, sign_in=True)
    off_id = _create(scoped, db_session, created, state=IntegrationAvailability.OFF)

    assert state(no_sign_in) is MemberIntegrationState.NOT_CONNECTED
    assert _set_enabled(member, no_sign_in, True, db_session).state is (
        MemberIntegrationState.CONNECTED
    )
    # Its sign-in is not set up, which only an admin can fix.
    assert _set_enabled(member, needs_key, True, db_session).state is (
        MemberIntegrationState.NOT_AVAILABLE
    )

    _set_policy(admin, no_sign_in, PluginInstallationPolicy.NOT_AVAILABLE, db_session)
    assert state(no_sign_in) is None

    assert state(off_id) is None
    admin_rows = {
        row.id: row for row in admin_api.list_integrations_admin(admin, db_session)
    }
    off_one = admin_rows[off_id]
    assert off_one.access.state is MemberIntegrationState.NOT_AVAILABLE
    assert off_one.access.can_manage is True
    assert off_one.state is IntegrationAvailability.OFF
    assert off_one.created_by_email == scoped.email
    # A scoped manager's integration is given to the manager.
    owner_rows = {
        row.id: row for row in api.list_integrations_for_member(scoped, db_session)
    }
    assert owner_rows[off_id].access.state is MemberIntegrationState.CONNECTED


def test_connect_and_disconnect_turn_an_integration_on_and_off(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    no_sign_in = _create(admin, db_session, created)
    individual = _create(admin, db_session, created, own_key=True)

    # Available is opt-in, also with no sign-in of the member's own.
    access = _member_access(member, no_sign_in, db_session)
    assert access is not None
    assert (access.state, access.reason) == (
        MemberIntegrationState.NOT_CONNECTED,
        IntegrationStateReason.NEVER_CONNECTED,
    )
    assert _set_enabled(member, no_sign_in, True, db_session).state is (
        MemberIntegrationState.CONNECTED
    )
    access = api.delete_member_connection(no_sign_in, member, db_session).access
    assert (access.state, access.reason) == (
        MemberIntegrationState.NOT_CONNECTED,
        IntegrationStateReason.TURNED_OFF,
    )

    # The member's own key turns an individual sign-in on.
    api.save_member_connection(
        individual, ConnectionFieldsRequest(fields={"api_key": "k"}), member, db_session
    )
    access = _member_access(member, individual, db_session)
    assert access is not None
    assert (access.state, access.user_enabled) == (
        MemberIntegrationState.CONNECTED,
        True,
    )
    # An individual sign-in that works turns on with Connect.
    set_integration_preferences__no_commit(member.id, [individual], False, db_session)
    db_session.commit()
    assert _set_enabled(member, individual, True, db_session).state is (
        MemberIntegrationState.CONNECTED
    )
    # Off deletes the member's sign-in, as Disconnect does.
    access = _set_enabled(member, individual, False, db_session)
    assert (access.state, access.reason) == (
        MemberIntegrationState.NOT_CONNECTED,
        IntegrationStateReason.TURNED_OFF,
    )
    assert get_connection(db_session, individual, member.id) is None
    assert _status(lambda: _set_enabled(member, individual, True, db_session)) == 400
    api.save_member_connection(
        individual, ConnectionFieldsRequest(fields={"api_key": "k"}), member, db_session
    )
    disconnected = api.delete_member_connection(individual, member, db_session)
    assert (disconnected.access.state, disconnected.access.reason) == (
        MemberIntegrationState.NOT_CONNECTED,
        IntegrationStateReason.TURNED_OFF,
    )
    assert disconnected.status.state is not ConnectionState.CONNECTED
    assert get_connection(db_session, individual, member.id) is None

    # An individual sign-in connects through its own sign-in.
    assert _status(lambda: _set_enabled(member, individual, True, db_session)) == 400

    # A member cannot disconnect a Required integration.
    _set_policy(admin, no_sign_in, PluginInstallationPolicy.REQUIRED, db_session)
    assert (
        _status(lambda: api.delete_member_connection(no_sign_in, member, db_session))
        == 400
    )
    db_session.rollback()


def test_one_availability_write_sets_who_gets_an_integration(
    db_session: Session,
    admin: User,
    group: UserGroup,
    created: list[int],
) -> None:
    integration_id = _create(admin, db_session, created)

    detail = admin_api.set_integration_availability(
        integration_id,
        IntegrationAvailabilityUpdate(
            state=IntegrationAvailability.REQUIRED,
            group_settings=[
                IntegrationGroupSettingChange(
                    group_id=group.id, state=IntegrationAvailability.AVAILABLE
                )
            ],
        ),
        admin,
        db_session,
    )

    assert detail.state is IntegrationAvailability.REQUIRED
    assert [(s.group_id, s.state) for s in detail.group_settings] == [
        (group.id, IntegrationAvailability.AVAILABLE)
    ]
    detail = admin_api.set_integration_availability(
        integration_id,
        IntegrationAvailabilityUpdate(state=IntegrationAvailability.OFF),
        admin,
        db_session,
    )
    assert detail.state is IntegrationAvailability.OFF
    assert len(detail.group_settings) == 1


def test_saving_off_again_gives_no_one_access(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created)
    assert _member_state(member, integration_id, db_session) is not None

    for _ in range(2):
        _set_policy(
            admin, integration_id, PluginInstallationPolicy.NOT_AVAILABLE, db_session
        )
        assert _member_state(member, integration_id, db_session) is None


def test_admin_sets_each_install_setting(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created)

    _set_policy(admin, integration_id, PluginInstallationPolicy.AVAILABLE, db_session)
    # Available is opt-in: the member connects it.
    assert _enabled_in_member_list(member, integration_id, db_session) is False
    _set_policy(
        admin, integration_id, PluginInstallationPolicy.NOT_AVAILABLE, db_session
    )
    assert _enabled_in_member_list(member, integration_id, db_session) is None
    for policy in AVAILABILITY_OF_POLICY:
        _set_policy(admin, integration_id, policy, db_session)
        assert _installation_policy(db_session, integration_id) is policy
    # An integration has no Default setting.
    with pytest.raises(ValueError):
        IntegrationGroupSettingChange.model_validate(
            {"group_id": 1, "state": "DEFAULT"}
        )


def test_install_setting_opens_a_private_integration(
    db_session: Session, admin: User, scoped: User, member: User, created: list[int]
) -> None:
    integration_id = _create(
        scoped, db_session, created, state=IntegrationAvailability.OFF
    )
    assert _enabled_in_member_list(member, integration_id, db_session) is None

    _set_policy(admin, integration_id, PluginInstallationPolicy.AVAILABLE, db_session)
    assert _enabled_in_member_list(member, integration_id, db_session) is False


def _grant_changes(
    db_session: Session, integration_id: int, user_ids: list[UUID]
) -> dict[str, list[UUID]]:
    """The grant changes that make the grants of the integration
    ``user_ids``."""
    granted = {
        grant.user_id
        for grant in load_integration_user_grants(integration_id, db_session)
    }
    return {
        "added_user_ids": sorted(set(user_ids) - granted),
        "removed_user_ids": sorted(granted - set(user_ids)),
    }


def _change_grants(
    user: User,
    integration_id: int,
    db_session: Session,
    *,
    added: list[UUID] | None = None,
    removed: list[UUID] | None = None,
) -> AdminIntegrationDetail:
    return admin_api.set_integration_availability(
        integration_id,
        IntegrationAvailabilityUpdate.model_validate(
            {
                "added_user_ids": [str(user_id) for user_id in added or []],
                "removed_user_ids": [str(user_id) for user_id in removed or []],
            }
        ),
        user,
        db_session,
    )


def _grants(db_session: Session, integration_id: int) -> set[UUID]:
    return {
        grant.user_id
        for grant in load_integration_user_grants(integration_id, db_session)
    }


def _give(
    user: User,
    integration_id: int,
    user_ids: list[UUID],
    db_session: Session,
    group_settings: list[IntegrationGroupSettingChange] | None = None,
) -> AdminIntegrationDetail:
    """Give the integration to exactly ``user_ids``, keeping its company
    setting."""
    return admin_api.set_integration_availability(
        integration_id,
        IntegrationAvailabilityUpdate(
            state=AVAILABILITY_OF_POLICY[
                _installation_policy(db_session, integration_id)
            ],
            group_settings=group_settings or [],
            **_grant_changes(db_session, integration_id, user_ids),
        ),
        user,
        db_session,
    )


@pytest.fixture
def managed_group(
    db_session: Session, scoped: User, member: User
) -> Generator[UserGroup, None, None]:
    """A group that ``scoped`` manages, with ``member`` in it."""
    made = make_group(db_session)
    add_user_to_group(db_session, member, made)
    db_session.add(
        User__UserGroup(user_id=scoped.id, user_group_id=made.id, is_manager=True)
    )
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


@pytest.mark.parametrize("directory_admin_only", [False, True])
def test_the_user_picker_offers_the_users_the_caller_can_give_to(
    db_session: Session,
    make_test_user: MakeTestUser,
    admin: User,
    scoped: User,
    member: User,
    other: User,
    managed_group: UserGroup,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
    directory_admin_only: bool,
) -> None:
    settings = users_api.get_security_settings().model_copy(
        update={"user_directory_admin_only": directory_admin_only}
    )
    monkeypatch.setattr(users_api, "get_security_settings", lambda: settings)
    action_manager = make_test_user("u15-action-manager")
    action_manager.effective_permissions = [Permission.MANAGE_ACTIONS.value]
    db_session.commit()
    wanted = {admin.id, scoped.id, member.id, other.id, action_manager.id}

    def offered(user: User) -> set[UUID]:
        return {
            snapshot.id
            for snapshot in users_api.list_all_users_basic_info(
                request=MagicMock(state=SimpleNamespace(token_scopes=None)),
                include_api_keys=False,
                user=user,
                db_session=db_session,
                manageable_for=Permission.MANAGE_ACTIONS,
            )
            if snapshot.id in wanted
        }

    assert offered(admin) == wanted
    assert offered(action_manager) == wanted
    assert offered(scoped) == {scoped.id, member.id}
    assert offered(member) == set()


def test_a_scoped_manager_gives_its_integration_within_its_groups(
    db_session: Session,
    admin: User,
    scoped: User,
    member: User,
    other: User,
    managed_group: UserGroup,
    created: list[int],
) -> None:
    integration_id = _create(
        scoped, db_session, created, state=IntegrationAvailability.OFF
    )
    detail = admin_api.get_integration_admin(integration_id, scoped, db_session)
    assert (
        detail.access_scope.can_set_company_access,
        detail.access_scope.group_ids,
    ) == (False, [managed_group.id])
    assert (
        admin_api.get_integration_admin(
            integration_id, admin, db_session
        ).access_scope.group_ids
        is None
    )
    assert _enabled_in_member_list(member, integration_id, db_session) is None

    given = _give(scoped, integration_id, [scoped.id, member.id], db_session)
    assert {grant.user_id for grant in given.user_grants} == {scoped.id, member.id}
    assert _enabled_in_member_list(member, integration_id, db_session) is False

    # A user outside the manager's groups, the company setting, and a member
    # who manages nothing are refused.
    assert (
        _status(
            lambda: _give(scoped, integration_id, [scoped.id, other.id], db_session)
        )
        == 403
    )
    db_session.rollback()
    assert (
        _status(
            lambda: _set_policy(
                scoped, integration_id, PluginInstallationPolicy.AVAILABLE, db_session
            )
        )
        == 403
    )
    db_session.rollback()
    assert _status(lambda: _give(member, integration_id, [], db_session)) == 403
    db_session.rollback()

    # A group setting within its groups.
    _give(
        scoped,
        integration_id,
        [scoped.id],
        db_session,
        [
            IntegrationGroupSettingChange(
                group_id=managed_group.id, state=IntegrationAvailability.AVAILABLE
            )
        ],
    )
    assert _enabled_in_member_list(member, integration_id, db_session) is False


def test_an_availability_write_with_no_company_setting_keeps_it(
    db_session: Session, admin: User, group: UserGroup, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created)
    _set_policy(admin, integration_id, PluginInstallationPolicy.REQUIRED, db_session)

    admin_api.set_integration_availability(
        integration_id,
        IntegrationAvailabilityUpdate.model_validate(
            {
                "group_settings": [
                    {"group_id": group.id, "state": IntegrationAvailability.OFF.value}
                ]
            }
        ),
        admin,
        db_session,
    )

    assert _installation_policy(db_session, integration_id) is (
        PluginInstallationPolicy.REQUIRED
    )
    assert _group_settings(db_session, integration_id) == {
        group.id: PluginInstallationPolicy.NOT_AVAILABLE
    }


def test_a_scoped_manager_changes_its_groups_with_no_company_setting(
    db_session: Session, scoped: User, managed_group: UserGroup, created: list[int]
) -> None:
    integration_id = _create(
        scoped, db_session, created, state=IntegrationAvailability.OFF
    )

    detail = admin_api.set_integration_availability(
        integration_id,
        IntegrationAvailabilityUpdate.model_validate(
            {
                "group_settings": [
                    {
                        "group_id": managed_group.id,
                        "state": IntegrationAvailability.AVAILABLE.value,
                    }
                ]
            }
        ),
        scoped,
        db_session,
    )

    assert detail.state is IntegrationAvailability.OFF
    assert _installation_policy(db_session, integration_id) is (
        PluginInstallationPolicy.NOT_AVAILABLE
    )
    assert _group_settings(db_session, integration_id) == {
        managed_group.id: PluginInstallationPolicy.AVAILABLE
    }


def test_each_grant_save_carries_only_its_change(
    db_session: Session, admin: User, member: User, other: User, created: list[int]
) -> None:
    """Two admins open the page that shows ``member``. One gives the
    integration to ``other``, the other takes it from ``member``: each request
    carries only its change, so each other grant stays."""
    integration_id = _create(
        admin, db_session, created, state=IntegrationAvailability.OFF
    )
    _change_grants(admin, integration_id, db_session, added=[member.id])

    _change_grants(admin, integration_id, db_session, added=[other.id])
    assert _grants(db_session, integration_id) == {member.id, other.id}
    _change_grants(admin, integration_id, db_session, removed=[member.id])
    assert _grants(db_session, integration_id) == {other.id}


def test_a_scoped_manager_adds_and_removes_only_users_in_its_groups(
    db_session: Session,
    scoped: User,
    member: User,
    other: User,
    managed_group: UserGroup,  # noqa: ARG001
    created: list[int],
) -> None:
    """``member`` is in a group that ``scoped`` manages; ``other`` is not. An
    integration given to ``other`` leaves the scope of ``scoped``
    (``test_a_scoped_manager_stops_managing_an_integration_given_outside_its_scope``)."""
    integration_id = _create(
        scoped, db_session, created, state=IntegrationAvailability.OFF
    )

    _change_grants(scoped, integration_id, db_session, added=[member.id])
    assert member.id in _grants(db_session, integration_id)
    assert (
        _status(
            lambda: _change_grants(
                scoped,
                integration_id,
                db_session,
                added=[other.id],
                removed=[member.id],
            )
        )
        == 403
    )
    db_session.rollback()
    assert member.id in _grants(db_session, integration_id)

    _change_grants(scoped, integration_id, db_session, removed=[member.id])
    assert member.id not in _grants(db_session, integration_id)
    assert other.id not in _grants(db_session, integration_id)


def test_a_scoped_manager_stops_managing_an_integration_given_outside_its_scope(
    db_session: Session,
    admin: User,
    scoped: User,
    group: UserGroup,
    managed_group: UserGroup,  # noqa: ARG001
    created: list[int],
) -> None:
    integration_id = _create(
        scoped, db_session, created, state=IntegrationAvailability.OFF
    )
    assert admin_api.get_integration_admin(
        integration_id, scoped, db_session
    ).can_manage
    _give(
        admin,
        integration_id,
        [scoped.id],
        db_session,
        [
            IntegrationGroupSettingChange(
                group_id=group.id, state=IntegrationAvailability.AVAILABLE
            )
        ],
    )

    assert not admin_api.get_integration_admin(
        integration_id, scoped, db_session
    ).can_manage
    for write in (
        lambda: admin_api.update_integration(
            integration_id, IntegrationUpdate(name="Renamed"), scoped, db_session
        ),
        lambda: admin_api.delete_integration(integration_id, scoped, db_session),
        lambda: admin_api.refresh_integration_actions(
            integration_id, scoped, db_session
        ),
        lambda: admin_api.link_integration_server_url(
            integration_id,
            ServerUrlRequest(url="https://more.example.com"),
            scoped,
            db_session,
        ),
        lambda: admin_api.save_organization_connection(
            integration_id,
            ConnectionFieldsRequest(fields={"api_key": "k"}),
            scoped,
            db_session,
        ),
        lambda: _give(scoped, integration_id, [scoped.id], db_session),
    ):
        assert _status(write) == 403
        db_session.rollback()


def test_a_scoped_manager_cannot_change_an_integration_of_another(
    db_session: Session,
    admin: User,
    scoped: User,
    member: User,
    managed_group: UserGroup,  # noqa: ARG001
    created: list[int],
) -> None:
    of_admin = _create(admin, db_session, created, state=IntegrationAvailability.OFF)
    _give(admin, of_admin, [scoped.id, member.id], db_session)

    # It can use the integration, so it sees it, but not whom it is given to.
    assert (
        admin_api.get_integration_admin(of_admin, scoped, db_session).user_grants == []
    )

    assert _status(lambda: _give(scoped, of_admin, [member.id], db_session)) == 403
    db_session.rollback()


@pytest.mark.parametrize("creator", ["admin", "scoped"])
def test_the_creator_of_an_off_integration_can_use_it(
    db_session: Session,
    admin: User,
    scoped: User,
    member: User,
    created: list[int],
    creator: str,
) -> None:
    user = admin if creator == "admin" else scoped
    integration_id = _create(
        user, db_session, created, state=IntegrationAvailability.OFF
    )

    assert _installation_policy(db_session, integration_id) is NOT_AVAILABLE_POLICY
    # The creator has access as its owner. Only a scoped manager's own add
    # turns it on; an admin turns it on from their own list.
    assert _enabled_in_member_list(user, integration_id, db_session) is (
        creator == "scoped"
    )
    assert _member_access(member, integration_id, db_session) is None


def test_a_personal_add_is_private_and_on_for_an_admin(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    detail = api.create_own_integration(
        IntegrationCreate(
            state=IntegrationAvailability.AVAILABLE,
            name=f"weather-{uuid4().hex[:8]}",
            auth_mode=IntegrationAuthMode.NONE,
            config=OpenApiConfigInput(openapi_document=json.dumps(OPENAPI_SPEC)),
        ),
        admin,
        db_session,
    )
    created.append(detail.id)

    assert _installation_policy(db_session, detail.id) is NOT_AVAILABLE_POLICY
    assert _enabled_in_member_list(admin, detail.id, db_session) is True
    assert _member_access(member, detail.id, db_session) is None


def test_making_an_off_integration_available_keeps_its_users(
    db_session: Session,
    admin: User,
    member: User,
    created: list[int],
) -> None:
    integration_id = _create(
        admin, db_session, created, state=IntegrationAvailability.OFF
    )
    _give(admin, integration_id, [member.id], db_session)

    _set_policy(admin, integration_id, PluginInstallationPolicy.AVAILABLE, db_session)
    assert (
        _installation_policy(db_session, integration_id)
        is PluginInstallationPolicy.AVAILABLE
    )
    assert [
        grant.user_id
        for grant in admin_api.get_integration_admin(
            integration_id, admin, db_session
        ).user_grants
    ] == [member.id]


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
    admin_api.set_integration_availability(
        integration_id,
        IntegrationAvailabilityUpdate(
            state=AVAILABILITY_OF_POLICY[
                _installation_policy(db_session, integration_id)
            ],
            group_settings=[
                IntegrationGroupSettingChange(
                    group_id=group_id,
                    state=AVAILABILITY_OF_POLICY[policy]
                    if policy is not None
                    else None,
                )
            ],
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
    integration_id = _create(
        admin, db_session, created, state=IntegrationAvailability.OFF
    )
    assert _member_state(member, integration_id, db_session) is None
    assert _member_state(other, integration_id, db_session) is None

    _set_group_setting(
        admin, integration_id, group.id, PluginInstallationPolicy.AVAILABLE, db_session
    )
    detail = admin_api.get_integration_admin(integration_id, admin, db_session)
    assert [(setting.group_id, setting.state) for setting in detail.group_settings] == [
        (group.id, IntegrationAvailability.AVAILABLE)
    ]
    assert (
        _member_state(member, integration_id, db_session)
        is MemberIntegrationState.NOT_CONNECTED
    )
    [row] = [
        row
        for row in api.list_integrations_for_member(other, db_session)
        if row.id == integration_id
    ]
    assert row.access.state is MemberIntegrationState.NOT_AVAILABLE
    assert (row.credential_fields, row.server_url) == ([], None)

    _set_group_setting(admin, integration_id, group.id, None, db_session)
    assert (
        admin_api.get_integration_admin(
            integration_id, admin, db_session
        ).group_settings
        == []
    )
    assert _member_state(member, integration_id, db_session) is None
    assert _member_state(other, integration_id, db_session) is None


def test_a_group_setting_keeps_the_users(
    db_session: Session,
    admin: User,
    other: User,
    group: UserGroup,
    created: list[int],
) -> None:
    integration_id = _create(
        admin, db_session, created, state=IntegrationAvailability.OFF
    )
    _give(admin, integration_id, [other.id], db_session)

    _set_group_setting(
        admin, integration_id, group.id, PluginInstallationPolicy.AVAILABLE, db_session
    )

    assert [
        grant.user_id
        for grant in admin_api.get_integration_admin(
            integration_id, admin, db_session
        ).user_grants
    ] == [other.id]
    assert (
        _member_state(other, integration_id, db_session)
        is MemberIntegrationState.NOT_CONNECTED
    )


def test_a_scoped_manager_sets_no_setting_of_a_group_it_does_not_manage(
    db_session: Session,
    scoped: User,
    group: UserGroup,
    created: list[int],
) -> None:
    integration_id = _create(
        scoped, db_session, created, state=IntegrationAvailability.OFF
    )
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


def test_only_more_access_waits_for_the_setup(
    db_session: Session,
    admin: User,
    member: User,
    other: User,
    group: UserGroup,
    managed_group: UserGroup,
    created: list[int],
) -> None:
    integration_id = _create(
        admin,
        db_session,
        created,
        state=IntegrationAvailability.AVAILABLE,
        sign_in=True,
    )
    admin_api.save_organization_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": "k"}),
        admin,
        db_session,
    )

    def put(
        state: IntegrationAvailability,
        user_ids: list[UUID] | None = None,
        *groups: tuple[UserGroup, IntegrationAvailability | None],
    ) -> AdminIntegrationDetail:
        return admin_api.set_integration_availability(
            integration_id,
            IntegrationAvailabilityUpdate(
                state=state,
                group_settings=[
                    IntegrationGroupSettingChange(group_id=g.id, state=s)
                    for g, s in groups
                ],
                **(
                    _grant_changes(db_session, integration_id, user_ids)
                    if user_ids is not None
                    else {}
                ),
            ),
            admin,
            db_session,
        )

    available = IntegrationAvailability.AVAILABLE
    put(
        available,
        [member.id, other.id],
        (group, IntegrationAvailability.REQUIRED),
    )
    _lose_organization_connection(integration_id, db_session)

    # Less access than now: a user, a group setting, and a group with no
    # setting of its own that goes Off.
    assert [grant.user_id for grant in put(available, [member.id]).user_grants] == [
        member.id
    ]
    assert put(available, None, (group, None)).group_settings == []
    put(available, None, (managed_group, IntegrationAvailability.OFF))
    # More access than now.
    for more in (
        lambda: put(IntegrationAvailability.REQUIRED),
        lambda: put(available, [member.id, other.id]),
        lambda: put(available, None, (managed_group, available)),
        lambda: put(available, None, (group, IntegrationAvailability.REQUIRED)),
        # With no setting of its own, the group gets the higher company one.
        lambda: put(available, None, (managed_group, None)),
    ):
        assert _status(more) == 400
        db_session.rollback()

    # From a stored Required that lost its setup, one write takes the company
    # setting Off and gives a group Available, which is lower than Required.
    admin_api.save_organization_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": "k"}),
        admin,
        db_session,
    )
    put(IntegrationAvailability.REQUIRED)
    _lose_organization_connection(integration_id, db_session)
    detail = put(IntegrationAvailability.OFF, None, (group, available))
    assert detail.state is IntegrationAvailability.OFF
    assert (group.id, available) in {
        (s.group_id, s.state) for s in detail.group_settings
    }


@pytest.mark.parametrize("route", ["delete_connection", "enabled", "tool_preferences"])
def test_a_member_cannot_disconnect_a_required_integration(
    db_session: Session,
    admin: User,
    member: User,
    created: list[int],
    route: str,
) -> None:
    integration_id = _create(admin, db_session, created, own_key=True)
    _set_policy(admin, integration_id, PluginInstallationPolicy.REQUIRED, db_session)
    api.save_member_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": "k"}),
        member,
        db_session,
    )
    tool = get_openapi_tool_for_integration(integration_id, db_session)
    assert tool is not None
    disconnect = {
        "delete_connection": lambda: api.delete_member_connection(
            integration_id, member, db_session
        ),
        "enabled": lambda: _set_enabled(member, integration_id, False, db_session),
        "tool_preferences": lambda: update_tool_user_preferences(
            tool.id, ToolUserPreferences(enabled_in_chat=False), db_session, member
        ),
    }[route]

    with pytest.raises(OnyxError, match="Required. You cannot turn it off."):
        disconnect()
    db_session.rollback()

    row = api.get_integration_for_member(integration_id, member, db_session)
    assert row.status.state is ConnectionState.CONNECTED
    assert row.access.state is MemberIntegrationState.CONNECTED


def test_the_old_tool_route_turns_off_and_keeps_the_sign_in(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    """The old tool preference is the on/off choice only; Disconnect is the
    route that deletes the user's sign-in."""
    integration_id = _create(admin, db_session, created, own_key=True)
    api.save_member_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": "k"}),
        member,
        db_session,
    )
    tool = get_openapi_tool_for_integration(integration_id, db_session)
    assert tool is not None

    update_tool_user_preferences(
        tool.id, ToolUserPreferences(enabled_in_chat=False), db_session, member
    )

    access = _member_access(member, integration_id, db_session)
    assert access is not None
    assert (access.user_enabled, access.user_choice) == (False, False)
    assert get_connection(db_session, integration_id, member.id) is not None


def test_the_old_tool_route_turns_on_only_a_connected_sign_in(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created, own_key=True)
    tool = get_openapi_tool_for_integration(integration_id, db_session)
    assert tool is not None

    def turn_on() -> None:
        update_tool_user_preferences(
            tool.id, ToolUserPreferences(enabled_in_chat=True), db_session, member
        )

    assert _status(turn_on) == 400
    db_session.rollback()
    access = _member_access(member, integration_id, db_session)
    assert access is not None and access.user_choice is None


def test_the_old_tool_route_cannot_turn_off_a_required_integration(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created)
    _set_policy(admin, integration_id, PluginInstallationPolicy.REQUIRED, db_session)
    tool = get_openapi_tool_for_integration(integration_id, db_session)
    assert tool is not None

    def set_preference(enabled: bool) -> None:
        update_tool_user_preferences(
            tool.id, ToolUserPreferences(enabled_in_chat=enabled), db_session, member
        )

    assert _status(lambda: set_preference(False)) == 400
    db_session.rollback()
    access = _member_access(member, integration_id, db_session)
    assert access is not None
    assert (access.user_enabled, access.user_choice) == (True, None)


def _lose_organization_connection(integration_id: int, db_session: Session) -> None:
    """A connection that goes away with no admin action, as when the provider
    revokes it. The route refuses this for a Required integration."""
    delete_connection__no_commit(db_session, integration_id, None)
    db_session.commit()


@pytest.mark.parametrize("required_for", ["company", "group"])
def test_a_required_integration_keeps_its_organization_connection(
    db_session: Session,
    admin: User,
    group: UserGroup,
    created: list[int],
    required_for: str,
) -> None:
    integration_id = _create(admin, db_session, created, sign_in=True)
    admin_api.save_organization_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": "k"}),
        admin,
        db_session,
    )

    def put(
        state: IntegrationAvailability, group_state: IntegrationAvailability | None
    ) -> None:
        admin_api.set_integration_availability(
            integration_id,
            IntegrationAvailabilityUpdate(
                state=state,
                group_settings=[
                    IntegrationGroupSettingChange(group_id=group.id, state=group_state)
                ],
            ),
            admin,
            db_session,
        )

    if required_for == "company":
        put(IntegrationAvailability.REQUIRED, None)
    else:
        put(IntegrationAvailability.AVAILABLE, IntegrationAvailability.REQUIRED)

    with pytest.raises(OnyxError, match="Lower its install setting"):
        admin_api.delete_organization_connection(integration_id, admin, db_session)
    db_session.rollback()
    assert (
        admin_api.get_integration_admin(integration_id, admin, db_session).setup_reason
        is None
    )

    put(IntegrationAvailability.AVAILABLE, None)
    admin_api.delete_organization_connection(integration_id, admin, db_session)
    assert (
        admin_api.get_integration_admin(integration_id, admin, db_session).setup_reason
        is not None
    )


def test_a_sign_in_keeps_the_integration_on_under_a_lower_setting(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created, own_key=True)
    _set_policy(admin, integration_id, PluginInstallationPolicy.REQUIRED, db_session)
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


def test_a_sign_in_turns_a_saved_off_choice_on(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created, own_key=True)
    set_integration_preferences__no_commit(
        member.id, [integration_id], False, db_session
    )
    db_session.commit()

    api.save_member_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": "member-key"}),
        member,
        db_session,
    )

    access = _member_access(member, integration_id, db_session)
    assert access is not None
    assert (access.user_enabled, access.user_choice) == (True, True)


def test_a_sign_in_of_a_user_with_no_access_saves_no_key(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    integration_id = _create(
        admin, db_session, created, state=IntegrationAvailability.OFF, own_key=True
    )
    integration = db_session.get_one(Integration, integration_id)

    with pytest.raises(OnyxError):
        save_connection_fields__no_commit(
            integration, member, {"api_key": "member-key"}, db_session
        )
    # Nothing is written, also in the transaction that refused it.
    assert get_connection(db_session, integration_id, member.id) is None
    db_session.rollback()


def test_a_required_integration_that_lost_its_setup_takes_a_lower_setting(
    db_session: Session, admin: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created, sign_in=True)
    admin_api.save_organization_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": "k"}),
        admin,
        db_session,
    )
    _set_policy(admin, integration_id, PluginInstallationPolicy.REQUIRED, db_session)
    _lose_organization_connection(integration_id, db_session)
    assert (
        admin_api.get_integration_admin(integration_id, admin, db_session).setup_reason
        is not None
    )

    _set_policy(admin, integration_id, PluginInstallationPolicy.AVAILABLE, db_session)

    assert _installation_policy(db_session, integration_id) is (
        PluginInstallationPolicy.AVAILABLE
    )


def test_a_shared_integration_whose_organization_account_needs_a_reconnect_takes_only_a_lower_setting(
    db_session: Session, admin: User, created: list[int]
) -> None:
    """The Actions page shows that the setup needs the organization account
    again, so a write that gives the integration to more people is refused,
    and a lower setting is saved."""
    integration_id = _create(admin, db_session, created, sign_in=True)
    admin_api.save_organization_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": "k"}),
        admin,
        db_session,
    )
    connection = get_connection(db_session, integration_id, None)
    assert connection is not None
    mark_connection_needs_reconnect__no_commit(db_session, connection, "revoked")
    db_session.commit()
    assert (
        admin_api.get_integration_admin(integration_id, admin, db_session).setup_reason
        is not None
    )

    with pytest.raises(OnyxError, match="Finish the setup"):
        _set_policy(
            admin, integration_id, PluginInstallationPolicy.REQUIRED, db_session
        )
    db_session.rollback()
    assert _installation_policy(db_session, integration_id) is (
        PluginInstallationPolicy.AVAILABLE
    )

    _set_policy(
        admin, integration_id, PluginInstallationPolicy.NOT_AVAILABLE, db_session
    )
    assert _installation_policy(db_session, integration_id) is (
        PluginInstallationPolicy.NOT_AVAILABLE
    )


def test_the_old_tool_route_does_not_install_one_that_needs_setup(
    db_session: Session, admin: User, created: list[int]
) -> None:
    integration_id = _create(admin, db_session, created, sign_in=True)
    tool = get_openapi_tool_for_integration(integration_id, db_session)
    assert tool is not None

    def install() -> None:
        update_custom_tool(
            tool.id, CustomToolUpdate(default_chat_enabled=True), db_session, admin
        )

    with pytest.raises(OnyxError, match="Finish the setup"):
        install()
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
            state=IntegrationAvailability.REQUIRED,
            sign_in=True,
        )

    before = len(admin_api.list_integrations_admin(admin, db_session))
    with pytest.raises(OnyxError, match="Finish its setup, then make it Required"):
        create()
    db_session.rollback()
    assert len(admin_api.list_integrations_admin(admin, db_session)) == before
    # One with no sign-in needs no setup, so Required is accepted.
    integration_id = _create(
        admin, db_session, created, state=IntegrationAvailability.REQUIRED
    )
    assert _installation_policy(db_session, integration_id) is (
        PluginInstallationPolicy.REQUIRED
    )


def _integration_count(admin: User, db_session: Session) -> int:
    db_session.rollback()
    return len(admin_api.list_integrations_admin(admin, db_session))


def test_a_create_saves_its_group_settings_and_user_grants(
    db_session: Session,
    admin: User,
    member: User,
    other: User,
    group: UserGroup,
    created: list[int],
) -> None:
    """``member`` is in ``group``; ``other`` gets a grant. The setup of a
    shared key is pending, which only a Required setting waits for."""
    integration_id = _create(
        admin,
        db_session,
        created,
        state=IntegrationAvailability.OFF,
        sign_in=True,
        group_settings=[
            IntegrationGroupSettingChange(
                group_id=group.id, state=IntegrationAvailability.AVAILABLE
            )
        ],
        user_ids=[other.id],
    )

    db_session.expire_all()
    detail = admin_api.get_integration_admin(integration_id, admin, db_session)
    assert detail.state is IntegrationAvailability.OFF
    assert [(setting.group_id, setting.state) for setting in detail.group_settings] == [
        (group.id, IntegrationAvailability.AVAILABLE)
    ]
    assert [grant.user_id for grant in detail.user_grants] == [other.id]
    for user in (member, other):
        assert _member_access(user, integration_id, db_session) is not None


def test_a_create_with_a_required_group_that_needs_setup_creates_nothing(
    db_session: Session,
    admin: User,
    other: User,
    group: UserGroup,
) -> None:
    before = _integration_count(admin, db_session)

    with pytest.raises(OnyxError, match="Finish its setup, then make it Required"):
        _create(
            admin,
            db_session,
            [],
            state=IntegrationAvailability.AVAILABLE,
            sign_in=True,
            group_settings=[
                IntegrationGroupSettingChange(
                    group_id=group.id, state=IntegrationAvailability.REQUIRED
                )
            ],
            user_ids=[other.id],
        )

    assert _integration_count(admin, db_session) == before


def test_a_scoped_manager_creates_with_access_only_within_its_groups(
    db_session: Session,
    admin: User,
    scoped: User,
    member: User,
    other: User,
    group: UserGroup,
    managed_group: UserGroup,
    created: list[int],
) -> None:
    """``member`` is in ``managed_group``, which ``scoped`` manages; ``group``
    and ``other`` are outside its scope."""
    before = _integration_count(admin, db_session)
    for group_id, user_id in ((group.id, member.id), (managed_group.id, other.id)):
        with pytest.raises(OnyxError) as refused:
            _create(
                scoped,
                db_session,
                created,
                group_settings=[
                    IntegrationGroupSettingChange(
                        group_id=group_id, state=IntegrationAvailability.AVAILABLE
                    )
                ],
                user_ids=[user_id],
            )
        assert refused.value.status_code == 403
        assert _integration_count(admin, db_session) == before

    integration_id = _create(
        scoped,
        db_session,
        created,
        group_settings=[
            IntegrationGroupSettingChange(
                group_id=managed_group.id, state=IntegrationAvailability.AVAILABLE
            )
        ],
        user_ids=[member.id],
    )

    detail = admin_api.get_integration_admin(integration_id, scoped, db_session)
    assert detail.can_manage
    assert detail.state is IntegrationAvailability.OFF
    assert [setting.group_id for setting in detail.group_settings] == [managed_group.id]
    assert [grant.user_id for grant in detail.user_grants] == [member.id]


@pytest.mark.parametrize("grant", ["user", "group"])
def test_a_personal_add_takes_no_group_settings_or_user_grants(
    db_session: Session, admin: User, member: User, group: UserGroup, grant: str
) -> None:
    before = _integration_count(admin, db_session)

    with pytest.raises(OnyxError) as refused:
        api.create_own_integration(
            IntegrationCreate(
                name=f"weather-{uuid4().hex[:8]}",
                auth_mode=IntegrationAuthMode.NONE,
                config=OpenApiConfigInput(openapi_document=json.dumps(OPENAPI_SPEC)),
                added_user_ids=[member.id] if grant == "user" else [],
                group_settings=(
                    [
                        IntegrationGroupSettingChange(
                            group_id=group.id, state=IntegrationAvailability.AVAILABLE
                        )
                    ]
                    if grant == "group"
                    else []
                ),
            ),
            admin,
            db_session,
        )

    assert refused.value.status_code == 400
    assert _integration_count(admin, db_session) == before


def test_an_onyx_login_integration_with_no_login_token_says_how_to_fix_it(
    db_session: Session, admin: User, member: User, created: list[int]
) -> None:
    detail = admin_api.create_integration(
        IntegrationCreate(
            name=f"login-{uuid4().hex[:8]}",
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.ONYX_LOGIN,
            header_template={"Authorization": "Bearer {access_token}"},
            config=OpenApiConfigInput(openapi_document=json.dumps(OPENAPI_SPEC)),
        ),
        admin,
        db_session,
    )
    created.append(detail.id)

    access = _member_access(member, detail.id, db_session)

    assert access is not None
    assert (access.state, access.reason, access.message) == (
        MemberIntegrationState.NOT_CONNECTED,
        IntegrationStateReason.ONYX_LOGIN_UNAVAILABLE,
        ONYX_LOGIN_UNAVAILABLE_REASON,
    )
    with pytest.raises(OnyxError, match="single sign-on"):
        _set_enabled(member, detail.id, True, db_session)
