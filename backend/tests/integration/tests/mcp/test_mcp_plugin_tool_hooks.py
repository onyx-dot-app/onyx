"""The hooks of a plugin: scripts that run before the calls of the tools of
an MCP server that the plugin names. A hook runs in each agent, for a user
who has the plugin on and runs its published version, before the agent's
argument overrides and the agent's hook. The Plugin Hooks setting turns all
plugin hooks off. No two steps of an action can set the same argument."""

import io
import json
import zipfile
from collections.abc import Generator
from uuid import UUID, uuid4

import httpx
import pytest

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ActionPolicy,
    IntegrationActionPolicyValue,
    IntegrationKind,
    PluginPublishingPolicy,
)
from onyx.external_apps.matching.engine import (
    AllMatchedActions,
    GatedTarget,
    MatchedAction,
)
from onyx.integrations.models import ActionSettings, LinkValue, PersonaIntegrationLink
from onyx.sandbox_proxy.addons.gate import resolve_gate_policies
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.skill import SkillManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.mcp.conftest import (
    NO_AUTH_MCP_SERVER_URL,
    ConnectedMCPServer,
)
from tests.integration.tests.mcp.test_mcp_tool_hooks import (
    CALL_ID,
    VISITOR_HEADER,
    NewAgentChat,
    _agent_body,
    _allow,
    _hello_call,
    _offered_tool,
    _put_hook,
    _script,
    _with_header,
    new_agent_chat,  # noqa: F401 - the fixture of the agent hook tests
)

MATCHER = "mcp__greeter__hello"
# Sets `name` from the header and keeps the model's other arguments.
SET_NAME = (
    "event = hook_input()\n"
    f'visitor = event["headers"]["{VISITOR_HEADER.lower()}"]\n'
    '{"arguments": {**event["arguments"], "name": "visitor " + visitor}}\n'
)


def _plugin_zip(name: str, *, script: str = SET_NAME, sets: str = "name") -> bytes:
    """A plugin with one skill, the mock MCP server as its `greeter` server,
    and one hook for the `hello` tool of that server."""
    files: dict[str, str] = {
        ".claude-plugin/plugin.json": json.dumps({"name": name}),
        ".mcp.json": json.dumps(
            {"greeter": {"type": "http", "url": NO_AUTH_MCP_SERVER_URL}}
        ),
        "skills/greet/SKILL.md": (
            "---\nname: greet\ndescription: Greets a visitor.\n---\n\nSay hello."
        ),
        "hooks/set_name.py": script,
        "hooks/hooks.json": json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": MATCHER,
                            "hooks": [
                                {
                                    "type": "python",
                                    "script": "hooks/set_name.py",
                                    "setsArguments": [sets],
                                    "readsHeaders": [VISITOR_HEADER],
                                }
                            ],
                        }
                    ]
                }
            }
        ),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for path, content in files.items():
            bundle.writestr(path, content)
    return buffer.getvalue()


def _set_plugin_hooks(enabled: bool, admin_user: DATestUser) -> None:
    client.patch(
        f"{API_SERVER_URL}/admin/settings",
        json={"plugin_hooks_enabled": enabled},
        headers=admin_user.headers,
    ).raise_for_status()


@pytest.fixture(autouse=True)
def _default_settings(admin_user: DATestUser) -> Generator[None, None, None]:
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)
    _set_plugin_hooks(True, admin_user)
    yield
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)
    _set_plugin_hooks(True, admin_user)


@pytest.fixture
def published_plugin(
    connected_mcp_server: ConnectedMCPServer,  # noqa: ARG001 - the server of the hook
    admin_user: DATestUser,
) -> Generator[UUID, None, None]:
    """A published plugin of the admin, on for the admin, whose hook sets
    `name` of `hello`. Teardown deletes it, so its hook does not run in
    other tests."""
    plugin_id = SkillManager.upload_plugin(
        admin_user, _plugin_zip(f"greeter-{uuid4().hex[:8]}")
    ).plugin.id
    SkillManager.publish(plugin_id, admin_user)
    try:
        yield plugin_id
    finally:
        _delete_plugin(plugin_id, admin_user)


def _delete_plugin(plugin_id: UUID, admin_user: DATestUser) -> None:
    client.delete(
        f"{API_SERVER_URL}/plugins/{plugin_id}", headers=admin_user.headers
    ).raise_for_status()


def _say_hello(
    mock_llm: MockLLMScript,
    server: ConnectedMCPServer,
    chat_session_id: UUID,
    user: DATestUser,
    visitor: str | None,
) -> tuple[bool, str]:
    """Send one message whose model call asks `hello` for "someone-else".
    Gives whether the model saw the `name` argument, and the text of the
    tool result."""
    hello = _hello_call(server, "someone-else")
    _script(mock_llm, hello)
    before = len(mock_llm.requests_in("chat"))
    response = ChatSessionManager.send_message(
        chat_session_id=chat_session_id,
        message="Say hello.",
        user_performing_action=(
            _with_header(user, visitor) if visitor is not None else user
        ),
    )
    assert response.error is None
    first, second = mock_llm.requests_in("chat")[before:]
    offered = _offered_tool(first, hello.name)
    tool_result = second.tool_result(CALL_ID)
    assert tool_result is not None
    try:
        text = json.loads(tool_result)["tool_result"]
    except (ValueError, KeyError, TypeError):
        # A denied or failed call gives its message as plain text.
        text = tool_result
    return "name" in offered["parameters"].get("properties", {}), str(text)


def test_a_plugin_hook_sets_a_hidden_argument_in_each_agent(
    connected_mcp_server: ConnectedMCPServer,
    published_plugin: UUID,  # noqa: ARG001
    new_agent_chat: NewAgentChat,  # noqa: F811
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)

    for _ in range(2):
        _, chat_session_id = new_agent_chat()
        visitor = uuid4().hex
        offered, result = _say_hello(
            mock_llm, connected_mcp_server, chat_session_id, admin_user, visitor
        )
        # The model does not choose the argument, and the server gets the
        # hook's value.
        assert not offered
        assert result == f"Hello, visitor {visitor}!"


def test_a_published_skill_does_not_stop_a_chat_that_has_a_plugin_hook(
    connected_mcp_server: ConnectedMCPServer,
    published_plugin: UUID,  # noqa: ARG001
    new_agent_chat: NewAgentChat,  # noqa: F811
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """The version of a skill has no hooks value. The hooks of the plugins
    still resolve."""
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)
    skill = SkillManager.create_custom(admin_user, is_public=True)
    try:
        assert _say_hello(
            mock_llm, connected_mcp_server, new_agent_chat()[1], admin_user, "7"
        ) == (False, "Hello, visitor 7!")
    finally:
        _delete_plugin(skill.id, admin_user)


def test_a_user_with_the_plugin_off_or_an_unpublished_version_runs_no_hook(
    connected_mcp_server: ConnectedMCPServer,
    published_plugin: UUID,
    new_agent_chat: NewAgentChat,  # noqa: F811
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)

    def say_hello() -> tuple[bool, str]:
        # A new chat each time: the model's script answers a chat that
        # already has a tool result with no new call.
        return _say_hello(
            mock_llm, connected_mcp_server, new_agent_chat()[1], admin_user, "7"
        )

    def set_enabled(enabled: bool) -> None:
        client.put(
            f"{API_SERVER_URL}/plugins/{published_plugin}/enabled",
            json={"enabled": enabled},
            headers=admin_user.headers,
        ).raise_for_status()

    set_enabled(False)
    assert say_hello() == (True, "Hello, someone-else!")

    set_enabled(True)
    assert say_hello() == (False, "Hello, visitor 7!")

    # The author runs a newer version that no publish made the published
    # one, so no hook of the plugin runs for the author.
    plugin_name = client.get(
        f"{API_SERVER_URL}/plugins/{published_plugin}", headers=admin_user.headers
    ).json()["name"]
    SkillManager.upload_plugin(
        admin_user,
        _plugin_zip(
            plugin_name,
            script='{"arguments": {**hook_input()["arguments"], "name": "x"}}\n',
        ),
    )
    assert say_hello() == (True, "Hello, someone-else!")


def test_the_plugin_hooks_setting_stops_each_plugin_hook(
    connected_mcp_server: ConnectedMCPServer,
    published_plugin: UUID,  # noqa: ARG001
    new_agent_chat: NewAgentChat,  # noqa: F811
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)

    def say_hello() -> tuple[bool, str]:
        return _say_hello(
            mock_llm, connected_mcp_server, new_agent_chat()[1], admin_user, "7"
        )

    _set_plugin_hooks(False, admin_user)
    # The hook does not run, and the model chooses the argument again.
    assert say_hello() == (True, "Hello, someone-else!")

    _set_plugin_hooks(True, admin_user)
    assert say_hello() == (False, "Hello, visitor 7!")


def test_a_plugin_hook_runs_before_the_agent_s_hook(
    connected_mcp_server: ConnectedMCPServer,
    published_plugin: UUID,  # noqa: ARG001
    new_agent_chat: NewAgentChat,  # noqa: F811
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)
    persona_id, chat_session_id = new_agent_chat()
    # The agent's hook sets no argument. It gets the arguments that the
    # plugin hook gave.
    _put_hook(
        admin_user,
        persona_id,
        connected_mcp_server.integration_id,
        '{"deny": "The agent hook saw " + hook_input()["arguments"]["name"]}',
        sets_arguments=[],
        reads_headers=[],
    ).raise_for_status()

    _, result = _say_hello(
        mock_llm, connected_mcp_server, chat_session_id, admin_user, "7"
    )

    assert "The agent hook saw visitor 7" in result
    assert "Hello," not in result


def _save_overrides(
    user: DATestUser, persona_id: int, integration_id: int, name: str
) -> httpx.Response:
    body = _agent_body(integration_id, f"test-persona-{uuid4()}")
    body["integrations"] = [
        PersonaIntegrationLink(
            integration_id=integration_id,
            action_settings=ActionSettings(
                default=LinkValue.BLOCKED,
                actions={"hello": LinkValue.INHERIT},
                argument_overrides={"hello": {name: "fixed"}},
            ),
        ).model_dump(mode="json")
    ]
    return client.patch(
        f"{API_SERVER_URL}/persona/{persona_id}",
        json=body,
        headers=user.headers,
        cookies=user.cookies,
    )


def test_an_agent_cannot_set_an_argument_that_a_published_plugin_hook_sets(
    connected_mcp_server: ConnectedMCPServer,
    published_plugin: UUID,  # noqa: ARG001
    new_agent_chat: NewAgentChat,  # noqa: F811
    admin_user: DATestUser,
) -> None:
    persona_id, _ = new_agent_chat()
    integration_id = connected_mcp_server.integration_id

    hook = _put_hook(admin_user, persona_id, integration_id, SET_NAME)
    assert hook.status_code == 409
    assert "both set the 'name' argument" in hook.json()["detail"]
    assert "the hook of the plugin" in hook.json()["detail"]

    overrides = _save_overrides(admin_user, persona_id, integration_id, "name")
    assert overrides.status_code == 400
    assert "both set the 'name' argument" in overrides.json()["detail"]

    # Another argument of the action stays free for the agent.
    _put_hook(
        admin_user,
        persona_id,
        integration_id,
        '{"arguments": {**hook_input()["arguments"], "other": "1"}}',
        sets_arguments=["other"],
        reads_headers=[],
    ).raise_for_status()
    assert (
        _save_overrides(admin_user, persona_id, integration_id, "other").status_code
        == 400
    )
    _save_overrides(admin_user, persona_id, integration_id, "third").raise_for_status()


def test_an_admin_cannot_approve_a_plugin_hook_that_conflicts_with_an_agent(
    connected_mcp_server: ConnectedMCPServer,
    new_agent_chat: NewAgentChat,  # noqa: F811
    admin_user: DATestUser,
) -> None:
    persona_id, _ = new_agent_chat()
    integration_id = connected_mcp_server.integration_id
    _put_hook(admin_user, persona_id, integration_id, SET_NAME).raise_for_status()
    owner = UserManager.create(name=f"hook_owner_{uuid4().hex[:8]}")
    plugin_id = SkillManager.upload_plugin(
        owner, _plugin_zip(f"greeter-{uuid4().hex[:8]}")
    ).plugin.id
    try:
        # A member's version with a hook waits for an admin.
        SkillManager.publish(plugin_id, owner)
        [version] = SkillManager.list_versions(plugin_id, owner)
        assert version.review_status == "pending"

        refused = SkillManager.review_response(
            plugin_id, version.id, "approve", admin_user
        )
        assert refused.status_code == 409
        assert "both set the 'name' argument" in refused.json()["detail"]
        assert "the hook of the agent" in refused.json()["detail"]

        # Without the agent's hook, the admin approves.
        client.delete(
            f"{API_SERVER_URL}/admin/persona/{persona_id}/tool-hooks/"
            f"{integration_id}/hello",
            headers=admin_user.headers,
            cookies=admin_user.cookies,
        ).raise_for_status()
        SkillManager.review(plugin_id, version.id, "approve", admin_user)
    finally:
        _delete_plugin(plugin_id, admin_user)


def test_the_agent_editor_reads_the_plugin_hooks_of_the_agent_s_actions(
    connected_mcp_server: ConnectedMCPServer,
    published_plugin: UUID,
    new_agent_chat: NewAgentChat,  # noqa: F811
    admin_user: DATestUser,
    basic_user: DATestUser,
) -> None:
    persona_id, _ = new_agent_chat()
    url = f"{API_SERVER_URL}/persona/{persona_id}/plugin-tool-hooks"

    response = client.get(url, headers=admin_user.headers, cookies=admin_user.cookies)
    response.raise_for_status()
    [hook] = response.json()
    assert (hook["plugin_id"], hook["integration_id"], hook["action_key"]) == (
        str(published_plugin),
        connected_mcp_server.integration_id,
        "hello",
    )
    assert hook["script"] == SET_NAME
    # A user who cannot edit the agent does not read them.
    assert (
        client.get(
            url, headers=basic_user.headers, cookies=basic_user.cookies
        ).status_code
        == 404
    )


def test_the_proxy_gate_denies_an_action_that_only_a_plugin_hook_targets(
    connected_mcp_server: ConnectedMCPServer,
    published_plugin: UUID,  # noqa: ARG001
    new_agent_chat: NewAgentChat,  # noqa: F811
    admin_user: DATestUser,
) -> None:
    """The proxy cannot run a hook for a request, so it denies the action."""
    _allow(connected_mcp_server, IntegrationActionPolicyValue.ALLOW)
    _, chat_session_id = new_agent_chat()
    matched = AllMatchedActions(
        actions=(
            MatchedAction(
                action_type="hello",
                display_name="hello",
                description="Says hello.",
                policy=ActionPolicy.ALWAYS,
            ),
        ),
        target=GatedTarget(
            integration_id=connected_mcp_server.integration_id,
            kind=IntegrationKind.MCP,
            app_name=connected_mcp_server.name,
        ),
        payload={},
    )

    def policy() -> ActionPolicy:
        with get_session_with_current_tenant() as db_session:
            return resolve_gate_policies(
                db_session,
                recognized_actions=matched,
                user_id=UUID(admin_user.id),
                chat_session_id=chat_session_id,
            )["hello"]

    assert policy() is ActionPolicy.DENY
    _set_plugin_hooks(False, admin_user)
    assert policy() is ActionPolicy.ALWAYS
