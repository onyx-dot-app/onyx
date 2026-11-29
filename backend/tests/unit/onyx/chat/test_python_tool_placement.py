"""Where a turn's Python tool runs: in the harness sandbox when the turn has
one, else in the Code Interpreter, else nowhere."""

from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from onyx.chat.execution import construct_chat_tools
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.tools.interface import Tool
from onyx.tools.tool_implementations.python.python_tool import PythonTool


def _setup(*, sandbox_tools: bool) -> MagicMock:
    setup = MagicMock()
    setup.sandbox_tools = sandbox_tools
    setup.has_chat_skills = False
    setup.chat_session_id = uuid4()
    setup.vm_chat_files = []
    setup.copy_vm_chat_files = False
    setup.new_msg_req.internal_search_filters = None
    setup.slack_context = None
    setup.search_params.project_id_filter = None
    setup.search_params.persona_id_filter = None
    setup.custom_tool_additional_headers = {}
    setup.mcp_headers = None
    setup.user_message_id = None
    setup.available_files.user_file_ids = []
    setup.available_files.chat_file_ids = []
    setup.responses[0].llm.config.tool_family = ToolFamily.OPENAI
    return setup


def _tools(*, sandbox_tools: bool, code_interpreter: bool) -> list[Tool]:
    python_tool = PythonTool(tool_id=1, chat_session_id=uuid4())
    with (
        patch("onyx.chat.execution.construct_tools", return_value=[python_tool]),
        patch("onyx.chat.execution.SearchToolConfig"),
        patch("onyx.chat.execution.CustomToolConfig"),
        patch("onyx.chat.execution.FileReaderToolConfig"),
        patch.object(
            PythonTool, "code_interpreter_available", return_value=code_interpreter
        ),
        patch("onyx.chat.execution.get_current_tenant_id", return_value="public"),
        patch("onyx.tools.tool_implementations.sandbox.turn.get_cache_backend"),
    ):
        tools, _ = construct_chat_tools(
            _setup(sandbox_tools=sandbox_tools),
            MagicMock(),
            0,
            CancellationSignal(),
            auto_detect_search_filters=False,
        )
    return tools


@pytest.mark.parametrize("code_interpreter", [True, False])
def test_sandbox_turn_runs_python_in_the_sandbox(code_interpreter: bool) -> None:
    tools = _tools(sandbox_tools=True, code_interpreter=code_interpreter)

    python_tools = [t for t in tools if isinstance(t, PythonTool)]
    assert len(python_tools) == 1
    assert python_tools[0].runs_in_sandbox


def test_turn_without_sandbox_uses_the_code_interpreter() -> None:
    tools = _tools(sandbox_tools=False, code_interpreter=True)

    python_tools = [t for t in tools if isinstance(t, PythonTool)]
    assert len(python_tools) == 1
    assert not python_tools[0].runs_in_sandbox


def test_turn_without_sandbox_or_code_interpreter_has_no_python_tool() -> None:
    tools = _tools(sandbox_tools=False, code_interpreter=False)

    assert not any(isinstance(t, PythonTool) for t in tools)
