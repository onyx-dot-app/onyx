"""The models of the submit function of co-editing (`submit.py`)."""

import hashlib
from enum import Enum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from onyx.db.library_on_behalf import TITLE_MAX_CHARS
from onyx.library.collab.formats.base import CappedChanges, UnitConflict
from onyx.utils.postgres_sanitization import sanitize_string

COPY_CHANGED_MESSAGE = "The copy changed. Copy the file again."
NO_CHAT_MESSAGE = "The chat of this save is not available."

# How the submit found the version that the writer started from.
BaseSource = Literal["checkout", "explicit", "forced"]


class SubmitRefusal(str, Enum):
    NO_ACCESS = "no_access"
    NOT_FOUND = "not_found"
    # The chat is not a root chat of the user, or it is deleted.
    NO_CHAT = "no_chat"
    TOO_LARGE = "too_large"
    INVALID_CONTENT = "invalid_content"
    BAD_PATH = "bad_path"
    # The submit names no base and the path has no checkout: copy the file first.
    NO_BASE = "no_base"
    # A submit or a copy (also of a different file) made the path pending, and
    # no confirm or record came. Nobody knows what the copy holds: copy the file again.
    COPY_NOT_CONFIRMED = "copy_not_confirmed"
    # The checkout at the path is not the one that the caller read before it
    # read the copy (`SubmitRequest.checkout_generation`), or the base that the
    # submit names is not the base of that checkout.
    COPY_CHANGED = "copy_changed"


class SubmitRefused(Exception):
    """The submit wrote nothing. `message` is for a model: it names no user."""

    def __init__(self, code: SubmitRefusal, message: str) -> None:
        super().__init__(code, message)
        self.code = code
        self.message = message

    def __str__(self) -> str:
        return self.message


class SubmitTarget(BaseModel):
    """The file of a submit and its newest available version."""

    model_config = ConfigDict(frozen=True)

    name: str
    mime_type: str
    newest_version: int
    newest_stored_file_id: str
    title: str | None


class SubmitBase(BaseModel):
    """The version that the writer started from."""

    model_config = ConfigDict(frozen=True)

    source: BaseSource
    version: int
    # None: the version is not available.
    stored_file_id: str | None


class SubmitCopy(BaseModel):
    """The checkout row at the path of a submit, as the submit read it."""

    model_config = ConfigDict(frozen=True)

    # From `library_checkouts.checkout_path`.
    stored_path: str
    # None: the path had no row.
    generation: int | None
    # False only for a forced save that names no generation: a row that a
    # new copy replaced during the save stays as it is.
    refuse_changed: bool


def content_sha256(content: bytes) -> str:
    """The hex SHA-256 that a checkout records for the bytes of a copy."""
    return hashlib.sha256(content).hexdigest()


class SubmitRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    file_id: UUID
    # The user that Onyx acts for. The save checks that this user owns the file.
    user_id: UUID
    # The root chat of that user, which owns the sandbox.
    chat_session_id: UUID
    # The writer's full new file.
    content: bytes
    # The sandbox path of the writer's copy, when there is one. With no path,
    # the submit reads and writes no checkout, and `base_version` is the base.
    vm_path: str | None = None
    # With `vm_path`: the generation of the checkout at the path, which the
    # caller read BEFORE it read the bytes of the copy (`record_checkout`,
    # `confirm_write_back` or the last result give it). None: the path has
    # no checkout. A different value is refused (`COPY_CHANGED`): the copy
    # changed after the caller read it.
    checkout_generation: int | None = None
    # The version that the writer started from. With a checkout of the file
    # at `vm_path`, it must be the base of that checkout, or None.
    base_version: int | None = None
    purpose: str | None = None
    # Overwrite the newest version with no merge. The caller got the approval.
    # It reads no base from a checkout, but a `checkout_generation` that it
    # names must be right. A forced submit from a copy names the generation:
    # with none, it can save bytes that a new copy replaced.
    force: bool = False
    # None, or a text with no character to show, keeps the title of the newest
    # version. Clipped to TITLE_MAX_CHARS.
    title: str | None = None
    # The new version has no title: a restore of a version with none. Not with
    # `title`.
    clear_title: bool = False
    # Save only over this version: `submit` raises ArtifactVersionConflict when
    # the newest version is a different one. None: merge over a newer version.
    expected_newest_version: int | None = None
    # The version that a restore copies: the saved version records it.
    restored_from_version: int | None = None

    @field_validator("title")
    @classmethod
    def _storable_clipped_title(cls, title: str | None) -> str | None:
        if title is None:
            return None
        return sanitize_string(title).strip()[:TITLE_MAX_CHARS].rstrip() or None


class CopyUpdate(BaseModel):
    """New bytes for the sandbox copy of the writer. Not serialized: it holds
    bytes.

    The server keeps the state: from this result on, the checkout of the copy
    is pending, and a submit of the copy is refused (`COPY_NOT_CONFIRMED`)
    until `confirm_write_back` succeeds. The caller does these steps in order:
    1. Hash the file at `vm_path`. If the hash is not `submitted_sha256`, the
       copy changed after the submit read it: write nothing.
    2. Write `content` to the file.
    3. Read the file back and take the SHA-256 of its bytes.
    4. Call `confirm_write_back` with that hash. It gives the new generation
       of the checkout, which the next submit of the copy names.
    `write_back_under_lock` does steps 1 to 4 under the checkout's lock, so
    a new copy to the path cannot write between step 1 and step 2.
    While the checkout is pending, a confirm that failed (None, or an error
    on the way) can be sent again with the same hash. When a step fails and
    the copy does not hold `content`, tell the agent to copy the file again:
    a new copy is the one way out of the pending state. A new copy replaces
    the file in the sandbox, so the agent makes its unsaved edits again.

    The order for a new copy: call `mark_copy_in_flight`, write the bytes to
    the sandbox copy, then call `record_marked_copy` with the generation of
    the mark; if the write fails, do not record, and the path stays pending.
    The generation rule for each submit of a copy: read the generation of the
    checkout first, then the bytes of the copy. Bytes that a write-back
    or a new copy replaced after that read are then refused (`COPY_CHANGED`).
    """

    model_config = ConfigDict(frozen=True)

    # Relative to the sandbox working directory of the chat, normalized.
    vm_path: str
    # The hash of the content of the submit: what the copy holds now.
    submitted_sha256: str
    content: bytes
    # The hash of `content`.
    expected_sha256: str


class _Result(BaseModel):
    """Not serialized: a result can hold bytes."""

    model_config = ConfigDict(frozen=True)

    format_name: str
    # The newest available version that the submit knows: the new version of
    # a save, else the version that the submit compared the content with; for
    # `busy`, the version that won the last version check.
    newest_version: int
    # The version that the writer started from.
    base_version: int
    base_source: BaseSource


class _Continued(_Result):
    """A result after which the writer can go on.

    The next base rule, for a writer with no sandbox copy (no `vm_path`):
    `next_base_version` is the `base_version` of the next submit only for a
    writer that goes on from `content` (None: from the bytes that it
    submitted). A writer that keeps different bytes and names
    `next_base_version` removes the text of other writers. A writer with a
    sandbox copy does not use this rule: its checkout holds the base, and
    `copy_update` holds `content` for the copy.
    """

    next_base_version: int
    content: bytes | None
    # None: the copy needs no write, or the submit named no copy, or a new
    # copy replaced the copy during a forced save.
    copy_update: CopyUpdate | None
    # The generation of the checkout after this submit, for the next submit
    # of the copy. None: the submit changed no checkout.
    checkout_generation: int | None


class Saved(_Continued):
    """The content is the new version. It has the tag of the chat. With a
    `vm_path`, the checkout of the copy has the new version as its base;
    with none, no checkout changed."""

    status: Literal["saved"] = "saved"
    version: int
    # The file store id of the bytes of the version.
    stored_file_id: str
    # What the version changed in the version before it.
    changes: CappedChanges


class Merged(_Continued):
    """The merge of the content over a newer version is the new version
    (`content`). It has no chat tag."""

    status: Literal["merged"] = "merged"
    version: int
    stored_file_id: str
    merged_over_version: int
    # What the version changed in the version that it merged over.
    changes: CappedChanges


class Unchanged(_Continued):
    """The result is the newest version and its title, so no version was written.
    `content` is the newest version when the writer submitted other bytes."""

    status: Literal["unchanged"] = "unchanged"


class Conflict(_Continued):
    """Both sides changed the same lines. Nothing was written.

    `content` is the newest version with each change of the writer that is
    not in a conflict. It has each line of the newest version that the writer
    did not remove outside the conflicts, and no line more times than the two
    sides give. The writer makes its change again at each conflict
    (`UnitConflict.yours` is its text; the key addresses the lines in
    `content`), then submits again. A writer that submits `content` as it is
    removes no text of a different writer.
    """

    status: Literal["conflict"] = "conflict"
    # Each conflict, in full.
    conflicts: tuple[UnitConflict, ...]


class Stale(_Result):
    """The content cannot merge over the newest version: the format does not
    merge, the base is not available, the conflicts are more than a result
    can give in full, or the merge is not one that the format trusts. Nothing
    was written, and the checkout keeps its base: the writer copies the
    newest version and makes its change again."""

    status: Literal["stale"] = "stale"
    # What changed from the base to the newest version. None: the base is
    # not available.
    changes_since_base: CappedChanges | None
    reason: str | None


class Busy(_Result):
    """Other writers saved first, MAX_SAVE_ATTEMPTS times, or a write of the
    submit failed on a lock (a deadlock or a serialization failure). A lock
    failure gives `busy` at once, on the first attempt. Nothing was written."""

    status: Literal["busy"] = "busy"


SubmitResult = Annotated[
    Saved | Merged | Conflict | Stale | Unchanged | Busy,
    Field(discriminator="status"),
]
