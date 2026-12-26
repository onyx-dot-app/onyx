"""Dreaming: a daily pass that reads a user's chats from the last day next
to their memory files. As in Devin, it adds the lasting facts the chats
missed, updates entries that time or a newer chat made wrong, merges
duplicates and removes stale or transient entries, so memory does not only
grow. Each change goes
through the memory functions' own write path, so the size limits, path rules
and other checks apply."""

import re
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from functools import cache
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import ValidationError

from onyx.configs.constants import MessageType
from onyx.db.chat_search import OwnChatMessage, recent_chat_messages
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.memory import (
    MEMORY_INDEX_PATH,
    MemoryEdit,
    edit_memory,
    entry_lines,
    list_memory_files,
    list_memory_line_sources,
    memory_hash,
)
from onyx.db.models import Memory
from onyx.llm.interfaces import LLM, GenerationContext
from onyx.llm.models import (
    GenerationOptions,
    GenerationRequest,
    ReasoningEffort,
    SystemMessage,
    UserMessage,
)
from onyx.llm.utils import check_number_of_tokens
from onyx.prompts.memory_dreaming import DREAMING_SYSTEM_PROMPT, DREAMING_USER_PROMPT
from onyx.secondary_llm_flows.models import DreamCommand, DreamPlan, DreamResult
from onyx.tools.models import MemoryRequest
from onyx.tools.tool_implementations.memory.memory_tool import (
    MemoryToolError,
    apply_memory_command,
    normalize_memory_path,
)
from onyx.tracing.flows import LLMFlow
from onyx.tracing.framework.create import ensure_trace
from onyx.tracing.framework.traces import TraceContentMode
from onyx.utils.logger import setup_logger
from onyx.utils.text_processing import parse_llm_json_response
from shared_configs.contextvars import CURRENT_USER_ID_CONTEXTVAR

if TYPE_CHECKING:
    import tiktoken

logger = setup_logger()

# A little over a day, so a late run still covers the whole day.
DREAM_WINDOW = timedelta(hours=25)
MAX_DREAM_OPERATIONS = 15
# MEMORY.md is loaded into every chat, so one dream adds few entries to it.
MAX_INDEX_APPENDS = 3
# What the model reads: whole user messages up to a size, the start of each
# assistant reply, and the newest chats when the day is larger than that.
MAX_USER_MESSAGE_CHARS = 2_000
MAX_ASSISTANT_MESSAGE_CHARS = 600
MAX_CHAT_CHARS = 60_000
# The newest messages the dream loads; the prompt keeps the newest that fit
# MAX_CHAT_CHARS.
MAX_CHAT_MESSAGES = 1_000
# MEMORY.md always, then the most recently updated topic files up to this
# size; the rest are listed by path.
MAX_MEMORY_CHARS = 40_000
# Room left in the model's input for the plan it writes back.
DREAM_OUTPUT_TOKENS = 4_000
DREAM_LLM_TIMEOUT_S = 180
# The share of the model's room the dream fills, since its counts use cl100k.
TOKENIZER_MARGIN = 0.8


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + " …"


@cache
def _encoding() -> "tiktoken.Encoding":
    import tiktoken

    return tiktoken.get_encoding("cl100k_base")


def _tokens(text: str) -> int:
    # A user's text can hold a model's special tokens; count them as text.
    return check_number_of_tokens(
        text, lambda t: _encoding().encode(t, disallowed_special=())
    )


def room_tokens(llm: LLM, *instructions: str) -> int:
    """Tokens of a planner's input that fit the model's input next to
    `instructions` and the plan it writes back. A small model gets less."""
    used = sum(_tokens(text) for text in instructions)
    room = llm.config.max_input_tokens - DREAM_OUTPUT_TOKENS - used
    # cl100k counts for every model; another tokenizer can count more.
    return max(0, int(room * TOKENIZER_MARGIN))


def _chat_numbers(messages: list[OwnChatMessage]) -> dict[UUID, int]:
    """Each chat's number in the prompt, from 1 in order of first message."""
    numbers: dict[UUID, int] = {}
    for message in messages:
        numbers.setdefault(message.chat_session_id, len(numbers) + 1)
    return numbers


def _chats_text(
    messages: list[OwnChatMessage], max_chars: int, max_tokens: int
) -> tuple[str, bool]:
    """The day's chats, newest kept when they are over `max_chars` or
    `max_tokens`. A chat that runs past midnight starts a new dated block, so
    each message keeps its day. Also whether a user message fits."""
    # Each block with the dated header of its chat.
    blocks: list[tuple[str, str]] = []
    user_blocks: set[int] = set()
    header = ""
    current: tuple[UUID, str] | None = None
    numbers = _chat_numbers(messages)
    for message in messages:
        day = f"{message.sent_at:%Y-%m-%d}"
        if (message.chat_session_id, day) != current:
            current = (message.chat_session_id, day)
            title = message.chat_title or "Untitled chat"
            number = numbers[message.chat_session_id]
            header = f'\n## Chat {number}: "{title}" ({day})'
            blocks.append((header, header))
        if message.message_type == MessageType.USER:
            text = f"user: {_clip(message.text, MAX_USER_MESSAGE_CHARS)}"
            user_blocks.add(len(blocks))
        else:
            text = f"assistant: {_clip(message.text, MAX_ASSISTANT_MESSAGE_CHARS)}"
        blocks.append((text, header))
    kept: list[str] = []
    chars = tokens = 0
    has_user = False
    for index, (block, block_header) in reversed(list(enumerate(blocks))):
        # The oldest kept message keeps its header, so it keeps its day.
        cost = block if block == block_header else f"{block_header}\n{block}"
        if chars + len(cost) + 1 > max_chars or tokens + _tokens(cost) + 1 > max_tokens:
            if kept and kept[-1] != block_header and block != block_header:
                kept.append(block_header)
            break
        chars += len(block) + 1
        tokens += _tokens(block) + 1
        kept.append(block)
        has_user = has_user or index in user_blocks
    return "\n".join(reversed(kept)).strip(), has_user


# The day an entry was saved, from its line sources. The dream reads it to
# judge what is stale; the stored line has no date.
_ADDED_NOTE = re.compile(r" ⟨added \d{4}-\d{2}-\d{2}⟩$", re.MULTILINE)


def _with_added_dates(text: str, added: dict[str, datetime]) -> str:
    return "\n".join(
        f"{line} ⟨added {added[line]:%Y-%m-%d}⟩" if line in added else line
        for line in text.splitlines()
    )


def _without_added_notes(command: DreamCommand) -> DreamCommand:
    """`command` without the date notes the model copied from its input."""

    def clean(text: str | None) -> str | None:
        return None if text is None else _ADDED_NOTE.sub("", text)

    return command.model_copy(
        update={
            "content": clean(command.content),
            "old_str": clean(command.old_str),
            "new_str": clean(command.new_str),
        }
    )


_OTHER_FILES_HEADING = (
    "## Other topic files (not shown; add to them only by a new entry)"
)


def memory_prompt_text(
    files: Sequence[Memory], added: dict[str, dict[str, datetime]], max_tokens: int
) -> tuple[str, list[str]]:
    """The memory files that a planner reads, within `max_tokens` counted
    with the tokenizer and MAX_MEMORY_CHARS: MEMORY.md, then the most
    recently updated files, each entry with the day it was saved when
    `added` has it. The rest are listed by path, and returned with the
    text."""
    ordered = sorted(
        files,
        key=lambda f: (f.path != MEMORY_INDEX_PATH, -f.updated_at.timestamp()),
    )
    # Room for the list of files left out, as if every topic file were.
    room = max_tokens - _tokens(
        "\n".join(
            [_OTHER_FILES_HEADING]
            + [f"- {f.path}" for f in files if f.path != MEMORY_INDEX_PATH]
        )
    )
    shown: list[str] = []
    listed: list[str] = []
    chars = 0
    for f in ordered:
        block = (
            f"## {f.path}\n{_with_added_dates(f.memory_text, added.get(f.path, {}))}"
        )
        index = f.path == MEMORY_INDEX_PATH
        # The tokenizer runs only when the cheaper character check passes.
        tokens = (
            _tokens(block)
            if index or chars + len(block) <= MAX_MEMORY_CHARS
            else room + 1
        )
        if index or tokens <= room:
            shown.append(block)
            chars += len(block)
            room -= tokens
        else:
            listed.append(f.path)
    if listed:
        shown.append(
            f"{_OTHER_FILES_HEADING}\n" + "\n".join(f"- {path}" for path in listed)
        )
    return "\n\n".join(shown) or "(The user has no memory files yet.)", listed


def _without_duplicate_entries(text: str) -> str:
    """`text` with each repeat of an exact bullet line in one list removed.
    A str_replace cannot remove one copy of a line that appears twice. The
    same line in another list, under a heading or a label such as
    "Project B:", means something else."""
    seen: set[str] = set()
    kept: list[str] = []
    for line in text.splitlines():
        if not line.startswith("- "):
            if line.strip():
                seen = set()
        elif line in seen:
            continue
        seen.add(line)
        kept.append(line)
    return "\n".join(kept) + ("\n" if text.endswith("\n") else "")


def _entries(text: str | None) -> list[str] | None:
    """`text` as whole bullet entries, or None when any line is not one. A
    dream changes only entries, never headings or the index structure."""
    lines = (text or "").strip("\n").splitlines()
    return lines if lines and all(line.startswith("- ") for line in lines) else None


def _is_index(path: str | None) -> bool:
    try:
        return normalize_memory_path(path) == MEMORY_INDEX_PATH
    except MemoryToolError:
        return False


def _apply(
    command: DreamCommand, edit: MemoryEdit, read: dict[str, str | None]
) -> str | None:
    """Apply one command to the dream's locked edit; the reason it was
    skipped, or None. `apply_memory_command` applies it all or nothing."""
    try:
        path = normalize_memory_path(command.path)
    except MemoryToolError as error:
        return str(error)
    # The plan came from the files as the dream read them. A file that a chat
    # changed since then is left for the next dream.
    if edit.hashes.get(path) != read.get(path):
        return "the file changed after the dream read it"
    current = (edit.files.get(path) or "").splitlines()
    if command.command == "append":
        if _entries(command.content) is None:
            return "an append must add whole `- ` entries"
        try:
            apply_memory_command(command.request(), edit.files, edit.replacements)
        except MemoryToolError as error:
            return str(error)
        return None
    if command.command != "str_replace":
        return "a dream only appends and replaces entries"
    olds = _entries(command.old_str)
    if olds is None or any(line not in current for line in olds):
        return "`old_str` must be whole `- ` entries of the file"
    # The same entry under two headings or labels: the command cannot say
    # which one it means.
    if any(sum(part == line for part in current) > 1 for line in olds):
        return "an entry appears more than once in the file"
    new = command.new_str or ""
    if new and _entries(new) is None:
        return "`new_str` must be whole `- ` entries, or empty to remove"
    # A merge names entries anywhere in the file: the others go first, so a
    # file near its limit has room, then the first becomes `new_str`. All or
    # nothing, and each merged entry passes its chats to the new one.
    before, replaced = edit.files.get(path), len(edit.replacements)
    if before is None:
        return "`old_str` must be whole `- ` entries of the file"
    try:
        for line in olds[1:]:
            _replace_line(edit, path, line, "")
        _replace_line(edit, path, olds[0], new)
    except MemoryToolError as error:
        edit.files[path] = before
        del edit.replacements[replaced:]
        return str(error)
    news = new.split("\n") if new else []
    edit.replacements[replaced:] = [(path, [line], news) for line in olds]
    return None


def _replace_line(edit: MemoryEdit, path: str, line: str, new: str) -> None:
    """Replace the whole entry `line` as a memory function does. When its text
    also appears inside a longer line, the change names the whole file,
    which matches once, since line breaks cannot mark the file's end."""
    text = edit.files.get(path) or ""
    old = line
    if text.count(line) > 1:
        lines = text.split("\n")
        index = next(i for i, part in enumerate(lines) if part == line)
        replacement = new.split("\n") if new else []
        old, new = text, "\n".join([*lines[:index], *replacement, *lines[index + 1 :]])
    apply_memory_command(
        MemoryRequest(command="str_replace", path=path, old_str=old, new_str=new),
        edit.files,
        edit.replacements,
    )


def dream_user_memory(
    user_id: UUID, llm: LLM, now: datetime | None = None
) -> DreamResult:
    """Consolidate one user's memory from their chats since the last day."""
    now = now or datetime.now(timezone.utc)
    since = now - DREAM_WINDOW
    with get_session_with_current_tenant() as db_session:
        messages = recent_chat_messages(
            user_id,
            since,
            # Not later: the next dream reads the chats after `now`.
            until=now,
            limit=MAX_CHAT_MESSAGES,
            # One more character than a message shows, so it is still cut.
            max_chars=MAX_USER_MESSAGE_CHARS + 1,
            db_session=db_session,
        )
        memory_files = list(list_memory_files(user_id, db_session))
        read = {f.path: memory_hash(f.memory_text) for f in memory_files}
        added = {
            path: {source.line: source.added_at for source in sources}
            for path, sources in list_memory_line_sources(user_id, db_session).items()
        }
        room = room_tokens(llm, DREAMING_SYSTEM_PROMPT, DREAMING_USER_PROMPT)
        # Memory gets at most half the room; the chats get the rest.
        memory, _listed = memory_prompt_text(memory_files, added, room // 2)
    if not any(m.message_type == MessageType.USER for m in messages):
        return DreamResult()
    chats, has_user = _chats_text(messages, MAX_CHAT_CHARS, room - _tokens(memory))
    # A dream saves only what the user said, so it needs a user message.
    if not has_user:
        return DreamResult(
            skipped=["no user message fits in the model's input next to memory"]
        )

    today = f"{now:%Y-%m-%d}"
    # The call's usage counts against the user, as their chats do. Usage
    # tracking only sees model calls inside a trace; metadata only, since the
    # input is the user's chats.
    user_token = CURRENT_USER_ID_CONTEXTVAR.set(str(user_id))
    try:
        with ensure_trace(
            "memory_dreaming",
            metadata={"user_id": str(user_id)},
            content_mode=TraceContentMode.METADATA_ONLY,
        ):
            response = llm.invoke(
                GenerationRequest(
                    messages=[
                        SystemMessage(
                            content=DREAMING_SYSTEM_PROMPT.format(
                                today=today, max_operations=MAX_DREAM_OPERATIONS
                            )
                        ),
                        UserMessage(
                            content=DREAMING_USER_PROMPT.format(
                                today=today,
                                since=f"{since:%Y-%m-%d %H:%M} UTC",
                                memory=memory,
                                chats=chats,
                            )
                        ),
                    ],
                    # Bookkeeping, not reasoning: keep a frontier model's
                    # thinking (and its cost) small.
                    options=GenerationOptions(
                        reasoning_effort=ReasoningEffort.LOW,
                        structured_response_format={"type": "json_object"},
                    ),
                ),
                context=GenerationContext(
                    flow=LLMFlow.MEMORY_DREAMING, total_timeout_s=DREAM_LLM_TIMEOUT_S
                ),
            )
    finally:
        CURRENT_USER_ID_CONTEXTVAR.reset(user_token)
    usage = response.usage
    result = DreamResult(
        input_tokens=usage.prompt_tokens if usage else 0,
        output_tokens=usage.completion_tokens if usage else 0,
    )
    parsed = parse_llm_json_response(response.text)
    try:
        plan = DreamPlan.model_validate(parsed)
    except ValidationError:
        logger.warning("Dreaming: the model returned no valid plan for %s", user_id)
        result.skipped.append("no valid plan")
        return result

    # One locked edit for the whole dream.
    with edit_memory(user_id, None) as edit:
        # Before, so a change can name a line that was repeated; after, since
        # an add, update or merge can repeat a line already in the file.
        _remove_duplicate_entries(edit, read)
        index_appends = 0
        chat_ids = {number: id for id, number in _chat_numbers(messages).items()}
        for command in plan.commands[:MAX_DREAM_OPERATIONS]:
            command = _without_added_notes(command)
            before = dict(edit.files)
            # The entries the command adds to MEMORY.md, also by replacing
            # one entry with several.
            to_index = (
                max(
                    0,
                    len(_entries(command.content or command.new_str) or [])
                    - len(_entries(command.old_str) or []),
                )
                if _is_index(command.path)
                else 0
            )
            if index_appends + to_index > MAX_INDEX_APPENDS:
                reason: str | None = (
                    f"a dream adds at most {MAX_INDEX_APPENDS} entries to MEMORY.md"
                )
            else:
                reason = _apply(command, edit, read)
            if reason is None:
                index_appends += to_index
                result.applied.append(command)
                # The lines the command added link to the chats it names.
                sources = {chat_ids[n] for n in command.chats if n in chat_ids}
                for path, text in edit.files.items():
                    for line in entry_lines(text) - entry_lines(before.get(path)):
                        edit.line_chats.setdefault((path, line), set()).update(sources)
            else:
                result.skipped.append(f"{command.command} {command.path}: {reason}")
        _remove_duplicate_entries(edit, read)
    return result


def _remove_duplicate_entries(edit: MemoryEdit, read: dict[str, str | None]) -> None:
    """Drop repeated bullet lines from each file the dream may change."""
    for path, text in list(edit.files.items()):
        if edit.hashes.get(path) == read.get(path) and text is not None:
            edit.files[path] = _without_duplicate_entries(text)
