"""Dreaming: a nightly pass that reads a user's chats from the last day next
to their memory files. As in Devin, it adds the lasting facts the chats
missed, updates entries that time or a newer chat made wrong, merges
duplicates and removes stale or transient entries, so memory does not only
grow. Removals here need no approval, unlike in a chat. Each change goes
through the memory tool's own write path, so the size limits, path rules and
other checks apply."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

from pydantic import ValidationError

from onyx.configs.constants import MessageType
from onyx.db.chat_search import OwnChatMessage, recent_chat_messages
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.memory import (
    MEMORY_INDEX_PATH,
    MemoryEdit,
    edit_memory,
    list_memory_files,
    memory_hash,
)
from onyx.db.models import Memory
from onyx.llm.constants import APPROX_CHARS_PER_TOKEN
from onyx.llm.interfaces import LLM, GenerationContext
from onyx.llm.models import (
    AssistantMessage,
    GenerationOptions,
    GenerationRequest,
    ReasoningEffort,
    SystemMessage,
    UserMessage,
)
from onyx.prompts.memory_dreaming import DREAMING_SYSTEM_PROMPT, DREAMING_USER_PROMPT
from onyx.secondary_llm_flows.models import DreamOperation, DreamPlan, DreamResult
from onyx.tools.models import MemoryArguments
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

logger = setup_logger()

# A little over a day, so a late run still covers the whole day.
DREAM_WINDOW = timedelta(hours=25)
MAX_DREAM_OPERATIONS = 15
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


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + " …"


def _room_chars(llm: LLM) -> int:
    """Characters of memory and chats that fit the model's input next to the
    instructions and the answer. A small model gets less of each."""
    tokens = llm.config.max_input_tokens - DREAM_OUTPUT_TOKENS
    instructions = len(DREAMING_SYSTEM_PROMPT) + len(DREAMING_USER_PROMPT)
    return max(0, tokens * APPROX_CHARS_PER_TOKEN - instructions)


def _chats_text(messages: list[OwnChatMessage], max_chars: int) -> str:
    """The day's chats, newest kept when they are over `max_chars`."""
    blocks: list[str] = []
    current: UUID | None = None
    for message in messages:
        if message.chat_session_id != current:
            current = message.chat_session_id
            title = message.chat_title or "Untitled chat"
            blocks.append(f'\n## "{title}" ({message.sent_at:%Y-%m-%d})')
        if message.message_type == MessageType.USER:
            blocks.append(f"user: {_clip(message.text, MAX_USER_MESSAGE_CHARS)}")
        else:
            blocks.append(
                f"assistant: {_clip(message.text, MAX_ASSISTANT_MESSAGE_CHARS)}"
            )
    kept: list[str] = []
    total = 0
    for block in reversed(blocks):
        total += len(block) + 1
        if total > max_chars:
            break
        kept.append(block)
    return "\n".join(reversed(kept)).strip()


def _memory_text(files: list[Memory], max_chars: int) -> str:
    """The memory files the dream reads, within `max_chars`."""
    ordered = sorted(
        files,
        key=lambda f: (f.path != MEMORY_INDEX_PATH, -f.updated_at.timestamp()),
    )
    shown: list[str] = []
    listed: list[str] = []
    total = 0
    for f in ordered:
        block = f"## {f.path}\n{f.memory_text}"
        if f.path == MEMORY_INDEX_PATH or total + len(block) <= max_chars:
            shown.append(block)
            total += len(block)
        else:
            listed.append(f.path)
    if listed:
        shown.append(
            "## Other topic files (not shown; add to them only by a new entry)\n"
            + "\n".join(f"- {path}" for path in listed)
        )
    return "\n\n".join(shown) or "(The user has no memory files yet.)"


def _single_entry(text: str | None) -> str | None:
    """`text` as one bullet line, or None when it is not one."""
    line = (text or "").strip()
    if not line.startswith("- ") or "\n" in line:
        return None
    return line


def _old_entries(operation: DreamOperation, text: str | None) -> list[str]:
    """The entries `old` names, each a whole bullet line of the file.
    Raises ValueError otherwise."""
    old = operation.old
    olds = [old] if isinstance(old, str) else list(old or [])
    entries = [o.strip() for o in olds]
    lines = (text or "").splitlines()
    if not entries or len(set(entries)) != len(entries):
        raise ValueError("`old` must name distinct entries")
    for entry in entries:
        # Headings and index structure are not entries.
        if not entry.startswith("- ") or entry not in lines:
            raise ValueError("`old` is not a whole bullet line of the file")
    return entries


def _commands(
    operation: DreamOperation, path: str, text: str | None
) -> list[MemoryArguments]:
    """The memory commands for one operation. Raises ValueError."""
    if operation.op == "add":
        entry = _single_entry(operation.entry)
        if entry is None:
            raise ValueError("an add must be one bullet line")
        return [MemoryArguments(command="append", path=path, content=entry)]

    olds = _old_entries(operation, text)
    if operation.op == "remove":
        if len(olds) != 1:
            raise ValueError("a remove names one entry")
        return [MemoryArguments(command="str_replace", path=path, old_str=olds[0])]

    new = _single_entry(operation.new)
    if new is None:
        raise ValueError(f"an {operation.op} must have one bullet line as `new`")
    if operation.op == "update" and len(olds) != 1:
        raise ValueError("an update names one entry")
    if operation.op == "merge" and len(olds) < 2:
        raise ValueError("a merge names two or more entries")
    # The others go first, so a file near its limit has room for the merged
    # entry; the first entry becomes the new one.
    return [
        MemoryArguments(command="str_replace", path=path, old_str=o) for o in olds[1:]
    ] + [
        MemoryArguments(command="str_replace", path=path, old_str=olds[0], new_str=new)
    ]


def _without_duplicate_entries(text: str) -> str:
    """`text` with each repeat of an exact bullet line removed. The memory
    tool cannot remove one copy of a line that appears twice."""
    seen: set[str] = set()
    kept: list[str] = []
    for line in text.splitlines():
        entry = line.strip()
        if entry.startswith("- ") and entry in seen:
            continue
        seen.add(entry)
        kept.append(line)
    return "\n".join(kept)


def _apply(
    operation: DreamOperation, edit: MemoryEdit, read: dict[str, str | None]
) -> str | None:
    """Apply one operation to the dream's locked edit, all or nothing; the
    reason it was skipped, or None."""
    try:
        path = normalize_memory_path(operation.path)
    except MemoryToolError as error:
        return str(error)
    # The plan came from the files as the dream read them. A file that a chat
    # changed since then is left for the next dream.
    if edit.hashes.get(path) != read.get(path):
        return "the file changed after the dream read it"
    text = edit.files.get(path)
    try:
        for args in _commands(operation, path, text):
            apply_memory_command(args, edit)
    except (ValueError, MemoryToolError) as error:
        if text is None:
            edit.files.pop(path, None)
        else:
            edit.files[path] = text
        return str(error)
    return None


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
            limit=MAX_CHAT_MESSAGES,
            # One more character than a message shows, so it is still cut.
            max_chars=MAX_USER_MESSAGE_CHARS + 1,
            db_session=db_session,
        )
        memory_files = list(list_memory_files(user_id, db_session))
        read = {f.path: memory_hash(f.memory_text) for f in memory_files}
        room = _room_chars(llm)
        memory = _memory_text(memory_files, min(MAX_MEMORY_CHARS, room // 2))
        chat_chars = min(MAX_CHAT_CHARS, room - len(memory))
    if not any(m.message_type == MessageType.USER for m in messages):
        return DreamResult()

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
            response = _invoke(
                llm, today, since, memory, _chats_text(messages, chat_chars)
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
        for operation in plan.operations[:MAX_DREAM_OPERATIONS]:
            reason = _apply(operation, edit, read)
            if reason is None:
                result.applied.append(operation)
            else:
                result.skipped.append(f"{operation.op} {operation.path}: {reason}")
        _remove_duplicate_entries(edit, read)
    return result


def _remove_duplicate_entries(edit: MemoryEdit, read: dict[str, str | None]) -> None:
    """Drop repeated bullet lines from each file the dream may change."""
    for path, text in list(edit.files.items()):
        if edit.hashes.get(path) == read.get(path) and text is not None:
            edit.files[path] = _without_duplicate_entries(text)


def _invoke(
    llm: LLM,
    today: str,
    since: datetime,
    memory: str,
    chats: str,
) -> AssistantMessage:
    return llm.invoke(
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
            options=GenerationOptions(
                # Bookkeeping, not reasoning: keep a frontier model's thinking
                # (and its cost) small.
                reasoning_effort=ReasoningEffort.LOW,
                structured_response_format={"type": "json_object"},
            ),
        ),
        context=GenerationContext(
            flow=LLMFlow.MEMORY_DREAMING, total_timeout_s=DREAM_LLM_TIMEOUT_S
        ),
    )
