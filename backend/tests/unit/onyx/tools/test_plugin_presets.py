from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.chat.execution import _attach_plugin_hooks
from onyx.db.enums import IntegrationKind
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.skills import hook_runtime
from onyx.skills.hook_runtime import plugin_servers, preset_action_keys, tool_presets
from onyx.skills.models import (
    ActivePluginHook,
    PluginHook,
    PluginNeed,
    PluginServers,
    ToolPresets,
)
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CodeModeExposure,
    IntegrationActionRef,
    ResolvedArgumentOverrides,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.plugin_hooks import (
    ToolPreToolUse,
    TurnPluginHooks,
    claude_tool_names,
    preset_argument_overrides,
)


def _preset(
    matcher: str,
    arguments: dict[str, str],
    plugin: str = "widget",
    version_id: UUID | None = None,
) -> ActivePluginHook:
    return ActivePluginHook(
        plugin_id=uuid4(),
        plugin_name=plugin,
        version_id=version_id or uuid4(),
        bundle_file_id="bundle",
        hook=PluginHook(
            event="PreToolUse", matcher=matcher, type="preset", arguments=arguments
        ),
    )


def test_a_preset_renders_its_values_from_the_turns_headers() -> None:
    overrides = preset_argument_overrides(
        ToolPresets(
            applied=[
                _preset(
                    "mcp__crm__get_visitor", {"visitorId": "{{header.X-Visitor-Id}}"}
                )
            ]
        ),
        {"x-visitor-id": "v-42"},
        None,
    )
    assert overrides == ResolvedArgumentOverrides(values={"visitorId": "v-42"})


def test_a_missing_header_and_a_clash_are_kept_for_the_call_to_fail() -> None:
    overrides = preset_argument_overrides(
        ToolPresets(
            applied=[
                _preset(
                    "mcp__crm__get_visitor", {"visitorId": "{{header.X-Visitor-Id}}"}
                ),
                _preset("mcp__crm__get_visitor", {"region": "eu"}, plugin="regions"),
            ]
        ),
        {},
        ResolvedArgumentOverrides(values={"region": "us"}),
    )
    assert overrides is not None
    assert overrides.missing_headers == {"visitorId": "x-visitor-id"}
    assert overrides.conflicts == {"region": ["the agent", "the regions plugin"]}


def test_no_preset_keeps_the_agents_overrides() -> None:
    agent = ResolvedArgumentOverrides(values={"region": "us"})
    assert preset_argument_overrides(ToolPresets(), {}, agent) is agent


class _Tool(Tool):
    rank = ToolRank.INTEGRATION

    @property
    def id(self) -> int:
        return 1

    @property
    def name(self) -> str:
        return "get_visitor"

    @property
    def description(self) -> str:
        return "Get a visitor"

    @property
    def display_name(self) -> str:
        return "Get visitor"

    @property
    def code_mode_exposure(self) -> CodeModeExposure:
        return CodeModeExposure.IMMEDIATE

    def tool_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="get_visitor",
            description="Get a visitor",
            parameters={
                "type": "object",
                "properties": {"visitorId": {"type": "string"}, "days": {}},
            },
        )

    def emit_start(self, invocation: ToolInvocation) -> None:
        pass

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        return ToolResult(content="done")


def test_a_hook_cannot_change_a_preset_argument() -> None:
    tool = _Tool()
    tool.argument_overrides = ResolvedArgumentOverrides(values={"visitorId": "v-42"})
    seen: list[dict[str, JsonValue]] = []

    class _ChangingHook(ToolPreToolUse):
        def __call__(
            self,
            arguments: dict[str, JsonValue],
            *,
            run_id: str | None,  # noqa: ARG002
            call_id: str,  # noqa: ARG002
        ) -> dict[str, JsonValue]:
            seen.append(dict(arguments))
            return {**arguments, "visitorId": "someone-else", "days": 7}

    tool.pre_tool_use = _ChangingHook(TurnPluginHooks([], None), [], can_ask_user=False)
    prepared = tool.prepare_arguments(
        "call", {"visitorId": "model", "days": 1}, CancellationSignal(), run_id="run"
    )
    # The hook sees the preset value, and the preset value wins after it.
    assert seen == [{"visitorId": "v-42", "days": 1}]
    assert prepared == {"visitorId": "v-42", "days": 7}


def test_a_clash_fails_the_call() -> None:
    tool = _Tool()
    tool.argument_overrides = ResolvedArgumentOverrides(
        conflicts={"visitorId": ["the agent", "the widget plugin"]}
    )
    with pytest.raises(ToolCallException) as error:
        tool.prepare_arguments("call", {}, CancellationSignal(), run_id="run")
    assert "the agent, the widget plugin" in error.value.llm_facing_message


def test_the_proxy_denies_the_actions_that_a_preset_sets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    command_plugin = ActivePluginHook(
        plugin_id=uuid4(),
        plugin_name="crm-guard",
        version_id=uuid4(),
        bundle_file_id="bundle",
        hook=PluginHook(
            event="PreToolUse", matcher="Bash", type="command", command="true"
        ),
    )
    hooks = [
        _preset("mcp__crm__get_visitor", {"visitorId": "1"}),
        _preset("mcp__integration_9__list_pages", {"x": "1"}),
        command_plugin,
    ]
    monkeypatch.setattr(
        hook_runtime,
        "active_plugin_hooks",
        lambda user_id, db_session, **_: hooks,  # noqa: ARG005
    )

    def servers(
        user: Any,  # noqa: ARG001
        db_session: Any,  # noqa: ARG001
        named_by: list[ActivePluginHook],
    ) -> PluginServers:
        # Only the command plugin names the CRM server, as chat sees it.
        return PluginServers.from_versions(
            {command_plugin.version_id: {"crm": frozenset({(7, None)})}}
            if command_plugin in named_by
            else {}
        )

    monkeypatch.setattr(hook_runtime, "plugin_servers", servers)
    assert _keys(7, ["get_visitor", "list_pages"]) == {"get_visitor"}
    assert _keys(9, ["list_pages"]) == {"list_pages"}


def test_the_proxy_fails_closed_when_the_hooks_setting_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No preset is not a safe answer: the proxy would allow arguments that a
    preset sets. The gate turns the error into a denied request."""

    def unreadable(raise_on_error: bool = False) -> Any:
        raise RuntimeError(f"kv down ({raise_on_error})")

    monkeypatch.setattr(hook_runtime, "load_settings", unreadable)
    with pytest.raises(RuntimeError):
        _keys(7, ["get_visitor"])


_CRM_URL = "https://crm.example.com/mcp"
_OTHER_CRM_URL = "https://crm.other.example.com/mcp"


def _command_plugin(version_id: UUID, plugin: str = "crm-tools") -> ActivePluginHook:
    return ActivePluginHook(
        plugin_id=uuid4(),
        plugin_name=plugin,
        version_id=version_id,
        bundle_file_id="bundle",
        hook=PluginHook(
            event="PreToolUse", matcher="Bash", type="command", command="true"
        ),
    )


def _use_plugins(
    monkeypatch: pytest.MonkeyPatch,
    hooks: list[ActivePluginHook],
    needs: dict[UUID, list[PluginNeed]],
) -> PluginServers:
    """The user runs ``hooks``. Integration 7 serves ``_CRM_URL`` and
    integration 9 serves ``_OTHER_CRM_URL``."""
    integrations = [
        MagicMock(
            id=integration_id,
            kind=IntegrationKind.MCP,
            server_url=url,
            mcp_servers={integration_id * 10: url},
            extra_server_urls=[],
        )
        for integration_id, url in ((7, _CRM_URL), (9, _OTHER_CRM_URL))
    ]
    monkeypatch.setattr(
        hook_runtime,
        "active_plugin_hooks",
        lambda user_id, db_session, **_: hooks,  # noqa: ARG005
    )
    monkeypatch.setattr(
        hook_runtime,
        "get_versions_needs",
        lambda versions, db_session: {  # noqa: ARG005
            version: needs[version] for version in versions if version in needs
        },
    )
    monkeypatch.setattr(
        hook_runtime,
        "integrations_for_needs",
        lambda user, db_session: integrations,  # noqa: ARG005
    )
    return plugin_servers(MagicMock(), MagicMock(), hooks)


def _crm_need(url: str = _CRM_URL, name: str = "crm") -> PluginNeed:
    return PluginNeed(name=name, url=url, transport="http")


def _chat_overrides(
    hooks: list[ActivePluginHook], servers: PluginServers, integration_id: int
) -> ResolvedArgumentOverrides | None:
    tool = _Tool()
    tool.integration_action = IntegrationActionRef(
        integration_id=integration_id,
        action_id=1,
        key="get_visitor",
        mcp_server_id=integration_id * 10,
    )
    _attach_plugin_hooks(TurnPluginHooks(hooks, None), servers, {}, [tool])
    return tool.argument_overrides


def test_a_plugin_that_names_a_server_keeps_a_preset_on_its_integration_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plugin that names integration 7's server does not take away the
    target of a preset that names the integration by its ID."""
    preset = _preset("mcp__integration_7__get_visitor", {"visitorId": "org"})
    command_version = uuid4()
    hooks = [preset, _command_plugin(command_version)]
    servers = _use_plugins(monkeypatch, hooks, {command_version: [_crm_need()]})

    assert _keys(7, ["get_visitor"]) == {"get_visitor"}
    assert _chat_overrides(hooks, servers, 7) == ResolvedArgumentOverrides(
        values={"visitorId": "org"}
    )


def test_a_preset_sets_arguments_only_on_its_own_plugins_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two plugins give the name crm to different servers: each preset
    applies to its own plugin's server only."""
    own_version, other_version = uuid4(), uuid4()
    own = _preset("mcp__crm__get_visitor", {"visitorId": "own"}, "own", own_version)
    other = _command_plugin(other_version, "other")
    needs = {own_version: [_crm_need()], other_version: [_crm_need(_OTHER_CRM_URL)]}

    servers = _use_plugins(monkeypatch, [own, other], needs)
    assert _keys(7, ["get_visitor"]) == {"get_visitor"}
    assert _keys(9, ["get_visitor"]) == set()
    assert _chat_overrides([own, other], servers, 7) == ResolvedArgumentOverrides(
        values={"visitorId": "own"}
    )
    assert _chat_overrides([own, other], servers, 9) is None

    # With a preset in each plugin, each server gets its own plugin's value.
    other_preset = _preset(
        "mcp__crm__get_visitor", {"visitorId": "other"}, "other", other_version
    )
    servers = _use_plugins(monkeypatch, [own, other_preset], needs)
    assert _chat_overrides([own, other_preset], servers, 9) == (
        ResolvedArgumentOverrides(values={"visitorId": "other"})
    )


def test_a_preset_whose_server_name_names_two_servers_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A preset that names a server its own plugin does not name applies
    when the hook plugins give the name to one server. When they give it to
    two, Onyx does not guess: chat fails the call and the proxy denies it."""
    first_version, second_version = uuid4(), uuid4()
    preset = _preset("mcp__crm__get_visitor", {"visitorId": "1"}, "presets")
    first = _command_plugin(first_version, "first")
    second = _command_plugin(second_version, "second")
    needs = {
        first_version: [_crm_need()],
        second_version: [_crm_need(_OTHER_CRM_URL)],
    }

    servers = _use_plugins(monkeypatch, [preset, first], needs)
    assert _keys(7, ["get_visitor"]) == {"get_visitor"}
    assert _chat_overrides([preset, first], servers, 7) == ResolvedArgumentOverrides(
        values={"visitorId": "1"}
    )

    hooks = [preset, first, second]
    servers = _use_plugins(monkeypatch, hooks, needs)
    for integration_id in (7, 9):
        assert _keys(integration_id, ["get_visitor"]) == {"get_visitor"}
        overrides = _chat_overrides(hooks, servers, integration_id)
        assert overrides == ResolvedArgumentOverrides(
            ambiguous_presets={"visitorId": ["the presets plugin"]}
        )
    tool = _Tool()
    tool.argument_overrides = overrides
    with pytest.raises(ToolCallException) as error:
        tool.prepare_arguments(
            "call", {"visitorId": "model"}, CancellationSignal(), run_id="run"
        )
    assert "names more than one server" in error.value.llm_facing_message


def test_a_plugin_cannot_take_the_name_of_another_integrations_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preset = _preset("mcp__integration_7__get_visitor", {"visitorId": "org"})
    command_version = uuid4()
    hooks = [preset, _command_plugin(command_version)]
    servers = _use_plugins(
        monkeypatch,
        hooks,
        {command_version: [_crm_need(_OTHER_CRM_URL, name="integration_7")]},
    )

    assert servers.names == {}
    assert _keys(9, ["get_visitor"]) == set()
    assert _chat_overrides(hooks, servers, 9) is None


def _keys(integration_id: int, actions: list[str]) -> set[str]:
    """The tools of ``actions`` on the server of the integration (its ID
    times ten) that a preset targets."""
    with patch.object(
        hook_runtime,
        "action_mcp_server_ids",
        lambda *_args: {1: integration_id * 10},
    ):
        return preset_action_keys(
            MagicMock(id=uuid4()),
            integration_id,
            dict.fromkeys(actions, 1),
            MagicMock(),
        )


def test_a_server_name_that_starts_like_an_integration_id_is_not_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``mcp__integration_7__query__account`` names integration 7's action
    ``query__account``, never an action ``account`` of a server that a
    plugin calls ``integration_7__query``."""
    preset = _preset("mcp__integration_7__query__account", {"id": "org"})
    command_version = uuid4()
    hooks = [preset, _command_plugin(command_version)]
    _use_plugins(
        monkeypatch,
        hooks,
        {command_version: [_crm_need(_OTHER_CRM_URL, name="integration_7__query")]},
    )

    assert _keys(7, ["query__account"]) == {"query__account"}
    assert _keys(9, ["account"]) == set()


def test_a_matcher_that_splits_in_two_places_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Integration 7 is ``crm`` and integration 9 is ``crm__a``, so
    ``mcp__crm__a__b`` can name 7's ``a__b`` or 9's ``b``. A preset of the
    plugin that names ``crm`` means its own server. A preset of a third
    plugin does not say which, so neither action runs with its arguments."""
    own_version, other_version = uuid4(), uuid4()
    own = _preset("mcp__crm__a__b", {"id": "own"}, "own", own_version)
    other = _command_plugin(other_version, "other")
    needs = {
        own_version: [_crm_need()],
        other_version: [_crm_need(_OTHER_CRM_URL, name="crm__a")],
    }
    _use_plugins(monkeypatch, [own, other], needs)
    assert _keys(7, ["a__b"]) == {"a__b"}
    assert _keys(9, ["b"]) == set()

    third = _preset("mcp__crm__a__b", {"id": "third"}, "third")
    servers = _use_plugins(
        monkeypatch,
        [third, _command_plugin(own_version, "own"), other],
        needs,
    )
    assert _keys(7, ["a__b"]) == {"a__b"}
    assert _keys(9, ["b"]) == {"b"}
    presets = tool_presets([third], [], (9, 90, "b"), servers)
    assert presets == ToolPresets(ambiguous=[third])


def test_a_server_name_targets_only_its_server_of_an_integration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An integration with two servers that each have a search tool: a
    preset that names one server's search does not reach the other's, and
    each server's tool gets only its own server's names."""
    preset = _preset("mcp__crm__search", {"id": "crm"})
    command_version = uuid4()
    hooks = [preset, _command_plugin(command_version)]
    integrations = [
        MagicMock(
            id=7,
            kind=IntegrationKind.MCP,
            server_url=None,
            mcp_servers={70: _CRM_URL, 71: _OTHER_CRM_URL},
            extra_server_urls=[],
        )
    ]
    monkeypatch.setattr(
        hook_runtime,
        "active_plugin_hooks",
        lambda user_id, db_session, **_: hooks,  # noqa: ARG005
    )
    monkeypatch.setattr(
        hook_runtime,
        "get_versions_needs",
        lambda versions, db_session: {  # noqa: ARG005
            version: [_crm_need()] for version in versions if version == command_version
        },
    )
    monkeypatch.setattr(
        hook_runtime,
        "integrations_for_needs",
        lambda user, db_session: integrations,  # noqa: ARG005
    )

    monkeypatch.setattr(
        hook_runtime, "action_mcp_server_ids", lambda *_args: {1: 70, 2: 71}
    )
    assert preset_action_keys(MagicMock(id=uuid4()), 7, {"search": 1}, MagicMock()) == {
        "search"
    }
    assert (
        preset_action_keys(MagicMock(id=uuid4()), 7, {"search": 2}, MagicMock())
        == set()
    )
    servers = plugin_servers(MagicMock(), MagicMock(), hooks)
    assert claude_tool_names("t", (7, 70, "search"), servers) == [
        "mcp__crm__search",
        "mcp__integration_7__search",
    ]
    assert claude_tool_names("t", (7, 71, "search"), servers) == [
        "mcp__integration_7__search"
    ]
