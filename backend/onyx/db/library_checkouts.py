"""The checkout store of co-editing: which version of a Library file a chat
copied to which sandbox path, the base of that chat's next save.

A pending checkout (a write to the copy is not confirmed) is not a base:
nobody knows which bytes the copy holds. Each write of a row gives it a new
`generation`; a submit names the one its caller read before the bytes, so a
submit of bytes that a new copy or a write-back replaced is refused.

Lock order: the file row (`chat_artifact`), then the checkout row, as a
save holds the file row (`_lock_file`)."""

import re
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Row, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from onyx.db.models import LIBRARY_CHECKOUT_GENERATION, ChatArtifact, LibraryCheckout
from onyx.server.features.sandbox.harness_base import (
    SandboxPathError,
    onyx_vm_path,
    session_relative_path,
)
from onyx.utils.postgres_sanitization import sanitize_string

# The path is in a unique index, and a btree key fails above about 2,700 bytes.
MAX_CHECKOUT_PATH_BYTES = 1024

_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


class Checkout(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)

    chat_session_id: UUID
    file_id: UUID
    # From `checkout_path`.
    vm_path: str
    base_version: int
    base_sha256: str
    # Both set, or both None.
    pending_base_version: int | None = None
    pending_sha256: str | None = None
    generation: int
    updated_at: datetime

    @property
    def is_pending(self) -> bool:
        return self.pending_sha256 is not None


_CHECKOUT_COLUMNS = (
    LibraryCheckout.chat_session_id,
    LibraryCheckout.file_id,
    LibraryCheckout.vm_path,
    LibraryCheckout.base_version,
    LibraryCheckout.base_sha256,
    LibraryCheckout.pending_base_version,
    LibraryCheckout.pending_sha256,
    LibraryCheckout.generation,
    LibraryCheckout.updated_at,
)


class CheckoutChanged(Exception):
    """The checkout at the path is not the one that the submit read: a new
    copy or a write-back replaced the copy after its caller read it."""


def _lock_file(db_session: Session, file_id: UUID) -> None:
    """Take the lock that the foreign key of a checkout row takes on its file,
    before the checkout row. A save holds the file row and then locks the
    checkout row; this order keeps a writer here from a deadlock with it.
    The file that a row stops naming needs no lock."""
    db_session.execute(
        select(ChatArtifact.id)
        .where(ChatArtifact.id == file_id)
        .with_for_update(key_share=True)
    )


def checkout_path(chat_session_id: UUID, vm_path: str) -> str:
    """The stored form of `vm_path`: relative to the working directory of the
    chat, or absolute under ONYX_VM_FILES_ROOT, which the file calls of the
    sandbox also reach. Each write and each lookup uses it, so `a.md`,
    `./a.md` and the absolute path address one row. Raises SandboxPathError
    for any other path, the working directory itself, and a path that is too
    long or has a character that Postgres cannot store."""
    relative = onyx_vm_path(vm_path) or session_relative_path(chat_session_id, vm_path)
    if not relative:
        raise SandboxPathError(f"{vm_path!r} is not a file path")
    if sanitize_string(relative) != relative:
        raise SandboxPathError("The path has a character that cannot be stored")
    if len(relative.encode()) > MAX_CHECKOUT_PATH_BYTES:
        raise SandboxPathError(
            f"The path is longer than {MAX_CHECKOUT_PATH_BYTES} bytes"
        )
    return relative


def _require_sha256(base_sha256: str) -> None:
    if _SHA256_HEX.fullmatch(base_sha256) is None:
        raise ValueError("base_sha256 must be 64 lowercase hex characters")


def record_checkout(
    db_session: Session,
    *,
    chat_session_id: UUID,
    file_id: UUID,
    vm_path: str,
    base_version: int,
    base_sha256: str,
) -> Checkout:
    """Record that the root chat has `base_version` of the file at `vm_path`,
    replacing the chat's checkout there (also of another file) and ending a
    pending state. Raises SandboxPathError for a bad path, and IntegrityError
    for an unknown chat or file.

    Call it only after the copy's bytes are written: a record before the
    write gives a generation for bytes that the copy does not hold, and a
    submit of the old bytes with it removes the changes of other writers.

    Commits, one path per transaction: holding the row of one path while
    waiting for the file of a second can deadlock with a save."""
    _require_sha256(base_sha256)
    stored_path = checkout_path(chat_session_id, vm_path)
    _lock_file(db_session, file_id)
    row = _upsert_checkout(
        db_session,
        chat_session_id=chat_session_id,
        file_id=file_id,
        stored_path=stored_path,
        base_version=base_version,
        base_sha256=base_sha256,
        replace=True,
    )
    if row is None:
        raise RuntimeError("Bug: an upsert that replaces gives its row")
    recorded = Checkout.model_validate(row)
    db_session.commit()
    return recorded


def record_marked_copy(
    db_session: Session,
    *,
    chat_session_id: UUID,
    file_id: UUID,
    vm_path: str,
    base_version: int,
    base_sha256: str,
    marked_generation: int,
) -> Checkout | None:
    """`record_checkout` for a copy whose path `mark_copy_in_flight` marked
    with `marked_generation` before the write. When the row has another
    generation, a second copy marked the path during this write, and nobody
    knows which bytes the copy holds: the row is marked pending again (no
    base), and the result is None. Commits."""
    _require_sha256(base_sha256)
    stored_path = checkout_path(chat_session_id, vm_path)
    _lock_file(db_session, file_id)
    current = db_session.execute(
        select(LibraryCheckout.generation)
        .where(
            LibraryCheckout.chat_session_id == chat_session_id,
            LibraryCheckout.vm_path == stored_path,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if current == marked_generation:
        return record_checkout(
            db_session,
            chat_session_id=chat_session_id,
            file_id=file_id,
            vm_path=vm_path,
            base_version=base_version,
            base_sha256=base_sha256,
        )
    if current is not None:
        _upsert_checkout(
            db_session,
            chat_session_id=chat_session_id,
            file_id=file_id,
            stored_path=stored_path,
            base_version=base_version,
            base_sha256=base_sha256,
            replace=True,
            pending=True,
        )
    db_session.commit()
    return None


def record_checkout_if_unchanged(
    db_session: Session,
    *,
    chat_session_id: UUID,
    file_id: UUID,
    vm_path: str,
    base_version: int,
    base_sha256: str,
    read_generation: int | None,
) -> Checkout | None:
    """`record_checkout` for bytes that the caller read from the copy and
    saved as `base_version`, only when the row at the path is still the one
    that the caller read BEFORE it read the bytes (`read_generation`; None:
    no row). None, with no change, when a new copy or a save changed the row
    after that read: the copy can then hold other bytes. None also for a
    pending row: a copy is in flight there (`mark_copy_in_flight`), or a
    write-back is not confirmed. Commits."""
    _require_sha256(base_sha256)
    stored_path = checkout_path(chat_session_id, vm_path)
    _lock_file(db_session, file_id)
    row = db_session.execute(
        select(LibraryCheckout.generation, LibraryCheckout.pending_sha256)
        .where(
            LibraryCheckout.chat_session_id == chat_session_id,
            LibraryCheckout.vm_path == stored_path,
        )
        .with_for_update()
    ).one_or_none()
    current = None if row is None else row.generation
    if current != read_generation or (row is not None and row.pending_sha256):
        db_session.rollback()
        return None
    upserted = _upsert_checkout(
        db_session,
        chat_session_id=chat_session_id,
        file_id=file_id,
        stored_path=stored_path,
        base_version=base_version,
        base_sha256=base_sha256,
        # A row that a concurrent copy inserts after the read above wins.
        replace=current is not None,
    )
    recorded = None if upserted is None else Checkout.model_validate(upserted)
    db_session.commit()
    return recorded


def _upsert_checkout(
    db_session: Session,
    *,
    chat_session_id: UUID,
    file_id: UUID,
    stored_path: str,
    base_version: int,
    base_sha256: str,
    replace: bool,
    pending: bool = False,
) -> Row[tuple[object, ...]] | None:
    """`pending`: a pending row is not a base while the copy writes."""
    base = {
        "file_id": file_id,
        "base_version": base_version,
        "base_sha256": base_sha256,
        "pending_base_version": base_version if pending else None,
        "pending_sha256": base_sha256 if pending else None,
        "generation": LIBRARY_CHECKOUT_GENERATION.next_value(),
        # Not now(), which is the same for each write of one transaction.
        "updated_at": func.clock_timestamp(),
    }
    insert = pg_insert(LibraryCheckout).values(
        chat_session_id=chat_session_id, vm_path=stored_path, **base
    )
    return db_session.execute(
        (
            insert.on_conflict_do_update(
                constraint="uq_library_checkout_chat_vm_path", set_=base
            )
            if replace
            else insert.on_conflict_do_nothing(
                constraint="uq_library_checkout_chat_vm_path"
            )
        ).returning(*_CHECKOUT_COLUMNS)
    ).one_or_none()


class MarkedCopy(BaseModel):
    """What `mark_copy_in_flight` wrote, and what it replaced."""

    generation: int
    before: Checkout | None


def mark_copy_in_flight(
    db_session: Session,
    *,
    chat_session_id: UUID,
    file_id: UUID,
    vm_path: str,
    version: int,
    sha256: str,
) -> MarkedCopy:
    """Before a copy writes `version` of the file (hash `sha256`) to
    `vm_path`: make the checkout there pending, with a new generation. Gives
    that generation and the checkout that the mark replaced, read under one
    lock. The copy's `record_checkout` ends the state; a failed write, a
    failed record or a Stop leaves it. Commits."""
    _require_sha256(sha256)
    _lock_file(db_session, file_id)
    before = db_session.execute(
        select(*_CHECKOUT_COLUMNS)
        .where(
            LibraryCheckout.chat_session_id == chat_session_id,
            LibraryCheckout.vm_path == checkout_path(chat_session_id, vm_path),
        )
        .with_for_update()
    ).one_or_none()
    row = _upsert_checkout(
        db_session,
        chat_session_id=chat_session_id,
        file_id=file_id,
        stored_path=checkout_path(chat_session_id, vm_path),
        base_version=version,
        base_sha256=sha256,
        replace=True,
        pending=True,
    )
    if row is None:
        raise RuntimeError("Bug: an upsert that replaces always returns its row")
    db_session.commit()
    return MarkedCopy(
        generation=Checkout.model_validate(row).generation,
        before=None if before is None else Checkout.model_validate(before),
    )


def get_checkout(
    db_session: Session, *, chat_session_id: UUID, vm_path: str
) -> Checkout | None:
    """The checkout of the chat at `vm_path`. Raises SandboxPathError for a
    bad path."""
    row = db_session.execute(
        select(*_CHECKOUT_COLUMNS).where(
            LibraryCheckout.chat_session_id == chat_session_id,
            LibraryCheckout.vm_path == checkout_path(chat_session_id, vm_path),
        )
    ).one_or_none()
    return None if row is None else Checkout.model_validate(row)


def list_checkouts_for_chat(
    db_session: Session, *, chat_session_id: UUID
) -> list[Checkout]:
    """The chat's checkouts, the latest change first."""
    return [
        Checkout.model_validate(row)
        for row in db_session.execute(
            select(*_CHECKOUT_COLUMNS)
            .where(LibraryCheckout.chat_session_id == chat_session_id)
            .order_by(LibraryCheckout.updated_at.desc())
        )
    ]


class CopyOfSave(BaseModel):
    """The sandbox copy that a submit came from, and what the copy must hold
    after it."""

    model_config = ConfigDict(frozen=True)

    # From `checkout_path`.
    stored_path: str
    # The generation of the row at the path that the submit read. None: the
    # path had no row.
    read_generation: int | None
    # True: a row that is not the one that was read raises CheckoutChanged.
    # False (a forced save that names no generation): that row stays as it is.
    refuse_changed: bool
    # The base of the submit, and the hash of the bytes that it submitted.
    base_version: int
    submitted_sha256: str
    # The hash of the bytes that the copy must hold after the submit.
    new_sha256: str


def _next_checkout_generation(db_session: Session) -> int:
    """A generation that no row had."""
    return db_session.execute(
        select(LIBRARY_CHECKOUT_GENERATION.next_value())
    ).scalar_one()


def move_checkout_after_submit(
    db_session: Session,
    *,
    chat_session_id: UUID,
    file_id: UUID,
    copy: CopyOfSave,
    new_base_version: int,
) -> int | None:
    """Move the checkout of `copy` to the base `new_base_version` with the
    bytes `copy.new_sha256`; pending until `confirm_checkout_write` when the
    copy does not hold them yet. Gives the new generation, drawn in this
    transaction. A row that is not the one the submit read, also one that a
    concurrent copy or save inserts, raises CheckoutChanged, or with
    `refuse_changed` False gives None with no change. Does not commit."""
    _lock_file(db_session, file_id)
    locked_row = (
        select(LibraryCheckout)
        .where(
            LibraryCheckout.chat_session_id == chat_session_id,
            LibraryCheckout.vm_path == copy.stored_path,
        )
        .with_for_update()
    )
    row = db_session.execute(locked_row).scalar_one_or_none()
    unchanged = (None if row is None else row.generation) == copy.read_generation
    if unchanged and row is None:
        # No row to lock, so a concurrent insert at the path wins.
        inserted = _upsert_checkout(
            db_session,
            chat_session_id=chat_session_id,
            file_id=file_id,
            stored_path=copy.stored_path,
            base_version=copy.base_version,
            base_sha256=copy.submitted_sha256,
            replace=False,
        )
        if inserted is not None:
            row = db_session.execute(locked_row).scalar_one()
    if not unchanged or row is None:
        if copy.refuse_changed:
            raise CheckoutChanged()
        return None
    if row.file_id != file_id:
        # The row was of a different file: the base is what the submit named,
        # and the copy holds what it submitted.
        row.file_id = file_id
        row.base_version = copy.base_version
        row.base_sha256 = copy.submitted_sha256
    if copy.new_sha256 == copy.submitted_sha256:
        row.base_version = new_base_version
        row.base_sha256 = copy.new_sha256
        row.pending_base_version = None
        row.pending_sha256 = None
    else:
        row.pending_base_version = new_base_version
        row.pending_sha256 = copy.new_sha256
    generation = _next_checkout_generation(db_session)
    row.generation = generation
    row.updated_at = func.clock_timestamp()
    db_session.flush()
    return generation


def lock_checkout_at_generation(
    db_session: Session, *, chat_session_id: UUID, vm_path: str, generation: int
) -> bool:
    """Lock the checkout at `vm_path`, and tell whether it still has
    `generation`. While the caller holds the lock, a copy cannot mark the
    path (`mark_copy_in_flight`). Locks only the checkout row, so it needs no
    file lock. Raises SandboxPathError for a bad path."""
    current = db_session.execute(
        select(LibraryCheckout.generation)
        .where(
            LibraryCheckout.chat_session_id == chat_session_id,
            LibraryCheckout.vm_path == checkout_path(chat_session_id, vm_path),
        )
        .with_for_update()
    ).scalar_one_or_none()
    return current == generation


def confirm_checkout_write(
    db_session: Session, *, chat_session_id: UUID, vm_path: str, written_sha256: str
) -> int | None:
    """End the pending state of the checkout at `vm_path`, when the copy holds
    the bytes that the submit asked for: the pending base becomes the base.
    Gives the new generation of the row. None, with no change, for a checkout
    that is not pending or pending with a different hash. Locks the row; it
    changes no file, so it needs no file lock. Raises SandboxPathError for a
    bad path."""
    row = db_session.execute(
        select(LibraryCheckout)
        .where(
            LibraryCheckout.chat_session_id == chat_session_id,
            LibraryCheckout.vm_path == checkout_path(chat_session_id, vm_path),
        )
        .with_for_update()
    ).scalar_one_or_none()
    if (
        row is None
        or row.pending_base_version is None
        or row.pending_sha256 != written_sha256
    ):
        return None
    row.base_version = row.pending_base_version
    row.base_sha256 = row.pending_sha256
    row.pending_base_version = None
    row.pending_sha256 = None
    generation = _next_checkout_generation(db_session)
    row.generation = generation
    row.updated_at = func.clock_timestamp()
    db_session.flush()
    return generation
