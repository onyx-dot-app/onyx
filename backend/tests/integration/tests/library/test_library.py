"""The Library: the /library routes are owner only, files outlive their
chats, a shared chat's readers open only the versions that chat wrote, and
delete and user delete keep the drive consistent."""

from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, select, update

from onyx.chat.mention_models import FileMention, RecordedFileMention
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.db.chat import get_user_published_files_by_id, save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ChatSessionSharedStatus
from onyx.db.library import (
    LibraryNotFound,
    adopt_unplaced_files,
    library_root_id,
    rename_library_file__no_commit,
)
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatMessage,
    ChatSession,
    FileRecord,
    LibraryFolder,
)
from onyx.file_processing.file_types import SPREADSHEET_MIME_TYPE
from onyx.library.linked_files import mentionable_library_files
from onyx.library.models import (
    ArtifactAtPath,
    ArtifactById,
    PublishedFile,
)
from onyx.llm.cancellation import CancellationSignal
from onyx.tools.models import ToolCallException
from onyx.tools.tool_implementations.sandbox import artifact_operations
from onyx.tools.tool_implementations.sandbox.models import (
    LibraryListArguments,
    LibraryListFilters,
    LibraryReadArguments,
    ManageLibraryArguments,
)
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
    own_folder = str(_new_folder(stranger, "Mine"))
    for path in (
        f"/library/folders/{root_id}",
        f"/library/folders/{folder['id']}",
        f"/library/files/{file_id}",
        f"/library/files/{uuid4()}",
        f"/chat/file/{published.file_id}",
        f"/chat/artifacts/{file_id}",
        f"/chat/artifacts/{file_id}?version=1",
    ):
        assert _get(stranger, path).status_code == 404, path
    for method, path, body in (
        ("PATCH", f"/library/files/{file_id}", {"name": "x.md"}),
        ("PATCH", f"/library/files/{file_id}", {"folder_id": folder["id"]}),
        ("PATCH", f"/library/files/{file_id}", {"folder_id": own_folder}),
        ("PATCH", f"/library/files/{file_id}", {"searchable": False}),
        ("PATCH", f"/library/folders/{folder['id']}", {"name": "x"}),
        ("PATCH", f"/library/folders/{folder['id']}", {"parent_id": own_folder}),
        ("PATCH", f"/library/folders/{own_folder}", {"parent_id": folder["id"]}),
        ("PATCH", f"/library/folders/{folder['id']}", {"searchable": False}),
        ("POST", "/library/folders", {"parent_id": folder["id"], "name": "x"}),
        ("POST", "/library/folders", {"parent_id": root_id, "name": "x"}),
        ("POST", f"/library/files/{file_id}/versions/1/restore", None),
        ("POST", "/library/delete", _items("file", file_id)),
        ("POST", "/library/delete", _items("folder", folder["id"])),
    ):
        response = _send(stranger, method, path, body)
        assert response.status_code == 404, (method, path, body, response.text)
    for target in (folder["id"], root_id):
        assert _upload(stranger, "in.csv", b"x\n", target).status_code == 404
    unchanged = _get(owner, f"/library/files/{file_id}").json()
    assert (
        unchanged["file"]["name"],
        unchanged["file"]["folder_id"],
        unchanged["file"]["searchable"],
        len(unchanged["versions"]),
    ) == ("plan.md", root_id, True, 1)
    kept = _get(owner, f"/library/folders/{folder['id']}").json()["folder"]
    assert (kept["name"], kept["parent_id"]) == ("Plans", root_id)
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


def test_an_upload_is_a_new_file_that_takes_versions() -> None:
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

    # A chat that edits the upload adds v2, and a restore of v1 adds v3, as
    # for a file that a chat made.
    edited = save_chat_artifact(
        b"changed\n",
        name="data.csv",
        mime_type="text/csv",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactById(artifact_id=UUID(uploaded["id"])),
        writer_user_id=UUID(owner.id),
    )
    assert edited.version == 2
    restore = _send(
        owner,
        "POST",
        f"/library/files/{uploaded['id']}/versions/1/restore",
        {"expected_version": 2},
    )
    assert restore.status_code == 200, restore.text
    newest = _get(owner, f"/library/files/{uploaded['id']}").json()["file"]
    assert newest["version"] == 3
    assert _get(owner, f"/chat/file/{newest['file_id']}").content == b"a,b\n1,2\n"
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
    owner, reader, other = _user(), _user(), _user()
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
    # Library sharing is separate from chat sharing: a file of another drive
    # stays closed to the chat's readers. The database builds that file.
    moved = _publish(shared_chat, "moved.md")
    _new_folder(other, "Made")
    other_root = library_root_id(UUID(other.id))
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == moved.artifact_id)
            .values(folder_id=other_root, root_id=other_root)
        )
        db_session.commit()
    for path in (
        f"/chat/file/{moved.file_id}",
        f"/chat/artifacts/{moved.artifact_id}",
        f"/chat/artifacts/{moved.artifact_id}?version=1",
    ):
        assert _get(reader, path).status_code == 404, path
    opened = _get(other, f"/chat/artifacts/{moved.artifact_id}").json()
    assert (opened["access"], opened["version"]) == ("owner", 1)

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

    # A deleted file is gone for everyone.
    assert (
        _send(owner, "POST", "/library/delete", _items("file", first.artifact_id))
    ).status_code == 200
    assert _get(reader, f"/chat/file/{first.file_id}").status_code == 404
    assert _get(reader, f"/chat/artifacts/{first.artifact_id}").status_code == 404
    session = _get(reader, f"/chat/get-chat-session/{shared_chat}?is_shared=true")
    assert session.json()["published_files"] == []
    assert _get(owner, f"/chat/artifacts/{first.artifact_id}").status_code == 404


def test_a_delete_is_permanent() -> None:
    owner, stranger = _user(), _user()
    chat_id = _chat(owner)
    published = _publish(chat_id, "report.md")
    file_id = published.artifact_id
    root_id = _get(owner, "/library/root").json()["folder"]["id"]

    # Another user's item is the same 404 as a missing one, and stays.
    assert (
        _send(stranger, "POST", "/library/delete", _items("file", file_id))
    ).status_code == 404
    assert (
        _send(owner, "POST", "/library/delete", _items("folder", root_id))
    ).status_code == 400

    # A file delete removes the file, every version and its stored files.
    assert (
        _send(owner, "POST", "/library/delete", _items("file", file_id))
    ).status_code == 200
    assert _get(owner, f"/library/files/{file_id}").status_code == 404
    assert not _stored(published.file_id)
    assert _get(owner, "/library/root").json()["file_count"] == 0
    # The delete freed the VM path: a new publish there is a new file.
    republished = _publish(chat_id, "report.md")
    assert republished.artifact_id != file_id

    # A folder delete removes every folder and file below it.
    folder = _new_folder(owner, "Reports")
    inner = _new_folder(owner, "Q3", folder)
    _send(
        owner,
        "PATCH",
        f"/library/files/{republished.artifact_id}",
        {"folder_id": str(inner)},
    )
    assert (
        _send(owner, "POST", "/library/delete", _items("folder", folder))
    ).status_code == 200
    for path in (
        f"/library/folders/{folder}",
        f"/library/folders/{inner}",
        f"/library/files/{republished.artifact_id}",
    ):
        assert _get(owner, path).status_code == 404
    assert not _stored(republished.file_id)
    root = _get(owner, "/library/root").json()
    assert (root["folder_count"], root["file_count"]) == (0, 0)

    # The Trash routes are gone.
    assert _get(owner, "/library/trash").status_code in (404, 405)
    for method, path in (
        ("POST", "/library/trash"),
        ("DELETE", "/library/trash"),
        ("POST", "/library/trash/restore"),
    ):
        assert (_send(owner, method, path, _items("file", file_id))).status_code in (
            404,
            405,
        )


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


def test_a_folder_move_keeps_the_paths_below_it() -> None:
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

    # A delete of the moved folder removes every folder and file below it,
    # and leaves its new parent.
    deleted = _send(owner, "POST", "/library/delete", _items("folder", parent))
    assert deleted.status_code == 200, deleted.text
    with get_session_with_current_tenant() as db_session:
        for folder in (parent, child, grandchild):
            assert db_session.get(LibraryFolder, folder) is None
        assert db_session.get(ChatArtifact, file_id) is None
        assert db_session.get(LibraryFolder, target) is not None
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


def test_a_folder_lists_in_pages() -> None:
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


def _manage(user: DATestUser, operation: dict[str, Any]) -> str:
    """The agent's manage tool with one operation: the error of a refused
    one, or "" when it succeeds."""
    try:
        artifact_operations.manage(
            UUID(user.id),
            CancellationSignal(),
            ManageLibraryArguments.model_validate({"operations": [operation]}),
            conflict_message=str,
        )
    except ToolCallException as error:
        return error.llm_facing_message
    return ""


def _agent_read(user: DATestUser, artifact_id: object) -> None:
    artifact_operations.read(
        UUID(user.id),
        LibraryReadArguments.model_validate(
            {"read": [{"library_file_id": str(artifact_id)}]}
        ),
    )


def test_an_unplaced_file_stays_its_creators() -> None:
    """A file that old code inserted has no folder until the adopt beat
    places it. Its creator keeps what they had: open, list, an agent's read
    and rename, but no /library route. A second session holds a KEY SHARE
    lock on the row, so the beat (FOR UPDATE SKIP LOCKED) does not place it
    meanwhile; the rename runs in that session."""
    owner, stranger = _user(), _user()
    published = _publish(_chat(owner), "old.md")
    file_id = published.artifact_id
    assert file_id is not None
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == file_id)
            .values(folder_id=None, root_id=None)
        )
        db_session.commit()
    with get_session_with_current_tenant() as holder:
        holder.execute(
            select(ChatArtifact.id)
            .where(ChatArtifact.id == file_id)
            .with_for_update(key_share=True)
        )
        opened = _get(owner, f"/chat/artifacts/{file_id}").json()
        assert (opened["access"], opened["version"]) == ("owner", 1)
        assert _get(owner, f"/chat/file/{published.file_id}").status_code == 200
        assert _get(owner, f"/library/files/{file_id}").status_code == 404
        assert _agent_listing(owner, file_id).library_file_id == file_id
        _agent_read(owner, file_id)
        for path in (
            f"/chat/artifacts/{file_id}",
            f"/chat/file/{published.file_id}",
        ):
            assert _get(stranger, path).status_code == 404
        with pytest.raises(ToolCallException):
            _agent_read(stranger, file_id)

        with pytest.raises(LibraryNotFound):
            rename_library_file__no_commit(
                holder, UUID(stranger.id), file_id, "theirs.md"
            )
        rename_library_file__no_commit(holder, UUID(owner.id), file_id, "renamed.md")
        holder.expire_all()
        assert holder.get_one(ChatArtifact, file_id).name == "renamed.md"
        holder.rollback()


def test_the_agent_tools_refuse_a_second_user() -> None:
    owner, stranger = _user(), _user()
    published = _publish(_chat(owner), "private.md")
    file_id = published.artifact_id
    theirs = _publish(_chat(stranger), "theirs.md")
    folder, own_folder = (
        str(_new_folder(owner, "Private")),
        str(_new_folder(stranger, "Mine")),
    )
    target = {"library_file_id": str(file_id)}

    with pytest.raises(ToolCallException):
        _agent_read(stranger, file_id)
    with pytest.raises(ToolCallException):
        artifact_operations.list_artifacts(
            UUID(stranger.id), LibraryListArguments(folder_id=UUID(folder))
        )
    for operation in (
        {"operation": "rename", "target": target, "new_name": "x.md"},
        *(
            {"operation": "move", "target": moved, "folder_id": into}
            for moved, into in (
                (target, own_folder),
                (target, folder),
                ({"kind": "folder", "folder_id": folder}, own_folder),
                ({"kind": "folder", "folder_id": own_folder}, folder),
            )
        ),
        {
            "operation": "update",
            "library_file_id": str(file_id),
            "file_uri": {"file_id": theirs.file_id},
        },
        {
            "operation": "restore_version",
            "library_file_id": str(file_id),
            "version_number": 1,
        },
        {"operation": "delete", "target": target},
        {"operation": "create_folder", "name": "x", "parent_folder_id": folder},
    ):
        error = _manage(stranger, operation).lower()
        assert "not found" in error or "no published file" in error, operation

    detail = _get(owner, f"/library/files/{file_id}").json()
    assert (detail["file"]["name"], len(detail["versions"])) == ("private.md", 1)
    listing = _get(owner, f"/library/folders/{folder}").json()
    assert (listing["folder"]["parent_id"], listing["folders"]) == (
        detail["file"]["folder_id"],
        [],
    )


def test_a_message_links_only_library_files_that_its_user_can_read() -> None:
    """A file mention is recorded with the file's own name; a file of
    another user is left out."""
    owner, other = _user(), _user()
    mine = _upload(owner, "plan.md", b"plan\n").json()
    theirs = _upload(other, "secret.md", b"secret\n").json()

    with get_session_with_current_tenant() as db_session:
        records = mentionable_library_files(
            UUID(owner.id),
            [
                [
                    FileMention(library_file_id=UUID(mine["id"]), name="old"),
                    FileMention(library_file_id=UUID(theirs["id"])),
                ]
            ],
            db_session,
        )
    assert records == {
        UUID(mine["id"]): RecordedFileMention(
            library_file_id=UUID(mine["id"]), name="plan.md"
        )
    }


def test_edit_in_chat_opens_the_users_newest_chat_with_the_file() -> None:
    """The file's details name the user's newest chat that wrote a version
    of the file or mentioned it; another user's chat and a deleted chat do
    not count."""
    owner, other = _user(), _user()
    made_in = _chat(owner)
    published = _publish(made_in, "plan.md")
    file_id = published.artifact_id
    if file_id is None:
        raise RuntimeError("Bug: a publish has a file id")

    def latest() -> str | None:
        return _get(owner, f"/library/files/{published.artifact_id}").json()[
            "latest_chat_id"
        ]

    def mention(chat_id: UUID) -> None:
        with get_session_with_current_tenant() as db_session:
            db_session.add(
                ChatMessage(
                    chat_session_id=chat_id,
                    message="Edit @plan.md",
                    token_count=2,
                    message_type=MessageType.USER,
                    mentions=[
                        RecordedFileMention(library_file_id=file_id, name="plan.md")
                    ],
                )
            )
            db_session.commit()

    assert latest() == str(made_in)
    asked_in = _chat(owner)
    mention(asked_in)
    assert latest() == str(asked_in)
    mention(_chat(other))
    assert latest() == str(asked_in)
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(ChatSession).where(ChatSession.id == asked_in).values(deleted=True)
        )
        db_session.commit()
    assert latest() == str(made_in)


def test_the_recent_files_filter_by_source_and_type() -> None:
    owner = _user()
    made = _publish(_chat(owner), "notes.md")
    sheet = _upload(owner, "data.csv", b"a\n").json()
    other = _upload(owner, "archive.zip", b"x").json()

    def listed(**params: str) -> list[str]:
        query = "&".join(f"{key}={value}" for key, value in params.items())
        page = _get(owner, f"/library/recent?{query}")
        assert page.status_code == 200, page.text
        return [item["id"] for item in page.json()["items"]]

    assert listed(source="CHAT") == [str(made.artifact_id)]
    assert listed(source="UPLOAD") == [other["id"], sheet["id"]]
    assert listed(category="sheet") == [sheet["id"]]
    assert listed(category="report") == [str(made.artifact_id)]
    assert listed(category="other") == [other["id"]]
    assert listed(source="CHAT", category="sheet") == []
    assert _get(owner, "/library/recent?category=video").status_code == 422


def test_the_recent_files_filter_by_the_chat_that_wrote_them() -> None:
    """A chat's files are those it made and those it wrote a version of."""
    owner = _user()
    chat, other_chat = _chat(owner), _chat(owner)
    made = _publish(chat, "made.md")
    edited = _publish(other_chat, "edited.md")
    _publish(other_chat, "theirs.md")
    assert edited.artifact_id is not None
    save_chat_artifact(
        b"v2\n",
        name="edited.md",
        mime_type="text/markdown",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactById(artifact_id=edited.artifact_id),
        writer_chat_session_id=chat,
    )

    page = _get(owner, f"/library/recent?chat_id={chat}")
    assert page.status_code == 200, page.text
    assert [item["id"] for item in page.json()["items"]] == [
        str(edited.artifact_id),
        str(made.artifact_id),
    ]
    stranger = _get(_user(), f"/library/recent?chat_id={chat}")
    assert stranger.json()["items"] == []
