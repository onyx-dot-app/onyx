"""Files that MCP tools return, in a sandbox chat against a fake host agent:
the turn copies each one into attachments/tools/ in the background
(`sandbox/file_copies.py`, TurnToolFiles), and a later turn's chat file copy
puts it back there. A turn without sandbox tools copies nothing, and no tool
result names a VM path, so a later turn without a sandbox replays the same
results."""

from collections.abc import Callable
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from onyx.chat import process_message
from onyx.db.models import User
from onyx.db.sandbox import get_or_create_sandbox
from onyx.llm.model_request import ToolMessage
from onyx.llm.model_response import Delta
from onyx.server.features.sandbox.firecracker.harness_sandbox import (
    FirecrackerHarnessSandbox,
)
from onyx.server.features.sandbox.harness_base import chat_file_name
from onyx.server.features.sandbox.models import HarnessSandboxRef
from onyx.tools.constants import EXEC_COMMAND_TOOL_NAME
from onyx.tools.tool_implementations.file_reader.file_reader_tool import FileReaderTool
from tests.external_dependency_unit.code_mode_helpers import send, tool_step, tool_text
from tests.external_dependency_unit.microvm import test_search_files as search_files
from tests.external_dependency_unit.microvm.conftest import TENANT_ID, Idle
from tests.external_dependency_unit.microvm.fake_agent import RunningFakeAgent
from tests.external_dependency_unit.microvm.test_search_files import (
    _key,
    _session_files,
    _wait_until,
)
from tests.external_dependency_unit.tools import (
    test_mcp_tool_output_files as tool_files,
)
from tests.external_dependency_unit.tools.test_mcp_tool_output_files import (
    CSV,
    RED,
    ImageLLM,
    ToolChat,
    _after_results,
    _colors,
    _file_id,
)

# The fixtures of the sandbox search file tests and of the MCP tool file
# tests.
sandbox = search_files.sandbox
node = search_files.node
chat_ids = search_files.chat_ids
user = search_files.user
server_url = tool_files.server_url
make_chat = tool_files.make_chat
fresh_tool_images = tool_files.fresh_tool_images

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


def _ref(db_session: Session, chat: ToolChat) -> HarnessSandboxRef:
    return HarnessSandboxRef(
        tenant_id=TENANT_ID,
        sandbox_id=get_or_create_sandbox(db_session, chat.user.id).id,
        session_id=chat.chat_session_id,
    )


def _tool_files(node: RunningFakeAgent, ref: HarnessSandboxRef) -> dict[str, bytes]:
    return {
        path: data
        for path, data in _session_files(node, ref).items()
        if path.startswith("attachments/tools/")
    }


@pytest.fixture
def tool_chat(
    user: User,
    make_chat: Callable[..., ToolChat],
    chat_ids: list[UUID],
    sandbox: FirecrackerHarnessSandbox,  # noqa: ARG001
    node: RunningFakeAgent,  # noqa: ARG001
) -> ToolChat:
    chat = make_chat(user)
    chat_ids.append(chat.chat_session_id)
    return chat


def test_a_tool_file_is_in_attachments_tools_this_turn_and_the_next(
    db_session: Session, tool_chat: ToolChat, node: RunningFakeAgent, idle: Idle
) -> None:
    chat = tool_chat
    first = ImageLLM(
        [
            tool_step(chat.tool("csv"), "c1", {}),
            tool_step(chat.tool("red"), "c2", {}),
            Delta(content="Done."),
        ],
        images=True,
    )
    send(chat.chat_session_id, chat.user, first, "Get them.", code_mode=False)
    prompt = first.requests[-1]["prompt"]
    csv_id = _file_id(prompt, "c1", "sales.csv")
    red_id = _file_id(prompt, "c2", "red-1.png")
    expected = {
        f"attachments/tools/{chat_file_name(csv_id, 'sales.csv')}": CSV.encode(),
        f"attachments/tools/{chat_file_name(red_id, 'red-1.png')}": RED,
    }
    ref = _ref(db_session, chat)
    # The turn copies them without a sandbox call.
    _wait_until(lambda: _tool_files(node, ref) == expected)
    _wait_until(idle)
    # No tool result names a VM path.
    assert "attachments/" not in str(
        [m.content for m in prompt if isinstance(m, ToolMessage)]
    )

    # A new VM: the next turn's chat file copy puts the files back.
    with node.agent.lock:
        for path in expected:
            del node.agent.files[_key(ref, path)]
    second = ImageLLM(
        [
            tool_step(EXEC_COMMAND_TOOL_NAME, "exec", {"cmd": "ls attachments/tools"}),
            Delta(content="Done."),
        ],
        images=True,
    )
    send(chat.chat_session_id, chat.user, second, "List them.", code_mode=False)
    _wait_until(lambda: _tool_files(node, ref) == expected)
    _wait_until(idle)


def test_a_turn_without_sandbox_tools_copies_nothing_and_replays_the_same(
    db_session: Session,
    tool_chat: ToolChat,
    node: RunningFakeAgent,
    idle: Idle,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = tool_chat
    first = ImageLLM(
        [tool_step(chat.tool("red"), "c1", {}), Delta(content="Red.")], images=True
    )
    send(chat.chat_session_id, chat.user, first, "Get the image.", code_mode=False)
    ref = _ref(db_session, chat)
    _wait_until(lambda: len(_tool_files(node, ref)) == 1)
    _wait_until(idle)

    monkeypatch.setattr(process_message, "sandbox_tools_available", lambda: False)
    second = ImageLLM(
        [
            tool_step(chat.tool("csv"), "c2", {}),
            lambda prompt: tool_step(
                FileReaderTool.NAME,
                "c3",
                {"file_id": _file_id(prompt, "c2", "sales.csv")},
            ),
            Delta(content="Done."),
        ],
        images=True,
    )
    send(chat.chat_session_id, chat.user, second, "Get the sales.", code_mode=False)
    _wait_until(idle)

    offered = {tool["function"]["name"] for tool in second.requests[0]["tools"]}
    assert EXEC_COMMAND_TOOL_NAME not in offered
    # The turn without sandbox tools copied nothing.
    assert len(_tool_files(node, ref)) == 1
    # The replay of the turn with a VM is the same.
    prompt = second.requests[-1]["prompt"]
    assert _colors(_after_results(prompt, "c1")) == ["red"]
    assert "north,7" in tool_text(prompt, "c3")
