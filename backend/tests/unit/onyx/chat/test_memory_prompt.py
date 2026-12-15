"""The user information prompt carries MEMORY.md and names the other files."""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.chat.prompt_utils import build_system_prompt, build_user_information_prompt
from onyx.context.models import UserInfo, UserMemoryContext
from onyx.llm.model_capabilities import ToolFamily
from onyx.tools.interface import Tool
from onyx.tools.tool_implementations.memory.bio_tool import BioTool
from onyx.tools.tool_implementations.memory.memory_tool import CLAUDE_MEMORY_TOOLS

_USER = UserInfo(name="Ana", email="ana@example.com")


def _context(index: str | None, files: tuple[str, ...]) -> UserMemoryContext:
    return UserMemoryContext(user_info=_USER, memory_index=index, memory_files=files)


@pytest.mark.parametrize(
    "context, expected, absent",
    [
        (
            _context("- Keeps bees\n- Likes tea", ("people/bo.md", "projects/onyx.md")),
            [
                "## Memory",
                "- Keeps bees\n- Likes tea",
                "Other memory files, with more detail; tools.memory_read reads "
                "them when a task needs them: people/bo.md, projects/onyx.md\n",
            ],
            [],
        ),
        (_context("", ()), ["## Memory", "(MEMORY.md is empty.)"], []),
        (
            _context("", ("projects/onyx.md",)),
            ["## Memory", "(MEMORY.md is empty.)", "projects/onyx.md"],
            [],
        ),
        (_context(None, ()), [], ["## Memory", "memory files"]),
        (
            _context("- Keeps bees", ("a.md",)).without_memories(),
            [],
            ["## Memory", "Keeps bees"],
        ),
    ],
)
def test_memory_section(
    context: UserMemoryContext, expected: list[str], absent: list[str]
) -> None:
    prompt = (
        build_user_information_prompt(
            context, memory_read_name="tools.memory_read"
        ).rstrip()
        + "\n"
    )
    for text in expected:
        assert text in prompt
    for text in absent:
        assert text not in prompt


def test_without_a_read_function_the_other_files_are_not_listed() -> None:
    """The OpenAI family has no function that reads memory files."""
    prompt = build_user_information_prompt(
        _context("- Keeps bees", ("projects/onyx.md",)), memory_read_name=None
    )
    assert "- Keeps bees" in prompt
    assert "projects/onyx.md" not in prompt


@pytest.mark.parametrize("family", list(ToolFamily))
def test_the_other_files_are_listed_when_the_family_can_read_them(
    family: ToolFamily,
) -> None:
    user_id = uuid4()
    tools: list[Tool] = (
        [
            tool(1, user_id, None, "ask", True, MagicMock())
            for tool in CLAUDE_MEMORY_TOOLS
        ]
        if family is ToolFamily.CLAUDE
        else [BioTool(1, user_id, None, "ask", True, MagicMock())]
    )
    prompt = build_system_prompt(
        "base",
        user_memory_context=_context("- Keeps bees", ("projects/onyx.md",)),
        tools=tools,
    )
    assert ("memory_read reads them" in prompt) is (family is ToolFamily.CLAUDE)
    assert ("projects/onyx.md" in prompt) is (family is ToolFamily.CLAUDE)
