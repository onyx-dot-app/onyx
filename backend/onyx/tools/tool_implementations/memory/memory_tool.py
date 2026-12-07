"""The memory tool: the model reads and edits the user's memory files."""

import re
from typing import Literal
from uuid import UUID

from pydantic import JsonValue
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
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.prompts.tool_prompts import MEMORY_DESCRIPTION
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    MemoryArguments,
    MemoryResult,
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from shared_configs.contextvars import get_current_incognito_record_mode

_PATH = re.compile(
    r"[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*){0,2}\.md"
)
MAX_MEMORY_PATH_CHARS = 120
# Chat-format markers that some models leak into tool arguments, with their
# reply after them; saved, they would load into every later chat.
_LEAKED_FORMAT = re.compile(r"】【|<\|[a-z_]+\|>|\ufffd")

# Calls that remove memory entries wait for the user's approval.
MEMORY_REMOVE_APPROVAL = ToolApprovalScope(
    integration_id=None, action_id="onyx:memory.remove"
)
# What a call that removes entries does: wait for the user ("ask"), run
# ("allow", a turn that runs without asking), or fail ("refuse", a turn with
# nobody to ask).
MemoryRemovals = Literal["ask", "allow", "refuse"]


class MemoryToolError(Exception):
    """A request the model can fix. The message tells it how."""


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


def removes_entries(args: MemoryArguments) -> bool:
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


def apply_memory_command(
    args: MemoryArguments, edit: MemoryEdit
) -> tuple[str, MemoryResult]:
    """Apply a write command to a locked memory edit. Raises MemoryToolError."""
    path = normalize_memory_path(args.path)
    current = edit.files.get(path)
    if args.command == "delete":
        if current is None:
            raise MemoryToolError(f"{path} does not exist.")
        del edit.files[path]
        return f"Deleted {path}.", MemoryResult(
            command="delete", path=path, removed=current
        )

    _check_clean(args.content)
    _check_clean(args.new_str)
    if args.command == "create":
        if current is not None:
            raise MemoryToolError(
                f"{path} already exists. Use str_replace or append to change it."
            )
        new = (args.content or "").strip("\n")
        removed, added = None, new
    elif args.command == "append":
        addition = (args.content or "").strip("\n")
        if not addition.strip():
            raise MemoryToolError("Give the `content` to append.")
        new = f"{current.rstrip(chr(10))}\n{addition}" if current else addition
        removed, added = None, addition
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
        new = current.replace(old_str, new_str)
        edit.replacements.append((path, old_str, new_str))
        removed, added = args.old_str, new_str or None
    else:
        raise MemoryToolError(f"`{args.command}` does not change memory.")

    _check_size(path, new)
    if current is None and len(edit.files) >= MAX_MEMORY_FILES:
        raise MemoryToolError(
            f"The user has {MAX_MEMORY_FILES} memory files, the limit. "
            "Add to an existing file or delete one first."
        )
    edit.files[path] = new
    return f"Saved {path}.", MemoryResult(
        command=args.command, path=path, removed=removed, added=added
    )


# A hash of each file as a chat's model last saw it, by path; None means it
# saw that the file does not exist.
SeenHashes = dict[str, str | None]


class StaleMemoryError(MemoryToolError):
    """A write refused because the file changed after the model last saw it.
    The message shows the latest text, whose hash is `latest`."""

    def __init__(self, path: str, latest: str, message: str) -> None:
        super().__init__(message)
        self.path = path
        self.latest = latest


def _check_latest(
    args: MemoryArguments,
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
    if approved or (path in seen and seen[path] == current):
        return
    raise StaleMemoryError(
        path,
        current,
        f"{path} changed since you last read it, or you have not read it in "
        "this chat; another chat or a nightly memory pass may have written "
        "it. Nothing was saved. Its latest text is below; make your change "
        f"against it.\n\n{edit.files.get(path) or '(empty file)'}",
    )


def run_memory_command(
    args: MemoryArguments,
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
    if args.command == "view" and not args.path:
        return _listing(user_id), MemoryResult(command="view", path=None)

    path = normalize_memory_path(args.path)
    if args.command == "view":
        with get_session_with_current_tenant() as db_session:
            existing = get_memory_file(user_id, path, db_session)
        if existing is None:
            raise MemoryToolError(
                f"{path} does not exist. Call view with no path to list files."
            )
        if seen is not None:
            seen[path] = memory_hash(existing.memory_text)
        return existing.memory_text or "(empty file)", MemoryResult(
            command="view", path=path
        )

    with edit_memory(user_id, chat_session_id) as edit:
        if seen is not None:
            try:
                _check_latest(args, path, edit, seen, can_read, approved)
            except StaleMemoryError as stale:
                # The refusal shows the latest text. Without `pending` it counts
                # as seen at once; with it, from the model's next step.
                (seen if pending is None else pending)[stale.path] = stale.latest
                raise
        text, details = apply_memory_command(args, edit)
        check_cancelled()
    if seen is not None:
        seen.update(edit.new_hashes)
    return text, details


class MemoryTool(Tool):
    rank = ToolRank.MEMORY
    NAME = "memory"
    DISPLAY_NAME = "Memory"
    DESCRIPTION = MEMORY_DESCRIPTION

    def __init__(
        self,
        tool_id: int,
        user_id: UUID,
        chat_session_id: UUID | None,
        removals: MemoryRemovals,
    ) -> None:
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
        # Its own call, so each change shows as a memory step with its diff.
        return CodeModeExposure.DIRECT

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
            self.name, self.description, MemoryArguments, strict=True
        )

    @override
    def approval_details(
        self, arguments: dict[str, JsonValue]
    ) -> ToolApprovalDetails | None:
        try:
            args = parse_tool_arguments(MemoryArguments, arguments)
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

    def _approved(self, args: MemoryArguments, call_id: str) -> bool:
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
                call_id,
                MEMORY_REMOVE_APPROVAL.action_id,
            )
        approved = card.get("remove") if isinstance(card, dict) else None
        return approved == self._entries_of(args.path)

    @override
    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:
        args = parse_tool_arguments(MemoryArguments, invocation.arguments)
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
        step = len(invocation.messages)
        if step != memory_seen.pending_step:
            memory_seen.by_path.update(memory_seen.pending)
            memory_seen.pending.clear()
            memory_seen.pending_step = step
        try:
            text, details = run_memory_command(
                args,
                self._user_id,
                self._chat_session_id,
                memory_seen.by_path,
                can_read=context.inject_memories_in_prompt,
                approved=self._approved(args, invocation.call_id),
                pending=memory_seen.pending,
            )
        except MemoryToolError as error:
            return ToolResult(content=f"Error: {error}", is_error=True)
        return ToolResult(content=text, details=details)
