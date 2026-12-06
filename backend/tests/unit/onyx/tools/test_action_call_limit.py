"""The playground's limit on outbound action calls a minute."""

from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest
from redis.exceptions import RedisError

from onyx.agents.tools import ToolInvocation
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.tools import action_call_limit
from onyx.tools.interface import Tool
from onyx.tools.models import CodeModeExposure, ToolCallException, ToolContext
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.api_app.graphql_tool import GraphQLTool
from onyx.tools.tool_implementations.api_app.preset_tool import PresetActionTool
from onyx.tools.tool_implementations.api_app.rest_tool import RestTool
from onyx.tools.tool_implementations.images.image_generation_tool import (
    ImageGenerationTool,
)
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.tools.tool_implementations.open_url.open_url_tool import OpenURLTool
from onyx.tools.tool_implementations.search.search_tool import SearchTool
from onyx.tools.tool_implementations.web_search.web_search_tool import WebSearchTool


class _FakeCache:
    """Counts like the cache backend: one counter per key."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def incr(self, key: str, ex: int | None = None) -> int:  # noqa: ARG002
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]


@pytest.fixture
def cache() -> Iterator[_FakeCache]:
    fake = _FakeCache()
    with (
        patch.object(action_call_limit, "ACTION_CALLS_PER_MINUTE", 3),
        patch.object(action_call_limit, "get_cache_backend", return_value=fake),
    ):
        yield fake


def test_the_call_past_the_limit_is_refused(cache: _FakeCache) -> None:  # noqa: ARG001
    with patch.object(action_call_limit.time, "time", return_value=600.0):
        for _ in range(3):
            action_call_limit.count_action_call()
        with pytest.raises(ToolCallException) as raised:
            action_call_limit.count_action_call()
    assert "3 action calls a minute" in raised.value.llm_facing_message
    assert "own Onyx does not have" in raised.value.llm_facing_message


def test_each_minute_counts_on_its_own(cache: _FakeCache) -> None:
    with patch.object(action_call_limit.time, "time", return_value=600.0):
        for _ in range(3):
            action_call_limit.count_action_call()
    with patch.object(action_call_limit.time, "time", return_value=660.0):
        action_call_limit.count_action_call()
    assert sorted(cache.counts.values()) == [1, 3]


def test_a_cache_outage_lets_the_call_through() -> None:
    broken = MagicMock()
    broken.incr.side_effect = RedisError("cache down")
    with (
        patch.object(action_call_limit, "ACTION_CALLS_PER_MINUTE", 3),
        patch.object(
            action_call_limit, "get_cache_backend", return_value=broken
        ) as backend,
    ):
        action_call_limit.count_action_call()
    backend.assert_called_once_with(operation_timeout_s=1.0)


def test_any_other_error_surfaces() -> None:
    """Only a cache outage turns the limit off; a bug does not hide."""
    broken = MagicMock()
    broken.incr.side_effect = RuntimeError("bug")
    with (
        patch.object(action_call_limit, "ACTION_CALLS_PER_MINUTE", 3),
        patch.object(action_call_limit, "get_cache_backend", return_value=broken),
        pytest.raises(RuntimeError),
    ):
        action_call_limit.count_action_call()


def test_nothing_is_counted_off_the_playground() -> None:
    with (
        patch.object(action_call_limit, "ACTION_CALLS_PER_MINUTE", None),
        patch.object(action_call_limit, "get_cache_backend") as backend,
    ):
        action_call_limit.count_action_call()
    backend.assert_not_called()


@pytest.mark.parametrize(
    "tool_class", [MCPTool, RestTool, GraphQLTool, PresetActionTool]
)
def test_tools_that_call_out_are_counted(tool_class: type[Tool]) -> None:
    assert tool_class.counts_as_action_call


@pytest.mark.parametrize(
    "tool_class",
    [SearchTool, WebSearchTool, OpenURLTool, ImageGenerationTool],
)
def test_built_in_tools_are_not_counted(tool_class: type[Tool]) -> None:
    assert not tool_class.counts_as_action_call


class _ActionTool(Tool):
    rank = ToolRank.INTEGRATION
    counts_as_action_call = True

    def __init__(self) -> None:
        self.ran = False

    @property
    def id(self) -> int:
        return 1

    @property
    def name(self) -> str:
        return "action"

    @property
    def description(self) -> str:
        return "An action"

    @property
    def display_name(self) -> str:
        return "Action"

    @property
    def code_mode_exposure(self) -> CodeModeExposure:
        return CodeModeExposure.IMMEDIATE

    def tool_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="action",
            description="An action",
            parameters={"type": "object", "properties": {}},
        )

    def emit_start(self, invocation: ToolInvocation) -> None:
        pass

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        self.ran = True
        return ToolResult(content="done")


def _run(tool: Tool) -> ToolResult:
    result = tool.run(
        invocation=ToolInvocation(
            call_id="call",
            arguments={},
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        context=ToolContext(),
    )
    assert isinstance(result, ToolResult)
    return result


def test_a_refused_call_is_not_run_and_tells_the_ai() -> None:
    tool = _ActionTool()
    refusal = ToolCallException(message="limit", llm_facing_message="Tell the user.")
    with patch("onyx.tools.interface.count_action_call", side_effect=refusal):
        result = _run(tool)
    assert not tool.ran
    assert result.is_error and result.text == "Tell the user."


def test_an_allowed_call_runs() -> None:
    tool = _ActionTool()
    with patch("onyx.tools.interface.count_action_call") as count:
        result = _run(tool)
    count.assert_called_once()
    assert tool.ran and result.text == "done"
