"""The operations over the user's published files (artifacts) that both
tool families run: the library tools and the artifact tool
(sandbox_tools.py). Each takes the library tools' argument model, runs
one operation and returns its typed result; errors that the model can act
on are ToolCallExceptions (errors.py:artifact_errors)."""

import base64
import posixpath
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from datetime import datetime
from functools import partial
from io import BytesIO
from itertools import chain, count, zip_longest
from typing import NamedTuple
from uuid import UUID

import regex
from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter
from sqlalchemy import Row
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.configs.app_configs import DISABLE_VECTOR_DB
from onyx.configs.constants import DocumentSource
from onyx.context.search.models import ChunkIndexRequest, IndexFilters, InferenceChunk
from onyx.context.search.retrieval.search_runner import search_chunks
from onyx.db.approval_request import approved_card_in_chat
from onyx.db.chat import (
    append_copied_artifact_version,
    delete_created_chat_artifacts,
    get_user_artifact_search_candidates,
    get_user_published_file,
    get_user_published_files,
    get_user_published_files_by_id,
    save_chat_artifact,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import LibraryItemKind
from onyx.db.library import (
    LIBRARY_ROOT_NAME,
    ORG_PRINCIPAL,
    LibraryForbidden,
    LibraryIndexChanges,
    LibraryItemRef,
    LibraryItemRole,
    LibraryNotFound,
    LibraryWidened,
    count_library_folder_files,
    create_library_folder__no_commit,
    delete_library_checkout__no_commit,
    delete_owned_library_items,
    get_chat_file_at_path,
    get_library_checkouts,
    get_library_folder_name,
    get_library_folder_path,
    get_library_root,
    has_library_role,
    library_audience,
    library_readers,
    library_root_id,
    list_library_folder_paths,
    move_library_file__no_commit,
    move_library_folder__no_commit,
    newest_version_written_by_chat,
    rename_library_file__no_commit,
    rename_library_folder__no_commit,
    require_library_file,
    require_library_folder,
    upsert_library_checkout,
    why_library_file_missed,
    widened_access,
)
from onyx.db.models import ChatArtifact, LibraryCheckout, LibraryFolder
from onyx.db.search_settings import get_current_search_settings
from onyx.db.utils import is_fk_violation
from onyx.document_index.factory import get_default_document_index
from onyx.document_index.interfaces import DocumentIndex
from onyx.file_store.constants import ARTIFACT_TEXT_MAX_FILE_BYTES
from onyx.file_store.models import ArtifactText
from onyx.file_store.utils import (
    chat_output_file_type,
    get_or_extract_artifact_text,
)
from onyx.indexing.chat_artifact_index import (
    delete_chat_artifacts_from_index,
    send_chat_artifact_index_tasks,
)
from onyx.integrations.models import LIBRARY_PUBLISH_ACTION, LIBRARY_WIDEN_ACTION
from onyx.library.commit import (
    commit_version,
    file_text,
    marked_regions,
    sha256,
)
from onyx.library.models import (
    ArtifactAtPath,
    ArtifactNotFound,
    ArtifactVersionConflict,
    Conflict,
    KeptTitle,
    Merged,
    PublishedFile,
    Refused,
    Saved,
    Stale,
    Unchanged,
)
from onyx.llm.cancellation import CancellationSignal, wait_for_future
from onyx.llm.models import ToolResult
from onyx.microvm.models import FileType
from onyx.natural_language_processing.english_stopwords import strip_stopwords
from onyx.natural_language_processing.search_nlp_models import EmbeddingModel
from onyx.server.features.sandbox.harness_base import (
    ARTIFACT_FILES_DIR,
    CHAT_FILES_DIR,
    RENDER_PREVIEW_BUDGET_SECONDS,
    RENDER_PREVIEW_MAX_INPUT_BYTES,
    RENDER_PREVIEW_SUFFIXES,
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
from onyx.server.settings.store import load_settings
from onyx.tools.models import ToolApprovalDetails, ToolCallException
from onyx.tools.tool_implementations.sandbox import file_copies
from onyx.tools.tool_implementations.sandbox.artifact_text import (
    artifact_lines,
    find_lines,
    read_lines,
)
from onyx.tools.tool_implementations.sandbox.errors import artifact_errors, tool_error
from onyx.tools.tool_implementations.sandbox.models import (
    ARTIFACT_CURSOR,
    ARTIFACT_RESULT_MAX_CHARS,
    ARTIFACTS_LIST_MAX_FOLDERS,
    ARTIFACTS_LIST_MAX_LIMIT,
    ARTIFACTS_NAME_MAX_CHARS,
    DELETE_OF_A_VERSION,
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
    ArtifactCursor,
    ArtifactFileReference,
    ArtifactList,
    ArtifactPublished,
    ArtifactsFound,
    ArtifactsRead,
    CreateFolderOperation,
    DeleteOperation,
    FoundText,
    LibraryCreateLibraryFileArguments,
    LibraryFileTarget,
    LibraryFindArguments,
    LibraryFolderTarget,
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
    ListedArtifact,
    ListedFolder,
    ManageLibraryArguments,
    ManageResult,
    ManageResults,
    MaterializeDestination,
    MaterializedItem,
    MaterializedItems,
    MoveOperation,
    PublishedArtifact,
    PublishedFiles,
    PublishFileArgument,
    ReadItem,
    ReadText,
    RenameOperation,
    RestoreVersionOperation,
    UpdateOperation,
    artifact_extension,
    artifact_url,
    parse_file_reference,
    shown_artifact,
    shown_path,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from onyx.tools.tool_implementations.search.search_utils import (
    weighted_reciprocal_rank_fusion_with_scores,
)
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import sanitize_string
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel
from onyx.utils.uuids import parse_uuid
from shared_configs.configs import MODEL_SERVER_HOST, MODEL_SERVER_PORT

logger = setup_logger()

_SLOT_CHECK_SECONDS = 1.0
# The most writes of one dedupe copy: other writers can take names after
# the listing.
_MATERIALIZE_NAME_TRIES = 5


def _copy_directory(session_id: UUID, directory: str) -> str:
    """`directory`, relative to the working directory or absolute in it, as
    a normalized path relative to it ("" is the working directory). A tool
    error unless it is in the working directory, outside CHAT_FILES_DIR or in
    ARTIFACT_FILES_DIR: the chat file copies own the rest of CHAT_FILES_DIR."""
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


def _published_file(
    db_session: Session,
    user_id: UUID,
    reference: ArtifactFileReference,
    role: LibraryItemRole = LibraryItemRole.READ,
) -> ListedArtifact:
    """The published file version that `reference` names, a file on which
    the user has `role` (`get_user_published_file`); a file ID that no
    version has can be a Library file id, for its newest version. A tool
    error when there is none; it names the artifact's newest version when
    only the version is missing."""
    file = get_user_published_file(
        db_session,
        user_id,
        file_id=reference.file_id,
        artifact_id=reference.library_file_id,
        version=reference.version_number,
        role=role,
    )
    if file is not None:
        return file
    library_file_id = (
        None if reference.file_id is None else parse_uuid(reference.file_id)
    )
    if library_file_id is not None:
        file = get_user_published_file(
            db_session, user_id, artifact_id=library_file_id, role=role
        )
        if file is not None:
            return file
    newest = (
        None
        if reference.version_number is None
        else get_user_published_file(
            db_session, user_id, artifact_id=reference.library_file_id, role=role
        )
    )
    if newest is not None:
        raise tool_error(
            f"No version {reference.version_number} of {reference.library_file_id}; "
            f"its newest is {newest.version_number}"
        )
    raise tool_error(
        f"No published file {reference.file_id or reference.library_file_id} "
        "in your chats"
    )


def _deleted_file(
    db_session: Session, user_id: UUID, target: LibraryFileTarget
) -> ListedArtifact:
    """The file that a delete of `target` removes (`_published_file`). A
    tool error when the target's version_number names a version older than
    the newest: a delete removes every version."""
    file = _published_file(db_session, user_id, target)
    if (
        get_user_published_file(
            db_session,
            user_id,
            artifact_id=file.library_file_id,
            role=LibraryItemRole.OWNER,
        )
        is None
    ):
        raise tool_error(f"Only the owner can delete {file.file_name}.")
    if (
        target.version_number is not None
        and file.version_number != file.latest_version_number
    ):
        raise tool_error(
            f"Version {file.version_number} of {file.file_name} is not its "
            f"newest, {file.latest_version_number}; {DELETE_OF_A_VERSION}"
        )
    return file


def _short_text(text: str | None, max_chars: int) -> str | None:
    """A title or version reason as a save keeps it: without NUL, which
    Postgres text cannot hold, trimmed and cut to `max_chars`; None when
    blank."""
    return sanitize_string(text or "").strip()[:max_chars].rstrip() or None


def _checked_name(new_name: str) -> str:
    """`new_name` when safe_file_name keeps it, so the file keeps it in the
    VM. The Library checks the rest (db/library.py:_require_kept_extension)."""
    if safe_file_name([new_name]) != new_name:
        raise tool_error(
            f"{new_name!r} is not a file name that the VM keeps; "
            f"try {safe_file_name([new_name])!r}"
        )
    return new_name


class _Submission(BaseModel):
    """One file of a publish call, resolved before any save: the copy's
    bytes, the Library file it becomes a version of (None: a new file), and
    the version the copy is based on (None: a new file, or an overwrite)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    requested: PublishFileArgument
    # Absolute and normalized, the checkout's key.
    path: str
    # Relative to the working directory, as results show it.
    shown_path: str
    data: bytes
    data_sha256: str
    target: ListedArtifact | None
    base_version: int | None
    # The chat's checkout of the path already records the base.
    base_in_checkout: bool = False
    rendered: RenderedPreview | None = None


class _Outcome(BaseModel):
    """What the commit of one submission gave, and whether the VM copy got
    the result's write_back text."""

    submission: _Submission
    result: Saved | Merged | Unchanged | Conflict | Stale | Refused
    written_back: bool = False
    moved_hint: str | None = None


def _relative_path(session_id: UUID, path: str) -> str:
    workspace = session_workspace(session_id)
    return (
        posixpath.relpath(path, workspace)
        if path == workspace or path.startswith(workspace + "/")
        else path
    )


def _resolve_submission(
    db_session: Session,
    user_id: UUID,
    chat_session_id: UUID,
    checkouts: Sequence[LibraryCheckout],
    submission: _Submission,
    *,
    explicit: ListedArtifact | None,
    expected_version: int | None,
    force: bool,
) -> "_Submission | _Outcome":
    """The submission with its target and base (the write path's steps 3 and
    4). A tool error when an existing file has no base to merge against.

    A checkout or own-path file that the lookup misses is Refused when it
    is gone or unreadable (an unreadable checkout row is deleted, so the
    path publishes again as a new file), and a new file when it has no
    versions.

    The checkout of the path wins. Else the chat's one checkout of the file
    and `expected_version` both name a base, and the lower one wins: an
    older base only merges more, a newer one can drop a change."""
    at_path = next(
        (checkout for checkout in checkouts if checkout.vm_path == submission.path),
        None,
    )
    own_file = get_chat_file_at_path(db_session, chat_session_id, submission.path)
    target_id = (
        explicit.library_file_id
        if explicit is not None
        else at_path.file_id
        if at_path is not None
        else own_file
    )
    if target_id is None:
        return submission
    target = (
        explicit
        if explicit is not None
        else get_user_published_file(db_session, user_id, artifact_id=target_id)
    )
    if target is None:
        missed = why_library_file_missed(db_session, user_id, target_id)
        if missed == "versionless":
            return submission
        if missed is not None:
            if missed == "forbidden" and at_path is not None:
                delete_library_checkout__no_commit(
                    db_session, chat_session_id, submission.path
                )
            return _Outcome(
                submission=submission, result=Refused(kind=missed, file_id=target_id)
            )
        target = _published_file(
            db_session, user_id, ArtifactFileReference(library_file_id=target_id)
        )
    check_same_type(target, submission.path)
    if target.uploaded:
        raise tool_error(
            f"{target.file_name} is a file that the user uploaded, and uploaded "
            "files do not change. Publish your copy under another name."
        )
    if force:
        return submission.model_copy(update={"target": target})
    if at_path is not None and at_path.file_id == target_id:
        return submission.model_copy(
            update={
                "target": target,
                "base_version": at_path.base_version,
                "base_in_checkout": True,
            }
        )
    for_target = [c for c in checkouts if c.file_id == target_id]
    named = [
        base
        for base in (
            for_target[0].base_version if len(for_target) == 1 else None,
            expected_version,
        )
        if base is not None
    ]
    base = (
        min(named)
        if named
        else newest_version_written_by_chat(db_session, target_id, chat_session_id)
        if target_id == own_file and not for_target
        else None
    )
    if base is None:
        raise tool_error(
            f"{target.file_name} exists (v{target.latest_version_number}). Pass "
            "expected_current_version = the version your file is based on, so "
            "other changes merge in."
        )
    return submission.model_copy(update={"target": target, "base_version": base})


def _write_back(
    sandbox: HarnessSandbox, ref: HarnessSandboxRef, outcome: _Outcome
) -> bool:
    """Write the outcome's text into the VM copy, only while the copy still
    holds the bytes that the publish read. False when it changed, or the
    write fails."""
    submission = outcome.submission
    write_back = outcome.result.write_back
    if write_back is None:
        return False
    try:
        current = sandbox.read_file(
            ref, submission.requested.path, max_bytes=PUBLISH_FILES_MAX_BYTES
        )
        if sha256(current) != submission.data_sha256:
            return False
        [info] = sandbox.stat_files(
            ref, [session_relative_path(ref.session_id, submission.path)]
        )
        sandbox.write_file(
            ref,
            submission.requested.path,
            write_back.encode("utf-8"),
            **({} if info.mode is None else {"mode": info.mode}),
        )
    except Exception:
        logger.warning(
            "artifact_publish_write_back_failed path=%r", submission.path, exc_info=True
        )
        return False
    return True


def publish(
    turn: SandboxTurn,
    cancellation: CancellationSignal,
    files: Sequence[PublishFileArgument],
    *,
    artifact: ListedArtifact | None = None,
    expected_version: int | None = None,
    force: bool = False,
    version_reason: str | None = None,
    folder_id: UUID | None = None,
    approved_readers: frozenset[str] = frozenset(),
) -> list[_Outcome]:
    """Copy files from the VM into the Library, each as a new file or the
    next version of an existing one (plans/library-build.md, "Agent write
    path").

    1. Read each file and resolve its target: `artifact`, else the chat's
       checkout of the path, else the chat's own file at the path, else a
       new file in My Library or `folder_id`; a new file whose folder adds
       readers beyond `approved_readers` is refused. An existing target needs a
       base (`_resolve_submission`); else the call is refused. `force`
       saves without a base. A text that holds our labeled conflict markers
       is refused (`marked_regions`).
    2. Commit each file (`library/commit.py:commit_version`). A base that
       the path's checkout does not hold is recorded there first, so a
       copy whose publish stops later still merges from it. A conflict, a
       stale file, a file that the user can no longer edit (forbidden) and
       a file deleted during the call (deleted) do not stop the others.
    3. After the last Stop check, write merged or conflict text back into
       the VM copy, only while the copy still holds the bytes that the
       publish read, and move each checkout. A checkout moves to a merged
       or conflict head only when its write-back landed.

    A PDF, PowerPoint or Word file also gets a thumbnail of its first page
    and a PowerPoint or Word file its PDF preview, drawn in the VM within
    one budget (RENDER_PREVIEW_BUDGET_SECONDS). An error, or a Stop before
    step 3, deletes each file that the call created. A version that it
    saved onto an existing file stays: versions are never deleted, so their
    numbers are never reused (db/chat.py:save_chat_artifact)."""
    sandbox = turn.sandbox
    saved: list[PublishedFile] = []
    created: list[PublishedFile] = []
    outcomes: list[_Outcome] = []
    try:
        with artifact_errors("The publish"):
            # The turn's chat session is the root chat's; subagent runs
            # share it.
            ref = turn.start_call()
            chat_session_id = ref.session_id
            submissions: list[_Submission] = []
            for requested in files:
                cancellation.check()
                data = sandbox.read_file(
                    ref, requested.path, max_bytes=PUBLISH_FILES_MAX_BYTES
                )
                path = posixpath.normpath(
                    posixpath.join(session_workspace(chat_session_id), requested.path)
                )
                submissions.append(
                    _Submission(
                        requested=requested,
                        path=path,
                        shown_path=_relative_path(chat_session_id, path),
                        data=data,
                        data_sha256=sha256(data),
                        target=None,
                        base_version=None,
                    )
                )
            with get_session_with_current_tenant() as db_session:
                if folder_id is not None:
                    require_library_folder(
                        db_session, turn.user_id, folder_id, LibraryItemRole.EDIT
                    )
                checkouts = get_library_checkouts(db_session, chat_session_id)
                resolved = [
                    _resolve_submission(
                        db_session,
                        turn.user_id,
                        chat_session_id,
                        checkouts,
                        submission,
                        explicit=artifact,
                        expected_version=expected_version,
                        force=force,
                    )
                    for submission in submissions
                ]
                db_session.commit()
            for submission in resolved:
                if isinstance(submission, _Outcome):
                    continue
                text = file_text(posixpath.basename(submission.path), submission.data)
                regions = (
                    0
                    if text is None
                    else marked_regions(text, new_file=submission.target is None)
                )
                if regions:
                    raise tool_error(
                        f"Resolve the {regions} conflict region"
                        f"{'' if regions == 1 else 's'} in {submission.shown_path} "
                        "first."
                    )
            # The budget starts once the first read has woken the VM.
            render_until = time.monotonic() + RENDER_PREVIEW_BUDGET_SECONDS
            reason = _short_text(version_reason, VERSION_REASON_MAX_CHARS)
            for submission in resolved:
                cancellation.check()
                if isinstance(submission, _Outcome):
                    outcomes.append(submission)
                    continue
                if (
                    posixpath.splitext(submission.path)[1].lower()
                    in RENDER_PREVIEW_SUFFIXES
                    and len(submission.data) <= RENDER_PREVIEW_MAX_INPUT_BYTES
                    and time.monotonic() < render_until
                ):
                    try:
                        submission.rendered = sandbox.render_preview(
                            RenderSessionFile(ref=ref, path=submission.path),
                            first_page=True,
                            budget_seconds=render_until - time.monotonic(),
                        )
                    except Exception:
                        logger.warning(
                            "artifact_publish_render_failed path=%r",
                            submission.path,
                            exc_info=True,
                        )
                rendered = submission.rendered
                title = (
                    KeptTitle.NEWEST
                    if submission.target is not None
                    and submission.requested.title is None
                    else _short_text(
                        submission.requested.title, PUBLISH_FILES_MAX_TITLE_CHARS
                    )
                )
                if submission.target is None:
                    name = posixpath.basename(submission.path)
                    try:
                        file = save_chat_artifact(
                            submission.data,
                            name=name,
                            mime_type=chat_output_file_type(name),
                            title=title,
                            thumbnail=None if rendered is None else rendered.first_page,
                            preview_pdf=None
                            if rendered is None or rendered.pdf is None
                            else BytesIO(rendered.pdf),
                            target=ArtifactAtPath(
                                chat_session_id=chat_session_id, path=submission.path
                            ),
                            version_reason=reason,
                            folder_id=folder_id,
                            writer_user_id=turn.user_id,
                            content_sha256=submission.data_sha256,
                            approved_readers=approved_readers,
                        )
                    except (LibraryForbidden, LibraryNotFound, LibraryWidened) as error:
                        # LibraryNotFound: the folder was deleted, or its
                        # EDIT lost, after the check above.
                        refused = Refused(
                            kind="forbidden",
                            file_id=error.file_id
                            if isinstance(error, LibraryForbidden)
                            else None,
                            widened=isinstance(error, LibraryWidened),
                        )
                        outcomes.append(_Outcome(submission=submission, result=refused))
                        continue
                    saved.append(file)
                    # A version 1 is a file that this save created; a later
                    # one went onto a file at the path that already was.
                    if file.version == 1:
                        created.append(file)
                    outcomes.append(
                        _Outcome(submission=submission, result=Saved(file=file))
                    )
                    continue
                result = _commit_submission(
                    submission,
                    submission.target,
                    chat_session_id=chat_session_id,
                    user_id=turn.user_id,
                    title=title,
                    reason=reason,
                )
                if isinstance(result, Saved | Merged):
                    saved.append(result.file)
                outcomes.append(_Outcome(submission=submission, result=result))
            # A Stop during the last commit publishes no new file.
            cancellation.check()
    except BaseException:
        # A failed clean-up must not replace the call's own error or Stop.
        try:
            # An indexing beat may have indexed a file that the clean-up
            # deletes.
            delete_chat_artifacts_from_index(delete_created_chat_artifacts(created))
        except Exception:
            logger.warning(
                "artifact_publish_cleanup_failed files=%s",
                [file.artifact_id for file in created],
                exc_info=True,
            )
        raise
    send_chat_artifact_index_tasks(
        [file.artifact_id for file in saved if file.artifact_id is not None]
    )
    _add_moved_hints(sandbox, ref, turn.user_id, checkouts, outcomes)
    for outcome in outcomes:
        outcome.written_back = _write_back(sandbox, ref, outcome)
        checkout = _checkout_after(outcome)
        if checkout is None:
            continue
        try:
            upsert_library_checkout(chat_session_id, outcome.submission.path, *checkout)
        except Exception:
            logger.warning(
                "artifact_publish_checkout_failed path=%r",
                outcome.submission.path,
                exc_info=True,
            )
    return outcomes


# The most moved copies that one publish result names.
_MOVED_HINT_MAX_LINES = 3


def _suffix(path: str) -> str:
    return posixpath.splitext(path)[1].lower()


def _add_moved_hints(
    sandbox: HarnessSandbox,
    ref: HarnessSandboxRef,
    user_id: UUID,
    checkouts: Sequence[LibraryCheckout],
    outcomes: Sequence[_Outcome],
) -> None:
    """Give each new file a hint when a checkout of this chat, of a file of
    the same type, points to a VM path that is gone: the agent may have
    moved that copy (`mv`). The old checkout rows stay."""
    new = [
        outcome
        for outcome in outcomes
        if isinstance(outcome.result, Saved)
        and outcome.submission.target is None
        and outcome.result.file.version == 1
    ]
    workspace = session_workspace(ref.session_id)
    published = {outcome.submission.path for outcome in outcomes}
    suffixes = {_suffix(outcome.submission.path) for outcome in new}
    candidates = [
        checkout
        for checkout in checkouts
        if checkout.vm_path not in published
        and checkout.vm_path.startswith(workspace + "/")
        and _suffix(checkout.vm_path) in suffixes
    ]
    if not candidates:
        return
    try:
        stats = sandbox.stat_files(ref, [checkout.vm_path for checkout in candidates])
        gone = [
            checkout
            for checkout, stat in zip(candidates, stats, strict=True)
            if not stat.exists
        ]
        if not gone:
            return
        with get_session_with_current_tenant() as db_session:
            files = get_user_published_files_by_id(
                db_session,
                user_id,
                {checkout.file_id for checkout in gone},
                chat_session_id=None,
                filters=LibraryListFilters(),
            )
    except Exception:
        logger.warning("artifact_publish_moved_check_failed", exc_info=True)
        return
    moved = sorted(
        (
            (checkout, files[checkout.file_id][0])
            for checkout in gone
            if checkout.file_id in files
        ),
        key=lambda pair: pair[1].modified_at,
        reverse=True,
    )
    for outcome in new:
        lines = [
            f"If you moved {file.file_name} from "
            f"{_relative_path(ref.session_id, checkout.vm_path)}, publish to its "
            f"url ({artifact_url(file.library_file_id, checkout.base_version)}) "
            "to add a version."
            for checkout, file in moved
            if _suffix(checkout.vm_path) == _suffix(outcome.submission.path)
        ]
        if not lines:
            continue
        more = len(lines) - _MOVED_HINT_MAX_LINES
        outcome.moved_hint = " ".join(
            [
                "Published as a new file.",
                *lines[:_MOVED_HINT_MAX_LINES],
                *([f"And {more} more."] if more > 0 else []),
            ]
        )


def _commit_submission(
    submission: _Submission,
    target: ListedArtifact,
    *,
    chat_session_id: UUID,
    user_id: UUID,
    title: str | None | KeptTitle,
    reason: str | None,
) -> Saved | Merged | Unchanged | Conflict | Stale | Refused:
    """Commit onto the existing target, first recording a base that the
    path's checkout lacks. A file deleted or no longer editable is Refused."""
    rendered = submission.rendered
    try:
        if submission.base_version is not None and not submission.base_in_checkout:
            upsert_library_checkout(
                chat_session_id,
                submission.path,
                target.library_file_id,
                submission.base_version,
            )
        return commit_version(
            target.library_file_id,
            submission.base_version,
            submission.data,
            name=target.file_name,
            mime_type=chat_output_file_type(target.file_name),
            title=title,
            chat_session_id=chat_session_id,
            user_id=user_id,
            reason=reason,
            thumbnail=None if rendered is None else rendered.first_page,
            preview_pdf=None if rendered is None else rendered.pdf,
        )
    except (ArtifactNotFound, IntegrityError, LibraryForbidden) as error:
        # The checkout's foreign key fails for a deleted file.
        if isinstance(error, IntegrityError) and not is_fk_violation(
            error, "library_checkout_file_id_fkey"
        ):
            raise
        return Refused(
            kind="forbidden" if isinstance(error, LibraryForbidden) else "deleted",
            file_id=target.library_file_id,
        )


def _checkout_after(outcome: _Outcome) -> tuple[UUID, int] | None:
    """The file and base version that the VM copy has after the publish:
    the new version when it is the copy or the copy got it, else the base
    that the copy keeps."""
    result = outcome.result
    submission = outcome.submission
    if isinstance(result, Saved):
        if result.file.artifact_id is None or result.file.version is None:
            return None
        return result.file.artifact_id, result.file.version
    if submission.target is None or isinstance(result, Refused):
        return None
    file_id = submission.target.library_file_id
    if isinstance(result, Merged):
        if outcome.written_back and result.file.version is not None:
            return file_id, result.file.version
    elif isinstance(result, Conflict):
        if outcome.written_back:
            return file_id, result.head_version
    elif isinstance(result, Unchanged):
        if result.write_back is None or outcome.written_back:
            return file_id, result.based_on
    return (
        None if submission.base_version is None else (file_id, submission.base_version)
    )


# The most lines of the changes that a merge result shows, and of the
# conflict regions that a conflict result shows.
_RESULT_DIFF_MAX_LINES = 40


def _chats_text(writers: Sequence[str], by_this_chat: bool) -> str:
    """Who wrote the newer versions: the other chats by title, and this
    chat's own earlier publish, never this chat by its title."""
    parts: list[str] = []
    if writers:
        names = ", ".join(
            f"'{title}'" if title else "an untitled chat" for title in writers
        )
        parts.append(f"chat{'' if len(writers) == 1 else 's'} {names}")
    if by_this_chat:
        parts.append("your earlier publish")
    return f" ({' and '.join(parts)})" if parts else ""


def _versions_text(versions: Sequence[int]) -> str:
    if len(versions) == 1:
        return f"v{versions[0]}"
    return f"v{versions[0]}–v{versions[-1]}"


def _capped_lines(text: str, most: int) -> str:
    lines = text.splitlines()
    if len(lines) <= most:
        return "\n".join(lines)
    return "\n".join(lines[:most]) + f"\n[{len(lines) - most} more lines]"


def _refused_name(submission: _Submission) -> str:
    """The target's name when the user could read it, else the copy's."""
    if submission.target is not None:
        return submission.target.file_name
    return posixpath.basename(submission.path)


def outcome_message(outcome: _Outcome) -> str:
    """The result text of one file (plans/library-build.md, "Result
    texts")."""
    submission = outcome.submission
    result = outcome.result
    path = submission.shown_path
    if isinstance(result, Refused) and result.widened:
        return (
            f"Not saved: the folder of {_refused_name(submission)} is visible "
            "to people that the user did not approve. Publish again to ask the "
            "user."
        )
    if isinstance(result, Refused) and result.kind == "forbidden":
        return (
            f"Not saved: you can no longer edit {_refused_name(submission)}. "
            "Publish your copy under another name to save it as a new file."
        )
    if isinstance(result, Refused):
        return (
            f"Not saved: {_refused_name(submission)} was deleted. Publish again "
            "to save your copy as a new file."
        )
    if isinstance(result, Stale):
        if submission.target is None:
            raise RuntimeError("Bug: a stale file without its target")
        return (
            f"Not saved: {submission.target.file_name} changed to v{result.head_version} since your v{result.base_version}. "
            f"Read v{result.head_version} into your work directory, redo your "
            "change, publish again."
        )
    if isinstance(result, Saved):
        saved = f"Saved {result.file.name} v{result.file.version}."
        return saved if outcome.moved_hint is None else f"{saved} {outcome.moved_hint}"
    if isinstance(result, Merged):
        start = (
            f"Merged with {_versions_text(result.merged_with)}"
            f"{_chats_text(result.writers, result.by_this_chat)} and saved "
            f"v{result.file.version}."
        )
        if not outcome.written_back:
            return (
                f"{start} Your copy changed meanwhile, so it was not updated. "
                "Your next publish merges."
            )
        return (
            f"{start} Your copy at {path} now holds v{result.file.version}. "
            "Changes that came in:\n"
            f"{_capped_lines(result.incoming_diff, _RESULT_DIFF_MAX_LINES)}\n"
            "Read it before you edit changed lines."
        )
    if isinstance(result, Conflict):
        regions = result.regions
        spans = ", ".join(
            f"{region.start_line}-{region.end_line}" for region in regions
        )
        lines = result.write_back.splitlines()
        shown = "\n".join(
            "\n".join(lines[region.start_line - 1 : region.end_line])
            for region in regions
        )
        start = (
            f"Not saved. {len(regions)} region{'' if len(regions) == 1 else 's'} "
            f"in {path} overlap{'s' if len(regions) == 1 else ''} with "
            f"v{result.head_version}"
            f"{_chats_text(result.writers, result.by_this_chat)}: lines {spans}."
        )
        regions_text = _capped_lines(shown, _RESULT_DIFF_MAX_LINES)
        if not outcome.written_back:
            return (
                f"{start} The markers were not written to your copy: it changed "
                "meanwhile, or the write failed. The regions, with "
                f"v{result.head_version} first and your copy second:\n"
                f"{regions_text}\n"
                "Your copy is unchanged. Publish again to get the markers in it."
            )
        return (
            f"{start}\n{regions_text}\n"
            "Remove the markers, keep both intents, then publish again. If you "
            "can't tell which to keep, ask the user."
        )
    if isinstance(result, Unchanged):
        if result.based_on < result.head_version:
            source = (
                "your earlier publish"
                if result.head_by_this_chat
                else repr(result.head_writer)
                if result.head_writer
                else "another chat"
            )
            return (
                f"No changes to save. v{result.head_version} exists from "
                f"{source}; your copy is still based on v{result.based_on}."
            )
        if result.write_back is not None:
            return (
                f"No changes to save: v{result.head_version} already holds your "
                "changes."
                + (
                    f" Your copy at {path} now holds v{result.head_version}."
                    if outcome.written_back
                    else ""
                )
            )
        return f"No changes to save: your copy matches v{result.head_version}."
    raise RuntimeError("Bug: a publish outcome of an unknown kind")


def published_artifact(outcome: _Outcome) -> PublishedArtifact:
    """The result entry of one file of a publish."""
    submission = outcome.submission
    result = outcome.result
    message = outcome_message(outcome)
    if isinstance(result, Saved | Merged):
        file = result.file
        if file.artifact_id is None or file.version is None:
            raise RuntimeError("Bug: a saved version without its file")
        return PublishedArtifact(
            status=result.kind,
            message=message,
            library_file_id=file.artifact_id,
            file_id=file.file_id,
            version_number=file.version,
            file_name=file.name,
            title=file.title,
            path=submission.shown_path,
            url=artifact_url(file.artifact_id, file.version),
        )
    target = submission.target
    if isinstance(result, Refused):
        return PublishedArtifact(
            status=result.kind,
            message=message,
            library_file_id=result.file_id,
            file_id=None,
            version_number=None,
            file_name=_refused_name(submission),
            title=None if target is None else target.title,
            path=submission.shown_path,
            url=None,
        )
    if target is None:
        raise RuntimeError("Bug: an unsaved file without its target")
    version = result.head_version
    return PublishedArtifact(
        status=result.kind,
        message=message,
        library_file_id=target.library_file_id,
        file_id=result.head_file_id,
        version_number=version,
        file_name=target.file_name,
        title=target.title,
        path=submission.shown_path,
        url=artifact_url(target.library_file_id, version),
    )


def publish_result(outcomes: Sequence[_Outcome]) -> ToolResult:
    """The tool result of a publish: each file's entry, and the publish card
    of the versions it saved. A call whose files are all stale or refused
    is a tool error."""
    if outcomes and all(
        isinstance(outcome.result, Stale | Refused) for outcome in outcomes
    ):
        raise tool_error("\n".join(outcome_message(outcome) for outcome in outcomes))
    return ToolResult(
        content=ArtifactPublished(
            files=[published_artifact(outcome) for outcome in outcomes]
        ).model_dump_json(),
        details=PublishedFiles(
            files=[
                outcome.result.file
                for outcome in outcomes
                if isinstance(outcome.result, Saved | Merged)
            ]
        ),
    )


def check_same_type(artifact: ListedArtifact, file: str) -> None:
    """A tool error unless `file`, a new version's content, has the
    extension of the artifact's name by the list's last-dot rule
    (`artifact_extension`), in any case: a new version keeps the name, and
    so the type. `file` is normalized as publish does, so a trailing slash
    or dot names the same file."""
    name = posixpath.basename(posixpath.normpath(file))
    if artifact_extension(name) != artifact_extension(artifact.file_name):
        raise tool_error(
            f"{name} is not a file of the type of "
            f"{artifact.file_name}; a new version keeps the file's name and "
            "type, so publish it as a new file instead"
        )


def replace_file(
    turn: SandboxTurn,
    cancellation: CancellationSignal,
    arguments: LibraryReplaceLibraryFileArguments,
) -> list[_Outcome]:
    """Publish a file from the VM as the next version of a Library file of
    the user (`publish`), with its name, and its newest version's title
    unless the arguments give one. The lookup and the type check come
    first, so a refused replace never starts the VM."""
    with artifact_errors("The replace"):
        with get_session_with_current_tenant() as db_session:
            artifact = _published_file(
                db_session,
                turn.user_id,
                ArtifactFileReference(library_file_id=arguments.library_file_id),
            )
    check_same_type(artifact, arguments.file)
    return publish(
        turn,
        cancellation,
        [PublishFileArgument(path=arguments.file, title=arguments.title)],
        artifact=artifact,
        expected_version=arguments.expected_current_version,
        force=arguments.force,
        version_reason=arguments.version_reason,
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


def list_artifacts(user_id: UUID, arguments: LibraryListArguments) -> ArtifactList:
    """A page of the user's Library files, from the database only, and on
    the first page the child folders of `folder_id` (by default My
    Library); it never starts the VM. A page keeps to
    ARTIFACT_RESULT_MAX_CHARS, under the spill limit of one result, and the
    step's budget does not spill it."""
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
    listed: ListedFolder | None = None
    folders: list[ListedFolder] | None = None
    more_folders: bool | None = None
    with artifact_errors("The listing"):
        with get_session_with_current_tenant() as db_session:
            if arguments.folder_id is not None:
                try:
                    require_library_folder(
                        db_session, user_id, arguments.folder_id, LibraryItemRole.READ
                    )
                except LibraryNotFound:
                    raise tool_error(
                        f"No folder {arguments.folder_id} in your Library"
                    ) from None
            rows = get_user_published_files(
                db_session,
                user_id,
                chat_session_id=arguments.chat_id,
                filters=arguments.filters or LibraryListFilters(),
                sort=arguments.sort,
                sort_order=arguments.sort_order,
                limit=limit,
                cursor=cursor,
                folder_id=arguments.folder_id,
            )
            listed_id = arguments.folder_id or library_root_id(user_id)
            # The root is made by the first publish or folder.
            listed_row = get_library_folder_path(db_session, listed_id)
            if rows is not None and cursor is None and listed_row is not None:
                listed = _listed_folder(listed_row)
                children = list_library_folder_paths(
                    db_session, listed_id, ARTIFACTS_LIST_MAX_FOLDERS + 1
                )
                folders = [
                    _listed_folder(child)
                    for child in children[:ARTIFACTS_LIST_MAX_FOLDERS]
                ]
                more_folders = len(children) > ARTIFACTS_LIST_MAX_FOLDERS or None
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
            folder=listed,
            folders=folders,
            more_folders=more_folders,
        ),
    )


def _listed_folder(row: Row) -> ListedFolder:
    return ListedFolder(
        folder_id=row.id,
        name=row.name[:ARTIFACTS_NAME_MAX_CHARS],
        path=shown_path(row.path),
    )


def materialize(
    turn: SandboxTurn,
    cancellation: CancellationSignal,
    arguments: LibraryPrepareMaterializeArguments,
) -> MaterializedItems:
    """Copy published files into the chat's working directory, one item at
    a time in order, with one result for each item. The lookups and the
    destination checks of every item come first, so a call whose items are
    all refused never starts the VM; it fails only when no item succeeds. In
    ARTIFACT_FILES_DIR without a file_name, a copy has its chat file name
    (`chat_file_name`), which only that file has: a file there that is in
    place (`file_copies.in_place`) is cached, and any other is written over.
    Any other copy has the safe form of its name (`safe_file_name`), and the
    conflict policy decides when the directory's listing shows that name, or
    is cut at file_copies.MAX_LISTED entries. Under `error` and `dedupe` the
    write never replaces a file: a name taken after the listing fails an
    `error` copy and moves a `dedupe` copy to the next free name, up to
    _MATERIALIZE_NAME_TRIES writes. Each write is a FileWrites of the chat
    file copies, with their tries, write slots and timeouts; an item waits
    for it until a Stop or pod shutdown. A Stop ends the call: a started
    write lands on its own, and the next one does not start. A sandbox that
    stops responding to a listing or a write fails the remaining items."""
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
            for index, item in enumerate(arguments.items):
                try:
                    file = _published_file(db_session, turn.user_id, item)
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
            # Before each item, as a cached or refused item writes nothing.
            cancellation.check()
            try:
                if stopped is not None:
                    raise tool_error(f"The copy failed: {stopped}; try again")
                # The listing is a snapshot, and a cut one can miss a file at
                # the name, so these writes never replace a file.
                no_replace = not prefixed and destination.conflict_policy != "overwrite"
                with artifact_errors("The copy"):
                    if (prefixed or no_replace) and item_directory not in listings:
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
                # An overwrite outside the chat file names needs no listing.
                names, truncated = listings.get(item_directory, ({}, False))
                cached = prefixed and names.get(name) == file.file_size_bytes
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
                while not cached:
                    tries += 1
                    cancellation.check()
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
                    if failure is not None and failure != file_copies.EXISTS:
                        stopped = failure.reason if failure.ends_copy else None
                        raise tool_error(
                            f"The copy failed: {failure.reason}; try again"
                        )
                    # A written name holds the file's size, so the same file
                    # again is cached.
                    names[name] = file.file_size_bytes if failure is None else None
                    if failure is None:
                        break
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
            except ToolCallException as error:
                results[index].error = error.llm_facing_message
                continue
            # The next publish of this copy merges against this version, so
            # a copy without its checkout is an error: its publish would
            # need a base.
            try:
                upsert_library_checkout(
                    session_id,
                    posixpath.normpath(
                        posixpath.join(session_workspace(session_id), path)
                    ),
                    file.library_file_id,
                    file.version_number,
                )
            except Exception:
                logger.warning(
                    "library_prepare_materialize_checkout_failed path=%r",
                    path,
                    exc_info=True,
                )
                results[index].error = (
                    f"{path} was copied, but its version was not recorded; "
                    "copy it again"
                )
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
                status="cached" if cached else "written",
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
    RenameOperation
    | RestoreVersionOperation
    | UpdateOperation
    | CreateFolderOperation
    | MoveOperation
)


def _changed_file(operation: _OtherOperation) -> ArtifactFileReference | None:
    """The file that an operation other than a delete changes; None for a
    new folder or a moved folder."""
    if isinstance(operation, CreateFolderOperation):
        return None
    if isinstance(operation, RenameOperation | MoveOperation):
        target = operation.target
        return None if isinstance(target, LibraryFolderTarget) else target
    return ArtifactFileReference(library_file_id=operation.library_file_id)


def _folder_id_text(folder_id: UUID) -> str:
    return f"the folder {folder_id}"


def _other_operation_line(
    operation: _OtherOperation,
    name: str,
    folder_text: Callable[[UUID], str] = _folder_id_text,
) -> str:
    """The card line of an operation that a delete's approval covers too,
    for the file named `name`; `folder_text` names a folder."""
    if isinstance(operation, CreateFolderOperation):
        return f"create the folder {operation.name}"
    if isinstance(operation, MoveOperation | RenameOperation):
        target = operation.target
        if isinstance(target, LibraryFolderTarget):
            name = folder_text(target.folder_id)
        if isinstance(operation, MoveOperation):
            return f"move {name} to {folder_text(operation.folder_id)}"
        return f"rename {name} to {operation.new_name}"
    line = (
        f"restore version {operation.version_number} of {name}"
        if isinstance(operation, RestoreVersionOperation)
        else f"add {operation.file_uri.file_id} as a new version of {name}"
    )
    return (
        line
        if operation.file_name is None
        else f"{line} and rename it to {operation.file_name}"
    )


def _reference_text(reference: ArtifactFileReference | LibraryFolderTarget) -> str:
    """A file or folder reference as the call gives it, for a card line."""
    if isinstance(reference, LibraryFolderTarget):
        return _folder_id_text(reference.folder_id)
    if reference.file_id is not None:
        return reference.file_id
    return f"{reference.library_file_id}" + (
        ""
        if reference.version_number is None
        else f" version {reference.version_number}"
    )


def _card_chat(file: ListedArtifact) -> str:
    """How an approval card names where `file` comes from: its chat, or the
    user's uploads, which have no chat."""
    if file.uploaded:
        return "your uploads"
    if file.chat_id is None:
        return "a deleted chat"
    return (
        f"chat \u201c{file.chat_title}\u201d" if file.chat_title else "an untitled chat"
    )


def delete_approval_details(
    user_id: UUID, request: LibraryRequest
) -> ToolApprovalDetails | None:
    """The approval card of a call that runs `request`, which both tool
    families show; None for a call without a delete. A line for each of
    the user's artifacts that the deletes name, as the delete finds it
    (`_deleted_file`), with its display path, its newest version number
    and its chat. A delete target that the delete refuses or finds nothing
    for yet still gets a line: a version older than the newest, which the
    delete refuses, and a version newer than the newest, which another chat
    can still publish, by the artifact's display path; any other target as
    given, as another chat can still publish it. An earlier restore or
    update of the call can also make the newer version. Each other
    operation gets a line, which the approval covers too, with the display
    path and the chat of the file that it changes. It never raises: a failed
    lookup asks with the targets as given."""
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
    # (name, line) of each delete; a folder's name is its line, which says
    # how many files go with it.
    entries: dict[UUID | str, tuple[str, str]] = {}
    also: list[JsonValue] = []
    missing_folders = 0
    try:
        with get_session_with_current_tenant() as db_session:

            def folder_text(folder_id: UUID) -> str:
                folder = _readable_folder(db_session, user_id, folder_id)
                if folder is None:
                    return _folder_id_text(folder_id)
                if folder.parent_id is None:
                    return LIBRARY_ROOT_NAME
                return f"the folder {folder.name}"

            for target in deletes:
                if isinstance(target, LibraryFolderTarget):
                    folder = _readable_folder(db_session, user_id, target.folder_id)
                    name = folder_text(target.folder_id)
                    if folder is None:
                        missing_folders += 1
                        line = "a folder that does not exist"
                    elif folder.parent_id is None:
                        line = f"{name} (cannot be deleted)"
                    else:
                        count = count_library_folder_files(db_session, folder)
                        line = (
                            f"{name} (empty)"
                            if count == 0
                            else f"{name} and the {count} "
                            f"file{'' if count == 1 else 's'} in it"
                        )
                    entries[target.folder_id] = (line, line)
                    continue
                try:
                    file = shown_artifact(_deleted_file(db_session, user_id, target))
                except ToolCallException:
                    given = _reference_text(target)
                    newest = (
                        None
                        if target.library_file_id is None
                        else get_user_published_file(
                            db_session, user_id, artifact_id=target.library_file_id
                        )
                    )
                    if newest is None or target.version_number is None:
                        entries[given] = (given, f"{given} (not found yet)")
                        continue
                    name = _card_path(shown_artifact(newest))
                    # The delete of a newer version removes the whole file.
                    entries[given] = (
                        name,
                        f"{name} (version {target.version_number} not published "
                        "yet; the file is deleted with every version)"
                        if target.version_number > newest.version_number
                        else f"{name} version {target.version_number} (not its "
                        f"newest version, {newest.version_number}; the delete "
                        "refuses it while it is not the newest)",
                    )
                    continue
                name = _card_path(file)
                versions = file.latest_version_number
                entries[file.library_file_id] = (
                    name,
                    f"{name} ({versions} version{'' if versions == 1 else 's'}) "
                    f"from {_card_chat(file)}",
                )
            for operation in others:
                changed = _changed_file(operation)
                if changed is None:
                    also.append(_other_operation_line(operation, "", folder_text))
                    continue
                try:
                    shown = shown_artifact(
                        _published_file(db_session, user_id, changed)
                    )
                    name = f"{_card_path(shown)} from {_card_chat(shown)}"
                except ToolCallException:
                    name = _reference_text(changed)
                also.append(_other_operation_line(operation, name, folder_text))
    except Exception:
        logger.exception("artifacts_delete_approval_lookup_failed")
        also = [
            _other_operation_line(
                operation,
                "" if changed is None else _reference_text(changed),
            )
            for operation in others
            for changed in [_changed_file(operation)]
        ]
        return ToolApprovalDetails(
            display_name="Delete published files. This cannot be undone.",
            payload={
                "Delete": [_reference_text(target) for target in deletes],
                **({"Also in this call": also} if also else {}),
            },
        )
    if missing_folders == len(deletes):
        return None  # Every delete fails: nothing to approve.
    names = [name for name, _line in entries.values()]
    lines: list[JsonValue] = [line for _name, line in entries.values()]
    has_folder = any(isinstance(target, LibraryFolderTarget) for target in deletes)
    return ToolApprovalDetails(
        display_name=f"Delete {names[0]}. This cannot be undone."
        if len(names) == 1
        else f"Delete {len(names)} "
        f"{'Library items' if has_folder else 'published files'}. "
        "This cannot be undone.",
        payload={
            "Delete": lines,
            **({"Also in this call": also} if also else {}),
        },
    )


# The key of a widening card's payload that keeps the readers the user
# approves adding, for the write's recheck. The card does not show keys that
# start with "_".
APPROVED_READERS_KEY = "_approved_readers"


def _readable_file(
    db_session: Session, user_id: UUID, file_id: UUID
) -> ChatArtifact | None:
    try:
        return require_library_file(db_session, user_id, file_id, LibraryItemRole.READ)
    except LibraryNotFound:
        return None


def _readable_folder(
    db_session: Session, user_id: UUID, folder_id: UUID | None
) -> LibraryFolder | None:
    if folder_id is None:
        return get_library_root(db_session, user_id)
    try:
        return require_library_folder(
            db_session, user_id, folder_id, LibraryItemRole.READ
        )
    except LibraryNotFound:
        return None


def _call_access(
    db_session: Session, user_id: UUID, chat_session_id: UUID, request: LibraryRequest
) -> tuple[list[JsonValue], set[str], list[JsonValue]]:
    """What a call does to who can read Library items: a card line for each
    write that adds readers, the readers that it adds, and the names of the
    files that others can read that it writes a version of. A publish finds
    each target as `_resolve_submission` does, without the VM; a path with
    no file, or with a file without versions, gets a new file. Items that
    the user cannot read add nothing: their write fails."""
    widen: list[JsonValue] = []
    readers: set[str] = set()
    shared: list[JsonValue] = []

    def version_of(file_id: UUID) -> None:
        file = _readable_file(db_session, user_id, file_id)
        if file is not None and library_readers(db_session, file) - {f"USER:{user_id}"}:
            shared.append(file.name or str(file.id))

    def move_into(
        source: ChatArtifact | LibraryFolder | UUID,
        folder: LibraryFolder | None,
        line: str,
    ) -> None:
        if folder is None:
            return
        added = widened_access(db_session, source, folder)
        if added:
            widen.append(f"{line} {folder.name}")
            readers.update(added)

    if isinstance(request, LibraryReplaceLibraryFileArguments):
        version_of(request.library_file_id)
    elif isinstance(request, LibraryCreateLibraryFileArguments):
        checkouts = get_library_checkouts(db_session, chat_session_id)
        folder = _readable_folder(db_session, user_id, request.folder_id)
        workspace = session_workspace(chat_session_id)
        for given in (
            [request.file] if request.file is not None else request.files or []
        ):
            path = posixpath.normpath(posixpath.join(workspace, given))
            checkout = next((c for c in checkouts if c.vm_path == path), None)
            target = (
                checkout.file_id
                if checkout is not None
                else get_chat_file_at_path(db_session, chat_session_id, path)
            )
            if target is not None:
                if get_user_published_file(db_session, user_id, artifact_id=target):
                    version_of(target)
                    continue
                if why_library_file_missed(db_session, user_id, target) != (
                    "versionless"
                ):
                    continue  # The publish refuses this file.
            move_into(user_id, folder, f"Publish {posixpath.basename(path)} into")
    elif isinstance(request, ManageLibraryArguments):
        for operation in request.operations:
            if isinstance(operation, RestoreVersionOperation | UpdateOperation):
                version_of(operation.library_file_id)
            if not isinstance(operation, MoveOperation):
                continue
            folder = _readable_folder(db_session, user_id, operation.folder_id)
            target = operation.target
            if isinstance(target, LibraryFolderTarget):
                moved = _readable_folder(db_session, user_id, target.folder_id)
                if moved is not None:
                    move_into(moved, folder, f"Move the folder {moved.name} into")
                continue
            try:
                listed = _published_file(db_session, user_id, target)
            except ToolCallException:
                continue
            file = _readable_file(db_session, user_id, listed.library_file_id)
            if file is not None:
                move_into(file, folder, f"Move {file.name} into")
    return widen, readers, shared


def _audience_text(db_session: Session, user_id: UUID, readers: set[str]) -> str:
    """ "Visible to 12 more people and Anyone at Acme": who the readers are,
    without the acting user."""
    people, empty_groups = library_audience(db_session, readers, user_id)
    parts: list[str] = []
    if people:
        parts.append(f"{people} more {'person' if people == 1 else 'people'}")
    if empty_groups:
        parts.append(f"{empty_groups} {'group' if empty_groups == 1 else 'groups'}")
    if ORG_PRINCIPAL in readers:
        parts.append(f"Anyone at {load_settings().company_name or 'your organization'}")
    if not parts:
        return "Visible to more people"
    if len(parts) == 1:
        return f"Visible to {parts[0]}"
    return f"Visible to {', '.join(parts[:-1])} and {parts[-1]}"


def library_approval_details(
    user_id: UUID, chat_session_id: UUID, request: LibraryRequest
) -> ToolApprovalDetails | None:
    """The approval card of a call that runs `request`, or None when it
    needs none (plans/library-build.md, v3 decision 4). One card lists each
    write of the call that asks and names the strictest action, so a chat
    grant of a weaker action never covers a stricter write:
    LIBRARY_WIDEN_ACTION when a move or a new file adds readers, else
    LIBRARY_PUBLISH_ACTION when the call writes a version of a file that
    others can read, else the delete's. A failed lookup gives only the
    delete card; a write that adds readers then refuses under its lock."""
    deletes = delete_approval_details(user_id, request)
    try:
        with get_session_with_current_tenant() as db_session:
            widen, readers, shared = _call_access(
                db_session, user_id, chat_session_id, request
            )
            audience = _audience_text(db_session, user_id, readers) if readers else ""
    except Exception:
        logger.exception("library_approval_lookup_failed")
        return deletes
    if not readers and not shared:
        return deletes
    titles: list[str] = []
    payload: dict[str, JsonValue] = {}
    if readers:
        what = widen[0] if len(widen) == 1 else f"Share {len(widen)} items"
        titles.append(f"{what}. {audience}.")
        payload["Share"] = widen
        payload["New readers"] = audience
        payload[APPROVED_READERS_KEY] = sorted(readers)
    if shared:
        titles.append(
            f"Save a new version of {shared[0]}. Others can read it."
            if len(shared) == 1
            else f"Save new versions of {len(shared)} files. Others can read them."
        )
        payload["Shared files"] = shared
    if deletes is not None:
        titles.append(deletes.display_name)
        payload = {**(deletes.payload or {}), **payload}
    return ToolApprovalDetails(
        display_name=" ".join(titles),
        payload=payload,
        action_id=LIBRARY_WIDEN_ACTION if readers else LIBRARY_PUBLISH_ACTION,
    )


def _approved_readers(
    chat_session_id: UUID, invocation: ToolInvocation
) -> frozenset[str]:
    """The readers that the user approved the call to add: its approved
    widening card's, or none."""
    with get_session_with_current_tenant() as db_session:
        card = approved_card_in_chat(
            db_session,
            chat_session_id,
            invocation.call_id,
            LIBRARY_WIDEN_ACTION,
            invocation.approval_id,
        )
    readers = card.get(APPROVED_READERS_KEY) if isinstance(card, dict) else None
    return frozenset(map(str, readers)) if isinstance(readers, list) else frozenset()


def manage(
    user_id: UUID,
    cancellation: CancellationSignal,
    arguments: ManageLibraryArguments,
    *,
    conflict_message: Callable[[ArtifactVersionConflict], str],
    chat_session_id: UUID | None = None,
    approved_readers: frozenset[str] = frozenset(),
) -> ManageResults:
    """Run the operations on the user's Library files in order, each in its
    own transaction, with one result for each; from the database and the
    file store only, so it never starts the VM. It fails only when no
    operation succeeds. A Stop ends the call, as in materialize: a started
    operation ends, and the next one does not start.

    - delete deletes the file with every version, stored file and search
      document (delete_owned_library_items); the tools ask first
      (delete_approval_details).
    - rename sets the file's name (_checked_name).
    - restore_version and update copy a published file, a version of this
      file or of another one of the user's, of the file's type
      (check_same_type), as the file's next version
      (append_copied_artifact_version). They are deliberate overwrites: the
      save compares and swaps on expected_current_version, by default the
      newest version that the operation read, and `conflict_message` words a
      lost compare for the calling tool. The name stays unless file_name
      renames it within its type; the title is the restored version's, or
      for an update the newest version's. The version records
      `chat_session_id` as its writer.
    - create_folder makes a folder, and move puts a file or a folder into a
      folder. A move that adds readers beyond `approved_readers` (the
      readers that the user approved adding) fails.

    After its commit, each operation sends the file's indexing task, or
    removes the deleted file from the search index."""
    results: list[ManageResult] = []
    for operation in arguments.operations:
        cancellation.check()
        try:
            with artifact_errors(f"The {operation.operation}"):
                result = _manage_one(
                    user_id,
                    operation,
                    conflict_message=conflict_message,
                    chat_session_id=chat_session_id,
                    approved_readers=approved_readers,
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


def _manage_one(
    user_id: UUID,
    operation: DeleteOperation | _OtherOperation,
    *,
    conflict_message: Callable[[ArtifactVersionConflict], str],
    chat_session_id: UUID | None,
    approved_readers: frozenset[str],
) -> ManageResult:
    if isinstance(operation, CreateFolderOperation):
        with get_session_with_current_tenant() as db_session:
            folder = create_library_folder__no_commit(
                db_session, user_id, operation.parent_folder_id, operation.name
            )
            db_session.commit()
            return ManageResult(
                operation=operation.operation,
                ok=True,
                folder_id=folder.id,
                folder_name=folder.name,
            )
    if isinstance(operation, MoveOperation) and isinstance(
        operation.target, LibraryFolderTarget
    ):
        with get_session_with_current_tenant() as db_session:
            changes = move_library_folder__no_commit(
                db_session,
                user_id,
                operation.target.folder_id,
                operation.folder_id,
                approved_readers=approved_readers,
            )
            db_session.commit()
            folder_name = get_library_folder_name(db_session, operation.folder_id)
        delete_chat_artifacts_from_index(changes.remove_ids)
        send_chat_artifact_index_tasks(changes.index_ids)
        return ManageResult(
            operation=operation.operation,
            ok=True,
            moved_folder_id=operation.target.folder_id,
            folder_id=operation.folder_id,
            folder_name=folder_name,
        )
    if isinstance(operation, RestoreVersionOperation | UpdateOperation):
        with get_session_with_current_tenant() as db_session:
            artifact = _published_file(
                db_session,
                user_id,
                ArtifactFileReference(library_file_id=operation.library_file_id),
                LibraryItemRole.EDIT,
            )
            source = _published_file(
                db_session,
                user_id,
                ArtifactFileReference(
                    library_file_id=operation.library_file_id,
                    version_number=operation.version_number,
                )
                if isinstance(operation, RestoreVersionOperation)
                else parse_file_reference(operation.file_uri.file_id),
            )
        check_same_type(artifact, source.file_name)
        version_reason = _short_text(operation.version_reason, VERSION_REASON_MAX_CHARS)
        try:
            [added] = ArtifactPublished.of(
                [
                    append_copied_artifact_version(
                        source,
                        artifact_id=artifact.library_file_id,
                        name=artifact.file_name
                        if operation.file_name is None
                        else _checked_name(operation.file_name),
                        rename=operation.file_name is not None,
                        title=source.title
                        if isinstance(operation, RestoreVersionOperation)
                        else KeptTitle.NEWEST,
                        expected_version=artifact.latest_version_number
                        if operation.expected_current_version is None
                        else operation.expected_current_version,
                        version_reason=version_reason,
                        writer_chat_session_id=chat_session_id,
                        writer_user_id=user_id,
                    )
                ]
            ).files
        except ArtifactVersionConflict as error:
            raise tool_error(conflict_message(error)) from error
        send_chat_artifact_index_tasks([artifact.library_file_id])
        return ManageResult(
            operation=operation.operation,
            ok=True,
            library_file_id=added.library_file_id,
            file_id=added.file_id,
            version_number=added.version_number,
            file_name=added.file_name,
            url=added.url,
            version_reason=version_reason,
        )
    target = operation.target
    if isinstance(target, LibraryFolderTarget):
        if isinstance(operation, MoveOperation):
            raise RuntimeError("Bug: a folder move reached the file operations")
        return _manage_folder(user_id, operation, target.folder_id)
    with get_session_with_current_tenant() as db_session:
        file = (
            _deleted_file(db_session, user_id, target)
            if isinstance(operation, DeleteOperation)
            else _published_file(db_session, user_id, target, LibraryItemRole.EDIT)
        )
    if isinstance(operation, DeleteOperation):
        if delete_owned_library_items(
            user_id,
            [LibraryItemRef(kind=LibraryItemKind.FILE, id=file.library_file_id)],
        ).failed_ids:
            raise tool_error(
                f"{file.file_name} was not deleted completely. Delete it again "
                "to finish."
            )
        return ManageResult(
            operation=operation.operation,
            ok=True,
            library_file_id=file.library_file_id,
            file_name=file.file_name,
            deleted=True,
        )
    folder_name: str | None = None
    changes = LibraryIndexChanges()
    with get_session_with_current_tenant() as db_session:
        if isinstance(operation, MoveOperation):
            changes = move_library_file__no_commit(
                db_session,
                user_id,
                file.library_file_id,
                operation.folder_id,
                approved_readers=approved_readers,
            )
            folder_name = get_library_folder_name(db_session, operation.folder_id)
        else:
            rename_library_file__no_commit(
                db_session,
                user_id,
                file.library_file_id,
                _checked_name(operation.new_name),
            )
        db_session.commit()
        # The target can name an older version.
        newest = _published_file(
            db_session,
            user_id,
            ArtifactFileReference(library_file_id=file.library_file_id),
        )
    delete_chat_artifacts_from_index(changes.remove_ids)
    send_chat_artifact_index_tasks(
        changes.index_ids
        if isinstance(operation, MoveOperation)
        else [file.library_file_id]
    )
    return ManageResult(
        operation=operation.operation,
        ok=True,
        library_file_id=newest.library_file_id,
        file_id=newest.file_id,
        version_number=newest.version_number,
        file_name=newest.file_name,
        url=newest.url,
        folder_id=operation.folder_id if isinstance(operation, MoveOperation) else None,
        folder_name=folder_name,
    )


def _manage_folder(
    user_id: UUID, operation: DeleteOperation | RenameOperation, folder_id: UUID
) -> ManageResult:
    """A rename (EDIT) or a delete (OWNER) of a folder, through the Library
    page's functions, which refuse an unreachable folder and My Library."""
    if isinstance(operation, RenameOperation):
        with get_session_with_current_tenant() as db_session:
            rename_library_folder__no_commit(
                db_session, user_id, folder_id, operation.new_name
            )
            db_session.commit()
            return ManageResult(
                operation=operation.operation,
                ok=True,
                folder_id=folder_id,
                folder_name=get_library_folder_name(db_session, folder_id),
            )
    with get_session_with_current_tenant() as db_session:
        folder = _readable_folder(db_session, user_id, folder_id)
        name = None if folder is None else folder.name
        if folder is not None and not has_library_role(
            user_id, folder, LibraryItemRole.OWNER
        ):
            raise tool_error(f"Only the owner can delete {name}.")
    if delete_owned_library_items(
        user_id, [LibraryItemRef(kind=LibraryItemKind.FOLDER, id=folder_id)]
    ).failed_ids:
        raise tool_error(
            f"{name} was not deleted completely. Delete it again to finish."
        )
    return ManageResult(
        operation=operation.operation,
        ok=True,
        folder_id=folder_id,
        folder_name=name,
        deleted=True,
    )


# Room in a read or find item's JSON for the numbers that its lines,
# text or matches set (total_lines, total_pages, start_line, end_line,
# next_start_line, total_matches_seen, next_match_offset, reached_line); the
# empty item shows them as 0, null or not at all.
_ITEM_NUMBERS_CHARS = 64


def _published_texts(
    user_id: UUID, references: Sequence[ArtifactFileReference], action: str
) -> list[tuple[ListedArtifact, ArtifactText]]:
    """Each reference's published file and its text, from the database and
    the file store only; later calls reuse a version's cached text
    (artifact_text.py). A call reads all of its files or none: a refused
    reference, a file larger than ARTIFACT_TEXT_MAX_FILE_BYTES or a file
    without text fails the call with every such error. Every lookup comes
    before any text, so no database session waits on an extraction."""
    errors: list[str] = []
    files: list[ListedArtifact] = []
    with artifact_errors(action):
        with get_session_with_current_tenant() as db_session:
            for reference in references:
                try:
                    files.append(_published_file(db_session, user_id, reference))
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


def read(user_id: UUID, arguments: LibraryReadArguments) -> ArtifactsRead:
    """The numbered lines of published files at any version, from the
    database and the file store only; it never starts the VM. Every item
    has its file (shown_artifact), and their text shares
    ARTIFACT_RESULT_MAX_CHARS in order: an item that the limit cuts gives
    the line where its text continues. One item's lines are in memory at a
    time."""
    texts = _published_texts(user_id, arguments.read, "The read")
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


def find(user_id: UUID, arguments: LibraryFindArguments) -> ArtifactsFound:
    """The lines of published files at any version in which a pattern
    matches, as grep finds them, from the database and the file store
    only; it never starts the VM. A literal pattern cannot backtrack; a
    regular expression runs in `regex` under the item's time limit. Every
    item has its file (shown_artifact), and their matches share
    ARTIFACT_RESULT_MAX_CHARS in order. One item's lines are in memory at a
    time."""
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
    texts = _published_texts(user_id, arguments.find, "The find")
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
) -> list[InferenceChunk]:
    """The chunks of the documents that match the query, at most
    LIBRARY_SEARCH_MAX_SNIPPETS of each, by document from its best chunk.
    Hybrid search with an embedding model, keyword search without one. A
    full retrieval can hold the chunks of a few long documents only: when
    the per-document cap dropped chunks of a full retrieval, the next one
    searches the documents that no retrieval found, up to
    LIBRARY_SEARCH_RETRIEVALS_PER_QUERY. A Stop ends the search before its
    next retrieval."""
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
                    access_control_list=None,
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
    """The user's published files that match the queries, from the database
    and the search index only; it never starts the VM.

    The database gives the files in scope (`get_user_artifact_search_candidates`):
    the newest LIBRARY_SEARCH_MAX_CANDIDATES that the scope, chat and
    filters keep, and which of them have each query's words, without
    stopwords and punctuation, in their name, title or chat title. Each
    content query searches the chunks of exactly those files
    (`search_chunks`), with no ACL: the database lookup is the access check.
    A file gives a query at most LIBRARY_SEARCH_MAX_SNIPPETS chunks. Another
    retrieval, over the files that no retrieval found, runs only when that
    cap dropped chunks of a full retrieval, up to
    LIBRARY_SEARCH_RETRIEVALS_PER_QUERY (`_search_file_chunks`), so a
    matching file can stay out of the content ranking.
    For relevance the search is hybrid; for the other sorts it is keyword
    only, because vector search always returns the nearest chunks, which
    would list unrelated files. Each query gives two rankings: its content
    matches by their best chunk, and its name matches by latest change
    (publish or rename), which covers files not indexed yet. A title-only query, and every query
    without a search index (DISABLE_VECTOR_DB), gives the name ranking only.
    The rankings fuse by reciprocal rank into the search's window of
    LIBRARY_SEARCH_WINDOW files, and the other sorts reorder only the
    window. A cursor is an offset into the window, and a page keeps to
    ARTIFACT_RESULT_MAX_CHARS."""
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
    # The words of each query that a name, a title and a snippet match.
    # Stopwords go after the split, so "What's" leaves no stray "s". An
    # underscore splits words, as a name's other separators do.
    term_sets = [
        strip_stopwords(" ".join(words)) or words
        for words in (regex.findall(r"[^\W_]+", query.q) for query in queries)
    ]
    with artifact_errors("The search"):
        with get_session_with_current_tenant() as db_session:
            artifact_ids: list[UUID] | None = None
            if arguments.scope is not None:
                artifact_ids = []
                for reference in arguments.scope.file_refs:
                    file = _published_file(db_session, user_id, reference)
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
                filters=filters,
                artifact_ids=artifact_ids,
                term_sets=term_sets,
                limit=LIBRARY_SEARCH_MAX_CANDIDATES + 1,
            )
            if candidates is None:
                raise tool_error(f"No chat {arguments.chat_id} of yours")
            document_index: DocumentIndex | None = None
            embedding_model: EmbeddingModel | None = None
            if content_query_indices and candidates:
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
                files = get_user_published_files_by_id(
                    db_session,
                    user_id,
                    [artifact_id for artifact_id, _ in window],
                    chat_session_id=arguments.chat_id,
                    filters=filters,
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


def run_operation(
    turn: SandboxTurn,
    cancellation: CancellationSignal,
    request: LibraryRequest,
    *,
    conflict_message: Callable[[ArtifactVersionConflict], str],
    invocation: ToolInvocation,
) -> ToolResult:
    """Run the operation that `request` asks for, as the call `invocation`. A
    new file or a move may add only the readers that the user approved for
    the call (`library_approval_details`). Every tool over the user's
    published files runs it, so both tool families give the same results; a
    publish or a replace shows the publish card (PublishedFiles).
    `conflict_message` words a new version's version conflict for the calling
    tool."""
    if isinstance(request, LibraryCreateLibraryFileArguments):
        return publish_result(
            publish(
                turn,
                cancellation,
                [PublishFileArgument(path=request.file, title=request.title)]
                if request.file is not None
                else [PublishFileArgument(path=path) for path in request.files or []],
                folder_id=request.folder_id,
                approved_readers=_approved_readers(turn.chat_session_id, invocation),
            )
        )
    if isinstance(request, LibraryReplaceLibraryFileArguments):
        return publish_result(replace_file(turn, cancellation, request))
    if isinstance(request, ManageLibraryArguments):
        return ToolResult(
            content=manage(
                turn.user_id,
                cancellation,
                request,
                conflict_message=conflict_message,
                chat_session_id=turn.chat_session_id,
                approved_readers=_approved_readers(turn.chat_session_id, invocation),
            ).model_dump_json()
        )
    if isinstance(request, LibraryListArguments):
        return ToolResult(
            content=list_artifacts(turn.user_id, request).model_dump_json()
        )
    if isinstance(request, LibrarySearchArguments):
        return ToolResult(
            content=search_artifacts(
                turn.user_id, cancellation, request
            ).model_dump_json()
        )
    if isinstance(request, LibraryReadArguments):
        return ToolResult(content=read(turn.user_id, request).model_dump_json())
    if isinstance(request, LibraryFindArguments):
        return ToolResult(content=find(turn.user_id, request).model_dump_json())
    return ToolResult(
        content=materialize(turn, cancellation, request).model_dump_json()
    )
