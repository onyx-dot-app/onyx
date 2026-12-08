"""The Library: the /library routes are owner only, files outlive their
chats, a shared chat's readers open only the versions that chat wrote, and
trash, restore, purge and user delete keep the drive consistent."""

from typing import Any
from uuid import UUID, uuid4

import httpx
from sqlalchemy import delete, select, update

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import get_user_published_files_by_id, save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ChatSessionSharedStatus
from onyx.db.library import (
    LibraryInvalidOperation,
    adopt_unplaced_files,
    library_root_id,
)
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    FileRecord,
    LibraryFolder,
)
from onyx.file_processing.file_types import SPREADSHEET_MIME_TYPE
from onyx.library.models import (
    ArtifactAtPath,
    ArtifactById,
    PublishedFile,
)
from onyx.tools.tool_implementations.sandbox.models import LibraryListFilters
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import (
    DATestChatSession,
    DATestUser,
)


def _user() -> DATestUser:
    return UserManager.create(name=f"library_{uuid4().hex[:8]}")


def _chat(user: DATestUser, *, shared: bool = False) -> UUID:
    chat_id = uuid4()
    with get_session_with_current_tenant() as db_session:
        db_session.add(
            ChatSession(
                id=chat_id,
                user_id=UUID(user.id),
                persona_id=DEFAULT_PERSONA_ID,
                shared_status=ChatSessionSharedStatus.PUBLIC
                if shared
                else ChatSessionSharedStatus.PRIVATE,
            )
        )
        db_session.commit()
    return chat_id


def _share(chat_id: UUID) -> None:
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(ChatSession)
            .where(ChatSession.id == chat_id)
            .values(shared_status=ChatSessionSharedStatus.PUBLIC)
        )
        db_session.commit()


def _publish(chat_id: UUID, name: str, content: bytes = b"text\n") -> PublishedFile:
    return save_chat_artifact(
        content,
        name=name,
        mime_type="text/markdown",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactAtPath(chat_session_id=chat_id, path=f"/workspace/{name}"),
    )


def _get(user: DATestUser, path: str) -> httpx.Response:
    return client.get(f"{API_SERVER_URL}{path}", headers=user.headers)


def _send(
    user: DATestUser, method: str, path: str, body: dict[str, Any] | None = None
) -> httpx.Response:
    return client.request(
        method, f"{API_SERVER_URL}{path}", json=body, headers=user.headers
    )


def _items(kind: str, item_id: object) -> dict[str, Any]:
    return {"items": [{"kind": kind, "id": str(item_id)}]}


def _upload(
    user: DATestUser,
    name: str,
    content: bytes,
    folder_id: object = None,
    content_type: str = "text/csv",
) -> httpx.Response:
    return client.post(
        f"{API_SERVER_URL}/library/files",
        files={"file": (name, content, content_type)},
        data={} if folder_id is None else {"folder_id": str(folder_id)},
        headers={
            key: value
            for key, value in user.headers.items()
            if key.lower() != "content-type"
        },
    )


def _agent_listing(user: DATestUser, artifact_id: object) -> Any:
    with get_session_with_current_tenant() as db_session:
        found = get_user_published_files_by_id(
            db_session,
            UUID(user.id),
            [UUID(str(artifact_id))],
            chat_session_id=None,
            filters=LibraryListFilters(),
        )
    return found[UUID(str(artifact_id))][0]


def _stored(file_id: str) -> bool:
    with get_session_with_current_tenant() as db_session:
        return db_session.get(FileRecord, file_id) is not None


def test_the_library_routes_are_owner_only() -> None:
    owner, stranger = _user(), _user()
    published = _publish(_chat(owner), "plan.md")
    file_id = published.artifact_id

    root = _get(owner, "/library/root").json()
    assert root["file_count"] == 1
    root_id = root["folder"]["id"]
    folder = _send(owner, "POST", "/library/folders", {"name": "Plans"}).json()
    assert _send(owner, "POST", "/library/folders", {"name": "plans"}).status_code == (
        409
    )

    listing = _get(owner, f"/library/folders/{root_id}").json()
    assert [entry["name"] for entry in listing["folders"]] == ["Plans"]
    [entry] = listing["files"]
    assert (entry["id"], entry["name"], entry["version"], entry["file_id"]) == (
        str(file_id),
        "plan.md",
        1,
        published.file_id,
    )
    recent = _get(owner, "/library/recent?q=PLA&sort=name").json()
    assert [item["id"] for item in recent["items"]] == [str(file_id)]

    # The same 404 for another user's items as for missing ones.
    for path in (
        f"/library/folders/{root_id}",
        f"/library/folders/{folder['id']}",
        f"/library/files/{file_id}",
        f"/library/files/{uuid4()}",
    ):
        assert _get(stranger, path).status_code == 404
    for method, path, body in (
        ("PATCH", f"/library/files/{file_id}", {"name": "x.md"}),
        ("PATCH", f"/library/folders/{folder['id']}", {"name": "x"}),
        ("POST", "/library/folders", {"parent_id": folder["id"], "name": "x"}),
        ("POST", f"/library/files/{file_id}/versions/1/restore", None),
        ("POST", "/library/trash", _items("file", file_id)),
    ):
        assert _send(stranger, method, path, body).status_code == 404
    assert _get(stranger, "/library/root").json()["file_count"] == 0
    assert _get(stranger, "/library/recent").json()["items"] == []

    moved = _send(
        owner,
        "PATCH",
        f"/library/files/{file_id}",
        {"folder_id": folder["id"], "name": "roadmap.md"},
    ).json()
    assert (moved["folder_id"], moved["name"]) == (folder["id"], "roadmap.md")
    detail = _get(owner, f"/library/files/{file_id}").json()
    assert [crumb["name"] for crumb in detail["breadcrumb"]] == ["My Library", "Plans"]
    assert (
        _send(owner, "PATCH", f"/library/files/{file_id}", {"name": "x.txt"})
    ).status_code == 400


def test_a_chat_delete_keeps_its_files() -> None:
    owner = _user()
    chat_id = _chat(owner)
    published = _publish(chat_id, "keep.md")

    assert ChatSessionManager.hard_delete(
        chat_session=DATestChatSession(
            id=chat_id, persona_id=DEFAULT_PERSONA_ID, description=""
        ),
        user_performing_action=owner,
    )

    detail = _get(owner, f"/library/files/{published.artifact_id}").json()
    assert (detail["file"]["chat_id"], detail["file"]["version"]) == (None, 1)
    assert _get(owner, f"/chat/file/{published.file_id}").status_code == 200
    opened = _get(owner, f"/chat/artifacts/{published.artifact_id}").json()
    assert (opened["access"], opened["chat_id"]) == ("owner", None)
    # Agents still list the file of a deleted chat.
    assert _agent_listing(owner, published.artifact_id).chat_id is None


def test_an_upload_is_a_new_file_that_never_changes() -> None:
    owner, other = _user(), _user()
    first = _upload(owner, "data.csv", b"a,b\n1,2\n")
    assert first.status_code == 200, first.text
    uploaded = first.json()
    assert (uploaded["name"], uploaded["uploaded"], uploaded["chat_id"]) == (
        "data.csv",
        True,
        None,
    )
    # The same name makes a second file, never a version.
    second = _upload(owner, "data.csv", b"c,d\n").json()
    assert (second["name"], second["version"]) == ("data (2).csv", 1)
    assert _get(owner, f"/chat/file/{uploaded['file_id']}").content == b"a,b\n1,2\n"
    assert _get(other, f"/chat/file/{uploaded['file_id']}").status_code != 200

    # Nothing adds a version: not a person's restore, not an agent's save.
    restore = _send(
        owner,
        "POST",
        f"/library/files/{uploaded['id']}/versions/1/restore",
        {"expected_version": 1},
    )
    assert restore.status_code == 400
    try:
        save_chat_artifact(
            b"changed",
            name="data.csv",
            mime_type="text/csv",
            title=None,
            thumbnail=None,
            preview_pdf=None,
            target=ArtifactById(artifact_id=UUID(uploaded["id"])),
        )
    except LibraryInvalidOperation:
        pass
    else:
        raise AssertionError("A save added a version to an upload")
    assert (
        _get(owner, f"/library/files/{uploaded['id']}").json()["file"]["version"] == 1
    )
    listed = _agent_listing(owner, uploaded["id"])
    assert (listed.uploaded, listed.chat_id, listed.path) == (True, None, "data.csv")

    # A browser that does not know the type sends octet-stream; the name
    # gives the type.
    for name, expected in [
        ("notes.md", "text/markdown"),
        ("model.xlsx", SPREADSHEET_MIME_TYPE),
    ]:
        typed = _upload(
            owner, name, b"x", content_type="application/octet-stream"
        ).json()
        assert typed["mime_type"] == expected, typed

    # An upload goes only into the uploader's own folders.
    folder = _new_folder(owner, "Uploads")
    into = _upload(owner, "in.csv", b"x\n", folder).json()
    assert into["folder_id"] == str(folder)
    assert _upload(other, "in.csv", b"x\n", folder).status_code == 404


def test_a_chat_reader_opens_only_the_versions_that_chat_wrote() -> None:
    owner, reader = _user(), _user()
    shared_chat = _chat(owner, shared=True)
    other_chat = _chat(owner)
    first = _publish(shared_chat, "notes.md", b"v1\n")
    assert first.artifact_id is not None
    # Another chat writes v2 of the same file.
    second = save_chat_artifact(
        b"v2\n",
        name="notes.md",
        mime_type="text/markdown",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactById(artifact_id=first.artifact_id),
        writer_chat_session_id=other_chat,
    )

    assert _get(reader, f"/chat/file/{first.file_id}").status_code == 200
    assert _get(reader, f"/chat/file/{second.file_id}").status_code == 404
    assert _get(owner, f"/chat/file/{second.file_id}").status_code == 200
    opened = _get(reader, f"/chat/artifacts/{first.artifact_id}").json()
    assert (opened["version"], opened["access"]) == (1, "chat_reader")
    assert (
        _get(reader, f"/chat/artifacts/{first.artifact_id}?version=2").status_code
        == 404
    )
    session = _get(reader, f"/chat/get-chat-session/{shared_chat}?is_shared=true")
    [listed] = session.json()["published_files"]
    assert (listed["file_id"], listed["version"]) == (first.file_id, 1)

    _share(other_chat)
    by_number = _get(reader, f"/chat/artifacts/{first.artifact_id}?version=2").json()
    assert (by_number["version"], by_number["access"]) == (2, "file_only")

    # A trashed file is the owner's alone.
    assert (
        _send(owner, "POST", "/library/trash", _items("file", first.artifact_id))
    ).status_code == 200
    assert _get(reader, f"/chat/file/{first.file_id}").status_code == 404
    assert _get(reader, f"/chat/artifacts/{first.artifact_id}").status_code == 404
    session = _get(reader, f"/chat/get-chat-session/{shared_chat}?is_shared=true")
    assert session.json()["published_files"] == []
    assert _get(owner, f"/chat/file/{first.file_id}").status_code == 200


def test_trash_restore_and_delete_forever() -> None:
    owner = _user()
    chat_id = _chat(owner)
    published = _publish(chat_id, "report.md")
    file_id = published.artifact_id
    root_id = _get(owner, "/library/root").json()["folder"]["id"]
    folder = _send(owner, "POST", "/library/folders", {"name": "Reports"}).json()
    inner = _send(
        owner, "POST", "/library/folders", {"parent_id": folder["id"], "name": "Q3"}
    ).json()
    _send(owner, "PATCH", f"/library/files/{file_id}", {"folder_id": inner["id"]})
    # A move into its own subtree is refused.
    assert (
        _send(
            owner,
            "PATCH",
            f"/library/folders/{folder['id']}",
            {"parent_id": inner["id"]},
        )
    ).status_code == 400

    assert (
        _send(owner, "POST", "/library/trash", _items("folder", folder["id"]))
    ).status_code == 200
    trash = _get(owner, "/library/trash").json()
    assert [entry["id"] for entry in trash["folders"]] == [folder["id"]]
    assert trash["files"] == []
    assert _get(owner, "/library/recent").json()["items"] == []
    # A trashed folder's page is read only: its state, and nothing listed.
    trashed = _get(owner, f"/library/folders/{inner['id']}").json()
    assert trashed["folder"]["trashed_at"] is not None
    assert (trashed["folders"], trashed["files"], trashed["next_cursor"]) == (
        [],
        [],
        None,
    )
    assert [crumb["id"] for crumb in trashed["breadcrumb"]] == [
        root_id,
        folder["id"],
        inner["id"],
    ]
    # The trash freed the VM path: a new publish there is a new file.
    republished = _publish(chat_id, "report.md")
    assert republished.artifact_id != file_id

    assert (
        _send(owner, "POST", "/library/trash/restore", _items("folder", folder["id"]))
    ).status_code == 200
    detail = _get(owner, f"/library/files/{file_id}").json()
    assert detail["file"]["trashed_at"] is None
    assert [crumb["id"] for crumb in detail["breadcrumb"]] == [
        root_id,
        folder["id"],
        inner["id"],
    ]

    # A file whose folder is still in the Trash comes back to the root, under
    # a free name, which the response names.
    _send(owner, "POST", "/library/trash", _items("file", file_id))
    _send(owner, "POST", "/library/trash", _items("folder", folder["id"]))
    response = _send(owner, "POST", "/library/trash/restore", _items("file", file_id))
    assert response.json() == {
        "items": [{"kind": "file", "id": str(file_id), "name": "report (2).md"}]
    }
    restored = _get(owner, f"/library/files/{file_id}").json()["file"]
    assert (restored["folder_id"], restored["name"]) == (root_id, "report (2).md")

    _send(owner, "POST", "/library/trash", _items("file", file_id))
    assert (
        _send(owner, "DELETE", "/library/trash", _items("file", file_id))
    ).status_code == 200
    assert (
        _send(owner, "DELETE", "/library/trash", _items("folder", folder["id"]))
    ).status_code == 200
    assert _get(owner, f"/library/files/{file_id}").status_code == 404
    assert _get(owner, f"/library/folders/{folder['id']}").status_code == 404
    assert not _stored(published.file_id)
    assert _get(owner, "/library/trash").json() == {
        "folders": [],
        "files": [],
        "next_cursor": None,
    }


def test_an_item_trashed_with_its_folder_restores_alone() -> None:
    owner = _user()
    published = _publish(_chat(owner), "inside.md")
    file_id = published.artifact_id
    root_id = UUID(_get(owner, "/library/root").json()["folder"]["id"])
    outer = _new_folder(owner, "Outer")
    inner = _new_folder(owner, "Inner", outer)
    deep = _new_folder(owner, "Deep", inner)
    _send(owner, "PATCH", f"/library/files/{file_id}", {"folder_id": str(inner)})
    assert (
        _send(owner, "POST", "/library/trash", _items("folder", outer))
    ).status_code == 200

    # The file went with Outer; its page offers Restore, which takes it to
    # the root, because its folder is still in the Trash.
    response = _send(owner, "POST", "/library/trash/restore", _items("file", file_id))
    assert response.status_code == 200, response.text
    restored = _get(owner, f"/library/files/{file_id}").json()["file"]
    assert (restored["folder_id"], restored["trashed_at"]) == (str(root_id), None)

    # Inner comes back alone too, with what went to the Trash with it.
    response = _send(owner, "POST", "/library/trash/restore", _items("folder", inner))
    assert response.status_code == 200, response.text
    assert _ancestors(inner) == [root_id]
    assert _ancestors(deep) == [root_id, inner]
    assert _get(owner, f"/library/folders/{deep}").json()["folder"]["trashed_at"] is (
        None
    )
    assert _get(owner, f"/library/folders/{outer}").json()["folder"]["trashed_at"]
    # A live item is not in the Trash.
    assert (
        _send(owner, "POST", "/library/trash/restore", _items("file", file_id))
    ).status_code == 400


def test_a_rename_keeps_the_extension() -> None:
    owner = _user()
    file_id = _publish(_chat(owner), "plan.md").artifact_id

    def rename(name: str) -> httpx.Response:
        return _send(owner, "PATCH", f"/library/files/{file_id}", {"name": name})

    refused = rename("plan.txt")
    assert refused.status_code == 400
    assert "must end in '.md'" in refused.text
    assert "no name before its extension" in rename(".md").text
    assert rename("plan").status_code == 400
    # The extension matches in any case.
    renamed = rename("Roadmap.MD")
    assert (renamed.status_code, renamed.json()["name"]) == (200, "Roadmap.MD")


def test_searchable_and_the_recent_search() -> None:
    owner = _user()
    chat_id = _chat(owner)
    ids = [_publish(chat_id, f"memo-{index}.md").artifact_id for index in range(3)]
    _publish(chat_id, "other.md")

    # Search pages like the folder lists, newest change first.
    pages = _all_pages(owner, "/library/recent?q=MEMO&limit=2")
    assert [len(page["items"]) for page in pages] == [2, 1]
    assert [item["id"] for page in pages for item in page["items"]] == [
        str(file_id) for file_id in reversed(ids)
    ]
    by_name = _all_pages(owner, "/library/recent?q=memo&sort=name&limit=2")
    assert [item["name"] for page in by_name for item in page["items"]] == [
        "memo-0.md",
        "memo-1.md",
        "memo-2.md",
    ]

    def status(file_id: UUID | None) -> str:
        with get_session_with_current_tenant() as db_session:
            return db_session.get_one(ChatArtifact, file_id).index_status

    off = _send(owner, "PATCH", f"/library/files/{ids[0]}", {"searchable": False})
    assert off.json()["searchable"] is False
    assert status(ids[0]) == "REMOVED"
    on = _send(owner, "PATCH", f"/library/files/{ids[0]}", {"searchable": True})
    assert on.json()["searchable"] is True
    assert status(ids[0]) in ("PENDING", "INDEXED")


def test_adopt_deletes_placed_files_without_a_version() -> None:
    """An old-code hard chat delete during a rolling deploy deletes a
    chat's versions but leaves a file that new code placed."""
    owner = _user()
    kept = _publish(_chat(owner), "kept.md")
    orphan = _publish(_chat(owner), "orphan.md")
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            delete(ChatArtifactVersion).where(
                ChatArtifactVersion.artifact_id == orphan.artifact_id
            )
        )
        db_session.commit()
        adopted = adopt_unplaced_files(db_session)
    assert orphan.artifact_id in adopted.deleted_ids
    assert kept.artifact_id not in adopted.deleted_ids
    with get_session_with_current_tenant() as db_session:
        assert db_session.get(ChatArtifact, orphan.artifact_id) is None
        assert db_session.get(ChatArtifact, kept.artifact_id) is not None


def _ancestors(folder_id: object) -> list[UUID]:
    with get_session_with_current_tenant() as db_session:
        return list(
            db_session.get_one(LibraryFolder, UUID(str(folder_id))).ancestor_ids
        )


def _new_folder(user: DATestUser, name: str, parent_id: object = None) -> UUID:
    response = _send(
        user,
        "POST",
        "/library/folders",
        {"name": name, "parent_id": None if parent_id is None else str(parent_id)},
    )
    assert response.status_code == 200, response.text
    return UUID(response.json()["id"])


def test_a_folder_move_and_restore_keep_the_paths_below_it() -> None:
    owner = _user()
    published = _publish(_chat(owner), "deep.md")
    file_id = published.artifact_id
    root_id = UUID(_get(owner, "/library/root").json()["folder"]["id"])
    target = _new_folder(owner, "Target")
    parent = _new_folder(owner, "Parent")
    child = _new_folder(owner, "Child", parent)
    grandchild = _new_folder(owner, "Grandchild", child)
    _send(owner, "PATCH", f"/library/files/{file_id}", {"folder_id": str(grandchild)})

    moved = _send(
        owner, "PATCH", f"/library/folders/{parent}", {"parent_id": str(target)}
    )
    assert moved.status_code == 200, moved.text
    assert _ancestors(child) == [root_id, target, parent]
    assert _ancestors(grandchild) == [root_id, target, parent, child]
    assert [
        crumb["id"]
        for crumb in _get(owner, f"/library/files/{file_id}").json()["breadcrumb"]
    ] == [str(folder) for folder in (root_id, target, parent, child, grandchild)]

    # Searchable off on the moved folder reaches the file below.
    _send(owner, "PATCH", f"/library/folders/{parent}", {"searchable": False})
    with get_session_with_current_tenant() as db_session:
        assert db_session.get_one(ChatArtifact, file_id).index_status == "REMOVED"
    _send(owner, "PATCH", f"/library/folders/{parent}", {"searchable": True})

    # Its old folder is in the Trash, so the restore moves it to the root.
    _send(owner, "POST", "/library/trash", _items("folder", parent))
    _send(owner, "POST", "/library/trash", _items("folder", target))
    restored = _send(owner, "POST", "/library/trash/restore", _items("folder", parent))
    assert restored.status_code == 200, restored.text
    assert _ancestors(child) == [root_id, parent]
    assert _ancestors(grandchild) == [root_id, parent, child]

    # A trash of the parent reaches every folder and file below it, and a
    # delete forever removes them all.
    _send(owner, "POST", "/library/trash", _items("folder", parent))
    assert _get(owner, f"/library/files/{file_id}").json()["file"]["trashed_at"]
    with get_session_with_current_tenant() as db_session:
        assert db_session.get_one(LibraryFolder, grandchild).trash_root_id == parent
    deleted = _send(owner, "DELETE", "/library/trash", _items("folder", parent))
    assert deleted.status_code == 200, deleted.text
    with get_session_with_current_tenant() as db_session:
        for folder in (parent, child, grandchild):
            assert db_session.get(LibraryFolder, folder) is None
    assert not _stored(published.file_id)


def _all_pages(user: DATestUser, path: str) -> list[dict[str, Any]]:
    pages: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        separator = "&" if "?" in path else "?"
        page_path = path if cursor is None else f"{path}{separator}cursor={cursor}"
        response = _get(user, page_path)
        assert response.status_code == 200, response.text
        pages.append(response.json())
        cursor = pages[-1]["next_cursor"]
        if cursor is None:
            return pages


def test_a_folder_and_the_trash_list_in_pages() -> None:
    owner = _user()
    chat_id = _chat(owner)
    folder = _new_folder(owner, "Paged")
    sub_names = ["b", "A", "c"]
    for name in sub_names:
        _new_folder(owner, name, folder)
    file_names = ["z.md", "y.md", "X.md"]
    file_ids = []
    for name in file_names:
        file_id = _publish(chat_id, name).artifact_id
        _send(owner, "PATCH", f"/library/files/{file_id}", {"folder_id": str(folder)})
        file_ids.append(file_id)

    by_name = _all_pages(owner, f"/library/folders/{folder}?sort=name&limit=2")
    assert [len(page["folders"]) + len(page["files"]) for page in by_name] == [
        2,
        2,
        2,
    ]
    assert [f["name"] for page in by_name for f in page["folders"]] == ["A", "b", "c"]
    assert [f["name"] for page in by_name for f in page["files"]] == [
        "X.md",
        "y.md",
        "z.md",
    ]
    # Newest change first: the last publish is the newest.
    recent = _all_pages(owner, f"/library/folders/{folder}?limit=4")
    assert [f["id"] for page in recent for f in page["files"]] == [
        str(file_id) for file_id in reversed(file_ids)
    ]
    assert _get(owner, f"/library/folders/{folder}?cursor=x").status_code == 400

    for file_id in file_ids:
        _send(owner, "POST", "/library/trash", _items("file", file_id))
    _send(owner, "POST", "/library/trash", _items("folder", folder))
    trash = _all_pages(owner, "/library/trash?limit=2")
    assert [f["id"] for page in trash for f in page["folders"]] == [str(folder)]
    assert [f["id"] for page in trash for f in page["files"]] == [
        str(file_id) for file_id in reversed(file_ids)
    ]


def test_a_version_restore_adds_a_newest_version() -> None:
    owner = _user()
    chat_id = _chat(owner)
    first = _publish(chat_id, "draft.md", b"one\n")
    _publish(chat_id, "draft.md", b"two\n")

    stale = _send(
        owner,
        "POST",
        f"/library/files/{first.artifact_id}/versions/1/restore",
        {"expected_version": 1},
    )
    assert stale.status_code == 409
    detail = _send(
        owner,
        "POST",
        f"/library/files/{first.artifact_id}/versions/1/restore",
        {"expected_version": 2},
    ).json()
    assert [version["version"] for version in detail["versions"]] == [3, 2, 1]
    newest = detail["versions"][0]
    assert (newest["version_reason"], newest["chat_id"]) == ("Restored v1", None)


def test_a_user_delete_purges_their_library(admin_user: DATestUser) -> None:
    leaver = _user()
    published = _publish(_chat(leaver), "mine.md")
    _send(leaver, "POST", "/library/folders", {"name": "Stuff"})

    UserManager.set_status(leaver, False, user_performing_action=admin_user)
    response = client.request(
        "DELETE",
        f"{API_SERVER_URL}/manage/admin/delete-user",
        json={"user_email": leaver.email},
        headers=admin_user.headers,
    )
    assert response.status_code == 200, response.text

    with get_session_with_current_tenant() as db_session:
        assert db_session.get(ChatArtifact, published.artifact_id) is None
        assert (
            db_session.scalars(
                select(LibraryFolder.id).where(
                    LibraryFolder.root_id == library_root_id(UUID(leaver.id))
                )
            ).all()
            == []
        )
    assert not _stored(published.file_id)
