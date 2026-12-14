"""The memory tool: the model reads and edits the user's memory files."""

import re
from collections.abc import Mapping, Sequence
from typing import Literal
from uuid import UUID

from pydantic import JsonValue, TypeAdapter, ValidationError
from typing_extensions import override

from onyx.agents.tools import ToolExecutionMode, ToolInvocation
from onyx.db.approval_request import approved_card_in_chat
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.memory import (
    MAX_MEMORY_FILES,
    MEMORY_INDEX_PATH,
    MemoryEdit,
    edit_memory,
    get_memory_file,
    list_memory_files,
    memory_char_limit,
    memory_hash,
)
from onyx.llm.cancellation import check_cancelled
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import Message, ToolDefinition, ToolResult, ToolResultMessage
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    MemoryCommand,
    MemoryRequest,
    MemoryResult,
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.memory.shapes import (
    MEMORY_SHAPES,
    MEMORY_TOOL_NAME,
    MemoryShape,
)
from shared_configs.contextvars import get_current_incognito_record_mode

_PATH = re.compile(
    r"[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*){0,2}\.md"
)
MAX_MEMORY_PATH_CHARS = 120
_MEMORY_COMMAND: TypeAdapter[MemoryCommand] = TypeAdapter(MemoryCommand)
# Chat-format markers that some models leak into tool arguments, with their
# reply after them; saved, they would load into every later chat.
_LEAKED_FORMAT = re.compile(r"】【|<\|[a-z_]+\|>|\ufffd")

# Calls that remove memory entries wait for the user's approval.
MEMORY_REMOVE_APPROVAL = ToolApprovalScope(builtin_action="onyx:memory.remove")
# What a call that removes entries does: wait for the user ("ask"), run
# ("allow", a turn that runs without asking), or fail ("refuse", a turn with
# nobody to ask).
MemoryRemovals = Literal["ask", "allow", "refuse"]


class MemoryToolError(Exception):
    """A request the model can fix. The message tells it how."""


def is_memory_root(path: str | None) -> bool:
    """True for no path or the memory folder itself, such as /memories."""
    return (path or "").strip().strip("/") in ("", "memories")


def normalize_memory_path(path: str | None) -> str:
    if not path:
        raise MemoryToolError("Give a `path`, for example MEMORY.md.")
    normalized = path.strip().removeprefix("/").removeprefix("memories/")
    if (
        not _PATH.fullmatch(normalized)
        or ".." in normalized
        or len(normalized) > MAX_MEMORY_PATH_CHARS
    ):
        raise MemoryToolError(
            f"`{path}` is not a valid memory path. Use a relative Markdown path "
            f"of at most three levels and {MAX_MEMORY_PATH_CHARS} characters, "
            "such as MEMORY.md or projects/onyx.md."
        )
    return normalized


def _check_size(path: str, content: str) -> None:
    limit = memory_char_limit(path)
    if len(content) <= limit:
        return
    if path == MEMORY_INDEX_PATH:
        raise MemoryToolError(
            f"MEMORY.md would be {len(content):,} characters; the limit is "
            f"{limit:,}. Nothing was saved. Do not delete entries to make room. "
            "Move older or detailed entries into a topic file (create it, then "
            "remove them from MEMORY.md and add one line about the file), or "
            "shorten wordy entries. Tell the user what you moved."
        )
    raise MemoryToolError(
        f"{path} would be {len(content):,} characters; the limit is {limit:,}. "
        "Nothing was saved. Do not delete entries to make room: move some into "
        "another topic file. Tell the user what you moved."
    )


def _check_clean(text: str | None) -> None:
    if text and _LEAKED_FORMAT.search(text):
        raise MemoryToolError(
            "The text has stray chat-format characters (such as 】【) and text "
            "after them. Nothing was saved. Send only the memory entry itself."
        )


def _entry_lines(text: str | None) -> list[str]:
    return [line for line in (text or "").splitlines() if line.strip()]


def removes_entries(args: MemoryRequest) -> bool:
    """True when the call deletes a file or leaves fewer entries than it
    replaces. A one-for-one change, such as an update, removes none."""
    if args.command == "delete":
        return True
    return args.command == "str_replace" and len(_entry_lines(args.new_str)) < len(
        _entry_lines(args.old_str)
    )


def _listing(user_id: UUID) -> str:
    with get_session_with_current_tenant() as db_session:
        files = list_memory_files(user_id, db_session)
        if not files:
            return "The user has no memory files yet."
        return "\n".join(
            f"{f.path} ({len(f.memory_text):,} chars, updated {f.updated_at:%Y-%m-%d})"
            for f in files
        )


def _numbered(text: str, first: int) -> str:
    return "\n".join(
        f"{number:6d}\t{line}"
        for number, line in enumerate(text.split("\n"), start=first)
    )


def _view_text(text: str, args: MemoryRequest) -> str:
    """The file's text as `view` shows it: the lines of `view_range`, with
    line numbers when the shape asks for them."""
    if not text:
        return "(empty file)"
    first = 1
    if args.view_range is not None:
        lines = text.split("\n")
        start, end = args.view_range
        if start < 1 or start > len(lines) or (end != -1 and end < start):
            raise MemoryToolError(
                f"The file has {len(lines)} lines. Give a `view_range` of "
                f"[start, end] with 1 <= start <= {len(lines)} and end >= start, "
                "or -1 to read to the end."
            )
        text = "\n".join(lines[start - 1 : None if end == -1 else end])
        first = start
    return _numbered(text, first) if args.line_numbers else text


def _rename(
    args: MemoryRequest, path: str, edit: MemoryEdit
) -> tuple[str, MemoryResult]:
    current = edit.files.get(path)
    if current is None:
        raise MemoryToolError(f"{path} does not exist.")
    if not args.new_path:
        raise MemoryToolError("Give the `new_path`.")
    new_path = normalize_memory_path(args.new_path)
    if new_path in edit.files or new_path in edit.hashes:
        raise MemoryToolError(
            f"{new_path} already exists. Nothing was renamed. Choose another path."
        )
    _check_size(new_path, current)
    edit.rename(path, new_path)
    return f"Renamed {path} to {new_path}.", MemoryResult(
        command="rename", path=new_path
    )


def _inserted(path: str, current: str | None, args: MemoryRequest) -> str:
    """The file after an insert."""
    if current is None:
        raise MemoryToolError(f"{path} does not exist. Make it with create.")
    addition = (args.content or "").strip("\n")
    if not addition.strip():
        raise MemoryToolError("Give the `insert_text` to insert.")
    lines = current.split("\n") if current else []
    line = args.insert_line
    if line is None or not 0 <= line <= len(lines):
        raise MemoryToolError(
            f"{path} has {len(lines)} lines. Give an `insert_line` from 0 "
            f"to {len(lines)}: 0 inserts at the top, {len(lines)} at the end."
        )
    return "\n".join([*lines[:line], addition, *lines[line:]])


def _touched_lines(text: str, start: int, length: int) -> list[str]:
    """The whole lines of `text` that the span from `start` covers or
    touches."""
    first = text.rfind("\n", 0, start) + 1
    end = text.find("\n", start + length)
    return text[first : len(text) if end == -1 else end].split("\n")


def apply_memory_command(
    args: MemoryRequest, edit: MemoryEdit
) -> tuple[str, MemoryResult]:
    """Apply a write command to a locked memory edit. Raises MemoryToolError."""
    if args.command == "rename" and not args.path:
        raise MemoryToolError("Give the `old_path` of the file to rename.")
    path = normalize_memory_path(args.path)
    if args.command == "rename":
        return _rename(args, path, edit)
    current = edit.files.get(path)
    if args.command == "delete":
        if current is None:
            raise MemoryToolError(f"{path} does not exist.")
        del edit.files[path]
        return f"Deleted {path}.", MemoryResult(command="delete", path=path)

    _check_clean(args.content)
    _check_clean(args.new_str)
    if args.command == "create":
        if current is not None:
            raise MemoryToolError(
                f"{path} already exists. Change it with str_replace, or add to it."
            )
        new = (args.content or "").strip("\n")
    elif args.command == "append":
        addition = (args.content or "").strip("\n")
        if not addition.strip():
            raise MemoryToolError("Give the `content` to append.")
        new = f"{current.rstrip(chr(10))}\n{addition}" if current else addition
    elif args.command == "insert":
        new = _inserted(path, current, args)
    elif args.command == "str_replace":
        if current is None:
            raise MemoryToolError(f"{path} does not exist.")
        old_str, new_str = args.old_str or "", args.new_str or ""
        if not old_str:
            raise MemoryToolError("Give the `old_str` to replace.")
        count = current.count(old_str)
        if count != 1:
            raise MemoryToolError(
                f"`old_str` appears {count} times in {path}; it must appear "
                "exactly once. View the file and copy the text exactly."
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
        edit.replacements.append(
            (
                path,
                _touched_lines(current, start, len(old_str)),
                _touched_lines(new, start, len(new_str)),
            )
        )
    else:
        raise MemoryToolError(f"`{args.command}` does not change memory.")

    _check_size(path, new)
    if current is None and len(edit.files) >= MAX_MEMORY_FILES:
        raise MemoryToolError(
            f"The user has {MAX_MEMORY_FILES} memory files, the limit. "
            "Add to an existing file or delete one first."
        )
    edit.files[path] = new
    return f"Saved {path}.", MemoryResult(command=args.command, path=path)


# The hashes of each file's texts that a chat's model has seen, by path; None
# means it saw that the file does not exist. A write passes when the file's
# current text is one the model has seen: the prompt can show an older
# MEMORY.md than a result later in the chat, and the model saw both.
SeenHashes = dict[str, set[str | None]]


class StaleMemoryError(MemoryToolError):
    """A write refused because the file changed after the model last saw it.
    The message shows the latest text, whose hash is `latest`."""

    def __init__(self, path: str, latest: str, message: str) -> None:
        super().__init__(message)
        self.path = path
        self.latest = latest


def _check_latest(
    args: MemoryRequest,
    path: str,
    edit: MemoryEdit,
    seen: SeenHashes,
    can_read: bool,
    approved: bool,
) -> None:
    """Refuse a write to a file that changed after the model last saw it, so
    no chat, agent or dream overwrites a change it has not seen. The refusal
    shows the latest text, so one retry succeeds. A removal the user approved
    skips the version check: the user saw the exact change, and `str_replace`
    still needs `old_str` in the current text. It also runs after a pause, in
    a rebuilt agent that no longer holds what the model read."""
    current = edit.hashes.get(path)
    if current is None:
        return
    # Before the version check: with reading off, the model's own appends
    # must not let it edit or delete text it cannot see.
    if not can_read:
        if args.command == "append":
            # Adds only; it cannot overwrite what the model has not seen.
            return
        raise MemoryToolError(
            f"The user turned off reading memories, so you cannot see {path} "
            "and can only append new entries to it. Nothing was saved."
        )
    if approved or current in seen.get(path, set()):
        return
    raise StaleMemoryError(
        path,
        current,
        f"{path} changed since you last read it, or you have not read it in "
        "this chat; another chat or the daily memory pass may have written "
        "it. Nothing was saved. Its latest text is below; make your change "
        f"against it.\n\n{edit.files.get(path) or '(empty file)'}",
    )


def run_memory_command(
    args: MemoryRequest,
    user_id: UUID,
    chat_session_id: UUID | None,
    seen: SeenHashes | None,
    can_read: bool = True,
    approved: bool = False,
    pending: SeenHashes | None = None,
) -> tuple[str, MemoryResult]:
    """The model's text and the step's details. Raises MemoryToolError.
    `seen` is updated with what the model reads and writes; None skips the
    latest-version check, for callers that hold no model view."""
    if args.command == "view" and is_memory_root(args.path):
        return _listing(user_id), MemoryResult(command="view", path=None)

    path = normalize_memory_path(args.path)
    if args.command == "view":
        with get_session_with_current_tenant() as db_session:
            existing = get_memory_file(user_id, path, db_session)
        if existing is None:
            raise MemoryToolError(
                f"{path} does not exist. Call view with no path to list files."
            )
        text = _view_text(existing.memory_text, args)
        file_hash = memory_hash(existing.memory_text)
        if seen is not None:
            seen.setdefault(path, set()).add(file_hash)
        return text, MemoryResult(command="view", path=path, hash=file_hash)

    with edit_memory(user_id, chat_session_id) as edit:
        if seen is not None:
            try:
                _check_latest(args, path, edit, seen, can_read, approved)
            except StaleMemoryError as stale:
                # The refusal shows the latest text. Without `pending` it counts
                # as seen at once; with it, from the model's next step.
                (seen if pending is None else pending).setdefault(
                    stale.path, set()
                ).add(stale.latest)
                raise
        text, details = apply_memory_command(args, edit)
        check_cancelled()
    if seen is not None:
        for changed, new_hash in edit.new_hashes.items():
            seen.setdefault(changed, set()).add(new_hash)
    if details.path is not None:
        details = details.model_copy(update={"hash": edit.new_hashes.get(details.path)})
    return text, details


def _read_history_hashes(messages: Sequence[Message], seen: SeenHashes) -> None:
    """Add the texts that earlier memory results in the model's view showed
    or wrote to `seen`. A result that compaction dropped is not in the view,
    so its text counts as unread."""
    for message in messages:
        if (
            not isinstance(message, ToolResultMessage)
            or message.tool_name != MEMORY_TOOL_NAME
            or message.is_error
            or not isinstance(message.details, MemoryResult)
        ):
            continue
        details = message.details
        if details.path is None:
            continue
        if details.command == "delete" or details.hash is not None:
            seen.setdefault(details.path, set()).add(details.hash)


class MemoryTool(Tool):
    rank = ToolRank.MEMORY
    NAME = MEMORY_TOOL_NAME
    DISPLAY_NAME = "Memory"

    def __init__(
        self,
        tool_id: int,
        user_id: UUID,
        chat_session_id: UUID | None,
        removals: MemoryRemovals,
        tool_family: ToolFamily,
    ) -> None:
        """`tool_family` selects the shape that the model sends
        (MEMORY_SHAPES)."""
        self.shape: MemoryShape = MEMORY_SHAPES[tool_family]
        self._id = tool_id
        self._user_id = user_id
        self._chat_session_id = chat_session_id
        self._removals = removals
        self.approval = MEMORY_REMOVE_APPROVAL if removals == "ask" else None

    @property
    @override
    def execution_mode(self) -> ToolExecutionMode:
        return ToolExecutionMode.SEQUENTIAL

    @property
    def id(self) -> int:
        return self._id

    @property
    def code_mode_exposure(self) -> CodeModeExposure:
        # Its own call, so each change shows as a memory step.
        return CodeModeExposure.DIRECT

    @property
    def name(self) -> str:
        return self.NAME

    @property
    def description(self) -> str:
        return self.shape.description

    @property
    def display_name(self) -> str:
        return self.DISPLAY_NAME

    @override
    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name,
            self.description,
            self.shape.arguments,
            strict=self.shape.strict,
        )

    @override
    def approval_details(
        self, arguments: dict[str, JsonValue]
    ) -> ToolApprovalDetails | None:
        try:
            args = parse_tool_arguments(self.shape.arguments, arguments).request()
        except ToolCallException:
            return None
        if not removes_entries(args):
            return None
        if args.command == "delete":
            payload: dict[str, JsonValue] = {"delete file": args.path}
            # The entries the user approves deleting; the delete runs only
            # while the file still holds exactly these.
            if entries := self._entries_of(args.path):
                payload["remove"] = entries
        else:
            payload = {"file": args.path, "remove": _entry_lines(args.old_str)}
            if replacement := _entry_lines(args.new_str):
                payload["replace with"] = replacement
        return ToolApprovalDetails(display_name="Remove from memory", payload=payload)

    def _entries_of(self, path: str | None) -> list[str]:
        try:
            normalized = normalize_memory_path(path)
        except MemoryToolError:
            return []
        with get_session_with_current_tenant() as db_session:
            existing = get_memory_file(self._user_id, normalized, db_session)
        return _entry_lines(existing.memory_text if existing else None)

    def _approved(self, args: MemoryRequest, invocation: ToolInvocation) -> bool:
        """Whether the user approved this removal as it would now run. A
        removed line must still match its text, so it cannot touch others;
        a delete must find the entries the user approved deleting, so a fact
        another chat added during the wait is not lost."""
        if self._removals != "ask" or not removes_entries(args):
            return False
        if args.command != "delete":
            return True
        if self._chat_session_id is None:
            return False
        with get_session_with_current_tenant() as db_session:
            card = approved_card_in_chat(
                db_session,
                self._chat_session_id,
                invocation.call_id,
                MEMORY_REMOVE_APPROVAL,
                invocation.approval_id,
            )
        approved = card.get("remove") if isinstance(card, dict) else None
        return approved == self._entries_of(args.path)

    @override
    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:
        args = parse_tool_arguments(
            self.shape.arguments, invocation.arguments
        ).request()
        if self._removals == "refuse" and removes_entries(args):
            return ToolResult(
                content="Error: nobody can approve a memory removal in this chat, "
                "so nothing was removed. Tell the user to ask for it in a regular "
                "chat.",
                is_error=True,
            )
        if args.command == "view" and not context.inject_memories_in_prompt:
            return ToolResult(
                content="Error: the user turned off reading memories, so you "
                "cannot view them. You can still save new memories.",
                is_error=True,
            )
        if args.command != "view" and get_current_incognito_record_mode() is not None:
            return ToolResult(
                content="Error: this is an incognito chat, so memory cannot change. "
                "Tell the user nothing was saved.",
                is_error=True,
            )
        memory_seen = context.memory_seen
        if not memory_seen.history_read:
            memory_seen.history_read = True
            _read_history_hashes(invocation.messages, memory_seen.by_path)
        step = len(invocation.messages)
        if step != memory_seen.pending_step:
            for pending_path, hashes in memory_seen.pending.items():
                memory_seen.by_path.setdefault(pending_path, set()).update(hashes)
            memory_seen.pending.clear()
            memory_seen.pending_step = step
        try:
            text, details = run_memory_command(
                args,
                self._user_id,
                self._chat_session_id,
                memory_seen.by_path,
                can_read=context.inject_memories_in_prompt,
                approved=self._approved(args, invocation),
                pending=memory_seen.pending,
            )
        except MemoryToolError as error:
            return ToolResult(content=f"Error: {error}", is_error=True)
        return ToolResult(content=text, details=details)


def memory_step(
    arguments: Mapping[str, JsonValue],
) -> tuple[MemoryCommand, str | None] | None:
    """The command of a saved or streamed call in either shape, and the file
    it reads or makes (a rename's `new_path`), normalized where valid; None
    for an unknown command."""
    try:
        command = _MEMORY_COMMAND.validate_python(arguments.get("command"))
    except ValidationError:
        return None
    path = arguments.get("new_path" if command == "rename" else "path")
    if not isinstance(path, str) or is_memory_root(path):
        return command, None
    try:
        return command, normalize_memory_path(path)
    except MemoryToolError:
        return command, path
