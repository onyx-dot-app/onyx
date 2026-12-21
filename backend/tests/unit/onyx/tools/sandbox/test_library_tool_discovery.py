"""With the Library on, code mode lets the model find the Library tools: a
model that did not find them saved a memory note and said that it was in
the Library."""

from types import SimpleNamespace

import pytest

from onyx.llm.model_capabilities import ToolFamily
from onyx.prompts.sandbox_tools import LIBRARY_NAMESPACE_DESCRIPTION
from onyx.prompts.tool_prompts import BIO_DESCRIPTION, MEMORY_WRITE_DESCRIPTION
from onyx.tools.interface import Tool
from onyx.tools.models import CodeModeExposure
from onyx.tools.tool_implementations.code_mode.code_mode_tool import (
    CodeModeTool,
    with_code_mode,
)
from onyx.tools.tool_implementations.code_mode.models import (
    MAX_NAMESPACE_DESCRIPTION_CHARS,
)
from onyx.tools.tool_implementations.code_mode.prompt import deferred_namespaces_text
from onyx.tools.tool_implementations.code_mode.shapes import CODE_MODE_SHAPES
from onyx.tools.tool_implementations.code_mode.stubs import (
    ToolStubs,
    build_tool_stubs,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    SANDBOX_TOOLS,
    LibraryCreateLibraryFileTool,
    LibraryEditTool,
    LibraryListTool,
    LibraryReadTool,
    LibraryWriteTool,
    LoadSkillTool,
    _LibraryTool,
)

_QUERIES = ("library", "save a document", "create a file for the user", "docx")


def _tools(family: ToolFamily) -> list[Tool]:
    """The sandbox tools of a turn, with load_skill, the other deferred one."""
    toolset = SANDBOX_TOOLS[family]
    turn = SimpleNamespace(
        vm=True,
        shell=toolset.shell,
        user_id=None,
        vm_chat_files=[],
    )
    return [
        tool(turn)  # ty: ignore[invalid-argument-type]
        for tool in (*toolset.turn_tools, LoadSkillTool)
    ]


def _stubs(family: ToolFamily) -> ToolStubs:
    return build_tool_stubs(CODE_MODE_SHAPES[family], _tools(family))


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
@pytest.mark.parametrize("query", _QUERIES)
def test_the_search_finds_the_library_functions(family: ToolFamily, query: str) -> None:
    stubs = _stubs(family)
    assert stubs.tool_index is not None
    found = [function.name for function in stubs.tool_index.search(query, 3)]
    # The best match is a Library function, ahead of load_skill.
    assert found, query
    assert stubs.functions[found[0]].tool.code_mode_function_name.namespace in (
        "library",
        "artifact",
    ), (query, found)


def test_the_group_line_names_the_library() -> None:
    family = ToolFamily.OPENAI
    shape = CODE_MODE_SHAPES[family]
    offered, _ = with_code_mode(_tools(family), shape)
    [code_tool] = [tool for tool in offered if isinstance(tool, CodeModeTool)]
    listing = deferred_namespaces_text(
        code_tool.functions.stubs.deferred_namespaces, shape
    )
    assert listing is not None
    assert f"\n- library: {LIBRARY_NAMESPACE_DESCRIPTION}" in listing
    assert len(LIBRARY_NAMESPACE_DESCRIPTION) <= MAX_NAMESPACE_DESCRIPTION_CHARS


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
def test_the_run_tool_lists_create_and_edit(family: ToolFamily) -> None:
    """The same in every turn, so the run tool's description keeps the
    prompt cache. The others stay deferred, also the artifact tool."""
    tools = _tools(family)
    listed = {
        type(tool)
        for tool in tools
        if isinstance(tool, _LibraryTool)
        and tool.code_mode_exposure is CodeModeExposure.IMMEDIATE
    }
    assert listed == {
        LibraryCreateLibraryFileTool,
        LibraryEditTool,
    } & {type(tool) for tool in tools}
    assert "library__create_library_file" in _stubs(ToolFamily.OPENAI).listed_text


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
def test_library_list_read_and_write_are_tools_beside_the_run_tool(
    family: ToolFamily,
) -> None:
    """A model that saw library_write and no read tool by name called
    library_write with placeholder text instead of reading an attached
    file, and overwrote it. library_write streams its text to the chat,
    which text inside a program cannot do."""
    shape = CODE_MODE_SHAPES[family]
    offered, _ = with_code_mode(_tools(family), shape)
    names = {tool.name for tool in offered}
    assert {LibraryListTool.NAME, LibraryReadTool.NAME, LibraryWriteTool.NAME} <= names
    [code_tool] = [tool for tool in offered if isinstance(tool, CodeModeTool)]
    assert "library__read" not in code_tool.functions.stubs.listed_text


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
@pytest.mark.parametrize("name", ["library_list", "library__list", "library_read"])
def test_a_program_that_calls_a_library_tool_is_told_to_call_it_as_a_tool(
    family: ToolFamily, name: str
) -> None:
    """A program that called `tools.library_list` got "Did you mean:
    tools.library__edit?", a function that changes files."""
    offered, _ = with_code_mode(_tools(family), CODE_MODE_SHAPES[family])
    [code_tool] = [tool for tool in offered if isinstance(tool, CodeModeTool)]
    hint = code_tool.functions.stubs.missing_function_hint(name)
    assert hint is not None
    assert hint.startswith(f"{name.replace('__', '_')} is a tool of its own")
    assert "library__edit" not in hint


@pytest.mark.parametrize("description", [BIO_DESCRIPTION, MEMORY_WRITE_DESCRIPTION])
def test_the_memory_tool_says_that_its_files_are_not_library_files(
    description: str,
) -> None:
    assert "not files in the user's Library" in description
    assert "publish or write a file" in description
