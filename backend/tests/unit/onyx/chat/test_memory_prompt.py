"""The user information prompt carries MEMORY.md and names the other files."""

import pytest

from onyx.chat.prompt_utils import build_user_information_prompt
from onyx.context.models import UserInfo, UserMemoryContext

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
                "read with the memory tool when a task needs them: "
                "people/bo.md, projects/onyx.md\n",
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
    prompt = build_user_information_prompt(context).rstrip() + "\n"
    for text in expected:
        assert text in prompt
    for text in absent:
        assert text not in prompt
