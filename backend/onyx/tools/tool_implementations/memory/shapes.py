"""The memory tool's shape in each tool family: the arguments that the model
sends and the description. Both shapes name the tool `memory`, and each
shape's `request()` gives the `MemoryRequest` (models.py) that the tool runs."""

from collections.abc import Mapping
from typing import Annotated, Literal, NamedTuple

from pydantic import ConfigDict, Field, JsonValue
from pydantic.json_schema import SkipJsonSchema

from onyx.llm.model_capabilities import ToolFamily
from onyx.prompts.tool_prompts import MEMORY_CLAUDE_DESCRIPTION, MEMORY_DESCRIPTION
from onyx.tools.models import MemoryArguments, MemoryRequest, ToolArguments

MEMORY_TOOL_NAME = "memory"


def _without_defaults(schema: dict[str, JsonValue]) -> None:
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for field_schema in properties.values():
            if isinstance(field_schema, dict):
                field_schema.pop("default", None)


class ClaudeMemoryArguments(ToolArguments[MemoryRequest]):
    """The shape of Anthropic's memory tool, which Claude models are trained
    on. Paths start with /memories. Its schema, like Anthropic's, has plain
    optional arguments, without null or defaults."""

    model_config = ConfigDict(extra="ignore", json_schema_extra=_without_defaults)

    command: Literal["view", "create", "str_replace", "insert", "delete", "rename"] = (
        Field(description="The operation to run.")
    )
    path: str | SkipJsonSchema[None] = Field(
        default=None,
        description=(
            "The file or directory, such as /memories/MEMORY.md. For view, "
            "/memories lists the files. Not for rename."
        ),
    )
    view_range: (
        Annotated[list[int], Field(min_length=2, max_length=2)] | SkipJsonSchema[None]
    ) = Field(
        default=None,
        description=(
            "For view: [start, end], the lines to show from 1; an end of -1 "
            "shows to the end of the file."
        ),
    )
    file_text: str | SkipJsonSchema[None] = Field(
        default=None, description="For create: the text of the new file."
    )
    old_str: str | SkipJsonSchema[None] = Field(
        default=None,
        description="For str_replace: the exact text to replace, found once.",
    )
    new_str: str | SkipJsonSchema[None] = Field(
        default=None,
        description="For str_replace: the new text; empty or left out deletes `old_str`.",
    )
    insert_line: int | SkipJsonSchema[None] = Field(
        default=None,
        description="For insert: the line the text goes after; 0 puts it at the top.",
    )
    insert_text: str | SkipJsonSchema[None] = Field(
        default=None, description="For insert: the text to insert."
    )
    old_path: str | SkipJsonSchema[None] = Field(
        default=None, description="For rename: the file's current path."
    )
    new_path: str | SkipJsonSchema[None] = Field(
        default=None,
        description="For rename: the new path, which must not exist.",
    )

    def request(self) -> MemoryRequest:
        command = self.command
        if command == "rename":
            return MemoryRequest(
                command=command, path=self.old_path, new_path=self.new_path
            )
        if command == "create":
            return MemoryRequest(
                command=command, path=self.path, content=self.file_text
            )
        if command == "insert":
            return MemoryRequest(
                command=command,
                path=self.path,
                content=self.insert_text,
                insert_line=self.insert_line,
            )
        view_range = self.view_range
        return MemoryRequest(
            command=command,
            path=self.path,
            old_str=self.old_str,
            new_str=self.new_str,
            view_range=(view_range[0], view_range[1]) if view_range else None,
            line_numbers=command == "view",
        )


class MemoryShape(NamedTuple):
    """How one tool family asks the memory tool."""

    arguments: type[ToolArguments[MemoryRequest]]
    description: str
    # OpenAI strict mode; Claude's shape has optional arguments.
    strict: bool


MEMORY_SHAPES: Mapping[ToolFamily, MemoryShape] = {
    ToolFamily.OPENAI: MemoryShape(
        arguments=MemoryArguments, description=MEMORY_DESCRIPTION, strict=True
    ),
    ToolFamily.CLAUDE: MemoryShape(
        arguments=ClaudeMemoryArguments,
        description=MEMORY_CLAUDE_DESCRIPTION,
        strict=False,
    ),
}

# Arguments that only the Claude shape sends.
_CLAUDE_ONLY_KEYS = frozenset(
    {"view_range", "file_text", "insert_line", "insert_text", "old_path", "new_path"}
)


def saved_memory_shape(arguments: Mapping[str, JsonValue]) -> MemoryShape:
    """The shape of a saved or streamed call. Both shapes have one name, so
    a chat that changed models holds calls of each; the arguments tell them
    apart."""
    claude = arguments.get("command") in (
        "insert",
        "rename",
    ) or not _CLAUDE_ONLY_KEYS.isdisjoint(arguments)
    return MEMORY_SHAPES[ToolFamily.CLAUDE if claude else ToolFamily.OPENAI]
