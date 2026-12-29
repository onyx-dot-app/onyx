"""save_chat_artifact into a Library folder: the version check, the name
conflict choices and the actor's role; list and restore versions."""

from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import delete_chat_artifact_files, save_chat_artifact
from onyx.db.enums import ChatArtifactIndexStatus
from onyx.db.library_access import library_findable
from onyx.db.library_delete import purge_items
from onyx.db.library_files import restore_version, upload_version
from onyx.db.library_folders import create_folder, move_items_for_user, update_item
from onyx.db.library_listing import library_children
from onyx.db.library_roots import get_or_create_my_files_root
from onyx.db.library_types import (
    ItemKind,
    LibraryItemRef,
    OnConflict,
)
from onyx.db.library_versions import list_versions
from onyx.db.library_views import file_view
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    FileRecord,
    LibraryFolder,
    User,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.server.features.library.models import LibraryFileView, LibraryVersionView
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactById,
    ArtifactInFolder,
    ArtifactVersionConflict,
    PublishedFile,
)
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


class Drive(BaseModel):
    owner: User
    root_id: UUID

    model_config = ConfigDict(arbitrary_types_allowed=True)


@pytest.fixture
def drive(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[Drive, None, None]:
    owner = make_test_user("library_files_owner")
    root_id = get_or_create_my_files_root(db_session, owner.id).id
    db_session.commit()
    try:
        yield Drive(owner=owner, root_id=root_id)
    finally:
        db_session.rollback()
        # Library files have no user, so the user teardown does not delete them.
        file_ids = db_session.scalars(
            select(ChatArtifactVersion.file_id)
            .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
            .where(ChatArtifact.root_id == root_id)
        ).all()
        if file_ids:
            delete_chat_artifact_files(file_ids)
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.root_id == root_id))
        db_session.execute(delete(LibraryFolder).where(LibraryFolder.id == root_id))
        db_session.commit()


def _save(
    actor: User,
    folder_id: UUID,
    name: str,
    on_conflict: OnConflict,
    *,
    content: bytes = b"content",
    expected_version: int | None = None,
) -> PublishedFile:
    return save_chat_artifact(
        content,
        name=name,
        mime_type="application/pdf",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactInFolder(
            folder_id=folder_id, name=name, on_conflict=on_conflict
        ),
        expected_version=expected_version,
        actor_user_id=actor.id,
    )


def test_new_file_takes_the_folder_columns_and_records_the_actor(
    db_session: Session, drive: Drive
) -> None:
    saved = _save(drive.owner, drive.root_id, "a.pdf", OnConflict.ASK)

    assert saved.version == 1
    assert saved.name == "a.pdf"
    assert saved.chat_id is None
    row = db_session.get(ChatArtifact, saved.artifact_id)
    assert row is not None
    assert row.folder_id == drive.root_id
    assert row.root_id == drive.root_id
    assert row.ancestor_ids == [drive.root_id]
    assert row.name == "a.pdf"
    version = db_session.get(ChatArtifactVersion, (saved.artifact_id, 1))
    assert version is not None
    assert version.created_by_user_id == drive.owner.id
    assert version.chat_session_id is None


def test_stale_expected_version_raises_a_conflict(
    db_session: Session, drive: Drive
) -> None:
    first = _save(drive.owner, drive.root_id, "a.pdf", OnConflict.ASK)
    _save(drive.owner, drive.root_id, "a.pdf", OnConflict.REPLACE, expected_version=1)

    with pytest.raises(ArtifactVersionConflict) as error:
        _save(
            drive.owner,
            drive.root_id,
            "a.pdf",
            OnConflict.REPLACE,
            expected_version=1,
        )

    assert error.value.current_version == 2
    versions = db_session.scalars(
        select(ChatArtifactVersion.version).where(
            ChatArtifactVersion.artifact_id == first.artifact_id
        )
    ).all()
    assert sorted(versions) == [1, 2]


def test_a_stale_upload_and_restore_give_the_same_conflict(
    db_session: Session, drive: Drive
) -> None:
    first = _save(drive.owner, drive.root_id, "a.md", OnConflict.ASK)
    if first.artifact_id is None:
        raise RuntimeError("A save into a folder sets the artifact")
    file_id = first.artifact_id
    _save(drive.owner, drive.root_id, "a.md", OnConflict.REPLACE, expected_version=1)

    refused: list[OnyxError] = []
    with pytest.raises(OnyxError) as upload:
        upload_version(
            db_session,
            drive.owner,
            file_id,
            b"late",
            upload_name="a.md",
            expected_version=1,
        )
    refused.append(upload.value)
    with pytest.raises(OnyxError) as restore:
        restore_version(db_session, drive.owner, file_id, 1, expected_version=1)
    refused.append(restore.value)

    for error in refused:
        assert error.error_code == OnyxErrorCode.CONFLICT
        assert error.extra is not None
        assert error.extra["current_version"] == 2
        current = LibraryFileView.model_validate(error.extra["current"])
        newest = LibraryVersionView.model_validate(error.extra["newest"])
        assert (current.id, current.newest_version) == (file_id, 2)
        assert newest.version == 2
    assert refused[0].extra == refused[1].extra
    assert [v.version for v in list_versions(db_session, file_id)] == [2, 1]


def test_another_user_cannot_save_and_nothing_is_written(
    db_session: Session, make_test_user: MakeTestUser, drive: Drive
) -> None:
    other = make_test_user("library_files_other")
    records_before = db_session.scalar(select(func.count()).select_from(FileRecord))

    with pytest.raises(OnyxError) as error:
        _save(other, drive.root_id, "a.pdf", OnConflict.ASK)
    assert error.value.error_code == OnyxErrorCode.NOT_FOUND

    db_session.expire_all()
    files = db_session.scalar(
        select(func.count())
        .select_from(ChatArtifact)
        .where(ChatArtifact.root_id == drive.root_id)
    )
    assert files == 0
    records_after = db_session.scalar(select(func.count()).select_from(FileRecord))
    assert records_after == records_before


def _save_by_id(
    actor: User, artifact_id: UUID | None, *, rename: bool = False
) -> PublishedFile:
    assert artifact_id is not None
    return save_chat_artifact(
        b"new content",
        name="b.pdf",
        mime_type="application/pdf",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactById(artifact_id=artifact_id),
        rename=rename,
        actor_user_id=actor.id,
    )


def test_a_users_version_of_a_chat_file_records_no_chat(
    db_session: Session, drive: Drive
) -> None:
    first = _save(drive.owner, drive.root_id, "a.pdf", OnConflict.ASK)
    chat = ChatSession(
        id=uuid4(), user_id=drive.owner.id, persona_id=DEFAULT_PERSONA_ID
    )
    db_session.add(chat)
    db_session.flush()
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == first.artifact_id)
        .values(chat_session_id=chat.id)
    )
    db_session.commit()

    second = _save_by_id(drive.owner, first.artifact_id)

    assert second.version == 2
    version = db_session.get(ChatArtifactVersion, (first.artifact_id, 2))
    assert version is not None
    assert version.chat_session_id is None
    assert version.created_by_user_id == drive.owner.id


def test_a_users_save_takes_no_rename(db_session: Session, drive: Drive) -> None:
    first = _save(drive.owner, drive.root_id, "a.pdf", OnConflict.ASK)

    with pytest.raises(ValueError):
        _save_by_id(drive.owner, first.artifact_id, rename=True)

    db_session.expire_all()
    row = db_session.get(ChatArtifact, first.artifact_id)
    assert row is not None
    assert row.name == "a.pdf"


def test_a_users_save_to_a_deleted_file_is_not_found(drive: Drive) -> None:
    first = _save(drive.owner, drive.root_id, "a.pdf", OnConflict.ASK)
    assert first.artifact_id is not None
    purge_items([LibraryItemRef(kind=ItemKind.FILE, id=first.artifact_id)])

    with pytest.raises(OnyxError) as error:
        _save_by_id(drive.owner, first.artifact_id)
    assert error.value.error_code == OnyxErrorCode.NOT_FOUND


def _read(file_id: str) -> bytes:
    return get_default_file_store().read_file(file_id).read()


def test_restore_copies_the_old_version_as_the_owners_newest(
    db_session: Session, make_test_user: MakeTestUser, drive: Drive
) -> None:
    first = _save(drive.owner, drive.root_id, "a.pdf", OnConflict.ASK, content=b"v1")
    _save(drive.owner, drive.root_id, "a.pdf", OnConflict.REPLACE, content=b"v2")
    assert first.artifact_id is not None
    other = make_test_user("library_files_restore_other")
    with pytest.raises(OnyxError) as refused:
        restore_version(db_session, other, first.artifact_id, 1, expected_version=2)
    assert refused.value.error_code == OnyxErrorCode.NOT_FOUND
    db_session.rollback()
    editor = drive.owner

    restored = restore_version(
        db_session, editor, first.artifact_id, 1, expected_version=2
    )

    assert restored.version == 3
    assert restored.name == "a.pdf"
    assert _read(restored.file_id) == b"v1"
    db_session.expire_all()
    version = db_session.get(ChatArtifactVersion, (first.artifact_id, 3))
    assert version is not None
    assert version.created_by_user_id == editor.id
    versions = list_versions(db_session, first.artifact_id)
    assert [v.version for v in versions] == [3, 2, 1]
    assert versions[0].created_by_email == editor.email
    assert versions[0].size == 2
    assert not versions[0].made_by_onyx
    assert versions[0].restored_from_version == 1
    assert versions[1].restored_from_version is None


def test_update_item_renames_and_hides_a_file(
    db_session: Session, drive: Drive
) -> None:
    saved = _save(drive.owner, drive.root_id, "a.pdf", OnConflict.ASK)
    assert saved.artifact_id is not None
    root = db_session.get(LibraryFolder, drive.root_id)
    assert root is not None
    team = create_folder(db_session, parent=root, name="Team", actor_id=drive.owner.id)
    db_session.commit()
    item = LibraryItemRef(kind=ItemKind.FILE, id=saved.artifact_id)

    move_items_for_user(db_session, drive.owner, [item], team.id)
    change = update_item(db_session, drive.owner, item, name="b.pdf", searchable=False)
    db_session.commit()
    db_session.expire_all()

    assert change.removed_ids == [saved.artifact_id]
    row = db_session.get(ChatArtifact, saved.artifact_id)
    assert row is not None
    view = file_view(db_session, drive.owner, row)
    assert view.name == "b.pdf"
    assert view.folder_id == team.id
    assert not view.searchable
    assert view.newest_version == 1
    assert [crumb.name for crumb in view.breadcrumb] == ["My files", "Team"]
    # A Library upload has no chat.
    assert view.origin_chat_id is None
    assert row.index_status == ChatArtifactIndexStatus.REMOVED

    children = library_children(
        db_session,
        drive.owner,
        [item, LibraryItemRef(kind=ItemKind.FOLDER, id=team.id)],
    )
    assert [(child.kind, child.name) for child in children] == [
        (ItemKind.FOLDER, "Team"),
        (ItemKind.FILE, "b.pdf"),
    ]


def _status(db_session: Session, artifact_id: UUID) -> ChatArtifactIndexStatus:
    db_session.expire_all()
    row = db_session.get(ChatArtifact, artifact_id)
    assert row is not None
    return row.index_status


def test_a_move_updates_search_visibility(db_session: Session, drive: Drive) -> None:
    root = db_session.get(LibraryFolder, drive.root_id)
    assert root is not None
    hidden = create_folder(
        db_session, parent=root, name="Hidden", actor_id=drive.owner.id
    )
    team = create_folder(db_session, parent=root, name="Team", actor_id=drive.owner.id)
    db_session.commit()
    saved = _save(drive.owner, hidden.id, "a.pdf", OnConflict.ASK)
    assert saved.artifact_id is not None
    hidden_ref = LibraryItemRef(kind=ItemKind.FOLDER, id=hidden.id)
    update_item(db_session, drive.owner, hidden_ref, name=None, searchable=False)
    db_session.commit()
    assert _status(db_session, saved.artifact_id) == ChatArtifactIndexStatus.REMOVED
    _save(drive.owner, team.id, "b.pdf", OnConflict.ASK)
    item = LibraryItemRef(kind=ItemKind.FILE, id=saved.artifact_id)

    out = move_items_for_user(db_session, drive.owner, [item], team.id)
    db_session.commit()
    assert out.pending_ids == [saved.artifact_id]
    assert _status(db_session, saved.artifact_id) == ChatArtifactIndexStatus.PENDING

    back = move_items_for_user(db_session, drive.owner, [item], hidden.id)
    db_session.commit()
    assert back.removed_ids == [saved.artifact_id]
    assert _status(db_session, saved.artifact_id) == ChatArtifactIndexStatus.REMOVED

    # Moving the folder that holds the file into a visible place shows it.
    team_ref = LibraryItemRef(kind=ItemKind.FOLDER, id=team.id)
    move_items_for_user(db_session, drive.owner, [item], team.id)
    db_session.commit()
    move_items_for_user(db_session, drive.owner, [team_ref], hidden.id)
    db_session.commit()
    assert _status(db_session, saved.artifact_id) == ChatArtifactIndexStatus.REMOVED
    shown = move_items_for_user(db_session, drive.owner, [team_ref], drive.root_id)
    db_session.commit()
    assert saved.artifact_id in shown.pending_ids


def test_a_file_saved_into_a_hidden_folder_shows_after_the_folder_turns_on(
    db_session: Session, drive: Drive
) -> None:
    root = db_session.get(LibraryFolder, drive.root_id)
    assert root is not None
    hidden = create_folder(
        db_session, parent=root, name="Hidden", actor_id=drive.owner.id
    )
    db_session.commit()
    hidden_ref = LibraryItemRef(kind=ItemKind.FOLDER, id=hidden.id)
    update_item(db_session, drive.owner, hidden_ref, name=None, searchable=False)
    db_session.commit()

    saved = _save(drive.owner, hidden.id, "a.pdf", OnConflict.ASK)
    assert saved.artifact_id is not None
    db_session.expire_all()
    row = db_session.get(ChatArtifact, saved.artifact_id)
    assert row is not None
    # The file keeps its own flag; the folder hides it.
    assert row.searchable
    view = file_view(db_session, drive.owner, row)
    assert not view.searchable
    assert view.searchable_off_by_folder is not None
    assert view.searchable_off_by_folder.id == hidden.id
    assert library_findable(db_session, drive.owner, [saved.artifact_id]) == set()

    update_item(db_session, drive.owner, hidden_ref, name=None, searchable=True)
    db_session.commit()
    db_session.expire_all()

    row = db_session.get(ChatArtifact, saved.artifact_id)
    assert row is not None
    view = file_view(db_session, drive.owner, row)
    assert view.searchable
    assert view.searchable_off_by_folder is None
    assert library_findable(db_session, drive.owner, [saved.artifact_id]) == {
        saved.artifact_id
    }
    assert row.index_status == ChatArtifactIndexStatus.PENDING
