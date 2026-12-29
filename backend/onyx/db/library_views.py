"""Library folders, files and versions as the API returns them."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.access import readable_chat_session_ids, user_can_read_chat_session
from onyx.db.chat_artifact_sql import select_newest_version
from onyx.db.library_access import has_no_library_access, owned_items, owns_item
from onyx.db.library_changes import FileFeed
from onyx.db.library_roots import get_my_files_root_id, get_or_create_my_files_root
from onyx.db.library_types import ItemKind, LibraryItemRef, LibraryVersion
from onyx.db.models import ChatArtifact, ChatSession, LibraryFolder, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.library.models import (
    LibraryCrumb,
    LibraryFeedEntryView,
    LibraryFileChangeView,
    LibraryFileFeedView,
    LibraryFileView,
    LibraryFolderView,
    LibraryOwner,
    LibraryVersionView,
)


def breadcrumbs(
    db_session: Session, user: User, folders: Sequence[LibraryFolder]
) -> dict[UUID, list[LibraryCrumb]]:
    """`breadcrumb` of each of `folders`, in one owner query and one name
    query. Empty for a folder that a concurrent delete removed."""
    owned = owned_items(
        db_session,
        user,
        [LibraryItemRef(kind=ItemKind.FOLDER, id=folder.id) for folder in folders],
    )
    paths = {
        folder.id: [*folder.ancestor_ids, folder.id]
        if LibraryItemRef(kind=ItemKind.FOLDER, id=folder.id) in owned
        else []
        for folder in folders
    }
    path_ids = {id_ for path in paths.values() for id_ in path}
    names: dict[UUID, str] = {
        row.id: row.name
        for row in db_session.execute(
            select(LibraryFolder.id, LibraryFolder.name).where(
                LibraryFolder.id.in_(path_ids)
            )
        )
    }
    return {
        folder_id: [LibraryCrumb(id=id_, name=names[id_]) for id_ in path]
        if names.keys() >= set(path)
        else []
        for folder_id, path in paths.items()
    }


def breadcrumb(
    db_session: Session, user: User, folder: LibraryFolder
) -> list[LibraryCrumb]:
    """The path from the drive's root down to `folder`. Empty when the user
    does not own `folder`."""
    return breadcrumbs(db_session, user, [folder])[folder.id]


def hidden_folder_names(db_session: Session, folder_ids: set[UUID]) -> dict[UUID, str]:
    """The name of each of `folder_ids` whose Searchable is off."""
    if not folder_ids:
        return {}
    return {
        row.id: row.name
        for row in db_session.execute(
            select(LibraryFolder.id, LibraryFolder.name).where(
                LibraryFolder.id.in_(folder_ids),
                LibraryFolder.searchable.is_(False),
            )
        )
    }


def nearest_hidden(
    ancestor_ids: Sequence[UUID], hidden: dict[UUID, str]
) -> LibraryCrumb | None:
    for folder_id in reversed(ancestor_ids):
        if folder_id in hidden:
            return LibraryCrumb(id=folder_id, name=hidden[folder_id])
    return None


def hiding_folder(
    db_session: Session, ancestor_ids: Sequence[UUID]
) -> LibraryCrumb | None:
    """The nearest folder in `ancestor_ids` (root first) whose Searchable is
    off; None when there is none."""
    return nearest_hidden(
        ancestor_ids, hidden_folder_names(db_session, set(ancestor_ids))
    )


def folder_view(
    db_session: Session, user: User, folder: LibraryFolder
) -> LibraryFolderView:
    """The caller checks that the user owns `folder` first."""
    crumbs = breadcrumb(db_session, user, folder)
    off_by = hiding_folder(db_session, folder.ancestor_ids)
    return LibraryFolderView(
        id=folder.id,
        name=folder.name,
        is_root=folder.parent_id is None,
        parent_id=folder.parent_id if len(crumbs) > 1 else None,
        searchable=folder.searchable and off_by is None,
        searchable_off_by_folder=off_by,
        breadcrumb=crumbs,
    )


def file_view(
    db_session: Session, user: User, artifact: ChatArtifact
) -> LibraryFileView:
    """The caller checks that the user owns `artifact` first.
    origin_chat_id is None when the user cannot read the chat."""
    if artifact.folder_id is None or artifact.root_id is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    current = db_session.execute(
        select_newest_version(
            artifact.id, "version", "file_id", "name", "file_type", "file_size"
        )
    ).one_or_none()
    folder = db_session.get(LibraryFolder, artifact.folder_id)
    if current is None or folder is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    chat_id = artifact.chat_session_id
    origin_chat_id = (
        chat_id
        if chat_id is not None
        and user_can_read_chat_session(db_session, chat_id, user.id)
        else None
    )
    origin_chat_owned = (
        origin_chat_id is not None
        and db_session.scalar(
            select(ChatSession.user_id).where(ChatSession.id == origin_chat_id)
        )
        == user.id
    )
    off_by = hiding_folder(db_session, artifact.ancestor_ids)
    return LibraryFileView(
        id=artifact.id,
        name=current.name,
        folder_id=artifact.folder_id,
        newest_version=current.version,
        file_id=current.file_id,
        size=current.file_size or 0,
        mime_type=current.file_type,
        updated_at=artifact.updated_at,
        searchable=artifact.searchable and off_by is None,
        searchable_off_by_folder=off_by,
        breadcrumb=breadcrumb(db_session, user, folder),
        origin_chat_id=origin_chat_id,
        origin_chat_owned=origin_chat_owned,
    )


def owned_file_view(
    db_session: Session, user: User, artifact_id: UUID, *, owned: bool | None = None
) -> LibraryFileView | None:
    """The file's view when the user owns it; None otherwise or when it is
    not in the Library. `owned`: whether the user owns the file, when
    known."""
    if owned is None:
        owned = owns_item(
            db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=artifact_id)
        )
    if not owned:
        return None
    artifact = db_session.get(ChatArtifact, artifact_id)
    if artifact is None or artifact.folder_id is None or artifact.root_id is None:
        return None
    try:
        return file_view(db_session, user, artifact)
    except OnyxError as e:
        # A concurrent delete removed the file or its folder.
        if e.error_code == OnyxErrorCode.NOT_FOUND:
            return None
        raise


def list_drives(db_session: Session, user: User) -> list[LibraryFolderView]:
    """The user's drives (My files). Empty before `create_drives` makes My
    files, and for users with no Library access. Does not write."""
    if has_no_library_access(user):
        return []
    root_id = get_my_files_root_id(db_session, user.id)
    root = None if root_id is None else db_session.get(LibraryFolder, root_id)
    if root is None:
        return []
    return [folder_view(db_session, user, root)]


def create_drives(db_session: Session, user: User) -> list[LibraryFolderView]:
    """Create the user's My files if it does not exist, then return the
    drives. Empty for users with no Library access. Does not commit."""
    if has_no_library_access(user):
        return []
    root = get_or_create_my_files_root(db_session, user.id)
    return [folder_view(db_session, user, root)]


def owner_view(
    user_id: UUID | None, email: str | None, name: str | None
) -> LibraryOwner | None:
    """None without a user."""
    if user_id is None or email is None:
        return None
    return LibraryOwner(id=user_id, email=email, name=name)


def _version_fields(version: LibraryVersion) -> dict[str, Any]:
    """The fields that a version view and a feed entry share."""
    return {
        "version": version.version,
        "file_id": version.file_id,
        "size": version.size,
        "created_at": version.created_at,
        "created_by": owner_view(
            version.created_by_user_id,
            version.created_by_email,
            version.created_by_name,
        ),
        "made_by_onyx": version.made_by_onyx,
        "on_behalf_of": owner_view(
            version.on_behalf_of_user_id,
            version.on_behalf_of_email,
            version.on_behalf_of_name,
        ),
        "restored_from_version": version.restored_from_version,
    }


def version_view(
    version: LibraryVersion, readable_chats: frozenset[UUID] = frozenset()
) -> LibraryVersionView:
    """`readable_chats` holds the chats that the viewer can read."""
    chat_id = version.chat_session_id
    return LibraryVersionView(
        **_version_fields(version),
        title=version.title,
        reason=version.reason,
        chat_id=chat_id if chat_id in readable_chats else None,
    )


def version_views(
    db_session: Session, user: User, versions: Sequence[LibraryVersion]
) -> list[LibraryVersionView]:
    """A version names its chat only when the user can read the chat."""
    readable = readable_chat_session_ids(
        db_session,
        (v.chat_session_id for v in versions if v.chat_session_id is not None),
        user.id,
    )
    return [version_view(v, frozenset(readable)) for v in versions]


def feed_view(feed: FileFeed) -> LibraryFileFeedView:
    """It leaves out the chat of a change: a reader must not learn the chat
    id of a different user."""
    return LibraryFileFeedView(
        newest_version=feed.newest_version,
        skipped=feed.skipped,
        entries=[
            LibraryFeedEntryView(
                **_version_fields(entry),
                change=(
                    None
                    if entry.change is None
                    else LibraryFileChangeView(
                        status=entry.change.status,
                        base_version=entry.change.base_version,
                        merged_over_version=entry.change.merged_over_version,
                        format_name=entry.change.format_name,
                        purpose=entry.change.purpose,
                        changes=list(entry.change.changes),
                        changes_total=entry.change.changes_total,
                    )
                ),
            )
            for entry in feed.entries
        ],
    )
