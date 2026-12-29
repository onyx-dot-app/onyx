"""The Library owner rule: an item belongs to the owner of its drive, and
nobody else can see or reach it. Also the batch owned_items, the SQL filter
owns_library_item and the require_owned_item error."""

from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.auth.users import get_anonymous_user
from onyx.db.chat import _tool_reachable_file
from onyx.db.library_access import (
    owned_items,
    owns_item,
    owns_library_item,
    require_owned_item,
    require_owned_items,
)
from onyx.db.library_roots import get_or_create_my_files_root
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.models import ChatArtifact, ChatSession, LibraryFolder, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context")


class Drive(BaseModel):
    owner: User
    root_id: UUID
    folder: LibraryItemRef
    file: LibraryItemRef

    model_config = ConfigDict(arbitrary_types_allowed=True)


@pytest.fixture
def drive(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[Drive, None, None]:
    """The owner's root, a folder in it, and a file in that folder."""
    owner = make_test_user("library_owner")
    root = get_or_create_my_files_root(db_session, owner.id)
    folder_id = uuid4()
    file_id = uuid4()
    db_session.add(
        LibraryFolder(
            id=folder_id,
            root_id=root.id,
            parent_id=root.id,
            ancestor_ids=[root.id],
            name="Plans",
            created_by_user_id=owner.id,
        )
    )
    db_session.flush()
    db_session.add(
        ChatArtifact(
            id=file_id,
            folder_id=folder_id,
            root_id=root.id,
            ancestor_ids=[root.id, folder_id],
            name="report.md",
        )
    )
    db_session.commit()
    root_id = root.id
    try:
        yield Drive(
            owner=owner,
            root_id=root_id,
            folder=LibraryItemRef(kind=ItemKind.FOLDER, id=folder_id),
            file=LibraryItemRef(kind=ItemKind.FILE, id=file_id),
        )
    finally:
        db_session.rollback()
        # The file has no user, so the user teardown does not delete it.
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.id == file_id))
        # The subfolder cascades; the root blocks the user delete.
        db_session.execute(delete(LibraryFolder).where(LibraryFolder.id == root_id))
        db_session.commit()


def _items(drive: Drive) -> list[LibraryItemRef]:
    return [
        LibraryItemRef(kind=ItemKind.FOLDER, id=drive.root_id),
        drive.folder,
        drive.file,
    ]


def test_the_owner_owns_each_item_and_no_one_else_does(
    db_session: Session, make_test_user: MakeTestUser, drive: Drive
) -> None:
    other = make_test_user("library_owner_other")
    admin = make_test_user("library_owner_admin", is_admin=True)
    items = _items(drive)
    assert owned_items(db_session, drive.owner, items) == set(items)
    for user in (other, admin, get_anonymous_user()):
        assert owned_items(db_session, user, items) == set()
        for item in items:
            assert not owns_item(db_session, user, item)


def test_the_sql_filter_follows_the_same_rule(
    db_session: Session, make_test_user: MakeTestUser, drive: Drive
) -> None:
    other = make_test_user("library_owner_filter_other")
    for user, expected in ((drive.owner, True), (other, False)):
        files = db_session.scalars(
            select(ChatArtifact.id).where(
                ChatArtifact.id == drive.file.id,
                owns_library_item(user, ItemKind.FILE),
            )
        ).all()
        folders = db_session.scalars(
            select(LibraryFolder.id).where(
                LibraryFolder.id == drive.folder.id,
                owns_library_item(user, ItemKind.FOLDER),
            )
        ).all()
        assert bool(files) is expected
        assert bool(folders) is expected


def test_an_unknown_item_and_a_file_outside_the_library_are_not_owned(
    db_session: Session, drive: Drive
) -> None:
    loose_id = uuid4()
    db_session.add(ChatArtifact(id=loose_id))
    db_session.commit()
    try:
        for item in (
            LibraryItemRef(kind=ItemKind.FILE, id=loose_id),
            LibraryItemRef(kind=ItemKind.FILE, id=uuid4()),
            LibraryItemRef(kind=ItemKind.FOLDER, id=uuid4()),
        ):
            assert not owns_item(db_session, drive.owner, item)
    finally:
        db_session.rollback()
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.id == loose_id))
        db_session.commit()


def test_batch_ownership_takes_one_query_for_each_kind(
    db_session: Session, drive: Drive, executed_sql: list[str]
) -> None:
    db_session.refresh(drive.owner)
    executed_sql.clear()
    owned_items(db_session, drive.owner, _items(drive))
    assert len(executed_sql) == 2


def test_another_user_gets_not_found_and_never_a_permission_error(
    db_session: Session, make_test_user: MakeTestUser, drive: Drive
) -> None:
    """A 404, as for an item that does not exist, so the item's existence
    does not leak."""
    other = make_test_user("library_owner_require_other")
    for user in (other, get_anonymous_user()):
        for item in (drive.folder, drive.file):
            with pytest.raises(OnyxError) as hidden:
                require_owned_item(db_session, user, item)
            assert hidden.value.error_code == OnyxErrorCode.NOT_FOUND
        with pytest.raises(OnyxError) as hidden:
            require_owned_items(db_session, user, [drive.folder, drive.file])
        assert hidden.value.error_code == OnyxErrorCode.NOT_FOUND
    missing = LibraryItemRef(kind=ItemKind.FILE, id=uuid4())
    with pytest.raises(OnyxError) as not_found:
        require_owned_item(db_session, drive.owner, missing)
    assert not_found.value.error_code == OnyxErrorCode.NOT_FOUND
    require_owned_items(db_session, drive.owner, [drive.folder, drive.file])


def _tool_reached(db_session: Session, user_id: UUID, file_id: UUID) -> bool:
    return (
        db_session.scalar(
            select(ChatArtifact.id)
            .outerjoin(ChatSession, ChatSession.id == ChatArtifact.chat_session_id)
            .where(
                ChatArtifact.id == file_id, _tool_reachable_file(user_id, in_chat=None)
            )
        )
        is not None
    )


def test_the_tools_reach_no_file_of_the_shared_anonymous_user(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    """All anonymous visitors share one user id, so a file in its My files
    would reach every visitor's tools."""
    anonymous = get_anonymous_user()
    added = db_session.get(User, anonymous.id) is None
    if added:
        db_session.add(anonymous)
        db_session.flush()
    signed_in = make_test_user("library_owner_tool_reach")
    files: dict[UUID, UUID] = {}
    roots: list[UUID] = []
    for user_id in (anonymous.id, signed_in.id):
        root = get_or_create_my_files_root(db_session, user_id)
        roots.append(root.id)
        files[user_id] = uuid4()
        db_session.add(
            ChatArtifact(
                id=files[user_id],
                user_id=user_id,
                folder_id=root.id,
                root_id=root.id,
                ancestor_ids=[root.id],
                name="notes.md",
                path="/notes.md",
            )
        )
    db_session.commit()
    try:
        assert _tool_reached(db_session, signed_in.id, files[signed_in.id])
        assert not _tool_reached(db_session, anonymous.id, files[anonymous.id])
    finally:
        db_session.rollback()
        db_session.execute(
            delete(ChatArtifact).where(ChatArtifact.id.in_(files.values()))
        )
        db_session.execute(delete(LibraryFolder).where(LibraryFolder.id.in_(roots)))
        if added:
            db_session.delete(anonymous)
        db_session.commit()


def test_a_file_out_of_its_folder_is_not_owned_by_the_sql_filter(
    db_session: Session, drive: Drive
) -> None:
    """A deleted folder sets folder_id NULL and leaves root_id: the filter
    agrees with owned_items that such a file is not in the drive."""
    artifact = db_session.get(ChatArtifact, drive.file.id)
    assert artifact is not None
    artifact.folder_id = None
    db_session.commit()
    assert not owns_item(db_session, drive.owner, drive.file)
    assert (
        db_session.scalar(
            select(ChatArtifact.id).where(
                ChatArtifact.id == drive.file.id,
                owns_library_item(drive.owner, ItemKind.FILE),
            )
        )
        is None
    )
