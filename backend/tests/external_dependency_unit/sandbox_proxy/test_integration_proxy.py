"""The sandbox proxy on the integration tables: which integration a request
belongs to, the credential it gets, the policy of a chat command and its
approval rows. Also the integration catalog of a scheduled task."""

from __future__ import annotations

import json
from collections.abc import Generator
from typing import Any
from uuid import UUID, uuid4

import pytest
from mitmproxy import http
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from onyx.cache.factory import get_cache_backend
from onyx.db.enums import (
    ActionPolicy,
    IntegrationActionPolicyValue,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationKind,
)
from onyx.db.integration import list_mcp_servers
from onyx.db.integration_policy import replace_task_integration_links__no_commit
from onyx.db.models import (
    ActionApproval,
    ChatSession,
    Integration,
    IntegrationAction,
    IntegrationActionPolicy,
    ScheduledTask,
    User,
)
from onyx.integrations import integration_catalog
from onyx.integrations.connection_models import ConnectionSecret
from onyx.integrations.craft import list_task_integration_views
from onyx.integrations.models import (
    OTHER_REQUEST_ACTION_KEY,
    ActionSettings,
    EffectivePolicy,
    LinkValue,
)
from onyx.integrations.service import admin_actions
from onyx.sandbox_proxy.addons.gate import GateAddon
from onyx.sandbox_proxy.credential_injection import (
    CredentialInjectionDispatcher,
    CredentialUnavailableError,
)
from onyx.sandbox_proxy.destination_policy import parse_destination_policy
from onyx.sandbox_proxy.matching import (
    AllMatchedActions,
)
from onyx.sandbox_proxy.models import InjectionContext, McpProtocolRequest
from onyx.sandbox_proxy.request_evaluator import IntegrationRequestEvaluator
from onyx.sandbox_proxy.resolvers.integration import IntegrationResolver
from onyx.sandbox_proxy.sandbox_identity.models import ResolvedSandbox, SessionContext
from onyx.sandbox_proxy.sandbox_identity.resolution import SandboxIdentityResolver
from onyx.sandbox_proxy.usable_integrations import UsableIntegrations
from shared_configs.contextvars import POSTGRES_DEFAULT_SCHEMA
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.agent_sharing_helpers import (
    create_test_persona,
)
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    link_persona,
    make_mcp_integration,
    make_openapi_integration,
    set_policy,
    stored_action_id,
    turn_off_integrations,
)
from tests.external_dependency_unit.integrations.conftest import add_connection

TENANT = POSTGRES_DEFAULT_SCHEMA


@pytest.fixture
def created(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[list[int], None, None]:
    integration_ids: list[int] = []
    try:
        yield integration_ids
    finally:
        delete_integrations(db_session, integration_ids)


@pytest.fixture
def user(make_test_user: MakeTestUser) -> User:
    return make_test_user("integration_proxy")


def _host() -> str:
    return f"api-{uuid4().hex[:8]}.example.com"


def _run(db_session: Session, integrations: list[Integration], user: User) -> None:
    """The user connected the integrations."""
    give_access(db_session, integrations, for_everyone=True, turned_on_for=[user.id])


def _mcp(
    db_session: Session, created: list[int], url: str, **kwargs: Any
) -> Integration:
    integration, _ = make_mcp_integration(
        db_session,
        server_url=url,
        name=kwargs.pop("name", f"mcp-{uuid4().hex[:6]}"),
        tools=kwargs.pop("tools", ("search", "update")),
        read_only=kwargs.pop("read_only", {"search": True}),
        **kwargs,
    )
    created.append(integration.id)
    return integration


def _api_app(
    db_session: Session, created: list[int], host: str, **kwargs: Any
) -> Integration:
    """A REST app whose server URL covers the whole host."""
    integration, _ = make_openapi_integration(
        db_session,
        openapi_schema={
            "openapi": "3.0.0",
            "info": {"title": "Items", "description": "Items", "version": "1"},
            "servers": [{"url": f"https://{host}"}],
            "paths": {
                "/items": {"get": {"operationId": "listItems", "summary": "List"}}
            },
        },
        **kwargs,
    )
    created.append(integration.id)
    return integration


def _tool_call(name: str) -> bytes:
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": {}},
        }
    ).encode()


def _request(url: str, body: bytes = b"", method: str = "POST") -> http.Request:
    return http.Request.make(
        method, url, content=body, headers={"content-type": "application/json"}
    )


def _sandbox(user: User) -> ResolvedSandbox:
    return ResolvedSandbox(
        sandbox_id=uuid4(),
        user_id=user.id,
        tenant_id=TENANT,
        sandbox_name="sandbox-integration-proxy",
        sandbox_ip="10.0.0.1",
    )


def _evaluate(request: http.Request, user: User) -> Any:
    return IntegrationRequestEvaluator().evaluate(request, TENANT, user.id)


def _headers(request: http.Request, user: User, matched: Any) -> dict[str, str]:
    ctx = InjectionContext(
        sandbox=_sandbox(user),
        matched_actions=matched if isinstance(matched, AllMatchedActions) else None,
        protocol_target=(
            matched.target if isinstance(matched, McpProtocolRequest) else None
        ),
    )
    resolver = IntegrationResolver()
    assert resolver.claims(request, ctx)
    return resolver.resolve(request, ctx)


class _UnusedIdentity(SandboxIdentityResolver):
    def resolve_sandbox(self, src_ip: str) -> ResolvedSandbox | None:  # noqa: ARG002
        raise AssertionError("not used")

    def resolve_chat_session(
        self,
        session_id: UUID,  # noqa: ARG002
        user_id: UUID,  # noqa: ARG002
        tenant_id: str,  # noqa: ARG002
    ) -> UUID | None:
        raise AssertionError("not used")


def _addon() -> GateAddon:
    return GateAddon(
        destination_policy=parse_destination_policy(""),
        identity=_UnusedIdentity(),
        request_evaluator=IntegrationRequestEvaluator(),
        cache_factory=lambda tenant: get_cache_backend(tenant_id=tenant),
        proxy_instance_id="proxy-test",
        credential_dispatcher=CredentialInjectionDispatcher([]),
    )


def _chat_ctx(db_session: Session, user: User, integration_id: int) -> SessionContext:
    """A command of a chat whose agent links the integration."""
    agent = create_test_persona(db_session, user)
    link_persona(db_session, agent.id, integration_id)
    chat = ChatSession(
        id=uuid4(), user_id=user.id, persona_id=agent.id, description="proxy chat"
    )
    db_session.add(chat)
    db_session.commit()
    return _sandbox(user).with_session(
        chat.id, chat_command_id=uuid4(), chat_agent_id=agent.id
    )


def test_sandbox_calls_an_api_app_and_an_mcp_server(
    db_session: Session, created: list[int], user: User
) -> None:
    api_host = _host()
    api_app = _api_app(
        db_session,
        created,
        api_host,
        auth_mode=IntegrationAuthMode.SHARED,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Api-Key": "{api_key}"},
    )
    mcp_host = _host()
    mcp = _mcp(
        db_session,
        created,
        f"https://{mcp_host}/mcp",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
    )
    _run(db_session, [api_app, mcp], user)
    add_connection(
        db_session, api_app, None, ConnectionSecret(fields={"api_key": "org-key"})
    )
    add_connection(db_session, mcp, user.id, ConnectionSecret(access_token="mcp-tok"))

    api_request = _request(f"https://{api_host}/items", method="GET")
    matched = _evaluate(api_request, user)
    assert isinstance(matched, AllMatchedActions)
    assert matched.target.integration_id == api_app.id
    assert matched.governing_action.action_type == "listItems"
    assert _headers(api_request, user, matched) == {"X-Api-Key": "org-key"}

    mcp_request = _request(f"https://{mcp_host}/mcp", _tool_call("update"))
    matched = _evaluate(mcp_request, user)
    assert isinstance(matched, AllMatchedActions)
    assert matched.target.integration_id == mcp.id
    assert [a.action_type for a in matched.actions] == ["update"]
    assert _headers(mcp_request, user, matched) == {"Authorization": "Bearer mcp-tok"}

    initialize = _request(
        f"https://{mcp_host}/mcp",
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}).encode(),
    )
    protocol = _evaluate(initialize, user)
    assert isinstance(protocol, McpProtocolRequest)
    assert protocol.target.integration_id == mcp.id
    assert _headers(initialize, user, protocol) == {"Authorization": "Bearer mcp-tok"}


def test_a_request_to_a_moved_endpoint_gets_no_credential(
    db_session: Session, created: list[int], user: User
) -> None:
    """The gate matches against cached targets. After an admin moves the
    server, a request to the old host gets no credential."""
    usable = UsableIntegrations()
    old_host = _host()
    mcp = _mcp(
        db_session,
        created,
        f"https://{old_host}/mcp",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
    )
    _run(db_session, [mcp], user)
    add_connection(db_session, mcp, user.id, ConnectionSecret(access_token="mcp-tok"))
    request = _request(f"https://{old_host}/mcp", _tool_call("update"))
    evaluator = IntegrationRequestEvaluator(usable)
    assert isinstance(evaluator.evaluate(request, TENANT, user.id), AllMatchedActions)

    server = list_mcp_servers(mcp.id, db_session)[0]
    assert server is not None
    server.server_url = f"https://{_host()}/mcp"
    db_session.commit()

    matched = evaluator.evaluate(request, TENANT, user.id)
    assert isinstance(matched, AllMatchedActions)
    ctx = InjectionContext(sandbox=_sandbox(user), matched_actions=matched)
    with pytest.raises(CredentialUnavailableError):
        IntegrationResolver(usable).resolve(request, ctx)


def test_a_missing_connection_blocks_with_the_reason(
    db_session: Session, created: list[int], user: User
) -> None:
    host = _host()
    mcp = _mcp(
        db_session,
        created,
        f"https://{host}/mcp",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"Authorization": "Bearer {api_key}"},
    )
    _run(db_session, [mcp], user)
    request = _request(f"https://{host}/mcp", _tool_call("search"))
    with pytest.raises(CredentialUnavailableError) as error:
        _headers(request, user, _evaluate(request, user))
    assert error.value.sandbox_detail == f"Connect your {mcp.name} account to use it."


def test_the_longest_path_prefix_wins_between_mcp_integrations(
    db_session: Session, created: list[int], user: User
) -> None:
    host = _host()
    short = _mcp(db_session, created, f"https://{host}/mcp")
    long = _mcp(db_session, created, f"https://{host}/mcp/team")
    _run(db_session, [short, long], user)

    matched = _evaluate(_request(f"https://{host}/mcp/team", _tool_call("x")), user)
    assert matched.target.integration_id == long.id
    matched = _evaluate(_request(f"https://{host}/mcp/other", _tool_call("x")), user)
    assert matched.target.integration_id == short.id


def test_an_api_app_wins_over_an_mcp_server_on_a_shared_host(
    db_session: Session, created: list[int], user: User
) -> None:
    host = _host()
    mcp = _mcp(db_session, created, f"https://{host}/mcp")
    app = _api_app(db_session, created, host)
    _run(db_session, [mcp, app], user)

    matched = _evaluate(_request(f"https://{host}/mcp", _tool_call("search")), user)
    assert isinstance(matched, AllMatchedActions)
    assert matched.target.integration_id == app.id


def test_an_openapi_integration_matches_under_its_server_url(
    db_session: Session, created: list[int], user: User
) -> None:
    host = _host()
    integration, _ = make_openapi_integration(
        db_session,
        openapi_schema={
            "openapi": "3.0.0",
            "info": {"title": "Orders", "description": "Orders", "version": "1"},
            "servers": [{"url": f"https://{host}/v1"}],
            "paths": {
                "/orders": {
                    "get": {"operationId": "listOrders", "summary": "List orders"}
                }
            },
        },
    )
    created.append(integration.id)
    _run(db_session, [integration], user)

    matched = _evaluate(_request(f"https://{host}/v1/orders", method="GET"), user)
    assert isinstance(matched, AllMatchedActions)
    assert matched.target.integration_id == integration.id
    assert [action.action_type for action in matched.actions] == ["listOrders"]
    assert _evaluate(_request(f"https://{host}/v2/orders", method="GET"), user) is None


def test_the_match_targets_reload_after_the_cache_time(
    db_session: Session, created: list[int], user: User
) -> None:
    """The targets are cached for each tenant. A new integration matches
    after the cache time; a deleted one stops at once, because the
    evaluator reads the integrations for each request."""
    now = [0.0]
    usable = UsableIntegrations(ttl_s=30, timer=lambda: now[0])
    evaluator = IntegrationRequestEvaluator(usable)
    resolver = IntegrationResolver(usable)
    host = _host()
    request = _request(f"https://{host}/mcp", _tool_call("search"))
    ctx = InjectionContext(
        sandbox=_sandbox(user), matched_actions=None, protocol_target=None
    )
    assert evaluator.evaluate(request, TENANT, user.id) is None

    mcp = _mcp(db_session, created, f"https://{host}/mcp")
    _run(db_session, [mcp], user)
    assert evaluator.evaluate(request, TENANT, user.id) is None
    assert not resolver.claims(request, ctx)

    now[0] += 31
    matched = evaluator.evaluate(request, TENANT, user.id)
    assert isinstance(matched, AllMatchedActions)
    assert matched.target.integration_id == mcp.id
    assert resolver.claims(request, ctx)

    delete_integrations(db_session, [mcp.id])
    assert evaluator.evaluate(request, TENANT, user.id) is None


def test_an_integration_the_user_does_not_run_is_not_matched(
    db_session: Session, created: list[int], user: User
) -> None:
    host = _host()
    mcp = _mcp(db_session, created, f"https://{host}/mcp")
    app_host = _host()
    app = _api_app(db_session, created, app_host)
    _run(db_session, [mcp, app], user)
    turn_off_integrations(db_session, user.id, [mcp, app])

    request = _request(f"https://{host}/mcp", _tool_call("search"))
    assert _evaluate(request, user) is None
    assert _evaluate(_request(f"https://{app_host}/x", method="GET"), user) is None
    # The MCP host stays claimed, so the request never forwards bare.
    resolver = IntegrationResolver()
    ctx = InjectionContext(sandbox=_sandbox(user), matched_actions=None)
    assert resolver.claims(request, ctx)
    with pytest.raises(CredentialUnavailableError):
        resolver.resolve(request, ctx)


def test_a_path_outside_every_server_url_is_blocked(
    db_session: Session, created: list[int], user: User
) -> None:
    host = _host()
    _run(db_session, [_mcp(db_session, created, f"https://{host}/mcp")], user)
    initialize = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
    request = _request(f"https://{host}/admin", initialize)

    assert _evaluate(request, user) is None
    resolver = IntegrationResolver()
    ctx = InjectionContext(sandbox=_sandbox(user), matched_actions=None)
    assert resolver.claims(request, ctx)
    with pytest.raises(CredentialUnavailableError):
        resolver.resolve(request, ctx)


def test_an_unparsable_mcp_body_is_blocked(
    db_session: Session, created: list[int], user: User
) -> None:
    host = _host()
    _run(db_session, [_mcp(db_session, created, f"https://{host}/mcp")], user)
    matched = _evaluate(_request(f"https://{host}/mcp", b"not json"), user)
    assert isinstance(matched, AllMatchedActions)
    assert matched.governing_action.action_type == "mcp.unclassifiable"
    assert matched.governing_action.policy is ActionPolicy.DENY


def _task(
    db_session: Session, user: User, links: dict[int, ActionSettings]
) -> ScheduledTask:
    task = ScheduledTask(
        user_id=user.id,
        name="Report",
        prompt="Create a report",
        rrule="DTSTART:20260101T000000\nRRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        editor_mode="advanced",
    )
    db_session.add(task)
    db_session.flush()
    replace_task_integration_links__no_commit(db_session, task.id, links)
    db_session.commit()
    return task


def test_the_task_catalog_shows_the_inherited_policies(
    db_session: Session, created: list[int], user: User
) -> None:
    mcp = _mcp(db_session, created, f"https://{_host()}/mcp")
    _run(db_session, [mcp], user)
    task = _task(db_session, user, {mcp.id: ActionSettings()})

    shown = {
        action.key: action.integration_policy
        for integration in list_task_integration_views(db_session, user, task.id)
        if integration.id == mcp.id
        for action in integration.actions
    }
    assert shown == {
        "search": EffectivePolicy.ALLOW,
        "update": EffectivePolicy.ASK,
    }


def test_an_ask_action_in_a_chat_opens_an_approval_with_the_integration(
    db_session: Session, created: list[int], user: User
) -> None:
    host = _host()
    mcp = _mcp(db_session, created, f"https://{host}/mcp")
    _run(db_session, [mcp], user)
    ctx = _chat_ctx(db_session, user, mcp.id)
    addon = _addon()
    matched = _evaluate(_request(f"https://{host}/mcp", _tool_call("update")), user)
    resolved = addon._resolve_request_policies(ctx, matched)
    assert resolved.governing_action.policy is ActionPolicy.ASK

    approval_id = addon._persist_approval_row(ctx, resolved, resolved.payload)
    addon._parked.remove(TENANT, approval_id)
    db_session.expire_all()
    row = db_session.get(ActionApproval, approval_id)
    assert row is not None
    assert row.integration_id == mcp.id
    assert (row.chat_session_id, row.command_id) == (
        ctx.session_id,
        ctx.chat_command_id,
    )
    # An integration made after the upgrade has no old identity row.
    assert row.gated_app_id is None


def test_the_task_catalog_locks_a_task_allow_that_the_policy_ignores(
    db_session: Session, created: list[int], user: User
) -> None:
    open_mcp = _mcp(db_session, created, f"https://{_host()}/mcp")
    no_always_allow = _mcp(
        db_session,
        created,
        f"https://{_host()}/mcp",
        users_can_save_always_allow=False,
    )
    _run(db_session, [open_mcp, no_always_allow], user)

    locked = {
        (integration.id, action.key): action.locked
        for integration in list_task_integration_views(db_session, user, None)
        for action in integration.actions
    }
    assert locked[(open_mcp.id, "update")] is False
    assert locked[(no_always_allow.id, "update")] is True


def test_the_task_catalog_lists_what_chat_can_run(
    db_session: Session, created: list[int], user: User
) -> None:
    host = _host()
    openapi, _ = make_openapi_integration(
        db_session,
        openapi_schema={
            "openapi": "3.0.0",
            "info": {"title": "Orders", "description": "Orders", "version": "1"},
            "servers": [{"url": f"https://{host}/v1"}],
            "paths": {
                "/orders": {
                    "get": {"operationId": "listOrders", "summary": "List orders"}
                }
            },
        },
    )
    created.append(openapi.id)
    mcp = _mcp(db_session, created, f"https://{_host()}/mcp")
    _run(db_session, [openapi, mcp], user)

    listed = {
        integration.id
        for integration in list_task_integration_views(db_session, user, None)
    }
    assert {mcp.id, openapi.id} <= listed


def test_the_task_catalog_ignores_the_owners_always_allow(
    db_session: Session, created: list[int], user: User
) -> None:
    mcp = _mcp(db_session, created, f"https://{_host()}/mcp")
    _run(db_session, [mcp], user)
    db_session.add(
        IntegrationActionPolicy(
            integration_id=mcp.id,
            action_id=stored_action_id(db_session, mcp.id, "update"),
            user_id=user.id,
            policy=IntegrationActionPolicyValue.ALLOW,
        )
    )
    db_session.commit()

    policies = {
        (integration.id, action.key): action.integration_policy
        for integration in list_task_integration_views(db_session, user, None)
        for action in integration.actions
    }
    assert policies[(mcp.id, "update")] is EffectivePolicy.ASK


def test_an_action_that_the_integration_loses_takes_its_task_setting(
    db_session: Session, created: list[int], user: User
) -> None:
    mcp = _mcp(db_session, created, f"https://{_host()}/mcp")
    _run(db_session, [mcp], user)
    update = stored_action_id(db_session, mcp.id, "update")
    search = stored_action_id(db_session, mcp.id, "search")
    task = _task(
        db_session,
        user,
        {
            mcp.id: ActionSettings(
                actions={update: LinkValue.ALLOW, search: LinkValue.ALLOW}
            )
        },
    )
    db_session.execute(delete(IntegrationAction).where(IntegrationAction.id == search))
    db_session.commit()

    views = {
        view.id: view for view in list_task_integration_views(db_session, user, task.id)
    }

    assert views[mcp.id].enabled
    settings = views[mcp.id].action_settings
    assert settings is not None
    assert settings.actions == {update: LinkValue.ALLOW}


def test_a_chat_session_takes_the_policies_of_its_chat(
    db_session: Session, created: list[int], user: User
) -> None:
    """A command of a chat gets the policies of the agent of that chat. A
    request that is no operation stays Ask even with a saved Always allow, so
    the gate refuses it, and an admin block stays a block."""
    host = _host()
    rest, _ = make_openapi_integration(
        db_session,
        openapi_schema={
            "openapi": "3.0.0",
            "info": {"title": "Items", "description": "Items", "version": "1"},
            "servers": [{"url": f"https://{host}"}],
            "paths": {
                "/items": {"post": {"operationId": "createItem", "summary": "Create"}},
                "/items/{id}": {
                    "get": {"operationId": "readItem", "summary": "Read"},
                    "delete": {"operationId": "deleteItem", "summary": "Delete"},
                },
            },
        },
    )
    created.append(rest.id)
    _run(db_session, [rest], user)
    set_policy(db_session, rest.id, "createItem", IntegrationActionPolicyValue.BLOCKED)
    set_policy(
        db_session,
        rest.id,
        "unspecified",
        IntegrationActionPolicyValue.ALLOW,
        user_id=user.id,
    )
    agent = create_test_persona(db_session, user)
    link_persona(
        db_session,
        agent.id,
        rest.id,
        ActionSettings(
            actions={
                stored_action_id(db_session, rest.id, "readItem"): LinkValue.BLOCKED
            }
        ),
    )
    chat = ChatSession(
        id=uuid4(),
        user_id=user.id,
        persona_id=agent.id,
        description="proxy chat",
    )
    db_session.add(chat)
    db_session.commit()
    chat_ctx = _sandbox(user).with_session(
        chat.id, chat_command_id=uuid4(), chat_agent_id=agent.id
    )
    addon = _addon()

    def policy(method: str, path: str) -> ActionPolicy:
        matched = _evaluate(_request(f"https://{host}{path}", method=method), user)
        resolved = addon._resolve_request_policies(chat_ctx, matched)
        return resolved.governing_action.policy

    assert policy("GET", "/items/7") is ActionPolicy.DENY
    assert policy("POST", "/items") is ActionPolicy.DENY
    assert policy("DELETE", "/items/7") is ActionPolicy.ASK
    assert policy("GET", "/other") is ActionPolicy.ASK


def test_a_request_to_an_app_with_no_other_request_row_still_asks(
    db_session: Session, created: list[int], user: User
) -> None:
    """A request that is no operation always asks, also when the app has no
    stored row for it yet and the admin default is Allow."""
    host = _host()
    rest, _ = make_openapi_integration(
        db_session,
        openapi_schema={
            "openapi": "3.0.0",
            "info": {"title": "Items", "description": "Items", "version": "1"},
            "servers": [{"url": f"https://{host}"}],
            "paths": {
                "/items/{id}": {"get": {"operationId": "readItem", "summary": "Read"}}
            },
        },
    )
    created.append(rest.id)
    _run(db_session, [rest], user)
    db_session.execute(
        delete(IntegrationAction).where(
            IntegrationAction.integration_id == rest.id,
            IntegrationAction.key == OTHER_REQUEST_ACTION_KEY,
        )
    )
    db_session.commit()
    set_policy(db_session, rest.id, None, IntegrationActionPolicyValue.ALLOW)
    chat_ctx = _chat_ctx(db_session, user, rest.id)

    matched = _evaluate(_request(f"https://{host}/other", method="GET"), user)
    assert isinstance(matched, AllMatchedActions)
    [action] = matched.actions
    assert (action.action_type, action.action_id) == (OTHER_REQUEST_ACTION_KEY, None)
    resolved = _addon()._resolve_request_policies(chat_ctx, matched)

    assert resolved.governing_action.policy is ActionPolicy.ASK
    assert (
        _addon()
        ._resolve_request_policies(
            chat_ctx, _evaluate(_request(f"https://{host}/items/7", method="GET"), user)
        )
        .governing_action.policy
        is ActionPolicy.ALWAYS
    )


def test_a_chat_cannot_call_an_action_whose_arguments_its_agent_sets(
    db_session: Session, created: list[int], user: User
) -> None:
    """The proxy cannot replace a request's arguments, so a command of a chat
    cannot call an action that the agent sets arguments for. Other actions
    keep their policies."""
    host = _host()
    rest, _ = make_openapi_integration(
        db_session,
        openapi_schema={
            "openapi": "3.0.0",
            "info": {"title": "Items", "description": "Items", "version": "1"},
            "servers": [{"url": f"https://{host}"}],
            "paths": {
                "/items/{id}": {
                    "get": {"operationId": "readItem", "summary": "Read"},
                    "delete": {"operationId": "deleteItem", "summary": "Delete"},
                },
            },
        },
    )
    created.append(rest.id)
    _run(db_session, [rest], user)
    set_policy(db_session, rest.id, "readItem", IntegrationActionPolicyValue.ALLOW)
    agent = create_test_persona(db_session, user)
    link_persona(
        db_session,
        agent.id,
        rest.id,
        ActionSettings(
            argument_overrides={
                stored_action_id(db_session, rest.id, "readItem"): {
                    "id": "{{header.X-Item-Id}}"
                }
            }
        ),
    )
    chat = ChatSession(
        id=uuid4(),
        user_id=user.id,
        persona_id=agent.id,
        description="proxy chat",
    )
    db_session.add(chat)
    db_session.commit()
    chat_ctx = _sandbox(user).with_session(
        chat.id, chat_command_id=uuid4(), chat_agent_id=agent.id
    )
    addon = _addon()

    def policy(method: str, path: str) -> ActionPolicy:
        matched = _evaluate(_request(f"https://{host}{path}", method=method), user)
        resolved = addon._resolve_request_policies(chat_ctx, matched)
        return resolved.governing_action.policy

    assert policy("GET", "/items/7") is ActionPolicy.DENY
    assert policy("DELETE", "/items/7") is ActionPolicy.ASK


def test_a_chat_matches_the_linked_integrations_of_its_agent(
    db_session: Session, created: list[int], user: User
) -> None:
    """A custom agent uses its linked integrations whether the user turned
    them on or not, so a command of its chat matches a linked app that is
    off."""
    host = _host()
    app = _api_app(db_session, created, host)
    _run(db_session, [app], user)
    turn_off_integrations(db_session, user.id, [app])
    agent = create_test_persona(db_session, user)
    link_persona(db_session, agent.id, app.id)
    chat = ChatSession(
        id=uuid4(), user_id=user.id, persona_id=agent.id, description="linked"
    )
    db_session.add(chat)
    db_session.commit()
    request = _request(f"https://{host}/items")

    matched = IntegrationRequestEvaluator().evaluate(
        request, TENANT, user.id, lambda: (chat.id, agent.id)
    )

    assert isinstance(matched, AllMatchedActions)
    assert matched.target.integration_id == app.id
    assert matched.target.kind is IntegrationKind.API
    assert _evaluate(request, user) is None
    assert (
        IntegrationRequestEvaluator().evaluate(
            request, TENANT, user.id, lambda: (uuid4(), agent.id)
        )
        is None
    )


def test_an_unverified_tag_matches_only_the_integrations_of_the_user(
    db_session: Session, created: list[int], user: User
) -> None:
    """The gate refuses a match of an unverified tag, also for an app that
    the user turned off. A match of an integration that the user cannot use
    would show that it exists, so such a request gets the result of an
    untagged request."""
    off_host = _host()
    off_app = _api_app(db_session, created, off_host)
    _run(db_session, [off_app], user)
    turn_off_integrations(db_session, user.id, [off_app])
    other_host = _host()
    _api_app(db_session, created, other_host)
    evaluator = IntegrationRequestEvaluator()

    matched = evaluator.evaluate(
        _request(f"https://{off_host}/items"), TENANT, user.id, lambda: None
    )
    assert isinstance(matched, AllMatchedActions)
    assert matched.target.integration_id == off_app.id
    assert (
        evaluator.evaluate(
            _request(f"https://{other_host}/items"), TENANT, user.id, lambda: None
        )
        is None
    )


def test_a_command_gets_only_the_sandbox_owners_credential(
    db_session: Session,
    created: list[int],
    user: User,
    make_test_user: MakeTestUser,
) -> None:
    """The proxy injects the personal key of the sandbox's owner, never the
    key of another user. A sandbox cannot borrow the agent of another
    user's chat by sending that chat's tag."""
    host = _host()
    app = _api_app(
        db_session,
        created,
        host,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Api-Key": "{api_key}"},
    )
    other = make_test_user("integration_proxy_other")
    no_key = make_test_user("integration_proxy_no_key")
    give_access(
        db_session,
        [app],
        for_everyone=True,
        turned_on_for=[user.id, other.id, no_key.id],
    )
    for owner, key in ((user, "my-key"), (other, "other-key")):
        add_connection(
            db_session, app, owner.id, ConnectionSecret(fields={"api_key": key})
        )
    request = _request(f"https://{host}/items", method="GET")

    for owner, key in ((user, "my-key"), (other, "other-key")):
        assert _headers(request, owner, _evaluate(request, owner)) == {"X-Api-Key": key}
    with pytest.raises(CredentialUnavailableError):
        _headers(request, no_key, _evaluate(request, no_key))

    turn_off_integrations(db_session, user.id, [app])
    agent = create_test_persona(db_session, other)
    link_persona(db_session, agent.id, app.id)
    others_chat = ChatSession(
        id=uuid4(), user_id=other.id, persona_id=agent.id, description="other"
    )
    db_session.add(others_chat)
    db_session.commit()
    assert (
        IntegrationRequestEvaluator().evaluate(
            request, TENANT, user.id, lambda: (others_chat.id, agent.id)
        )
        is None
    )


def test_an_unavailable_mcp_action_keeps_its_settings_and_asks_by_default(
    db_session: Session, created: list[int], user: User
) -> None:
    """After the server changes and no listing confirms its tools, a
    proxied call of a stored tool keeps the tool's saved settings (an admin
    Blocked stays Blocked), and a read-only tool asks instead of taking its
    old Allow default."""
    url = f"https://{_host()}/mcp"
    mcp = _mcp(db_session, created, url)
    _run(db_session, [mcp], user)
    set_policy(db_session, mcp.id, "update", IntegrationActionPolicyValue.BLOCKED)
    set_policy(db_session, mcp.id, None, IntegrationActionPolicyValue.ALLOW)
    db_session.execute(
        update(IntegrationAction)
        .where(IntegrationAction.integration_id == mcp.id)
        .values(available=False)
    )
    db_session.commit()
    chat_ctx = _chat_ctx(db_session, user, mcp.id)

    def policy(tool: str) -> ActionPolicy:
        matched = _evaluate(_request(url, _tool_call(tool)), user)
        assert isinstance(matched, AllMatchedActions)
        [action] = matched.actions
        assert action.action_id == stored_action_id(db_session, mcp.id, tool)
        return (
            _addon()
            ._resolve_request_policies(chat_ctx, matched)
            .governing_action.policy
        )

    assert policy("update") is ActionPolicy.DENY
    db_session.execute(
        delete(IntegrationActionPolicy).where(
            IntegrationActionPolicy.integration_id == mcp.id,
            IntegrationActionPolicy.action_id.is_(None),
        )
    )
    db_session.commit()
    assert policy("search") is ActionPolicy.ASK


def test_a_google_write_tool_with_no_stored_default_asks_in_the_view_and_the_proxy(
    db_session: Session, created: list[int], user: User
) -> None:
    """A stored Google tool that its server does not mark read-only, with no
    stored default (a migrated row), is Ask in the Actions view and in the
    proxy, and a read-only one is Allow."""
    gmail = integration_catalog.CATALOG["google_workspace"].product("gmail")
    assert gmail is not None
    mcp = _mcp(db_session, created, gmail.url)
    _run(db_session, [mcp], user)
    db_session.execute(
        update(IntegrationAction)
        .where(IntegrationAction.integration_id == mcp.id)
        .values(default_policy=None)
    )
    db_session.commit()

    views = {view.key: view for view in admin_actions(mcp, db_session).actions}
    assert views["update"].default_policy is EffectivePolicy.ASK
    assert views["search"].default_policy is EffectivePolicy.ALLOW
    for tool, policy in (("update", ActionPolicy.ASK), ("search", ActionPolicy.ALWAYS)):
        matched = _evaluate(_request(gmail.url, _tool_call(tool)), user)
        assert isinstance(matched, AllMatchedActions)
        [action] = matched.actions
        assert action.policy is policy


def test_a_call_of_a_tool_with_no_stored_action_names_its_server(
    db_session: Session, created: list[int], user: User
) -> None:
    """A hook names an MCP tool by its server, so a call of a tool that no
    listing returned yet still names the server that it goes to."""
    url = f"https://{_host()}/mcp"
    mcp = _mcp(db_session, created, url)
    _run(db_session, [mcp], user)
    [server] = list_mcp_servers(mcp.id, db_session)

    matched = _evaluate(_request(url, _tool_call("brand_new")), user)

    assert isinstance(matched, AllMatchedActions)
    [action] = matched.actions
    assert action.action_id is None
    assert matched.target.mcp_server_id == server.id
