"""Lists the files of a chat whose prompt has too many to list
(`chat/files.py:build_session_files_prompt`)."""

from collections.abc import Sequence
from fnmatch import fnmatchcase
from typing import Final
from uuid import UUID

from onyx.agents.tools import ToolInvocation
from onyx.file_store.models import SessionFile, SessionFileSource
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.tools.constants import (
    CHAT_FILES_NAMESPACE,
    CHAT_FILES_NAMESPACE_DESCRIPTION,
    LIST_FILES_TOOL_NAME,
)
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    CodeModeFunctionName,
    CodeModeResultKind,
    CodeModeResultSpec,
    CustomToolCallSummary,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.list_files.models import (
    ListFilesArguments,
)

_SOURCE_ORDER: Final = list(SessionFileSource)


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
    # A chat gets this tool once its files no longer fit in the prompt.
    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_function_name = CodeModeFunctionName(
        name=LIST_FILES_TOOL_NAME,
        namespace=CHAT_FILES_NAMESPACE,
        namespace_description=CHAT_FILES_NAMESPACE_DESCRIPTION,
        qualified_name=LIST_FILES_TOOL_NAME,
    )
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
