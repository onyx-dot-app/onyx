"""The checks of a submit (submit.py) that read the database: the writer
and the file, and the version that the writer started from. No function
here commits."""

from uuid import UUID

from sqlalchemy.orm import Session

from onyx.db.chat import get_chat_artifact_file, is_live_chat_of_user
from onyx.db.library_access import owns_chat_file, require_owned_item
from onyx.db.library_checkouts import get_checkout
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.library.collab.submit_models import (
    COPY_CHANGED_MESSAGE,
    NO_CHAT_MESSAGE,
    BaseSource,
    SubmitBase,
    SubmitCopy,
    SubmitRefusal,
    SubmitRefused,
    SubmitTarget,
)


def access_refusal(refused: OnyxError) -> SubmitRefused:
    """The refusal of an owner check (NOT_FOUND) or of a save for a user who
    is not active."""
    if refused.error_code == OnyxErrorCode.NOT_FOUND:
        return SubmitRefused(SubmitRefusal.NOT_FOUND, "The file does not exist.")
    return SubmitRefused(SubmitRefusal.NO_ACCESS, "You need access to this file.")


def load_submit_target(
    db_session: Session, *, file_id: UUID, user_id: UUID, chat_session_id: UUID
) -> SubmitTarget:
    """The file and its newest version, after the checks of the writer: an
    active user who owns the file, or whose chat `chat_session_id` made the
    chat file, and a root chat of the user that is not deleted. Raises SubmitRefused.

    The save repeats the owner check under the file row lock. This check is
    for a result that holds text of the file and saves nothing."""
    user = fetch_user_by_id(db_session, user_id)
    if user is None or not user.is_active:
        raise SubmitRefused(SubmitRefusal.NO_ACCESS, "You need access to this file.")
    if not owns_chat_file(db_session, user, file_id, chat_session_id):
        try:
            require_owned_item(
                db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=file_id)
            )
        except OnyxError as refused:
            raise access_refusal(refused) from None
    if not is_live_chat_of_user(
        db_session, chat_session_id=chat_session_id, user_id=user_id
    ):
        raise SubmitRefused(SubmitRefusal.NO_CHAT, NO_CHAT_MESSAGE)
    found = get_chat_artifact_file(db_session, file_id, None)
    newest = None if found is None else found[1]
    if newest is None or newest.version is None:
        raise SubmitRefused(SubmitRefusal.NOT_FOUND, "The file does not exist.")
    return SubmitTarget(
        name=newest.name,
        mime_type=newest.mime_type,
        newest_version=newest.version,
        newest_stored_file_id=newest.file_id,
        title=newest.title,
    )


def _base_at(
    db_session: Session,
    *,
    file_id: UUID,
    source: BaseSource,
    version: int,
    target: SubmitTarget,
) -> SubmitBase:
    if version == target.newest_version:
        stored_file_id: str | None = target.newest_stored_file_id
    else:
        found = get_chat_artifact_file(db_session, file_id, version)
        stored_file_id = None if found is None else found[1].file_id
    return SubmitBase(source=source, version=version, stored_file_id=stored_file_id)


def pick_submit_base(
    db_session: Session,
    *,
    file_id: UUID,
    chat_session_id: UUID,
    copy_path: str | None,
    checkout_generation: int | None,
    base_version: int | None,
    force: bool,
    target: SubmitTarget,
) -> tuple[SubmitBase, SubmitCopy | None]:
    """The version that the writer started from, and the copy of the submit.

    With no `copy_path`: `base_version`, and no checkout is read or written.
    With a path (`library_checkouts.checkout_path`), `checkout_generation`
    must be the generation of the row at the path (None: no row), else
    COPY_CHANGED. The base is then the checkout of the file at the path,
    else `base_version`. A `base_version` that is not the base of that
    checkout is COPY_CHANGED. A pending checkout, also of a different file,
    is COPY_NOT_CONFIRMED.
    `force` takes the newest version and reads no base from the checkout; a
    generation that it names must still be right, and only a pending checkout
    of a different file refuses it. With no base: NO_BASE.

    Never a guess from the versions: only a checkout or the caller knows what
    the copy came from, and a wrong base makes the save remove the text of
    other writers."""
    copy: SubmitCopy | None = None
    checkout = None
    if copy_path is not None:
        checkout = get_checkout(
            db_session, chat_session_id=chat_session_id, vm_path=copy_path
        )
        generation = None if checkout is None else checkout.generation
        if generation != checkout_generation and not (
            force and checkout_generation is None
        ):
            raise SubmitRefused(SubmitRefusal.COPY_CHANGED, COPY_CHANGED_MESSAGE)
        copy = SubmitCopy(
            stored_path=copy_path,
            generation=generation,
            refuse_changed=not force or checkout_generation is not None,
        )
    is_of_file = checkout is not None and checkout.file_id == file_id
    if (
        checkout is not None
        and checkout.is_pending
        and (not force if is_of_file else force or base_version is not None)
    ):
        # Also for a different file: its copy can still write to the path.
        raise SubmitRefused(
            SubmitRefusal.COPY_NOT_CONFIRMED,
            "The last write to this copy was not confirmed. Copy the file "
            "again, then make the change in the new copy.",
        )
    if force:
        return (
            _base_at(
                db_session,
                file_id=file_id,
                source="forced",
                version=target.newest_version,
                target=target,
            ),
            copy,
        )
    # A checkout of a different file says nothing about this content.
    if checkout is not None and is_of_file:
        if base_version is not None and base_version != checkout.base_version:
            raise SubmitRefused(SubmitRefusal.COPY_CHANGED, COPY_CHANGED_MESSAGE)
        source: BaseSource = "checkout"
        version = checkout.base_version
    elif base_version is not None:
        source, version = "explicit", base_version
    else:
        raise SubmitRefused(
            SubmitRefusal.NO_BASE,
            "Copy the file into the sandbox first, then change that copy.",
        )
    return (
        _base_at(
            db_session, file_id=file_id, source=source, version=version, target=target
        ),
        copy,
    )
