"""Lists the files of a chat whose prompt has too many to list
(`chat/files.py:build_session_files_prompt`)."""

from collections.abc import Sequence
from fnmatch import fnmatchcase
from typing import Final
from uuid import UUID

from pydantic import BaseModel, Field

from onyx.agents.tools import ToolInvocation
from onyx.chat.models import SessionFile, SessionFileSource
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.tools.constants import LIST_FILES_TOOL_NAME
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    CodeModeResultKind,
    CodeModeResultSpec,
    CustomToolCallSummary,
    ToolContext,
)
from onyx.tools.ordering import ToolRank

LIST_FILES_DEFAULT_LIMIT: Final = 100
LIST_FILES_MAX_LIMIT: Final = 200
_SOURCE_ORDER: Final = list(SessionFileSource)


class ListFilesArguments(BaseModel):
    pattern: str | None = Field(
        default=None,
        description=(
            "A glob on file names, not case-sensitive, such as *.pdf or "
            "*invoice*. Omit it to list every file."
        ),
    )
    source: SessionFileSource | None = Field(
        default=None,
        description="Only files attached in the chat, the project's, or the agent's.",
    )
    offset: int = Field(default=0, ge=0, description="Matching files to skip.")
    limit: int = Field(
        default=LIST_FILES_DEFAULT_LIMIT,
        ge=1,
        le=LIST_FILES_MAX_LIMIT,
        description="Most files to return.",
    )


def _sort_key(file: SessionFile) -> tuple[int, str, str]:
    return _SOURCE_ORDER.index(file.source), file.filename.casefold(), file.file_id


class ListFilesTool(Tool):
    id = None
    rank = ToolRank.LIST_FILES
    name = LIST_FILES_TOOL_NAME
    display_name = "List files"
    description = (
        "List the files of this chat that you can use, with their file IDs, "
        "in pages. Filter them by a glob on file names and by where they come "
        "from. Tools that take a file ID accept these IDs."
    )
    code_mode_exposure = CodeModeExposure.IMMEDIATE
    code_mode_result = CodeModeResultSpec(
        kind=CodeModeResultKind.TEXT, annotation="str"
    )

    def __init__(self, chat_session_id: UUID, files: Sequence[SessionFile]) -> None:
        self.chat_session_id = chat_session_id
        self.files = sorted(files, key=_sort_key)

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, ListFilesArguments
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        request = parse_tool_arguments(ListFilesArguments, invocation.arguments)
        pattern = request.pattern.casefold() if request.pattern else None
        matches = [
            file
            for file in self.files
            if (request.source is None or file.source == request.source)
            and (pattern is None or fnmatchcase(file.filename.casefold(), pattern))
        ]
        page = matches[request.offset : request.offset + request.limit]
        lines = [f"Chat session ID: {self.chat_session_id}"]
        lines += [file.prompt_line() for file in page]
        end = request.offset + len(page)
        if not page:
            lines.append("No files match at this offset.")
        elif end < len(matches):
            lines.append(f"{len(matches) - end} more files match: use offset={end}.")
        return ToolResult(
            content="\n".join(lines),
            details=CustomToolCallSummary(
                tool_name=self.name,
                response_type="json",
                tool_result={"files": len(page), "matches": len(matches)},
            ),
        )
