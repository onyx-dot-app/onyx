from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Sequence as DbSequence
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from onyx.auth.login_claims_capture import get_idp_profile
from onyx.cache.factory import get_cache_backend
from onyx.context.models import UserInfo, UserMemoryContext
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import FileRevisionSource, FileSetKind, SupportedLanguage
from onyx.db.file_revision import (
    RevertConflict,
    get_revision_to_undo,
    list_file_revisions,
    lock_file_set,
    record_file_revision__no_commit,
    revert_lines,
)
from onyx.db.models import FileRevision, Memory, User, UserPreferences
from onyx.server.settings.store import resolve_user_language
from onyx.utils.logger import setup_logger

logger = setup_logger()

MEMORY_INDEX_PATH = "MEMORY.md"
# MEMORY.md is in every chat's prompt, so it stays short. Detail goes in
# other files, which the model reads when a task needs them.
MAX_MEMORY_INDEX_CHARS = 4_000
MAX_MEMORY_FILE_CHARS = 20_000
MAX_MEMORY_FILES = 50
MEMORY_REVISION_SEQUENCE = "memory_revision_seq"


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
        memory_index_revision=index_file.revision if index_file else None,
        memory_files=tuple(f.path for f in files if f.path != MEMORY_INDEX_PATH),
    )


# How long a chat keeps the memory section it started with, after its last
# turn: longer than any provider's prompt cache lifetime (at most 30 minutes).
CHAT_MEMORY_PROMPT_TTL_SECONDS = 60 * 60


class _ChatMemoryPrompt(BaseModel):
    memory_index: str | None
    memory_index_revision: int | None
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
            memory_index_revision=memory.memory_index_revision,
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
) -> int:
    """Write the file with a new revision, and return the revision."""
    return db_session.execute(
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
                # A Sequence, not a name in nextval(), so a tenant schema applies.
                "revision": DbSequence(MEMORY_REVISION_SEQUENCE).next_value(),
            },
        )
        .returning(Memory.revision)
    ).scalar_one()


def write_memory_file(
    user_id: UUID,
    path: str,
    content: str,
    chat_session_id: UUID | None,
    db_session: Session,
) -> None:
    """Write a file with no revision record or lock; for tests and seeding."""
    _upsert_memory_file__no_commit(user_id, path, content, chat_session_id, db_session)
    db_session.commit()


class MemoryEdit:
    """A user's memory files inside one transaction that holds their write
    lock, so no other writer changes them meanwhile. Change `files`;
    `edit_memory` writes the changes as one revision when its block ends."""

    def __init__(self, user_id: UUID, db_session: Session) -> None:
        self.user_id = user_id
        self.db_session = db_session
        rows = list_memory_files(user_id, db_session)
        # Path to text; change it in place.
        self.files = {row.path: row.memory_text for row in rows}
        # Path to the revision each file had when the edit began.
        self.revisions = {row.path: row.revision for row in rows}
        # Each changed file's new revision (None: deleted), once written.
        self.new_revisions: dict[str, int | None] = {}
        self._before = dict(self.files)

    def _write(self, source: FileRevisionSource, chat_session_id: UUID | None) -> None:
        changes: list[dict[str, str | None]] = []
        for path in sorted(self._before.keys() | self.files.keys()):
            before, after = self._before.get(path), self.files.get(path)
            if after == before:
                continue
            if after is None:
                self.db_session.execute(
                    delete(Memory).where(
                        Memory.user_id == self.user_id, Memory.path == path
                    )
                )
            self.new_revisions[path] = (
                None
                if after is None
                else _upsert_memory_file__no_commit(
                    self.user_id, path, after, chat_session_id, self.db_session
                )
            )
            changes.append({"path": path, "before": before, "after": after})
        if changes:
            record_file_revision__no_commit(
                FileSetKind.MEMORY,
                self.user_id,
                source,
                changes,
                chat_session_id,
                self.db_session,
            )


@contextmanager
def edit_memory(
    user_id: UUID, source: FileRevisionSource, chat_session_id: UUID | None
) -> Iterator[MemoryEdit]:
    """Change a user's memory files under their write lock. The changes are
    written and recorded as one revision when the block ends without an
    error, and dropped when it raises."""
    with get_session_with_current_tenant() as db_session:
        lock_file_set(FileSetKind.MEMORY, user_id, db_session)
        edit = MemoryEdit(user_id, db_session)
        yield edit
        edit._write(source, chat_session_id)
        db_session.commit()


def list_memory_revisions(user_id: UUID, db_session: Session) -> Sequence[FileRevision]:
    return list_file_revisions(FileSetKind.MEMORY, user_id, db_session)


class MemoryUndoError(Exception):
    """Undo would revive replaced entries or break a memory limit."""


def undo_memory_revision(user_id: UUID, revision_id: int) -> bool:
    """Take back one revision of the user's memory, keeping later changes.
    False when there is no such revision that is not undone yet. Raises
    MemoryUndoError when a later change edited the same entries, or when the
    result would break a limit."""
    with edit_memory(user_id, FileRevisionSource.UNDO, None) as edit:
        revision = get_revision_to_undo(
            FileSetKind.MEMORY, user_id, revision_id, edit.db_session
        )
        if revision is None:
            return False
        for change in reversed(revision.changes):
            path = change["path"]
            if path is None:
                continue
            try:
                restored = revert_lines(
                    change["before"], change["after"], edit.files.get(path)
                )
            except RevertConflict:
                raise MemoryUndoError(
                    f"A later change edited the same entries of {path}. "
                    "Undo that change first."
                )
            limit = memory_char_limit(path)
            if restored is not None and len(restored) > limit:
                raise MemoryUndoError(
                    f"Undoing this would make {path} longer than its limit of "
                    f"{limit:,} characters. Ask in a chat to shorten it first."
                )
            if restored is None:
                edit.files.pop(path, None)
            else:
                edit.files[path] = restored
        if len(edit.files) > MAX_MEMORY_FILES:
            raise MemoryUndoError(
                f"Undoing this would make more than {MAX_MEMORY_FILES} memory "
                "files. Ask in a chat to merge or delete some first."
            )
        revision.undone_at = datetime.now(timezone.utc)
    return True
