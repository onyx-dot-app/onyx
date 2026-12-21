"""A user delete deletes the user's drive (D4). Files of the user in other
drives stay, with no user, and keep their blobs."""

from collections.abc import Callable
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select, update

from onyx.db.chat import save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.library_folders import create_folder, get_live_folder
from onyx.db.library_types import OnConflict
from onyx.db.models import ChatArtifact, FileRecord, LibraryFolder
from onyx.file_store.file_store import get_default_file_store
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactInFolder,
    PublishedFile,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.library import LibraryManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser


def _delete_user(user: DATestUser, admin: DATestUser) -> httpx.Response:
    return client.request(
        "DELETE",
        f"{API_SERVER_URL}/manage/admin/delete-user",
        json={"user_email": user.email},
        headers=admin.headers,
    )


def _root_id(user: DATestUser) -> UUID:
    drives = LibraryManager.create_drives(user)
    assert len(drives) == 1
    return drives[0].id


def _add_folder(parent_id: UUID, name: str, actor: DATestUser) -> UUID:
    with get_session_with_current_tenant() as db_session:
        parent = get_live_folder(db_session, parent_id)
        folder_id = create_folder(
            db_session, parent=parent, name=name, actor_id=UUID(actor.id)
        ).id
        db_session.commit()
    return folder_id


def _add_file(folder_id: UUID, name: str, actor: DATestUser) -> PublishedFile:
    saved = save_chat_artifact(
        f"content of {name}".encode(),
        name=name,
        mime_type="text/markdown",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactInFolder(
            folder_id=folder_id, name=name, on_conflict=OnConflict.ASK
        ),
        actor_user_id=UUID(actor.id),
    )
    assert saved.artifact_id is not None
    return saved


def _set_user(saved: PublishedFile, user: DATestUser) -> None:
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == saved.artifact_id)
            .values(user_id=UUID(user.id))
        )
        db_session.commit()


def test_user_delete_deletes_the_drive(
    admin_user: DATestUser, user_factory: Callable[[], DATestUser]
) -> None:
    # The test deletes the leaver itself, so user_factory does not make it.
    leaver = UserManager.create(name=f"leaver_{uuid4().hex[:8]}")
    other = user_factory()
    deleted_leaver = False
    try:
        leaver_root = _root_id(leaver)
        team = _add_folder(leaver_root, "Team", leaver)
        team_file = _add_file(team, "plan.md", leaver)
        private_file = _add_file(leaver_root, "solo.md", leaver)

        other_root = _root_id(other)
        inbox = _add_folder(other_root, "Inbox", other)
        from_leaver = _add_file(inbox, "from-leaver.md", other)
        others_file = _add_file(other_root, "mine.md", other)
        # A file of the leaver in another drive (a chat file moved there).
        _set_user(from_leaver, leaver)

        UserManager.set_status(leaver, False, admin_user)
        _delete_user(leaver, admin_user).raise_for_status()
        deleted_leaver = True
    finally:
        if not deleted_leaver:
            UserManager.set_status(leaver, False, admin_user)
            _delete_user(leaver, admin_user)

    deleted = [team_file, private_file]
    kept = [from_leaver, others_file]
    with get_session_with_current_tenant() as db_session:
        # The drive's files and folders are gone.
        assert not db_session.scalars(
            select(ChatArtifact.id).where(
                ChatArtifact.id.in_([saved.artifact_id for saved in deleted])
            )
        ).all()
        assert not db_session.scalars(
            select(LibraryFolder.id).where(LibraryFolder.id.in_([leaver_root, team]))
        ).all()
        # Their blobs are gone.
        assert not db_session.scalars(
            select(FileRecord.file_id).where(
                FileRecord.file_id.in_([saved.file_id for saved in deleted])
            )
        ).all()

        # The other drive keeps both files; the leaver's file has no user now.
        user_ids = dict(
            db_session.execute(
                select(ChatArtifact.id, ChatArtifact.user_id).where(
                    ChatArtifact.id.in_([saved.artifact_id for saved in kept])
                )
            )
            .tuples()
            .all()
        )
        assert set(user_ids) == {from_leaver.artifact_id, others_file.artifact_id}
        assert [
            user_id
            for artifact_id, user_id in user_ids.items()
            if artifact_id == from_leaver.artifact_id
        ] == [None]
        assert db_session.get(LibraryFolder, inbox) is not None

    file_store = get_default_file_store()
    for saved, name in ((from_leaver, "from-leaver.md"), (others_file, "mine.md")):
        assert file_store.read_file(saved.file_id).read() == (
            f"content of {name}".encode()
        )
