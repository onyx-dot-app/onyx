"""Without sandbox tools, the system prompt says why the model cannot create
files and who can fix it."""

from unittest.mock import patch
from uuid import uuid4

import pytest

from onyx.chat import prompt_utils
from onyx.chat.prompt_utils import build_system_prompt
from onyx.llm.model_capabilities import ToolFamily
from onyx.prompts.sandbox_tools import (
    FILES_NEED_ADMIN_SECTION,
    FILES_NEED_REGULAR_CHAT_SECTION,
)
from onyx.tools.interface import Tool
from onyx.tools.tool_implementations.sandbox.sandbox_tools import SANDBOX_TOOLS
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn


def _system_prompt(
    tools: list[Tool] | None = None,
    all_guidance_family: ToolFamily | None = None,
    all_guidance_sandbox: bool = False,
) -> str:
    # get_company_context reads the KV store.
    with patch.object(prompt_utils, "get_company_context", return_value=None):
        return build_system_prompt(
            "base",
            tools=tools,
            include_user_info=False,
            all_guidance_family=all_guidance_family,
            all_guidance_sandbox=all_guidance_sandbox,
        )


@pytest.mark.parametrize(
    ("configured", "section"),
    [(False, FILES_NEED_ADMIN_SECTION), (True, FILES_NEED_REGULAR_CHAT_SECTION)],
)
def test_a_turn_without_a_sandbox_names_the_cause(
    monkeypatch: pytest.MonkeyPatch, configured: bool, section: str
) -> None:
    monkeypatch.setattr(prompt_utils, "HARNESS_SANDBOX_CONFIGURED", configured)

    live = _system_prompt()
    estimate = _system_prompt(all_guidance_family=ToolFamily.OPENAI)

    for prompt in (live, estimate):
        assert prompt.endswith(f"{section}\n")
        assert prompt.count("# Files") == 1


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
    )

    live = _system_prompt(tools=[tool(turn) for tool in sandbox.tools])
    estimate = _system_prompt(all_guidance_family=family, all_guidance_sandbox=True)

    for prompt in (live, estimate):
        assert "# Environment" in prompt
        assert "# Files" not in prompt
