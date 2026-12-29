"""The sandbox tools of a deployment without the Library (LIBRARY_ENABLED
off): no Library-only tool, no text that tells the model about a save to the
Library, and a save or a Library search that a call asks for is refused."""

import json
from unittest.mock import MagicMock

import pytest
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.configs import app_configs
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.tools.models import DIRECT_CALL, ToolContext
from onyx.tools.tool_implementations.sandbox import artifact_operations
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    LIBRARY_ONLY_TOOLS,
    SANDBOX_TOOLS,
    ArtifactTool,
    LibraryManageLibraryTool,
    LibrarySearchTool,
    SandboxTool,
)
from onyx.tools.tool_implementations.sandbox.shapes import (
    SHELL_SHAPES,
    ArtifactArguments,
    ChatArtifactArguments,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn

_URL = "/app/artifacts/0b8f1c2e-5d4a-4c1b-9a7e-3f2d1c0b9a8e"
_FILE_ID = "0b8f1c2e-5d4a-4c1b-9a7e-3f2d1c0b9a8e"
# Text that tells the model about a save to the Library or a tool that only
# the Library has.
_LIBRARY_SAVE_TEXTS = (
    "save_to_library",
    "save to the Library",
    "library_edit",
    "library_write",
    "library_search",
    "goes to the user's Library",
)


@pytest.fixture(autouse=True)
def _library_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_configs, "LIBRARY_ENABLED", False)


def _turn(family: ToolFamily) -> MagicMock:
    turn = MagicMock(spec=SandboxTurn)
    turn.shell = SHELL_SHAPES[family]
    turn.vm_chat_files = []
    return turn


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
@pytest.mark.parametrize("library", [False, True])
def test_only_the_library_offers_the_library_only_tools(
    monkeypatch: pytest.MonkeyPatch, family: ToolFamily, library: bool
) -> None:
    monkeypatch.setattr(app_configs, "LIBRARY_ENABLED", library)
    tools = set(SANDBOX_TOOLS[family].turn_tools)
    assert bool(tools & LIBRARY_ONLY_TOOLS) is library
    # The tools that publish and read the chat's files stay.
    assert tools - LIBRARY_ONLY_TOOLS


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
def test_no_tool_text_tells_of_a_save_to_the_library(family: ToolFamily) -> None:
    sandbox = SANDBOX_TOOLS[family]
    turn = _turn(family)
    for tool_class in sandbox.turn_tools:
        tool: SandboxTool = tool_class(turn)
        texts = [
            tool_class.describe_in(sandbox.shell, DIRECT_CALL),
            tool.code_mode_function_name.namespace_description or "",
        ]
        for text in texts:
            for library_text in _LIBRARY_SAVE_TEXTS:
                assert library_text not in text, (tool_class.NAME, library_text)
            assert "Library" not in text, tool_class.NAME


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
def test_no_tool_offers_an_argument_that_only_the_library_has(
    family: ToolFamily,
) -> None:
    turn = _turn(family)
    for tool_class in SANDBOX_TOOLS[family].turn_tools:
        tool: SandboxTool = tool_class(turn)
        returns = tool.code_mode_result.returns or ""
        shown = json.dumps(tool.tool_definition().model_dump(mode="json")) + returns
        for text in ("save_to_library", "folder_id", "Library "):
            assert text not in shown, (tool.name, text)


def test_the_arguments_without_the_library_are_arguments_with_it() -> None:
    """Each call is parsed with the full arguments, so these must take
    everything that the definition offers."""
    offered = ChatArtifactArguments.model_json_schema()["properties"]
    full = ArtifactArguments.model_json_schema()["properties"]
    assert set(full) - set(offered) == {"folder_id"}
    assert set(full["action"]["enum"]) - set(offered["action"]["enum"]) == {
        "save_to_library"
    }


def _run(tool: SandboxTool, arguments: dict[str, JsonValue]) -> ToolResult:
    outcome = tool.run(
        ToolInvocation(
            call_id="call",
            arguments=arguments,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        ToolContext(),
    )
    assert isinstance(outcome, ToolResult)
    return outcome


def _fail(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("A refused call must not reach the database")


@pytest.mark.parametrize(
    ("family", "tool_class", "arguments"),
    [
        (
            ToolFamily.OPENAI,
            LibraryManageLibraryTool,
            {
                "operations": [
                    {
                        "operation": "save_to_library",
                        "target": {"library_file_id": _FILE_ID},
                    }
                ]
            },
        ),
        (ToolFamily.CLAUDE, ArtifactTool, {"action": "save_to_library", "url": _URL}),
        (ToolFamily.OPENAI, LibrarySearchTool, {"search_query": [{"q": "plan"}]}),
        (ToolFamily.CLAUDE, ArtifactTool, {"action": "list", "query": "plan"}),
    ],
)
def test_a_save_or_a_library_search_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    family: ToolFamily,
    tool_class: type[SandboxTool],
    arguments: dict[str, JsonValue],
) -> None:
    monkeypatch.setattr(
        artifact_operations, "_require_active_user", lambda _user_id: None
    )
    monkeypatch.setattr(artifact_operations, "get_session_with_current_tenant", _fail)
    monkeypatch.setattr(artifact_operations, "save_chat_file_to_library", _fail)
    turn = _turn(family)
    outcome = _run(tool_class(turn), arguments)
    assert outcome.is_error
    assert "not available" in outcome.content
    turn.start_call.assert_not_called()
