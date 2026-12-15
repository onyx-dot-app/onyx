"""The widget tools: the widget guide and `show_widget`, which draws a visual
inline in the chat. One tool row (`ShowWidgetTool`) gives both, so the guide
never comes without `show_widget`.

Every model family gets the same arguments and behavior, for compatibility
with Claude models. Only the guide's name differs by family (WIDGET_SHAPES):
`read_me` for Claude models, and the clearer `read_widget_guide` for the
other families, whose models were not trained on `read_me`. Inside Onyx the
guide has one identity: packets, the renderer and the clients know it by its
packet type, and readers of saved calls match its name against
WIDGET_GUIDE_TOOL_NAMES."""

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final

from onyx.agents.tools import ToolInvocation
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.tools.constants import SHOW_WIDGET_TOOL_NAME
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import CodeModeExposure, ToolContext
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.widgets.models import (
    WIDGET_MODULES,
    ShowWidgetArguments,
    WidgetGuideArguments,
)
from onyx.tools.tool_implementations.widgets.shapes import (
    WIDGET_GUIDE_DESCRIPTION,
    WidgetShape,
)

# One file per part: core.md, a file per module and a file per platform.
WIDGET_GUIDANCE_PATH: Final = Path(__file__).parent / "guidance"
WIDGET_GUIDANCE: Final[Mapping[str, str]] = MappingProxyType(
    {
        path.stem: path.read_text(encoding="utf-8").strip()
        for path in sorted(WIDGET_GUIDANCE_PATH.glob("*.md"))
    }
)
_MODULE_LIST: Final = (
    "## Modules\n\n"
    "Request the modules of your visual for their detailed guidance: "
    + ", ".join(f"`{module}`" for module in WIDGET_MODULES)
    + "."
)


class WidgetGuideTool(Tool):
    rank = ToolRank.WIDGET_GUIDE
    root_agent_only = True
    code_mode_exposure = CodeModeExposure.DIRECT
    display_name = "Visuals guide"
    description = WIDGET_GUIDE_DESCRIPTION

    def __init__(self, tool_id: int, shape: WidgetShape) -> None:
        self._id = tool_id
        self._shape = shape

    @property
    def id(self) -> int:
        return self._id

    @property
    def name(self) -> str:
        return self._shape.guide_name

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, WidgetGuideArguments, strict=True
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        arguments = parse_tool_arguments(WidgetGuideArguments, invocation.arguments)
        requested = set(arguments.modules)
        parts = [WIDGET_GUIDANCE["core"], WIDGET_GUIDANCE[arguments.platform]]
        parts += (
            [
                WIDGET_GUIDANCE[module]
                for module in WIDGET_MODULES
                if module in requested
            ]
            if requested
            else [_MODULE_LIST]
        )
        return ToolResult(content="\n\n".join(parts))


class ShowWidgetTool(Tool):
    rank = ToolRank.SHOW_WIDGET
    root_agent_only = True
    code_mode_exposure = CodeModeExposure.DIRECT
    name = SHOW_WIDGET_TOOL_NAME
    display_name = "Visuals"

    def __init__(self, tool_id: int, shape: WidgetShape) -> None:
        self._id = tool_id
        self._shape = shape

    @property
    def id(self) -> int:
        return self._id

    @property
    def description(self) -> str:
        return self._shape.show_description

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, ShowWidgetArguments, strict=True
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        arguments = parse_tool_arguments(ShowWidgetArguments, invocation.arguments)
        return ToolResult(content=f"Shown to the user as `{arguments.title}`.")
