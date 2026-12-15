"""The memory operations and the functions that run them: the model lists,
reads and changes the user's memory files. Claude models get one function for
each operation (this module); OpenAI models get `bio` (bio_tool.py)."""

import re
from collections import Counter
from collections.abc import Mapping
from typing import ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError
from typing_extensions import override

from onyx.agents.tools import ToolExecutionMode, ToolInvocation
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.memory import (
    MAX_MEMORY_FILES,
    MEMORY_INDEX_PATH,
    edit_memory,
    get_memory_file,
    list_memory_files,
    memory_char_limit,
    memory_version,
)
from onyx.llm.cancellation import check_cancelled
from onyx.llm.interfaces import LLM
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.prompts.tool_prompts import (
    MEMORY_APPEND_DESCRIPTION,
    MEMORY_DELETE_DESCRIPTION,
    MEMORY_LIST_DESCRIPTION,
    MEMORY_NAMESPACE_DESCRIPTION,
    MEMORY_READ_DESCRIPTION,
    MEMORY_STR_REPLACE_DESCRIPTION,
    MEMORY_WRITE_DESCRIPTION,
)
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    CodeModeResultKind,
    CodeModeResultSpec,
    MemoryFileInfo,
    MemoryFiles,
    MemoryFileText,
    MemoryListing,
    MemoryRequest,
    MemoryResult,
    MemorySaved,
    MemoryStepCommand,
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolArguments,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.memory.shapes import (
    MemoryAppendArguments,
    MemoryDeleteArguments,
    MemoryListArguments,
    MemoryReadArguments,
    MemoryStrReplaceArguments,
    MemoryWriteArguments,
)
from shared_configs.contextvars import get_current_incognito_record_mode

_PATH = re.compile(
    r"[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*){0,2}\.md"
)
MAX_MEMORY_PATH_CHARS = 120
# Chat-format markers that some models leak into tool arguments, with their
# reply after them; saved, they would load into every later chat.
_LEAKED_FORMAT = re.compile(r"】【|<\|[a-z_]+\|>|\ufffd")
# The `if_version` of a change that makes a file.
NEW_FILE_VERSION = "new"
# A refused change shows the file's text up to this size, else its version
# and an instruction to read it again.
MAX_CONFLICT_TEXT_CHARS = 9_000
MAX_MEMORY_LIST_ENTRIES = 50
MAX_PREVIEW_CHARS = 200

# Calls that remove memory entries wait for the user's approval.
MEMORY_REMOVE_APPROVAL = ToolApprovalScope(builtin_action="onyx:memory.remove")
# What a call that removes entries does: wait for the user ("ask"), run
# ("allow", a turn that runs without asking), or fail ("refuse", a turn with
# nobody to ask).
MemoryRemovals = Literal["ask", "allow", "refuse"]

NOBODY_TO_APPROVE_MESSAGE = (
    "Nobody can approve a memory removal in this chat, so nothing was removed. "
    "Tell the user to ask for it in a regular chat."
)
INCOGNITO_MESSAGE = (
    "This is an incognito chat, so memory cannot change. Tell the user nothing "
    "was saved."
)
READING_OFF_MESSAGE = (
    "The user turned off reading memories, so you cannot see them. You can "
    "still save new memories."
)


class MemoryToolError(Exception):
    """A request the model can fix. The message tells it how."""


class MemoryConflict(MemoryToolError):
    """A change refused because the file is not as the change expects. The
    model sees the file's current text and version with the message; the
    message alone, which logs may show, holds none of the text."""

    def __init__(self, message: str, current: str) -> None:
        super().__init__(message)
        self.current = current


def normalize_memory_path(path: str | None) -> str:
    if not path:
        raise MemoryToolError("Give a `path`, for example MEMORY.md.")
    normalized = path.strip().removeprefix("/")
    if (
        not _PATH.fullmatch(normalized)
        or ".." in normalized
        or len(normalized) > MAX_MEMORY_PATH_CHARS
    ):
        raise MemoryToolError(
            f"`{path}` is not a valid memory path. Use a Markdown path of at most "
            f"three levels and {MAX_MEMORY_PATH_CHARS} characters, such as "
            "MEMORY.md or projects/onyx.md."
        )
    return normalized


def _check_size(path: str, content: str) -> None:
    limit = memory_char_limit(path)
    if len(content) <= limit:
        return
    if path == MEMORY_INDEX_PATH:
        raise MemoryToolError(
            f"MEMORY.md would be {len(content):,} characters; the limit is "
            f"{limit:,}. Nothing was saved. Keep its entries: move older or "
            "detailed entries into a topic file (create it, then remove them "
            "from MEMORY.md and add one line about the file), or shorten wordy "
            "entries. Tell the user what you moved."
        )
    raise MemoryToolError(
        f"{path} would be {len(content):,} characters; the limit is {limit:,}. "
        "Nothing was saved. Keep its entries: move some into another topic file. "
        "Tell the user what you moved."
    )


def _check_clean(text: str | None) -> None:
    if text and _LEAKED_FORMAT.search(text):
        raise MemoryToolError(
            "The text has stray chat-format characters (such as 】【) and text "
            "after them. Nothing was saved. Send only the memory entry itself."
        )


def _touched_lines(text: str, start: int, length: int) -> list[str]:
    """The whole lines of `text` that the span from `start` covers or
    touches."""
    first = text.rfind("\n", 0, start) + 1
    end = text.find("\n", start + length)
    return text[first : len(text) if end == -1 else end].split("\n")


# (path, lines a replacement touched before, lines it touched after).
Replacement = tuple[str, list[str], list[str]]


def apply_memory_command(
    request: MemoryRequest,
    files: dict[str, str],
    replacements: list[Replacement],
) -> str:
    """Apply one change to `files`, a user's memory files by path, all or
    nothing, and return its file's path. A replacement adds its touched lines
    to `replacements`, so a rewritten line keeps the sources of the lines it
    replaced (`db/memory.py:MemoryEdit`). Raises MemoryToolError. It checks
    no version: see `check_memory_change`."""
    path = normalize_memory_path(request.path)
    current = files.get(path)
    if request.command == "delete":
        if current is None:
            raise MemoryToolError(f"{path} does not exist.")
        del files[path]
        return path

    _check_clean(request.content)
    _check_clean(request.new_str)
    replacement: Replacement | None = None
    if request.command == "create":
        if current is not None:
            raise MemoryToolError(
                f"{path} already exists. Change it with str_replace, or add to it."
            )
        new = (request.content or "").strip("\n")
    elif request.command == "write":
        new = (request.content or "").strip("\n")
        if not new.strip():
            raise MemoryToolError(
                "Give the file's full `content`; empty content is rejected."
            )
    elif request.command == "append":
        addition = (request.content or "").strip("\n")
        if not addition.strip():
            raise MemoryToolError("Give the `content` to append.")
        new = f"{current.rstrip(chr(10))}\n{addition}" if current else addition
    else:
        if current is None:
            raise MemoryToolError(f"{path} does not exist.")
        old_str, new_str = request.old_str or "", request.new_str or ""
        if not old_str:
            raise MemoryToolError("Give the `old_str` to replace.")
        count = current.count(old_str)
        if count != 1:
            raise MemoryConflict(
                f"`old_str` appears {count} times in {path}; it must appear "
                "exactly once. Copy the text exactly from the file.",
                current,
            )
        # Removing a whole line removes its line break too: the one after
        # it, or before it for the last line.
        if not new_str:
            if current.startswith(f"{old_str}\n") or f"\n{old_str}\n" in current:
                old_str = f"{old_str}\n"
            elif current.endswith(f"\n{old_str}"):
                old_str = f"\n{old_str}"
        start = current.index(old_str)
        new = current[:start] + new_str + current[start + len(old_str) :]
        replacement = (
            path,
            _touched_lines(current, start, len(old_str)),
            _touched_lines(new, start, len(new_str)),
        )

    _check_size(path, new)
    if current is None and len(files) >= MAX_MEMORY_FILES:
        raise MemoryToolError(
            f"The user has {MAX_MEMORY_FILES} memory files, the limit. "
            "Add to an existing file or delete one first."
        )
    files[path] = new
    if replacement is not None:
        replacements.append(replacement)
    return path


def entry_changes(before: str | None, after: str | None) -> tuple[list[str], list[str]]:
    """The entry lines that a change from `before` to `after` removes, and
    the ones it adds. It removes entries when it adds fewer than it removes:
    a one-for-one change, such as an update, removes none."""
    old = Counter(line for line in (before or "").splitlines() if line.strip())
    new = Counter(line for line in (after or "").splitlines() if line.strip())
    return list((old - new).elements()), list((new - old).elements())


_LIST_MARKER = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")


def card_entries(lines: list[str]) -> list[JsonValue]:
    """Entry lines as an approval card shows them: without their list
    marker, such as `- `. The stored lines keep it."""
    return [_LIST_MARKER.sub("", line, count=1) for line in lines]


def check_memory_change(
    request: MemoryRequest, path: str, current: str | None, can_read: bool
) -> None:
    """Refuse a change that is not made against the file's current text, so
    no chat, agent or dream overwrites a change it has not seen. With reading
    off, the model sees no file, so it can only add: make a file or append to
    one. Raises MemoryToolError."""
    if not can_read:
        if current is None or request.command == "append":
            return
        raise MemoryToolError(
            f"The user turned off reading memories, so you cannot see {path} "
            "and can only add new entries to it. Nothing was saved."
        )
    version = request.if_version
    if version is None:
        return
    if version == NEW_FILE_VERSION:
        if current is not None:
            raise MemoryConflict(f"{path} already exists.", current)
        return
    if current is None:
        raise MemoryToolError(
            f"{path} does not exist. To make it, pass if_version {NEW_FILE_VERSION}."
        )
    if memory_version(current) != version:
        raise MemoryConflict(
            f"{path} changed: version {version} is not its current version.",
            current,
        )


def change_memory(
    request: MemoryRequest,
    user_id: UUID,
    chat_session_id: UUID | None,
    *,
    can_read: bool,
    may_remove: bool,
) -> MemorySaved:
    """Make one change under the user's memory write lock. Raises
    MemoryToolError."""
    path = normalize_memory_path(request.path)
    with edit_memory(user_id, chat_session_id) as edit:
        current = edit.files.get(path)
        check_memory_change(request, path, current, can_read)
        apply_memory_command(request, edit.files, edit.replacements)
        new = edit.files.get(path)
        removed, added = entry_changes(current, new)
        if not may_remove and len(added) < len(removed):
            raise MemoryToolError(NOBODY_TO_APPROVE_MESSAGE)
        check_cancelled()
    return MemorySaved(path=path, version=None if new is None else memory_version(new))


def memory_error_result(error: MemoryToolError) -> ToolResult:
    """The model's result of a refused change. A conflict shows the file's
    current version, and its text when it is short enough."""
    if not isinstance(error, MemoryConflict):
        return ToolResult(content=f"Error: {error}", is_error=True)
    current = error.current
    version = memory_version(current)
    if len(current) > MAX_CONFLICT_TEXT_CHARS:
        tail = (
            f"Its current version is {version}. It has {len(current):,} "
            "characters, so read it again with memory_read, then make your "
            "change against it."
        )
    else:
        tail = (
            f"Its current version is {version}, and its current text is below. "
            f"Make your change against it.\n\n{current or '(empty file)'}"
        )
    return ToolResult(
        content=f"Error: {error} Nothing was saved. {tail}", is_error=True
    )


class MemoryTool(Tool):
    """What the memory functions share. Each function is its own tool; all of
    them share this class's built-in tool row. They run one at a time, so a
    program's read and its write never race."""

    rank = ToolRank.MEMORY
    DISPLAY_NAME = "Memory"
    NAME: ClassVar[str]
    DESCRIPTION: ClassVar[str]
    ARGUMENTS: ClassVar[type[BaseModel]]
    # OpenAI strict mode, for the OpenAI family's function.
    STRICT: ClassVar[bool] = False
    # The function can remove entries, so a turn that asks gates it.
    REMOVES: ClassVar[bool] = False
    # The command of the memory step that a call shows.
    STEP_COMMAND: ClassVar[MemoryStepCommand]
    sequence_group = "memory"

    def __init__(
        self,
        tool_id: int,
        user_id: UUID,
        chat_session_id: UUID | None,
        removals: MemoryRemovals,
        can_read: bool,
        llm: LLM,
    ) -> None:
        """`can_read` is the user's read-memories setting. `llm` is the
        chat's model, which `bio` plans its changes with, so the plan counts
        toward the chat's usage."""
        self._id = tool_id
        self._llm = llm
        self._user_id = user_id
        self._chat_session_id = chat_session_id
        self._removals = removals
        self._can_read = can_read
        self.approval = (
            MEMORY_REMOVE_APPROVAL if self.REMOVES and removals == "ask" else None
        )

    @property
    @override
    def execution_mode(self) -> ToolExecutionMode:
        return ToolExecutionMode.SEQUENTIAL

    @property
    def id(self) -> int:
        return self._id

    @property
    def code_mode_exposure(self) -> CodeModeExposure:
        return CodeModeExposure.IMMEDIATE

    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return CodeModeResultSpec(
            kind=CodeModeResultKind.JSON_OBJECT, model=MemorySaved
        )

    @property
    def name(self) -> str:
        return self.NAME

    @property
    def description(self) -> str:
        return self.DESCRIPTION

    @property
    def display_name(self) -> str:
        return self.DISPLAY_NAME

    @override
    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self.ARGUMENTS, strict=self.STRICT
        )

    @classmethod
    def step(
        cls, arguments: Mapping[str, JsonValue]
    ) -> tuple[MemoryStepCommand, str | None]:
        """The step of a streamed or saved call: its command, and the file it
        reads or changes."""
        return cls.STEP_COMMAND, _step_path(arguments.get("path"))


class MemoryListTool(MemoryTool):
    rank = ToolRank.MEMORY_LIST
    STEP_COMMAND = "list"
    NAME = "memory_list"
    DESCRIPTION = MEMORY_LIST_DESCRIPTION
    ARGUMENTS = MemoryListArguments

    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return CodeModeResultSpec(
            kind=CodeModeResultKind.JSON_OBJECT, model=MemoryListing
        )

    @override
    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(MemoryListArguments, invocation.arguments)
        if not self._can_read:
            return ToolResult(content=f"Error: {READING_OFF_MESSAGE}", is_error=True)
        prefix = (args.path_prefix or "").strip().strip("/")
        cursor = (args.cursor or "").strip().removeprefix("/")
        with get_session_with_current_tenant() as db_session:
            files = [
                file
                for file in list_memory_files(self._user_id, db_session)
                if (not prefix or file.path.startswith(f"{prefix}/"))
                and file.path > cursor
            ]
        page = files[:MAX_MEMORY_LIST_ENTRIES]
        entries: list[MemoryFileInfo] = []
        for file in page:
            preview = None
            if args.include_preview:
                body = file.memory_text
                # A frontmatter block opens and closes with a `---` line.
                if body.startswith("---\n") and (end := body.find("\n---", 3)) != -1:
                    frontmatter, body = body[4:end], body[end + 4 :]
                    preview = next(
                        (
                            line.removeprefix("description:").strip().strip("\"'")
                            for line in frontmatter.splitlines()
                            if line.startswith("description:")
                        ),
                        None,
                    )
                preview = (
                    preview
                    or next(
                        (line.strip() for line in body.splitlines() if line.strip()), ""
                    )
                )[:MAX_PREVIEW_CHARS]
            entries.append(
                MemoryFileInfo(
                    path=f"/{file.path}",
                    size=len(file.memory_text),
                    updated_at=file.updated_at.isoformat(),
                    preview=preview,
                )
            )
        listing = MemoryListing(
            files=entries,
            next_cursor=f"/{page[-1].path}" if len(files) > len(page) else None,
        )
        return ToolResult(
            content=listing.model_dump_json(exclude_none=True),
            details=MemoryResult(command="list", path=None),
        )


class MemoryReadTool(MemoryTool):
    rank = ToolRank.MEMORY_READ
    STEP_COMMAND = "read"
    NAME = "memory_read"
    DESCRIPTION = MEMORY_READ_DESCRIPTION
    ARGUMENTS = MemoryReadArguments

    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return CodeModeResultSpec(
            kind=CodeModeResultKind.JSON_OBJECT, model=MemoryFiles
        )

    @override
    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(MemoryReadArguments, invocation.arguments)
        if not self._can_read:
            return ToolResult(content=f"Error: {READING_OFF_MESSAGE}", is_error=True)
        paths = [args.path] if isinstance(args.path, str) else args.path
        texts: list[MemoryFileText] = []
        with get_session_with_current_tenant() as db_session:
            for asked in paths:
                try:
                    path = normalize_memory_path(asked)
                except MemoryToolError as error:
                    texts.append(MemoryFileText(path=asked, error=str(error)))
                    continue
                file = get_memory_file(self._user_id, path, db_session)
                texts.append(
                    MemoryFileText(
                        path=f"/{path}",
                        error=f"/{path} does not exist. memory_list lists the files.",
                    )
                    if file is None
                    else MemoryFileText(
                        path=f"/{path}",
                        content=file.memory_text,
                        version=memory_version(file.memory_text),
                        updated_at=file.updated_at.isoformat(),
                    )
                )
        read = [text.path.removeprefix("/") for text in texts if text.error is None]
        return ToolResult(
            content=MemoryFiles(files=texts).model_dump_json(exclude_none=True),
            details=MemoryResult(
                command="read", path=read[0] if len(read) == 1 else None
            ),
        )


class MemoryChangeTool(MemoryTool):
    """A function that changes one memory file against a version token."""

    ARGUMENTS: ClassVar[type[ToolArguments[MemoryRequest]]]

    @override
    def approval_details(
        self, arguments: dict[str, JsonValue]
    ) -> ToolApprovalDetails | None:
        """A card for a change that removes entries, with the exact entries.
        A change made against another version than the file's current one
        fails when it runs, so it asks nothing."""
        if not self._can_read:
            return None
        try:
            request = parse_tool_arguments(self.ARGUMENTS, arguments).request()
            path = normalize_memory_path(request.path)
        except (ToolCallException, MemoryToolError):
            return None
        with get_session_with_current_tenant() as db_session:
            file = get_memory_file(self._user_id, path, db_session)
        if file is None or request.if_version != memory_version(file.memory_text):
            return None
        files = {path: file.memory_text}
        try:
            apply_memory_command(request, files, [])
        except MemoryToolError:
            return None
        removed, added = entry_changes(file.memory_text, files.get(path))
        if len(added) >= len(removed):
            return None
        payload: dict[str, JsonValue] = (
            {"delete file": path, "remove": card_entries(removed)}
            if request.command == "delete"
            else {"file": path, "remove": card_entries(removed)}
        )
        if added:
            payload["replace with"] = card_entries(added)
        return ToolApprovalDetails(display_name="Remove from memory", payload=payload)

    @override
    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        request = parse_tool_arguments(self.ARGUMENTS, invocation.arguments).request()
        if get_current_incognito_record_mode() is not None:
            return ToolResult(content=f"Error: {INCOGNITO_MESSAGE}", is_error=True)
        try:
            saved = change_memory(
                request,
                self._user_id,
                self._chat_session_id,
                can_read=self._can_read,
                may_remove=self._removals != "refuse",
            )
        except MemoryToolError as error:
            return memory_error_result(error)
        return ToolResult(
            content=saved.model_copy(
                update={"path": f"/{saved.path}"}
            ).model_dump_json(),
            details=MemoryResult(command=request.command, path=saved.path),
        )


class MemoryWriteTool(MemoryChangeTool):
    rank = ToolRank.MEMORY_WRITE
    STEP_COMMAND = "write"
    NAME = "memory_write"
    DESCRIPTION = MEMORY_WRITE_DESCRIPTION
    ARGUMENTS = MemoryWriteArguments
    REMOVES = True


class MemoryStrReplaceTool(MemoryChangeTool):
    rank = ToolRank.MEMORY_STR_REPLACE
    STEP_COMMAND = "str_replace"
    NAME = "memory_str_replace"
    DESCRIPTION = MEMORY_STR_REPLACE_DESCRIPTION
    ARGUMENTS = MemoryStrReplaceArguments
    REMOVES = True


class MemoryAppendTool(MemoryChangeTool):
    rank = ToolRank.MEMORY_APPEND
    STEP_COMMAND = "append"
    NAME = "memory_append"
    DESCRIPTION = MEMORY_APPEND_DESCRIPTION
    ARGUMENTS = MemoryAppendArguments


class MemoryDeleteTool(MemoryChangeTool):
    rank = ToolRank.MEMORY_DELETE
    STEP_COMMAND = "delete"
    NAME = "memory_delete"
    DESCRIPTION = MEMORY_DELETE_DESCRIPTION
    ARGUMENTS = MemoryDeleteArguments
    REMOVES = True
    code_mode_namespace = "memory"
    code_mode_namespace_description = MEMORY_NAMESPACE_DESCRIPTION

    @property
    def code_mode_exposure(self) -> CodeModeExposure:
        return CodeModeExposure.DEFERRED


CLAUDE_MEMORY_TOOLS: tuple[type[MemoryTool], ...] = (
    MemoryListTool,
    MemoryReadTool,
    MemoryWriteTool,
    MemoryStrReplaceTool,
    MemoryAppendTool,
    MemoryDeleteTool,
)

# The single memory tool that saved chats hold, in either shape.
MEMORY_COMMAND_TOOL_NAME = "memory"
_SAVED_MEMORY_COMMAND: TypeAdapter[
    Literal["view", "create", "str_replace", "append", "insert", "delete", "rename"]
] = TypeAdapter(
    Literal["view", "create", "str_replace", "append", "insert", "delete", "rename"]
)


def memory_step(
    arguments: Mapping[str, JsonValue],
) -> tuple[MemoryStepCommand, str | None] | None:
    """The step of a saved call of the single `memory` tool: the command in
    `command` and the file it reads or makes, with paths under /memories in
    Claude's shape and a rename's file in `new_path`. None for an unknown
    command."""
    try:
        command: MemoryStepCommand = _SAVED_MEMORY_COMMAND.validate_python(
            arguments.get("command")
        )
    except ValidationError:
        return None
    path = arguments.get("new_path" if command == "rename" else "path")
    if not isinstance(path, str):
        return command, None
    path = path.strip().strip("/")
    return command, _step_path(
        "" if path == "memories" else path.removeprefix("memories/")
    )


def _step_path(path: JsonValue) -> str | None:
    """The file of a step: the call's path, normalized where valid."""
    if not isinstance(path, str) or not path:
        return None
    try:
        return normalize_memory_path(path)
    except MemoryToolError:
        return path
