"""The operations over the user's published files (artifacts) that both
tool families run: the library tools and the artifact tool
(sandbox_tools.py). Each takes the library tools' argument model, runs
one operation and returns its typed result; errors that the model can act
on are ToolCallExceptions (errors.py:artifact_errors)."""

import base64
import posixpath
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from contextvars import copy_context
from datetime import datetime
from enum import Enum
from functools import partial
from io import BytesIO
from itertools import chain, count, zip_longest
from typing import Literal, NamedTuple
from uuid import UUID

import regex
from pydantic import BaseModel, JsonValue, TypeAdapter
from sqlalchemy.orm import Session

from onyx.access.access import get_acl_for_user
from onyx.configs import app_configs
from onyx.configs.app_configs import DISABLE_VECTOR_DB
from onyx.configs.constants import DocumentSource
from onyx.context.search.models import ChunkIndexRequest, IndexFilters, InferenceChunk
from onyx.context.search.retrieval.search_runner import search_chunks
from onyx.db.approval_request import approved_request
from onyx.db.chat import (
    delete_chat_artifact,
    delete_unpublished_chat_artifacts,
    get_user_artifact_search_candidates,
    get_user_published_file,
    get_user_published_files,
    get_user_published_files_by_id,
    rename_chat_artifact,
    save_chat_artifact,
)
from onyx.db.chat_artifact_sql import search_terms
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.library_access import (
    has_no_library_access,
    owns_chat_file,
    require_owned_item,
)
from onyx.db.library_chat_files import seen_version
from onyx.db.library_delete import purge_items
from onyx.db.library_files import save_chat_file_to_library
from onyx.db.library_folders import rename_item
from onyx.db.library_names import effective_file_name, validate_file_rename
from onyx.db.library_placement import chat_file_at_path
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.library_views import owned_file_view
from onyx.db.models import User
from onyx.db.search_settings import get_current_search_settings
from onyx.db.users import fetch_user_by_id
from onyx.document_index.factory import get_default_document_index
from onyx.document_index.interfaces import DocumentIndex
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.constants import ARTIFACT_TEXT_MAX_FILE_BYTES
from onyx.file_store.models import ArtifactText
from onyx.file_store.utils import (
    chat_output_file_type,
    get_or_extract_artifact_text,
)
from onyx.indexing.chat_artifact_index import (
    apply_searchable_change,
    delete_chat_artifacts_from_index,
    send_chat_artifact_index_tasks,
)
from onyx.integrations.models import (
    LIBRARY_FORCED_WRITE_ACTION,
    LIBRARY_UNRULED_WRITE_ACTION,
)
from onyx.library.collab.submit_models import content_sha256
from onyx.llm.cancellation import CancellationSignal, wait_for_future
from onyx.llm.models import ToolResult
from onyx.microvm.models import FileType
from onyx.natural_language_processing.english_stopwords import strip_stopwords
from onyx.natural_language_processing.search_nlp_models import EmbeddingModel
from onyx.server.features.sandbox.harness_base import (
    ARTIFACT_FILES_DIR,
    CHAT_FILES_DIR,
    HarnessSandbox,
    SandboxPathError,
    chat_file_name,
    safe_file_name,
    session_relative_path,
)
from onyx.server.features.sandbox.models import (
    HarnessSandboxRef,
    RenderedPreview,
    RenderSessionFile,
    session_workspace,
)
from onyx.tools.models import (
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolCallException,
)
from onyx.tools.tool_implementations.sandbox import file_copies, library_coedit
from onyx.tools.tool_implementations.sandbox.artifact_text import (
    artifact_lines,
    find_lines,
    read_lines,
)
from onyx.tools.tool_implementations.sandbox.errors import artifact_errors, tool_error
from onyx.tools.tool_implementations.sandbox.models import (
    ARTIFACT_CURSOR,
    ARTIFACT_RESULT_MAX_CHARS,
    ARTIFACTS_LIST_MAX_LIMIT,
    FIND_TIMEOUT_SECONDS,
    LIBRARY_SEARCH_CHUNKS_PER_QUERY,
    LIBRARY_SEARCH_MAX_CANDIDATES,
    LIBRARY_SEARCH_MAX_SNIPPETS,
    LIBRARY_SEARCH_MAX_TOP_K,
    LIBRARY_SEARCH_RETRIEVALS_PER_QUERY,
    LIBRARY_SEARCH_SNIPPET_MAX_CHARS,
    LIBRARY_SEARCH_WINDOW,
    PUBLISH_FILES_MAX_BYTES,
    PUBLISH_FILES_MAX_TITLE_CHARS,
    VERSION_REASON_MAX_CHARS,
    ArtifactAtPath,
    ArtifactCursor,
    ArtifactFileReference,
    ArtifactList,
    ArtifactsFound,
    ArtifactsRead,
    ArtifactTarget,
    ArtifactVersionConflict,
    DeleteOperation,
    ForcedReplaceArguments,
    FoundText,
    KeptTitle,
    LibraryCreateLibraryFileArguments,
    LibraryEditArguments,
    LibraryFindArguments,
    LibraryListArguments,
    LibraryListFilters,
    LibraryPrepareMaterializeArguments,
    LibraryReadArguments,
    LibraryReplaceLibraryFileArguments,
    LibraryRequest,
    LibrarySearchArguments,
    LibrarySearchCursor,
    LibrarySearchHit,
    LibrarySearchResult,
    LibraryWriteArguments,
    ListedArtifact,
    ManageLibraryArguments,
    ManageResult,
    ManageResults,
    MaterializeDestination,
    MaterializedItem,
    MaterializedItems,
    PublishedFile,
    PublishFileArgument,
    PublishFileSource,
    ReadItem,
    ReadText,
    RenameOperation,
    RestoreVersionOperation,
    SaveToLibraryOperation,
    UpdateOperation,
    artifact_extension,
    artifact_url,
    is_text_type,
    shown_artifact,
    text_line_count,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from onyx.tools.tool_implementations.sandbox.workbook_values import (
    fill_formula_values,
)
from onyx.tools.tool_implementations.search.search_utils import (
    weighted_reciprocal_rank_fusion_with_scores,
)
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import sanitize_string
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel
from shared_configs.configs import MODEL_SERVER_HOST, MODEL_SERVER_PORT

logger = setup_logger()

_SLOT_CHECK_SECONDS = 1.0
# The most writes of one dedupe copy: other writers can take names after
# the listing.
_MATERIALIZE_NAME_TRIES = 5


def _copy_directory(session_id: UUID, directory: str) -> str:
    """`directory` as a normalized path relative to the working directory.
    A tool error unless it is in the working directory, outside CHAT_FILES_DIR
    or in ARTIFACT_FILES_DIR: the chat file copies own the rest of
    CHAT_FILES_DIR."""
    try:
        relative = session_relative_path(session_id, directory)
    except SandboxPathError as error:
        raise tool_error(str(error)) from error
    if f"{relative}/".startswith(
        f"{CHAT_FILES_DIR}/"
    ) and not f"{relative}/".startswith(f"{ARTIFACT_FILES_DIR}/"):
        raise tool_error(
            f"{directory!r} is not a destination: use a directory outside "
            f"{CHAT_FILES_DIR}/ or in {ARTIFACT_FILES_DIR}/"
        )
    return relative


# What every Library tool answers to a user who is not active.
NO_REACH = "No Library file that you can reach"


# What a forced save answers without its approval, also for the user's own
# file.
NOT_APPROVED_FORCED = (
    "Nothing changed: a save with no merge needs the user's approval each time."
)
# Added in a run that cannot ask the user (ApprovalMode other than
# INTERACTIVE), where the call ran with no card.
CANNOT_ASK = "This run cannot ask the user."


class ToolCallRef(NamedTuple):
    """The request that a write's tool call waited for (None: no request),
    and whether the run can ask the user."""

    approval_id: str | None
    can_ask: bool


def _writable_file(
    db_session: Session,
    user_id: UUID,
    reference: ArtifactFileReference,
    *,
    in_chat: UUID | None,
) -> ListedArtifact:
    """The file that a write from the chat `in_chat` changes: a Library file
    that the user owns, or a chat file of `in_chat`."""
    return _published_file(db_session, user_id, reference, "change", in_chat=in_chat)


def _require_forced_approval(db_session: Session, call: ToolCallRef) -> None:
    """A forced save needs an approved request of its call under
    LIBRARY_FORCED_WRITE_ACTION whose card has the forced line."""
    approved = approved_request(
        db_session,
        call.approval_id,
        ToolApprovalScope(builtin_action=LIBRARY_FORCED_WRITE_ACTION),
    )
    card = None if approved is None else approved.arguments
    if not isinstance(card, dict) or card.get(_FORCED_KEY) != _FORCED_LINE:
        raise tool_error(
            NOT_APPROVED_FORCED
            if call.can_ask
            else f"{NOT_APPROVED_FORCED} {CANNOT_ASK}"
        )


def _require_active_user(user_id: UUID) -> None:
    """A tool error for a user who is not active."""
    with artifact_errors("The lookup"):
        with get_session_with_current_tenant() as db_session:
            user = fetch_user_by_id(db_session, user_id)
            if user is None or not user.is_active:
                raise tool_error(NO_REACH)


def _published_file(
    db_session: Session,
    user_id: UUID,
    reference: ArtifactFileReference,
    verb: Literal["read", "change"] | None = None,
    library_owner: User | None = None,
    *,
    in_chat: UUID | None,
) -> ListedArtifact:
    """The published file version that `reference` names, of the files that
    the user's tools in the chat `in_chat` reach (`get_user_published_file`). A tool error when
    there is none; it names the artifact's newest version when only the
    version is missing.

    With a `verb`, a tool also reaches each Library file that the user owns.
    A file of another user and a file that does not exist give the same
    error. A write looks up through `_writable_file`. `library_owner`: the
    user, when the caller fetched it in `db_session` already."""
    target = reference.file_id or reference.library_file_id
    not_found = f"No published file {target} in your chats"
    if verb is None:
        library_owner = None
    else:
        not_found = f"No file {target} that you can {verb}"
        if library_owner is None:
            library_owner = fetch_user_by_id(db_session, user_id)
        if library_owner is None:
            raise tool_error(not_found)
    file = get_user_published_file(
        db_session,
        user_id,
        file_id=reference.file_id,
        artifact_id=reference.library_file_id,
        version=reference.version_number,
        in_chat=in_chat,
        library_owner=library_owner,
    )
    if file is not None:
        return file
    if reference.file_id is not None:
        # Models give a library_file_id as file_id; it names the file's
        # newest version.
        try:
            library_file_id = UUID(reference.file_id)
        except ValueError:
            pass
        else:
            return _published_file(
                db_session,
                user_id,
                ArtifactFileReference(library_file_id=library_file_id),
                verb,
                library_owner,
                in_chat=in_chat,
            )
    newest = (
        None
        if reference.version_number is None
        else get_user_published_file(
            db_session,
            user_id,
            artifact_id=reference.library_file_id,
            in_chat=in_chat,
            library_owner=library_owner,
        )
    )
    if newest is not None:
        raise tool_error(
            f"No version {reference.version_number} of {reference.library_file_id}; "
            f"its newest is {newest.version_number}"
        )
    raise tool_error(not_found)


def _account(db_session: Session, user_id: UUID) -> User:
    user = fetch_user_by_id(db_session, user_id)
    if user is None:
        raise tool_error("Your account was not found")
    return user


def _keep_in_library(user_id: UUID, artifact_ids: Sequence[UUID]) -> None:
    """Put each file that the model published or wrote into the user's
    Library: a tool call keeps a file. A file in the Library stays where it
    is. A user with no Library keeps chat files."""
    if not app_configs.LIBRARY_ENABLED or not artifact_ids:
        return
    with get_session_with_current_tenant() as db_session:
        account = _account(db_session, user_id)
        if has_no_library_access(account):
            return
        for artifact_id in artifact_ids:
            save_chat_file_to_library(db_session, account, artifact_id, None)


def _take_current_names(files: Sequence[PublishedFile]) -> None:
    """Give each card the name that its file has now: a move into the Library
    renames a file whose name is taken there."""
    with get_session_with_current_tenant() as db_session:
        for file in files:
            if file.artifact_id is not None:
                file.name = (
                    effective_file_name(db_session, file.artifact_id) or file.name
                )


def _library_item_for_change(
    db_session: Session, user_id: UUID, file: ListedArtifact, in_chat: UUID
) -> LibraryItemRef | None:
    """The Library item of `file`, for a rename or delete, after the check
    that the user owns it; None for a chat file of `in_chat`, which is not in
    the Library."""
    user = _account(db_session, user_id)
    if owns_chat_file(db_session, user, file.library_file_id, in_chat):
        return None
    item = LibraryItemRef(kind=ItemKind.FILE, id=file.library_file_id)
    require_owned_item(db_session, user, item)
    return item


def _rename_file(
    db_session: Session,
    user_id: UUID,
    file: ListedArtifact,
    name: str,
    in_chat: UUID,
) -> None:
    """Rename `file` to the checked `name`: a Library file by the Library's
    name rules, a chat file of `in_chat` under its row lock. Does not
    commit."""
    item = _library_item_for_change(db_session, user_id, file, in_chat)
    if item is not None:
        rename_item(db_session, item, name)
        return
    rename_chat_artifact(db_session, file.library_file_id, name)
    # A save to the Library can move the file in before the row lock.
    if not owns_chat_file(
        db_session, _account(db_session, user_id), file.library_file_id, in_chat
    ):
        raise tool_error("Nothing changed: the file moved to the Library; try again")


def _manage_result(
    operation: RenameOperation | SaveToLibraryOperation, file: ListedArtifact
) -> ManageResult:
    return ManageResult(
        operation=operation.operation,
        ok=True,
        library_file_id=file.library_file_id,
        file_id=file.file_id,
        version_number=file.version_number,
        file_name=file.file_name,
        url=file.url,
    )


def _short_text(text: str | None, max_chars: int) -> str | None:
    """A title or version reason as a save keeps it: without NUL, which
    Postgres text cannot hold, trimmed and cut to `max_chars`; None when
    blank."""
    return sanitize_string(text or "").strip()[:max_chars].rstrip() or None


def _checked_name(new_name: str, current: str) -> str:
    """`new_name` by the Library rename rule, and a name that safe_file_name
    keeps, so the file keeps it in the VM."""
    try:
        new_name = validate_file_rename(new_name, current)
    except OnyxError as error:
        raise tool_error(error.detail) from error
    if safe_file_name([new_name]) != new_name:
        raise tool_error(
            f"{new_name!r} is not a file name that the VM keeps; "
            f"try {safe_file_name([new_name])!r}"
        )
    return new_name


class Published(NamedTuple):
    """What a publish left: the card of each new version, in the order of
    the files, the notes of the saves through the submit function, and the
    line count of each new text version by its file ID."""

    files: list[PublishedFile]
    notes: list[str]
    line_counts: dict[str, int]


_PUBLISH_RACED = (
    "Nothing changed: another call published {name} at the same time. Make "
    "the same call again."
)


def _write_content(
    sandbox: HarnessSandbox, ref: HarnessSandboxRef, requested: PublishFileSource
) -> None:
    """Write a file's `content`, if it has one, to its path in the VM, so the
    publish reads it as a file from a command."""
    if requested.content is not None:
        sandbox.write_file(ref, requested.path, requested.content.encode())


def _publish_existing(
    turn: SandboxTurn,
    cancellation: CancellationSignal,
    ref: HarnessSandboxRef,
    requested: PublishFileArgument,
    *,
    path: str,
    title: str | None,
    version_reason: str | None,
    render_budget: library_coedit.RenderBudget,
) -> tuple[UUID, library_coedit.CopySaved] | None:
    """A publish of `requested` (at the absolute `path`) to a file that
    exists, through the submit from the sandbox copy: the file and what the
    submit left. None: the publish makes a new file."""
    name = posixpath.basename(path)
    with get_session_with_current_tenant() as db_session:
        file_id = chat_file_at_path(
            db_session, chat_session_id=ref.session_id, path=path
        )
        if file_id is None:
            return None
        file = _writable_file(
            db_session,
            turn.user_id,
            ArtifactFileReference(library_file_id=file_id),
            in_chat=turn.chat_session_id,
        )
    saved = library_coedit.submit_copy(
        turn,
        cancellation,
        ref,
        file,
        library_coedit.copy_path_of(turn.chat_session_id, requested.path),
        named_version=None,
        title=title,
        version_reason=version_reason,
        action="The publish",
        render_budget=render_budget,
    )
    if saved.note is not None:
        saved.note = f"{name}: {saved.note}"
    return file_id, saved


def _raise_partial_publish(
    error: BaseException, submitted: list[PublishedFile], notes: list[str]
) -> None:
    """For a publish that failed after the submit function saved some of its
    files: a tool error that lists those versions, which stay. A Stop ends the
    call with the interrupted result, which carries no text of the tool, so the
    versions go to the log only."""
    saved = ", ".join(f"{file.name} version {file.version}" for file in submitted)
    if not isinstance(error, ToolCallException):
        logger.info("library_publish_stopped_after_saves versions=%s", saved)
        return
    raise tool_error(
        f"{error.llm_facing_message}\nThese new versions were saved before the "
        f"error, and they stay: {saved}" + "".join(f"\n{note}" for note in notes)
    ) from error


def _workspace_path(chat_session_id: UUID, path: str) -> str:
    """`path`, relative to the chat's workspace or absolute, as the normalized
    absolute path that keys the chat's artifact at that path."""
    return posixpath.normpath(posixpath.join(session_workspace(chat_session_id), path))


def _save_version(
    data: bytes,
    *,
    name: str,
    title: str | None | KeptTitle,
    target: ArtifactTarget,
    rendered: RenderedPreview | None = None,
    actor_user_id: UUID | None = None,
    expected_version: int | None = None,
    version_reason: str | None = None,
) -> PublishedFile:
    """Save `data` as the next version of `target` (`save_chat_artifact`),
    with the type of `name` and the thumbnail and preview PDF of `rendered`.
    The caller sends the indexing task."""
    return save_chat_artifact(
        data,
        name=name,
        mime_type=chat_output_file_type(name),
        title=title,
        thumbnail=None if rendered is None else rendered.first_page,
        preview_pdf=None
        if rendered is None or rendered.pdf is None
        else BytesIO(rendered.pdf),
        target=target,
        actor_user_id=actor_user_id,
        expected_version=expected_version,
        version_reason=version_reason,
    )


def publish(
    turn: SandboxTurn,
    cancellation: CancellationSignal,
    files: Sequence[PublishFileSource],
    *,
    version_reason: str | None = None,
) -> Published:
    """Copy files from the VM to the file store, each as the next version
    of the root chat's artifact at the file's path. Each file goes to the
    user's Library (`_keep_in_library`), also one with no new version. A
    file with `content` is written to its
    path first, so it stays in the VM as a file from a command does. A PDF,
    PowerPoint or Word file also gets a thumbnail (and a preview PDF) drawn in
    the VM; the renders of a call share RENDER_PREVIEW_BUDGET_SECONDS, and a
    file whose render fails or comes late publishes without them. An .xlsx
    file whose formulas have no stored values gets them first
    (workbook_values).

    A file that exists gets its version through the submit function from its
    sandbox copy; such a version stays when a later file of the call fails, and
    the error says so. A new file is a plain save that refuses a file which
    another call made at the same time, and the call publishes all of its new
    files or none; after the call, each new file is recorded as a copy of its
    first version (library_coedit.record_publish)."""
    sandbox = turn.sandbox
    version_reason = _short_text(version_reason, VERSION_REASON_MAX_CHARS)
    paths = Counter(
        _workspace_path(turn.chat_session_id, requested.path) for requested in files
    )
    repeated = [posixpath.basename(path) for path, times in paths.items() if times > 1]
    if repeated:
        raise tool_error(
            f"Nothing changed: the call names {', '.join(repeated)} more than "
            "once. Make the call again with each file one time."
        )
    published: list[PublishedFile] = []
    shown: list[PublishedFile] = []
    notes: list[str] = []
    line_counts: dict[str, int] = {}
    submitted: list[PublishedFile] = []
    existing_ids: list[UUID] = []
    # A new file, its stored sandbox path, the checkout generation read
    # before its bytes, and the hash of the bytes that it saved.
    to_record: list[tuple[PublishedFile, str, int | None, str]] = []
    try:
        with artifact_errors("The publish"):
            # The turn's chat session is the root chat's, whose readers
            # may download the files; subagent runs share it.
            ref = turn.start_call()
            render_budget = library_coedit.RenderBudget()
            for requested in files:
                cancellation.check()
                path = _workspace_path(ref.session_id, requested.path)
                _write_content(sandbox, ref, requested)
                fill_formula_values(sandbox, ref, path)
                name = posixpath.basename(path)
                title = _short_text(requested.title, PUBLISH_FILES_MAX_TITLE_CHARS)
                existing = _publish_existing(
                    turn,
                    cancellation,
                    ref,
                    requested,
                    path=path,
                    title=title,
                    version_reason=version_reason,
                    render_budget=render_budget,
                )
                if existing is not None:
                    file_id, saved = existing
                    existing_ids.append(file_id)
                    versions = [] if saved.file is None else [saved.file]
                    shown.extend(versions)
                    submitted.extend(versions)
                    notes.extend([] if saved.note is None else [saved.note])
                    line_counts |= saved.line_counts
                    continue
                copy_state = library_coedit.copy_state_before_read(turn, requested.path)
                data = sandbox.read_file(
                    ref, requested.path, max_bytes=PUBLISH_FILES_MAX_BYTES
                )
                render = library_coedit.render_preview(
                    sandbox,
                    RenderSessionFile(ref=ref, path=path),
                    name=name,
                    size=len(data),
                    budget_seconds=render_budget.remaining(),
                )
                try:
                    new = _save_version(
                        data,
                        name=name,
                        title=title,
                        target=ArtifactAtPath(
                            chat_session_id=ref.session_id, path=path
                        ),
                        rendered=render.preview,
                        # 0: no file has a version yet.
                        expected_version=0,
                        version_reason=version_reason,
                    )
                except ArtifactVersionConflict as raced:
                    raise tool_error(_PUBLISH_RACED.format(name=name)) from raced
                published.append(new)
                shown.append(new)
                unreadable = library_coedit.unreadable_note(render, name)
                if unreadable is not None:
                    notes.append(unreadable)
                lines = text_line_count(data, new.mime_type)
                if lines is not None:
                    line_counts[new.file_id] = lines
                if copy_state is not None:
                    to_record.append((new, *copy_state, content_sha256(data)))
            cancellation.check()
    except BaseException as error:
        # A failed clean-up must not replace the call's own error or Stop.
        try:
            # An indexing beat may have indexed an artifact that the
            # clean-up deletes.
            delete_chat_artifacts_from_index(
                delete_unpublished_chat_artifacts(published)
            )
        except Exception:
            logger.warning(
                "artifact_publish_cleanup_failed files=%s",
                [file.file_id for file in published],
                exc_info=True,
            )
        if submitted:
            _raise_partial_publish(error, submitted, notes)
        raise
    for new, stored_path, read_generation, sha256 in to_record:
        if new.artifact_id is None or new.version is None:
            continue
        if not library_coedit.record_publish(
            turn,
            file_id=new.artifact_id,
            path=stored_path,
            version=new.version,
            sha256=sha256,
            read_generation=read_generation,
        ):
            notes.append(
                f"{stored_path} is not recorded as a copy of {new.name}: copy "
                "the file before you replace from it."
            )
    new_ids = [file.artifact_id for file in published if file.artifact_id is not None]
    _keep_in_library(turn.user_id, [*new_ids, *existing_ids])
    _take_current_names(shown)
    send_chat_artifact_index_tasks(new_ids)
    return Published(files=shown, notes=notes, line_counts=line_counts)


def check_same_type(artifact: ListedArtifact, file: str) -> None:
    """A tool error unless `file` has the extension of the artifact's name
    (`artifact_extension`), in any case: a new version keeps the name, and so
    the type."""
    name = posixpath.basename(posixpath.normpath(file))
    if artifact_extension(name) != artifact_extension(artifact.file_name):
        raise tool_error(
            f"{name} is not a file of the type of "
            f"{artifact.file_name}; a new version keeps the file's name and "
            "type, so publish it as a new file instead"
        )


def replace(
    turn: SandboxTurn,
    cancellation: CancellationSignal,
    arguments: LibraryReplaceLibraryFileArguments,
    call: ToolCallRef,
) -> ToolResult:
    """A new version of a file from its sandbox copy, through the submit
    function. The lookup and the type check come before the VM starts; a
    `content` is written to the copy first, and an .xlsx copy gets the values
    of its formulas (workbook_values)."""
    forced = isinstance(arguments, ForcedReplaceArguments)
    with artifact_errors("The replace"):
        with get_session_with_current_tenant() as db_session:
            file = _writable_file(
                db_session,
                turn.user_id,
                ArtifactFileReference(library_file_id=arguments.library_file_id),
                in_chat=turn.chat_session_id,
            )
            if forced:
                _require_forced_approval(db_session, call)
    check_same_type(file, arguments.file)
    path = library_coedit.copy_path_of(turn.chat_session_id, arguments.file)
    with artifact_errors("The replace"):
        ref = turn.start_call()
        if arguments.content is not None:
            turn.sandbox.write_file(ref, arguments.file, arguments.content.encode())
        fill_formula_values(turn.sandbox, ref, path)
    saved = library_coedit.submit_copy(
        turn,
        cancellation,
        ref,
        file,
        path,
        named_version=arguments.expected_current_version,
        title=_short_text(arguments.title, PUBLISH_FILES_MAX_TITLE_CHARS),
        version_reason=_short_text(arguments.version_reason, VERSION_REASON_MAX_CHARS),
        action="The replace",
        render_budget=library_coedit.RenderBudget(),
        force=forced,
    )
    return library_coedit.published_result(
        [] if saved.file is None else [saved.file], saved.note, saved.line_counts
    )


_SEARCH_CURSOR = TypeAdapter(LibrarySearchCursor)


def _encode_cursor[T](adapter: TypeAdapter[T], cursor: T) -> str:
    return base64.urlsafe_b64encode(adapter.dump_json(cursor)).decode()


def _decode_cursor[T](adapter: TypeAdapter[T], cursor: str, again: str) -> T:
    """The cursor that _encode_cursor made; a tool error that asks the model
    to `again` ("list", "search") without it for any other text."""
    try:
        return adapter.validate_json(base64.urlsafe_b64decode(cursor))
    except ValueError as error:
        raise tool_error(
            f"The cursor is not a next_cursor of this tool; {again} again without it"
        ) from error


def _fit_page[T, P: BaseModel](shown: list[T], page: Callable[[list[T]], P]) -> P:
    """The page of the most leading entries of `shown` whose JSON keeps to
    ARTIFACT_RESULT_MAX_CHARS, with at least one entry."""
    while True:
        result = page(shown)
        if (
            len(result.model_dump_json()) <= ARTIFACT_RESULT_MAX_CHARS
            or len(shown) <= 1
        ):
            return result
        shown = shown[:-1]


def list_artifacts(
    user_id: UUID, arguments: LibraryListArguments, *, in_chat: UUID
) -> ArtifactList:
    """A page of the Library files that the user owns and of the chat files
    of `in_chat`, the chat that lists; it never starts the VM. A page
    keeps to ARTIFACT_RESULT_MAX_CHARS, under the spill limit of one
    result."""
    cursor: ArtifactCursor | None = None
    if arguments.cursor is not None:
        cursor = _decode_cursor(ARTIFACT_CURSOR, arguments.cursor, "list")
        if (cursor.sort, cursor.sort_order) != (
            arguments.sort,
            arguments.sort_order,
        ):
            raise tool_error(
                f"The cursor is from a list with sort {cursor.sort} and "
                f"sort_order {cursor.sort_order}; send those, or list again "
                "without the cursor"
            )
    limit = min(max(arguments.limit, 1), ARTIFACTS_LIST_MAX_LIMIT)
    with artifact_errors("The listing"):
        with get_session_with_current_tenant() as db_session:
            user = fetch_user_by_id(db_session, user_id)
            rows = get_user_published_files(
                db_session,
                user_id,
                chat_session_id=arguments.chat_id,
                in_chat=in_chat,
                filters=arguments.filters or LibraryListFilters(),
                sort=arguments.sort,
                sort_order=arguments.sort_order,
                limit=limit,
                cursor=cursor,
                library_owner=user,
            )
    if rows is None:
        raise tool_error(f"No chat {arguments.chat_id} of yours")
    shown = rows[:limit]
    return _fit_page(
        shown,
        lambda page: ArtifactList(
            files=[artifact for artifact, _ in page],
            next_cursor=_encode_cursor(ARTIFACT_CURSOR, page[-1][1])
            if page and len(page) < len(rows)
            else None,
        ),
    )


def materialize(
    turn: SandboxTurn,
    cancellation: CancellationSignal,
    arguments: LibraryPrepareMaterializeArguments,
) -> MaterializedItems:
    """Copy published files into the chat's working directory, one item at
    a time in order, with one result for each item. Every lookup and
    destination check comes first, so a call whose items are all refused never
    starts the VM; it fails only when no item succeeds. In ARTIFACT_FILES_DIR
    without a file_name, a copy has its chat file name (`chat_file_name`) and
    writes over a file there. Any other copy has the safe form of its name,
    and the conflict policy decides when the directory's listing shows that
    name, or is cut at file_copies.MAX_LISTED entries; under `error` and
    `dedupe` the write never replaces a file, as the listing is a snapshot.
    An overwrite marks the checkout at its path pending first
    (library_coedit.mark_copy), and each written copy records its checkout
    after the write: a failed write or record, or a Stop between them, leaves
    the path with no base. A Stop ends the call: a started write lands on its
    own, and the next one does not start."""
    session_id = turn.chat_session_id
    destination = arguments.destination or MaterializeDestination()
    directory = _copy_directory(
        session_id,
        ARTIFACT_FILES_DIR if destination.directory is None else destination.directory,
    )
    results: list[MaterializedItem] = [
        MaterializedItem(
            library_file_id=item.library_file_id,
            file_id=item.file_id,
            version_number=item.version_number,
            status="error",
        )
        for item in arguments.items
    ]
    copies: list[tuple[int, ListedArtifact, str, str, bool]] = []
    with artifact_errors("The copy"):
        with get_session_with_current_tenant() as db_session:
            library_owner = fetch_user_by_id(db_session, turn.user_id)
            for index, item in enumerate(arguments.items):
                try:
                    file = _published_file(
                        db_session,
                        turn.user_id,
                        item,
                        "read",
                        library_owner,
                        in_chat=session_id,
                    )
                    item_directory = (
                        directory
                        if item.relative_directory is None
                        else _copy_directory(
                            session_id,
                            posixpath.join(directory, item.relative_directory),
                        )
                    )
                    prefixed = (
                        item_directory == ARTIFACT_FILES_DIR and not item.file_name
                    )
                    copies.append(
                        (
                            index,
                            file,
                            item_directory,
                            chat_file_name(file.file_id, file.file_name)
                            if prefixed
                            else safe_file_name(
                                (item.file_name or file.file_name, file.file_id)
                            ),
                            prefixed,
                        )
                    )
                except ToolCallException as error:
                    results[index].error = error.llm_facing_message
    if copies:
        with artifact_errors("The copy"):
            ref = turn.start_call()
            files = turn.sandbox.session_files(ref)
        pool = file_copies.file_copy_pool()
        listings: dict[str, tuple[dict[str, int | None], bool]] = {}
        # Why the sandbox stopped responding, once it did.
        stopped: str | None = None
        for index, file, item_directory, name, prefixed in copies:
            # Before each item, as a refused item writes nothing.
            cancellation.check()
            try:
                if stopped is not None:
                    raise tool_error(f"The copy failed: {stopped}; try again")
                # The listing is a snapshot, and a cut one can miss a file at
                # the name, so these writes never replace a file.
                no_replace = not prefixed and destination.conflict_policy != "overwrite"
                with artifact_errors("The copy"):
                    if no_replace and item_directory not in listings:
                        try:
                            listing = files.list_files(
                                item_directory,
                                max_entries=file_copies.MAX_LISTED,
                                include_hidden=True,
                            )
                        except Exception as error:
                            stopped = (
                                file_copies.NO_RESPONSE.reason
                                if file_copies.no_response(error)
                                else None
                            )
                            raise
                        listings[item_directory] = (
                            {
                                entry.name: entry.size
                                if entry.type is FileType.REGULAR
                                else None
                                for entry in listing.entries
                            },
                            listing.truncated,
                        )
                # An overwrite needs no listing. Each copy is written and then
                # recorded: a file in place can hold edits, so it is no base.
                names, truncated = listings.get(item_directory, ({}, False))
                # Each candidate is cut to fit the name limits; partial binds
                # the requested name, which the loop below rebinds.
                numbered = partial(safe_file_name, (name,))
                free_names = (
                    candidate
                    for number in count(1)
                    if (candidate := numbered(suffix=f" ({number})")) not in names
                )
                if no_replace and (name in names or truncated):
                    if destination.conflict_policy == "error":
                        raise tool_error(
                            f"{posixpath.join(item_directory, name)} may already exist"
                            if truncated and name not in names
                            else f"{posixpath.join(item_directory, name)} "
                            "already exists"
                        )
                    name = next(free_names)
                path = posixpath.join(item_directory, name)
                tries = 0
                mark: library_coedit.CopyMark | None = None
                while True:
                    tries += 1
                    cancellation.check()
                    # The mark comes before the write, so that a copy that
                    # stops after it leaves no base for other bytes.
                    mark = library_coedit.mark_copy(
                        turn, file, path, only_checkout=no_replace
                    )
                    written: Future[file_copies.CopyFailure | None] = Future()
                    file_copies.FileWrites(
                        ref,
                        pool,
                        files,
                        [
                            file_copies.FileWrite(
                                path,
                                file.file_id,
                                file.file_size_bytes,
                                overwrite=not no_replace,
                            )
                        ],
                        lambda: cancellation.cancelled,
                        lambda _files, failure, done=written: done.set_result(failure),
                    )
                    # The wait has no timeout: the write's tries have theirs,
                    # and pod shutdown drops a queued write.
                    while True:
                        try:
                            failure = wait_for_future(
                                written, _SLOT_CHECK_SECONDS, cancellation
                            )
                            break
                        except TimeoutError:
                            if pool.stopped.is_set():
                                stopped = "the server is shutting down"
                                raise tool_error(
                                    f"The copy stopped: {stopped}; try again"
                                ) from None
                        except BaseException:
                            # A started write still lands on its own.
                            written.add_done_callback(
                                partial(
                                    library_coedit.mark_late_write,
                                    copy_context(),
                                    turn,
                                    file,
                                    path,
                                )
                            )
                            raise
                    if failure is not None and failure != file_copies.EXISTS:
                        stopped = failure.reason if failure.ends_copy else None
                        raise tool_error(
                            f"The copy failed: {failure.reason}; try again"
                        )
                    # A written name is taken for the next item.
                    names[name] = file.file_size_bytes if failure is None else None
                    if failure is None:
                        break
                    library_coedit.unmark_copy(turn, mark)
                    if (
                        destination.conflict_policy == "error"
                        or tries == _MATERIALIZE_NAME_TRIES
                    ):
                        raise tool_error(
                            f"{path} already exists"
                            if destination.conflict_policy == "error"
                            else f"{path} and the names before it are taken; try again"
                        )
                    name = next(free_names)
                    path = posixpath.join(item_directory, name)
                library_coedit.record_copy(turn, file, path, mark=mark)
            except ToolCallException as error:
                results[index].error = error.llm_facing_message
                continue
            results[index] = MaterializedItem(
                library_file_id=file.library_file_id,
                file_id=file.file_id,
                version_number=file.version_number,
                file_name=name,
                path=path,
                file_size_bytes=file.file_size_bytes,
                mime_type=file.mime_type,
                url=artifact_url(file.library_file_id, file.version_number),
                status="written",
            )
    logger.info(
        "library_prepare_materialize statuses=%s",
        [result.status for result in results],
    )
    if all(result.status == "error" for result in results):
        raise tool_error(
            "No file was copied:\n"
            + "\n".join(f"- {result.error}" for result in results)
        )
    return MaterializedItems(items=results)


def _card_path(file: ListedArtifact) -> str:
    """How an approval card names `file`, as shown_artifact cut it: its
    display path's folder, which tells apart files of one name, with the
    name that the artifact has now."""
    return posixpath.join(posixpath.dirname(file.path), file.file_name)


_OtherOperation = (
    RenameOperation | RestoreVersionOperation | SaveToLibraryOperation | UpdateOperation
)


def _changed_file(operation: _OtherOperation) -> ArtifactFileReference:
    """The file that an operation other than a delete changes."""
    return (
        operation.target
        if isinstance(operation, RenameOperation | SaveToLibraryOperation)
        else ArtifactFileReference(library_file_id=operation.library_file_id)
    )


def _other_operation_line(operation: _OtherOperation, name: str) -> str:
    """The card line of an operation that a delete's approval covers too,
    for the file named `name`."""
    if isinstance(operation, RenameOperation):
        return f"rename {name} to {operation.new_name}"
    if isinstance(operation, SaveToLibraryOperation):
        return f"save {name} to the Library"
    return (
        f"restore version {operation.version_number} of {name}"
        if isinstance(operation, RestoreVersionOperation)
        else f"add {operation.file_uri.file_id} as a new version of {name}"
    )


def _reference_text(reference: ArtifactFileReference) -> str:
    """A file reference as the call gives it, for a card line."""
    if reference.file_id is not None:
        return reference.file_id
    return f"{reference.library_file_id}" + (
        ""
        if reference.version_number is None
        else f" version {reference.version_number}"
    )


def _card_place(db_session: Session, owner: User | None, file: ListedArtifact) -> str:
    """Where an approval card says that `file` is: its chat, and its Library
    folder when that is not the top of My files or the file has no chat (an
    upload)."""
    view = (
        owned_file_view(db_session, owner, file.library_file_id)
        if file.in_library and owner is not None
        else None
    )
    folders = [] if view is None else [crumb.name for crumb in view.breadcrumb]
    place = " / ".join(folders) or "My files"
    if file.chat_id is None:
        return place
    chat = (
        f"chat \u201c{file.chat_title}\u201d" if file.chat_title else "an untitled chat"
    )
    return f"{chat}, in {place}" if len(folders) > 1 else chat


def delete_approval_details(
    user_id: UUID, request: LibraryRequest, *, in_chat: UUID
) -> ToolApprovalDetails | None:
    """The approval card of a call that runs `request` with a delete, which
    both tool families show; None for a call without a delete. A delete
    target that finds nothing yet still gets a line, as another chat can
    still publish it. The call's other operations, which the approval covers
    too, get a line each. It never raises: a failed lookup asks with the
    targets as given."""
    if not isinstance(request, ManageLibraryArguments):
        return None
    deletes = [
        operation.target
        for operation in request.operations
        if isinstance(operation, DeleteOperation)
    ]
    others = [
        operation
        for operation in request.operations
        if not isinstance(operation, DeleteOperation)
    ]
    if not deletes:
        return None
    entries: dict[UUID | str, tuple[str, str]] = {}
    also: list[JsonValue] = []
    try:
        with get_session_with_current_tenant() as db_session:
            owner = fetch_user_by_id(db_session, user_id)
            for target in deletes:
                try:
                    file = shown_artifact(
                        _published_file(
                            db_session,
                            user_id,
                            target,
                            "change",
                            owner,
                            in_chat=in_chat,
                        )
                    )
                except ToolCallException:
                    given = _reference_text(target)
                    newest = (
                        None
                        if target.library_file_id is None or owner is None
                        else get_user_published_file(
                            db_session,
                            user_id,
                            artifact_id=target.library_file_id,
                            in_chat=in_chat,
                            library_owner=owner,
                        )
                    )
                    if newest is None or target.version_number is None:
                        entries[given] = (given, f"{given} (not found yet)")
                        continue
                    name = _card_path(shown_artifact(newest))
                    # The delete of any version deletes the whole file.
                    entries[given] = (
                        name,
                        f"{name} (version {target.version_number} not published "
                        "yet; the delete deletes the file and every version)",
                    )
                    continue
                name = _card_path(file)
                versions = file.latest_version_number
                entries[file.library_file_id] = (
                    name,
                    f"{name} ({versions} version{'' if versions == 1 else 's'}) "
                    f"from {_card_place(db_session, owner, file)}",
                )
            for operation in others:
                changed = _changed_file(operation)
                try:
                    shown = shown_artifact(
                        _published_file(
                            db_session,
                            user_id,
                            changed,
                            "change",
                            owner,
                            in_chat=in_chat,
                        )
                    )
                    name = (
                        f"{_card_path(shown)} from "
                        f"{_card_place(db_session, owner, shown)}"
                    )
                except ToolCallException:
                    name = _reference_text(changed)
                also.append(_other_operation_line(operation, name))
    except Exception:
        logger.exception("artifacts_delete_approval_lookup_failed")
        also = [
            _other_operation_line(operation, _reference_text(_changed_file(operation)))
            for operation in others
        ]
        return ToolApprovalDetails(
            display_name="Delete published files",
            payload={
                "Delete": [_reference_text(target) for target in deletes],
                **({"Also in this call": also} if also else {}),
            },
        )
    names = [name for name, _line in entries.values()]
    lines: list[JsonValue] = [line for _name, line in entries.values()]
    return ToolApprovalDetails(
        display_name=f"Delete {names[0]}"
        if len(names) == 1
        else f"Delete {len(names)} published files",
        payload={
            "Delete": lines,
            **({"Also in this call": also} if also else {}),
        },
    )


class WriteApproval(str, Enum):
    """The approval that a Library tool operation needs before it runs."""

    # The operation needs no approval: it reads, or it changes only the
    # user's own files.
    NONE = "none"
    # Each call asks: a delete, and an operation with no rule here.
    ALWAYS = "always"
    # A save with no merge: each call asks, with the forced line.
    FORCED = "forced"


# A new argument model or manage operation needs a rule here. One without a
# rule asks on each call.
OPERATION_APPROVAL: dict[type[BaseModel], WriteApproval] = {
    LibraryCreateLibraryFileArguments: WriteApproval.NONE,
    LibraryReplaceLibraryFileArguments: WriteApproval.NONE,
    ForcedReplaceArguments: WriteApproval.FORCED,
    LibraryEditArguments: WriteApproval.NONE,
    LibraryWriteArguments: WriteApproval.NONE,
    DeleteOperation: WriteApproval.ALWAYS,
    RenameOperation: WriteApproval.NONE,
    RestoreVersionOperation: WriteApproval.NONE,
    SaveToLibraryOperation: WriteApproval.NONE,
    UpdateOperation: WriteApproval.NONE,
    LibraryListArguments: WriteApproval.NONE,
    LibrarySearchArguments: WriteApproval.NONE,
    LibraryReadArguments: WriteApproval.NONE,
    LibraryFindArguments: WriteApproval.NONE,
    LibraryPrepareMaterializeArguments: WriteApproval.NONE,
}


def operation_approval(operation: BaseModel) -> WriteApproval:
    """Which approval `operation` needs: the arguments of a Library tool, or
    one operation of library_manage_library. Every write path asks this."""
    return OPERATION_APPROVAL.get(type(operation), WriteApproval.ALWAYS)


def _operations(request: LibraryRequest) -> Sequence[BaseModel]:
    return (
        request.operations if isinstance(request, ManageLibraryArguments) else [request]
    )


_FORCED_KEY = "Forced save"
_FORCED_LINE = (
    "Replaces the newest version with no merge: changes saved after the "
    "agent's copy are not in the new version."
)
# The card of an operation with no rule. No chat grant approves it.
_ASK = ToolApprovalDetails(
    display_name="Change Library files", builtin_action=LIBRARY_UNRULED_WRITE_ACTION
)


def approval_cards(
    user_id: UUID, request: LibraryRequest, *, in_chat: UUID
) -> tuple[ToolApprovalDetails | None, ToolApprovalDetails | None]:
    """The delete card and the write card of a call that runs `request`;
    each None when the call does not need it. A user who is not active gets
    no card: the call refuses. It never raises. An operation with no rule
    asks with `_ASK`."""
    rules = [
        (operation, operation_approval(operation)) for operation in _operations(request)
    ]
    if all(rule is WriteApproval.NONE for _operation, rule in rules):
        return None, None
    no_rule = any(
        rule is WriteApproval.ALWAYS and not isinstance(operation, DeleteOperation)
        for operation, rule in rules
    )
    try:
        _require_active_user(user_id)
    except ToolCallException as error:
        if error.llm_facing_message == NO_REACH:
            return None, None
    deleted = delete_approval_details(user_id, request, in_chat=in_chat)
    if no_rule:
        return deleted, _ASK
    return deleted, forced_write_approval_details(user_id, request, in_chat=in_chat)


def forced_write_approval_details(
    user_id: UUID, request: LibraryRequest, *, in_chat: UUID
) -> ToolApprovalDetails | None:
    """The approval card of a forced replace, under
    LIBRARY_FORCED_WRITE_ACTION, with the forced line; None for any other
    call, and for a file that the write refuses. It never raises: a failed
    lookup names the file as given."""
    if not isinstance(request, ForcedReplaceArguments):
        return None
    target = ArtifactFileReference(library_file_id=request.library_file_id)
    try:
        with get_session_with_current_tenant() as db_session:
            name = _card_path(
                shown_artifact(
                    _writable_file(db_session, user_id, target, in_chat=in_chat)
                )
            )
    except ToolCallException:
        return None
    except Exception:
        logger.exception("artifacts_forced_write_approval_lookup_failed")
        name = _reference_text(target)
    return ToolApprovalDetails(
        display_name=f"Replace {name} with no merge",
        payload={"Replace": [name], _FORCED_KEY: _FORCED_LINE},
        builtin_action=LIBRARY_FORCED_WRITE_ACTION,
    )


def _copy_version_for_user(
    user_id: UUID,
    chat_session_id: UUID,
    operation: RestoreVersionOperation | UpdateOperation,
    artifact: ListedArtifact,
    source: ListedArtifact,
    *,
    version_reason: str | None,
    conflict_message: Callable[[ArtifactVersionConflict], str],
) -> ManageResult:
    """A restore or an update through the submit function, based on the
    newest version that the lookup saw, which `expected_current_version` must
    be. It renames nothing: a rename is its own operation."""
    newest = artifact.latest_version_number or artifact.version_number
    if operation.expected_current_version not in (None, newest):
        raise tool_error(conflict_message(ArtifactVersionConflict(newest)))
    try:
        return library_coedit.copy_version_through_submit(
            user_id,
            chat_session_id,
            artifact,
            source,
            operation=operation.operation,
            version_reason=version_reason,
            restored_from_version=operation.version_number
            if isinstance(operation, RestoreVersionOperation)
            else None,
            expected_current_version=operation.expected_current_version,
        )
    except ArtifactVersionConflict as conflict:
        raise tool_error(conflict_message(conflict)) from conflict


def manage(
    user_id: UUID,
    cancellation: CancellationSignal,
    arguments: ManageLibraryArguments,
    *,
    conflict_message: Callable[[ArtifactVersionConflict], str],
    chat_session_id: UUID,
) -> ManageResults:
    """Run the operations in order, each in its own transaction, with one
    result for each; it never starts the VM and fails only when no operation
    succeeds. A Stop ends the call before the next operation. A delete deletes
    the file with every version for good, also the versions published since
    the user approved it. A restore or an update copies a version of the
    file's type as its next version; `conflict_message` words the
    expected_current_version error for the calling tool. A save to the
    Library moves a chat file into the user's My files; for a file that is
    in the Library already it changes nothing and says so. After its commit,
    each operation sends the file's indexing task, or deletes the removed file
    from the search index."""
    results: list[ManageResult] = []
    for operation in arguments.operations:
        cancellation.check()
        try:
            with artifact_errors(f"The {operation.operation}"):
                if isinstance(operation, RestoreVersionOperation | UpdateOperation):
                    with get_session_with_current_tenant() as db_session:
                        artifact = _writable_file(
                            db_session,
                            user_id,
                            ArtifactFileReference(
                                library_file_id=operation.library_file_id
                            ),
                            in_chat=chat_session_id,
                        )
                        # The source of a restore is a version of the file
                        # that the write reaches; the source of an update is
                        # a file of the user's chats.
                        source = (
                            _published_file(
                                db_session,
                                user_id,
                                ArtifactFileReference(
                                    library_file_id=operation.library_file_id,
                                    version_number=operation.version_number,
                                ),
                                "read",
                                in_chat=chat_session_id,
                            )
                            if isinstance(operation, RestoreVersionOperation)
                            else _published_file(
                                db_session,
                                user_id,
                                ArtifactFileReference(
                                    file_id=operation.file_uri.file_id
                                ),
                                in_chat=chat_session_id,
                            )
                        )
                    check_same_type(artifact, source.file_name)
                    result = _copy_version_for_user(
                        user_id,
                        chat_session_id,
                        operation,
                        artifact,
                        source,
                        version_reason=_short_text(
                            operation.version_reason, VERSION_REASON_MAX_CHARS
                        ),
                        conflict_message=conflict_message,
                    )
                elif isinstance(operation, RenameOperation):
                    with get_session_with_current_tenant() as db_session:
                        file = _writable_file(
                            db_session,
                            user_id,
                            operation.target,
                            in_chat=chat_session_id,
                        )
                        name = _checked_name(operation.new_name, file.file_name)
                        _rename_file(db_session, user_id, file, name, chat_session_id)
                        db_session.commit()
                        newest = _published_file(
                            db_session,
                            user_id,
                            ArtifactFileReference(library_file_id=file.library_file_id),
                            "read",
                            in_chat=chat_session_id,
                        )
                    apply_searchable_change(renamed_file_id=file.library_file_id)
                    result = _manage_result(operation, newest)
                elif isinstance(operation, SaveToLibraryOperation):
                    with get_session_with_current_tenant() as db_session:
                        file = _writable_file(
                            db_session,
                            user_id,
                            operation.target,
                            in_chat=chat_session_id,
                        )
                        saved = save_chat_file_to_library(
                            db_session,
                            _account(db_session, user_id),
                            file.library_file_id,
                            operation.folder_id,
                        )
                        newest = _published_file(
                            db_session,
                            user_id,
                            ArtifactFileReference(library_file_id=file.library_file_id),
                            "read",
                            in_chat=chat_session_id,
                        )
                    result = _manage_result(operation, newest)
                    if not saved:
                        result.note = (
                            "The file was in the user's Library already; nothing "
                            "changed."
                        )
                else:
                    with get_session_with_current_tenant() as db_session:
                        file = _writable_file(
                            db_session,
                            user_id,
                            operation.target,
                            in_chat=chat_session_id,
                        )
                        item = _library_item_for_change(
                            db_session, user_id, file, chat_session_id
                        )
                        db_session.commit()
                    if item is None:
                        delete_chat_artifact(file.library_file_id)
                        delete_chat_artifacts_from_index([file.library_file_id])
                    else:
                        purge_items([item])
                    result = ManageResult(
                        operation=operation.operation,
                        ok=True,
                        library_file_id=file.library_file_id,
                        file_name=file.file_name,
                    )
        except ToolCallException as error:
            result = ManageResult(
                operation=operation.operation,
                ok=False,
                error=error.llm_facing_message,
            )
        results.append(result)
    logger.info(
        "library_manage_library operations=%s ok=%s",
        [result.operation for result in results],
        [result.ok for result in results],
    )
    if not any(result.ok for result in results):
        raise tool_error(
            "No operation succeeded:\n"
            + "\n".join(f"- {result.error}" for result in results)
        )
    return ManageResults(results=results)


# Room in a read or find item's JSON for the numbers that its lines,
# text or matches set (total_lines, total_pages, start_line, end_line,
# next_start_line, total_matches_seen, next_match_offset, reached_line); the
# empty item shows them as 0, null or not at all.
_ITEM_NUMBERS_CHARS = 64


def _published_texts(
    user_id: UUID,
    references: Sequence[ArtifactFileReference],
    action: str,
    verb: Literal["read", "change"] | None = None,
    *,
    in_chat: UUID,
) -> list[tuple[ListedArtifact, ArtifactText]]:
    """Each reference's published file and its text, from the database and
    the file store only. A call reads all of its files or none: a refused
    reference, a file larger than ARTIFACT_TEXT_MAX_FILE_BYTES or a file
    without text fails the call with every such error. Every lookup comes
    before any text, so no database session waits on an extraction."""
    errors: list[str] = []
    files: list[ListedArtifact] = []
    with artifact_errors(action):
        with get_session_with_current_tenant() as db_session:
            library_owner = (
                None if verb is None else fetch_user_by_id(db_session, user_id)
            )
            for reference in references:
                try:
                    files.append(
                        _published_file(
                            db_session,
                            user_id,
                            reference,
                            verb,
                            library_owner,
                            in_chat=in_chat,
                        )
                    )
                except ToolCallException as error:
                    errors.append(error.llm_facing_message)
    texts: list[tuple[ListedArtifact, ArtifactText]] = []
    for file in files:
        with artifact_errors(action):
            text = get_or_extract_artifact_text(
                file.file_id, file.file_name, file.file_size_bytes
            )
        if text is None:
            errors.append(
                f"{file.file_name} is larger than "
                f"{ARTIFACT_TEXT_MAX_FILE_BYTES >> 20} MiB; copy it into the "
                "sandbox to work with it"
            )
        elif not any(page.strip() for page in text.pages):
            errors.append(
                f"{file.file_name} has no text; copy it into the sandbox to "
                "work with it"
            )
        else:
            texts.append((file, text))
    if errors:
        raise tool_error("\n".join(errors))
    return texts


def _page_lines(
    file: ListedArtifact,
    page_starts: Sequence[int],
    total_lines: int,
    start_page: int,
    end_page: int,
) -> tuple[int, int]:
    """The first and last line of pages `start_page` to `end_page` of
    `file`; the last page stops at the file's last."""
    if not page_starts:
        raise tool_error(
            f"{file.file_name} has no pages; read or search it by line instead"
        )
    if start_page > len(page_starts):
        raise tool_error(f"{file.file_name} has {len(page_starts)} pages")
    end_page = min(end_page, len(page_starts))
    return page_starts[start_page - 1], (
        page_starts[end_page] - 1 if end_page < len(page_starts) else total_lines
    )


class _ReadRange(NamedTuple):
    first: int
    last_requested: int
    last_readable: int


def _resolve_read_range(
    item: ReadItem, file: ListedArtifact, page_starts: Sequence[int], total_lines: int
) -> _ReadRange:
    if item.mode == "lines":
        return _ReadRange(
            item.start_line, item.start_line + item.max_lines - 1, total_lines
        )

    end_page = item.end_page or item.start_page
    first, last = _page_lines(file, page_starts, total_lines, item.start_page, end_page)
    if "start_line" in item.model_fields_set:
        if not first <= item.start_line <= last:
            raise tool_error(
                f"start_line {item.start_line} is outside pages "
                f"{item.start_page} to {end_page} of {file.file_name}, "
                f"lines {first} to {last}"
            )
        first = item.start_line
    return _ReadRange(first, last, last)


def read(
    user_id: UUID, arguments: LibraryReadArguments, *, in_chat: UUID
) -> ArtifactsRead:
    """The numbered lines of published files at any version; it never starts
    the VM. Their text shares ARTIFACT_RESULT_MAX_CHARS in order: an item that
    the limit cuts gives the line where its text continues."""
    texts = _published_texts(
        user_id, arguments.read, "The read", "read", in_chat=in_chat
    )
    result = ArtifactsRead(
        items=[
            ReadText(
                file=shown_artifact(file),
                total_lines=0,
                total_pages=None,
                start_line=0,
                end_line=0,
                text="",
                next_start_line=None,
                truncated=text.truncated,
            )
            for file, text in texts
        ]
    )
    for index, (item, (file, text), shown) in enumerate(
        zip(arguments.read, texts, result.items, strict=True)
    ):
        lines, page_starts = artifact_lines(text)
        bounds = _resolve_read_range(item, file, page_starts, len(lines))
        shown.total_lines = len(lines)
        shown.total_pages = len(page_starts) or None
        shown.start_line = bounds.first
        shown.text, shown.end_line = read_lines(
            lines,
            page_starts,
            bounds.first,
            bounds.last_requested,
            ARTIFACT_RESULT_MAX_CHARS
            - len(result.model_dump_json())
            - (len(texts) - index) * _ITEM_NUMBERS_CHARS,
        )
        shown.next_start_line = (
            shown.end_line + 1 if shown.end_line < bounds.last_readable else None
        )
    return result


def find(
    user_id: UUID, arguments: LibraryFindArguments, *, in_chat: UUID
) -> ArtifactsFound:
    """The lines of published files at any version in which a pattern
    matches, as grep finds them; it never starts the VM. A regular expression
    runs in `regex` under the item's time limit. Their matches share
    ARTIFACT_RESULT_MAX_CHARS in order."""
    patterns: list[regex.Pattern[str]] = []
    for item in arguments.find:
        try:
            patterns.append(
                regex.compile(
                    item.pattern if item.regex else regex.escape(item.pattern),
                    0 if item.case_sensitive else regex.IGNORECASE,
                )
            )
        except regex.error as error:
            raise tool_error(
                f"The pattern {item.pattern!r} is not a regular expression: {error}"
            ) from error
    texts = _published_texts(
        user_id, arguments.find, "The find", "read", in_chat=in_chat
    )
    result = ArtifactsFound(
        items=[
            FoundText(
                file=shown_artifact(file),
                total_matches_seen=0,
                matches=[],
                next_match_offset=None,
                timed_out=False,
                truncated=text.truncated,
            )
            for file, text in texts
        ]
    )
    for index, (item, pattern, (file, text), found) in enumerate(
        zip(arguments.find, patterns, texts, result.items, strict=True)
    ):
        lines, page_starts = artifact_lines(text)
        first, last = (
            _page_lines(
                file,
                page_starts,
                len(lines),
                item.start_page or 1,
                item.end_page or len(page_starts),
            )
            if item.start_page is not None or item.end_page is not None
            else (1, len(lines))
        )
        found.matches, found.total_matches_seen, found.reached_line = find_lines(
            lines,
            page_starts,
            pattern,
            max(first, item.start_line or 1),
            min(last, item.end_line or last),
            before=item.context_before_lines,
            after=item.context_after_lines,
            max_matches=item.max_matches,
            offset=item.match_offset,
            max_chars=ARTIFACT_RESULT_MAX_CHARS
            - len(result.model_dump_json())
            - (len(texts) - index) * _ITEM_NUMBERS_CHARS,
            timeout=FIND_TIMEOUT_SECONDS,
        )
        shown = item.match_offset + len(found.matches)
        found.next_match_offset = shown if found.total_matches_seen > shown else None
        found.timed_out = found.reached_line is not None
    return result


# How much text a snippet keeps before the first query word that it shows.
_SNIPPET_LEAD_CHARS = 60


def search_snippet(
    match_highlights: Sequence[str], content: str, words: Sequence[str]
) -> str:
    """The snippet of a matching chunk: its first match highlight without
    the <hi> tags, or else its content from _SNIPPET_LEAD_CHARS before the
    first of `words` that it contains (any case), or from its start. The
    lead starts at a word when one starts early enough to keep the match in
    the snippet. Runs of white space become one space, and a cut shows as
    "…"; at most LIBRARY_SEARCH_SNIPPET_MAX_CHARS."""
    highlight = next((text for text in match_highlights if text.strip()), None)
    text = " ".join(
        (
            content
            if highlight is None
            else highlight.replace("<hi>", "").replace("</hi>", "")
        ).split()
    )
    if highlight is None:
        found = [
            match.span()
            for word in words
            if word
            and (match := regex.search(regex.escape(word), text, regex.IGNORECASE))
        ]
        if found and min(found)[0] > _SNIPPET_LEAD_CHARS:
            match_start, match_end = min(found)
            start = match_start - _SNIPPET_LEAD_CHARS
            word_start = text.rfind(" ", 0, start) + 1
            # "…" and the text up to the match's end fit before the cut.
            if word_start and 1 + match_end - word_start < (
                LIBRARY_SEARCH_SNIPPET_MAX_CHARS
            ):
                start = word_start
            text = "…" + text[start:]
    if len(text) > LIBRARY_SEARCH_SNIPPET_MAX_CHARS:
        text = text[: LIBRARY_SEARCH_SNIPPET_MAX_CHARS - 1] + "…"
    return text


def _search_file_chunks(
    user_id: UUID,
    cancellation: CancellationSignal,
    document_index: DocumentIndex,
    embedding_model: EmbeddingModel | None,
    query: str,
    document_ids: list[str],
    access_control_list: list[str],
) -> list[InferenceChunk]:
    """The chunks of the documents that match the query, at most
    LIBRARY_SEARCH_MAX_SNIPPETS of each. A full retrieval can hold the chunks
    of a few long documents only: when the per-document cap dropped chunks of
    a full retrieval, the next one searches the documents that no retrieval
    found, up to LIBRARY_SEARCH_RETRIEVALS_PER_QUERY."""
    kept: dict[str, list[InferenceChunk]] = {}
    for _ in range(LIBRARY_SEARCH_RETRIEVALS_PER_QUERY):
        unfound = [
            document_id for document_id in document_ids if document_id not in kept
        ]
        if not unfound:
            break
        cancellation.check()
        chunks = search_chunks(
            ChunkIndexRequest(
                query=query,
                query_keywords=strip_stopwords(query),
                filters=IndexFilters(
                    source_type=[DocumentSource.CHAT_ARTIFACT],
                    attached_document_ids=unfound,
                    access_control_list=access_control_list,
                ),
                limit=LIBRARY_SEARCH_CHUNKS_PER_QUERY,
                hybrid_alpha=None if embedding_model is not None else 0.0,
            ),
            user_id,
            document_index,
            None,
            embedding_model,
            [],
        )
        dropped = False
        for chunk in chunks:
            document_chunks = kept.setdefault(chunk.document_id, [])
            if len(document_chunks) < LIBRARY_SEARCH_MAX_SNIPPETS:
                document_chunks.append(chunk)
            else:
                dropped = True
        if (
            not dropped
            or len(chunks) < LIBRARY_SEARCH_CHUNKS_PER_QUERY
            or len(kept) >= LIBRARY_SEARCH_WINDOW
        ):
            break
    return [chunk for document_chunks in kept.values() for chunk in document_chunks]


def search_artifacts(
    user_id: UUID,
    cancellation: CancellationSignal,
    arguments: LibrarySearchArguments,
) -> LibrarySearchResult:
    """The Library files of the user that match the queries, from the
    database and the search index only; it never starts the VM. Chat files
    are out of its scope: search covers the Library only.

    The database gives the newest LIBRARY_SEARCH_MAX_CANDIDATES files in scope,
    and which of them have each query's words in their name, title or chat
    title. Each content query searches the chunks of exactly those files, with
    the user's ACL too. For relevance the search is hybrid; for the other sorts
    it is keyword only, because vector search always returns the nearest
    chunks, which would list unrelated files. Each query gives a content
    ranking and a name ranking by latest change, which covers files not
    indexed yet; a title-only query, and every query without a search index
    (DISABLE_VECTOR_DB), gives the name ranking only. The rankings fuse by
    reciprocal rank into a window of LIBRARY_SEARCH_WINDOW files, and the other
    sorts reorder only the window. A cursor is an offset into the window."""
    offset = (
        0
        if arguments.cursor is None
        else _decode_cursor(_SEARCH_CURSOR, arguments.cursor, "search").offset
    )
    top_k = min(max(arguments.top_k, 1), LIBRARY_SEARCH_MAX_TOP_K)
    filters = arguments.filters or LibraryListFilters()
    queries = arguments.search_query
    content_query_indices = [
        index
        for index, query in enumerate(queries)
        if not DISABLE_VECTOR_DB and not query.search_title_only
    ]
    # The terms of each query that a name, a title and a snippet match: the
    # terms of the Library's name search.
    term_sets = [search_terms(query.q) for query in queries]
    with artifact_errors("The search"):
        with get_session_with_current_tenant() as db_session:
            library_owner = fetch_user_by_id(db_session, user_id)
            artifact_ids: list[UUID] | None = None
            if arguments.scope is not None:
                artifact_ids = []
                for reference in arguments.scope.file_refs:
                    file = _published_file(
                        db_session,
                        user_id,
                        reference,
                        "read",
                        library_owner,
                        in_chat=None,
                    )
                    if file.version_number != file.latest_version_number:
                        raise tool_error(
                            f"{reference.file_id or reference.library_file_id} is "
                            f"version {file.version_number} of "
                            f"{file.library_file_id}; only the newest version is "
                            "searchable: find text in that version instead"
                        )
                    artifact_ids.append(file.library_file_id)
            candidates = get_user_artifact_search_candidates(
                db_session,
                user_id,
                chat_session_id=arguments.chat_id,
                in_chat=None,
                filters=filters,
                artifact_ids=artifact_ids,
                term_sets=term_sets,
                limit=LIBRARY_SEARCH_MAX_CANDIDATES + 1,
                library_owner=library_owner,
            )
            if candidates is None:
                raise tool_error(f"No chat {arguments.chat_id} of yours")
            document_index: DocumentIndex | None = None
            embedding_model: EmbeddingModel | None = None
            access_control_list: list[str] = []
            if content_query_indices and candidates:
                if library_owner is None:
                    raise tool_error("Your account was not found")
                access_control_list = sorted(
                    get_acl_for_user(library_owner, db_session)
                )
                search_settings = get_current_search_settings(db_session)
                document_index = get_default_document_index(search_settings, None)
                # The other sorts search by keyword only and embed no query.
                if arguments.sort == "relevance":
                    embedding_model = EmbeddingModel.from_db_model(
                        search_settings=search_settings,
                        server_host=MODEL_SERVER_HOST,
                        server_port=MODEL_SERVER_PORT,
                    )
        complete = len(candidates) <= LIBRARY_SEARCH_MAX_CANDIDATES
        candidates = candidates[:LIBRARY_SEARCH_MAX_CANDIDATES]
        by_document_id = {
            str(artifact_id): artifact_id for artifact_id, _ in candidates
        }

        chunks_by_query: dict[int, list[InferenceChunk]] = {}
        if document_index is not None:
            chunk_sets: list[list[InferenceChunk]] = run_functions_tuples_in_parallel(
                [
                    (
                        _search_file_chunks,
                        (
                            user_id,
                            cancellation,
                            document_index,
                            embedding_model,
                            queries[index].q,
                            list(by_document_id),
                            access_control_list,
                        ),
                    )
                    for index in content_query_indices
                ]
            )
            chunks_by_query = dict(zip(content_query_indices, chunk_sets, strict=True))
    # Each file's chunks by the index of the query that found them, best
    # first, with that query's words.
    chunks_of: dict[UUID, dict[int, list[tuple[InferenceChunk, list[str]]]]] = (
        defaultdict(dict)
    )
    rankings: list[list[UUID]] = []
    for index, terms in enumerate(term_sets):
        if index in chunks_by_query:
            found: dict[UUID, None] = {}
            for chunk in chunks_by_query[index]:
                artifact_id = by_document_id.get(chunk.document_id)
                if artifact_id is not None:
                    found[artifact_id] = None
                    chunks_of[artifact_id].setdefault(index, []).append((chunk, terms))
            rankings.append(list(found))
        rankings.append(
            [artifact_id for artifact_id, matched in candidates if matched[index]]
        )
    window = weighted_reciprocal_rank_fusion_with_scores(
        rankings, [1.0] * len(rankings), str
    )[:LIBRARY_SEARCH_WINDOW]
    files: dict[UUID, tuple[ListedArtifact, bool]] = {}
    if window:
        with artifact_errors("The search"):
            with get_session_with_current_tenant() as db_session:
                library_owner = fetch_user_by_id(db_session, user_id)
                files = get_user_published_files_by_id(
                    db_session,
                    user_id,
                    [artifact_id for artifact_id, _ in window],
                    chat_session_id=arguments.chat_id,
                    in_chat=None,
                    filters=filters,
                    library_owner=library_owner,
                )
    hits = [
        LibrarySearchHit(
            file=files[artifact_id][0],
            score=score,
            content_indexed=files[artifact_id][1],
        )
        for artifact_id, score in window
        if artifact_id in files
    ]
    if arguments.sort != "relevance":
        sort_key: Callable[[LibrarySearchHit], datetime | str | int] = {
            "created_at": lambda hit: hit.file.created_at,
            "modified_at": lambda hit: hit.file.modified_at,
            "name": lambda hit: hit.file.file_name.casefold(),
            "size": lambda hit: hit.file.file_size_bytes,
        }[arguments.sort]
        # Stable: equal keys keep their relevance order.
        hits.sort(key=sort_key, reverse=arguments.sort_order == "desc")
    shown = hits[offset : offset + top_k]
    if arguments.result_format == "snippets":
        for hit in shown:
            # A snippet from each query in turn, so that one query cannot
            # take every slot.
            in_turn = chain.from_iterable(
                zip_longest(
                    *(
                        (
                            search_snippet(chunk.match_highlights, chunk.content, words)
                            for chunk, words in query_chunks
                        )
                        for query_chunks in chunks_of.get(
                            hit.file.library_file_id, {}
                        ).values()
                    )
                )
            )
            hit.snippets = [
                snippet for snippet in dict.fromkeys(in_turn) if snippet is not None
            ][:LIBRARY_SEARCH_MAX_SNIPPETS]
    logger.info(
        "library_search queries=%d candidates=%d window=%d",
        len(queries),
        len(candidates),
        len(hits),
    )
    return _fit_page(
        shown,
        lambda page: LibrarySearchResult(
            results=page,
            next_cursor=_encode_cursor(
                _SEARCH_CURSOR, LibrarySearchCursor(offset=offset + len(page))
            )
            if page and offset + len(page) < len(hits)
            else None,
            complete=complete,
            content_search="unavailable" if DISABLE_VECTOR_DB else None,
        ),
    )


def _named_version(
    turn: SandboxTurn,
    arguments: LibraryEditArguments | LibraryWriteArguments,
    action: str,
) -> ListedArtifact:
    """The writable file version that a document tool call names. With no
    version named, the base is the newest version that this chat read or
    wrote. An edit, which quotes the text it changes, can start from the
    newest version; a whole new text cannot, as it would drop the changes
    that the model did not see."""
    file_id, version = arguments.target()
    with artifact_errors(action):
        with get_session_with_current_tenant() as db_session:
            if version is None:
                version = seen_version(db_session, turn.chat_session_id, file_id)
            if version is None and isinstance(arguments, LibraryWriteArguments):
                raise tool_error(
                    "Nothing changed: read the file first, then write its new text."
                )
            return _writable_file(
                db_session,
                turn.user_id,
                ArtifactFileReference(library_file_id=file_id, version_number=version),
                in_chat=turn.chat_session_id,
            )


def edit_file(turn: SandboxTurn, arguments: LibraryEditArguments) -> ToolResult:
    """`library_edit`: the edits of the version that the call names, through
    the submit function, with no VM."""
    file = _named_version(turn, arguments, "The edit")
    return library_coedit.edit_through_submit(
        turn.user_id,
        turn.chat_session_id,
        file,
        arguments.edits,
        purpose=_short_text(arguments.purpose, VERSION_REASON_MAX_CHARS),
    )


def write_file(turn: SandboxTurn, arguments: LibraryWriteArguments) -> ToolResult:
    """`library_write`: a text document that the model wrote, saved with no
    VM. A new file is the chat's file at `<workspace>/<name>`, as a publish
    of that path makes, so a later publish of the path adds a version to
    it; it records no copy, as the VM has none. A new version of a file goes
    through the submit function with the version that the model read as the
    base."""
    data = arguments.content.encode()
    if arguments.file is not None:
        file = _named_version(turn, arguments, "The write")
        if not is_text_type(file.mime_type):
            raise tool_error(
                f"Nothing changed: {file.file_name} is not a text file. Copy it "
                "into the sandbox, change the copy, then save it as a new version."
            )
        return library_coedit.save_text_through_submit(
            turn.user_id,
            turn.chat_session_id,
            file,
            data,
            purpose=_short_text(arguments.purpose, VERSION_REASON_MAX_CHARS),
            action="The write",
        )
    name = arguments.file_name()
    path = _workspace_path(turn.chat_session_id, name)
    with artifact_errors("The write"):
        try:
            new = _save_version(
                data,
                name=name,
                title=_short_text(arguments.title, PUBLISH_FILES_MAX_TITLE_CHARS),
                target=ArtifactAtPath(chat_session_id=turn.chat_session_id, path=path),
                expected_version=0,
            )
        except ArtifactVersionConflict:
            with get_session_with_current_tenant() as db_session:
                taken = chat_file_at_path(
                    db_session, chat_session_id=turn.chat_session_id, path=path
                )
            raise tool_error(
                f"Nothing changed: this chat has a file named {name}"
                + ("" if taken is None else f" (library_file_id {taken})")
                + ". To change it, give it as file; for a separate file, use "
                "another title."
            ) from None
    if new.artifact_id is not None:
        _keep_in_library(turn.user_id, [new.artifact_id])
        _take_current_names([new])
        library_coedit.note_chat_files(
            turn.chat_session_id, [(new.artifact_id, new.version)]
        )
    lines = text_line_count(data, new.mime_type)
    return library_coedit.published_result(
        [new], line_counts={} if lines is None else {new.file_id: lines}
    )


def _refuse_library_only(request: LibraryRequest) -> None:
    """Refuse an operation that needs the Library when it is off, before any
    operation of the call runs."""
    if isinstance(request, LibrarySearchArguments):
        raise tool_error(
            "Search of files is not available. List the files of this chat instead."
        )
    if isinstance(request, LibraryEditArguments | LibraryWriteArguments) or (
        isinstance(request, ManageLibraryArguments)
        and any(
            isinstance(operation, SaveToLibraryOperation)
            for operation in request.operations
        )
    ):
        raise tool_error("This operation is not available. Nothing changed.")


def run_operation(
    turn: SandboxTurn,
    cancellation: CancellationSignal,
    request: LibraryRequest,
    *,
    conflict_message: Callable[[ArtifactVersionConflict], str],
    approval_id: str | None = None,
) -> ToolResult:
    """Run the operation that `request` asks for, so both tool families give
    the same results. `conflict_message` words a version conflict for the
    calling tool. `approval_id` is the request that the call waited for
    (`_require_forced_approval`)."""
    _require_active_user(turn.user_id)
    if not app_configs.LIBRARY_ENABLED:
        _refuse_library_only(request)
    if isinstance(request, LibraryCreateLibraryFileArguments):
        published, notes, line_counts = publish(
            turn,
            cancellation,
            [
                PublishFileSource(
                    path=request.file, title=request.title, content=request.content
                )
            ]
            if request.file is not None
            else [PublishFileSource(path=path) for path in request.files or []],
        )
        return library_coedit.published_result(
            published, "\n".join(notes) or None, line_counts
        )
    if isinstance(request, LibraryReplaceLibraryFileArguments):
        return replace(
            turn,
            cancellation,
            request,
            ToolCallRef(approval_id=approval_id, can_ask=turn.can_ask),
        )
    if isinstance(request, LibraryEditArguments):
        return edit_file(turn, request)
    if isinstance(request, LibraryWriteArguments):
        return write_file(turn, request)
    if isinstance(request, ManageLibraryArguments):
        result: BaseModel = manage(
            turn.user_id,
            cancellation,
            request,
            conflict_message=conflict_message,
            chat_session_id=turn.chat_session_id,
        )
    elif isinstance(request, LibraryListArguments):
        result = list_artifacts(turn.user_id, request, in_chat=turn.chat_session_id)
    elif isinstance(request, LibrarySearchArguments):
        result = search_artifacts(turn.user_id, cancellation, request)
    elif isinstance(request, LibraryReadArguments):
        result = read(turn.user_id, request, in_chat=turn.chat_session_id)
        library_coedit.note_chat_files(
            turn.chat_session_id,
            [
                # An empty range shows none of the version: a later write
                # must not take it as read.
                (
                    item.file.library_file_id,
                    item.file.version_number if item.text else None,
                )
                for item in result.items
            ],
        )
    elif isinstance(request, LibraryFindArguments):
        result = find(turn.user_id, request, in_chat=turn.chat_session_id)
    else:
        result = materialize(turn, cancellation, request)
    return ToolResult(content=result.model_dump_json())
