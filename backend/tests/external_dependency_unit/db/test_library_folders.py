"""create_folder, rename_item, move_items, set_searchable, breadcrumb and
list_children."""

import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from onyx.configs.constants import FileOrigin
from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.enums import ChatArtifactIndexStatus
from onyx.db.library_files import (
    attachable_files,
    attachable_folders,
    upload_file,
    upload_version,
)
from onyx.db.library_folders import (
    MAX_FOLDER_DEPTH,
    change_searchable,
    create_folder,
    get_owned_folder,
    move_items,
    rename_item,
    set_searchable,
)
from onyx.db.library_listing import library_children, list_children
from onyx.db.library_roots import get_or_create_my_files_root
from onyx.db.library_types import (
    ItemKind,
    LibraryItemRef,
    OnConflict,
    SearchableChange,
)
from onyx.db.library_views import breadcrumb, file_view, folder_view
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    FileRecord,
    LibraryFolder,
    User,
)
from onyx.db.utils import SortOrder
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import FILE_SIZE_MISSING_SENTINEL
from onyx.indexing import chat_artifact_index
from onyx.server.features.library.models import (
    LibraryCrumb,
    LibraryFileView,
    LibrarySort,
    Uploaded,
)
from tests.external_dependency_unit.conftest import MakeTestUser, wait_for_lock_waiter

# Few tests commit: the other rows go with the db_session rollback, and these
# with their owner.
pytestmark = pytest.mark.usefixtures("tenant_context")


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("library_folders_owner")


@pytest.fixture
def root(db_session: Session, owner: User) -> LibraryFolder:
    return get_or_create_my_files_root(db_session, owner.id)


def _file(
    db_session: Session,
    folder: LibraryFolder,
    file_name: str,
    *,
    size: int = 1,
    updated_at: datetime | None = None,
) -> UUID:
    """A file with no chat, named as its version's file name."""
    artifact = ChatArtifact(
        id=uuid4(),
        folder_id=folder.id,
        root_id=folder.root_id,
        ancestor_ids=[*folder.ancestor_ids, folder.id],
        name=file_name,
    )
    if updated_at is not None:
        artifact.updated_at = updated_at
    db_session.add(artifact)
    file_id = f"library-folders-{uuid4()}"
    db_session.add(
        FileRecord(
            file_id=file_id,
            display_name=file_name,
            file_origin=FileOrigin.CHAT_ARTIFACT,
            bucket_name="test",
            object_key=file_id,
            file_size=size,
        )
    )
    db_session.flush()
    db_session.add(
        ChatArtifactVersion(artifact_id=artifact.id, version=1, file_id=file_id)
    )
    db_session.flush()
    return artifact.id


def _conflict(error: pytest.ExceptionInfo[OnyxError]) -> bool:
    return error.value.error_code == OnyxErrorCode.CONFLICT


def test_an_upload_with_spaces_around_its_name_keeps_its_type(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    db_session.commit()
    uploaded = upload_file(
        db_session,
        owner,
        root.id,
        b"a,b\n1,2\n",
        name=" counts.csv ",
        on_conflict=OnConflict.ASK,
    )
    assert isinstance(uploaded, Uploaded)
    assert (uploaded.file.name, uploaded.file.mime_type) == ("counts.csv", "text/csv")


def test_an_upload_that_replaces_a_file_gives_its_new_state(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    db_session.commit()

    def upload(content: bytes) -> LibraryFileView:
        uploaded = upload_file(
            db_session,
            owner,
            root.id,
            content,
            name="notes.md",
            on_conflict=OnConflict.REPLACE,
        )
        assert isinstance(uploaded, Uploaded)
        return uploaded.file

    first = upload(b"one")
    # The session holds the file as the first upload left it.
    held = db_session.get(ChatArtifact, first.id)
    assert held is not None
    second = upload(b"two")
    assert second.id == first.id
    assert second.updated_at > first.updated_at


def test_nested_create_sets_ancestor_ids(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    plans = create_folder(db_session, parent=root, name=" Plans ", actor_id=owner.id)
    q1 = create_folder(db_session, parent=plans, name="Q1", actor_id=owner.id)

    assert plans.name == "Plans"
    assert plans.parent_id == root.id
    assert plans.ancestor_ids == [root.id]
    assert q1.parent_id == plans.id
    assert q1.root_id == root.id
    assert q1.ancestor_ids == [root.id, plans.id]
    assert q1.created_by_user_id == owner.id


def test_create_rejects_a_taken_name_and_too_deep(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    _file(db_session, root, "report.pdf")
    for name in ("PLANS", "Report.PDF"):
        with pytest.raises(OnyxError) as error:
            create_folder(db_session, parent=root, name=name, actor_id=owner.id)
        assert _conflict(error)

    parent = root
    for depth in range(MAX_FOLDER_DEPTH):
        parent = create_folder(
            db_session, parent=parent, name=f"d{depth}", actor_id=owner.id
        )
    assert len(parent.ancestor_ids) == MAX_FOLDER_DEPTH
    with pytest.raises(OnyxError) as error:
        create_folder(db_session, parent=parent, name="deeper", actor_id=owner.id)
    assert error.value.error_code == OnyxErrorCode.INVALID_INPUT


def test_rename_to_a_taken_name_is_a_conflict(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    notes = create_folder(db_session, parent=root, name="Notes", actor_id=owner.id)
    report = _file(db_session, root, "report.pdf")
    _file(db_session, root, "summary.pdf")
    plans_ref = LibraryItemRef(kind=ItemKind.FOLDER, id=plans.id)
    report_ref = LibraryItemRef(kind=ItemKind.FILE, id=report)

    for item, name in (
        (plans_ref, "notes"),
        (plans_ref, "Summary.pdf"),
        (report_ref, "SUMMARY.pdf"),
    ):
        with pytest.raises(OnyxError) as error:
            rename_item(db_session, item, name)
        assert _conflict(error)

    # A case change of the item's own name is not a clash.
    rename_item(db_session, plans_ref, "PLANS")
    rename_item(db_session, report_ref, "Final.pdf")
    db_session.expire_all()
    assert db_session.get(LibraryFolder, plans.id) is not None
    assert (
        db_session.scalar(
            select(LibraryFolder.name).where(LibraryFolder.id == plans.id)
        )
        == "PLANS"
    )
    assert (
        db_session.scalar(select(ChatArtifact.name).where(ChatArtifact.id == report))
        == "Final.pdf"
    )
    # The file keeps its extension.
    with pytest.raises(OnyxError) as error:
        rename_item(db_session, report_ref, "Final.txt")
    assert error.value.error_code == OnyxErrorCode.INVALID_INPUT
    # A folder in another parent may take the same name.
    create_folder(db_session, parent=notes, name="Plans", actor_id=owner.id)


def test_breadcrumb_and_view_of_a_subfolder_for_its_owner(
    db_session: Session,
    make_test_user: MakeTestUser,
    owner: User,
    root: LibraryFolder,
) -> None:
    team = create_folder(db_session, parent=root, name="Team", actor_id=owner.id)
    plans = create_folder(db_session, parent=team, name="Plans", actor_id=owner.id)
    deep = create_folder(db_session, parent=plans, name="Deep", actor_id=owner.id)
    other = make_test_user("library_folders_other")
    db_session.flush()

    assert breadcrumb(db_session, owner, deep) == [
        LibraryCrumb(id=root.id, name=root.name),
        LibraryCrumb(id=team.id, name="Team"),
        LibraryCrumb(id=plans.id, name="Plans"),
        LibraryCrumb(id=deep.id, name="Deep"),
    ]
    assert breadcrumb(db_session, other, deep) == []

    view = folder_view(db_session, owner, get_owned_folder(db_session, owner, plans.id))
    assert not view.is_root
    assert view.parent_id == team.id
    root_view = folder_view(db_session, owner, root)
    assert root_view.is_root
    assert root_view.breadcrumb == [LibraryCrumb(id=root.id, name=root.name)]

    # Another user cannot tell a folder from one that does not exist.
    for folder_id in (root.id, plans.id, uuid4()):
        with pytest.raises(OnyxError) as error:
            get_owned_folder(db_session, other, folder_id)
        assert error.value.error_code == OnyxErrorCode.NOT_FOUND
        assert error.value.detail == "Folder not found"

    team_id = team.id
    db_session.execute(delete(LibraryFolder).where(LibraryFolder.id == team_id))
    db_session.expire_all()
    with pytest.raises(OnyxError) as error:
        get_owned_folder(db_session, owner, team_id)
    assert error.value.error_code == OnyxErrorCode.NOT_FOUND


def test_list_children_sorts_folders_first_and_pages(
    db_session: Session,
    owner: User,
    root: LibraryFolder,
) -> None:
    folders = [
        create_folder(db_session, parent=root, name=name, actor_id=owner.id)
        for name in ("beta", "Alpha", "gamma")
    ]
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    # Names f00..f29; size and age grow with the index.
    files = [
        _file(
            db_session,
            root,
            f"f{index:02d}.txt",
            size=index + 1,
            updated_at=base + timedelta(hours=index),
        )
        for index in range(30)
    ]
    db_session.flush()

    def page_ids(
        page: int, sort: LibrarySort, order: SortOrder, user: User = owner
    ) -> list[UUID]:
        items, total = list_children(
            db_session,
            user,
            root.id,
            page=page,
            page_size=10,
            sort=sort,
            order=order,
        )
        assert total == 33
        return [item.id for item in items]

    alpha, beta, gamma = folders[1], folders[0], folders[2]
    by_name = [alpha.id, beta.id, gamma.id, *files]
    assert page_ids(0, LibrarySort.NAME, SortOrder.ASC) == by_name[:10]
    assert page_ids(1, LibrarySort.NAME, SortOrder.ASC) == by_name[10:20]
    assert page_ids(3, LibrarySort.NAME, SortOrder.ASC) == by_name[30:]
    assert page_ids(4, LibrarySort.NAME, SortOrder.ASC) == []
    # Folders stay first in either direction.
    assert page_ids(0, LibrarySort.NAME, SortOrder.DESC) == [
        gamma.id,
        beta.id,
        alpha.id,
        *files[::-1][:7],
    ]
    assert page_ids(1, LibrarySort.SIZE, SortOrder.DESC) == files[::-1][7:17]
    assert page_ids(1, LibrarySort.UPDATED, SortOrder.ASC) == files[7:17]
    listed = [
        item_id
        for page in range(4)
        for item_id in page_ids(page, LibrarySort.UPDATED, SortOrder.DESC)
    ]
    assert sorted(listed) == sorted(by_name)

    items, _ = list_children(
        db_session,
        owner,
        root.id,
        page=0,
        page_size=4,
        sort=LibrarySort.NAME,
        order=SortOrder.ASC,
    )
    assert [item.kind for item in items] == [ItemKind.FOLDER] * 3 + [ItemKind.FILE]
    assert items[0].size is None and items[0].mime_type is None
    assert items[3].name == "f00.txt" and items[3].size == 1

    # `kind` keeps one kind, and the total counts only that kind.
    for kind, expected in ((ItemKind.FOLDER, 3), (ItemKind.FILE, 30)):
        items, total = list_children(
            db_session,
            owner,
            root.id,
            page=0,
            page_size=50,
            sort=LibrarySort.NAME,
            order=SortOrder.ASC,
            kind=kind,
        )
        assert total == expected and len(items) == expected
        assert all(item.kind == kind for item in items)


def test_list_children_of_another_users_folder_is_not_found(
    db_session: Session,
    make_test_user: MakeTestUser,
    root: LibraryFolder,
) -> None:
    outsider = make_test_user("library_folders_outsider")
    with pytest.raises(OnyxError) as error:
        list_children(
            db_session,
            outsider,
            root.id,
            page=0,
            page_size=10,
            sort=LibrarySort.NAME,
            order=SortOrder.ASC,
        )
    assert error.value.error_code == OnyxErrorCode.NOT_FOUND


def _folder_ref(folder: LibraryFolder) -> LibraryItemRef:
    return LibraryItemRef(kind=ItemKind.FOLDER, id=folder.id)


def _file_ref(file_id: UUID) -> LibraryItemRef:
    return LibraryItemRef(kind=ItemKind.FILE, id=file_id)


def _placement(db_session: Session, file_id: UUID) -> tuple[UUID | None, list[UUID]]:
    db_session.expire_all()
    row = db_session.execute(
        select(ChatArtifact.folder_id, ChatArtifact.ancestor_ids).where(
            ChatArtifact.id == file_id
        )
    ).one()
    return row.folder_id, list(row.ancestor_ids)


def test_moved_folder_rewrites_its_subtree(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    q1 = create_folder(db_session, parent=plans, name="Q1", actor_id=owner.id)
    archive = create_folder(db_session, parent=root, name="Archive", actor_id=owner.id)
    old = create_folder(db_session, parent=archive, name="Old", actor_id=owner.id)
    grandchild = _file(db_session, q1, "report.pdf")
    other = _file(db_session, root, "other.pdf")
    db_session.flush()

    move_items(db_session, [_folder_ref(plans)], old)

    db_session.expire_all()
    moved = db_session.get(LibraryFolder, plans.id)
    child = db_session.get(LibraryFolder, q1.id)
    assert moved is not None and child is not None
    assert moved.parent_id == old.id
    assert moved.ancestor_ids == [root.id, archive.id, old.id]
    assert child.parent_id == plans.id
    assert child.root_id == root.id
    assert child.ancestor_ids == [root.id, archive.id, old.id, plans.id]
    assert _placement(db_session, grandchild) == (
        q1.id,
        [root.id, archive.id, old.id, plans.id, q1.id],
    )
    # A moved file takes the target's ancestors.
    move_items(db_session, [_file_ref(other)], q1)
    assert _placement(db_session, other) == (
        q1.id,
        [root.id, archive.id, old.id, plans.id, q1.id],
    )


def test_two_item_move_is_all_or_nothing(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    notes = create_folder(db_session, parent=root, name="Notes", actor_id=owner.id)
    target = create_folder(db_session, parent=root, name="Target", actor_id=owner.id)
    # move_items checks the items in the given order: Notes, the last one,
    # clashes.
    create_folder(db_session, parent=target, name="notes", actor_id=owner.id)

    with pytest.raises(OnyxError) as error:
        move_items(db_session, [_folder_ref(plans), _folder_ref(notes)], target)
    assert _conflict(error)

    db_session.expire_all()
    for folder in (plans, notes):
        assert (
            db_session.scalar(
                select(LibraryFolder.parent_id).where(LibraryFolder.id == folder.id)
            )
            == root.id
        )

    # Two moved items with one name clash with each other.
    elsewhere = create_folder(db_session, parent=plans, name="Notes", actor_id=owner.id)
    empty = create_folder(db_session, parent=root, name="Empty", actor_id=owner.id)
    with pytest.raises(OnyxError) as error:
        move_items(db_session, [_folder_ref(notes), _folder_ref(elsewhere)], empty)
    assert _conflict(error)


def test_move_rejects_another_drive_and_too_deep(
    db_session: Session,
    make_test_user: MakeTestUser,
    owner: User,
    root: LibraryFolder,
) -> None:
    other_root = get_or_create_my_files_root(
        db_session, make_test_user("library_folders_other").id
    )
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    with pytest.raises(OnyxError) as error:
        move_items(db_session, [_folder_ref(plans)], other_root)
    assert error.value.error_code == OnyxErrorCode.INVALID_INPUT

    # Plans holds two levels below it, so it fits under a folder at most\n    # MAX_FOLDER_DEPTH - 3 levels below the root.
    child = create_folder(db_session, parent=plans, name="a", actor_id=owner.id)
    create_folder(db_session, parent=child, name="b", actor_id=owner.id)
    parent = root
    for depth in range(MAX_FOLDER_DEPTH - 2):
        parent = create_folder(
            db_session, parent=parent, name=f"d{depth}", actor_id=owner.id
        )
    with pytest.raises(OnyxError) as error:
        move_items(db_session, [_folder_ref(plans)], parent)
    assert error.value.error_code == OnyxErrorCode.INVALID_INPUT
    one_up = db_session.get(LibraryFolder, parent.parent_id)
    assert one_up is not None
    move_items(db_session, [_folder_ref(plans)], one_up)


def _in_thread(
    work: Callable[[Session], object],
) -> tuple[threading.Thread, list[BaseException]]:
    """Run `work` in its own session on a new thread, and commit."""
    errors: list[BaseException] = []

    def run() -> None:
        try:
            with Session(SqlEngine.get_engine()) as session:
                work(session)
                session.commit()
        except BaseException as e:
            errors.append(e)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, errors


def test_folder_created_during_a_move_gets_the_new_ancestors(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    moved = create_folder(db_session, parent=root, name="Moved", actor_id=owner.id)
    deep = create_folder(db_session, parent=moved, name="Deep", actor_id=owner.id)
    target = create_folder(db_session, parent=root, name="Target", actor_id=owner.id)
    db_session.commit()

    with Session(SqlEngine.get_engine()) as creating:
        # create_folder holds Deep's lock until this session commits.
        child = create_folder(
            creating,
            parent=creating.get_one(LibraryFolder, deep.id),
            name="Child",
            actor_id=owner.id,
        )
        child_id = child.id
        mover, errors = _in_thread(
            lambda session: move_items(
                session,
                [_folder_ref(moved)],
                session.get_one(LibraryFolder, target.id),
            )
        )
        wait_for_lock_waiter(creating)
        creating.commit()
    mover.join(timeout=10)
    assert not mover.is_alive()
    assert errors == []

    db_session.expire_all()
    assert db_session.get_one(LibraryFolder, child_id).ancestor_ids == [
        root.id,
        target.id,
        moved.id,
        deep.id,
    ]


def test_rename_of_an_item_that_moves_meanwhile_is_a_conflict(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    source = create_folder(db_session, parent=root, name="Source", actor_id=owner.id)
    plans = create_folder(db_session, parent=source, name="Plans", actor_id=owner.id)
    target = create_folder(db_session, parent=root, name="Target", actor_id=owner.id)
    db_session.commit()

    with Session(SqlEngine.get_engine()) as moving:
        # move_items holds Plans' lock until this session commits.
        move_items(
            moving, [_folder_ref(plans)], moving.get_one(LibraryFolder, target.id)
        )
        renamer, errors = _in_thread(
            lambda session: rename_item(session, _folder_ref(plans), "Renamed")
        )
        wait_for_lock_waiter(moving)
        moving.commit()
    renamer.join(timeout=10)
    assert not renamer.is_alive()

    assert len(errors) == 1
    assert isinstance(errors[0], OnyxError)
    assert errors[0].error_code == OnyxErrorCode.CONFLICT
    db_session.expire_all()
    assert db_session.get_one(LibraryFolder, plans.id).name == "Plans"


def test_set_searchable_off_on_a_folder_returns_the_files_under_it(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    q1 = create_folder(db_session, parent=plans, name="Q1", actor_id=owner.id)
    in_plans = _file(db_session, plans, "plan.pdf")
    in_q1 = _file(db_session, q1, "q1.pdf")
    outside = _file(db_session, root, "other.pdf")
    db_session.flush()

    plans_ref = LibraryItemRef(kind=ItemKind.FOLDER, id=plans.id)
    affected = set_searchable(db_session, plans_ref, False)

    assert sorted(affected) == sorted([in_plans, in_q1])
    assert outside not in affected
    db_session.expire_all()
    assert (
        db_session.scalar(
            select(LibraryFolder.searchable).where(LibraryFolder.id == plans.id)
        )
        is False
    )
    # The files keep their own flag; the folder hides them.
    assert db_session.scalar(
        select(ChatArtifact.searchable).where(ChatArtifact.id == in_q1)
    )

    assert sorted(set_searchable(db_session, plans_ref, True)) == sorted(
        [in_plans, in_q1]
    )


def test_a_folder_with_searchable_off_turns_it_off_below(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    """A folder's Searchable hides every file under it from search, so the
    views of those items say Searchable is off and name the folder."""
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    q1 = create_folder(db_session, parent=plans, name="Q1", actor_id=owner.id)
    in_q1 = _file(db_session, q1, "q1.pdf")
    outside = _file(db_session, root, "other.pdf")
    set_searchable(db_session, LibraryItemRef(kind=ItemKind.FOLDER, id=plans.id), False)
    db_session.expire_all()

    def view_of(file_id: UUID) -> tuple[bool, LibraryCrumb | None]:
        artifact = db_session.get(ChatArtifact, file_id)
        assert artifact is not None
        view = file_view(db_session, owner, artifact)
        return view.searchable, view.searchable_off_by_folder

    plans_crumb = LibraryCrumb(id=plans.id, name="Plans")
    assert view_of(in_q1) == (False, plans_crumb)
    assert view_of(outside) == (True, None)
    q1_view = folder_view(db_session, owner, get_owned_folder(db_session, owner, q1.id))
    assert (q1_view.searchable, q1_view.searchable_off_by_folder) == (
        False,
        plans_crumb,
    )
    plans_view = folder_view(
        db_session, owner, get_owned_folder(db_session, owner, plans.id)
    )
    assert (plans_view.searchable, plans_view.searchable_off_by_folder) == (
        False,
        None,
    )
    rows = library_children(
        db_session,
        owner,
        [
            LibraryItemRef(kind=ItemKind.FOLDER, id=q1.id),
            LibraryItemRef(kind=ItemKind.FILE, id=in_q1),
            LibraryItemRef(kind=ItemKind.FILE, id=outside),
        ],
    )
    assert {row.id: (row.searchable, row.searchable_off_by_folder) for row in rows} == {
        q1.id: (False, plans_crumb),
        in_q1: (False, plans_crumb),
        outside: (True, None),
    }
    # Rows from different folders, in one list: the nearest hiding folder.
    set_searchable(db_session, LibraryItemRef(kind=ItemKind.FOLDER, id=q1.id), False)
    in_plans = _file(db_session, plans, "plan.pdf")
    db_session.expire_all()
    q1_crumb = LibraryCrumb(id=q1.id, name="Q1")
    rows = library_children(
        db_session,
        owner,
        [
            LibraryItemRef(kind=ItemKind.FILE, id=in_q1),
            LibraryItemRef(kind=ItemKind.FILE, id=in_plans),
            LibraryItemRef(kind=ItemKind.FOLDER, id=plans.id),
        ],
    )
    assert {row.id: row.searchable_off_by_folder for row in rows} == {
        in_q1: q1_crumb,
        in_plans: plans_crumb,
        plans.id: None,
    }
    set_searchable(db_session, LibraryItemRef(kind=ItemKind.FOLDER, id=q1.id), True)

    set_searchable(db_session, LibraryItemRef(kind=ItemKind.FOLDER, id=plans.id), True)
    db_session.expire_all()
    assert view_of(in_q1) == (True, None)


def test_set_searchable_on_a_file(db_session: Session, root: LibraryFolder) -> None:
    report = _file(db_session, root, "report.pdf")
    report_ref = LibraryItemRef(kind=ItemKind.FILE, id=report)

    assert set_searchable(db_session, report_ref, False) == [report]
    db_session.expire_all()
    assert (
        db_session.scalar(
            select(ChatArtifact.searchable).where(ChatArtifact.id == report)
        )
        is False
    )

    for item in (
        LibraryItemRef(kind=ItemKind.FILE, id=uuid4()),
        LibraryItemRef(kind=ItemKind.FOLDER, id=uuid4()),
    ):
        with pytest.raises(OnyxError) as error:
            set_searchable(db_session, item, False)
        assert error.value.error_code == OnyxErrorCode.NOT_FOUND


def test_children_carry_searchable_and_the_stored_file(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    report = _file(db_session, root, "report.pdf")
    set_searchable(db_session, LibraryItemRef(kind=ItemKind.FILE, id=report), False)
    db_session.expire_all()
    stored_file_id = db_session.scalar(
        select(ChatArtifactVersion.file_id).where(
            ChatArtifactVersion.artifact_id == report
        )
    )

    in_folder, _ = list_children(
        db_session,
        owner,
        root.id,
        page=0,
        page_size=10,
        sort=LibrarySort.NAME,
        order=SortOrder.ASC,
    )
    by_ref = {
        (child.kind, child.id): child
        for child in [
            *in_folder,
            *library_children(
                db_session,
                owner,
                [
                    LibraryItemRef(kind=ItemKind.FILE, id=report),
                    LibraryItemRef(kind=ItemKind.FOLDER, id=plans.id),
                ],
            ),
        ]
    }
    for child in by_ref.values():
        if child.kind == ItemKind.FILE:
            assert (child.searchable, child.file_id) == (False, stored_file_id)
        else:
            assert (child.searchable, child.file_id) == (True, None)
    assert len(in_folder) == 2


def test_set_searchable_on_gone_or_unplaced_items_is_not_found(
    db_session: Session,
) -> None:
    unplaced = uuid4()
    db_session.add(ChatArtifact(id=unplaced))
    db_session.flush()

    for item in (
        LibraryItemRef(kind=ItemKind.FOLDER, id=uuid4()),
        LibraryItemRef(kind=ItemKind.FILE, id=uuid4()),
        LibraryItemRef(kind=ItemKind.FILE, id=unplaced),
    ):
        with pytest.raises(OnyxError) as error:
            set_searchable(db_session, item, False)
        assert error.value.error_code == OnyxErrorCode.NOT_FOUND

    db_session.expire_all()
    assert db_session.scalar(
        select(ChatArtifact.searchable).where(ChatArtifact.id == unplaced)
    )


def test_attachments_leave_out_a_file_with_no_available_version(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    """An interrupted delete leaves a file with no version, and a file can lose
    its stored object. Nobody can open either."""
    opens = _file(db_session, root, "opens.md")
    empty = _file(db_session, root, "empty.md")
    lost = _file(db_session, root, "lost.md")
    db_session.execute(
        update(FileRecord)
        .where(
            FileRecord.file_id.in_(
                select(ChatArtifactVersion.file_id).where(
                    ChatArtifactVersion.artifact_id == lost
                )
            )
        )
        .values(file_size=FILE_SIZE_MISSING_SENTINEL)
    )
    db_session.execute(
        delete(ChatArtifactVersion).where(ChatArtifactVersion.artifact_id == empty)
    )
    db_session.flush()
    assert attachable_files(db_session, owner, [opens, empty, lost]) == {
        opens: "opens.md"
    }
    folder = attachable_folders(db_session, owner, [root.id], 1)[root.id]
    assert (folder.files, folder.more) == ([(opens, "opens.md")], 0)


def test_a_refused_version_upload_does_not_name_another_users_file(
    db_session: Session, make_test_user: MakeTestUser, root: LibraryFolder
) -> None:
    file_id = _file(db_session, root, "secret plan.md")
    with pytest.raises(OnyxError) as refused:
        upload_version(
            db_session,
            make_test_user("library_folders_other"),
            file_id,
            b"x",
            upload_name="x.pdf",
            expected_version=1,
        )
    assert refused.value.error_code == OnyxErrorCode.NOT_FOUND
    assert "secret plan" not in refused.value.detail


def test_a_late_removal_indexes_a_file_that_is_back_in_search(
    db_session: Session, root: LibraryFolder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Searchable goes off, and on again before the removal of the documents
    runs: the removal can take the new documents."""
    back = _file(db_session, root, "back.md")
    still_off = _file(db_session, root, "off.md")
    removed = change_searchable(db_session, _file_ref(back), False).removed_ids
    removed += change_searchable(db_session, _file_ref(still_off), False).removed_ids
    change_searchable(db_session, _file_ref(back), True)
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == back)
        .values(index_status=ChatArtifactIndexStatus.INDEXED)
    )
    db_session.commit()
    deleted: list[UUID] = []
    sent: list[UUID] = []
    monkeypatch.setattr(
        chat_artifact_index, "delete_chat_artifacts_from_index", deleted.extend
    )
    monkeypatch.setattr(
        chat_artifact_index, "send_chat_artifact_index_tasks", sent.extend
    )
    chat_artifact_index.apply_searchable_change(SearchableChange(removed_ids=removed))
    assert (deleted, sent) == ([back, still_off], [back])
    db_session.expire_all()
    statuses = {
        row.id: row.index_status
        for row in db_session.execute(
            select(ChatArtifact.id, ChatArtifact.index_status).where(
                ChatArtifact.id.in_(removed)
            )
        )
    }
    assert statuses == {
        back: ChatArtifactIndexStatus.PENDING,
        still_off: ChatArtifactIndexStatus.REMOVED,
    }
