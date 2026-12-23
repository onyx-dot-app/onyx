"""Contracts that every tool class keeps: its rank, and its code mode
exposure (backend/AGENTS.md, "Tool exposure and the prompt cache")."""

import importlib
import inspect
from enum import Enum
from pathlib import Path

import onyx.tools.tool_implementations as tool_implementations
from onyx.tools.interface import Tool
from onyx.tools.models import CodeModeExposure
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.api_app.rest_tool import ApiTool
from onyx.tools.tool_implementations.code_mode.code_mode_tool import (
    CodeModeTool,
    WaitCodeTool,
)
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.tools.tool_implementations.question.question_tool import QuestionTool
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    LibraryCreateLibraryFileTool,
    LibraryListTool,
    LibraryReadTool,
    LibraryWriteTool,
    _LibraryTool,
)
from onyx.tools.tool_implementations.subagents.subagent_tools import (
    InterruptAgentTool,
    ListAgentsTool,
    SendMessageTool,
    SpawnAgentTool,
    WaitAgentTool,
)
from onyx.tools.tool_implementations.widgets.widget_tools import (
    ShowWidgetTool,
    WidgetGuideTool,
)

RULE = 'backend/AGENTS.md, "Tool exposure and the prompt cache"'


class DirectReason(str, Enum):
    """Why a tool cannot be a code mode function."""

    CODE_MODE_OPERATION = "it runs code mode programs or waits for them"
    SUSPENDS_THE_TURN = "it suspends the turn until the user answers"
    CONTROLS_CHILD_AGENTS = (
        "it starts, messages, stops or waits for child agents, and programs have "
        "no agent control (`ToolInvocation.agents`)"
    )
    RENDERS_ITS_ARGUMENTS = (
        "it renders its arguments to the user as the model writes them, and a "
        "program's call arrives whole"
    )
    LIBRARY_FILE_ACCESS = (
        "it lists or reads the user's Library files beside library_write: a "
        "model that saw only library_write by name called it to read a file"
    )
    DELIVERS_FILES = (
        "it gives the files that a program made to the user beside the other "
        "Library tools: a model that had made a deck looked for it among them, "
        "polled library_list and wrote placeholder documents"
    )


# Every DIRECT tool class, with its reason. Each other tool is an IMMEDIATE or
# DEFERRED code mode function.
DIRECT_TOOLS: dict[type[Tool], DirectReason] = {
    CodeModeTool: DirectReason.CODE_MODE_OPERATION,
    WaitCodeTool: DirectReason.CODE_MODE_OPERATION,
    QuestionTool: DirectReason.SUSPENDS_THE_TURN,
    SpawnAgentTool: DirectReason.CONTROLS_CHILD_AGENTS,
    ListAgentsTool: DirectReason.CONTROLS_CHILD_AGENTS,
    SendMessageTool: DirectReason.CONTROLS_CHILD_AGENTS,
    InterruptAgentTool: DirectReason.CONTROLS_CHILD_AGENTS,
    WaitAgentTool: DirectReason.CONTROLS_CHILD_AGENTS,
    # Present for the whole chat of a root agent, so they keep the cache.
    ShowWidgetTool: DirectReason.RENDERS_ITS_ARGUMENTS,
    WidgetGuideTool: DirectReason.RENDERS_ITS_ARGUMENTS,
    LibraryWriteTool: DirectReason.RENDERS_ITS_ARGUMENTS,
    # Every owned turn has them, with or without a VM (DOCUMENT_TOOLS).
    LibraryListTool: DirectReason.LIBRARY_FILE_ACCESS,
    LibraryReadTool: DirectReason.LIBRARY_FILE_ACCESS,
    # The OpenAI family's sandbox turns (SANDBOX_TOOLS).
    LibraryCreateLibraryFileTool: DirectReason.DELIVERS_FILES,
}


def _subclasses(cls: type[Tool]) -> list[type[Tool]]:
    return [
        found
        for subclass in cls.__subclasses__()
        for found in (subclass, *_subclasses(subclass))
    ]


def _tool_classes() -> list[type[Tool]]:
    """Every concrete tool class of Onyx. The walk reads the files, because
    some tool packages have no `__init__.py` and `pkgutil` skips them."""
    for root in tool_implementations.__path__:
        for path in sorted(Path(root).rglob("*.py")):
            parts = path.relative_to(root).with_suffix("").parts
            if parts[-1] == "__init__":
                parts = parts[:-1]
            importlib.import_module(".".join((tool_implementations.__name__, *parts)))
    tool_classes = [
        cls
        for cls in set(_subclasses(Tool))
        if cls.__module__.startswith(("onyx.", "ee.")) and not inspect.isabstract(cls)
    ]
    assert tool_classes
    return sorted(tool_classes, key=lambda cls: f"{cls.__module__}.{cls.__qualname__}")


def test_every_tool_class_declares_its_rank() -> None:
    unranked = [
        cls.__qualname__
        for cls in _tool_classes()
        if not any(isinstance(vars(base).get("rank"), ToolRank) for base in cls.__mro__)
    ]
    assert not unranked, f"Tool classes without a rank: {unranked}"


def test_direct_tools_are_declared_with_their_reason() -> None:
    """Tool definitions open the cached prompt, so each tool's exposure is a
    class attribute that no runtime state can change, and each DIRECT tool
    class has its reason in DIRECT_TOOLS."""
    declared = {
        cls: next(
            vars(base)["code_mode_exposure"]
            for base in cls.__mro__
            if "code_mode_exposure" in vars(base)
        )
        for cls in _tool_classes()
    }
    not_static = sorted(
        cls.__qualname__
        for cls, exposure in declared.items()
        if not isinstance(exposure, CodeModeExposure)
    )
    assert not not_static, (
        f"{not_static} do not declare `code_mode_exposure` as a class "
        "attribute. A tool keeps its exposure for the whole chat: set "
        "`code_mode_exposure = CodeModeExposure.<value>` on the class. A tool "
        f"that can appear during a chat is DEFERRED. See {RULE}."
    )
    direct = {
        cls for cls, exposure in declared.items() if exposure is CodeModeExposure.DIRECT
    }
    undeclared = sorted(cls.__qualname__ for cls in direct - DIRECT_TOOLS.keys())
    assert not undeclared, (
        f"{undeclared} are DIRECT tools with no reason in DIRECT_TOOLS "
        f"({__file__}). Each change to a DIRECT tool loses the prompt cache, so "
        "make the tool an IMMEDIATE or DEFERRED code mode function. Add it to "
        "DIRECT_TOOLS only when it runs code mode programs, suspends the turn "
        "for the user, controls child agents, or renders its arguments as the "
        f"model writes them. See {RULE}."
    )
    stale = sorted(cls.__qualname__ for cls in DIRECT_TOOLS.keys() - direct)
    assert not stale, f"DIRECT_TOOLS lists tools that are not DIRECT: {stale}"


# The tools whose namespace depends on the instance: an integration's. The
# Library tools' line also depends on LIBRARY_ENABLED.
INSTANCE_NAMESPACES = {MCPTool, ApiTool, _LibraryTool}


def test_tools_group_through_the_namespace_class_attributes() -> None:
    """A tool's namespace and function name are class attributes
    (`code_mode_namespace`, `code_mode_function`), so the base class builds
    each called name the same way."""
    overriding = sorted(
        cls.__qualname__
        for cls in _tool_classes()
        if not issubclass(cls, tuple(INSTANCE_NAMESPACES))
        and any(
            "code_mode_function_name" in vars(base)
            for base in cls.__mro__
            if base is not Tool
        )
    )
    assert not overriding, (
        f"{overriding} override code_mode_function_name; set "
        "`code_mode_namespace`, `code_mode_namespace_description` and, for a "
        "name other than the tool's, `code_mode_function` instead."
    )
