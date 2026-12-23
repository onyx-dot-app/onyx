"""With the Library on and no sandbox tools, no tool can save a Library
file, so the system prompt says so; a model saved a memory note and said
that it was in the Library."""

from uuid import uuid4

import pytest

from onyx.agents.models import AgentState
from onyx.chat.agent import ChatFeature
from onyx.chat.models import PromptMetadata
from onyx.configs import app_configs
from onyx.file_store.models import ExtractedContextFiles
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.model_request import SystemMessage
from onyx.llm.model_response import Delta
from onyx.llm.models import UserMessage
from onyx.prompts.sandbox_tools import CODE_FILE_GUIDANCE
from onyx.prompts.tool_prompts import (
    DOCUMENTS_GUIDANCE,
    LIBRARY_DOCUMENTS_ONLY_GUIDANCE,
    LIBRARY_WITHOUT_TOOLS_GUIDANCE,
)
from onyx.tools.interface import Tool
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    DOCUMENT_TOOLS,
    SANDBOX_TOOLS,
    SandboxTurn,
)
from tests.unit.onyx.agents.fakes import EchoTool, ScriptedLLM, run_agent

pytestmark = pytest.mark.usefixtures("library_enabled")


def _sandbox_tools(*, documents: bool = True, vm: bool = True) -> list[Tool]:
    """`documents`: the turn's tools include the document tools."""
    sandbox = SANDBOX_TOOLS[ToolFamily.OPENAI]
    turn = SandboxTurn(
        tenant_id="t",
        user_id=uuid4(),
        chat_session_id=uuid4(),
        vm_chat_files=[],
        copy_vm_chat_files=False,
        shell=sandbox.shell,
        # Unit tests touch no cache
        takes_copy_generation=False,
        vm=vm,
    )
    if not vm:
        return [tool(turn) for tool in DOCUMENT_TOOLS]
    tools = sandbox.turn_tools if documents else sandbox.tools
    return [tool(turn) for tool in tools]


def _system_prompt(*, sandbox: bool, documents: bool = True, vm: bool = True) -> str:
    llm = ScriptedLLM([Delta(content="Answer")])
    feature = ChatFeature(
        messages=[],
        tools=[
            EchoTool(),
            *(_sandbox_tools(documents=documents, vm=vm) if sandbox else []),
        ],
        custom_agent_prompt=None,
        base_system_prompt="You are a helpful assistant.",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=None,
        user_memory_context=None,
        llm=llm,
    )
    run_agent(
        feature.agent(AgentState()),
        messages=[UserMessage(content="Hi", metadata=PromptMetadata(token_count=1))],
        max_steps=1,
        cancellation=CancellationSignal(),
    )
    system = llm.requests[0]["prompt"][0]
    assert isinstance(system, SystemMessage)
    return str(system.content)


@pytest.mark.parametrize(("sandbox", "has_line"), [(False, True), (True, False)])
def test_the_library_line_only_without_sandbox_tools(
    sandbox: bool, has_line: bool
) -> None:
    prompt = _system_prompt(sandbox=sandbox)
    assert (LIBRARY_WITHOUT_TOOLS_GUIDANCE in prompt) is has_line
    assert ("Memory notes are not Library files" in prompt) is has_line


@pytest.mark.parametrize("documents", [True, False])
def test_the_documents_section_only_with_the_document_tool(documents: bool) -> None:
    """A model wrote a requested guide into the chat when only the tool's
    description said to write documents with it."""
    prompt = _system_prompt(sandbox=True, documents=documents)
    section = DOCUMENTS_GUIDANCE.format(write="`library_write`")
    assert (section in prompt) is documents


def test_a_turn_with_only_the_document_tools_can_write_documents() -> None:
    """With no VM, the prompt names the document tools and says what the
    turn cannot make; it does not say that no file can be saved."""
    prompt = _system_prompt(sandbox=True, vm=False)
    assert DOCUMENTS_GUIDANCE.format(write="`library_write`") in prompt
    assert LIBRARY_DOCUMENTS_ONLY_GUIDANCE in prompt
    assert LIBRARY_WITHOUT_TOOLS_GUIDANCE not in prompt
    # No VM: no working directory and no command guidance.
    assert "# Environment" not in prompt


@pytest.mark.parametrize(("vm", "has_line"), [(True, True), (False, False)])
def test_a_requested_code_file_is_published_only_with_a_vm(
    vm: bool, has_line: bool
) -> None:
    """GPT-5.1 put a requested Python file in its reply: the publish tool is a
    deferred function, so only the system prompt can tell it to publish."""
    prompt = _system_prompt(sandbox=True, vm=vm)
    line = CODE_FILE_GUIDANCE.format(
        shell="`exec_command`", publish="`library_create_library_file`"
    )
    assert (line in prompt) is has_line


@pytest.mark.parametrize("sandbox", [False, True])
def test_without_the_library_the_prompt_does_not_name_it(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool
) -> None:
    """A deployment without the Library (LIBRARY_ENABLED off): its turns get
    no document tools and no text about the Library or a save to it."""
    monkeypatch.setattr(app_configs, "LIBRARY_ENABLED", False)
    prompt = _system_prompt(sandbox=sandbox)
    assert "Library" not in prompt
    assert "save_to_library" not in prompt
    assert "library_write" not in prompt
    # A turn with a VM still publishes a requested code file.
    line = CODE_FILE_GUIDANCE.format(
        shell="`exec_command`", publish="`library_create_library_file`"
    )
    assert (line in prompt) is sandbox
