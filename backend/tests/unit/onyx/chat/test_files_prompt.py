"""In a turn without a sandbox, the system prompt says why the model cannot
create files and who can fix it."""

from unittest.mock import patch
from uuid import uuid4

import pytest

from onyx.chat import prompt_utils
from onyx.chat.prompt_utils import build_system_prompt
from onyx.llm.model_capabilities import ToolFamily
from onyx.prompts.sandbox_tools import FILES_NEED_ADMIN_SECTION
from onyx.tools.interface import Tool
from onyx.tools.tool_implementations.sandbox.sandbox_tools import SANDBOX_TOOLS
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn


def _system_prompt(
    tools: list[Tool] | None = None,
    files_section: str | None = None,
    all_guidance_family: ToolFamily | None = None,
    all_guidance_sandbox: bool = False,
) -> str:
    # get_company_context reads the KV store.
    with patch.object(prompt_utils, "get_company_context", return_value=None):
        return build_system_prompt(
            "base",
            tools=tools,
            include_user_info=False,
            files_section=files_section,
            all_guidance_family=all_guidance_family,
            all_guidance_sandbox=all_guidance_sandbox,
        )


def test_the_files_section_ends_the_prompt_and_the_estimate() -> None:
    live = _system_prompt(files_section=FILES_NEED_ADMIN_SECTION)
    estimate = _system_prompt(
        files_section=FILES_NEED_ADMIN_SECTION,
        all_guidance_family=ToolFamily.OPENAI,
    )

    for prompt in (live, estimate):
        assert prompt.endswith(f"{FILES_NEED_ADMIN_SECTION}\n")
        assert prompt.count("# Files") == 1


def test_an_agent_without_the_sandbox_tools_of_its_chat_gets_no_files_section() -> None:
    assert "# Files" not in _system_prompt(tools=[])


@pytest.mark.parametrize("family", list(ToolFamily))
def test_a_turn_with_a_sandbox_has_no_files_section(family: ToolFamily) -> None:
    sandbox = SANDBOX_TOOLS[family]
    turn = SandboxTurn(
        tenant_id="t",
        user_id=uuid4(),
        chat_session_id=uuid4(),
        vm_chat_files=[],
        copy_vm_chat_files=False,
        shell=sandbox.shell,
        takes_copy_generation=False,
    )

    live = _system_prompt(
        tools=[tool(turn) for tool in sandbox.tools],
        files_section=FILES_NEED_ADMIN_SECTION,
    )
    estimate = _system_prompt(all_guidance_family=family, all_guidance_sandbox=True)

    for prompt in (live, estimate):
        assert "# Environment" in prompt
        assert "# Files" not in prompt
