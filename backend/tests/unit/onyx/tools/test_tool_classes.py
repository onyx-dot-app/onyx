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
from onyx.tools.tool_implementations.code_mode.code_mode_tool import (
    CodeModeTool,
    WaitCodeTool,
)
from onyx.tools.tool_implementations.question.question_tool import QuestionTool
from onyx.tools.tool_implementations.subagents.subagent_tools import (
    InterruptAgentTool,
    ListAgentsTool,
    SendMessageTool,
    SpawnAgentTool,
    WaitAgentTool,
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
    """A DIRECT tool definition opens the cached prompt, so a DIRECT tool is a
    class attribute that no runtime state can change, and each DIRECT tool
    class has its reason in DIRECT_TOOLS."""
    direct: set[type[Tool]] = set()
    conditional: list[str] = []
    for cls in _tool_classes():
        declared = next(
            vars(base)["code_mode_exposure"]
            for base in cls.__mro__
            if "code_mode_exposure" in vars(base)
        )
        if declared is CodeModeExposure.DIRECT:
            direct.add(cls)
        elif isinstance(declared, property) and declared.fget is not None:
            if "CodeModeExposure.DIRECT" in inspect.getsource(declared.fget):
                conditional.append(cls.__qualname__)

    assert not conditional, (
        f"{conditional} can return DIRECT from a property. A DIRECT tool keeps "
        "its exposure for the whole chat: declare "
        "`code_mode_exposure = CodeModeExposure.DIRECT` on the class, or offer "
        f"the tool as an IMMEDIATE or DEFERRED function. See {RULE}."
    )
    undeclared = sorted(cls.__qualname__ for cls in direct - DIRECT_TOOLS.keys())
    assert not undeclared, (
        f"{undeclared} are DIRECT tools with no reason in DIRECT_TOOLS "
        f"({__file__}). Each change to a DIRECT tool loses the prompt cache, so "
        "make the tool an IMMEDIATE or DEFERRED code mode function. Add it to "
        "DIRECT_TOOLS only when it runs code mode programs, suspends the turn "
        f"for the user, or controls child agents. See {RULE}."
    )
    stale = sorted(cls.__qualname__ for cls in DIRECT_TOOLS.keys() - direct)
    assert not stale, f"DIRECT_TOOLS lists tools that are not DIRECT: {stale}"
