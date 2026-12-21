"""The delete of Library items (require_deletable_items, purge_items) and
saves to a deleted file."""

from collections.abc import Generator
from io import BytesIO
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.chat_artifact_indexing.tasks import (
    process_single_chat_artifact,
)
from onyx.configs.constants import DEFAULT_PERSONA_ID, FileOrigin
from onyx.db import library_delete
from onyx.db.chat import delete_chat_artifact_files, save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ChatArtifactIndexStatus
from onyx.db.library_delete import purge_items, require_deletable_items
from onyx.db.library_files import (
    record_view,
    restore_version,
    save_chat_file_to_library,
)
from onyx.db.library_folders import create_folder, move_items
from onyx.db.library_names import name_taken
from onyx.db.library_roots import get_or_create_my_files_root, my_files_root_id
from onyx.db.library_types import (
    ItemKind,
    LibraryItemRef,
)
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    FileRecord,
    LibraryFolder,
    LibraryView,
    User,
)
from onyx.db.search_settings import get_current_search_settings
from onyx.document_index.factory import build_opensearch_document_index
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.constants import ARTIFACT_TEXT_FILE_PREFIX
from onyx.tools.models import ToolCallException
from onyx.tools.tool_implementations.sandbox.errors import artifact_errors
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    ArtifactById,
    ArtifactNotFound,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context")


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("library_lifecycle_owner")


@pytest.fixture
def root(db_session: Session, owner: User) -> LibraryFolder:
    return get_or_create_my_files_root(db_session, owner.id)


def _file(db_session: Session, folder: LibraryFolder, file_name: str) -> UUID:
    """A file with no chat, named only by its version's file name."""
    artifact = ChatArtifact(
        id=uuid4(),
        folder_id=folder.id,
        root_id=folder.root_id,
        ancestor_ids=[*folder.ancestor_ids, folder.id],
        index_status=ChatArtifactIndexStatus.INDEXED,
    )
    db_session.add(artifact)
    file_id = f"library-lifecycle-{uuid4()}"
    db_session.add(
        FileRecord(
            file_id=file_id,
            display_name=file_name,
            file_origin=FileOrigin.CHAT_ARTIFACT,
            bucket_name="test",
            object_key=file_id,
            file_size=1,
        )
    )
    db_session.flush()
    db_session.add(
        ChatArtifactVersion(artifact_id=artifact.id, version=1, file_id=file_id)
    )
    db_session.flush()
    return artifact.id


def _folder_ref(folder: LibraryFolder) -> LibraryItemRef:
    return LibraryItemRef(kind=ItemKind.FOLDER, id=folder.id)


def _file_ref(file_id: UUID) -> LibraryItemRef:
    return LibraryItemRef(kind=ItemKind.FILE, id=file_id)


def _artifact(db_session: Session, file_id: UUID) -> ChatArtifact:
    row = db_session.get(ChatArtifact, file_id)
    assert row is not None
    return row


def _folder(db_session: Session, folder_id: UUID) -> LibraryFolder:
    row = db_session.get(LibraryFolder, folder_id)
    assert row is not None
    return row


def test_a_selected_item_inside_a_selected_folder_goes_with_the_folder(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    inner = _file(db_session, plans, "inner.pdf")
    outside = _file(db_session, root, "outside.pdf")
    db_session.commit()
    plans_id = plans.id

    deleted = purge_items(
        [_file_ref(inner), LibraryItemRef(kind=ItemKind.FOLDER, id=plans_id)]
    )

    assert deleted == [inner]
    db_session.expire_all()
    assert db_session.get(ChatArtifact, inner) is None
    assert db_session.get(LibraryFolder, plans_id) is None
    assert db_session.get(ChatArtifact, outside) is not None
    # The name is free again.
    assert name_taken(db_session, root.id, "Plans") is None


def test_only_the_owner_deletes_an_item(
    db_session: Session,
    owner: User,
    root: LibraryFolder,
    make_test_user: MakeTestUser,
) -> None:
    other = make_test_user("library_lifecycle_other")
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    inner = _file(db_session, plans, "inner.pdf")
    db_session.flush()

    for items in ([_folder_ref(plans)], [_file_ref(inner)]):
        with pytest.raises(OnyxError) as error:
            require_deletable_items(db_session, other, items)
        assert error.value.error_code == OnyxErrorCode.NOT_FOUND
    # A drive's root is not an item to delete.
    with pytest.raises(OnyxError) as error:
        require_deletable_items(db_session, owner, [_folder_ref(root)])
    assert error.value.error_code == OnyxErrorCode.NOT_FOUND
    require_deletable_items(db_session, owner, [_folder_ref(plans), _file_ref(inner)])


@pytest.mark.usefixtures("initialize_file_store")
def test_a_deleted_item_is_not_found(
    db_session: Session, owner: User, root: LibraryFolder
) -> None:
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    db_session.commit()
    plans_id = plans.id
    purge_items([LibraryItemRef(kind=ItemKind.FOLDER, id=plans_id)])
    db_session.expire_all()

    with pytest.raises(OnyxError) as error:
        require_deletable_items(
            db_session, owner, [LibraryItemRef(kind=ItemKind.FOLDER, id=plans_id)]
        )
    assert error.value.error_code == OnyxErrorCode.NOT_FOUND


@pytest.mark.usefixtures("initialize_file_store")
def test_delete_takes_a_file_that_a_save_adds_to_the_folder_meanwhile(
    db_session: Session,
    owner: User,
    root: LibraryFolder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    q1 = create_folder(db_session, parent=plans, name="Q1", actor_id=owner.id)
    deep = _file(db_session, q1, "deep.pdf")
    db_session.commit()
    plans_id, q1_id = plans.id, q1.id

    real_delete = library_delete.delete_chat_artifact
    added: list[UUID] = []

    def add_then_delete(artifact_id: UUID) -> int:
        # A save commits a new file into the folder after the delete read
        # the subtree.
        if not added:
            with get_session_with_current_tenant() as other_session:
                added.append(
                    _file(other_session, _folder(other_session, q1_id), "late.pdf")
                )
                other_session.commit()
        return real_delete(artifact_id)

    monkeypatch.setattr(library_delete, "delete_chat_artifact", add_then_delete)

    purge_items([LibraryItemRef(kind=ItemKind.FOLDER, id=plans_id)])

    db_session.expire_all()
    assert added
    for file_id in (deep, *added):
        assert db_session.get(ChatArtifact, file_id) is None
    for folder_id in (plans_id, q1_id):
        assert db_session.get(LibraryFolder, folder_id) is None


@pytest.fixture
def chat(db_session: Session, owner: User) -> Generator[ChatSession, None, None]:
    """A committed chat whose published files the teardown deletes."""
    chat = ChatSession(
        id=uuid4(), user_id=owner.id, persona_id=DEFAULT_PERSONA_ID, description="A"
    )
    db_session.add(chat)
    db_session.commit()
    try:
        yield chat
    finally:
        db_session.rollback()
        artifact_ids = select(ChatArtifact.id).where(
            or_(
                ChatArtifact.root_id == my_files_root_id(owner.id),
                ChatArtifact.chat_session_id == chat.id,
            )
        )
        file_ids = db_session.scalars(
            select(ChatArtifactVersion.file_id).where(
                ChatArtifactVersion.artifact_id.in_(artifact_ids)
            )
        ).all()
        if file_ids:
            delete_chat_artifact_files(list(file_ids))
        db_session.execute(
            delete(ChatArtifact).where(
                ChatArtifact.id.in_(artifact_ids.scalar_subquery())
            )
        )
        db_session.commit()


def _publish(chat: ChatSession, content: bytes, *, with_previews: bool = False) -> UUID:
    published = save_chat_artifact(
        content,
        name="report.md",
        mime_type="text/markdown",
        target=ArtifactAtPath(chat_session_id=chat.id, path="/w/report.md"),
        title=None,
        thumbnail=b"jpeg" if with_previews else None,
        preview_pdf=BytesIO(b"%PDF-report") if with_previews else None,
    )
    if published.artifact_id is None:
        raise RuntimeError("save_chat_artifact always sets the artifact")
    with get_session_with_current_tenant() as db_session:
        owner = db_session.get(User, chat.user_id)
        assert owner is not None
        save_chat_file_to_library(db_session, owner, published.artifact_id, None)
    return published.artifact_id


@pytest.mark.usefixtures("initialize_file_store")
def test_a_fresh_publish_from_the_same_chat_path_makes_a_new_file(
    db_session: Session, chat: ChatSession
) -> None:
    first = _publish(chat, b"1")
    # The save puts the file in the owner's My files root.
    assert _artifact(db_session, first).folder_id is not None
    purge_items([_file_ref(first)])

    second = _publish(chat, b"2")

    assert second != first
    db_session.expire_all()
    assert db_session.get(ChatArtifact, first) is None
    assert _artifact(db_session, second).path == "/w/report.md"


@pytest.mark.usefixtures("initialize_file_store")
@pytest.mark.parametrize("expected_version", [1, None])
def test_a_save_to_a_deleted_file_is_not_found(
    db_session: Session, owner: User, chat: ChatSession, expected_version: int | None
) -> None:
    deleted = _publish(chat, b"1")
    purge_items([_file_ref(deleted)])
    artifact_count = db_session.scalar(select(func.count()).select_from(ChatArtifact))

    def republish(actor_user_id: UUID | None) -> None:
        save_chat_artifact(
            b"2",
            name="report.md",
            mime_type="text/markdown",
            target=ArtifactById(artifact_id=deleted),
            expected_version=expected_version,
            title=None,
            thumbnail=None,
            preview_pdf=None,
            actor_user_id=actor_user_id,
        )

    # Onyx from the chat, and the owner in the Library, whose role check
    # finds no file.
    with pytest.raises(ArtifactNotFound):
        republish(None)
    with pytest.raises(OnyxError) as error:
        republish(owner.id)
    assert error.value.error_code == OnyxErrorCode.NOT_FOUND
    # The tools word it for the model.
    with pytest.raises(ToolCallException):
        with artifact_errors("The replace"):
            republish(None)

    db_session.expire_all()
    assert (
        db_session.scalar(select(func.count()).select_from(ChatArtifact))
        == artifact_count
    )


@pytest.mark.usefixtures("initialize_file_store")
def test_restore_version_of_a_deleted_file_is_not_found(
    db_session: Session, owner: User, chat: ChatSession
) -> None:
    deleted = _publish(chat, b"1")
    _publish(chat, b"2")
    purge_items([_file_ref(deleted)])

    with pytest.raises(OnyxError) as error:
        restore_version(db_session, owner, deleted, 1, expected_version=2)

    assert error.value.error_code == OnyxErrorCode.NOT_FOUND


def _has_document(db_session: Session, artifact_id: UUID) -> bool:
    """Whether the PRESENT index holds a chunk of the file, after a refresh."""
    document_index = build_opensearch_document_index(
        get_current_search_settings(db_session)
    )
    return str(artifact_id) in document_index.get_documents_with_any_chunk(
        [str(artifact_id)]
    )


@pytest.mark.usefixtures(
    "initialize_file_store", "full_deployment_setup", "fake_embeddings"
)
def test_delete_removes_a_folder_with_its_files_blobs_and_document(
    db_session: Session,
    chat: ChatSession,
    owner: User,
    root: LibraryFolder,
) -> None:
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    q1 = create_folder(db_session, parent=plans, name="Q1", actor_id=owner.id)
    outside = create_folder(db_session, parent=root, name="Kept", actor_id=owner.id)
    db_session.commit()
    plans_id, q1_id, outside_id, root_id = plans.id, q1.id, outside.id, root.id
    file_id = _publish(chat, b"# Plan\n\nThe purge budget.\n", with_previews=True)
    move_items(db_session, [_file_ref(file_id)], q1)
    record_view(db_session, owner.id, file_id)
    db_session.commit()
    process_single_chat_artifact.run(
        artifact_id=str(file_id),  # ty: ignore[invalid-argument-type]
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,  # ty: ignore[invalid-argument-type]
    )
    version = db_session.execute(
        select(ChatArtifactVersion).where(ChatArtifactVersion.artifact_id == file_id)
    ).scalar_one()
    assert version.thumbnail_file_id is not None
    assert version.preview_file_id is not None
    blob_ids = [
        version.file_id,
        version.thumbnail_file_id,
        version.preview_file_id,
        f"{ARTIFACT_TEXT_FILE_PREFIX}{version.file_id}",
    ]
    assert set(
        db_session.scalars(
            select(FileRecord.file_id).where(FileRecord.file_id.in_(blob_ids))
        )
    ) == set(blob_ids)
    assert _has_document(db_session, file_id)
    purge_items([LibraryItemRef(kind=ItemKind.FOLDER, id=plans_id)])

    db_session.expire_all()
    assert db_session.get(ChatArtifact, file_id) is None
    assert not db_session.scalars(
        select(ChatArtifactVersion.file_id).where(
            ChatArtifactVersion.artifact_id == file_id
        )
    ).all()
    assert not db_session.scalars(
        select(LibraryFolder.id).where(LibraryFolder.id.in_([plans_id, q1_id]))
    ).all()
    assert db_session.get(LibraryFolder, outside_id) is not None
    assert db_session.get(LibraryFolder, root_id) is not None
    assert not db_session.scalars(
        select(LibraryView.user_id).where(LibraryView.file_id == file_id)
    ).all()
    assert not db_session.scalars(
        select(FileRecord.file_id).where(FileRecord.file_id.in_(blob_ids))
    ).all()
    assert not _has_document(db_session, file_id)
    # A second delete of the same items finds nothing and does not fail.
    purge_items([LibraryItemRef(kind=ItemKind.FOLDER, id=plans_id)])
