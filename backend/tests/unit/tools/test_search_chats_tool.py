from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.tools.models import SEARCH_CHATS_DEFAULT_RESULTS, MemoryResult, ToolContext
from onyx.tools.tool_implementations.memory.search_chats_tool import SearchChatsTool


def _run(tool: SearchChatsTool, arguments: dict[str, JsonValue]) -> ToolResult:
    result = tool.run(
        invocation=ToolInvocation(
            call_id="search",
            arguments=arguments,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        context=ToolContext(inject_memories_in_prompt=False),
    )
    if not isinstance(result, ToolResult):
        raise RuntimeError("search_chats returns a ToolResult")
    return result


def test_each_family_gets_its_own_arguments() -> None:
    claude = SearchChatsTool(uuid4(), None, ToolFamily.CLAUDE).tool_definition()
    openai = SearchChatsTool(uuid4(), None, ToolFamily.OPENAI).tool_definition()

    claude_properties = claude.parameters["properties"]
    openai_properties = openai.parameters["properties"]
    assert isinstance(claude_properties, dict)
    assert isinstance(openai_properties, dict)
    assert not claude.strict
    assert claude.parameters["required"] == ["query"]
    assert set(claude_properties) == {"query", "max_results"}
    assert openai.strict
    assert openai.parameters["required"] == ["query"]
    assert set(openai_properties) == {"query"}


@pytest.mark.parametrize(
    "family, arguments, max_results",
    [
        (ToolFamily.OPENAI, {"query": "dry cleaning"}, SEARCH_CHATS_DEFAULT_RESULTS),
        (ToolFamily.CLAUDE, {"query": "dry cleaning"}, SEARCH_CHATS_DEFAULT_RESULTS),
        (ToolFamily.CLAUDE, {"query": "dry cleaning", "max_results": 3}, 3),
        # A blank query is an error and searches nothing.
        (ToolFamily.OPENAI, {"query": " "}, None),
    ],
)
def test_search_runs_whatever_the_memory_settings(
    monkeypatch: pytest.MonkeyPatch,
    family: ToolFamily,
    arguments: dict[str, JsonValue],
    max_results: int | None,
) -> None:
    search = MagicMock(return_value="1 best matches")
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.memory.search_chats_tool.search_chats",
        search,
    )
    user_id, chat_id = uuid4(), uuid4()

    result = _run(SearchChatsTool(user_id, chat_id, family), arguments)

    if max_results is None:
        assert result.is_error
        search.assert_not_called()
        return
    assert not result.is_error
    search.assert_called_once_with("dry cleaning", user_id, chat_id, max_results)
    assert result.details == MemoryResult(
        command="search_chats", path=None, query="dry cleaning", changed=False
    )
