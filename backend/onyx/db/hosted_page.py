from uuid import UUID

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from onyx.db.chat import get_chat_artifact_file
from onyx.db.models import HostedPage
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.tools.tool_implementations.sandbox.models import (
    PublishedFileView,
    artifact_extension,
)

# The page route reads a page's HTML into memory and returns it in one JSON body.
HOSTED_PAGE_MAX_BYTES = 5 * 1024 * 1024
_HTML_EXTENSIONS = frozenset({"html", "htm"})


def get_own_page_file(
    db_session: Session, artifact_id: UUID, user_id: UUID
) -> PublishedFileView:
    """The newest version of the artifact `artifact_id` of the user's own
    chat. NOT_FOUND for any other artifact, so callers cannot probe for
    artifacts of others."""
    found = get_chat_artifact_file(db_session, artifact_id, None)
    if found is None or found[0].user_id != user_id:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Page not found")
    return found[1]


def check_page_size(file: PublishedFileView) -> None:
    if file.size > HOSTED_PAGE_MAX_BYTES:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"A hosted page can have at most {HOSTED_PAGE_MAX_BYTES >> 20} MiB.",
        )


def host_own_chat_artifact__no_commit(
    db_session: Session, artifact_id: UUID, user_id: UUID, *, chat_id: UUID | None
) -> PublishedFileView:
    """Hosts the user's own artifact as a page and returns its newest
    version. With `chat_id`, only an artifact of that chat. A second call
    changes nothing. INVALID_INPUT for a file that is not HTML or is too
    large."""
    file = get_own_page_file(db_session, artifact_id, user_id)
    if chat_id is not None and file.chat_id != chat_id:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Only a file of this chat can be hosted here."
        )
    if artifact_extension(file.name) not in _HTML_EXTENSIONS:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Only an HTML file can be a hosted page."
        )
    check_page_size(file)
    db_session.execute(
        insert(HostedPage).values(artifact_id=artifact_id).on_conflict_do_nothing()
    )
    return file


def stop_hosting_chat_artifact__no_commit(
    db_session: Session, artifact_id: UUID
) -> None:
    db_session.execute(delete(HostedPage).where(HostedPage.artifact_id == artifact_id))


def is_hosted_page(db_session: Session, artifact_id: UUID) -> bool:
    return db_session.get(HostedPage, artifact_id) is not None
