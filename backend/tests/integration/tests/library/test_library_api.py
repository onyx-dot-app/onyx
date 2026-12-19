"""HTTP tests for the /library API."""

from collections.abc import Callable
from uuid import UUID

from sqlalchemy import update

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ChatArtifactIndexStatus
from onyx.db.library_files import record_view
from onyx.db.library_types import ItemKind
from onyx.db.models import ChatArtifact
from onyx.server.features.library.models import PatchItemRequest
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.library import LibraryManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.library.conftest import (
    LibraryDrive,
    file_ref,
    folder_ref,
)


def test_drives_returns_the_same_root(drive: LibraryDrive) -> None:
    drives = LibraryManager.get_drives(drive.owner)
    assert [view.id for view in drives] == [drive.root_id]
    again = LibraryManager.create_drives(drive.owner)
    assert [view.id for view in again] == [drive.root_id]


def test_children_order(drive: LibraryDrive) -> None:
    # By name alone, the files would come first.
    drive.add_file(drive.root_id, "a.md")
    drive.add_file(drive.root_id, "b.md")
    drive.add_folder(drive.root_id, "y folder")
    drive.add_folder(drive.root_id, "z folder")

    first = LibraryManager.get_children(drive.root_id, drive.owner, page_size=3)
    assert first.total_items == 4
    assert [(child.kind, child.name) for child in first.items] == [
        (ItemKind.FOLDER, "y folder"),
        (ItemKind.FOLDER, "z folder"),
        (ItemKind.FILE, "a.md"),
    ]
    second = LibraryManager.get_children(
        drive.root_id, drive.owner, page=1, page_size=3
    )
    assert second.total_items == 4
    assert [child.name for child in second.items] == ["b.md"]
    folders = LibraryManager.get_children(
        drive.root_id, drive.owner, kind=ItemKind.FOLDER
    )
    assert folders.total_items == 2
    assert [child.name for child in folders.items] == ["y folder", "z folder"]


def test_another_user_gets_not_found_on_every_route(
    drive: LibraryDrive, user_factory: Callable[[], DATestUser]
) -> None:
    """Another user cannot tell an item of the drive from one that does not
    exist: each route answers 404, with no name of the item."""
    file_name = "confidential-merger-memo.md"
    folder = drive.add_folder(drive.root_id, "Confidential plans")
    file_id = drive.add_file(folder, file_name)
    other = user_factory()
    other_root = LibraryManager.create_drives(other)[0].id

    responses = {
        "root": LibraryManager.get_folder_response(drive.root_id, other),
        "folder": LibraryManager.get_folder_response(folder, other),
        "children": client.get(
            f"{API_SERVER_URL}/library/folders/{folder}/children",
            headers=other.headers,
        ),
        "file": LibraryManager.get_file_response(file_id, other),
        "versions": LibraryManager.get_versions_response(file_id, other),
        "feed": LibraryManager.get_feed_response(file_id, other),
        "view": client.post(
            f"{API_SERVER_URL}/library/files/{file_id}/view", headers=other.headers
        ),
        "create folder": LibraryManager.create_folder_response(folder, "New", other),
        "rename folder": LibraryManager.patch_item_response(
            folder_ref(folder), PatchItemRequest(name="Renamed"), other
        ),
        "rename file": LibraryManager.patch_item_response(
            file_ref(file_id), PatchItemRequest(name="renamed.md"), other
        ),
        "move out": LibraryManager.move_response(
            [file_ref(file_id)], other_root, other
        ),
        "move in": LibraryManager.move_response(
            [folder_ref(other_root)], folder, other
        ),
        "upload": LibraryManager.upload_file_response(folder, "x.md", b"x", other),
        "upload version": LibraryManager.upload_version_response(
            file_id, b"x", 1, other
        ),
        "restore": LibraryManager.restore_version_response(file_id, 1, 1, other),
        "delete": LibraryManager.delete_response([file_ref(file_id)], other),
    }
    for route, response in responses.items():
        assert response.status_code == 404, route
        assert response.json()["error_code"] == "NOT_FOUND", route
        assert file_name not in response.text, route
        assert "Confidential" not in response.text, route

    # Nothing changed.
    children = LibraryManager.get_children(folder, drive.owner)
    assert [(child.id, child.name) for child in children.items] == [
        (file_id, file_name)
    ]
    assert [v.version for v in LibraryManager.get_versions(file_id, drive.owner)] == [1]


def test_file_origin_chat(drive: LibraryDrive) -> None:
    file_id = drive.add_file(drive.root_id, "origin.md")
    chat = ChatSessionManager.create(user_performing_action=drive.owner)
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == file_id)
            .values(chat_session_id=chat.id)
        )
        db_session.commit()

    assert LibraryManager.get_file(file_id, drive.owner).origin_chat_id == chat.id
    versions = LibraryManager.get_versions(file_id, drive.owner)
    assert [version.version for version in versions] == [1]


def test_recent_newest_first_and_paged(drive: LibraryDrive) -> None:
    # Saves count as activity; each add_file commits on its own.
    first = drive.add_file(drive.root_id, "first.md")
    second = drive.add_file(drive.root_id, "second.md")
    third = drive.add_file(drive.root_id, "third.md")
    with get_session_with_current_tenant() as db_session:
        record_view(db_session, UUID(drive.owner.id), first)
        db_session.commit()

    page0 = LibraryManager.get_recent(drive.owner, page_size=2)
    assert page0.total_items == 3
    assert [child.id for child in page0.items] == [first, third]
    assert all(child.kind == ItemKind.FILE for child in page0.items)
    assert page0.items[0].mime_type == "text/markdown"
    page1 = LibraryManager.get_recent(drive.owner, page=1, page_size=2)
    assert page1.total_items == 3
    assert [child.id for child in page1.items] == [second]


def test_file_read_leaves_recent_and_the_view_route_records(
    drive: LibraryDrive,
) -> None:
    first = drive.add_file(drive.root_id, "first.md")
    second = drive.add_file(drive.root_id, "second.md")

    LibraryManager.get_file(first, drive.owner)
    recent = LibraryManager.get_recent(drive.owner)
    assert [child.id for child in recent.items] == [second, first]

    LibraryManager.record_view(first, drive.owner)
    recent = LibraryManager.get_recent(drive.owner)
    assert [child.id for child in recent.items] == [first, second]


def test_search_folders_first_and_paged(
    drive: LibraryDrive, user_factory: Callable[[], DATestUser]
) -> None:
    folder = drive.add_folder(drive.root_id, "Reports")
    beta = drive.add_file(folder, "Report beta.md")
    alpha = drive.add_file(drive.root_id, "report alpha.md")
    drive.add_file(drive.root_id, "notes.md")

    page0 = LibraryManager.search("REPORT", drive.owner, page_size=2)
    assert page0.total_items == 3
    assert [(child.kind, child.id) for child in page0.items] == [
        (ItemKind.FOLDER, folder),
        (ItemKind.FILE, alpha),
    ]
    assert page0.items[1].name == "report alpha.md"
    page1 = LibraryManager.search("REPORT", drive.owner, page=1, page_size=2)
    assert page1.total_items == 3
    assert [child.id for child in page1.items] == [beta]
    # Another user cannot find the items.
    assert LibraryManager.search("report", user_factory()).total_items == 0


def test_create_patch_and_move(drive: LibraryDrive) -> None:
    team = LibraryManager.create_folder(drive.root_id, "Team", drive.owner)
    assert team.parent_id == drive.root_id
    assert [crumb.name for crumb in team.breadcrumb] == ["My files", "Team"]
    archive = LibraryManager.create_folder(drive.root_id, "Archive", drive.owner)
    taken = LibraryManager.create_folder_response(drive.root_id, "team", drive.owner)
    assert taken.status_code == 409
    file_id = drive.add_file(drive.root_id, "notes.md")

    renamed = LibraryManager.patch_folder(
        team.id, PatchItemRequest(name="Team 2", searchable=False), drive.owner
    )
    assert renamed.name == "Team 2"
    assert not renamed.searchable

    LibraryManager.move([folder_ref(team.id)], archive.id, drive.owner)
    moved_folder = LibraryManager.get_folder(team.id, drive.owner)
    assert [crumb.name for crumb in moved_folder.breadcrumb] == [
        "My files",
        "Archive",
        "Team 2",
    ]

    file_view = LibraryManager.patch_file(
        file_id, PatchItemRequest(name="plan.md"), drive.owner
    )
    assert file_view.name == "plan.md"
    assert file_view.folder_id == drive.root_id

    moved = LibraryManager.move([file_ref(file_id)], team.id, drive.owner)
    assert [(child.kind, child.id, child.name) for child in moved] == [
        (ItemKind.FILE, file_id, "plan.md")
    ]
    children = LibraryManager.get_children(team.id, drive.owner)
    assert [child.id for child in children.items] == [file_id]


def test_folder_cycle_rejected(drive: LibraryDrive) -> None:
    outer = LibraryManager.create_folder(drive.root_id, "Outer", drive.owner)
    inner = LibraryManager.create_folder(outer.id, "Inner", drive.owner)

    for target in (outer.id, inner.id):
        response = LibraryManager.move_response(
            [folder_ref(outer.id)], target, drive.owner
        )
        assert response.status_code == 400
        assert response.json()["error_code"] == "INVALID_INPUT"
    root_into_child = LibraryManager.move_response(
        [folder_ref(drive.root_id)], inner.id, drive.owner
    )
    assert root_into_child.status_code == 400

    # Nothing moved.
    assert [
        crumb.id
        for crumb in LibraryManager.get_folder(inner.id, drive.owner).breadcrumb
    ] == [drive.root_id, outer.id, inner.id]


def test_move_out_of_a_hidden_folder_returns_to_search(drive: LibraryDrive) -> None:
    hidden = drive.add_folder(drive.root_id, "Hidden")
    file_id = drive.add_file(hidden, "notes.md")
    LibraryManager.patch_folder(hidden, PatchItemRequest(searchable=False), drive.owner)

    def status() -> ChatArtifactIndexStatus:
        with get_session_with_current_tenant() as db_session:
            row = db_session.get(ChatArtifact, file_id)
            if row is None:
                raise RuntimeError("The file exists")
            return row.index_status

    assert status() == ChatArtifactIndexStatus.REMOVED
    # PATCH does not move: an old client that sends parent_id gets 422.
    patch_move = client.patch(
        f"{API_SERVER_URL}/library/files/{file_id}",
        json={"parent_id": str(drive.root_id)},
        headers=drive.owner.headers,
    )
    assert patch_move.status_code == 422

    LibraryManager.move([file_ref(file_id)], drive.root_id, drive.owner)
    assert status() != ChatArtifactIndexStatus.REMOVED
    LibraryManager.move([file_ref(file_id)], hidden, drive.owner)
    assert status() == ChatArtifactIndexStatus.REMOVED


def test_delete_removes_a_folder_with_its_files_at_once(drive: LibraryDrive) -> None:
    box = drive.add_folder(drive.root_id, "Box")
    inner = drive.add_folder(box, "Inner")
    inside = drive.add_file(inner, "inside.md")
    loose = drive.add_file(drive.root_id, "loose.md")
    kept = drive.add_file(drive.root_id, "kept.md")

    LibraryManager.delete([folder_ref(box), file_ref(loose)], drive.owner)

    children = LibraryManager.get_children(drive.root_id, drive.owner)
    assert [child.id for child in children.items] == [kept]
    with get_session_with_current_tenant() as db_session:
        for file_id in (inside, loose):
            assert db_session.get(ChatArtifact, file_id) is None
    for folder_id in (box, inner):
        assert (
            LibraryManager.get_folder_response(folder_id, drive.owner).status_code
            == 404
        )
    # A deleted item, or one a deleted folder took along, is not found.
    for item in (folder_ref(box), file_ref(inside)):
        assert LibraryManager.delete_response([item], drive.owner).status_code == 404
    # The drive's root is not an item to delete.
    assert (
        LibraryManager.delete_response(
            [folder_ref(drive.root_id)], drive.owner
        ).status_code
        == 404
    )


def test_one_item_of_another_user_keeps_the_whole_delete(
    drive: LibraryDrive, user_factory: Callable[[], DATestUser]
) -> None:
    other = user_factory()
    own_root = LibraryManager.create_drives(other)[0].id
    theirs = drive.add_file(drive.root_id, "notes.md")
    mine = LibraryManager.create_folder(own_root, "Mine", other).id

    denied = LibraryManager.delete_response([folder_ref(mine), file_ref(theirs)], other)
    assert denied.status_code == 404
    assert denied.json()["error_code"] == "NOT_FOUND"
    assert LibraryManager.get_folder_response(mine, other).status_code == 200
    with get_session_with_current_tenant() as db_session:
        assert db_session.get(ChatArtifact, theirs) is not None
