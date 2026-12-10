"""The integrations that Craft uses for a user and for the tasks of the user."""

import ipaddress
import re
from collections.abc import Collection, Sequence
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.db.enums import (
    ExternalAppType,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationKind,
)
from onyx.db.integration import (
    list_external_apps_by_integration,
    list_integrations_by_ids,
)
from onyx.db.integration_access import load_user_integration_states
from onyx.db.integration_policy import (
    list_removed_integrations,
    list_task_integration_ids,
    list_task_integration_links,
    replace_task_integration_links__no_commit,
)
from onyx.db.models import ExternalApp, Integration, IntegrationAction, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.actions import integration_actions
from onyx.integrations.connection_models import (
    ConnectionState,
    IntegrationStatus,
    ResolvedConnection,
)
from onyx.integrations.connections import integration_statuses, resolve_connection
from onyx.integrations.models import (
    ActionSettings,
    ApiShape,
    ApprovalMode,
    EffectivePolicy,
    UsableIntegrationIds,
)
from onyx.integrations.policy import (
    always_asks,
    parse_action_settings,
    resolve_action_policies,
)
from onyx.server.features.scheduled_tasks.models import (
    TaskActionView,
    TaskIntegrationProblem,
    TaskIntegrationProblemKind,
    TaskIntegrationView,
)
from onyx.tools.models import IntegrationLinkConfiguration
from onyx.tools.tool_implementations.api_app.connect_tool import card_can_connect


def load_usable_integration_ids(
    db_session: Session, user_id: UUID
) -> UsableIntegrationIds:
    states = [
        state
        for state in load_user_integration_states([user_id], db_session)
        if state.integration_enabled
    ]
    return UsableIntegrationIds(
        on=frozenset(state.integration_id for state in states if state.on),
        accessible=frozenset(state.integration_id for state in states),
    )


def _interactive_policies(
    db_session: Session,
    integration: Integration,
    actions: Sequence[IntegrationAction],
    action_keys: Collection[str],
    user_id: UUID | None,
    link_settings: ActionSettings | None,
) -> dict[str, EffectivePolicy]:
    return resolve_action_policies(
        db_session,
        integration=integration,
        actions=actions,
        action_keys=action_keys,
        user_id=user_id,
        link_settings=link_settings,
        approval_mode=ApprovalMode.INTERACTIVE,
        chat_session_id=None,
    )


def _integration_view(
    db_session: Session,
    integration: Integration,
    actions: Sequence[IntegrationAction],
    status: IntegrationStatus,
    settings: ActionSettings | None,
    app: ExternalApp | None,
) -> TaskIntegrationView:
    inherited = _interactive_policies(
        db_session,
        integration,
        actions,
        [action.key for action in actions],
        None,
        ActionSettings(),
    )
    return TaskIntegrationView(
        id=integration.id,
        name=integration.name,
        kind=integration.kind,
        app_type=app.app_type if app is not None else None,
        status=status,
        enabled=settings is not None,
        action_settings=(
            _known_actions(settings, {action.key for action in actions})
            if settings is not None
            else None
        ),
        runnable=_has_chat_tools(integration, app),
        actions=[
            TaskActionView(
                key=action.key,
                display_name=action.display_name,
                description=action.description,
                read_only=action.read_only,
                integration_policy=inherited[action.key],
                locked=inherited[action.key] is EffectivePolicy.BLOCKED
                or not integration.users_can_save_always_allow
                or always_asks(integration.kind, action.key),
            )
            for action in actions
        ],
    )


def _has_chat_tools(integration: Integration, app: ExternalApp | None) -> bool:
    """An enabled integration whose actions are chat tools
    (``build_integration_chat_tools``): each one but a URL-pattern app, or an
    API integration with neither an ``api_app`` nor an ``external_app``."""
    if not integration.enabled:
        return False
    if (
        integration.kind is not IntegrationKind.API
        or integration.api_app_id is not None
    ):
        return True
    return app is not None and ApiShape.of_external_app(app.app_type).has_chat_tools


def _known_actions(settings: ActionSettings, keys: set[str]) -> ActionSettings:
    return settings.model_copy(
        update={
            "actions": {
                key: value for key, value in settings.actions.items() if key in keys
            }
        }
    )


def list_task_integration_views(
    db_session: Session, user: User, task_id: UUID | None
) -> list[TaskIntegrationView]:
    """Each integration that is on for the user, that chat can run and that
    is connected, and each integration of the task that the user has access
    to, also one that is off, not connected or that chat cannot run, so that
    a save keeps its settings.
    ``task_id`` None gives the catalog for a new task: each integration is
    enabled and each action inherits. The stored settings leave out action
    keys that the integration has no more, so a save does not send them
    back."""
    links = (
        {
            link.integration_id: parse_action_settings(link.action_settings)
            for link in list_task_integration_links(db_session, task_id)
        }
        if task_id is not None
        else {}
    )
    states = {
        state.integration_id: state
        for state in load_user_integration_states([user.id], db_session)
    }
    apps = list_external_apps_by_integration(list(states), db_session)
    candidates = [
        integration
        for integration in list_integrations_by_ids(list(states), db_session)
        if integration.id in links
        or (
            states[integration.id].on
            and _has_chat_tools(integration, apps.get(integration.id))
        )
    ]
    statuses = integration_statuses(candidates, user, db_session)
    views = [
        _integration_view(
            db_session,
            integration,
            integration_actions(integration.id, db_session),
            statuses[integration.id],
            links.get(integration.id) if task_id is not None else ActionSettings(),
            apps.get(integration.id),
        )
        for integration in candidates
        if integration.id in links
        or statuses[integration.id].state is ConnectionState.CONNECTED
    ]
    return sorted(views, key=lambda view: (view.name.lower(), view.id))


def task_integration_problems(
    db_session: Session,
    user: User,
    task_ids: Sequence[UUID],
    *,
    acquire: bool = False,
) -> dict[UUID, list[TaskIntegrationProblem]]:
    """The integrations of each task of ``user`` that a run cannot use now.
    With ``acquire``, a run gets a new client-credentials token first, as a
    chat call does after the service rejects the old one."""
    links = list_task_integration_ids(db_session, task_ids)
    linked = {integration_id for _, integration_id in links}
    integrations = {i.id: i for i in list_integrations_by_ids(linked, db_session)}
    accessible = {
        state.integration_id
        for state in load_user_integration_states([user.id], db_session, linked)
    }
    apps = list_external_apps_by_integration(list(integrations), db_session)
    # A run uses only the integrations that chat can run.
    runnable = [
        i
        for i in integrations.values()
        if i.id in accessible and _has_chat_tools(i, apps.get(i.id))
    ]
    statuses = integration_statuses(runnable, user, db_session)
    if acquire:
        for integration in runnable:
            if (
                integration.auth_method is IntegrationAuthMethod.CLIENT_CREDENTIALS
                and statuses[integration.id].state is ConnectionState.NOT_SET_UP
                and isinstance(
                    resolve_connection(integration, user, db_session),
                    ResolvedConnection,
                )
            ):
                statuses[integration.id] = IntegrationStatus(
                    state=ConnectionState.CONNECTED, reason=None
                )
    # A delete that commits between the reads above can make a deleted
    # integration look signed out. Its removal record stands for it.
    unconnected = [
        integration_id
        for integration_id, status in statuses.items()
        if status.state is not ConnectionState.CONNECTED
    ]
    if unconnected:
        still = {i.id for i in list_integrations_by_ids(unconnected, db_session)}
        for integration_id in unconnected:
            if integration_id not in still:
                integrations.pop(integration_id, None)
    problems: dict[UUID, list[TaskIntegrationProblem]] = {
        task_id: [] for task_id in task_ids
    }
    for task_id, integration_id in links:
        # Deleted after the link read: its removal record stands for it.
        if (integration := integrations.get(integration_id)) is None:
            continue
        if integration_id not in accessible:
            kind = TaskIntegrationProblemKind.NO_ACCESS
        elif not integration.enabled:
            kind = TaskIntegrationProblemKind.DISABLED
        elif integration_id not in statuses:
            continue
        elif (state := statuses[integration_id].state) is ConnectionState.CONNECTED:
            continue
        elif (
            state is not ConnectionState.NOT_SET_UP
            and integration.auth_mode is not IntegrationAuthMode.SHARED
            # Onyx sign-in: the owner signs in to Onyx again.
            and (
                card_can_connect(integration.auth_method)
                or integration.auth_method is IntegrationAuthMethod.ONYX_LOGIN
            )
        ):
            kind = TaskIntegrationProblemKind.NEEDS_SIGN_IN
        else:
            kind = TaskIntegrationProblemKind.NEEDS_ADMIN
        problems[task_id].append(
            TaskIntegrationProblem(
                integration_id=integration_id, name=integration.name, kind=kind
            )
        )
    # A deleted integration has no link row left; its record stands for it.
    for record in list_removed_integrations(db_session, task_ids):
        problems[record.scheduled_task_id].append(
            TaskIntegrationProblem(
                integration_id=None,
                name=record.integration_name,
                kind=TaskIntegrationProblemKind.REMOVED,
                removed_id=record.id,
            )
        )
    return problems


def replace_task_integrations__no_commit(
    db_session: Session,
    user: User,
    task_id: UUID,
    integrations: list[IntegrationLinkConfiguration],
) -> None:
    """Save the integrations of a task with their action settings. The owner
    must have access to each integration, and each action key must be an
    action of its integration. A stored link that the owner lost access to
    is not in the catalog, so the editor cannot send it: it stays, and the
    run blocks it until the access comes back."""
    ids = [link.integration_id for link in integrations]
    if len(set(ids)) != len(ids):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "An integration can appear only once"
        )
    accessible = {
        state.integration_id
        for state in load_user_integration_states([user.id], db_session, ids)
    }
    if set(ids) - accessible:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Integration not found")
    for link in integrations:
        keys = {
            action.key
            for action in integration_actions(link.integration_id, db_session)
        }
        if link.action_settings.actions.keys() - keys:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Unknown integration action")
    stored = {
        link.integration_id: link.action_settings
        for link in list_task_integration_links(db_session, task_id)
    }
    still_accessible = {
        state.integration_id
        for state in load_user_integration_states([user.id], db_session, stored)
    }
    kept = {
        integration_id: settings
        for integration_id, settings in stored.items()
        if integration_id not in still_accessible
    }
    replace_task_integration_links__no_commit(
        db_session,
        task_id,
        kept
        | {
            link.integration_id: link.action_settings.model_dump(mode="json")
            for link in integrations
        },
    )


def craft_service_urls(app: ExternalApp) -> list[str]:
    """The origins of the URL patterns of an app that Craft can show as links."""
    service_urls: list[str] = []
    for pattern in app.upstream_url_patterns:
        if app.app_type != ExternalAppType.CUSTOM:
            pattern = pattern.removeprefix("^")
        authority = pattern.partition("://")[2].split("/", 1)[0].rsplit("@", 1)[-1]
        if app.app_type != ExternalAppType.CUSTOM:
            if "?" in authority or re.search(r"(?<!\\)\.", authority):
                continue
            pattern = pattern.replace(r"\.", ".").replace(r"\-", "-")
        host_port, separator, query = authority.partition("?")
        if separator and "=" not in query:
            continue
        if re.search(r"[\s*+|(){}^$]", host_port):
            continue
        try:
            parsed = urlsplit(pattern)
            hostname = parsed.hostname
            port = parsed.port
            if parsed.scheme not in ("http", "https") or not hostname:
                continue
            if ":" in hostname:
                hostname = f"[{ipaddress.IPv6Address(hostname).compressed}]"
            elif not re.fullmatch(
                r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*",
                hostname,
            ):
                continue
        except ValueError:
            continue
        origin = f"{parsed.scheme}://{hostname}"
        if port is not None and port != {"http": 80, "https": 443}[parsed.scheme]:
            origin += f":{port}"
        if origin not in service_urls:
            service_urls.append(origin)

    return service_urls
