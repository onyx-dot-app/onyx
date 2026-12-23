from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import IO, Literal, NoReturn, Tuple
from uuid import UUID, uuid4

from pydantic import TypeAdapter
from sqlalchemy import (
    Integer,
    Row,
    String,
    Text,
    and_,
    any_,
    bindparam,
    case,
    cast,
    delete,
    desc,
    event,
    exists,
    false,
    func,
    literal,
    nullsfirst,
    or_,
    select,
    true,
    tuple_,
    update,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.exc import MultipleResultsFound
from sqlalchemy.orm import (
    InstrumentedAttribute,
    Session,
    aliased,
    joinedload,
    load_only,
    selectinload,
)
from sqlalchemy.sql.expression import ColumnElement
from sqlalchemy.sql.selectable import CTE, LateralFromClause, Select

from onyx.agents.models import (
    CompactionCheckpoint,
    InputSource,
    MessageDelivery,
    RunFailureKind,
    RunStatus,
)
from onyx.chat.errors import chat_error
from onyx.chat.mention_models import PickedSkillMessage, RecordedMention
from onyx.chat.models import (
    ChatBranch,
    HistoryLink,
    MessageRendering,
    PresentationMode,
    ResponseAncestry,
    SessionAncestor,
    read_message_rendering,
)
from onyx.configs.chat_configs import HARD_DELETE_CHATS
from onyx.configs.constants import (
    ANONYMOUS_USER_UUID,
    CHAT_ARTIFACT_INDEX_MAX_ATTEMPTS,
    FileOrigin,
    MessageType,
)
from onyx.context.search.models import InferenceSection, SavedSearchDoc
from onyx.context.search.models import SearchDoc as ServerSearchDoc
from onyx.db.chat_artifact_sql import (
    artifact_has_version,
    artifact_in_my_files,
    chat_file_of,
    holds_terms,
    newest_available_version,
    select_newest_version,
)
from onyx.db.document_set import require_document_set_access
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ChatArtifactIndexStatus,
    IncognitoRecordMode,
    UserFileStatus,
    record_mode_persists_content,
)
from onyx.db.library_access import (
    hidden_from_search,
    owns_library_item,
)
from onyx.db.library_changes import change_values
from onyx.db.library_checkouts import move_checkout_after_submit
from onyx.db.library_on_behalf import OnBehalfSave, OnBehalfSaved
from onyx.db.library_placement import (
    lock_folder_for_rename,
    place_in_folder,
    require_owner_under_lock,
)
from onyx.db.library_types import ItemKind, LibraryVersion
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatInput,
    ChatMessage,
    ChatMessage__SearchDoc,
    ChatSession,
    ChatSessionSharedStatus,
    FileRecord,
    LibraryFolder,
    Persona,
    ScheduledTaskRun,
    ToolCall,
    User,
    UserFile,
)
from onyx.db.models import SearchDoc as DBSearchDoc
from onyx.db.persona import get_best_persona_id_for_user
from onyx.db.seeding.mock_ids import allows_model_history, is_mock_chat_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_processing.file_types import PDF_MIME_TYPE
from onyx.file_store.constants import (
    AGENT_CHECKPOINT_FILE_PREFIX,
    ARTIFACT_TEXT_FILE_PREFIX,
)
from onyx.file_store.file_store import (
    get_default_file_store,
)
from onyx.file_store.models import FileDescriptor
from onyx.file_store.staging import delete_files_best_effort
from onyx.indexing.models import ChatArtifactIndexInput
from onyx.llm.models import GenerationRequestParams, TextContent, ThinkingContent
from onyx.llm.override_models import LLMOverride, PromptOverride
from onyx.server.query_and_chat.models import (
    AUTO_PLACE_AFTER_LATEST_MESSAGE,
    ChatMessageDetail,
)
from onyx.server.query_and_chat.streaming_models import StreamingError
from onyx.tools.models import CustomToolCallSummary, IntegrationEntry, ToolOptions
from onyx.tools.tool_implementations.code_mode.models import CodeModeExecutionResult
from onyx.tools.tool_implementations.sandbox.models import (
    ARTIFACT_CURSOR,
    ARTIFACT_TYPE_EXTENSIONS,
    ArtifactAtPath,
    ArtifactById,
    ArtifactCursor,
    ArtifactInFolder,
    ArtifactNotFound,
    ArtifactSort,
    ArtifactTarget,
    ArtifactVersionConflict,
    KeptTitle,
    LibraryListFilters,
    ListedArtifact,
    PublishedFile,
    PublishedFileView,
    SortOrder,
    artifact_type,
    artifact_url,
    published_display_path,
    shown_artifact,
)
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import sanitize_string

logger = setup_logger()

FILE_CLEANUP_BATCH_SIZE = 500
MAX_AGENT_HISTORY_RUNS = 512
MAX_AGENT_DEPTH = 8
MAX_CONVERSATION_MESSAGES = 8192
CHAT_RESPONSE_STATEMENT_TIMEOUT_MS = 30_000
CHAT_RESPONSE_LOCK_TIMEOUT_MS = 5_000


def visible_chat_messages_filter() -> ColumnElement[bool]:
    """Exclude context summaries from public chat history."""
    return ChatMessage.message_type != MessageType.SUMMARY


def session_descendants(root_id: UUID | None = None) -> CTE:
    """Map conversations to their policy-owning root for lifecycle queries."""
    roots = select(
        ChatSession.id, ChatSession.id.label("root_id"), ChatSession.time_created
    ).where(ChatSession.spawned_by_message_id.is_(None))
    if root_id is not None:
        roots = roots.where(ChatSession.id == root_id)
    descendants = roots.cte("session_descendants", recursive=True)
    # UNION stops traversal if corrupt ancestry repeats a row.
    return descendants.union(
        select(ChatSession.id, descendants.c.root_id, ChatSession.time_created)
        .select_from(ChatSession)
        .join(ChatMessage, ChatMessage.id == ChatSession.spawned_by_message_id)
        .join(descendants, ChatMessage.chat_session_id == descendants.c.id)
    )


def get_latest_chat_message_id(
    chat_session_id: UUID, db_session: Session
) -> int | None:
    """The id of the session's newest message, on any branch. It rises with
    each question, answer and regeneration."""
    return db_session.scalar(
        select(func.max(ChatMessage.id)).where(
            ChatMessage.chat_session_id == chat_session_id
        )
    )


def _chat_session_query(
    chat_session_id: UUID,
    user_id: UUID | None,
    *,
    is_shared: bool = False,
    eager_load_persona: bool = False,
) -> Select[tuple[ChatSession]]:
    stmt = select(ChatSession).where(
        ChatSession.id == chat_session_id, ChatSession.spawned_by_message_id.is_(None)
    )

    if eager_load_persona:
        stmt = stmt.options(
            joinedload(ChatSession.persona).options(
                selectinload(Persona.tools),
                selectinload(Persona.user_files),
                selectinload(Persona.document_sets),
                selectinload(Persona.attached_documents),
                selectinload(Persona.hierarchy_nodes),
            ),
            joinedload(ChatSession.project),
        )

    if is_shared:
        # Deleting does not unshare, so a shared reader must never see a tombstone.
        # `include_deleted` is for the owner/admin path only.
        stmt = stmt.where(
            ChatSession.shared_status == ChatSessionSharedStatus.PUBLIC,
            ChatSession.deleted.is_(False),
        )
    else:
        # if user_id is None, assume this is an admin who should be able
        # to view all chat sessions
        if user_id is not None:
            stmt = stmt.where(
                or_(ChatSession.user_id == user_id, ChatSession.user_id.is_(None))
            )

    return stmt


def _require_chat_session(
    chat_session: ChatSession | None, *, include_deleted: bool = False
) -> ChatSession:
    if not chat_session:
        raise ValueError("Invalid Chat Session ID provided")

    if not include_deleted and chat_session.deleted:
        raise ValueError("Chat session has been deleted")

    return chat_session


def get_chat_session_by_id(
    chat_session_id: UUID,
    user_id: UUID | None,
    db_session: Session,
    include_deleted: bool = False,
    is_shared: bool = False,
    eager_load_persona: bool = False,
) -> ChatSession:
    stmt = _chat_session_query(
        chat_session_id,
        user_id,
        is_shared=is_shared,
        eager_load_persona=eager_load_persona,
    )
    return _require_chat_session(
        db_session.execute(stmt).scalar_one_or_none(), include_deleted=include_deleted
    )


def _owned_chat_query(
    chat_session_id: UUID | str, user_id: UUID
) -> Select[tuple[ChatSession]]:
    return select(ChatSession).where(
        ChatSession.id == chat_session_id,
        ChatSession.user_id == user_id,
        ChatSession.spawned_by_message_id.is_(None),
    )


def get_owned_chat_session(
    chat_session_id: UUID | str, user_id: UUID, db_session: Session
) -> ChatSession | None:
    """Read a root session with this exact owner, including deleted sessions."""
    return db_session.scalar(_owned_chat_query(chat_session_id, user_id))


def is_live_chat_of_user(
    db_session: Session, *, chat_session_id: UUID, user_id: UUID
) -> bool:
    """True for a root chat of the user that is not deleted."""
    chat = get_owned_chat_session(chat_session_id, user_id, db_session)
    return chat is not None and not chat.deleted


def set_chat_session_use_chrome(
    db_session: Session, chat_session_id: UUID, user_id: UUID, use_chrome: bool
) -> None:
    """Set the "Your Chrome" switch of a root chat that the user owns."""
    updated = db_session.scalar(
        update(ChatSession)
        .where(
            ChatSession.id == chat_session_id,
            ChatSession.user_id == user_id,
            ChatSession.deleted.is_(False),
            ChatSession.spawned_by_message_id.is_(None),
        )
        .values(use_chrome=use_chrome)
        .returning(ChatSession.id)
    )
    # Turning off must still let the caller revoke the browser grant.
    if updated is None and use_chrome:
        raise OnyxError(OnyxErrorCode.SESSION_NOT_FOUND, "Chat session not found")
    db_session.commit()


def get_chat_session_for_user(
    db_session: Session, chat_session_id: UUID, user_id: UUID
) -> ChatSession | None:
    """The chat when it is the user's and is not deleted."""
    return db_session.scalar(
        select(ChatSession).where(
            ChatSession.id == chat_session_id,
            ChatSession.user_id == user_id,
            ChatSession.deleted.is_(False),
        )
    )


def get_chat_sessions_by_slack_thread_id(
    slack_thread_id: str,
    user_id: UUID | None,
    db_session: Session,
) -> Sequence[ChatSession]:
    stmt = select(ChatSession).where(
        ChatSession.slack_thread_id == slack_thread_id,
        ChatSession.spawned_by_message_id.is_(None),
    )
    if user_id is not None:
        stmt = stmt.where(
            or_(ChatSession.user_id == user_id, ChatSession.user_id.is_(None))
        )
    return db_session.scalars(stmt).all()


def get_incognito_session_ids_for_user(
    user_id: UUID, db_session: Session
) -> list[UUID]:
    return list(
        db_session.scalars(
            select(ChatSession.id).where(
                ChatSession.user_id == user_id,
                ChatSession.spawned_by_message_id.is_(None),
                ChatSession.incognito_record_mode.is_not(None),
            )
        )
    )


def content_persisting_sessions_filter() -> ColumnElement[bool]:
    """Ordinary chats plus incognito modes that persist content. Content-free
    sessions have no message content to show on any history surface."""
    persisting = [m for m in IncognitoRecordMode if m.persists_content]
    return ChatSession.incognito_record_mode.is_(
        None
    ) | ChatSession.incognito_record_mode.in_(persisting)


# Retrieves chat sessions by user
# Chat sessions do not include onyxbot flows
def not_a_scheduled_run_chat() -> ColumnElement[bool]:
    """Excludes the hidden chat that a scheduled task run made. The history
    list, chat search and delete-all leave those chats out."""
    return ~exists().where(ScheduledTaskRun.chat_session_id == ChatSession.id)


def get_chat_sessions_by_user(
    user_id: UUID | None,
    deleted: bool | None,
    db_session: Session,
    limit: int = 50,
    before: datetime | None = None,
    after: datetime | None = None,
    project_id: int | None = None,
    only_non_project_chats: bool = False,
    include_failed_chats: bool = False,
    exclude_incognito: bool = False,
    exclude_content_free: bool = False,
    include_scheduled_runs: bool = False,
    for_model: bool = False,
) -> list[ChatSession]:
    """The user's own root chats, newest update first: at most `limit` (all
    when 0) after the filters. Failed chats are left out unless
    `include_failed_chats`, and scheduled task runs unless
    `include_scheduled_runs`."""
    stmt = (
        select(ChatSession)
        .where(ChatSession.user_id == user_id)
        .where(ChatSession.spawned_by_message_id.is_(None))
        .where(ChatSession.onyxbot_flow.is_(False))
        .order_by(desc(ChatSession.time_updated), desc(ChatSession.id))
    )
    if not include_scheduled_runs:
        stmt = stmt.where(not_a_scheduled_run_chat())
    if for_model:
        stmt = stmt.where(allows_model_history(ChatSession.id))

    # The two exclusions are independent because the surfaces differ: the owner
    # sees none of their incognito sessions, while a workspace surface keeps the
    # full-history ones and drops only those with no content to show.
    if exclude_incognito:
        stmt = stmt.where(ChatSession.incognito_record_mode.is_(None))

    if exclude_content_free:
        stmt = stmt.where(content_persisting_sessions_filter())

    if deleted is not None:
        stmt = stmt.where(ChatSession.deleted == deleted)

    if before is not None:
        stmt = stmt.where(ChatSession.time_updated < before)

    if after is not None:
        stmt = stmt.where(ChatSession.time_updated > after)

    if project_id is not None:
        stmt = stmt.where(ChatSession.project_id == project_id)
    elif only_non_project_chats:
        stmt = stmt.where(ChatSession.project_id.is_(None))

    if include_failed_chats or not limit:
        sessions = list(
            db_session.execute(stmt.limit(limit) if limit else stmt).scalars().all()
        )
        if include_failed_chats:
            return sessions
        return _without_failed_chats(sessions, db_session)
    # A failed chat cannot be left out in SQL without a correlated scan of
    # chat_message, so read pages until `limit` chats remain.
    chat_sessions: list[ChatSession] = []
    offset = 0
    while len(chat_sessions) < limit:
        page = list(
            db_session.execute(stmt.offset(offset).limit(limit)).scalars().all()
        )
        chat_sessions += _without_failed_chats(page, db_session)
        if len(page) < limit:
            break
        offset += limit
    return chat_sessions[:limit]


def _without_failed_chats(
    chat_sessions: list[ChatSession], db_session: Session
) -> list[ChatSession]:
    """The sessions without failed ones: those older than five minutes with
    only SYSTEM messages. A separate query, not a correlated EXISTS subquery,
    which scans all of chat_message."""
    leeway = datetime.now(timezone.utc) - timedelta(minutes=5)
    session_ids = [cs.id for cs in chat_sessions if cs.time_created < leeway]
    if not session_ids:
        return chat_sessions
    valid_session_ids = set(
        db_session.execute(
            select(ChatMessage.chat_session_id)
            .where(ChatMessage.chat_session_id.in_(session_ids))
            .where(ChatMessage.message_type != MessageType.SYSTEM)
            .distinct()
        )
        .scalars()
        .all()
    )
    return [
        cs
        for cs in chat_sessions
        if cs.time_created >= leeway or cs.id in valid_session_ids
    ]


def delete_orphaned_search_docs(db_session: Session) -> None:
    orphaned_docs = (
        db_session.query(DBSearchDoc)
        .outerjoin(ChatMessage__SearchDoc)
        .filter(ChatMessage__SearchDoc.chat_message_id.is_(None))
        .all()
    )
    for doc in orphaned_docs:
        db_session.delete(doc)
    db_session.commit()


def lock_chat_artifact_version_files(
    db_session: Session, *conditions: ColumnElement[bool]
) -> list[tuple[str, str | None, str | None]]:
    """(file_id, thumbnail_file_id, preview_file_id) of the artifact versions
    that match `conditions` (on ChatArtifactVersion and ChatArtifact), in
    version order. The version rows stay locked until the transaction ends.
    A delete reads a version's files with this in the transaction that
    removes the version, so a concurrent link_chat_file_preview waits, then
    finds no version and deletes its own copy."""
    return list(
        db_session.execute(
            select(
                ChatArtifactVersion.file_id,
                ChatArtifactVersion.thumbnail_file_id,
                ChatArtifactVersion.preview_file_id,
            )
            .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
            .where(*conditions)
            .order_by(ChatArtifactVersion.artifact_id, ChatArtifactVersion.version)
            .with_for_update(of=ChatArtifactVersion)
        ).tuples()
    )


def delete_chat_artifact_files(file_ids: Sequence[str]) -> None:
    """Delete the published files `file_ids` (ChatArtifactVersion.file_id),
    each with its version's thumbnail and preview PDF and its cached text,
    the file last: its delete cascades to its version, which links the
    others. The file's delete runs in the transaction that locked its version
    and found no linked file left (lock_chat_artifact_version_files), so a
    preview that an open links meanwhile is deleted too, or never linked. A
    failed delete keeps the file and version, so a later hard chat delete
    retries them all. Raises the first failure after it tries every file.

    This is the cleanup of one version. The search index holds one document
    for each artifact, not each version, so the callers that remove artifact
    rows delete them from the index after their commit
    (indexing/chat_artifact_index.py:delete_chat_artifacts_from_index)."""
    file_store = get_default_file_store()
    failures: list[Exception] = []
    for file_id in file_ids:
        try:
            tried: set[str] = set()
            while True:
                with get_session_with_current_tenant() as db_session:
                    linked = [
                        linked_file_id
                        for _, *linked_file_ids in lock_chat_artifact_version_files(
                            db_session, ChatArtifactVersion.file_id == file_id
                        )
                        for linked_file_id in linked_file_ids
                        if linked_file_id is not None
                    ]
                    kept = tried.intersection(linked)
                    if kept:
                        raise RuntimeError(
                            f"The file store kept the linked files {sorted(kept)}"
                        )
                    if not linked:
                        file_store.delete_file(
                            file_id=f"{ARTIFACT_TEXT_FILE_PREFIX}{file_id}",
                            error_on_missing=False,
                        )
                        file_store.delete_file(
                            file_id=file_id,
                            error_on_missing=False,
                            db_session=db_session,
                        )
                        break
                # Their deletes clear the version's links, so they run after
                # the lock ends.
                for linked_file_id in linked:
                    tried.add(linked_file_id)
                    file_store.delete_file(
                        file_id=linked_file_id, error_on_missing=False
                    )
        except Exception as e:
            logger.warning(
                "Could not delete published file %s or its thumbnail or preview",
                file_id,
                exc_info=True,
            )
            failures.append(e)
    if failures:
        raise failures[0]


def _tool_result_file_ids(sessions: CTE, db_session: Session) -> list[str]:
    """The files that the saved tool results of ``sessions`` list, also
    those of the calls inside a code mode cell and the VM files that its
    image() calls saved."""
    file_ids: list[str] = []
    for result in db_session.scalars(
        select(ToolCall.result)
        .where(
            ToolCall.chat_session_id.in_(select(sessions.c.id)),
            ToolCall.result.is_not(None),
        )
        .execution_options(yield_per=FILE_CLEANUP_BATCH_SIZE)
    ):
        details = result.details if result is not None else None
        summaries = (
            [call.details for call in details.all_calls()]
            if isinstance(details, CodeModeExecutionResult)
            else [details]
        )
        file_ids.extend(
            file.file_id
            for summary in summaries
            if isinstance(summary, CustomToolCallSummary)
            for file in summary.files or []
        )
        if isinstance(details, CodeModeExecutionResult):
            file_ids.extend(
                image.file_id
                for window in details.windows()
                for image in window.images
                if image.saved
            )
    return file_ids


def delete_messages_and_files_from_chat_session(
    chat_session_id: UUID, db_session: Session
) -> None:
    # The index module imports this one.
    from onyx.indexing.chat_artifact_index import delete_chat_artifacts_from_index

    # The chat's published files, thumbnails and previews go before the
    # message files: a saved message lists a published file, whose delete
    # would drop the links to its thumbnail and preview. A failure stops the
    # delete, so the next hard delete finds what is left. A file in a Library
    # folder outlives its chat, so its blobs stay.
    delete_chat_artifact_files(
        db_session.scalars(
            select(ChatArtifactVersion.file_id)
            .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
            .where(
                ChatArtifact.chat_session_id == chat_session_id,
                ChatArtifact.folder_id.is_(None),
            )
        ).all()
    )

    descendants = session_descendants(chat_session_id)
    messages_with_files = (
        db_session.execute(
            select(ChatMessage.id, ChatMessage.files).where(
                ChatMessage.chat_session_id.in_(select(descendants.c.id)),
            )
        )
        .tuples()
        .yield_per(FILE_CLEANUP_BATCH_SIZE)
    )

    file_store = get_default_file_store()
    for batch in messages_with_files.partitions():
        file_ids = [
            file_info["id"]
            for _, files in batch
            for file_info in files or []
            if not file_info.get("user_file_id")
        ]
        # A file that is still a version, thumbnail or preview belongs to a
        # Library file of this chat, which keeps it, or to another chat's
        # artifact, which a replace from this chat versioned; that chat's
        # delete deletes it.
        kept = {
            file_id
            for row in db_session.execute(
                select(
                    ChatArtifactVersion.file_id,
                    ChatArtifactVersion.thumbnail_file_id,
                    ChatArtifactVersion.preview_file_id,
                ).where(
                    or_(
                        ChatArtifactVersion.file_id.in_(file_ids),
                        ChatArtifactVersion.thumbnail_file_id.in_(file_ids),
                        ChatArtifactVersion.preview_file_id.in_(file_ids),
                    )
                )
            )
            for file_id in row
        }
        for file_id in file_ids:
            if file_id not in kept:
                file_store.delete_file(file_id=file_id, error_on_missing=False)

    # The media files of tool results (an MCP result's images, audio and
    # blobs) are in no message: their saved tool calls list them.
    for file_id in _tool_result_file_ids(descendants, db_session):
        file_store.delete_file(file_id=file_id, error_on_missing=False)

    checkpoint_files = db_session.scalars(
        select(FileRecord.file_id)
        .where(
            FileRecord.file_id.startswith(
                f"{AGENT_CHECKPOINT_FILE_PREFIX}{chat_session_id}/"
            )
        )
        .execution_options(yield_per=FILE_CLEANUP_BATCH_SIZE)
    )
    for file_id in checkpoint_files:
        file_store.delete_file(file_id=file_id, error_on_missing=False)

    # The chat's artifact rows, whose versions went with their files. The
    # chat's delete only sets chat_session_id NULL, so a Library file (in a
    # folder) outlives its chat. The delete waits for an indexing task that
    # holds a row, so the index delete below comes after that write.
    removed_artifact_ids = list(
        db_session.scalars(
            delete(ChatArtifact)
            .where(
                ChatArtifact.chat_session_id.in_(select(descendants.c.id)),
                ChatArtifact.folder_id.is_(None),
            )
            .returning(ChatArtifact.id)
        )
    )

    # Delete ChatMessage records - CASCADE constraints will automatically handle:
    # - ChatMessage__StandardAnswer relationship records
    db_session.execute(
        delete(ChatMessage).where(
            ChatMessage.chat_session_id.in_(select(descendants.c.id))
        )
    )
    db_session.commit()

    delete_chat_artifacts_from_index(removed_artifact_ids)
    delete_orphaned_search_docs(db_session)


def create_chat_session__no_commit(
    db_session: Session,
    description: str | None,
    user_id: UUID | None,
    persona_id: int | None,  # Can be none if temporary persona is used
    llm_override: LLMOverride | None = None,
    prompt_override: PromptOverride | None = None,
    onyxbot_flow: bool = False,
    slack_thread_id: str | None = None,
    project_id: int | None = None,
    incognito_record_mode: IncognitoRecordMode | None = None,
    session_id: UUID | None = None,
) -> ChatSession:
    """A chat session flushed into the caller's transaction."""
    chat_session = ChatSession(
        # Caller-supplied only for incognito, where uploads name the session
        # before it exists so the server can verify them.
        **({"id": session_id} if session_id is not None else {}),
        user_id=user_id,
        persona_id=persona_id,
        description=description,
        llm_override=llm_override,
        prompt_override=prompt_override,
        onyxbot_flow=onyxbot_flow,
        slack_thread_id=slack_thread_id,
        project_id=project_id,
        incognito_record_mode=incognito_record_mode,
    )
    db_session.add(chat_session)
    db_session.flush()
    return chat_session


def create_chat_session(
    db_session: Session,
    description: str | None,
    user_id: UUID | None,
    persona_id: int | None,  # Can be none if temporary persona is used
    llm_override: LLMOverride | None = None,
    prompt_override: PromptOverride | None = None,
    onyxbot_flow: bool = False,
    slack_thread_id: str | None = None,
    project_id: int | None = None,
    incognito_record_mode: IncognitoRecordMode | None = None,
    session_id: UUID | None = None,
) -> ChatSession:
    chat_session = create_chat_session__no_commit(
        db_session,
        description,
        user_id,
        persona_id,
        llm_override=llm_override,
        prompt_override=prompt_override,
        onyxbot_flow=onyxbot_flow,
        slack_thread_id=slack_thread_id,
        project_id=project_id,
        incognito_record_mode=incognito_record_mode,
        session_id=session_id,
    )
    db_session.commit()
    return chat_session


def duplicate_chat_session_for_user_from_slack(
    db_session: Session,
    user: User,
    chat_session_id: UUID,
) -> ChatSession:
    """
    This takes a chat session id for a session in Slack and:
    - Creates a new chat session in the DB
    - Tries to copy the persona from the original chat session
        (if it is available to the user clicking the button)
    - Sets the user to the given user (if provided)
    """
    try:
        chat_session = get_chat_session_by_id(
            chat_session_id=chat_session_id,
            user_id=None,
            db_session=db_session,
        )
    except ValueError:
        chat_session = None
    # The copy can use a live model, so it cannot inherit a local-only transcript.
    if (
        chat_session is None
        or is_mock_chat_id(chat_session.id)
        or chat_session.user_id not in (None, user.id, UUID(ANONYMOUS_USER_UUID))
    ):
        raise OnyxError(
            OnyxErrorCode.SESSION_NOT_FOUND, "Invalid Chat Session ID provided"
        )
    if chat_session.incognito_record_mode is not None:
        raise ValueError("Incognito chat sessions cannot be duplicated")

    new_persona_id = get_best_persona_id_for_user(
        db_session=db_session,
        user=user,
        persona_id=chat_session.persona_id,
    )

    return create_chat_session(
        db_session=db_session,
        user_id=user.id,
        persona_id=new_persona_id,
        # Set this to empty string so the frontend will force a rename
        description="",
        llm_override=chat_session.llm_override,
        prompt_override=chat_session.prompt_override,
        # Chat is in UI now so this is false
        onyxbot_flow=False,
        slack_thread_id=None,
    )


def lock_chat_session_for_edit(
    db_session: Session, user_id: UUID | None, chat_session_id: UUID
) -> ChatSession:
    stmt = _chat_session_query(chat_session_id, user_id)
    return _require_chat_session(_lock_chat_session(db_session, stmt))


def update_chat_session(
    db_session: Session,
    user_id: UUID | None,
    chat_session_id: UUID,
    description: str | None = None,
    sharing_status: ChatSessionSharedStatus | None = None,
) -> ChatSession:
    chat_session = lock_chat_session_for_edit(db_session, user_id, chat_session_id)

    # A title is conversation-derived, so a content-free session never stores
    # one. Enforced here rather than at each caller: auto-naming, manual
    # rename, and the patch endpoint all write through this.
    if description is not None and record_mode_persists_content(
        chat_session.incognito_record_mode
    ):
        chat_session.description = description
    if sharing_status is not None:
        chat_session.shared_status = sharing_status

    db_session.commit()

    return chat_session


def save_generated_chat_session_name(
    db_session: Session,
    user_id: UUID | None,
    chat_session_id: UUID,
    expected_name: str | None,
    name: str,
) -> bool:
    """Save a generated name only while the chat still has `expected_name`
    (None means no name yet), so a rename made during generation wins.
    Returns whether the name was saved."""
    if expected_name:
        name_unchanged = ChatSession.description == expected_name
    else:
        name_unchanged = or_(
            ChatSession.description.is_(None), ChatSession.description == ""
        )
    statement = (
        update(ChatSession)
        .where(
            ChatSession.id == chat_session_id,
            ChatSession.deleted.is_(False),
            name_unchanged,
        )
        .values(description=name)
        .returning(ChatSession.id)
    )
    if user_id is not None:
        statement = statement.where(ChatSession.user_id == user_id)
    saved_id = db_session.execute(statement).scalar_one_or_none()
    db_session.commit()
    return saved_id is not None


def delete_all_chat_sessions_for_user(
    user: User, db_session: Session, hard_delete: bool = HARD_DELETE_CHATS
) -> list[UUID]:
    """Returns the ids of the chat sessions that were not deleted before. The
    chats' Library files stay with their index documents; a hard delete
    removes the rest (delete_messages_and_files_from_chat_session)."""
    user_id = user.id

    chat_sessions = (
        db_session.query(ChatSession)
        .filter(
            ChatSession.user_id == user_id,
            ChatSession.onyxbot_flow.is_(False),
            not_a_scheduled_run_chat(),
            ChatSession.spawned_by_message_id.is_(None),
        )
        .all()
    )
    chat_session_ids = [chat_session.id for chat_session in chat_sessions]
    newly_deleted_ids = [
        chat_session.id for chat_session in chat_sessions if not chat_session.deleted
    ]

    # Only the sessions read above: one that a concurrent request creates now
    # stays, instead of going without its cleanup.
    if hard_delete:
        for chat_session_id in chat_session_ids:
            delete_messages_and_files_from_chat_session(chat_session_id, db_session)
        db_session.execute(
            delete(ChatSession).where(ChatSession.id.in_(chat_session_ids))
        )
    else:
        db_session.execute(
            update(ChatSession)
            .where(ChatSession.id.in_(chat_session_ids))
            .values(deleted=True)
        )

    db_session.commit()
    return newly_deleted_ids


def delete_chat_session(
    user_id: UUID | None,
    chat_session_id: UUID,
    db_session: Session,
    include_deleted: bool = False,
    hard_delete: bool = HARD_DELETE_CHATS,
) -> None:
    """The chat's Library files stay with their index documents; a hard
    delete removes the rest (delete_messages_and_files_from_chat_session)."""
    chat_session = get_chat_session_by_id(
        chat_session_id=chat_session_id,
        user_id=user_id,
        db_session=db_session,
        include_deleted=include_deleted,
    )

    if chat_session.deleted and not include_deleted:
        raise ValueError("Cannot delete an already deleted chat session")

    if hard_delete:
        delete_messages_and_files_from_chat_session(chat_session_id, db_session)
        db_session.execute(delete(ChatSession).where(ChatSession.id == chat_session_id))
    else:
        chat_session.deleted = True

    db_session.commit()


def get_chat_sessions_older_than(
    days_old: float, db_session: Session, limit: int | None = None
) -> list[tuple[UUID | None, UUID]]:
    """
    Retrieves chat sessions whose last activity is older than a specified number of days.

    "Last activity" is the time of the most recent message in the session, so an
    old session that is still being used is retained. Sessions without any messages
    fall back to their creation time.

    Args:
        days_old: The number of days to consider as "old".
        db_session: The database session.
        limit: Optional cap on the number of sessions returned. When set, the
            oldest sessions are returned first so callers can drain the backlog
            in bounded batches without loading every matching row at once.

    Returns:
        A list of tuples, where each tuple contains the user_id (can be None) and the chat_session_id of an old chat session.
    """

    cutoff_time = datetime.now(tz=timezone.utc) - timedelta(days=days_old)
    descendants = session_descendants()
    last_activity = func.greatest(
        func.max(ChatMessage.time_sent), func.max(descendants.c.time_created)
    )
    stmt = (
        select(ChatSession.user_id, ChatSession.id)
        .join(descendants, descendants.c.root_id == ChatSession.id)
        .outerjoin(ChatMessage, ChatMessage.chat_session_id == descendants.c.id)
        .where(ChatSession.spawned_by_message_id.is_(None))
        .group_by(ChatSession.id, ChatSession.user_id)
        .having(last_activity < cutoff_time)
    )
    if limit is not None:
        stmt = stmt.order_by(last_activity.asc()).limit(limit)
    old_sessions: Sequence[Row[Tuple[UUID | None, UUID]]] = db_session.execute(
        stmt
    ).fetchall()

    returned_sessions: list[tuple[UUID | None, UUID]] = [
        (user_id, session_id) for user_id, session_id in old_sessions
    ]

    return returned_sessions


def get_chat_message(
    chat_message_id: int,
    user_id: UUID | None,
    db_session: Session,
) -> ChatMessage:
    stmt = (
        select(ChatMessage)
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .where(
            ChatMessage.id == chat_message_id,
            ChatSession.spawned_by_message_id.is_(None),
            visible_chat_messages_filter(),
        )
    )

    result = db_session.execute(stmt)
    chat_message = result.scalar_one_or_none()

    if not chat_message:
        raise ValueError("Invalid Chat Message specified")

    chat_user = chat_message.chat_session.user
    expected_user_id = chat_user.id if chat_user is not None else None

    if expected_user_id != user_id:
        logger.error(
            "User %s tried to fetch a chat message that does not belong to them",
            user_id,
        )
        raise ValueError("Chat message does not belong to user")

    return chat_message


def get_chat_session_by_message_id(
    db_session: Session,
    message_id: int,
) -> ChatSession:
    """
    Should only be used for Slack
    Get the chat session associated with a specific message ID
    Note: this ignores permission checks.
    """
    stmt = (
        select(ChatMessage)
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .where(
            ChatMessage.id == message_id,
            ChatSession.spawned_by_message_id.is_(None),
            visible_chat_messages_filter(),
        )
    )

    result = db_session.execute(stmt)
    chat_message = result.scalar_one_or_none()

    if chat_message is None:
        raise ValueError(
            f"Unable to find chat session associated with message ID: {message_id}"
        )

    return chat_message.chat_session


def get_chat_messages_by_sessions(
    chat_session_ids: list[UUID],
    user_id: UUID | None,
    db_session: Session,
    skip_permission_check: bool = False,
    prefetch_response_items: bool = False,
) -> Sequence[ChatMessage]:
    if not skip_permission_check:
        for chat_session_id in chat_session_ids:
            get_chat_session_by_id(
                chat_session_id=chat_session_id, user_id=user_id, db_session=db_session
            )
    stmt = (
        select(ChatMessage)
        .options(
            selectinload(ChatMessage.search_docs),
        )
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .where(
            ChatSession.spawned_by_message_id.is_(None), visible_chat_messages_filter()
        )
        .where(ChatMessage.chat_session_id.in_(chat_session_ids))
        .order_by(nullsfirst(ChatMessage.parent_message_id))
    )
    if prefetch_response_items:
        stmt = stmt.options(selectinload(ChatMessage.response_items))
    return db_session.execute(stmt).scalars().all()


def add_chats_to_session_from_slack_thread(
    db_session: Session,
    slack_chat_session_id: UUID,
    new_chat_session_id: UUID,
) -> None:
    """Copy displayed conversation content and commit the new message tree."""
    source_session = db_session.get(ChatSession, slack_chat_session_id)
    if source_session and source_session.incognito_record_mode is not None:
        raise ValueError("Incognito chat sessions cannot be duplicated")
    new_root_message = get_or_create_root_message(
        chat_session_id=new_chat_session_id,
        db_session=db_session,
    )

    for chat_message in get_chat_messages_by_sessions(
        chat_session_ids=[slack_chat_session_id],
        user_id=None,  # Ignore user permissions for this
        db_session=db_session,
        skip_permission_check=True,
        prefetch_response_items=True,
    ):
        if chat_message.message_type == MessageType.SYSTEM:
            continue
        reasoning = get_chat_message_reasoning(chat_message)
        new_root_message = create_new_chat_message(
            db_session=db_session,
            chat_session_id=new_chat_session_id,
            parent_message=new_root_message,
            message=chat_message.message,
            # The copy has no tool calls, and each chat's delete deletes the
            # tool files that it lists, so the copy lists none.
            files=[
                file for file in chat_message.files or [] if not file.get("tool_output")
            ]
            or None,
            error=chat_message.error,
            token_count=chat_message.token_count,
            message_type=chat_message.message_type,
            reasoning_tokens=reasoning,
            commit=False,
        )
    db_session.commit()


def add_search_docs_to_chat_message(
    chat_message_id: int, search_doc_ids: list[int], db_session: Session
) -> None:
    """
    Link SearchDocs to a ChatMessage by creating entries in the chat_message__search_doc junction table.

    Args:
        chat_message_id: The ID of the chat message
        search_doc_ids: List of search document IDs to link
        db_session: The database session
    """
    for search_doc_id in search_doc_ids:
        chat_message_search_doc = ChatMessage__SearchDoc(
            chat_message_id=chat_message_id, search_doc_id=search_doc_id
        )
        db_session.add(chat_message_search_doc)


def add_search_docs_to_tool_call(
    tool_call_id: int, search_doc_ids: list[int], db_session: Session
) -> None:
    """
    Link SearchDocs to a ToolCall by creating entries in the tool_call__search_doc junction table.

    Args:
        tool_call_id: The ID of the tool call
        search_doc_ids: Search document IDs to link, in the order the tool
            returned them (stored as each link's position)
        db_session: The database session
    """
    from onyx.db.models import ToolCall__SearchDoc

    for position, search_doc_id in enumerate(search_doc_ids):
        tool_call_search_doc = ToolCall__SearchDoc(
            tool_call_id=tool_call_id,
            search_doc_id=search_doc_id,
            position=position,
        )
        db_session.add(tool_call_search_doc)


def get_chat_messages_by_session(
    chat_session_id: UUID,
    user_id: UUID | None,
    db_session: Session,
    skip_permission_check: bool = False,
    prefetch_top_two_level_tool_calls: bool = True,
    prefetch_message_details: bool = False,
    # Only the session replay reads tool call search docs; building chat
    # history for a new message does not, so it skips this load.
    prefetch_tool_call_search_docs: bool = False,
    # Load only these messages (one page of the session); None loads all.
    message_ids: Collection[int] | None = None,
    agent_session: bool = False,
) -> list[ChatMessage]:
    if not skip_permission_check:
        # bug if we ever call this expecting the permission check to not be skipped
        get_chat_session_by_id(
            chat_session_id=chat_session_id, user_id=user_id, db_session=db_session
        )

    stmt = (
        select(ChatMessage)
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .where(visible_chat_messages_filter())
        .where(ChatMessage.chat_session_id == chat_session_id)
        .order_by(nullsfirst(ChatMessage.parent_message_id))
    )
    if not agent_session:
        stmt = stmt.where(ChatSession.spawned_by_message_id.is_(None))
    if message_ids is not None:
        stmt = stmt.where(ChatMessage.id.in_(message_ids))

    if prefetch_message_details:
        stmt = stmt.options(
            selectinload(ChatMessage.response_items),
            selectinload(ChatMessage.chat_message_feedbacks),
            selectinload(ChatMessage.search_docs),
        )

    if prefetch_top_two_level_tool_calls:
        tool_call_loads = [selectinload(ToolCall.tool_call_children)]
        if prefetch_tool_call_search_docs:
            tool_call_loads.append(selectinload(ToolCall.search_docs))
        stmt = stmt.options(
            selectinload(ChatMessage.tool_calls).options(*tool_call_loads)
        )
        result = db_session.scalars(stmt).unique().all()
    else:
        result = db_session.scalars(stmt).all()

    return list(result)


def branch_message_ids(
    parent_by_id: Mapping[int, int | None],
    latest_child_by_id: Mapping[int, int | None],
    through: int | None = None,
) -> list[int]:
    """The ids of one branch of a session's messages, root first: the chain
    of `latest_child_message_id` from the root, or the ancestors of `through`
    and the chain of latest children below it. Empty when `through` is not one
    of the messages."""
    if through is None:
        start = next(
            (
                message_id
                for message_id, parent in parent_by_id.items()
                if parent is None
            ),
            None,
        )
    elif through in parent_by_id:
        start = through
    else:
        return []
    ancestors: list[int] = []
    # A corrupt chain that repeats an id ends the walk.
    seen: set[int] = set() if start is None else {start}
    ancestor = None if start is None else parent_by_id[start]
    while ancestor is not None and ancestor in parent_by_id and ancestor not in seen:
        seen.add(ancestor)
        ancestors.append(ancestor)
        ancestor = parent_by_id[ancestor]
    branch = ancestors[::-1]
    next_id = start
    while next_id is not None and next_id in latest_child_by_id:
        branch.append(next_id)
        next_id = latest_child_by_id[next_id]
        if next_id in seen:
            break
        if next_id is not None:
            seen.add(next_id)
    return branch


def get_chat_message_page_ids(
    chat_session_id: UUID,
    db_session: Session,
    limit: int,
    before_message_id: int | None = None,
    waiting_reply_ids: Collection[int] = (),
) -> tuple[set[int], bool]:
    """One page of a session's current branch, for paged loading.

    The page holds the last `limit` messages of the current branch (the chain
    of `latest_child_message_id` from the root), or of the part of it before
    `before_message_id`. It also holds every child of those messages, so a
    branch switcher and multi-model replies have their siblings, including the
    siblings of the first message of the next, newer page.

    The latest page also reaches back to the question of each of
    `waiting_reply_ids` that is on the branch, or a reply to it.

    Returns the message ids and whether the branch has older messages. A
    `before_message_id` that is not on the current branch gives an empty page.
    """
    rows = db_session.execute(
        select(
            ChatMessage.id,
            ChatMessage.parent_message_id,
            ChatMessage.latest_child_message_id,
        )
        .where(ChatMessage.chat_session_id == chat_session_id)
        .where(visible_chat_messages_filter())
    ).all()

    latest_child_by_id: dict[int, int | None] = {}
    parent_by_id: dict[int, int | None] = {}
    children_by_parent: dict[int, list[int]] = {}
    for message_id, parent_id, latest_child_id in rows:
        latest_child_by_id[message_id] = latest_child_id
        parent_by_id[message_id] = parent_id
        if parent_id is not None:
            children_by_parent.setdefault(parent_id, []).append(message_id)

    branch = branch_message_ids(parent_by_id, latest_child_by_id)

    if before_message_id is not None:
        # The branch changed since the client loaded this message.
        if before_message_id not in branch:
            return set(), False
        branch = branch[: branch.index(before_message_id)]

    start = max(len(branch) - limit, 0)
    if before_message_id is None and waiting_reply_ids:
        positions = {message_id: index for index, message_id in enumerate(branch)}
        start = min(
            [start]
            + [
                positions[message_id]
                for reply_id in waiting_reply_ids
                for message_id in (parent_by_id.get(reply_id), reply_id)
                if message_id in positions
            ]
        )
    page = branch[start:]
    page_ids = set(page)
    for message_id in page:
        page_ids.update(children_by_parent.get(message_id, []))
    return page_ids, start > 0


# An artifact's updated_at after a change: a change that waited on the row
# lock can have started before the one it waited for, so it never moves the
# time back.
_ARTIFACT_CHANGED_AT = func.greatest(ChatArtifact.updated_at, func.clock_timestamp())
_INDEX_PENDING = {"index_status": ChatArtifactIndexStatus.PENDING, "index_attempts": 0}
# After a change: a Library file waits for its indexing task; a chat file
# has no search document.
_INDEX_AFTER_CHANGE = {
    "index_status": case(
        (ChatArtifact.root_id.is_(None), ChatArtifactIndexStatus.REMOVED),
        else_=ChatArtifactIndexStatus.PENDING,
    ),
    "index_attempts": 0,
}


def _delete_versionless_artifacts(
    db_session: Session, *where: ColumnElement[bool]
) -> list[UUID]:
    """Delete the artifacts matching `where` that have no version, and return
    their ids. The lock waits for a concurrent publish of an artifact to
    commit, and the delete's new snapshot then sees its version."""
    db_session.execute(
        select(ChatArtifact.id)
        .where(*where)
        .order_by(ChatArtifact.id)
        .with_for_update()
    )
    return list(
        db_session.scalars(
            delete(ChatArtifact)
            .where(
                *where,
                ~artifact_has_version(),
            )
            .returning(ChatArtifact.id)
        )
    )


def _check_user_save(
    target: ArtifactTarget,
    *,
    rename: bool,
    actor_user_id: UUID | None,
    on_behalf: OnBehalfSave | None,
) -> None:
    """ValueError unless the arguments fit a save by a user or for a user.
    Runs before the save writes a byte."""
    if actor_user_id is None and on_behalf is None:
        return
    if actor_user_id is not None and on_behalf is not None:
        raise ValueError("A save takes actor_user_id or on_behalf, not both")
    # A user renames a Library file through rename_item, which checks the
    # name; a user cannot save to a chat path.
    if rename or isinstance(target, ArtifactAtPath):
        raise ValueError("A user's save takes no rename or chat path")
    if on_behalf is not None and not isinstance(target, ArtifactById):
        raise ValueError("A save for a user takes a file by its ID")


def _checked_user(
    db_session: Session, actor_user_id: UUID | None, on_behalf: OnBehalfSave | None
) -> User | None:
    """The user who must own the file that a save changes: the user who
    saves, or the user that Onyx saves for; None when Onyx saves from a
    chat. ValueError when
    the chat of `on_behalf` is not a live root chat of its user."""
    user_id = actor_user_id if on_behalf is None else on_behalf.user_id
    if user_id is None:
        return None
    user = db_session.get(User, user_id)
    if user is None:
        raise ValueError(f"No user {user_id}")
    # The version tag lets the readers of the chat read the version, and the
    # feed gives the chat of the change row.
    if (
        on_behalf is not None
        and on_behalf.chat_session_id is not None
        and not is_live_chat_of_user(
            db_session, chat_session_id=on_behalf.chat_session_id, user_id=user_id
        )
    ):
        raise ValueError(f"No chat {on_behalf.chat_session_id} of the user")
    return user


def save_chat_artifact(
    content: bytes,
    *,
    name: str,
    mime_type: str,
    title: str | None | KeptTitle,
    thumbnail: bytes | None,
    preview_pdf: IO[bytes] | None,
    target: ArtifactTarget,
    expected_version: int | None = None,
    version_reason: str | None = None,
    rename: bool = False,
    actor_user_id: UUID | None = None,
    restored_from_version: int | None = None,
    on_behalf: OnBehalfSave | None = None,
) -> PublishedFile:
    """Save `content` as the next version of the artifact `target`: the root
    chat's artifact at a path (a new one is a chat file, not in the Library),
    an existing artifact (whose path stays; with `rename`, it takes `name`),
    or an upload into a folder (`library_placement.place_in_folder`). `actor_user_id` is the user who saves (None: Onyx);
    `on_behalf` is the save mode "Onyx for a user" (OnBehalfSave), whose
    change row goes in the same transaction; its save gives OnBehalfSaved. A user's save needs EDIT, which
    is checked under the file's row lock.

    With `expected_version`, raises ArtifactVersionConflict and keeps nothing
    unless that is the newest available version under the row lock (0: a new
    file). A gone artifact raises ArtifactNotFound. A versionless row is a stopped delete: a save at its path
    replaces it with a new artifact. A thumbnail or preview that fails to save
    is left out. A Library file becomes PENDING, and the caller sends its
    indexing task after this returns; a chat file has no search document."""
    from onyx.indexing.chat_artifact_index import delete_chat_artifacts_from_index

    _check_user_save(
        target, rename=rename, actor_user_id=actor_user_id, on_behalf=on_behalf
    )

    file_store = get_default_file_store()
    file_id = str(uuid4())

    def save_rendered(kind: str, save: Callable[[], str]) -> str | None:
        try:
            return save()
        except Exception:
            logger.warning(
                "Could not save the %s of published file %s",
                kind,
                file_id,
                exc_info=True,
            )
            return None

    thumbnail_file_id = (
        None
        if thumbnail is None
        else save_rendered(
            "thumbnail",
            lambda: file_store.save_file(
                content=BytesIO(thumbnail),
                display_name=f"{name} thumbnail",
                file_origin=FileOrigin.CHAT_ARTIFACT_THUMBNAIL,
                file_type="image/jpeg",
            ),
        )
    )
    preview_file_id = (
        None
        if preview_pdf is None
        else save_rendered("preview", lambda: save_chat_file_preview(preview_pdf, name))
    )
    saved: list[tuple[UUID, UUID | None, str | None, str | None, int, str | None]] = []
    # The generation of the checkout that the save moved (`copy_of_save`).
    moved_generations: list[int | None] = []
    stale_ids: list[UUID] = []

    def lock_existing(
        db_session: Session,
        artifact_id: UUID,
        *,
        library: bool,
        in_folder: UUID | None = None,
    ) -> Row[tuple[UUID, UUID | None, str | None, str | None]]:
        # A user saves to a Library file; Onyx saves to a file also when its
        # chat is deleted. Either stays in `in_folder`, the folder that the
        # save locked.
        where_place: list[ColumnElement[bool]] = [
            ChatArtifact.folder_id == in_folder
            if in_folder is not None
            else ChatArtifact.folder_id.is_not(None)
            if library
            else true(),
        ]
        locked = db_session.execute(
            update(ChatArtifact)
            .where(
                ChatArtifact.id == artifact_id,
                *where_place,
                # A row without a version is a deleted artifact (as above).
                artifact_has_version(),
            )
            .values(
                updated_at=_ARTIFACT_CHANGED_AT,
                **_INDEX_AFTER_CHANGE,
                **({"name": name} if rename else {}),
            )
            .returning(
                ChatArtifact.id,
                ChatArtifact.chat_session_id,
                ChatArtifact.path,
                ChatArtifact.name,
            )
        ).one_or_none()
        if locked is None:
            raise ArtifactNotFound(artifact_id)
        return locked

    def add_version(db_session: Session) -> None:
        checked_user = _checked_user(db_session, actor_user_id, on_behalf)
        # The upsert or update locks the artifact's row until the commit, so
        # concurrent publishes of one artifact take turns, and the next
        # statements read the versions they committed.
        locked: Row[tuple[UUID, UUID | None, str | None, str | None]]
        version_chat_id: UUID | None
        if isinstance(target, ArtifactInFolder):
            if checked_user is None:
                raise ValueError("A save into a folder needs an actor")
            placement = place_in_folder(db_session, checked_user, target)
            if placement.existing_file_id is not None:
                locked = lock_existing(
                    db_session,
                    placement.existing_file_id,
                    library=True,
                    in_folder=placement.folder_id,
                )
            else:
                locked = db_session.execute(
                    postgresql.insert(ChatArtifact)
                    .values(
                        folder_id=placement.folder_id,
                        root_id=placement.root_id,
                        ancestor_ids=[*placement.ancestor_ids, placement.folder_id],
                        name=placement.name,
                    )
                    .returning(
                        ChatArtifact.id,
                        ChatArtifact.chat_session_id,
                        ChatArtifact.path,
                        ChatArtifact.name,
                    )
                ).one()
            version_chat_id = None
        elif isinstance(target, ArtifactAtPath):
            # A row without a version is what a delete that stopped after its
            # files leaves (delete_chat_artifact). The publish takes a new
            # artifact ID, so no link of the deleted artifact opens the new
            # file.
            stale_ids.extend(
                _delete_versionless_artifacts(
                    db_session,
                    ChatArtifact.chat_session_id == target.chat_session_id,
                    ChatArtifact.path == target.path,
                )
            )
            locked = db_session.execute(
                postgresql.insert(ChatArtifact)
                .values(
                    chat_session_id=target.chat_session_id,
                    user_id=select(ChatSession.user_id)
                    .where(ChatSession.id == target.chat_session_id)
                    .scalar_subquery(),
                    path=target.path,
                    index_status=ChatArtifactIndexStatus.REMOVED,
                )
                .on_conflict_do_update(
                    index_elements=[ChatArtifact.chat_session_id, ChatArtifact.path],
                    set_={"updated_at": _ARTIFACT_CHANGED_AT, **_INDEX_AFTER_CHANGE},
                )
                .returning(
                    ChatArtifact.id,
                    ChatArtifact.chat_session_id,
                    ChatArtifact.path,
                    ChatArtifact.name,
                )
            ).one()
            version_chat_id = locked.chat_session_id
        else:
            if checked_user is not None:
                require_owner_under_lock(
                    db_session,
                    checked_user,
                    target.artifact_id,
                    for_model=on_behalf is not None,
                    chat_session_id=None
                    if on_behalf is None
                    else on_behalf.chat_session_id,
                )
            locked = lock_existing(
                db_session,
                target.artifact_id,
                # A save for a user may change a chat file of its chat, which
                # the owner check above allowed.
                library=actor_user_id is not None,
                in_folder=lock_folder_for_rename(
                    db_session, target.artifact_id, name, rename=rename
                ),
            )
            # A version by a user or for a user did not come from the file's
            # chat, so the readers of that chat do not get it. A save for a
            # user names the chat whose readers get it, or none.
            version_chat_id = (
                locked.chat_session_id
                if checked_user is None
                else None
                if on_behalf is None
                else on_behalf.version_chat_id
            )
        chat_session_id = locked.chat_session_id
        path = locked.path
        # Onyx publishes from a chat: a file without a chat or a path (an
        # upload) has no chat publish target.
        if (
            checked_user is None
            and not isinstance(target, ArtifactInFolder)
            and (chat_session_id is None or path is None)
        ):
            raise ArtifactNotFound(locked.id)
        if expected_version is not None:
            current = db_session.scalar(select_newest_version(locked.id, "version"))
            if (current or 0) != expected_version:
                raise ArtifactVersionConflict(current or 0)
        change = change_values(
            None if on_behalf is None else on_behalf.chat_session_id,
            None if on_behalf is None else on_behalf.change,
        )
        version_table = ChatArtifactVersion.__table__
        version = db_session.execute(
            postgresql.insert(ChatArtifactVersion)
            .from_select(
                [
                    "artifact_id",
                    "version",
                    "file_id",
                    "title",
                    "thumbnail_file_id",
                    "preview_file_id",
                    "version_reason",
                    "chat_session_id",
                    "created_by_user_id",
                    "restored_from_version",
                    "on_behalf_of_user_id",
                    *change,
                ],
                select(
                    literal(locked.id),
                    func.coalesce(func.max(ChatArtifactVersion.version), 0) + 1,
                    literal(file_id),
                    select_newest_version(locked.id, "title").scalar_subquery()
                    if title is KeptTitle.NEWEST
                    else literal(title, Text()),
                    literal(thumbnail_file_id, String()),
                    literal(preview_file_id, String()),
                    literal(version_reason, Text()),
                    literal(version_chat_id, PGUUID(as_uuid=True)),
                    literal(actor_user_id, PGUUID(as_uuid=True)),
                    literal(restored_from_version, Integer()),
                    literal(
                        None if on_behalf is None else on_behalf.user_id,
                        PGUUID(as_uuid=True),
                    ),
                    *(
                        literal(value, version_table.c[name].type)
                        for name, value in change.items()
                    ),
                ).where(ChatArtifactVersion.artifact_id == locked.id),
            )
            .returning(ChatArtifactVersion.version, ChatArtifactVersion.title)
        ).one()
        copy_of_save = None if on_behalf is None else on_behalf.copy_of_save
        if (
            on_behalf is not None
            and copy_of_save is not None
            and on_behalf.chat_session_id is not None
        ):
            moved_generations.append(
                move_checkout_after_submit(
                    db_session,
                    chat_session_id=on_behalf.chat_session_id,
                    file_id=locked.id,
                    copy=copy_of_save,
                    new_base_version=version.version,
                )
            )
        saved.append(
            (
                locked.id,
                chat_session_id,
                path,
                locked.name,
                version.version,
                version.title,
            )
        )

    try:
        with get_session_with_current_tenant() as db_session:
            # save_file commits the session once, after it writes the file
            # record. The rows go in that transaction after the record, so
            # the upload holds no lock.
            event.listen(db_session, "before_commit", add_version, once=True)
            file_store.save_file(
                content=BytesIO(content),
                display_name=name,
                file_origin=FileOrigin.CHAT_ARTIFACT,
                file_type=mime_type,
                file_id=file_id,
                db_session=db_session,
            )
        if not saved:
            raise RuntimeError(
                f"save_file did not commit the session for published file {file_id}"
            )
    except BaseException:
        delete_files_best_effort(
            [
                rendered_file_id
                for rendered_file_id in (thumbnail_file_id, preview_file_id)
                if rendered_file_id is not None
            ],
            "unpublished thumbnail and preview",
        )
        raise
    delete_chat_artifacts_from_index(stale_ids)
    [(saved_artifact_id, chat_id, saved_path, saved_name, version, saved_title)] = saved
    published = PublishedFile(
        file_id=file_id,
        artifact_id=saved_artifact_id,
        version=version,
        chat_id=chat_id,
        name=saved_name or name,
        title=saved_title,
        path=saved_path,
        size=len(content),
        mime_type=mime_type,
        thumbnail_file_id=thumbnail_file_id,
    )
    if on_behalf is None:
        return published
    return OnBehalfSaved(
        **published.model_dump(),
        checkout_generation=next(iter(moved_generations), None),
    )


def _read_version_renders(
    stored_file_id: str,
) -> tuple[IO[bytes] | None, IO[bytes] | None]:
    """The thumbnail and the preview PDF of the version whose file is
    `stored_file_id`, open for a read; the caller closes them. A render that
    the version lacks or that fails to read is None."""
    file_store = get_default_file_store()
    with get_session_with_current_tenant() as db_session:
        rendered_file_ids = db_session.execute(
            select(
                ChatArtifactVersion.thumbnail_file_id,
                ChatArtifactVersion.preview_file_id,
            ).where(ChatArtifactVersion.file_id == stored_file_id)
        ).one_or_none()

    def read_rendered(rendered_file_id: str | None) -> IO[bytes] | None:
        if rendered_file_id is None:
            return None
        try:
            return file_store.read_file(rendered_file_id, mode="b", use_tempfile=True)
        except Exception:
            logger.warning(
                "Could not read the file %s rendered from published file %s",
                rendered_file_id,
                stored_file_id,
                exc_info=True,
            )
            return None

    thumbnail_file_id, preview_file_id = rendered_file_ids or (None, None)
    return read_rendered(thumbnail_file_id), read_rendered(preview_file_id)


def append_copied_artifact_version(
    source: ListedArtifact | LibraryVersion,
    *,
    artifact_id: UUID,
    name: str,
    rename: bool,
    title: str | None | KeptTitle,
    expected_version: int | None,
    version_reason: str | None,
    actor_user_id: UUID | None = None,
    restored_from_version: int | None = None,
) -> PublishedFile:
    """Copy the published file `source`, and its thumbnail and preview when
    it has them, into new file records, saved as the next version of the
    artifact `artifact_id` (save_chat_artifact, with its version check and
    its clean-up when the save fails). The file store has no copy, so the
    copy holds the file and its thumbnail in memory, as a publish does, and
    reads the preview through a temporary file. A thumbnail or a preview
    that fails to read is left out. The caller checks the user's access to
    the file; `actor_user_id` is the saving user (save_chat_artifact)."""
    file_store = get_default_file_store()
    thumbnail, preview = _read_version_renders(source.file_id)
    try:
        return save_chat_artifact(
            file_store.read_file(source.file_id).read(),
            name=name,
            mime_type=source.mime_type,
            title=title,
            thumbnail=None if thumbnail is None else thumbnail.read(),
            preview_pdf=preview,
            target=ArtifactById(artifact_id=artifact_id),
            expected_version=expected_version,
            version_reason=version_reason,
            rename=rename,
            actor_user_id=actor_user_id,
            restored_from_version=restored_from_version,
        )
    finally:
        for rendered in (thumbnail, preview):
            if rendered is not None:
                rendered.close()


def delete_unpublished_chat_artifacts(
    published: Sequence[PublishedFile],
) -> list[UUID]:
    """Delete the files, thumbnails and previews of a publish that failed
    (delete_chat_artifact_files), then the artifacts that they leave without a
    version, so a failed publish sets no artifact's first publish or version
    numbers. Returns the ids of the deleted artifacts, which the caller
    deletes from the search index."""
    try:
        delete_chat_artifact_files([file.file_id for file in published])
    except Exception:
        # A kept file keeps its version, so its artifact stays below and a
        # hard chat delete retries it.
        logger.warning(
            "Kept unpublished files whose delete failed: %s",
            [file.file_id for file in published],
        )
    artifact_ids = sorted({file.artifact_id for file in published if file.artifact_id})
    if not artifact_ids:
        return []
    with get_session_with_current_tenant() as db_session:
        deleted = _delete_versionless_artifacts(
            db_session, ChatArtifact.id.in_(artifact_ids)
        )
        # An artifact that keeps versions may have been indexed with a
        # deleted one; the beat indexes it again.
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id.in_(artifact_ids))
            .values(**_INDEX_AFTER_CHANGE)
        )
        db_session.commit()
    return sorted(deleted)


def delete_chat_artifact(artifact_id: UUID) -> int:
    """Hard-delete the artifact `artifact_id`: each version's thumbnail,
    preview and file, oldest first (delete_chat_artifact_files, the cleanup of one
    version; a file's delete removes its version row), then the artifact
    row, and return the number of versions deleted (0 when the artifact is
    gone). It holds the artifact's row lock throughout, so a concurrent
    publish of the artifact waits, and then makes a new artifact at its
    path: no link of the deleted artifact opens other content. Raises the
    first failed file delete and stops there, so the newest version stays
    with the artifact and a later publish never reuses a deleted version's
    number. Cleanup of the whole artifact, which is not a version's, runs
    after this removes the row. The caller checks the user's access."""
    with get_session_with_current_tenant() as db_session:
        if (
            db_session.scalar(
                select(ChatArtifact.id)
                .where(ChatArtifact.id == artifact_id)
                .with_for_update(of=ChatArtifact)
            )
            is None
        ):
            return 0
        versions = db_session.scalars(
            select(ChatArtifactVersion.file_id)
            .where(ChatArtifactVersion.artifact_id == artifact_id)
            .order_by(ChatArtifactVersion.version)
        ).all()
        for version_file_id in versions:
            delete_chat_artifact_files([version_file_id])
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.id == artifact_id))
        db_session.commit()
    return len(versions)


def save_chat_file_preview(pdf: IO[bytes], file_name: str) -> str:
    """Save `pdf`, the preview PDF of the chat file named `file_name`, as a
    new file record, and return its ID. The caller links it to the file's
    row (save_chat_artifact, link_chat_file_preview)."""
    return get_default_file_store().save_file(
        content=pdf,
        display_name=f"{file_name} preview",
        file_origin=FileOrigin.CHAT_FILE_PREVIEW,
        file_type=PDF_MIME_TYPE,
    )


def get_chat_file_preview_row(
    db_session: Session, file_id: str
) -> tuple[ChatArtifactVersion | UserFile, UUID] | None:
    """The row whose preview PDF link serves the chat file `file_id` (its
    preview row), and the ID of the user who owns the file: its artifact
    version and the owner of the artifact's drive, else of its chat (an
    upload to the Library has no chat), else the oldest of its user files
    that is not being deleted (several user files can share one file) and
    that file's user. None when no row owns the file, or the row has no
    user."""
    owner_id = func.coalesce(LibraryFolder.owner_user_id, ChatArtifact.user_id)
    version = db_session.execute(
        select(ChatArtifactVersion, owner_id)
        .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
        .outerjoin(LibraryFolder, LibraryFolder.id == ChatArtifact.root_id)
        .where(ChatArtifactVersion.file_id == file_id, owner_id.is_not(None))
    ).first()
    if version is not None:
        return version[0], version[1]
    user_file = db_session.scalars(
        select(UserFile)
        .where(
            UserFile.file_id == file_id,
            UserFile.status != UserFileStatus.DELETING,
        )
        .order_by(UserFile.id)
        .limit(1)
    ).first()
    if user_file is None or user_file.user_id is None:
        return None
    return user_file, user_file.user_id


def link_chat_file_preview(
    db_session: Session,
    preview_row: ChatArtifactVersion | UserFile,
    preview_file_id: str,
) -> bool:
    """Link the preview PDF `preview_file_id` to the row `preview_row`
    (get_chat_file_preview_row), unless the row has one. False when it has
    one, or it is gone, or the user file is being deleted: the user file's
    delete reads the link before it deletes the files, and a version's
    delete holds its row lock (lock_chat_artifact_version_files), for which
    this waits. Commits."""
    if isinstance(preview_row, ChatArtifactVersion):
        statement = (
            update(ChatArtifactVersion)
            .where(
                ChatArtifactVersion.artifact_id == preview_row.artifact_id,
                ChatArtifactVersion.version == preview_row.version,
                ChatArtifactVersion.preview_file_id.is_(None),
            )
            .values(preview_file_id=preview_file_id)
            .returning(ChatArtifactVersion.file_id)
        )
    else:
        statement = (
            update(UserFile)
            .where(
                UserFile.id == preview_row.id,
                UserFile.preview_file_id.is_(None),
                UserFile.status != UserFileStatus.DELETING,
            )
            .values(preview_file_id=preview_file_id)
            .returning(UserFile.file_id)
        )
    linked = db_session.execute(statement).first() is not None
    db_session.commit()
    return linked


def attach_chat_artifact_renders(
    *,
    artifact_id: UUID,
    version: int,
    stored_file_id: str,
    name: str,
    thumbnail: bytes | None,
    preview_pdf: IO[bytes] | None,
) -> str | None:
    """Save the thumbnail and the preview PDF of a version that a save stored
    without them, and link each one that the version does not have yet.
    Gives the ID of the thumbnail that it linked. A render that fails to
    save or to link is deleted. The version's delete holds its row lock, for
    which this waits."""
    file_store = get_default_file_store()
    thumbnail_column = ChatArtifactVersion.thumbnail_file_id
    saved: list[tuple[InstrumentedAttribute[str | None], str]] = []
    try:
        if thumbnail is not None:
            saved.append(
                (
                    thumbnail_column,
                    file_store.save_file(
                        content=BytesIO(thumbnail),
                        display_name=f"{name} thumbnail",
                        file_origin=FileOrigin.CHAT_ARTIFACT_THUMBNAIL,
                        file_type="image/jpeg",
                    ),
                )
            )
        if preview_pdf is not None:
            saved.append(
                (
                    ChatArtifactVersion.preview_file_id,
                    save_chat_file_preview(preview_pdf, name),
                )
            )
    except Exception:
        logger.warning(
            "Could not save the renders of published file %s",
            stored_file_id,
            exc_info=True,
        )
    linked: list[str] = []
    try:
        with get_session_with_current_tenant() as db_session:
            for column, rendered_file_id in saved:
                if (
                    db_session.execute(
                        update(ChatArtifactVersion)
                        .where(
                            ChatArtifactVersion.artifact_id == artifact_id,
                            ChatArtifactVersion.version == version,
                            ChatArtifactVersion.file_id == stored_file_id,
                            column.is_(None),
                        )
                        .values({column: rendered_file_id})
                        .returning(ChatArtifactVersion.file_id)
                    ).first()
                    is not None
                ):
                    linked.append(rendered_file_id)
            db_session.commit()
    except Exception:
        linked.clear()
        logger.warning(
            "Could not link the renders of published file %s",
            stored_file_id,
            exc_info=True,
        )
    delete_files_best_effort(
        [file_id for _column, file_id in saved if file_id not in linked],
        "unlinked thumbnail and preview",
    )
    return next(
        (
            file_id
            for column, file_id in saved
            if column is thumbnail_column and file_id in linked
        ),
        None,
    )


def copy_chat_artifact_renders(
    *,
    source_stored_file_id: str,
    artifact_id: UUID,
    version: int,
    stored_file_id: str,
    name: str,
) -> str | None:
    """Give a version that a save stored without renders the thumbnail and
    the preview PDF of the version whose file is `source_stored_file_id`, as
    copies (attach_chat_artifact_renders). Gives the ID of the thumbnail
    that it linked."""
    thumbnail, preview = _read_version_renders(source_stored_file_id)
    try:
        if thumbnail is None and preview is None:
            return None
        return attach_chat_artifact_renders(
            artifact_id=artifact_id,
            version=version,
            stored_file_id=stored_file_id,
            name=name,
            thumbnail=None if thumbnail is None else thumbnail.read(),
            preview_pdf=preview,
        )
    finally:
        for rendered in (thumbnail, preview):
            if rendered is not None:
                rendered.close()


def rename_chat_artifact(db_session: Session, artifact_id: UUID, name: str) -> None:
    """Rename the artifact and mark its search document stale, as a publish
    does. The caller
    checks access and the name, commits, and sends its indexing task. A
    version title equal to the old name only repeated it, so it is cleared.
    Locks the artifact before its versions, as a delete does."""
    old = db_session.execute(
        select(ChatArtifact.name)
        .where(ChatArtifact.id == artifact_id)
        .with_for_update()
    ).one_or_none()
    if old is None:
        raise ArtifactNotFound(artifact_id)
    db_session.execute(
        update(ChatArtifactVersion)
        .where(
            ChatArtifactVersion.artifact_id == artifact_id,
            ChatArtifactVersion.title
            == (
                old.name
                if old.name is not None
                else select(FileRecord.display_name)
                .where(FileRecord.file_id == ChatArtifactVersion.file_id)
                .scalar_subquery()
            ),
        )
        .values(title=None)
        .execution_options(synchronize_session=False)
    )
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == artifact_id)
        .values(name=name, updated_at=_ARTIFACT_CHANGED_AT, **_INDEX_AFTER_CHANGE)
    )


def get_chat_published_files(
    chat_session_id: UUID, db_session: Session, *, owner_files_only: bool = False
) -> list[PublishedFileView]:
    """The newest version that the chat made of each file it made versions
    of, by the file's first publish; files without a path are left out.
    `owner_files_only` keeps the files in the chat owner's My files and the
    chat's own chat files, which the version rule lets a reader of the chat
    open."""
    newest = newest_available_version(made_in_chat=chat_session_id)
    made_here = ChatArtifact.id.in_(
        select(ChatArtifactVersion.artifact_id).where(
            ChatArtifactVersion.chat_session_id == chat_session_id
        )
    )
    in_owner_files = (
        or_(
            artifact_in_my_files(
                select(ChatSession.user_id)
                .where(ChatSession.id == chat_session_id)
                .scalar_subquery()
            ),
            chat_file_of(chat_session_id),
        )
        if owner_files_only
        else true()
    )
    rows = db_session.execute(
        select(ChatArtifact.id, ChatArtifact.chat_session_id, ChatArtifact.path, newest)
        .join(newest, true())
        .where(made_here, ChatArtifact.path.is_not(None), in_owner_files)
        .order_by(ChatArtifact.created_at, ChatArtifact.id)
    ).all()
    return [_published_file_view(row) for row in rows]


def get_version_stored_file_ids(
    db_session: Session, artifact_ids: Collection[UUID]
) -> set[str]:
    """The stored file ID of each version of the files of `artifact_ids`."""
    if not artifact_ids:
        return set()
    return set(
        db_session.scalars(
            select(ChatArtifactVersion.file_id).where(
                ChatArtifactVersion.artifact_id.in_(artifact_ids)
            )
        )
    )


def get_newest_published_files(
    db_session: Session, artifact_ids: Collection[UUID]
) -> dict[UUID, PublishedFileView]:
    """The newest available version of each file of `artifact_ids`, by
    file."""
    if not artifact_ids:
        return {}
    newest = newest_available_version()
    rows = db_session.execute(
        select(ChatArtifact.id, ChatArtifact.chat_session_id, ChatArtifact.path, newest)
        .join(newest, true())
        .where(ChatArtifact.id.in_(artifact_ids))
    ).all()
    return {row.id: _published_file_view(row) for row in rows}


def _published_file_view(row: Row) -> PublishedFileView:
    return PublishedFileView(
        file_id=row.file_id,
        artifact_id=row.id,
        version=row.version,
        chat_id=row.chat_session_id,
        name=row.name,
        title=row.title,
        path=row.path,
        # A file without a recorded size shows as 0.
        size=row.file_size or 0,
        mime_type=row.file_type,
        thumbnail_file_id=row.thumbnail_file_id,
    )


def get_chat_artifact_file(
    db_session: Session,
    artifact_id: UUID,
    version: int | None,
    *,
    made_in_chat: UUID | None = None,
) -> tuple[ChatSession | None, PublishedFileView] | None:
    """The chat that owns the artifact `artifact_id`, None when it has none
    or the chat is deleted (the file outlives it), and the artifact's
    `version`, by default its newest available one (that `made_in_chat`
    made, when given), when the version's object is not missing; else None.
    Without a chat, the view has no chat_id. The caller checks that the user
    may open it."""
    newest = newest_available_version(version, made_in_chat=made_in_chat)
    row = db_session.execute(
        select(
            ChatSession,
            ChatArtifact.id,
            _LIVE_CHAT_ID,
            ChatArtifact.path,
            newest,
        )
        .select_from(ChatArtifact)
        .outerjoin(
            ChatSession,
            and_(
                ChatSession.id == ChatArtifact.chat_session_id,
                ChatSession.deleted.is_(False),
            ),
        )
        .join(newest, true())
        .where(ChatArtifact.id == artifact_id)
    ).one_or_none()
    return None if row is None else (row.ChatSession, _published_file_view(row))


def _listable_chat(user_id: UUID) -> ColumnElement[bool]:
    """The chats whose files the artifact tools can list by chat: the user's
    own root chats that are not deleted. Never another user's chat, also not
    a public one; the owner's exact match leaves out chats without one."""
    return and_(
        ChatSession.user_id == user_id,
        ChatSession.deleted.is_(False),
        ChatSession.spawned_by_message_id.is_(None),
    )


def _tool_reachable_file(
    user_id: UUID,
    *,
    in_chat: UUID | None,
    library_owner: User | None = None,
) -> ColumnElement[bool]:
    """The enclosing query's ChatArtifact, outer-joined to its ChatSession,
    is a file that the user's artifact tools reach: one the user published
    in a root chat, at a chat path, that is in the user's My files (also
    after its chat is deleted) or is a chat file of `in_chat`, the chat that
    runs the tools. A chat file of another chat is out of reach. With
    `library_owner` (the same user), also each live Library file that the
    user owns. The anonymous user reaches none: all anonymous visitors share
    its id."""
    if str(user_id) == ANONYMOUS_USER_UUID:
        return false()
    chat_rule = and_(
        ChatArtifact.user_id == user_id,
        ChatArtifact.path.is_not(None),
        ChatSession.spawned_by_message_id.is_(None),
        or_(
            artifact_in_my_files(user_id),
            false() if in_chat is None else chat_file_of(in_chat),
        ),
    )
    if library_owner is not None:
        return or_(owns_library_item(library_owner, ItemKind.FILE), chat_rule)
    return chat_rule


# A deleted chat's id and title are not shown.
_LIVE_CHAT_ID = case(
    (ChatSession.deleted.is_(False), ChatArtifact.chat_session_id), else_=None
).label("chat_session_id")
_LISTED_CHAT_TITLE = case(
    (ChatSession.deleted.is_(False), ChatSession.description), else_=None
).label("description")
_IN_LIBRARY = ChatArtifact.root_id.is_not(None).label("in_library")


def _listed_artifact(row: Row, *, own: bool = True) -> ListedArtifact:
    """`own` is False for a file that the user reaches only as a Library
    file: it shows no chat, and its name in place of its chat path."""
    return ListedArtifact(
        library_file_id=row.id,
        file_id=row.file_id,
        version_number=row.version,
        file_name=row.name,
        title=row.title,
        artifact_type=artifact_type(row.name),
        mime_type=row.file_type,
        # A file without a recorded size shows as 0.
        file_size_bytes=row.file_size or 0,
        created_at=row.created_at,
        modified_at=row.updated_at,
        chat_id=row.chat_session_id if own else None,
        chat_title=row.description if own else None,
        path=published_display_path(row.path) if own else row.name,
        url=artifact_url(row.id, row.version),
        in_library=row.in_library,
        own=own,
    )


def _user_published_files(
    db_session: Session,
    user_id: UUID,
    *,
    chat_session_id: UUID | None,
    in_chat: UUID | None,
    filters: LibraryListFilters,
    library_owner: User | None = None,
) -> tuple[Select, LateralFromClause] | None:
    """The files that the model published for the user that the tools reach
    (`_tool_reachable_file` from the chat `in_chat`), only
    `chat_session_id`'s when set, that pass
    `filters`: one row for each artifact with its chat's title and its
    newest available version, the lateral `newest`, whose name (the
    artifact's effective name) the type filters use. With `library_owner` (the
    same user), also each Library file that the user owns, and the
    column `own` says which rule reached the row. None when
    `chat_session_id` is not a listable chat of the user (`_listable_chat`)."""
    if (
        chat_session_id is not None
        and db_session.scalar(
            select(ChatSession.id).where(
                ChatSession.id == chat_session_id, _listable_chat(user_id)
            )
        )
        is None
    ):
        return None
    newest = newest_available_version()
    # The text after the last dot of the name, as artifact_type reads it;
    # NULL without one.
    extension = func.lower(func.substring(newest.c.name, r"\.([^.]*)$"))
    statement = (
        select(
            ChatArtifact.id,
            ChatArtifact.path,
            ChatArtifact.created_at,
            ChatArtifact.updated_at,
            _LIVE_CHAT_ID,
            ChatArtifact.index_status,
            _LISTED_CHAT_TITLE,
            _IN_LIBRARY,
            newest,
            _tool_reachable_file(user_id, in_chat=in_chat).label("own"),
        )
        .outerjoin(ChatSession, ChatSession.id == ChatArtifact.chat_session_id)
        .join(newest, true())
        .where(
            _tool_reachable_file(user_id, in_chat=in_chat, library_owner=library_owner)
        )
    )
    if chat_session_id is not None:
        statement = statement.where(ChatArtifact.chat_session_id == chat_session_id)
    if filters.created_after is not None:
        statement = statement.where(ChatArtifact.created_at >= filters.created_after)
    if filters.created_before is not None:
        statement = statement.where(ChatArtifact.created_at < filters.created_before)
    if filters.modified_after is not None:
        statement = statement.where(ChatArtifact.updated_at >= filters.modified_after)
    if filters.modified_before is not None:
        statement = statement.where(ChatArtifact.updated_at < filters.modified_before)
    if filters.include_file_types:
        statement = statement.where(extension.in_(filters.include_file_types))
    if filters.exclude_file_types:
        statement = statement.where(
            or_(extension.is_(None), extension.not_in(filters.exclude_file_types))
        )
    if filters.category == "other":
        statement = statement.where(
            or_(
                extension.is_(None),
                extension.not_in(
                    [ext for exts in ARTIFACT_TYPE_EXTENSIONS.values() for ext in exts]
                ),
            )
        )
    elif filters.category is not None:
        statement = statement.where(
            extension.in_(ARTIFACT_TYPE_EXTENSIONS[filters.category])
        )
    return statement, newest


def get_user_published_files(
    db_session: Session,
    user_id: UUID,
    *,
    chat_session_id: UUID | None,
    in_chat: UUID | None,
    filters: LibraryListFilters,
    sort: ArtifactSort,
    sort_order: SortOrder,
    limit: int,
    cursor: ArtifactCursor | None,
    library_owner: User | None = None,
) -> list[tuple[ListedArtifact, ArtifactCursor]] | None:
    """Up to `limit` + 1 of the user's published files
    (`_user_published_files`), as a page shows them (`shown_artifact`), each
    with the cursor that starts after it, in `sort` order with the artifact
    ID as the tie-break. `modified_at` reads
    ix_chat_artifact_user_id_updated_at in order and stops at the limit; the
    other sorts read and sort all of the user's matching artifacts. An
    artifact that changes its sort key while the caller pages can move past
    the cursor or behind it. `name` and `size` use the newest available
    version. None when `chat_session_id` is not a listable chat of the
    user. `library_owner` adds the Library files that the user owns."""
    found = _user_published_files(
        db_session,
        user_id,
        chat_session_id=chat_session_id,
        in_chat=in_chat,
        filters=filters,
        library_owner=library_owner,
    )
    if found is None:
        return None
    statement, newest = found
    key = {
        "created_at": ChatArtifact.created_at,
        "modified_at": ChatArtifact.updated_at,
        "name": newest.c.name,
        "size": func.coalesce(newest.c.file_size, 0),
    }[sort]
    descending = sort_order == "desc"
    statement = (
        statement.add_columns(key.label("sort_key"))
        .order_by(
            *(
                (key.desc(), ChatArtifact.id.desc())
                if descending
                else (key.asc(), ChatArtifact.id.asc())
            )
        )
        .limit(limit + 1)
    )
    if cursor is not None:
        position = tuple_(key, ChatArtifact.id)
        after = tuple_(literal(cursor.key), literal(cursor.artifact_id))
        statement = statement.where(
            position < after if descending else position > after
        )
    return [
        (
            shown_artifact(_listed_artifact(row, own=bool(row.own))),
            ARTIFACT_CURSOR.validate_python(
                {
                    "sort": sort,
                    "sort_order": sort_order,
                    "key": row.sort_key,
                    "artifact_id": row.id,
                }
            ),
        )
        for row in db_session.execute(statement)
    ]


def get_user_artifact_search_candidates(
    db_session: Session,
    user_id: UUID,
    *,
    chat_session_id: UUID | None,
    in_chat: UUID | None,
    filters: LibraryListFilters,
    artifact_ids: Collection[UUID] | None,
    term_sets: Sequence[Sequence[str]],
    limit: int,
    library_owner: User | None = None,
) -> list[tuple[UUID, tuple[bool, ...]]] | None:
    """Up to `limit` of the user's published files that a search reaches
    (`_user_published_files`), only `artifact_ids` when set, latest change
    (publish or rename) first from ix_chat_artifact_user_id_updated_at: the ID of each, and for
    each of `term_sets` whether every term is in the file's name, its title
    or its chat's title, in any case; an empty term set matches no file.
    Only files that the chat rule reaches match by chat title, because a
    result shows the chat only for them (`_listed_artifact`).
    None when `chat_session_id` is not a listable chat of the user."""
    found = _user_published_files(
        db_session,
        user_id,
        chat_session_id=chat_session_id,
        in_chat=in_chat,
        filters=filters,
        library_owner=library_owner,
    )
    if found is None:
        return None
    statement, newest = found
    statement = (
        statement.with_only_columns(
            ChatArtifact.id,
            *(
                (
                    and_(
                        *(
                            or_(
                                holds_terms(newest.c.name, [term]),
                                holds_terms(newest.c.title, [term]),
                                and_(
                                    _tool_reachable_file(user_id, in_chat=in_chat),
                                    holds_terms(ChatSession.description, [term]),
                                ),
                            )
                            for term in terms
                        )
                    )
                    if terms
                    else false()
                ).label(f"terms_{index}")
                for index, terms in enumerate(term_sets)
            ),
        )
        .order_by(ChatArtifact.updated_at.desc(), ChatArtifact.id.desc())
        .limit(limit)
    )
    if artifact_ids is not None:
        statement = statement.where(ChatArtifact.id.in_(artifact_ids))
    return [
        (row[0], tuple(bool(matched) for matched in row[1:]))
        for row in db_session.execute(statement)
    ]


def get_user_published_files_by_id(
    db_session: Session,
    user_id: UUID,
    artifact_ids: Collection[UUID],
    *,
    chat_session_id: UUID | None,
    in_chat: UUID | None,
    filters: LibraryListFilters,
    library_owner: User | None = None,
) -> dict[UUID, tuple[ListedArtifact, bool]]:
    """The files of `artifact_ids` that are still among the user's
    published files (`_user_published_files`), as a page shows them
    (`shown_artifact`), each with whether its newest version is in the
    search index (`ChatArtifactIndexStatus.INDEXED`). `library_owner` adds the
    Library files that the user owns."""
    found = _user_published_files(
        db_session,
        user_id,
        chat_session_id=chat_session_id,
        in_chat=in_chat,
        filters=filters,
        library_owner=library_owner,
    )
    if found is None or not artifact_ids:
        return {}
    statement, _ = found
    return {
        row.id: (
            shown_artifact(_listed_artifact(row, own=bool(row.own))),
            row.index_status == ChatArtifactIndexStatus.INDEXED,
        )
        for row in db_session.execute(
            statement.where(ChatArtifact.id.in_(artifact_ids))
        )
    }


def get_user_published_file(
    db_session: Session,
    user_id: UUID,
    *,
    file_id: str | None = None,
    artifact_id: UUID | None = None,
    version: int | None = None,
    in_chat: UUID | None,
    library_owner: User | None = None,
) -> ListedArtifact | None:
    """The published file `file_id`, any version of its artifact, or else
    the artifact `artifact_id`'s `version`, by default its newest available
    one, when the user's tools in the chat `in_chat` reach it
    (`_tool_reachable_file`) and its
    object is not missing; else None. Any other file, such as a thumbnail,
    is None, and so is an upload without `library_owner`. With `library_owner`
    (the same user), a Library file that the user owns reaches it too, and
    `own` says which rule did. Its name, path and chat title are not cut
    (shown_artifact cuts them for a result). It has
    the artifact's latest_version_number, its newest available version."""
    newest = newest_available_version(
        version, file_id=file_id if artifact_id is None else None
    )
    latest = newest_available_version(alias="latest")
    row = db_session.execute(
        select(
            ChatArtifact.id,
            ChatArtifact.path,
            ChatArtifact.created_at,
            ChatArtifact.updated_at,
            _LIVE_CHAT_ID,
            _LISTED_CHAT_TITLE,
            _IN_LIBRARY,
            newest,
            latest.c.version.label("latest_version"),
            *(
                ()
                if library_owner is None
                else (_tool_reachable_file(user_id, in_chat=in_chat).label("own"),)
            ),
        )
        .outerjoin(ChatSession, ChatSession.id == ChatArtifact.chat_session_id)
        .join(newest, true())
        .join(latest, true())
        .where(
            ChatArtifact.id
            == (
                select(ChatArtifactVersion.artifact_id)
                .where(ChatArtifactVersion.file_id == file_id)
                .scalar_subquery()
                if artifact_id is None
                else artifact_id
            ),
            _tool_reachable_file(user_id, in_chat=in_chat, library_owner=library_owner),
        )
    ).one_or_none()
    if row is None:
        return None
    artifact = _listed_artifact(row, own=library_owner is None or row.own)
    artifact.latest_version_number = row.latest_version
    return artifact


def start_chat_artifact_indexing(
    db_session: Session, artifact_id: UUID
) -> ChatArtifactIndexInput | Literal["remove", "skip"]:
    """The indexing task's pickup of the artifact, committed before the slow
    work, as consume_user_file_processing_attempt counts a user file's:
    - "skip": it is not PENDING, or this pickup is past
      CHAT_ARTIFACT_INDEX_MAX_ATTEMPTS and marked it FAILED.
    - "remove": it is gone, or it has nothing to index: it is not
      searchable, or it is a chat file, which is not in the Library (each
      becomes REMOVED with its pickups reset); or its root has no owner, or
      no version is available (the beat retries it until it is FAILED). In
      these last two cases the pickup stays counted. The caller deletes it
      from the index.
    - Otherwise one pickup is counted, and the input to index comes back.
    The owner is the owner of the file's root; its chat does not count."""
    # The update locks the row first, so the read below and the pickup see
    # the same publish.
    picked = db_session.execute(
        update(ChatArtifact)
        .where(
            ChatArtifact.id == artifact_id,
            ChatArtifact.index_status == ChatArtifactIndexStatus.PENDING,
        )
        .values(
            index_attempts=ChatArtifact.index_attempts + 1,
            index_status=case(
                (
                    ChatArtifact.index_attempts + 1 > CHAT_ARTIFACT_INDEX_MAX_ATTEMPTS,
                    ChatArtifactIndexStatus.FAILED,
                ),
                else_=ChatArtifact.index_status,
            ),
        )
        .returning(
            ChatArtifact.index_status,
            ChatArtifact.index_attempts,
            ChatArtifact.updated_at,
        )
    ).one_or_none()
    if picked is None:
        exists_now = db_session.scalar(
            select(ChatArtifact.id).where(ChatArtifact.id == artifact_id)
        )
        db_session.rollback()
        return "skip" if exists_now is not None else "remove"
    if picked.index_status == ChatArtifactIndexStatus.FAILED:
        db_session.commit()
        return "skip"
    newest = newest_available_version()
    row = db_session.execute(
        select(
            ChatArtifact.created_at,
            hidden_from_search().label("hidden"),
            ChatArtifact.root_id.is_(None).label("chat_file"),
            User.__table__.c.email,
            newest,
        )
        .outerjoin(LibraryFolder, LibraryFolder.id == ChatArtifact.root_id)
        .outerjoin(User, LibraryFolder.owner_user_id == User.id)
        .outerjoin(newest, true())
        .where(ChatArtifact.id == artifact_id)
    ).one()
    removed = bool(row.hidden or row.chat_file)
    if removed:
        # Attempts reset as on every move to REMOVED, so a later return to
        # PENDING starts with a full set of pickups.
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == artifact_id)
            .values(index_status=ChatArtifactIndexStatus.REMOVED, index_attempts=0)
        )
    db_session.commit()
    # The outer joins give NULL for a root that is missing or has no owner.
    if removed or row.email is None or row.file_id is None:
        return "remove"
    return ChatArtifactIndexInput(
        artifact_id=artifact_id,
        updated_at=picked.updated_at,
        index_attempts=picked.index_attempts,
        created_at=row.created_at,
        owner_email=row.email,
        link=artifact_url(artifact_id, row.version),
        file_id=row.file_id,
        file_name=row.name,
        file_size=row.file_size or 0,
        title=row.title,
    )


def lock_chat_artifact_for_indexing_nowait(
    db_session: Session, indexed: ChatArtifactIndexInput
) -> bool:
    """Lock the artifact's row while the indexing task writes its document,
    so a delete of the artifact waits for the write. False when the
    artifact is gone or not searchable, or a publish or a newer
    pickup changed it since this pickup (the newer one writes). Raises
    OperationalError when another transaction holds the row."""
    return (
        db_session.execute(
            select(ChatArtifact.id)
            .where(
                ChatArtifact.id == indexed.artifact_id,
                ChatArtifact.updated_at == indexed.updated_at,
                ChatArtifact.index_attempts == indexed.index_attempts,
                ~hidden_from_search(),
            )
            .with_for_update(of=ChatArtifact, nowait=True)
        ).first()
        is not None
    )


def mark_chat_artifact_indexed__no_commit(
    db_session: Session, indexed: ChatArtifactIndexInput
) -> None:
    """Mark the artifact INDEXED. The caller holds the row lock of
    lock_chat_artifact_for_indexing_nowait, which found the row unchanged
    since the pickup."""
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == indexed.artifact_id)
        .values(index_status=ChatArtifactIndexStatus.INDEXED)
    )


def fetch_pending_chat_artifact_ids(db_session: Session, limit: int) -> list[UUID]:
    """At most `limit` PENDING artifacts, from ix_chat_artifact_index_pending,
    that are searchable. A PENDING chat file is one from before the Library
    or from a pod of that time: its pickup removes its document."""
    return list(
        db_session.scalars(
            select(ChatArtifact.id)
            .where(
                ChatArtifact.index_status == ChatArtifactIndexStatus.PENDING,
                ~hidden_from_search(),
            )
            .order_by(ChatArtifact.id)
            .limit(limit)
        )
    )


def mark_old_chat_file_documents_for_removal(db_session: Session, limit: int) -> int:
    """Make at most `limit` chat files PENDING that still have a search
    document from before the Library, from ix_chat_artifact_chat_file_indexed,
    so the beat sends them and their pickups remove the documents. Returns
    how many. Does not commit."""
    stale = and_(
        ChatArtifact.root_id.is_(None),
        ChatArtifact.index_status.in_(
            [ChatArtifactIndexStatus.INDEXED, ChatArtifactIndexStatus.FAILED]
        ),
    )
    batch = (
        select(ChatArtifact.id)
        .where(stale)
        .limit(limit)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    return len(
        db_session.scalars(
            update(ChatArtifact)
            .where(ChatArtifact.id.in_(batch), stale)
            .values(**_INDEX_PENDING)
            .returning(ChatArtifact.id)
        ).all()
    )


def pending_chat_artifact_ids(
    db_session: Session, artifact_ids: Sequence[UUID]
) -> set[UUID]:
    """The PENDING artifacts among `artifact_ids`. A chat file is REMOVED, so
    it is not among them."""
    return set(
        db_session.scalars(
            select(ChatArtifact.id).where(
                ChatArtifact.id.in_(artifact_ids),
                ChatArtifact.index_status == ChatArtifactIndexStatus.PENDING,
            )
        )
    )


def check_indexed_chat_artifacts_exist(db_session: Session) -> bool:
    """Whether any published file has a search document, so internal search
    has something to find without connectors or user files."""
    return bool(
        db_session.scalar(
            select(
                exists().where(
                    ChatArtifact.index_status == ChatArtifactIndexStatus.INDEXED
                )
            )
        )
    )


def flag_chat_artifacts_for_reindex__no_commit(db_session: Session) -> None:
    """Make every artifact that is not REMOVED PENDING with no attempts, so
    the indexing beat writes each into the index that an embedding model swap
    made PRESENT. The reset attempts also stop a task that picked the
    artifact up for the old index from writing it
    (lock_chat_artifact_for_indexing_nowait)."""
    db_session.execute(
        update(ChatArtifact)
        .where(
            ChatArtifact.index_status != ChatArtifactIndexStatus.REMOVED,
            or_(
                ChatArtifact.index_status != ChatArtifactIndexStatus.PENDING,
                ChatArtifact.index_attempts != 0,
            ),
        )
        .values(**_INDEX_PENDING)
    )


def get_or_create_root_message(
    chat_session_id: UUID,
    db_session: Session,
) -> ChatMessage:
    try:
        root_message: ChatMessage | None = (
            db_session.query(ChatMessage)
            .filter(
                ChatMessage.chat_session_id == chat_session_id,
                ChatMessage.parent_message_id.is_(None),
            )
            .one_or_none()
        )
    except MultipleResultsFound:
        raise Exception(
            "Multiple root messages found for chat session. Data inconsistency detected."
        )

    if root_message is not None:
        return root_message
    else:
        new_root_message = ChatMessage(
            chat_session_id=chat_session_id,
            parent_message_id=None,
            latest_child_message_id=None,
            message="",
            token_count=0,
            message_type=MessageType.SYSTEM,
        )
        db_session.add(new_root_message)
        db_session.commit()
        return new_root_message


def configure_response_transaction__no_commit(session: Session) -> None:
    """Bound database waits while a response holds its execution lease."""
    session.execute(
        select(
            func.set_config(
                "statement_timeout",
                str(CHAT_RESPONSE_STATEMENT_TIMEOUT_MS),
                True,
            ),
            func.set_config(
                "lock_timeout",
                str(CHAT_RESPONSE_LOCK_TIMEOUT_MS),
                True,
            ),
        )
    )


def _lock_chat_session(
    session: Session, stmt: Select[tuple[ChatSession]]
) -> ChatSession | None:
    configure_response_transaction__no_commit(session)
    # Serialize edits without blocking response and tool foreign keys.
    return session.scalar(
        stmt.with_for_update(of=ChatSession, key_share=True).execution_options(
            populate_existing=True
        )
    )


def lock_live_chat_session(
    session: Session, chat_session_id: UUID | str, *, owner_id: UUID | None = None
) -> ChatSession:
    """Lock an owned root for project edits or an already authorized agent for internal writes."""
    stmt = (
        _owned_chat_query(chat_session_id, owner_id)
        if owner_id is not None
        else select(ChatSession).where(ChatSession.id == chat_session_id)
    )
    chat = _lock_chat_session(session, stmt.where(ChatSession.deleted.is_(False)))
    if chat is None:
        raise OnyxError(OnyxErrorCode.SESSION_NOT_FOUND, "Chat session not found")
    return chat


def lock_agent(session: Session, agent_id: str) -> ChatSession:
    """Agent cleanup can still run after deletion."""
    agent = _lock_chat_session(
        session, select(ChatSession).where(ChatSession.id == UUID(agent_id))
    )
    if agent is None:
        raise ValueError("Agent is unavailable")
    return agent


def reserve_chat_response_ids(
    db_session: Session,
    chat_session_id: UUID,
    parent_message_id: int,
    model_display_names: list[str],
    deep_research: bool = False,
) -> list[int]:
    """Reserve assistant responses and select the last response as the active branch.

    Pending sends without a target were submitted while this turn prepared.
    ``deep_research`` marks the answers of a deep research turn.
    """
    if not model_display_names:
        raise ValueError("At least one response model is required")
    # Queue submission and response reservation share the session-first lock order.
    lock_live_chat_session(db_session, chat_session_id)
    db_session.execute(
        update(ChatSession)
        .where(
            ChatSession.id == chat_session_id,
            ChatSession.queue_paused_at.is_not(None),
        )
        .values(queue_paused_at=None)
    )
    reserved: list[ChatMessage] = []
    for display_name in model_display_names:
        msg = ChatMessage(
            chat_session_id=chat_session_id,
            parent_message_id=parent_message_id,
            latest_child_message_id=None,
            message="Response was terminated prior to completion, try regenerating.",
            token_count=15,
            message_type=MessageType.ASSISTANT,
            model_display_name=display_name,
            is_deep_research=deep_research,
            is_multi_model_response=len(model_display_names) >= 2,
        )
        db_session.add(msg)
        reserved.append(msg)

    # Flush to assign IDs without committing yet
    db_session.flush()

    parent = (
        db_session.query(ChatMessage)
        .filter(ChatMessage.id == parent_message_id)
        .first()
    )
    if parent:
        parent.latest_child_message_id = reserved[-1].id

    db_session.execute(
        update(ChatInput)
        .where(
            ChatInput.recipient_session_id == chat_session_id,
            ChatInput.source == InputSource.HUMAN,
            ChatInput.delivery == MessageDelivery.SEND,
            ChatInput.target_response_id.is_(None),
        )
        .values(target_response_id=reserved[-1].id)
    )

    db_session.commit()
    return [message.id for message in reserved]


def set_response_model_names__no_commit(
    db_session: Session, model_display_names: dict[int, str]
) -> None:
    """Name the models of responses reserved before their models were selected."""
    for response_id, display_name in model_display_names.items():
        db_session.execute(
            update(ChatMessage)
            .where(ChatMessage.id == response_id)
            .values(model_display_name=display_name)
        )


# Tool options are user input stored on the chat and loaded with it, so their
# size is bounded before anything reads or stores them.
MAX_TOOL_OPTIONS_ITEMS = 1000
MAX_TOOL_OPTIONS_BYTES = 64 * 1024


def _raise_tool_options_too_large() -> NoReturn:
    raise OnyxError(
        OnyxErrorCode.PAYLOAD_TOO_LARGE,
        "The tool options are too large to save",
    )


def check_tool_options_size(tool_options: ToolOptions) -> None:
    """Refuse tool options with a list or a JSON form over the limits."""
    filters = tool_options.internal_search_filters
    item_lists = [
        tool_options.allowed,
        *(
            items
            for entry in tool_options.allowed or []
            if isinstance(entry, IntegrationEntry)
            for items in (entry.action_ids, entry.actions)
        ),
        filters.source_type if filters else None,
        filters.document_set if filters else None,
        filters.tags if filters else None,
    ]
    if any(len(items) > MAX_TOOL_OPTIONS_ITEMS for items in item_lists if items):
        _raise_tool_options_too_large()
    if len(tool_options.model_dump_json().encode()) > MAX_TOOL_OPTIONS_BYTES:
        _raise_tool_options_too_large()


def get_saved_tool_options(
    db_session: Session, chat_session_id: UUID
) -> ToolOptions | None:
    """The chat's saved tool options. None for a chat that saves none: it is
    gone, keeps no content, or has none yet."""
    chat_session = db_session.get(ChatSession, chat_session_id)
    if chat_session is None or not record_mode_persists_content(
        chat_session.incognito_record_mode
    ):
        return None
    return chat_session.tool_options


def set_chat_session_tool_options__no_commit(
    db_session: Session,
    chat_session_id: UUID,
    tool_options: ToolOptions,
    user: User,
) -> ToolOptions | None:
    """Save the fields set on `tool_options`; unset fields keep their saved values.

    A chat that keeps no content stores no options, because search filters
    carry user choices such as tag values. Returns the stored options, or
    None when the chat stores none.
    """
    chat_session = db_session.get(ChatSession, chat_session_id)
    if chat_session is None or not record_mode_persists_content(
        chat_session.incognito_record_mode
    ):
        return None
    check_tool_options_size(tool_options)
    filters = tool_options.internal_search_filters
    require_document_set_access(
        db_session, filters.document_set if filters else None, user
    )
    changes = tool_options.model_dump(include=tool_options.model_fields_set)
    saved = chat_session.tool_options
    if (
        saved is not None
        and ToolOptions.model_validate(saved.model_dump() | changes) == saved
    ):
        return saved
    # Merge under the row lock, so a concurrent save keeps the fields it set.
    chat_session = lock_live_chat_session(db_session, chat_session_id)
    current = chat_session.tool_options or ToolOptions()
    merged = ToolOptions.model_validate(current.model_dump() | changes)
    if len(merged.model_dump_json().encode()) > MAX_TOOL_OPTIONS_BYTES:
        _raise_tool_options_too_large()
    chat_session.tool_options = merged
    return chat_session.tool_options


def set_preferred_response(
    db_session: Session,
    user_message_id: int,
    preferred_assistant_message_id: int,
) -> None:
    """Mark one assistant response as the user's preferred choice in a multi-model turn.

    Also advances ``latest_child_message_id`` so the preferred response becomes
    the active branch for any subsequent messages in the conversation.

    Args:
        db_session: Active database session.
        user_message_id: Primary key of the ``USER``-type ``ChatMessage`` whose
            preferred response is being set.
        preferred_assistant_message_id: Primary key of the ``ASSISTANT``-type
            ``ChatMessage`` to prefer. Must be a direct child of ``user_message_id``
            in the same chat session.

    Raises:
        ValueError: If either message is not found, if ``user_message_id`` does not
            refer to a USER message, or if the preferred response is not an
            ASSISTANT child in the same chat session.
    """
    user_msg = db_session.get(ChatMessage, user_message_id)
    if user_msg is None:
        raise ValueError(f"User message {user_message_id} not found")
    if (
        user_msg.message_type != MessageType.USER
        or user_msg.chat_session.spawned_by_message_id is not None
    ):
        raise ValueError(f"Message {user_message_id} is not a user message")

    assistant_msg = db_session.get(ChatMessage, preferred_assistant_message_id)
    if assistant_msg is None:
        raise ValueError(
            f"Assistant message {preferred_assistant_message_id} not found"
        )
    if assistant_msg.message_type != MessageType.ASSISTANT:
        raise ValueError(
            f"Message {preferred_assistant_message_id} is not an assistant message"
        )
    if assistant_msg.chat_session_id != user_msg.chat_session_id:
        raise ValueError(
            f"Assistant message {preferred_assistant_message_id} is not in the same chat session as user message {user_message_id}"
        )
    if assistant_msg.parent_message_id != user_message_id:
        raise ValueError(
            f"Assistant message {preferred_assistant_message_id} is not a child of user message {user_message_id}"
        )

    lock_live_chat_session(db_session, user_msg.chat_session_id)
    user_msg.preferred_response_id = preferred_assistant_message_id
    user_msg.latest_child_message_id = preferred_assistant_message_id
    db_session.commit()


def create_new_chat_message(
    chat_session_id: UUID,
    parent_message: ChatMessage,
    message: str,
    token_count: int,
    message_type: MessageType,
    db_session: Session,
    files: list[FileDescriptor] | None = None,
    mentions: list[RecordedMention] | None = None,
    skill_messages: list[PickedSkillMessage] | None = None,
    error: str | None = None,
    commit: bool = True,
    reserved_message_id: int | None = None,
    reasoning_tokens: str | None = None,
    # False for a queued message that becomes its turn's message: its
    # submission already moved the chat, and a later chat must stay newer.
    update_recency: bool = True,
) -> ChatMessage:
    if reserved_message_id is not None:
        existing_message = db_session.query(ChatMessage).get(reserved_message_id)
        if existing_message is None:
            raise ValueError(f"No message found with id {reserved_message_id}")

        existing_message.chat_session_id = chat_session_id
        existing_message.parent_message_id = parent_message.id
        existing_message.message = message
        existing_message.token_count = token_count
        existing_message.message_type = message_type
        existing_message.files = files
        existing_message.mentions = mentions or []
        existing_message.skill_messages = skill_messages or []
        existing_message.error = error
        existing_message.reasoning_tokens = reasoning_tokens
        new_chat_message = existing_message
    else:
        new_chat_message = ChatMessage(
            chat_session_id=chat_session_id,
            parent_message_id=parent_message.id,
            latest_child_message_id=None,
            message=message,
            token_count=token_count,
            message_type=message_type,
            files=files,
            mentions=mentions or [],
            skill_messages=skill_messages or [],
            error=error,
            reasoning_tokens=reasoning_tokens,
        )
        db_session.add(new_chat_message)

    db_session.flush()

    parent_message.latest_child_message_id = new_chat_message.id
    # A user's message is the chat's activity: the sidebar orders chats by it
    # (`time_updated`). Other writes to the chat, such as a rename, leave it.
    if message_type == MessageType.USER and update_recency:
        update_chat_session_updated_at_timestamp(chat_session_id, db_session)
    if commit:
        db_session.commit()

    return new_chat_message


_UUID_PATTERN = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"


def get_chat_session_file_descriptors(
    chat_session_id: UUID, db_session: Session
) -> list[FileDescriptor]:
    """The file descriptors of every message of the chat, on every branch."""
    return [
        descriptor
        for files in db_session.scalars(
            select(ChatMessage.files).where(
                ChatMessage.chat_session_id == chat_session_id,
                ChatMessage.files.is_not(None),
            )
        )
        for descriptor in files or []
    ]


def get_chat_session_user_files(
    chat_session_id: UUID, db_session: Session
) -> list[UserFile]:
    """The user files that the chat's user messages attached, on every
    branch, in the order of their first message. Only file descriptors whose
    `user_file_id` is the UUID of an existing user file count."""
    descriptor = (
        func.jsonb_array_elements(
            case(
                (func.jsonb_typeof(ChatMessage.files) == "array", ChatMessage.files),
                else_=cast(literal("[]"), postgresql.JSONB),
            )
        )
        .table_valued("value")
        .lateral("descriptor")
    )
    raw_id = descriptor.c.value.op("->>", return_type=String)("user_file_id")
    user_file_id = case(
        (raw_id.op("~*")(_UUID_PATTERN), cast(raw_id, postgresql.UUID(as_uuid=True)))
    )
    first_messages = (
        select(
            user_file_id.label("user_file_id"),
            func.min(ChatMessage.id).label("message_id"),
        )
        .select_from(ChatMessage)
        .join(descriptor, true())
        .where(
            ChatMessage.chat_session_id == chat_session_id,
            ChatMessage.message_type == MessageType.USER,
        )
        .group_by(user_file_id)
        .subquery()
    )
    return list(
        db_session.scalars(
            select(UserFile)
            .join(first_messages, first_messages.c.user_file_id == UserFile.id)
            .order_by(first_messages.c.message_id, UserFile.id)
        )
    )


def set_as_latest_chat_message(
    chat_message: ChatMessage,
    user_id: UUID | None,
    db_session: Session,
) -> None:
    parent_message_id = chat_message.parent_message_id

    if parent_message_id is None:
        raise RuntimeError(
            f"Trying to set a latest message without parent, message id: {chat_message.id}"
        )

    parent_message = get_chat_message(
        chat_message_id=parent_message_id, user_id=user_id, db_session=db_session
    )

    lock_live_chat_session(db_session, parent_message.chat_session_id)
    parent_message.latest_child_message_id = chat_message.id

    db_session.commit()


def create_db_search_doc(
    server_search_doc: ServerSearchDoc,
    db_session: Session,
    commit: bool = True,
) -> DBSearchDoc:
    db_search_doc = DBSearchDoc(
        document_id=sanitize_string(server_search_doc.document_id),
        chunk_ind=server_search_doc.chunk_ind,
        semantic_id=sanitize_string(server_search_doc.semantic_identifier),
        link=(
            sanitize_string(server_search_doc.link)
            if server_search_doc.link is not None
            else None
        ),
        blurb=sanitize_string(server_search_doc.blurb),
        source_type=server_search_doc.source_type,
        boost=server_search_doc.boost,
        hidden=server_search_doc.hidden,
        doc_metadata=server_search_doc.metadata,
        is_relevant=server_search_doc.is_relevant,
        relevance_explanation=(
            sanitize_string(server_search_doc.relevance_explanation)
            if server_search_doc.relevance_explanation is not None
            else None
        ),
        score=server_search_doc.score or 0.0,
        match_highlights=[
            sanitize_string(h) for h in server_search_doc.match_highlights
        ],
        updated_at=server_search_doc.updated_at,
        primary_owners=(
            [sanitize_string(o) for o in server_search_doc.primary_owners]
            if server_search_doc.primary_owners is not None
            else None
        ),
        secondary_owners=(
            [sanitize_string(o) for o in server_search_doc.secondary_owners]
            if server_search_doc.secondary_owners is not None
            else None
        ),
        is_internet=server_search_doc.is_internet,
        file_id=server_search_doc.file_id,
    )

    db_session.add(db_search_doc)
    if commit:
        db_session.commit()
    else:
        db_session.flush()
    return db_search_doc


def get_db_search_doc_by_id(doc_id: int, db_session: Session) -> DBSearchDoc | None:
    """There are no safety checks here like user permission etc., use with caution"""
    search_doc = db_session.query(DBSearchDoc).filter(DBSearchDoc.id == doc_id).first()
    return search_doc


def get_db_search_doc_by_document_id(
    document_id: str, db_session: Session
) -> DBSearchDoc | None:
    """Get SearchDoc by document_id field. There are no safety checks here like user permission etc., use with caution"""
    search_doc = (
        db_session.query(DBSearchDoc)
        .filter(DBSearchDoc.document_id == document_id)
        .first()
    )
    return search_doc


def translate_db_search_doc_to_saved_search_doc(
    db_search_doc: DBSearchDoc,
    remove_doc_content: bool = False,
) -> SavedSearchDoc:
    return SavedSearchDoc(
        db_doc_id=db_search_doc.id,
        score=db_search_doc.score,
        document_id=db_search_doc.document_id,
        chunk_ind=db_search_doc.chunk_ind,
        semantic_identifier=db_search_doc.semantic_id,
        link=db_search_doc.link,
        blurb=db_search_doc.blurb if not remove_doc_content else "",
        source_type=db_search_doc.source_type,
        boost=db_search_doc.boost,
        hidden=db_search_doc.hidden,
        metadata=db_search_doc.doc_metadata if not remove_doc_content else {},
        match_highlights=(
            db_search_doc.match_highlights if not remove_doc_content else []
        ),
        relevance_explanation=db_search_doc.relevance_explanation,
        is_relevant=db_search_doc.is_relevant,
        updated_at=db_search_doc.updated_at if not remove_doc_content else None,
        primary_owners=db_search_doc.primary_owners if not remove_doc_content else [],
        secondary_owners=(
            db_search_doc.secondary_owners if not remove_doc_content else []
        ),
        is_internet=db_search_doc.is_internet,
        file_id=db_search_doc.file_id,
    )


def get_chat_message_reasoning(chat_message: ChatMessage) -> str | None:
    """Read displayed thinking from the accepted answer or latest partial output."""
    # Legacy responses have no recorded SDK steps.
    if chat_message.response_status is None:
        return chat_message.reasoning_tokens
    for item in sorted(
        chat_message.response_items,
        key=lambda item: item.step_index,
        reverse=True,
    ):
        if chat_message.response_status == RunStatus.COMPLETE and not item.is_answer:
            continue
        rendering = (
            read_message_rendering(item.rendering)
            if item.rendering is not None
            else MessageRendering()
        )
        if rendering.mode not in (PresentationMode.ANSWER, PresentationMode.RESEARCH):
            continue
        message = item.message
        if rendering.mode == PresentationMode.RESEARCH:
            return "".join(
                block.text
                for block in message.content
                if isinstance(block, (TextContent, ThinkingContent))
            )
        return message.thinking
    return None


def translate_db_message_to_chat_message_detail(
    chat_message: ChatMessage,
    remove_doc_content: bool = False,
) -> ChatMessageDetail:
    current_feedback = None
    if chat_message.chat_message_feedbacks:
        latest_feedback = chat_message.chat_message_feedbacks[-1]
        if latest_feedback.is_positive is not None:
            current_feedback = "like" if latest_feedback.is_positive else "dislike"

    converted_citations = None
    if chat_message.citations and chat_message.search_docs:
        db_doc_id_to_document_id = {
            doc.id: doc.document_id for doc in chat_message.search_docs
        }

        converted_citations = {}
        for citation_num, db_doc_id in chat_message.citations.items():
            document_id = db_doc_id_to_document_id.get(db_doc_id)
            if document_id:
                converted_citations[citation_num] = document_id

    top_documents = [
        translate_db_search_doc_to_saved_search_doc(
            db_doc, remove_doc_content=remove_doc_content
        )
        for db_doc in chat_message.search_docs
    ]
    top_documents = sorted(
        top_documents, key=lambda doc: doc.score or 0.0, reverse=True
    )
    request_params = (
        GenerationRequestParams.model_validate(
            chat_message.request_params, extra="ignore"
        )
        if chat_message.request_params is not None
        else None
    )
    stopped = (
        chat_message.response_status == RunStatus.CANCELLED
        and chat_message.response_failure is not None
        and chat_message.response_failure.kind
        in (
            RunFailureKind.DEADLINE,
            RunFailureKind.STOPPED_BY_USER,
            RunFailureKind.APPROVAL_EXPIRED,
        )
    )
    error_info = (
        None
        if stopped
        else chat_error(chat_message.response_failure)
        if chat_message.response_failure is not None
        else StreamingError(error=chat_message.error)
        if chat_message.error is not None
        else None
    )
    if error_info is not None and request_params is not None:
        error_info.details = {
            **(error_info.details or {}),
            "model": request_params.model_name,
            "provider": request_params.model_provider,
        }
    chat_msg_detail = ChatMessageDetail(
        chat_session_id=chat_message.chat_session_id,
        message_id=chat_message.id,
        parent_message=chat_message.parent_message_id,
        latest_child_message=chat_message.latest_child_message_id,
        message=chat_message.message,
        reasoning_tokens=get_chat_message_reasoning(chat_message),
        request_params=request_params,
        message_type=chat_message.message_type,
        context_docs=top_documents,
        citations=converted_citations,
        time_sent=chat_message.time_sent,
        files=chat_message.files or [],
        mentions=chat_message.mentions,
        error=error_info.error if error_info is not None else None,
        error_info=error_info,
        response_status=chat_message.response_status,
        current_feedback=current_feedback,
        processing_duration_seconds=chat_message.processing_duration_seconds,
        preferred_response_id=chat_message.preferred_response_id,
        model_display_name=chat_message.model_display_name,
        is_multi_model_response=chat_message.is_multi_model_response,
    )

    return chat_msg_detail


def update_chat_session_updated_at_timestamp(
    chat_session_id: UUID, db_session: Session
) -> None:
    """
    Set a chat session's `time_updated` to now: its last activity, by which the
    sidebar orders chats. A new user message, sent or queued, calls it; nothing
    else moves it.
    """

    # Direct SQL update to avoid loading the entire object if it's not already loaded
    db_session.execute(
        update(ChatSession)
        .where(ChatSession.id == chat_session_id)
        .values(time_updated=func.now())
    )


def create_search_doc_from_inference_section(
    inference_section: InferenceSection,
    is_internet: bool,
    db_session: Session,
    score: float = 0.0,
    is_relevant: bool | None = None,
    relevance_explanation: str | None = None,
    commit: bool = False,
) -> DBSearchDoc:
    """Create a SearchDoc in the database from an InferenceSection."""

    db_search_doc = DBSearchDoc(
        document_id=inference_section.center_chunk.document_id,
        chunk_ind=inference_section.center_chunk.chunk_id,
        semantic_id=inference_section.center_chunk.semantic_identifier,
        link=(
            inference_section.center_chunk.source_links.get(0)
            if inference_section.center_chunk.source_links
            else None
        ),
        blurb=inference_section.center_chunk.blurb,
        source_type=inference_section.center_chunk.source_type,
        boost=inference_section.center_chunk.boost,
        hidden=inference_section.center_chunk.hidden,
        doc_metadata=inference_section.center_chunk.metadata,
        score=score,
        is_relevant=is_relevant,
        relevance_explanation=relevance_explanation,
        match_highlights=inference_section.center_chunk.match_highlights,
        updated_at=inference_section.center_chunk.updated_at,
        primary_owners=inference_section.center_chunk.primary_owners or [],
        secondary_owners=inference_section.center_chunk.secondary_owners or [],
        is_internet=is_internet,
    )

    db_session.add(db_search_doc)
    if commit:
        db_session.commit()
    else:
        db_session.flush()

    return db_search_doc


def create_search_doc_from_saved_search_doc(
    saved_search_doc: SavedSearchDoc,
) -> DBSearchDoc:
    """Convert SavedSearchDoc (server model) into DB SearchDoc with correct field mapping."""
    return DBSearchDoc(
        document_id=saved_search_doc.document_id,
        chunk_ind=saved_search_doc.chunk_ind,
        # Map Pydantic semantic_identifier -> DB semantic_id; ensure non-null
        semantic_id=saved_search_doc.semantic_identifier or "Unknown",
        link=saved_search_doc.link,
        blurb=saved_search_doc.blurb,
        source_type=saved_search_doc.source_type,
        boost=saved_search_doc.boost,
        hidden=saved_search_doc.hidden,
        doc_metadata=saved_search_doc.metadata,
        score=saved_search_doc.score or 0.0,
        match_highlights=saved_search_doc.match_highlights,
        updated_at=saved_search_doc.updated_at,
        primary_owners=saved_search_doc.primary_owners,
        secondary_owners=saved_search_doc.secondary_owners,
        is_internet=saved_search_doc.is_internet,
        is_relevant=saved_search_doc.is_relevant,
        relevance_explanation=saved_search_doc.relevance_explanation,
    )


def update_db_session_with_messages(
    db_session: Session,
    chat_message_id: int,
    chat_session_id: UUID,
    message: str | None = None,
    message_type: str | None = None,
    token_count: int | None = None,
    error: str | None = None,
    update_parent_message: bool = True,
    files: list[FileDescriptor] | None = None,
    reasoning_tokens: str | None = None,
    commit: bool = False,
) -> ChatMessage:
    chat_message = (
        db_session.query(ChatMessage)
        .filter(
            ChatMessage.id == chat_message_id,
            ChatMessage.chat_session_id == chat_session_id,
        )
        .first()
    )
    if not chat_message:
        raise ValueError("Chat message with id not found")  # should never happen

    if message:
        chat_message.message = message
    if message_type:
        chat_message.message_type = MessageType(message_type)
    if token_count:
        chat_message.token_count = token_count
    if error:
        chat_message.error = error
    if files is not None:
        chat_message.files = files
    if reasoning_tokens is not None:
        chat_message.reasoning_tokens = reasoning_tokens

    if update_parent_message:
        parent_chat_message = (
            db_session.query(ChatMessage)
            .filter(ChatMessage.id == chat_message.parent_message_id)
            .first()
        )
        if parent_chat_message:
            parent_chat_message.latest_child_message_id = chat_message.id

    if commit:
        db_session.commit()
    else:
        db_session.flush()

    return chat_message


def create_chat_history_chain(
    chat_session_id: UUID,
    db_session: Session,
    prefetch_top_two_level_tool_calls: bool = True,
    prefetch_message_details: bool = False,
    stop_at_message_id: int | None = None,
) -> list[ChatMessage]:
    """Build the linear chain of messages without including the root message"""
    mainline_messages: list[ChatMessage] = []

    all_chat_messages = get_chat_messages_by_session(
        chat_session_id=chat_session_id,
        user_id=None,
        db_session=db_session,
        skip_permission_check=True,
        prefetch_top_two_level_tool_calls=prefetch_top_two_level_tool_calls,
        prefetch_message_details=prefetch_message_details,
    )

    if not all_chat_messages:
        root_message = get_or_create_root_message(
            chat_session_id=chat_session_id, db_session=db_session
        )
    else:
        root_message = all_chat_messages[0]
        if root_message.parent_message is not None:
            raise RuntimeError(
                "Invalid root message, unable to fetch valid chat message sequence"
            )

    current_message: ChatMessage | None = root_message
    previous_message: ChatMessage | None = None
    while current_message is not None:
        child_msg = current_message.latest_child_message

        # Break if at the end of the chain
        # or have reached the `final_id` of the submitted message
        if not child_msg or (
            stop_at_message_id and current_message.id == stop_at_message_id
        ):
            break
        current_message = child_msg

        if (
            current_message.message_type == MessageType.ASSISTANT
            and previous_message is not None
            and previous_message.message_type == MessageType.ASSISTANT
            and mainline_messages
        ):
            # Note that 2 user messages in a row is fine since this is often used for
            # adding custom prompts and reminders
            raise RuntimeError(
                "Invalid message chain, cannot have two assistant messages in a row"
            )
        else:
            mainline_messages.append(current_message)

        previous_message = current_message

    return mainline_messages


def reserve_stream_id(db_session: Session) -> int:
    """A new stream ID for a stream without a new message, such as one that
    continues a suspended response. It comes from the message ID sequence, so
    it never equals another stream's ID, which is a message ID."""
    stream_id = db_session.scalar(
        select(ChatMessage.__table__.c.id.default.next_value())
    )
    if stream_id is None:
        raise RuntimeError("The message ID sequence returned no value")
    return stream_id


def load_message_branch(
    chat_session_id: UUID,
    parent_id: int | None,
    db_session: Session,
    *,
    any_branch: bool = False,
) -> tuple[list[ChatMessage], ChatMessage]:
    """Select the requested branch before adding a user message.

    The parent must be on the selected branch, unless `any_branch`: then a
    parent off it, such as the suspended response of another model of a
    multi-model turn, brings its own ancestry."""
    history = create_chat_history_chain(
        chat_session_id, db_session, prefetch_top_two_level_tool_calls=False
    )
    root = get_or_create_root_message(chat_session_id, db_session)
    if parent_id == AUTO_PLACE_AFTER_LATEST_MESSAGE:
        parent = history[-1] if history else root
    elif parent_id is None or parent_id == root.id:
        return [], root
    else:
        parent_index = next(
            (index for index, message in enumerate(history) if message.id == parent_id),
            None,
        )
        if parent_index is not None:
            history = history[: parent_index + 1]
        else:
            parent_message = db_session.get(ChatMessage, parent_id)
            if (
                not any_branch
                or parent_message is None
                or parent_message.chat_session_id != chat_session_id
            ):
                raise ValueError(
                    "The new message sent is not on the latest mainline of messages"
                )
            ancestry = visible_message_ids(db_session, parent_message)[::-1]
            by_id = {
                message.id: message
                for message in db_session.scalars(
                    select(ChatMessage).where(
                        ChatMessage.id.in_(ancestry), ChatMessage.id != root.id
                    )
                )
            }
            history = [
                by_id[message_id] for message_id in ancestry if message_id in by_id
            ]
        parent = history[-1]

    response_ids = [
        message.id
        for message in history
        if message.message_type == MessageType.ASSISTANT
    ]
    if response_ids:
        db_session.scalars(
            select(ChatMessage)
            .where(ChatMessage.id.in_(response_ids))
            .options(
                load_only(ChatMessage.id),
                selectinload(ChatMessage.response_items),
                selectinload(ChatMessage.search_docs),
                selectinload(ChatMessage.tool_calls),
            )
        ).all()
    picking_ids = [message.id for message in history if message.mentions]
    if picking_ids:
        db_session.scalars(
            select(ChatMessage)
            .where(ChatMessage.id.in_(picking_ids))
            .options(load_only(ChatMessage.id, ChatMessage.skill_messages))
        ).all()
    return history, parent


def find_summary_for_ancestry(
    db_session: Session,
    session_id: UUID,
    message_ids: list[int],
) -> ChatMessage | None:
    """Find a summary on selected ancestry; IDs must run from newest to oldest."""
    if not message_ids:
        return None
    # One array parameter keeps the query the same size however long the history is.
    ancestry = bindparam("ancestry", message_ids, type_=postgresql.ARRAY(Integer))
    return db_session.scalar(
        select(ChatMessage)
        .where(
            ChatMessage.chat_session_id == session_id,
            ChatMessage.message_type == MessageType.SUMMARY,
            ChatMessage.parent_message_id == any_(ancestry),
        )
        # Nearest ancestor first, then the newest summary on that ancestor.
        .order_by(
            func.array_position(ancestry, ChatMessage.parent_message_id),
            ChatMessage.id.desc(),
        )
        .limit(1)
    )


def compacted_response_ids(db_session: Session, session_id: UUID) -> set[int]:
    """The session's responses that have a context summary saved under them:
    the response compacted its context, or the chat compacted it after the
    response (`chat/cache_expiry.py`)."""
    parent_ids = db_session.scalars(
        select(ChatMessage.parent_message_id).where(
            ChatMessage.chat_session_id == session_id,
            ChatMessage.message_type == MessageType.SUMMARY,
        )
    )
    return {parent_id for parent_id in parent_ids if parent_id is not None}


def checkpoint_from_summary(message: ChatMessage | None) -> CompactionCheckpoint | None:
    if message is None:
        return None
    if message.last_summarized_message_id is None:
        return None
    return CompactionCheckpoint(
        summary=message.message,
        covered_through_message_id=message.last_summarized_message_id,
    )


def find_summary_for_branch(
    db_session: Session,
    chat_history: list[ChatMessage],
) -> ChatMessage | None:
    """Find the summary on the nearest selected ancestor, regardless of save time."""
    if not chat_history:
        return None
    return find_summary_for_ancestry(
        db_session,
        chat_history[0].chat_session_id,
        [message.id for message in reversed(chat_history)],
    )


def latest_chat_response(
    db_session: Session, chat_session_id: UUID, response_id: int
) -> ChatMessage | None:
    """The response while it ends the selected branch of a live session that
    has no newer message other than summaries; None otherwise."""
    _, branch = get_selected_branch(db_session, chat_session_id)
    if not branch.message_ids or branch.message_ids[0] != response_id:
        return None
    newer = db_session.scalar(
        select(ChatMessage.id)
        .where(
            ChatMessage.chat_session_id == chat_session_id,
            ChatMessage.id > response_id,
            ChatMessage.message_type != MessageType.SUMMARY,
        )
        .limit(1)
    )
    response = db_session.get(ChatMessage, response_id)
    if newer is not None or response is None or response.chat_session.deleted:
        return None
    return response


def get_selected_branch(
    session: Session, chat_session_id: UUID
) -> tuple[ChatMessage | None, ChatBranch]:
    """Return the selected latest response and the message IDs on its branch."""
    branch = (
        select(
            ChatMessage.id,
            ChatMessage.latest_child_message_id,
            literal(0).label("depth"),
        )
        .where(
            ChatMessage.chat_session_id == chat_session_id,
            ChatMessage.parent_message_id.is_(None),
        )
        .cte("selected_branch", recursive=True)
    )
    branch = branch.union_all(
        select(
            ChatMessage.id,
            ChatMessage.latest_child_message_id,
            branch.c.depth + 1,
        )
        .join(branch, ChatMessage.id == branch.c.latest_child_message_id)
        .where(
            ChatMessage.chat_session_id == chat_session_id,
            branch.c.depth < MAX_CONVERSATION_MESSAGES,
        )
    )
    message_ids = list(
        session.scalars(select(branch.c.id).order_by(branch.c.depth.desc()))
    )
    # Follow only IDs; queue checks do not need response content or tool results.
    selected = (
        session.scalar(
            select(ChatMessage)
            .where(
                ChatMessage.id == message_ids[0],
                ChatMessage.message_type == MessageType.ASSISTANT,
            )
            .options(
                load_only(
                    ChatMessage.id,
                    ChatMessage.chat_session_id,
                    ChatMessage.parent_message_id,
                    ChatMessage.response_status,
                )
            )
        )
        if message_ids
        else None
    )
    return selected, ChatBranch(
        chat_session_id=chat_session_id, message_ids=message_ids
    )


def visible_message_ids(db_session: Session, message: ChatMessage) -> list[int]:
    """Return the selected ancestry, including the current response."""
    ancestry = (
        select(
            ChatMessage.id,
            ChatMessage.parent_message_id,
            ChatMessage.chat_session_id,
            literal(0).label("depth"),
        )
        .where(ChatMessage.id == message.id)
        .cte("agent_ancestry", recursive=True)
    )
    ancestry = ancestry.union_all(
        select(
            ChatMessage.id,
            ChatMessage.parent_message_id,
            ChatMessage.chat_session_id,
            ancestry.c.depth + 1,
        )
        .join(ancestry, ChatMessage.id == ancestry.c.parent_message_id)
        .where(ancestry.c.depth < MAX_CONVERSATION_MESSAGES)
    )
    rows = TypeAdapter(list[HistoryLink]).validate_python(
        db_session.execute(select(ancestry)).mappings().all()
    )
    if any(row.chat_session_id != message.chat_session_id for row in rows):
        raise ValueError("Chat history crosses sessions")
    parents = {row.id: row.parent_message_id for row in rows}
    ids: list[int] = []
    visited: set[int] = set()
    current: int | None = message.id
    while current is not None:
        if current in visited:
            raise ValueError("Chat history contains a cycle")
        ids.append(current)
        visited.add(current)
        if current not in parents:
            raise ValueError(
                "Chat history exceeds its traversal limit or has a missing ancestor"
            )
        current = parents[current]
    return ids


def session_ancestors(
    db_session: Session, agent_ids: list[UUID]
) -> dict[UUID, SessionAncestor]:
    ancestors = (
        select(
            ChatSession.id,
            ChatSession.agent_name,
            ChatMessage.chat_session_id.label("parent_id"),
            literal(0).label("depth"),
        )
        .outerjoin(ChatMessage, ChatMessage.id == ChatSession.spawned_by_message_id)
        .where(ChatSession.id.in_(agent_ids))
        .cte("session_ancestors", recursive=True)
    )
    ancestors = ancestors.union_all(
        select(
            ChatSession.id,
            ChatSession.agent_name,
            ChatMessage.chat_session_id,
            ancestors.c.depth + 1,
        )
        .join(ancestors, ChatSession.id == ancestors.c.parent_id)
        .outerjoin(ChatMessage, ChatMessage.id == ChatSession.spawned_by_message_id)
        .where(ancestors.c.depth < MAX_AGENT_DEPTH)
    )
    rows = TypeAdapter(list[SessionAncestor]).validate_python(
        db_session.execute(select(ancestors).order_by(ancestors.c.depth.desc()))
        .mappings()
        .all()
    )
    return {row.id: row for row in rows}


def agent_ancestor_chain(
    agent_id: UUID, ancestors: dict[UUID, SessionAncestor]
) -> list[SessionAncestor]:
    """Return this agent and its parents, with a complete and acyclic ancestry."""
    chain: list[SessionAncestor] = []
    visited: set[UUID] = set()
    current: UUID | None = agent_id
    while current is not None:
        if current in visited or len(visited) > MAX_AGENT_DEPTH:
            raise ValueError("Agent hierarchy contains a cycle or exceeds its limit")
        visited.add(current)
        ancestor = ancestors.get(current)
        if ancestor is None:
            raise ValueError("Agent parent is unavailable")
        chain.append(ancestor)
        current = ancestor.parent_id
    return chain


def agent_path_from_ancestors(
    agent_id: UUID, ancestors: dict[UUID, SessionAncestor]
) -> str:
    segments = [
        ancestor.agent_name or "root"
        for ancestor in agent_ancestor_chain(agent_id, ancestors)
    ]
    return "/" + "/".join(reversed(segments))


def agent_session_path(db_session: Session, agent: ChatSession) -> str:
    if agent.spawned_by_message_id is None:
        return f"/{agent.agent_name or 'root'}"
    return agent_path_from_ancestors(
        agent.id, session_ancestors(db_session, [agent.id])
    )


def agent_subtree_ids(
    db_session: Session, chat_session_id: UUID, agent_id: UUID
) -> set[UUID]:
    """The agent and the agents below it, or empty when the agent is not one
    of the chat's agents below its root."""
    ancestors = session_ancestors(db_session, [agent_id])
    try:
        chain = agent_ancestor_chain(agent_id, ancestors)
    except ValueError:
        return set()
    if len(chain) < 2 or chain[-1].id != chat_session_id:
        return set()
    subtree = (
        select(ChatSession.id)
        .where(ChatSession.id == agent_id)
        .cte("agent_subtree", recursive=True)
    )
    # UNION stops traversal if corrupt ancestry repeats a row.
    subtree = subtree.union(
        select(ChatSession.id)
        .join(ChatMessage, ChatMessage.id == ChatSession.spawned_by_message_id)
        .join(subtree, ChatMessage.chat_session_id == subtree.c.id)
    )
    return set(db_session.scalars(select(subtree.c.id)))


def response_invocation(response: ChatMessage) -> ToolCall | None:
    """The tool call that started a child response; its question records it."""
    question = response.parent_message
    return question.invoking_tool_call if question is not None else None


# Correlates with the enclosing query's ChatMessage.
_DELIVERS_RESULT = exists().where(
    ChatInput.source == InputSource.AGENT_RESULT,
    ChatInput.source_response_id == ChatMessage.id,
)


def _response_ancestry_select() -> Select:
    question = aliased(ChatMessage)
    spawning_response = aliased(ChatMessage)
    return (
        select(
            ChatMessage.id.label("message_id"),
            ChatMessage.chat_session_id.label("session_id"),
            ChatMessage.response_status.label("status"),
            ChatSession.spawned_by_message_id,
            spawning_response.chat_session_id.label("parent_session_id"),
            ToolCall.parent_chat_message_id.label("parent_response_id"),
            question.parent_message_id.label("previous_response_id"),
            _DELIVERS_RESULT.label("delivers_result"),
        )
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .outerjoin(question, question.id == ChatMessage.parent_message_id)
        .outerjoin(ToolCall, ToolCall.id == question.invoking_tool_call_id)
        .outerjoin(
            spawning_response,
            spawning_response.id == ChatSession.spawned_by_message_id,
        )
    )


def response_invocation_chain(
    db_session: Session, response_id: int
) -> list[ResponseAncestry]:
    """The response, then each response whose tool call started the one before it.

    The chain ends at the root response. Agents can message each other, so it
    can be longer than the spawn depth. Each step goes to an older response, so
    the walk ends without a length limit. Empty when the response is missing.
    """
    chain = (
        _response_ancestry_select()
        .where(ChatMessage.id == response_id)
        .cte("response_invocation_chain", recursive=True)
    )
    chain = chain.union_all(
        _response_ancestry_select()
        .join(chain, ChatMessage.id == chain.c.parent_response_id)
        .where(
            chain.c.spawned_by_message_id.is_not(None),
            ChatMessage.id < chain.c.message_id,
        )
    )
    rows = TypeAdapter(list[ResponseAncestry]).validate_python(
        db_session.execute(select(chain).order_by(chain.c.message_id.desc()))
        .mappings()
        .all()
    )
    if rows and rows[-1].spawned_by_message_id is not None:
        raise ValueError("Child response is missing its invocation")
    return rows


def foreground_tree_response_ids(
    db_session: Session, response_ids: Collection[int]
) -> set[int]:
    """The responses, and the responses that their tool calls started, at any
    depth, except background runs and the responses below them.

    It reads the invocation links of `response_invocation_chain` in the other
    direction. They are saved when a child run starts, so the tree includes
    the agents of a run that still runs.
    """
    tree = (
        _response_ancestry_select()
        .where(ChatMessage.id.in_(response_ids))
        .cte("foreground_tree", recursive=True)
    )
    # UNION stops the walk if corrupt links repeat a row.
    tree = tree.union(
        _response_ancestry_select()
        .join(tree, ToolCall.parent_chat_message_id == tree.c.message_id)
        .where(
            ChatSession.spawned_by_message_id.is_not(None),
            ChatMessage.id > tree.c.message_id,
            ~_DELIVERS_RESULT,
        )
    )
    return set(db_session.scalars(select(tree.c.message_id)))


def ownership_root_id(db_session: Session, response_id: int) -> int | None:
    """The newest turn root that the response's run depends on.

    A child run depends on the turn whose tool call started it and on the turns
    of its previous runs. Another turn can continue an agent, so a previous run
    can belong to a later turn than the invocation. All of these roots are on
    one branch, so the newest is the latest. None when the response is missing.
    """
    question = aliased(ChatMessage)
    nodes = (
        select(
            ChatMessage.id.label("message_id"),
            ChatSession.spawned_by_message_id,
            ToolCall.parent_chat_message_id.label("invoker_id"),
            question.parent_message_id.label("previous_id"),
        )
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .outerjoin(question, question.id == ChatMessage.parent_message_id)
        .outerjoin(ToolCall, ToolCall.id == question.invoking_tool_call_id)
    )
    walk = nodes.where(ChatMessage.id == response_id).cte(
        "ownership_root_walk", recursive=True
    )
    # Each step goes to an older response, so the walk ends.
    walk = walk.union(
        nodes.join(
            walk,
            or_(
                ChatMessage.id == walk.c.invoker_id,
                ChatMessage.id == walk.c.previous_id,
            ),
        ).where(
            walk.c.spawned_by_message_id.is_not(None),
            ChatMessage.id < walk.c.message_id,
        )
    )
    return db_session.scalar(
        select(func.max(walk.c.message_id)).where(
            walk.c.spawned_by_message_id.is_(None)
        )
    )


def root_response_id(db_session: Session, response: ChatMessage) -> int:
    """The newest turn root of the response's run; see `ownership_root_id`."""
    root_id = ownership_root_id(db_session, response.id)
    if root_id is None:
        raise ValueError("Response is unavailable")
    return root_id


def response_on_branch(
    db_session: Session, response: ChatMessage, branch_ids: Collection[int]
) -> bool:
    """Whether the turns that the response's run depends on are on the branch.

    A child run belongs to every later turn of the branch that started it.
    """
    return root_response_id(db_session, response) in branch_ids


def parent_session_id(db_session: Session, session: ChatSession) -> UUID | None:
    if session.spawned_by_message_id is None:
        return None
    parent_id = db_session.scalar(
        select(ChatMessage.chat_session_id).where(
            ChatMessage.id == session.spawned_by_message_id
        )
    )
    if parent_id is None:
        raise ValueError("Agent creation message is unavailable")
    return parent_id


def add_chat_session__no_commit(db_session: Session, row: ChatSession) -> None:
    db_session.add(row)


def save_chat_session_argument_headers__no_commit(
    db_session: Session, chat_session_id: UUID, values: dict[str, str] | None
) -> None:
    """Save the chat's tool argument header values from a session that did
    not load the chat."""
    db_session.execute(
        update(ChatSession)
        .where(ChatSession.id == chat_session_id)
        .values(tool_argument_headers=values)
    )
