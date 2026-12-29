"""The Library tool writes. Each new version of an existing file goes
through the submit function (`onyx/library/collab/submit.py`), which checks
that the user owns the file under the file's row lock. Only a publish that makes a new
file is a plain save; it then records the sandbox file as a copy of its
first version.

A copy marks the checkout at its path pending, writes the bytes, then
records the new checkout. A replace reads the checkout's generation from
the database before the bytes of the copy, so the model never carries it.
Thumbnails drawn in the VM go only to files that the user owns. The texts
for the model name no user."""

import hashlib
import posixpath
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import Future
from contextvars import Context
from io import BytesIO
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from onyx.db.chat import (
    attach_chat_artifact_renders,
    copy_chat_artifact_renders,
    get_chat_artifact_file,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.library_chat_files import note_chat_files as record_chat_files
from onyx.db.library_checkouts import (
    Checkout,
    checkout_path,
    get_checkout,
    mark_copy_in_flight,
    record_checkout_if_unchanged,
    record_marked_copy,
)
from onyx.db.library_on_behalf import MAX_CONTENT_BYTES
from onyx.file_store.file_store import get_default_file_store
from onyx.library.collab.formats.base import (
    AppendEdit,
    CappedChanges,
    EditRejected,
    EditRejection,
    InvalidContent,
    QuoteEdit,
    UnitConflict,
    UnsupportedContent,
)
from onyx.library.collab.formats.registry import format_for
from onyx.library.collab.submit import (
    confirm_write_back,
    submit,
    write_back_under_lock,
)
from onyx.library.collab.submit_models import (
    Busy,
    Conflict,
    CopyUpdate,
    Merged,
    Saved,
    Stale,
    SubmitRefusal,
    SubmitRefused,
    SubmitRequest,
    SubmitResult,
    Unchanged,
    content_sha256,
)
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.server.features.sandbox.harness_base import (
    RENDER_PREVIEW_BUDGET_SECONDS,
    RENDER_PREVIEW_MAX_INPUT_BYTES,
    RENDER_PREVIEW_SUFFIXES,
    HarnessSandbox,
    SandboxPathError,
)
from onyx.server.features.sandbox.models import (
    HarnessSandboxRef,
    RenderedPreview,
    RenderFileBytes,
    RenderSessionFile,
    session_workspace,
)
from onyx.tools.tool_implementations.sandbox import file_copies
from onyx.tools.tool_implementations.sandbox.errors import artifact_errors, tool_error
from onyx.tools.tool_implementations.sandbox.models import (
    ARTIFACT_RESULT_MAX_CHARS,
    PUBLISH_FILES_MAX_BYTES,
    ArtifactPublished,
    LibraryTextEdit,
    ListedArtifact,
    ManageResult,
    PublishedFile,
    PublishedFiles,
    artifact_url,
    text_line_count,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from onyx.utils.logger import setup_logger

logger = setup_logger()

_HASH_CHUNK_BYTES = 1 << 20
# The most changes that a `stale` text lists.
_STALE_CHANGES_SHOWN = 20

COPY_FIRST = (
    "Nothing changed: there is no copy of this file at {path}. Copy the file "
    "into the sandbox first, make your change in that copy, then replace from it."
)
COPY_AGAIN = (
    "Nothing changed: {path} is not the copy that the last copy or save left. "
    "Copy the file again, make your change in the new copy, then replace from it."
)
BUSY = (
    "Nothing changed: other changes to the file were saved at the same time. "
    "Make the same call again."
)
OLDER_COPY = (
    "Nothing changed: {path} is not a copy of version {named}. Copy the file "
    "again: the newest copy at {path} is version {base}."
)
OUTSIDE = (
    "Nothing changed: {path} is not a file in the working directory ({reason}). "
    "Copy the file into the working directory first, make your change in that "
    "copy, then replace from it."
)
READ_FIRST = (
    "Nothing changed: name the version that you read. Read the file first, "
    "then make the call again with that version as version_number."
)
EDIT_TEXT_ONLY = (
    "Nothing changed: this tool changes only Markdown and plain text files, "
    "and {name} is not one. Copy the file into the sandbox, change the copy, "
    "then replace the file from it."
)
COPY_OVERLAPPED = (
    "Another copy wrote to {path} at the same time, so it is not known which "
    "version the copy holds; copy the file again"
)
RECORD_FAILED = (
    "The copy at {path} is in place, but it could not be recorded as a copy "
    "of version {version}; copy the file again"
)


class CopyMark(BaseModel):
    """The hash of the copied version, and the generation of the pending
    checkout that `mark_copy` wrote."""

    sha256: str
    generation: int
    # The checkout that the mark replaced.
    before: Checkout | None


def _stored_sha256(stored_file_id: str) -> str:
    digest = hashlib.sha256()
    with get_default_file_store().read_file(
        stored_file_id, mode="b", use_tempfile=True
    ) as stored:
        while chunk := stored.read(_HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def record_copy(
    turn: SandboxTurn,
    file: ListedArtifact,
    path: str,
    *,
    mark: CopyMark | None,
) -> None:
    """Record that the sandbox copy at `path`, which the caller wrote, holds
    `file`'s version: the base of the next replace from it. `mark` is what
    `mark_copy` gave before the write. None: the path had no checkout before
    the write, and must still have none. A tool error when the record fails,
    or when another copy changed the checkout during the write: the agent
    copies again, as the path can hold the bytes of either copy."""
    try:
        sha256 = _stored_sha256(file.file_id) if mark is None else mark.sha256
        with get_session_with_current_tenant() as db_session:
            recorded = (
                record_checkout_if_unchanged(
                    db_session,
                    chat_session_id=turn.chat_session_id,
                    file_id=file.library_file_id,
                    vm_path=path,
                    base_version=file.version_number,
                    base_sha256=sha256,
                    read_generation=None,
                )
                if mark is None
                else record_marked_copy(
                    db_session,
                    chat_session_id=turn.chat_session_id,
                    file_id=file.library_file_id,
                    vm_path=path,
                    base_version=file.version_number,
                    base_sha256=sha256,
                    marked_generation=mark.generation,
                )
            )
    except Exception as error:
        logger.warning(
            "library_copy_record_failed file=%s", file.library_file_id, exc_info=True
        )
        raise tool_error(
            RECORD_FAILED.format(path=path, version=file.version_number)
        ) from error
    if recorded is None:
        raise tool_error(COPY_OVERLAPPED.format(path=path))


def refusal_text(refused: SubmitRefused, path: str | None, file_id: UUID) -> str:
    """What the model gets for a submit that wrote nothing."""
    if refused.code == SubmitRefusal.NO_BASE:
        return READ_FIRST if path is None else COPY_FIRST.format(path=path)
    if refused.code in (SubmitRefusal.COPY_CHANGED, SubmitRefusal.COPY_NOT_CONFIRMED):
        return COPY_AGAIN.format(path=path)
    if refused.code in (SubmitRefusal.NO_ACCESS, SubmitRefusal.NOT_FOUND):
        # The text of the lookup: no file and a file of another user look
        # the same.
        return f"No file {file_id} that you can change"
    return f"Nothing changed: {refused.message}"


def _clip(text: str) -> str:
    if len(text) <= ARTIFACT_RESULT_MAX_CHARS:
        return text
    return text[: ARTIFACT_RESULT_MAX_CHARS - 1] + "…"


def _conflict_lines(conflicts: tuple[UnitConflict, ...]) -> str:
    return "\n".join(
        f"- {conflict.label or conflict.key}: your text was:\n{conflict.yours or ''}"
        for conflict in conflicts
    )


def _change_lines(changes: CappedChanges | None, since: str = "your copy") -> str:
    if changes is None or not changes.total:
        return ""
    shown = [
        f"- {change.kind.value}: {change.label or change.key}"
        for change in changes.changes[:_STALE_CHANGES_SHOWN]
    ]
    more = changes.total - len(shown)
    return f"\nWhat changed since {since}:\n" + "\n".join(
        [*shown, *([f"- and {more} more"] if more > 0 else [])]
    )


TELL_USER_OF_MERGE = (
    " Your answer must say that this version also keeps changes that were "
    "saved elsewhere at the same time, for example in another chat, and must "
    "not call the rest of the file unchanged."
)


def _unchanged_note(result: Unchanged) -> str:
    if result.content is not None:
        return (
            f"No new version: version {result.newest_version} already has your "
            "changes, and also other changes that your text does not have. Read "
            "that version before you change the file again."
        )
    return f"No new version: version {result.newest_version} already has this content."


def _stale_reason(result: Stale) -> str:
    return "" if result.reason is None else f" ({result.reason})"


class SubmitWording(BaseModel):
    """The words of one caller for the results of its submit."""

    # When the other save landed, such as "after your copy".
    changed: str
    # What the lines of changes count from; None: no lines.
    since: str | None = None
    stale_retry: str
    # None: a conflict reads as a stale result.
    conflict_retry: str | None = None
    yours: str = "yours"
    merged_tail: str = ""
    unchanged_tail: str = ""


class DescribedResult(BaseModel):
    """A submit result that saved a version or found it saved, with the
    model's note."""

    result: Saved | Merged | Unchanged
    note: str | None = None


def describe_submit_result(
    result: Saved | Merged | Stale | Conflict | Unchanged, wording: SubmitWording
) -> DescribedResult:
    """The model's text for a submit result. Raises the tool error of a
    result that saved nothing (Stale, Conflict)."""
    if isinstance(result, Stale) or (
        isinstance(result, Conflict) and wording.conflict_retry is None
    ):
        changes = ""
        reason = ""
        if isinstance(result, Stale):
            reason = _stale_reason(result)
            if wording.since is not None:
                changes = _change_lines(result.changes_since_base, wording.since)
        raise tool_error(
            _clip(
                f"Nothing changed: the file changed {wording.changed} (it is now "
                f"version {result.newest_version}), and the changes cannot be "
                f"merged{reason}. {wording.stale_retry}" + changes
            )
        )
    if isinstance(result, Conflict):
        raise tool_error(
            _clip(
                f"Nothing changed: {len(result.conflicts)} of your changes "
                f"conflict with changes saved {wording.changed} (the newest is "
                f"version {result.next_base_version}). {wording.conflict_retry}\n"
                + _conflict_lines(result.conflicts)
            )
        )
    if isinstance(result, Unchanged):
        return DescribedResult(
            result=result, note=_unchanged_note(result) + wording.unchanged_tail
        )
    if isinstance(result, Merged):
        return DescribedResult(
            result=result,
            note=f"Other changes were saved {wording.changed}; version "
            f"{result.version} has them and {wording.yours}.{TELL_USER_OF_MERGE}"
            f"{wording.merged_tail}",
        )
    return DescribedResult(result=result)


def _saved_size(result: Saved | Merged, submitted: bytes) -> int:
    """The size of the saved version: a merge saves its own bytes."""
    return len(submitted if result.content is None else result.content)


def _write_back(
    turn: SandboxTurn,
    ref: HarnessSandboxRef,
    update: CopyUpdate,
    pending_generation: int | None,
) -> bool:
    """The steps of `CopyUpdate`: write the new bytes over the copy only when
    it still holds the submitted bytes, read them back, and confirm their
    hash, all under the checkout's lock (`write_back_under_lock`). False when
    a step failed: the agent copies the file again."""
    if pending_generation is None:
        return False
    sandbox = turn.sandbox
    written: list[str] = []

    def write() -> str | None:
        current = sandbox.read_file(
            ref, update.vm_path, max_bytes=PUBLISH_FILES_MAX_BYTES
        )
        if content_sha256(current) != update.submitted_sha256:
            return None
        sandbox.write_file(ref, update.vm_path, update.content)
        written.append(
            content_sha256(
                sandbox.read_file(
                    ref, update.vm_path, max_bytes=PUBLISH_FILES_MAX_BYTES
                )
            )
        )
        return written[-1]

    try:
        return (
            write_back_under_lock(
                chat_session_id=turn.chat_session_id,
                user_id=turn.user_id,
                vm_path=update.vm_path,
                pending_generation=pending_generation,
                write=write,
            )
            is not None
        )
    except Exception:
        logger.warning("library_copy_write_back_failed", exc_info=True)
    if not written:
        return False
    # The write is done but its confirm failed on the way: send it again
    # with the same hash while the checkout is pending.
    try:
        return (
            confirm_write_back(
                chat_session_id=turn.chat_session_id,
                user_id=turn.user_id,
                vm_path=update.vm_path,
                written_sha256=written[-1],
            )
            is not None
        )
    except Exception:
        logger.warning("library_copy_confirm_failed", exc_info=True)
    return False


class PreviewRender(BaseModel):
    """A render of a file: its first page and preview PDF, or None.
    `unreadable`: the VM's converter could not open the file, so the file is
    likely damaged."""

    preview: RenderedPreview | None = None
    unreadable: bool = False


# The note of a file whose render found it unreadable.
UNREADABLE_FILE_NOTE = (
    "{name} has no preview: the VM could not open it to draw one, so the file "
    "is likely damaged and may not open for the user. Check that it opens, for "
    "example convert it to a PDF. If it does not open, make it again and "
    "publish it again."
)


def unreadable_note(render: PreviewRender, name: str) -> str | None:
    return UNREADABLE_FILE_NOTE.format(name=name) if render.unreadable else None


def render_preview(
    sandbox: HarnessSandbox,
    source: RenderSessionFile | RenderFileBytes,
    *,
    name: str,
    size: int,
    budget_seconds: float,
) -> PreviewRender:
    """The first page (and preview PDF) of the file `name` of `size` bytes,
    drawn in the VM. No preview when its type has no render, it is too
    large, no budget is left, or the render failed; `unreadable` when the
    converter rejected the file."""
    if (
        posixpath.splitext(name)[1].lower() not in RENDER_PREVIEW_SUFFIXES
        or size > RENDER_PREVIEW_MAX_INPUT_BYTES
        or budget_seconds <= 0
    ):
        return PreviewRender()
    try:
        preview = sandbox.render_preview(
            source, first_page=True, budget_seconds=budget_seconds
        )
    except Exception:
        logger.warning("library_render_failed name=%r", name, exc_info=True)
        return PreviewRender()
    # None: the converter rejected the file (HarnessSandbox.render_preview).
    return PreviewRender(preview=preview, unreadable=preview is None)


class RenderBudget:
    """RENDER_PREVIEW_BUDGET_SECONDS for the renders of one call. The clock
    starts at the first `remaining`, once a read has woken the VM."""

    def __init__(self) -> None:
        self._until: float | None = None

    def remaining(self) -> float:
        now = time.monotonic()
        if self._until is None:
            self._until = now + RENDER_PREVIEW_BUDGET_SECONDS
        return self._until - now


def _attach_renders(
    turn: SandboxTurn,
    ref: HarnessSandboxRef,
    file: ListedArtifact,
    saved: Saved | Merged,
    content: bytes,
    budget: RenderBudget,
) -> tuple[str | None, str | None]:
    """The thumbnail (and preview PDF) of a version whose bytes are
    `content`, drawn in the VM after the save as a publish draws them
    before, in what is left of `budget`. Returns the thumbnail's
    file ID, None when the type has no render or the render failed, and the
    note of an unreadable file."""
    render = render_preview(
        turn.sandbox,
        RenderFileBytes(
            sandbox=ref,
            suffix=posixpath.splitext(file.file_name)[1].lower(),
            data=content,
        ),
        name=file.file_name,
        size=len(content),
        budget_seconds=budget.remaining(),
    )
    rendered = render.preview
    note = unreadable_note(render, file.file_name)
    if rendered is None:
        return None, note
    return attach_chat_artifact_renders(
        artifact_id=file.library_file_id,
        version=saved.version,
        stored_file_id=saved.stored_file_id,
        name=file.file_name,
        thumbnail=rendered.first_page,
        preview_pdf=None if rendered.pdf is None else BytesIO(rendered.pdf),
    ), note


def _published(
    file: ListedArtifact,
    saved: Saved | Merged,
    *,
    size: int,
    thumbnail_file_id: str | None,
) -> PublishedFile:
    """The publish card of a version that the submit saved, with the title
    that the version got. A file that the user reaches only as a Library
    file shows no chat and no path."""
    with get_session_with_current_tenant() as db_session:
        found = get_chat_artifact_file(db_session, file.library_file_id, saved.version)
    return PublishedFile(
        file_id=saved.stored_file_id,
        artifact_id=file.library_file_id,
        version=saved.version,
        chat_id=file.chat_id,
        name=file.file_name,
        title=file.title if found is None else found[1].title,
        path=posixpath.join(session_workspace(file.chat_id), file.path)
        if file.own and file.chat_id is not None
        else None,
        size=size,
        mime_type=file.mime_type,
        thumbnail_file_id=thumbnail_file_id,
    )


def published_result(
    files: list[PublishedFile],
    note: str | None = None,
    line_counts: Mapping[str, int] | None = None,
) -> ToolResult:
    """The result of a write: the new versions with the publish card, and
    the note. A write that made no new version ends its card with no file."""
    shown = ArtifactPublished.of(files, line_counts)
    shown.note = note
    return ToolResult(
        content=shown.model_dump_json(),
        details=PublishedFiles(files=files),
    )


def note_chat_files(
    chat_session_id: UUID, files: Sequence[tuple[UUID, int | None]]
) -> None:
    """Records the files that the chat read or wrote (db/library_chat_files)."""
    with get_session_with_current_tenant() as db_session:
        record_chat_files(db_session, chat_session_id, files)
        db_session.commit()


def _submit(
    request: SubmitRequest,
    action: str,
    path: str | None,
    *,
    older_copy: str | None = None,
) -> Saved | Merged | Stale | Conflict | Unchanged:
    """`submit`, with a refusal and Busy as tool errors. `older_copy` is
    the text of a copy-changed refusal of a copy older than the version
    that the call named."""
    with artifact_errors(action):
        try:
            result: SubmitResult = submit(request)
        except SubmitRefused as refused:
            if older_copy is not None and refused.code == SubmitRefusal.COPY_CHANGED:
                raise tool_error(older_copy) from None
            raise tool_error(refusal_text(refused, path, request.file_id)) from None
    if isinstance(result, Busy):
        raise tool_error(BUSY)
    return result


def copy_path_of(chat_session_id: UUID, vm_path: str) -> str:
    """The stored form of the sandbox path `vm_path` (`checkout_path`), or
    the tool error for a path outside the working directory."""
    try:
        return checkout_path(chat_session_id, vm_path)
    except SandboxPathError as error:
        raise tool_error(OUTSIDE.format(path=vm_path, reason=error)) from error


def mark_copy(
    turn: SandboxTurn, file: ListedArtifact, path: str, *, only_checkout: bool
) -> CopyMark | None:
    """Mark the checkout at `path` pending for `file`'s version, in its own
    transaction, before a copy writes there (`mark_copy_in_flight`): a write
    or a record that fails, or a Stop between them, then leaves no base,
    and a publish does not record over the path. The record of the copy
    checks the generation of the mark. With `only_checkout`, a path with no
    checkout gets no mark (None): there is no base that could be wrong."""
    try:
        if only_checkout and checkout_at(turn, path) is None:
            return None
        sha256 = _stored_sha256(file.file_id)
        with get_session_with_current_tenant() as db_session:
            marked = mark_copy_in_flight(
                db_session,
                chat_session_id=turn.chat_session_id,
                file_id=file.library_file_id,
                vm_path=path,
                version=file.version_number,
                sha256=sha256,
            )
    except Exception as error:
        logger.warning("library_copy_mark_failed", exc_info=True)
        raise tool_error(
            f"The copy failed: {path} could not be made ready; try again"
        ) from error
    return CopyMark(sha256=sha256, generation=marked.generation, before=marked.before)


def checkout_at(turn: SandboxTurn, path: str) -> Checkout | None:
    with get_session_with_current_tenant() as db_session:
        return get_checkout(
            db_session, chat_session_id=turn.chat_session_id, vm_path=path
        )


def mark_late_write(
    context: Context,
    turn: SandboxTurn,
    file: ListedArtifact,
    path: str,
    written: Future[file_copies.CopyFailure | None],
) -> None:
    """At the end of a copy that nobody waits for any more: a checkout at
    `path` is no base now, as a copy that came later can have recorded it
    before these bytes landed. `context` has the caller's tenant."""
    failure = written.result()
    if failure in (file_copies.EXISTS, file_copies.SUPERSEDED):
        return
    try:
        context.run(mark_copy, turn, file, path, only_checkout=True)
    except Exception:
        logger.warning("library_late_write_mark_failed", exc_info=True)


def unmark_copy(turn: SandboxTurn, mark: CopyMark | None) -> None:
    """Put back the confirmed checkout that `mark` replaced, for a copy that
    wrote nothing, as a file was in place. When this fails or another copy
    marked the path, it stays pending: the agent copies again."""
    if mark is None or mark.before is None or mark.before.is_pending:
        return
    before = mark.before
    try:
        with get_session_with_current_tenant() as db_session:
            record_marked_copy(
                db_session,
                chat_session_id=turn.chat_session_id,
                file_id=before.file_id,
                vm_path=before.vm_path,
                base_version=before.base_version,
                base_sha256=before.base_sha256,
                marked_generation=mark.generation,
            )
    except Exception:
        logger.warning("library_copy_unmark_failed", exc_info=True)


def copy_state_before_read(
    turn: SandboxTurn, vm_path: str
) -> tuple[str, int | None] | None:
    """For a publish that makes a new file from `vm_path`: its stored path
    and the generation of the checkout there (None: no row), read before
    the bytes, for `record_publish`. None for a path outside the working
    directory, which has no checkout."""
    try:
        path = checkout_path(turn.chat_session_id, vm_path)
    except SandboxPathError:
        return None
    checkout = checkout_at(turn, path)
    return path, None if checkout is None else checkout.generation


def record_publish(
    turn: SandboxTurn,
    *,
    file_id: UUID,
    path: str,
    version: int,
    sha256: str,
    read_generation: int | None,
) -> bool:
    """After a publish saved the sandbox file at `path` as `version` of a new
    file, record it as a copy of that version, so a replace from it has a
    base. Only when the checkout at the path is still the one that the publish
    read before it read the bytes: a copy that landed after that read keeps
    its own checkout. False when nothing was recorded."""
    try:
        with get_session_with_current_tenant() as db_session:
            return (
                record_checkout_if_unchanged(
                    db_session,
                    chat_session_id=turn.chat_session_id,
                    file_id=file_id,
                    vm_path=path,
                    base_version=version,
                    base_sha256=sha256,
                    read_generation=read_generation,
                )
                is not None
            )
    except Exception:
        logger.warning("library_publish_record_failed file=%s", file_id, exc_info=True)
        return False


class CopySaved(BaseModel):
    """What a submit of a sandbox copy left: the card of the version that it
    saved (None: no new version), a note for the model, and the line count of
    a text version by its file ID."""

    file: PublishedFile | None = None
    note: str | None = None
    line_counts: dict[str, int] = {}


def _line_counts(
    file: ListedArtifact, saved: Saved | Merged, submitted: bytes
) -> dict[str, int]:
    """The line count of a saved text version by its file ID."""
    lines = text_line_count(
        submitted if saved.content is None else saved.content, file.mime_type
    )
    return {} if lines is None else {saved.stored_file_id: lines}


def submit_copy(
    turn: SandboxTurn,
    cancellation: CancellationSignal,
    ref: HarnessSandboxRef,
    file: ListedArtifact,
    path: str,
    *,
    named_version: int | None,
    title: str | None,
    version_reason: str | None,
    action: str,
    render_budget: RenderBudget,
    force: bool = False,
) -> CopySaved:
    """Save the sandbox file at `path` (`copy_path_of`) as the next version
    of `file`. The base is the checkout at the path. A version that the call
    names counts when the path has no checkout of this file; one older than
    the base of the checkout is refused, as the copy can hold its text. A
    saved version gets a thumbnail drawn in the VM. `force` overwrites the
    newest version with no merge."""
    session_id = turn.chat_session_id
    with artifact_errors(action):
        # The generation first, then the bytes: bytes that a new copy or a
        # write-back replaces after this read are refused (COPY_CHANGED).
        with get_session_with_current_tenant() as db_session:
            checkout = get_checkout(
                db_session, chat_session_id=session_id, vm_path=path
            )
        content = turn.sandbox.read_file(ref, path, max_bytes=MAX_CONTENT_BYTES)
    cancellation.check()
    copy_base = (
        checkout.base_version
        if checkout is not None and checkout.file_id == file.library_file_id
        else None
    )
    older = (
        not force
        and copy_base is not None
        and named_version is not None
        and named_version < copy_base
    )
    request = SubmitRequest(
        file_id=file.library_file_id,
        user_id=turn.user_id,
        chat_session_id=session_id,
        content=content,
        vm_path=path,
        checkout_generation=None if checkout is None else checkout.generation,
        base_version=None
        if force
        else named_version
        if copy_base is None or older
        else None,
        purpose=version_reason,
        title=title,
        force=force,
    )
    result = _submit(
        request,
        action,
        path,
        older_copy=OLDER_COPY.format(path=path, named=named_version, base=copy_base)
        if older
        else None,
    )
    # From here a version can be saved: a Stop must not skip the write-back.
    written = (
        None
        if isinstance(result, Stale) or result.copy_update is None
        else _write_back(turn, ref, result.copy_update, result.checkout_generation)
    )
    next_base = None if isinstance(result, Stale) else result.next_base_version
    copy_state = (
        f"{path} now holds version {next_base} with your other "
        "changes, and the newest text at each conflict. Make your change "
        "again at each conflict where it is still needed, then replace again."
        # None: the copy holds these bytes already.
        if written is not False
        else f"{path} could not be updated. Copy the file again, make your "
        "changes again, then replace from it."
    )
    copy_left = (
        ""
        if written is None
        else f" {path} now holds version {next_base}: read it "
        "before you change it again."
        if written
        else f" {path} could not be updated: copy the file again before you "
        "change it again."
    )
    described = describe_submit_result(
        result,
        SubmitWording(
            changed="after your copy",
            since="your copy",
            stale_retry="Copy the file again, make your change again in the new "
            "copy, then replace from it.",
            conflict_retry=copy_state,
            merged_tail=copy_left,
            unchanged_tail=copy_left,
        ),
    )
    result = described.result
    if isinstance(result, Unchanged):
        return CopySaved(note=described.note)
    thumbnail_file_id, unreadable = (
        _attach_renders(turn, ref, file, result, content, render_budget)
        if result.content is None
        else (None, None)
    )
    notes = [note for note in (described.note, unreadable) if note]
    return CopySaved(
        file=_published(
            file,
            result,
            size=_saved_size(result, content),
            thumbnail_file_id=thumbnail_file_id,
        ),
        note=" ".join(notes) or None,
        line_counts=_line_counts(file, result, content),
    )


def _read_source(source: ListedArtifact) -> bytes:
    """The bytes of `source`, with the size cap of a submit checked on the
    stored file before the read and on the bytes read."""
    too_large = tool_error(
        f"Nothing changed: the file is larger than {MAX_CONTENT_BYTES >> 20} MiB"
    )
    file_store = get_default_file_store()
    size = file_store.get_file_size(source.file_id)
    if size is not None and size > MAX_CONTENT_BYTES:
        raise too_large
    with file_store.read_file(source.file_id, mode="b") as stored:
        content = stored.read(MAX_CONTENT_BYTES + 1)
    if len(content) > MAX_CONTENT_BYTES:
        raise too_large
    return content


def copy_version_through_submit(
    user_id: UUID,
    chat_session_id: UUID,
    file: ListedArtifact,
    source: ListedArtifact,
    *,
    operation: Literal["restore_version", "update"],
    version_reason: str | None,
    restored_from_version: int | None,
    expected_current_version: int | None,
) -> ManageResult:
    """Save the bytes of `source` as the next version of `file`, with no
    sandbox copy. The base is the newest version that the lookup of `file`
    saw, so a save that lands during the call is merged, not overwritten; with
    `expected_current_version`, it raises ArtifactVersionConflict. A restore
    also takes the title of `source`. An unmerged version also gets the
    renders of `source`."""
    restores = operation == "restore_version"
    with artifact_errors(f"The {operation}"):
        content = _read_source(source)
    result = _submit(
        SubmitRequest(
            file_id=file.library_file_id,
            user_id=user_id,
            chat_session_id=chat_session_id,
            content=content,
            base_version=file.latest_version_number or file.version_number,
            purpose=version_reason,
            title=source.title if restores else None,
            clear_title=restores and source.title is None,
            restored_from_version=restored_from_version,
            expected_newest_version=expected_current_version,
        ),
        f"The {operation}",
        None,
    )
    described = describe_submit_result(
        result,
        SubmitWording(
            changed="during this call",
            stale_retry="Read the newest version, then try again.",
            yours="this change",
        ),
    )
    result = described.result
    if isinstance(result, Unchanged):
        return ManageResult(
            operation=operation,
            ok=True,
            library_file_id=file.library_file_id,
            version_number=result.newest_version,
            file_name=file.file_name,
            url=artifact_url(file.library_file_id, result.newest_version),
            note=described.note,
        )
    if result.content is None:
        try:
            copy_chat_artifact_renders(
                source_stored_file_id=source.file_id,
                artifact_id=file.library_file_id,
                version=result.version,
                stored_file_id=result.stored_file_id,
                name=file.file_name,
            )
        except Exception:
            logger.warning(
                "library_copy_renders_failed file=%s",
                file.library_file_id,
                exc_info=True,
            )
    return ManageResult(
        operation=operation,
        ok=True,
        library_file_id=file.library_file_id,
        file_id=result.stored_file_id,
        version_number=result.version,
        file_name=file.file_name,
        url=artifact_url(file.library_file_id, result.version),
        version_reason=version_reason,
        note=described.note,
    )


def _rejected_text(rejected: EditRejected, edits: int, version: int) -> str:
    where = (
        ""
        if rejected.edit_index is None
        else f"edit {rejected.edit_index + 1} of {edits}: "
    )
    text = f"Nothing changed: {where}{rejected.message}"
    if rejected.matches:
        text += "\nPlaces:\n" + "\n".join(f"- {match}" for match in rejected.matches)
    if rejected.code is EditRejection.NOT_FOUND:
        text += (
            f"\nThe edits apply to version {version}. Copy old_text from that "
            "version exactly, or read the file again and name the version "
            "that you read."
        )
    return _clip(text)


def edit_through_submit(
    user_id: UUID,
    chat_session_id: UUID,
    file: ListedArtifact,
    edits: list[LibraryTextEdit],
    *,
    purpose: str | None,
) -> ToolResult:
    """`library_edit`: apply `edits` to `file`, the version that the model
    read, and save the result through the submit function with that version as
    the base. Only a format that merges (Markdown, plain text) takes edits."""
    file_format = format_for(file.file_name, file.mime_type)
    if not file_format.mergeable:
        raise tool_error(EDIT_TEXT_ONLY.format(name=file.file_name))
    base = file.version_number
    with artifact_errors("The edit"):
        content = _read_source(file)
    try:
        content = file_format.apply_edits(
            content,
            [
                AppendEdit(text=edit.new_text)
                if edit.old_text is None
                else QuoteEdit(old=edit.old_text, new=edit.new_text)
                for edit in edits
            ],
        )
    except EditRejected as rejected:
        raise tool_error(_rejected_text(rejected, len(edits), base)) from None
    except (InvalidContent, UnsupportedContent) as invalid:
        raise tool_error(f"Nothing changed: {invalid.reason}") from None
    return save_text_through_submit(
        user_id, chat_session_id, file, content, purpose=purpose, action="The edit"
    )


def save_text_through_submit(
    user_id: UUID,
    chat_session_id: UUID,
    file: ListedArtifact,
    content: bytes,
    *,
    purpose: str | None,
    action: str,
) -> ToolResult:
    """Save `content` as a new version of `file` through the submit function,
    with the version that the model read as the base. A save that landed after
    that version is merged, or the result gives the conflicts."""
    base = file.version_number
    result = _submit(
        SubmitRequest(
            file_id=file.library_file_id,
            user_id=user_id,
            chat_session_id=chat_session_id,
            content=content,
            base_version=base,
            purpose=purpose,
        ),
        action,
        None,
    )
    described = describe_submit_result(
        result,
        SubmitWording(
            changed=f"after version {base}",
            since=f"version {base}",
            stale_retry=f"Read version {result.newest_version}, then make your "
            "edits again on it.",
            conflict_retry=None
            if isinstance(result, Stale)
            else f"Read version {result.next_base_version}, then make your edits "
            "again where they are still needed.",
            merged_tail=" Read it before you change the file again.",
        ),
    )
    result = described.result
    if isinstance(result, Unchanged):
        # With no content, the newest version is the text that the model wrote.
        if result.content is None:
            note_chat_files(
                chat_session_id, [(file.library_file_id, result.newest_version)]
            )
        return published_result([], described.note)
    # The model has not seen a merged version, so its next save keeps base.
    note_chat_files(
        chat_session_id,
        [
            (
                file.library_file_id,
                base if isinstance(result, Merged) else result.version,
            )
        ],
    )
    published = _published(
        file,
        result,
        size=_saved_size(result, content),
        thumbnail_file_id=None,
    )
    return published_result(
        [published], described.note, _line_counts(file, result, content)
    )
