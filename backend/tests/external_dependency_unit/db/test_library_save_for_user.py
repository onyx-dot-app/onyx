"""The save mode "Onyx for a user" of save_chat_artifact: the owner check, the
expected version, and the change row in the transaction of the version."""

import contextvars
import threading
from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import save_chat_artifact
from onyx.db.enums import LibraryChangeStatus
from onyx.db.library_changes import NewFileChange, list_file_feed
from onyx.db.library_files import save_chat_file_to_library
from onyx.db.library_on_behalf import OnBehalfSave
from onyx.db.library_types import OnConflict
from onyx.db.library_versions import list_versions
from onyx.db.library_views import version_view
from onyx.db.models import (
    ChatArtifactVersion,
    ChatSession,
    FileRecord,
    User,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.library.collab.formats.base import CappedChanges, ChangeKind, UnitChange
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    ArtifactById,
    ArtifactInFolder,
    ArtifactTarget,
    ArtifactVersionConflict,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.library_coedit_helpers import (
    CoeditFile,
    coedit_file,
    get_file_change,
    save_for_user,
    save_version,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


@pytest.fixture
def file(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[CoeditFile, None, None]:
    with coedit_file(db_session, make_test_user("library_for_user")) as created:
        yield created


def _chat_of(db_session: Session, user: User, *, deleted: bool = False) -> UUID:
    chat = ChatSession(
        id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID, deleted=deleted
    )
    db_session.add(chat)
    db_session.commit()
    return chat.id


def _change(base_version: int = 1) -> NewFileChange:
    return NewFileChange(
        base_version=base_version,
        merged_over_version=None,
        status=LibraryChangeStatus.SAVED,
        format_name="markdown",
        purpose="Fix the summary",
        changes=CappedChanges(
            changes=(UnitChange(kind=ChangeKind.ADDED, key="block:1", after="new"),),
            total=1,
        ),
    )


class _Written:
    """What the saves wrote: versions of the file, change rows of the file,
    and file records."""

    def __init__(self, db_session: Session, file: CoeditFile) -> None:
        db_session.expire_all()
        self.versions = sorted(
            db_session.scalars(
                select(ChatArtifactVersion.version).where(
                    ChatArtifactVersion.artifact_id == file.file_id
                )
            )
        )
        self.changes = sorted(
            db_session.scalars(
                select(ChatArtifactVersion.version).where(
                    ChatArtifactVersion.artifact_id == file.file_id,
                    ChatArtifactVersion.change_status.is_not(None),
                )
            )
        )
        self.records = db_session.scalar(select(func.count()).select_from(FileRecord))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Written) and vars(self) == vars(other)


def test_a_save_for_the_owner_shows_as_onyx_and_records_the_user(
    db_session: Session, file: CoeditFile
) -> None:
    editor = file.owner
    chat_id = _chat_of(db_session, editor)

    # The file is an upload: it has no chat and no path.
    saved = save_for_user(
        file,
        b"version 2",
        editor,
        expected_version=1,
        chat_session_id=chat_id,
        tag_version_with_chat=True,
        change=_change(),
    )
    assert saved.version == 2
    # A merged version has no chat tag; its change row names the chat.
    merged = save_for_user(
        file,
        b"version 3",
        editor,
        expected_version=2,
        chat_session_id=chat_id,
        change=_change(),
    )
    assert merged.version == 3

    tagged_row = db_session.get(ChatArtifactVersion, (file.file_id, 2))
    assert tagged_row is not None
    assert tagged_row.file_id == saved.file_id
    assert tagged_row.created_by_user_id is None
    assert tagged_row.on_behalf_of_user_id == editor.id
    assert tagged_row.chat_session_id == chat_id
    merged_row = db_session.get(ChatArtifactVersion, (file.file_id, 3))
    assert merged_row is not None
    assert merged_row.on_behalf_of_user_id == editor.id
    assert merged_row.chat_session_id is None

    _, listed, by_owner = list_versions(db_session, file.file_id)
    assert listed.made_by_onyx
    assert listed.created_by_user_id is None
    assert listed.on_behalf_of_user_id == editor.id
    view = version_view(listed)
    assert view.created_by is None
    assert view.on_behalf_of is not None
    assert (view.on_behalf_of.id, view.on_behalf_of.email) == (editor.id, editor.email)
    assert not by_owner.made_by_onyx
    assert by_owner.on_behalf_of_user_id is None
    assert version_view(by_owner).on_behalf_of is None

    feed = list_file_feed(db_session, file_id=file.file_id, after_version=1, limit=10)
    entry, merged_entry = feed.entries
    assert entry.made_by_onyx
    assert entry.on_behalf_of_user_id == editor.id
    assert entry.file_id == saved.file_id
    assert entry.change is not None
    assert entry.change.purpose == "Fix the summary"
    assert entry.change.chat_session_id == chat_id
    assert merged_entry.change is not None
    assert merged_entry.change.chat_session_id == chat_id


def test_a_file_from_a_chat_saved_with_no_chat_has_no_chat_tag(
    db_session: Session, file: CoeditFile
) -> None:
    published = save_chat_artifact(
        b"from the chat",
        name="report.md",
        mime_type="text/markdown",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactAtPath(chat_session_id=file.chat_id, path="/w/report.md"),
    )
    assert published.artifact_id is not None
    assert save_chat_file_to_library(
        db_session, file.owner, published.artifact_id, None
    )
    chat_file = CoeditFile(
        owner=file.owner, file_id=published.artifact_id, chat_id=file.chat_id
    )
    editor = file.owner

    saved = save_for_user(chat_file, b"for the owner", editor, expected_version=1)

    assert saved.version == 2
    row = db_session.get(ChatArtifactVersion, (chat_file.file_id, 2))
    assert row is not None
    # Not the chat of the file: its readers do not get this version.
    assert row.chat_session_id is None
    assert row.on_behalf_of_user_id == editor.id


def test_a_stale_expected_version_saves_nothing(
    db_session: Session, file: CoeditFile
) -> None:
    assert save_version(file, b"version 2") == 2
    before = _Written(db_session, file)

    with pytest.raises(ArtifactVersionConflict) as conflict:
        save_for_user(file, b"late", file.owner, expected_version=1, change=_change())

    assert conflict.value.current_version == 2
    assert _Written(db_session, file) == before
    saved = save_for_user(file, b"version 3", file.owner, expected_version=2)
    assert saved.version == 3


def test_of_two_saves_that_expect_one_version_one_wins(
    db_session: Session, file: CoeditFile
) -> None:
    before = _Written(db_session, file)
    # Detached with its ID loaded, so no thread reads through this session.
    owner = file.owner
    db_session.refresh(owner)
    db_session.expunge(owner)
    barrier = threading.Barrier(2)
    outcomes: list[int | str] = []

    def save() -> None:
        barrier.wait()
        try:
            saved = save_for_user(
                file, b"mine", owner, expected_version=1, change=_change()
            )
            outcomes.append(saved.version or 0)
        except ArtifactVersionConflict as error:
            outcomes.append(f"conflict at {error.current_version}")

    # Each save has its own session. The second waits on the file row lock.
    threads = [
        threading.Thread(target=contextvars.copy_context().run, args=(save,))
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(outcomes, key=str) == [2, "conflict at 2"]
    after = _Written(db_session, file)
    assert after.versions == [1, 2]
    assert after.changes == [2]
    assert after.records == (before.records or 0) + 1


def test_another_user_is_refused_and_nothing_is_written(
    db_session: Session, make_test_user: MakeTestUser, file: CoeditFile
) -> None:
    user = make_test_user("library_for_user_other_owner")
    before = _Written(db_session, file)

    with pytest.raises(OnyxError) as refused:
        save_for_user(file, b"not allowed", user, change=_change())

    assert refused.value.error_code == OnyxErrorCode.NOT_FOUND
    # A model reads this error: it does not list the editors of the file.
    assert refused.value.extra is None
    assert file.owner.email not in str(refused.value)
    assert _Written(db_session, file) == before


def test_a_deactivated_owner_is_refused(db_session: Session, file: CoeditFile) -> None:
    editor = file.owner
    db_session.execute(
        update(User).where(User.__table__.c.id == editor.id).values(is_active=False)
    )
    db_session.commit()
    before = _Written(db_session, file)

    with pytest.raises(OnyxError) as refused:
        save_for_user(file, b"not allowed", editor)

    assert refused.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS
    assert refused.value.extra is None
    assert _Written(db_session, file) == before


def test_the_mode_refuses_arguments_that_do_not_fit(
    db_session: Session, make_test_user: MakeTestUser, file: CoeditFile
) -> None:
    other = make_test_user("library_for_user_other")
    other_chat_id = _chat_of(db_session, other)
    deleted_chat_id = _chat_of(db_session, file.owner, deleted=True)
    before = _Written(db_session, file)
    by_id: ArtifactTarget = ArtifactById(artifact_id=file.file_id)
    owner_id = file.owner.id
    for_owner = OnBehalfSave(user_id=owner_id)

    def save(
        on_behalf: OnBehalfSave,
        target: ArtifactTarget = by_id,
        actor_user_id: UUID | None = None,
        rename: bool = False,
    ) -> None:
        save_chat_artifact(
            b"never saved",
            name="notes.md",
            mime_type="text/markdown",
            title=None,
            thumbnail=None,
            preview_pdf=None,
            target=target,
            rename=rename,
            actor_user_id=actor_user_id,
            on_behalf=on_behalf,
        )

    with pytest.raises(ValueError, match="not both"):
        save(for_owner, actor_user_id=owner_id)
    with pytest.raises(ValueError, match="no rename"):
        save(for_owner, rename=True)
    with pytest.raises(ValueError, match="a file by its ID"):
        save(
            for_owner,
            target=ArtifactInFolder(
                folder_id=uuid4(), name="notes.md", on_conflict=OnConflict.ASK
            ),
        )
    with pytest.raises(ValueError, match="no rename or chat path"):
        save(
            for_owner,
            target=ArtifactAtPath(chat_session_id=file.chat_id, path="/w/a.md"),
        )
    with pytest.raises(ValidationError, match="needs chat_session_id"):
        OnBehalfSave(user_id=owner_id, tag_version_with_chat=True)
    # The tag gives the version to the readers of the chat, and the feed
    # gives the chat of the change row: not a chat of another user.
    with pytest.raises(ValueError, match="No chat"):
        save(
            OnBehalfSave(
                user_id=owner_id,
                chat_session_id=other_chat_id,
                tag_version_with_chat=True,
            )
        )
    with pytest.raises(ValueError, match="No chat"):
        save(
            OnBehalfSave(
                user_id=owner_id, chat_session_id=other_chat_id, change=_change()
            )
        )
    with pytest.raises(ValueError, match="No chat"):
        save(OnBehalfSave(user_id=owner_id, chat_session_id=deleted_chat_id))
    assert _Written(db_session, file) == before


def test_a_change_row_that_fails_takes_its_version_with_it(
    db_session: Session, file: CoeditFile
) -> None:
    before = _Written(db_session, file)

    # The base version does not fit the column, so the insert of the change
    # row fails after the insert of the version.
    with pytest.raises(DataError):
        save_for_user(file, b"rolled back", file.owner, change=_change(2**40))

    assert _Written(db_session, file) == before
    saved = save_for_user(
        file, b"version 2", file.owner, chat_session_id=file.chat_id, change=_change()
    )
    assert saved.version == 2
    assert get_file_change(db_session, file_id=file.file_id, version=2) is not None
