import datetime
import hashlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from difflib import SequenceMatcher
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from onyx.auth.login_claims_capture import get_idp_profile
from onyx.cache.factory import get_cache_backend
from onyx.context.models import UserInfo, UserMemoryContext
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import SupportedLanguage
from onyx.db.models import ChatSession, Memory, MemoryLineSource, User, UserPreferences
from onyx.server.settings.store import resolve_user_language
from onyx.utils.logger import setup_logger

logger = setup_logger()

MEMORY_INDEX_PATH = "MEMORY.md"
# MEMORY.md is in every chat's prompt, so it stays short. Detail goes in
# other files, which the model reads when a task needs them.
MAX_MEMORY_INDEX_CHARS = 4_000
MAX_MEMORY_FILE_CHARS = 20_000
MAX_MEMORY_FILES = 50


def memory_hash(text: str | None) -> str | None:
    """The version of a memory file a model saw: a hash of its text, or None
    when the file does not exist."""
    return None if text is None else hashlib.sha256(text.encode()).hexdigest()


def memory_char_limit(path: str) -> int:
    return (
        MAX_MEMORY_INDEX_CHARS if path == MEMORY_INDEX_PATH else MAX_MEMORY_FILE_CHARS
    )


def supported_language_or_none(code: str | None) -> SupportedLanguage | None:
    """UserPreferences.language and Settings.default_language are both written through
    the enum, so any other value is stale or corrupt data. It is logged and
    dropped rather than allowed to break chat."""
    if not code:
        return None
    try:
        return SupportedLanguage(code)
    except ValueError:
        logger.warning("Unknown user language %r, omitting the language hint", code)
        return None


def get_memories(
    user: User, preferences: UserPreferences, db_session: Session
) -> UserMemoryContext:
    # `{{user.<key>}}` placeholder values: IdP directory profile plus basic
    # identity. Identity keys use setdefault so a directory field never gets
    # clobbered (they don't overlap today, but keeps precedence explicit).
    profile_views = get_idp_profile(user.email)
    placeholder_values = profile_views.placeholders
    if user.email:
        placeholder_values.setdefault("email", user.email)
    if user.addressed_name:
        placeholder_values.setdefault("name", user.addressed_name)
    if user.personal_role:
        placeholder_values.setdefault("role", user.personal_role)

    user_info = UserInfo(
        name=user.addressed_name,
        full_name=user.personal_name,
        role=user.personal_role,
        email=user.email,
        organization_profile=profile_views.fields,
        placeholder_values=placeholder_values,
        language=supported_language_or_none(
            resolve_user_language(preferences.language)
        ),
    )

    files = list_memory_files(user.id, db_session)
    index_file = next((f for f in files if f.path == MEMORY_INDEX_PATH), None)
    index = index_file.memory_text if index_file else None

    return UserMemoryContext(
        user_id=user.id,
        user_info=user_info,
        user_preferences=preferences.instructions or None,
        memory_index=index or "",
        memory_index_hash=memory_hash(index),
        memory_files=tuple(f.path for f in files if f.path != MEMORY_INDEX_PATH),
    )


# How long a chat keeps the memory section it started with, after its last
# turn: longer than any provider's prompt cache lifetime (at most 30 minutes).
CHAT_MEMORY_PROMPT_TTL_SECONDS = 60 * 60


class _ChatMemoryPrompt(BaseModel):
    memory_index: str | None
    memory_index_hash: str | None
    memory_files: tuple[str, ...]


def keep_chat_memory_prompt(
    chat_session_id: UUID, memory: UserMemoryContext
) -> UserMemoryContext:
    """The chat's memory section as its first recent turn loaded it. A memory
    change from this chat, another chat or a dream would otherwise rewrite the
    prompt prefix before the history and miss the provider's prompt cache.
    The model sees its own changes in the tool results, and the memory tool
    refuses a write to a file that changed since the model saw it."""
    cache = get_cache_backend()
    key = f"chat_memory_prompt:{chat_session_id}"
    cached = cache.get(key)
    kept = (
        _ChatMemoryPrompt.model_validate_json(cached)
        if cached
        else _ChatMemoryPrompt(
            memory_index=memory.memory_index,
            memory_index_hash=memory.memory_index_hash,
            memory_files=memory.memory_files,
        )
    )
    cache.set(key, kept.model_dump_json(), ex=CHAT_MEMORY_PROMPT_TTL_SECONDS)
    return memory.model_copy(update=kept.model_dump())


def list_memory_files(user_id: UUID, db_session: Session) -> Sequence[Memory]:
    return db_session.scalars(
        select(Memory).where(Memory.user_id == user_id).order_by(Memory.path)
    ).all()


def get_memory_file(user_id: UUID, path: str, db_session: Session) -> Memory | None:
    return db_session.scalars(
        select(Memory).where(Memory.user_id == user_id, Memory.path == path)
    ).one_or_none()


def _upsert_memory_file__no_commit(
    user_id: UUID,
    path: str,
    content: str,
    chat_session_id: UUID | None,
    db_session: Session,
) -> None:
    db_session.execute(
        pg_insert(Memory)
        .values(
            user_id=user_id,
            path=path,
            memory_text=content,
            conversation_id=chat_session_id,
        )
        .on_conflict_do_update(
            index_elements=[Memory.user_id, Memory.path],
            set_={
                "memory_text": content,
                "conversation_id": chat_session_id,
                "updated_at": func.now(),
            },
        )
    )


def write_memory_file(
    user_id: UUID,
    path: str,
    content: str,
    chat_session_id: UUID | None,
    db_session: Session,
) -> None:
    """Write a file without the write lock; for tests and seeding."""
    _upsert_memory_file__no_commit(user_id, path, content, chat_session_id, db_session)
    db_session.commit()


class MemoryEdit:
    """A user's memory files inside one transaction that holds their write
    lock, so no other writer changes them meanwhile. Change `files`;
    `edit_memory` writes the changes when its block ends."""

    def __init__(self, user_id: UUID, db_session: Session) -> None:
        self.user_id = user_id
        self.db_session = db_session
        rows = list_memory_files(user_id, db_session)
        # Path to text; change it in place.
        self.files = {row.path: row.memory_text for row in rows}
        # Path to each file's hash when the edit began.
        self.hashes = {row.path: memory_hash(row.memory_text) for row in rows}
        # Each changed file's new hash (None: deleted), once written.
        self.new_hashes: dict[str, str | None] = {}
        # (path, lines it touched before, lines it touched after) of each
        # replacement, so a rewritten line keeps the sources of the lines it
        # replaced.
        self.replacements: list[tuple[str, list[str], list[str]]] = []
        # More chats that taught a line this edit adds, beyond its own.
        self.line_chats: dict[tuple[str, str], set[UUID]] = {}
        # (old path, new path) of each renamed file, in order.
        self._renames: list[tuple[str, str]] = []
        self._before = dict(self.files)

    def rename(self, old: str, new: str) -> None:
        """Move file `old` to `new`; its lines keep their sources. `new`
        must not exist, or have existed when the edit began."""
        if old not in self.files or new in self.files or new in self._before:
            raise ValueError(f"Bug: cannot rename {old} to {new}")
        self.files[new] = self.files.pop(old)
        self._renames.append((old, new))

    def _write_renames(self, chat_session_id: UUID | None) -> None:
        """Move each renamed file's row and line sources to its new path.
        The rest of the write then sees the file as if it was always there."""
        for old, new in self._renames:
            self.db_session.execute(
                update(Memory)
                .where(Memory.user_id == self.user_id, Memory.path == old)
                .values(
                    path=new, conversation_id=chat_session_id, updated_at=func.now()
                )
            )
            self.db_session.execute(
                update(MemoryLineSource)
                .where(
                    MemoryLineSource.user_id == self.user_id,
                    MemoryLineSource.path == old,
                )
                .values(path=new)
            )
            text = self._before.pop(old, None)
            if text is not None:
                self._before[new] = text
            self.new_hashes[old] = None
            self.new_hashes[new] = memory_hash(self.files.get(new))

    def _write(self, chat_session_id: UUID | None) -> None:
        self._write_renames(chat_session_id)
        for path in self._before.keys() | self.files.keys():
            before, after = self._before.get(path), self.files.get(path)
            if after == before:
                continue
            if after is None:
                self.db_session.execute(
                    delete(Memory).where(
                        Memory.user_id == self.user_id, Memory.path == path
                    )
                )
            else:
                _upsert_memory_file__no_commit(
                    self.user_id, path, after, chat_session_id, self.db_session
                )
            self.new_hashes[path] = memory_hash(after)
        self._write_line_sources(chat_session_id)

    def _write_line_sources(self, chat_session_id: UUID | None) -> None:
        """A new line's sources are this edit's chat (none for a dream) and
        the sources of the lines it replaced, and it keeps the earliest date
        they were added. A removed line loses its sources."""
        changed = list(self.new_hashes)
        if not changed:
            return
        known: dict[tuple[str, str], set[UUID | None]] = {}
        first_added: dict[tuple[str, str], datetime.datetime] = {}
        for row in self.db_session.scalars(
            select(MemoryLineSource).where(
                MemoryLineSource.user_id == self.user_id,
                MemoryLineSource.path.in_(changed),
            )
        ):
            key = (row.path, row.line)
            known.setdefault(key, set()).add(row.chat_session_id)
            first_added[key] = min(first_added.get(key, row.created_at), row.created_at)
        # Each line a replacement removed passes its sources and date to the
        # one line it added that is most like it, so a line added next to a
        # rewrite gets none of them.
        inherited: dict[tuple[str, str], set[UUID | None]] = {}
        inherited_added: dict[tuple[str, str], datetime.datetime] = {}
        for path, olds, news in self.replacements:
            removed = entry_lines(self._before.get(path)) - entry_lines(
                self.files.get(path)
            )
            added = entry_lines(self.files.get(path)) - entry_lines(
                self._before.get(path)
            )
            targets = [line for line in news if line in added]
            for line in olds:
                if not targets or line not in removed:
                    continue
                target = (
                    path,
                    max(targets, key=lambda t: SequenceMatcher(None, line, t).ratio()),
                )
                inherited.setdefault(target, set()).update(
                    known.get((path, line), set())
                )
                if (path, line) in first_added:
                    date = first_added[(path, line)]
                    inherited_added[target] = min(
                        date, inherited_added.get(target, date)
                    )
        for path in changed:
            kept = entry_lines(self.files.get(path))
            self.db_session.execute(
                delete(MemoryLineSource).where(
                    MemoryLineSource.user_id == self.user_id,
                    MemoryLineSource.path == path,
                    MemoryLineSource.line.not_in(kept),
                )
            )
            for line in kept - entry_lines(self._before.get(path)):
                added_at = inherited_added.get((path, line))
                sources = (
                    inherited.get((path, line), set())
                    | self.line_chats.get((path, line), set())
                    | {chat_session_id}
                )
                for source in sources:
                    row = MemoryLineSource(
                        user_id=self.user_id,
                        path=path,
                        line=line,
                        chat_session_id=source,
                    )
                    if added_at is not None:
                        row.created_at = added_at
                    self.db_session.add(row)


def entry_lines(text: str | None) -> set[str]:
    """The non-blank lines of a memory file's text."""
    return {line for line in (text or "").splitlines() if line.strip()}


class MemorySourceChat(BaseModel):
    id: UUID
    title: str | None


class MemoryLineSources(BaseModel):
    """Where one line of a memory file came from."""

    line: str
    # Chats that taught the line, oldest first.
    chats: list[MemorySourceChat]
    # The daily dream wrote or rewrote the line.
    dream: bool
    added_at: datetime.datetime


def list_memory_line_sources(
    user_id: UUID, db_session: Session
) -> dict[str, list[MemoryLineSources]]:
    """Each file's lines with their sources, by path. A deleted chat is not
    listed."""
    rows = db_session.execute(
        select(MemoryLineSource, ChatSession.description, ChatSession.deleted)
        .outerjoin(ChatSession, ChatSession.id == MemoryLineSource.chat_session_id)
        .where(MemoryLineSource.user_id == user_id)
        .order_by(MemoryLineSource.created_at, ChatSession.time_created)
    ).all()
    by_line: dict[tuple[str, str], MemoryLineSources] = {}
    for source, title, deleted in rows:
        entry = by_line.setdefault(
            (source.path, source.line),
            MemoryLineSources(
                line=source.line, chats=[], dream=False, added_at=source.created_at
            ),
        )
        if source.chat_session_id is None:
            entry.dream = True
        elif not deleted:
            entry.chats.append(MemorySourceChat(id=source.chat_session_id, title=title))
    by_path: dict[str, list[MemoryLineSources]] = {}
    for (path, _line), entry in by_line.items():
        by_path.setdefault(path, []).append(entry)
    return by_path


# The first key of the advisory lock, so these locks never meet other ones.
_MEMORY_LOCK_NAMESPACE = 0x0F11E5


@contextmanager
def edit_memory(user_id: UUID, chat_session_id: UUID | None) -> Iterator[MemoryEdit]:
    """Change a user's memory files under their write lock. The changes are
    written when the block ends without an error, and dropped when it raises."""
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            select(
                func.pg_advisory_xact_lock(
                    _MEMORY_LOCK_NAMESPACE, func.hashtext(str(user_id))
                )
            )
        )
        edit = MemoryEdit(user_id, db_session)
        yield edit
        edit._write(chat_session_id)
        db_session.commit()
