"""The reduced copy of an attached image, in the real file store: who makes it,
who can read it, and that it goes away with the image."""

from collections.abc import Generator
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

import pytest
from PIL import Image
from sqlalchemy.orm import Session

from onyx.access.access import user_can_access_chat_file
from onyx.background.celery.tasks.user_file_processing import tasks
from onyx.chat.files import load_chat_files
from onyx.configs.constants import FileOrigin, MessageType
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    delete_chat_session,
    get_or_create_root_message,
)
from onyx.db.enums import UserFileStatus
from onyx.db.models import FileRecord, User, UserFile
from onyx.file_store.constants import MODEL_IMAGE_PREFIXES
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.model_images import (
    COMPACT_MODEL_IMAGE,
    STANDARD_MODEL_IMAGE,
    model_image,
)
from onyx.file_store.models import ChatFileInput, ChatFileType, FileDescriptor
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user


@pytest.fixture
def user(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    initialize_file_store: None,  # noqa: ARG001
) -> Generator[User, None, None]:
    owner = create_test_user(db_session, "model-image")
    yield owner
    db_session.rollback()
    db_session.query(UserFile).filter(UserFile.user_id == owner.id).delete()
    delete_test_user(db_session, owner)
    db_session.commit()


def _save_photo(origin: FileOrigin) -> str:
    photo = BytesIO()
    Image.effect_noise((8400, 1000), 40).save(photo, format="JPEG")
    photo.seek(0)
    return get_default_file_store().save_file(
        content=photo,
        display_name="photo.jpg",
        file_origin=origin,
        file_type="image/jpeg",
    )


def _descriptor(file_id: str) -> FileDescriptor:
    return {"id": file_id, "type": ChatFileType.IMAGE, "name": "photo.jpg"}


def _records(db_session: Session, file_id: str) -> set[str]:
    db_session.expire_all()
    return {
        record.file_id
        for record in db_session.query(FileRecord).filter(
            FileRecord.file_id.in_(
                [file_id, *(f"{prefix}{file_id}" for prefix in MODEL_IMAGE_PREFIXES)]
            )
        )
    }


def _use_in_both_sizes(file_id: str) -> None:
    (file,) = load_chat_files(
        [
            ChatFileInput(
                descriptor=_descriptor(file_id), token_count=1, content_pending=False
            )
        ]
    )
    for size in (STANDARD_MODEL_IMAGE, COMPACT_MODEL_IMAGE):
        content = model_image(file, size).content
        assert content is not None
        stored = get_default_file_store().read_file(f"{size.prefix}{file_id}")
        assert stored.read() == content


def test_a_deleted_chat_deletes_the_copies(db_session: Session, user: User) -> None:
    file_id = _save_photo(FileOrigin.CHAT_UPLOAD)
    chat_session = create_chat_session(
        db_session=db_session, description="photo", user_id=user.id, persona_id=0
    )
    create_new_chat_message(
        chat_session_id=chat_session.id,
        parent_message=get_or_create_root_message(
            chat_session_id=chat_session.id, db_session=db_session
        ),
        message="Look.",
        token_count=1,
        message_type=MessageType.USER,
        db_session=db_session,
        files=[_descriptor(file_id)],
    )
    _use_in_both_sizes(file_id)
    assert len(_records(db_session, file_id)) == 3

    assert user_can_access_chat_file(file_id, user, db_session)
    for prefix in MODEL_IMAGE_PREFIXES:
        assert not user_can_access_chat_file(f"{prefix}{file_id}", user, db_session)

    delete_chat_session(user.id, chat_session.id, db_session, hard_delete=True)
    assert _records(db_session, file_id) == set()


@pytest.mark.parametrize("incognito", [False, True])
def test_a_user_file_gets_its_copy_early_and_loses_it_with_the_file(
    db_session: Session, user: User, incognito: bool
) -> None:
    file_id = _save_photo(FileOrigin.USER_FILE)
    user_file = UserFile(
        id=uuid4(),
        user_id=user.id,
        file_id=file_id,
        name="photo.jpg",
        file_type="image/jpeg",
        content_type="image/jpeg",
        status=UserFileStatus.PROCESSING,
        incognito=incognito,
    )
    db_session.add(user_file)
    db_session.commit()
    user_file_id = str(user_file.id)

    with patch.object(tasks, "DISABLE_VECTOR_DB", True):
        tasks.process_user_file_impl(
            user_file_id=user_file_id,
            tenant_id=get_current_tenant_id(),
            redis_locking=False,
        )
        assert _records(db_session, file_id) == {
            file_id,
            f"{STANDARD_MODEL_IMAGE.prefix}{file_id}",
        }
        _use_in_both_sizes(file_id)

        db_session.refresh(user_file)
        user_file.status = UserFileStatus.DELETING
        db_session.commit()
        tasks.delete_user_file_impl(
            user_file_id=user_file_id,
            tenant_id=get_current_tenant_id(),
            redis_locking=False,
        )
    assert _records(db_session, file_id) == set()
