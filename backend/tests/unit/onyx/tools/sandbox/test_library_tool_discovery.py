"""With the Library on, code mode lets the model find the Library tools: a
model that did not find them saved a memory note and said that it was in
the Library."""

import re
from collections.abc import Sequence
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
    LibraryPrepareMaterializeTool,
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
def test_the_run_tool_lists_edit(family: ToolFamily) -> None:
    """The same in every turn, so the run tool's description keeps the
    prompt cache. The others stay deferred, also the artifact tool."""
    tools = _tools(family)
    listed = {
        type(tool)
        for tool in tools
        if isinstance(tool, _LibraryTool)
        and tool.code_mode_exposure is CodeModeExposure.IMMEDIATE
    }
    assert listed == {LibraryEditTool}
    assert "library__edit" in _stubs(family).listed_text


def test_publish_is_a_tool_beside_the_other_library_tools() -> None:
    """With publish only in programs, a model that had made a deck in the VM
    looked for a way to give it to the user among library_list, library_read
    and library_write: it polled library_list and wrote placeholder
    documents, and the deck did not reach the user."""
    offered, _ = with_code_mode(
        _tools(ToolFamily.OPENAI), CODE_MODE_SHAPES[ToolFamily.OPENAI]
    )
    assert LibraryCreateLibraryFileTool.NAME in {tool.name for tool in offered}
    [code_tool] = [tool for tool in offered if isinstance(tool, CodeModeTool)]
    assert "create_library_file" not in code_tool.functions.stubs.listed_text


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
def test_the_memory_tool_says_that_its_files_are_not_files_for_the_user(
    description: str,
) -> None:
    assert "not files for the user" in description
    assert "Library" not in description
    assert "publish or write a file" in description


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
def test_a_tool_beside_the_run_tool_names_functions_as_programs_call_them(
    family: ToolFamily,
) -> None:
    """The publish tool said "write the file with exec_command", and
    library_write said "use library_edit": neither is a tool of the turn,
    only `tools.<name>` in a program."""
    offered, _ = with_code_mode(_tools(family), CODE_MODE_SHAPES[family])
    [code_tool] = [tool for tool in offered if isinstance(tool, CodeModeTool)]
    # Names such as `artifact` or `write` are also plain words.
    called = {
        name: called
        for name, called in code_tool.functions.stubs.called_names.items()
        if called != name and "_" in name
    }
    assert called
    for tool in offered:
        if isinstance(tool, CodeModeTool) or tool.name in called:
            continue
        description = tool.tool_definition().description
        for name, called_name in called.items():
            bare = re.sub(rf"{re.escape(called_name)}\b", "", description)
            assert not re.search(rf"(?<![\w.]){re.escape(name)}\b", bare), (
                tool.name,
                name,
            )


def test_a_program_takes_turns_with_a_publish_of_the_same_step() -> None:
    """A publish beside a program that writes the file runs after it, as it
    did when both were calls of one program."""
    offered, _ = with_code_mode(
        _tools(ToolFamily.OPENAI), CODE_MODE_SHAPES[ToolFamily.OPENAI]
    )
    [code_tool] = [tool for tool in offered if isinstance(tool, CodeModeTool)]
    [publish] = [
        tool for tool in offered if isinstance(tool, LibraryCreateLibraryFileTool)
    ]
    assert publish.sequence_group is not None
    assert code_tool.sequence_group == publish.sequence_group


def test_two_offers_of_one_tool_keep_their_own_names_of_functions() -> None:
    """Agent definitions with other functions share the tools of the turn:
    the last offer changed what each earlier one told its model."""
    tools = _tools(ToolFamily.OPENAI)
    shape = CODE_MODE_SHAPES[ToolFamily.OPENAI]

    def written(offered: Sequence[Tool]) -> str:
        [write] = [tool for tool in offered if isinstance(tool, LibraryWriteTool)]
        return write.tool_definition().description

    first, _ = with_code_mode(tools, shape)
    before = written(first)
    with_code_mode(
        [tool for tool in tools if not isinstance(tool, LibraryEditTool)], shape
    )
    assert written(first) == before


def test_a_copy_into_the_vm_takes_turns_with_the_file_tools() -> None:
    assert LibraryPrepareMaterializeTool.sequence_group is not None
    assert (
        LibraryPrepareMaterializeTool.sequence_group
        == LibraryCreateLibraryFileTool.sequence_group
    )
