"""The submit function of co-editing: the one place where an agent's changed
copy of a Library file becomes a new version.

It merges the copy over the newest version and saves with an optimistic
version check. It does not read or write the sandbox. The checkout of the
copy is state of the server (`onyx/db/library_checkouts.py`): a save moves it
in the transaction of the version, and a result that tells the caller to
write new bytes to the copy makes it pending until `confirm_write_back`. A
submit is bound to the generation of the checkout that its caller read.
The models are in `submit_models.py`, the checks that read the database in
`submit_checks.py`.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TypedDict
from uuid import UUID

from sqlalchemy.exc import OperationalError

from onyx.db.chat import is_live_chat_of_user, save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import LibraryChangeStatus
from onyx.db.library_changes import NewFileChange
from onyx.db.library_checkouts import (
    CheckoutChanged,
    checkout_path,
    confirm_checkout_write,
    get_checkout,
    lock_checkout_at_generation,
    move_checkout_after_submit,
)
from onyx.db.library_on_behalf import (
    MAX_CONTENT_BYTES,
    CopyOfSave,
    OnBehalfSave,
    OnBehalfSaved,
    SaveChatGone,
)
from onyx.db.library_versions import newest_version_number
from onyx.db.utils import is_lock_failure
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.utils import chat_output_file_type
from onyx.indexing.chat_artifact_index import send_chat_artifact_index_tasks
from onyx.library.collab.formats.base import (
    CappedChanges,
    FileFormat,
    FormatConflicted,
    InvalidContent,
    UnsupportedContent,
    cap_changes,
)
from onyx.library.collab.formats.registry import format_for
from onyx.library.collab.submit_checks import (
    access_refusal,
    load_submit_target,
    pick_submit_base,
)
from onyx.library.collab.submit_models import (
    COPY_CHANGED_MESSAGE,
    NO_CHAT_MESSAGE,
    BaseSource,
    Busy,
    Conflict,
    CopyUpdate,
    Merged,
    Saved,
    Stale,
    SubmitBase,
    SubmitCopy,
    SubmitRefusal,
    SubmitRefused,
    SubmitRequest,
    SubmitResult,
    SubmitTarget,
    Unchanged,
    content_sha256,
)
from onyx.server.features.sandbox.harness_base import SandboxPathError
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactById,
    ArtifactNotFound,
    ArtifactVersionConflict,
    KeptTitle,
)

# Saves that one submit tries before it gives the status `busy`. From a
# measurement on one developer machine: 5 writers that save one file with no
# pause got `busy` for about 8% of 1080 submits at 10. The rate depends on
# the load: an earlier run on the same machine gave 22% at 3, 6% at 8 and 4%
# at 10.
MAX_SAVE_ATTEMPTS = 10


class _LockFailure(Exception):
    pass


@contextmanager
def _lock_failure_is_busy() -> Iterator[None]:
    """A lock failure in a write of the submit rolled the write back. The
    submit then gives `busy`, not the database error."""
    try:
        yield
    except OperationalError as failed:
        if is_lock_failure(failed):
            raise _LockFailure() from failed
        raise


def _read_version(stored_file_id: str) -> bytes:
    return get_default_file_store().read_file(stored_file_id).read()


def _load_target(request: SubmitRequest) -> SubmitTarget:
    with get_session_with_current_tenant() as db_session:
        return load_submit_target(
            db_session,
            file_id=request.file_id,
            user_id=request.user_id,
            chat_session_id=request.chat_session_id,
        )


def _changes(file_format: FileFormat, old: bytes, new: bytes) -> CappedChanges:
    """The change list, or none when a stored version is not valid."""
    try:
        return file_format.changes(old, new)
    except InvalidContent:
        return cap_changes([])


class _CommonFields(TypedDict):
    format_name: str
    newest_version: int
    base_version: int
    base_source: BaseSource


class _Attempt:
    """One newest version and what the request makes of it."""

    def __init__(
        self,
        request: SubmitRequest,
        copy: SubmitCopy | None,
        target: SubmitTarget,
        base: SubmitBase,
        file_format: FileFormat,
    ) -> None:
        self.request = request
        self.copy = copy
        self.target = target
        self.base = base
        self.file_format = file_format

    def common(self, newest_version: int | None = None) -> _CommonFields:
        """The fields of each result. The default newest version is the target's."""
        return _CommonFields(
            format_name=self.file_format.name,
            newest_version=self.target.newest_version
            if newest_version is None
            else newest_version,
            base_version=self.base.version,
            base_source=self.base.source,
        )

    def copy_of_save(self, new_content: bytes) -> CopyOfSave | None:
        if self.copy is None:
            return None
        return CopyOfSave(
            stored_path=self.copy.stored_path,
            read_generation=self.copy.generation,
            refuse_changed=self.copy.refuse_changed,
            base_version=self.base.version,
            submitted_sha256=content_sha256(self.request.content),
            new_sha256=content_sha256(new_content),
        )

    def copy_update(self, new_content: bytes) -> CopyUpdate | None:
        """The update for the caller, when the copy needs a write. The caller
        asks only after the checkout became pending for these bytes."""
        if self.copy is None or new_content == self.request.content:
            return None
        return CopyUpdate(
            vm_path=self.copy.stored_path,
            submitted_sha256=content_sha256(self.request.content),
            content=new_content,
            expected_sha256=content_sha256(new_content),
        )

    def move_checkout(self, new_content: bytes) -> tuple[CopyUpdate | None, int | None]:
        """For a result that saves nothing: make the checkout say that the
        copy must hold `new_content`, the newest version or a copy of it.
        Gives the update for the copy and the new generation."""
        copy = self.copy_of_save(new_content)
        if copy is None:
            return None, None
        with _lock_failure_is_busy(), get_session_with_current_tenant() as db_session:
            try:
                moved = move_checkout_after_submit(
                    db_session,
                    chat_session_id=self.request.chat_session_id,
                    file_id=self.request.file_id,
                    copy=copy,
                    new_base_version=self.target.newest_version,
                )
            except CheckoutChanged:
                raise SubmitRefused(
                    SubmitRefusal.COPY_CHANGED, COPY_CHANGED_MESSAGE
                ) from None
            db_session.commit()
        if moved is None:
            return None, None
        return self.copy_update(new_content), moved

    def stale(
        self, reason: str | None, since_base: tuple[bytes, bytes] | None = None
    ) -> Stale:
        return Stale(
            **self.common(),
            changes_since_base=None
            if since_base is None
            else _changes(self.file_format, *since_base),
            reason=reason,
        )

    def decide(
        self, base_bytes: bytes | None, newest_bytes: bytes
    ) -> bytes | FormatConflicted | Stale:
        """The bytes that the content gives over the newest version, the
        conflicts, or the result when the content cannot merge."""
        if base_bytes is None:
            return self.stale(
                f"Version {self.base.version}, which the copy came from, is not "
                "available."
            )
        if self.base.version == self.target.newest_version:
            # No other writer saved: no merge, also for a format that cannot merge.
            return self.request.content
        try:
            merge = self.file_format.merge(
                base_bytes, newest_bytes, self.request.content
            )
            if not isinstance(merge, FormatConflicted):
                if merge.content != self.request.content:
                    # A stored version can be bad (an upload), and the next
                    # submit of a copy that gets it is refused.
                    self.file_format.validate(merge.content)
                return merge.content
        except (InvalidContent, UnsupportedContent) as bad_version:
            return self.stale(bad_version.reason, (base_bytes, newest_bytes))
        if merge.reason is not None or merge.rebased is None:
            return self.stale(merge.reason, (base_bytes, newest_bytes))
        if merge.incomplete:
            # The writer cannot make each change again from a list that
            # leaves conflicts or text out.
            return self.stale(
                f"The file has {merge.total} conflicts with the newest "
                "version, or the conflicts are too long to show.",
                (base_bytes, newest_bytes),
            )
        return merge

    def not_saved(self, outcome: bytes | FormatConflicted) -> Conflict | Unchanged:
        """The result for conflicts, or for bytes that are the newest version."""
        newest = self.target.newest_version
        if isinstance(outcome, FormatConflicted):
            rebased = outcome.rebased
            if rebased is None:
                raise RuntimeError("Bug: a conflict to give back has no rebased copy")
            copy_update, generation = self.move_checkout(rebased)
            return Conflict(
                **self.common(),
                conflicts=outcome.conflicts,
                next_base_version=newest,
                content=rebased,
                copy_update=copy_update,
                checkout_generation=generation,
            )
        copy_update, generation = self.move_checkout(outcome)
        return Unchanged(
            **self.common(),
            next_base_version=newest,
            content=None if outcome == self.request.content else outcome,
            copy_update=copy_update,
            checkout_generation=generation,
        )

    def save(self, newest_bytes: bytes, to_save: bytes) -> Saved | Merged | None:
        """Save `to_save` as the version after the newest one. None: a different
        writer saved first."""
        request = self.request
        newest = self.target.newest_version
        merged = self.base.version != newest
        change = NewFileChange(
            base_version=self.base.version,
            merged_over_version=newest if merged else None,
            status=LibraryChangeStatus.MERGED if merged else LibraryChangeStatus.SAVED,
            format_name=self.file_format.name,
            purpose=request.purpose,
            changes=_changes(self.file_format, newest_bytes, to_save),
        )
        try:
            saved = save_chat_artifact(
                to_save,
                name=self.target.name,
                mime_type=chat_output_file_type(
                    self.target.name, self.target.mime_type
                ),
                title=None
                if request.clear_title
                else KeptTitle.NEWEST
                if request.title is None
                else request.title,
                thumbnail=None,
                preview_pdf=None,
                target=ArtifactById(artifact_id=request.file_id),
                expected_version=newest,
                version_reason=change.purpose,
                restored_from_version=request.restored_from_version,
                on_behalf=OnBehalfSave(
                    user_id=request.user_id,
                    chat_session_id=request.chat_session_id,
                    # A merged version has text that this chat did not start
                    # from, which the readers of the chat must not get.
                    tag_version_with_chat=not merged,
                    change=change,
                    copy_of_save=self.copy_of_save(to_save),
                ),
            )
        except ArtifactVersionConflict:
            return None
        except CheckoutChanged:
            raise SubmitRefused(
                SubmitRefusal.COPY_CHANGED, COPY_CHANGED_MESSAGE
            ) from None
        except OnyxError as refused:
            raise access_refusal(refused) from None
        except ArtifactNotFound:
            raise SubmitRefused(
                SubmitRefusal.NOT_FOUND, "The file does not exist."
            ) from None
        except SaveChatGone:
            raise SubmitRefused(SubmitRefusal.NO_CHAT, NO_CHAT_MESSAGE) from None
        if saved.version is None or not isinstance(saved, OnBehalfSaved):
            raise RuntimeError("Bug: a save by file ID for a user gives a version")
        send_chat_artifact_index_tasks([request.file_id])
        common = self.common(newest_version=saved.version)
        # None: no copy, or a forced save that names no generation and a new
        # copy that replaced the checkout during the save, which stays as it is.
        generation = saved.checkout_generation
        copy_update = None if generation is None else self.copy_update(to_save)
        if merged:
            return Merged(
                **common,
                version=saved.version,
                stored_file_id=saved.file_id,
                merged_over_version=newest,
                changes=change.changes,
                next_base_version=saved.version,
                content=None if to_save == request.content else to_save,
                copy_update=copy_update,
                checkout_generation=generation,
            )
        return Saved(
            **common,
            version=saved.version,
            stored_file_id=saved.file_id,
            changes=change.changes,
            next_base_version=saved.version,
            content=None,
            copy_update=copy_update,
            checkout_generation=generation,
        )

    def changes_title(self) -> bool:
        request = self.request
        if not request.clear_title and request.title is None:
            return False
        return request.title != self.target.title

    def is_still_newest(self) -> bool:
        """A cheap check before the upload of a save. Raises COPY_CHANGED when the
        checkout changed after the submit read it."""
        with get_session_with_current_tenant() as db_session:
            if self.copy is not None and self.copy.refuse_changed:
                checkout = get_checkout(
                    db_session,
                    chat_session_id=self.request.chat_session_id,
                    vm_path=self.copy.stored_path,
                )
                current = None if checkout is None else checkout.generation
                if current != self.copy.generation:
                    raise SubmitRefused(
                        SubmitRefusal.COPY_CHANGED, COPY_CHANGED_MESSAGE
                    )
            return (
                newest_version_number(db_session, self.request.file_id)
                == self.target.newest_version
            )

    def finish(
        self, base_bytes: bytes | None, newest_bytes: bytes
    ) -> SubmitResult | None:
        """The result of this attempt. None: a different writer saved first."""
        decision = self.decide(base_bytes, newest_bytes)
        try:
            if not isinstance(decision, bytes) or (
                decision == newest_bytes and not self.changes_title()
            ):
                # The result holds text of the file and no save checked the
                # owner: a file that is gone during the call gives no text.
                _load_target(self.request)
                if isinstance(decision, Stale):
                    return decision
                return self.not_saved(decision)
            # A cheap read first: a save that loses the version check has
            # uploaded the content for nothing.
            with _lock_failure_is_busy():
                if not self.is_still_newest():
                    return None
                return self.save(newest_bytes, decision)
        except _LockFailure:
            return self.busy()

    def busy(self) -> Busy:
        with get_session_with_current_tenant() as db_session:
            current = newest_version_number(db_session, self.request.file_id)
        return Busy(**self.common(newest_version=current))


def _copy_path(request: SubmitRequest) -> str | None:
    if request.vm_path is None:
        return None
    try:
        return checkout_path(request.chat_session_id, request.vm_path)
    except SandboxPathError as bad_path:
        raise SubmitRefused(SubmitRefusal.BAD_PATH, str(bad_path)) from None


def submit(
    request: SubmitRequest,
    *,
    _test_hook_before_decision: Callable[[], None] | None = None,
) -> SubmitResult:
    """Make the writer's content the next version of the file, merged over
    the versions that other writers saved after the writer's base.

    With `vm_path`, the base is the checkout at the path, else `base_version`,
    and `checkout_generation` must be the generation of that checkout. With
    no path, the base is `base_version`. `force` takes the newest version and
    merges nothing. Opens its own sessions, and the save commits. When the
    result has a `copy_update`, the caller follows `CopyUpdate`. A caller
    with no copy follows the next base rule of the result.

    Raises SubmitRefused, with nothing written, when the
    writer or the content is refused, the base is not known (NO_BASE), the
    checkout is pending (COPY_NOT_CONFIRMED), or the copy changed after its
    caller read it (COPY_CHANGED). Other errors (a file store or a database
    that fails) also escape; a deadlock or a serialization failure gives
    `busy`. Raises ArtifactVersionConflict, with nothing written, when the
    newest version is not `expected_newest_version`.

    `_test_hook_before_decision` is a test seam: it runs in each attempt
    after the versions are read, before the merge and the save, where a test
    makes a different writer save or deletes the file.
    """
    if len(request.content) > MAX_CONTENT_BYTES:
        raise SubmitRefused(
            SubmitRefusal.TOO_LARGE,
            f"The file is larger than {MAX_CONTENT_BYTES >> 20} MiB.",
        )
    copy_path = _copy_path(request)
    with get_session_with_current_tenant() as db_session:
        target = load_submit_target(
            db_session,
            file_id=request.file_id,
            user_id=request.user_id,
            chat_session_id=request.chat_session_id,
        )
        base, copy = pick_submit_base(
            db_session,
            file_id=request.file_id,
            chat_session_id=request.chat_session_id,
            copy_path=copy_path,
            checkout_generation=request.checkout_generation,
            base_version=request.base_version,
            force=request.force,
            target=target,
        )
    validated: FileFormat | None = None
    # A version never changes, so one read of the base serves each attempt.
    base_bytes: bytes | None = None
    base_is_read = False
    for attempt_number in range(MAX_SAVE_ATTEMPTS):
        if attempt_number:
            target = _load_target(request)
        if request.expected_newest_version not in (None, target.newest_version):
            raise ArtifactVersionConflict(target.newest_version)
        # Each attempt: a rename between two attempts can change the format.
        file_format = format_for(target.name, target.mime_type)
        if file_format is not validated:
            _validate(file_format, request.content)
            validated = file_format
        newest_bytes = _read_version(target.newest_stored_file_id)
        if request.force:
            # Overwrite what is the newest version now. The version check
            # still holds, so a save that lands in between is not lost unseen.
            base = SubmitBase(
                source="forced",
                version=target.newest_version,
                stored_file_id=target.newest_stored_file_id,
            )
            base_bytes = newest_bytes
        elif not base_is_read:
            base_bytes = _read_base(base, target, newest_bytes)
            base_is_read = True
        if _test_hook_before_decision is not None:
            _test_hook_before_decision()

        attempt = _Attempt(request, copy, target, base, file_format)
        result = attempt.finish(base_bytes, newest_bytes)
        if result is not None:
            return result
    return attempt.busy()


def _validate(file_format: FileFormat, content: bytes) -> None:
    try:
        file_format.validate(content)
    except (InvalidContent, UnsupportedContent) as invalid:
        raise SubmitRefused(SubmitRefusal.INVALID_CONTENT, invalid.reason) from None


def _read_base(
    base: SubmitBase, target: SubmitTarget, newest_bytes: bytes
) -> bytes | None:
    """None: the base version has no stored file."""
    if base.stored_file_id == target.newest_stored_file_id:
        return newest_bytes
    if base.stored_file_id is None:
        return None
    return _read_version(base.stored_file_id)


def confirm_write_back(
    *, chat_session_id: UUID, user_id: UUID, vm_path: str, written_sha256: str
) -> int | None:
    """Tell the server that the copy at `vm_path` holds the bytes of a
    `CopyUpdate`. `written_sha256` is the SHA-256 of the file as the caller
    read it back from the sandbox.

    The new generation of the checkout: it was pending for these bytes, and
    it now has the base that the submit gave. The next submit of the copy
    names this generation. None, with no change: the checkout is not
    pending, the hash is a different one, the path is bad, the chat is not a
    live root chat of the user. While the checkout is
    pending, the caller can send the confirm again; else the agent copies
    the file again. Commits."""
    with get_session_with_current_tenant() as db_session:
        if not is_live_chat_of_user(
            db_session, chat_session_id=chat_session_id, user_id=user_id
        ):
            return None
        try:
            confirmed = confirm_checkout_write(
                db_session,
                chat_session_id=chat_session_id,
                vm_path=vm_path,
                written_sha256=written_sha256,
            )
        except SandboxPathError:
            return None
        db_session.commit()
    return confirmed


def write_back_under_lock(
    *,
    chat_session_id: UUID,
    user_id: UUID,
    vm_path: str,
    pending_generation: int,
    write: Callable[[], str | None],
) -> int | None:
    """The steps of `CopyUpdate` in one transaction: lock the checkout at
    `vm_path`, and only when it still has `pending_generation` (the
    generation of the result) call `write`, then confirm the hash that it
    gives. `write` does steps 1 to 3 and gives the hash it read back, or
    None when it wrote nothing. A copy that marks the path waits for the
    lock, so it cannot write between the check of step 1 and the write.

    The new generation of the checkout, as `confirm_write_back`. None, with
    no change: the checkout changed after the submit, `write` wrote nothing,
    or the confirm refused the hash. Commits."""
    with get_session_with_current_tenant() as db_session:
        if not is_live_chat_of_user(
            db_session, chat_session_id=chat_session_id, user_id=user_id
        ):
            return None
        try:
            held = lock_checkout_at_generation(
                db_session,
                chat_session_id=chat_session_id,
                vm_path=vm_path,
                generation=pending_generation,
            )
        except SandboxPathError:
            return None
        written = write() if held else None
        if written is None:
            db_session.rollback()
            return None
        confirmed = confirm_checkout_write(
            db_session,
            chat_session_id=chat_session_id,
            vm_path=vm_path,
            written_sha256=written,
        )
        db_session.commit()
    return confirmed
