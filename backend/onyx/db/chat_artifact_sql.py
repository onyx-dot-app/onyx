"""SQL builders for chat artifact versions. A leaf module: db/chat.py and the
Library modules import it, and it imports neither (only the leaf
library_roots)."""

from collections.abc import Sequence
from uuid import UUID

import regex
from sqlalchemy import Row, and_, case, exists, false, func, select, true
from sqlalchemy.orm import InstrumentedAttribute, aliased
from sqlalchemy.sql.expression import ColumnElement
from sqlalchemy.sql.selectable import LateralFromClause, Select

from onyx.configs.constants import FileOrigin
from onyx.db.library_roots import my_files_root_id
from onyx.db.library_types import LibraryVersion
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    FileRecord,
    LibraryFolder,
    User,
)
from onyx.file_store.file_store import FILE_SIZE_MISSING_SENTINEL
from onyx.natural_language_processing.english_stopwords import strip_stopwords

# A word of a search: letters and digits. An underscore splits words, as a
# name's other separators do.
_SEARCH_WORD = regex.compile(r"[^\W_]+")


def in_drive_of(
    owner_user_id: ColumnElement[UUID | None]
    | InstrumentedAttribute[UUID | None]
    | UUID,
    item_root_id: InstrumentedAttribute[UUID | None] | InstrumentedAttribute[UUID],
) -> ColumnElement[bool]:
    """The root `item_root_id` of the enclosing query's item is a drive of
    `owner_user_id`. Does not refuse anonymous or limited users
    (library_access.owns_library_item does)."""
    # An alias, so the EXISTS never correlates to a folder of the outer query.
    root = aliased(LibraryFolder)
    return exists().where(root.id == item_root_id, root.owner_user_id == owner_user_id)


def artifact_in_my_files(
    owner_user_id: ColumnElement[UUID | None]
    | InstrumentedAttribute[UUID | None]
    | UUID,
) -> ColumnElement[bool]:
    """The enclosing query's ChatArtifact is in the My files of
    `owner_user_id`."""
    return and_(
        ChatArtifact.folder_id.is_not(None),
        # Lets a list of one user's files use the root_id indexes.
        ChatArtifact.root_id == my_files_root_id(owner_user_id)
        if isinstance(owner_user_id, UUID)
        else true(),
        in_drive_of(owner_user_id, ChatArtifact.root_id),
    )


def chat_file_of(
    chat_session_id: ColumnElement[UUID | None]
    | InstrumentedAttribute[UUID]
    | InstrumentedAttribute[UUID | None]
    | UUID,
) -> ColumnElement[bool]:
    """The enclosing query's ChatArtifact is a chat file of the chat
    `chat_session_id`: a file that the chat published and that is not in the
    Library."""
    return and_(
        ChatArtifact.root_id.is_(None),
        ChatArtifact.chat_session_id == chat_session_id,
    )


def artifact_has_version() -> ColumnElement[bool]:
    """The enclosing query's ChatArtifact has a version. A row with none is
    a stopped delete."""
    return (
        select(ChatArtifactVersion.artifact_id)
        .where(ChatArtifactVersion.artifact_id == ChatArtifact.id)
        .exists()
    )


def search_terms(query: str) -> list[str]:
    """The terms that a name search matches: the words of `query` without
    stopwords, or all its words when each is a stopword. A query with no
    word is one term; a blank query has none. Stopwords go after the split,
    so "What's" leaves no stray "s"."""
    words = _SEARCH_WORD.findall(query)
    if not words:
        stripped = query.strip()
        return [stripped] if stripped else []
    return strip_stopwords(" ".join(words)) or words


def holds_terms(
    text: ColumnElement[str]
    | ColumnElement[str | None]
    | InstrumentedAttribute[str]
    | InstrumentedAttribute[str | None],
    terms: Sequence[str],
) -> ColumnElement[bool]:
    """`text` holds each of `terms` as literal text, ignoring case. No
    terms match nothing."""
    if not terms:
        return false()
    return and_(*(text.icontains(term, autoescape=True) for term in terms))


def version_is_available() -> ColumnElement[bool]:
    """The enclosing query's ChatArtifactVersion, joined to its FileRecord, is
    available: a published file whose object is not missing."""
    return and_(
        FileRecord.file_origin == FileOrigin.CHAT_ARTIFACT,
        FileRecord.file_size.is_distinct_from(FILE_SIZE_MISSING_SENTINEL),
    )


def version_chat_id() -> ColumnElement[UUID | None]:
    """The chat that made the enclosing query's ChatArtifactVersion. A
    version without a chat tag that Onyx made for nobody is from before the
    Library, or from a pod of that time: the chat of its file made it."""
    # An alias, so the subquery never correlates to a ChatArtifact outside.
    file = aliased(ChatArtifact)
    file_chat = (
        select(file.chat_session_id)
        .where(file.id == ChatArtifactVersion.artifact_id)
        # Named: a caller can have the version two queries out.
        .correlate(ChatArtifactVersion)
        .scalar_subquery()
    )
    return func.coalesce(
        ChatArtifactVersion.chat_session_id,
        case(
            (
                and_(
                    ChatArtifactVersion.created_by_user_id.is_(None),
                    ChatArtifactVersion.on_behalf_of_user_id.is_(None),
                ),
                file_chat,
            )
        ),
    )


# A file's updated_at after a change: a change that waited on the row lock can
# have started before the one it waited for, so it never moves the time back.
ARTIFACT_CHANGED_AT = func.greatest(ChatArtifact.updated_at, func.clock_timestamp())


def artifact_has_available_version() -> ColumnElement[bool]:
    """The enclosing query's ChatArtifact has a version that opens."""
    return (
        select(ChatArtifactVersion.artifact_id)
        .join(FileRecord, FileRecord.file_id == ChatArtifactVersion.file_id)
        .where(
            ChatArtifactVersion.artifact_id == ChatArtifact.id, version_is_available()
        )
        .correlate(ChatArtifact)
        .exists()
    )


def newest_available_version(
    version: int | None = None,
    *,
    file_id: str | None = None,
    made_in_chat: UUID | None = None,
    alias: str = "newest",
) -> LateralFromClause:
    """A LATERAL subquery named `alias`: the newest available version of
    the enclosing query's ChatArtifact, limited to `version`, `file_id` and
    `made_in_chat` when given, with its file record (one row or none). Its
    `name` is the artifact's effective name, which every read of a name
    uses: the rename, else the version's file name."""
    return (
        select(
            ChatArtifactVersion.version,
            ChatArtifactVersion.file_id,
            ChatArtifactVersion.title,
            ChatArtifactVersion.thumbnail_file_id,
            func.coalesce(
                ChatArtifact.name, FileRecord.display_name, ChatArtifactVersion.file_id
            ).label("name"),
            FileRecord.file_type,
            FileRecord.file_size,
        )
        .join(FileRecord, FileRecord.file_id == ChatArtifactVersion.file_id)
        .where(
            ChatArtifactVersion.artifact_id == ChatArtifact.id,
            version_is_available(),
            true() if version is None else ChatArtifactVersion.version == version,
            true() if file_id is None else ChatArtifactVersion.file_id == file_id,
            true() if made_in_chat is None else version_chat_id() == made_in_chat,
        )
        .order_by(ChatArtifactVersion.version.desc())
        .limit(1)
        .lateral(alias)
    )


def select_newest_version(
    artifact_id: UUID | ColumnElement[UUID], *columns: str
) -> Select:
    """`columns` of the artifact's newest_available_version()."""
    newest = newest_available_version()
    return (
        select(*(newest.c[column] for column in columns))
        .select_from(ChatArtifact)
        .join(newest, true())
        .where(ChatArtifact.id == artifact_id)
    )


def _acted_for_user_id() -> ColumnElement[UUID | None]:
    """The person that Onyx made a version for: its on-behalf person, else,
    for a version that Onyx published from a chat, the chat's user."""
    chat_user = (
        select(ChatSession.user_id)
        .where(ChatSession.id == version_chat_id())
        .scalar_subquery()
    )
    return func.coalesce(
        ChatArtifactVersion.on_behalf_of_user_id,
        case((ChatArtifactVersion.created_by_user_id.is_(None), chat_user)),
    )


def available_versions(artifact_id: UUID) -> Select:
    """The file's available versions, newest first, in the columns that
    `library_version` reads."""
    author = User.__table__.alias("author")
    for_user = User.__table__.alias("for_user")
    acted_for_user_id = _acted_for_user_id()
    return (
        select(
            ChatArtifactVersion.version,
            ChatArtifactVersion.file_id,
            FileRecord.file_type,
            FileRecord.file_size,
            ChatArtifactVersion.title,
            ChatArtifactVersion.version_reason,
            ChatArtifactVersion.created_at,
            ChatArtifactVersion.created_by_user_id,
            ChatArtifactVersion.restored_from_version,
            author.c.email,
            func.coalesce(author.c.preferred_name, author.c.personal_name).label(
                "author_name"
            ),
            acted_for_user_id.label("on_behalf_of_user_id"),
            version_chat_id().label("chat_session_id"),
            for_user.c.email.label("for_user_email"),
            func.coalesce(for_user.c.preferred_name, for_user.c.personal_name).label(
                "for_user_name"
            ),
        )
        .join(FileRecord, FileRecord.file_id == ChatArtifactVersion.file_id)
        .outerjoin(author, author.c.id == ChatArtifactVersion.created_by_user_id)
        .outerjoin(for_user, for_user.c.id == acted_for_user_id)
        .where(
            ChatArtifactVersion.artifact_id == artifact_id,
            version_is_available(),
        )
        .order_by(ChatArtifactVersion.version.desc())
    )


def library_version(row: Row) -> LibraryVersion:
    """A row of `available_versions`."""
    return LibraryVersion(
        version=row.version,
        file_id=row.file_id,
        mime_type=row.file_type,
        size=row.file_size or 0,
        title=row.title,
        reason=row.version_reason,
        created_at=row.created_at,
        created_by_user_id=row.created_by_user_id,
        created_by_email=row.email,
        created_by_name=row.author_name,
        restored_from_version=row.restored_from_version,
        made_by_onyx=row.created_by_user_id is None,
        on_behalf_of_user_id=row.on_behalf_of_user_id,
        on_behalf_of_email=row.for_user_email,
        on_behalf_of_name=row.for_user_name,
        chat_session_id=row.chat_session_id,
    )
