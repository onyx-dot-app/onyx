"""A message can attach a Library file ("Ask Onyx" on a file page). The
question records the file when the user can read it, and the model gets a
`<library_file>` message with the file's url, so the Library tools read the
current version."""

from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.chat.mention_models import (
    LibraryFileMention,
    LibraryFolderMention,
    RecordedLibraryFileMention,
    RecordedLibraryFolderMention,
    RecordedMention,
)
from onyx.chat.models import mention_messages
from onyx.db.chat import save_chat_artifact
from onyx.db.library_folders import create_folder
from onyx.db.library_roots import get_or_create_my_files_root
from onyx.db.library_types import OnConflict
from onyx.file_store.utils import chat_output_file_type
from onyx.skills.chat import accept_picks
from onyx.tools.models import CodeModeExposure
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactInFolder,
    library_file_url,
    library_folder_url,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    DOCUMENT_TOOLS,
    LibraryReadTool,
)
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.library_coedit_helpers import (
    CoeditFile,
    coedit_file,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


@pytest.fixture
def file(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[CoeditFile, None, None]:
    with coedit_file(db_session, make_test_user("library_mention")) as created:
        yield created


def _accept(
    db_session: Session,
    user_id: UUID,
    mention: LibraryFileMention | LibraryFolderMention,
) -> list[RecordedMention]:
    [accepted] = accept_picks(
        [[mention, mention]],
        [],
        {},
        user_id,
        db_session,
        tenant_id=get_current_tenant_id(),
        with_sandbox=False,
    )
    return accepted.mentions


def test_a_readable_file_is_recorded_once_with_its_own_name(
    db_session: Session, file: CoeditFile
) -> None:
    mention = LibraryFileMention(artifact_id=file.file_id, name="from the link")

    assert _accept(db_session, file.owner.id, mention) == [
        RecordedLibraryFileMention(artifact_id=file.file_id, name=file.name)
    ]


def test_a_file_the_user_cannot_read_is_left_out(
    db_session: Session, file: CoeditFile, make_test_user: MakeTestUser
) -> None:
    stranger = make_test_user("library_mention_stranger")
    mention = LibraryFileMention(artifact_id=file.file_id)

    assert _accept(db_session, stranger.id, mention) == []


def test_the_model_gets_the_file_url_and_the_read_tool() -> None:
    """A model that was told only to use "the Library tools", and then to
    call `library.read` in code mode, called library_write with placeholder
    text instead of reading the file. The note names the read tool, which
    every owned turn has as a tool of its own."""
    recorded = RecordedLibraryFileMention(artifact_id=uuid4(), name="duck.md")

    [message] = mention_messages("m1", [recorded], [])

    assert "<name>duck.md</name>" in message.content
    assert f"<url>{library_file_url(recorded.artifact_id)}</url>" in (message.content)
    assert f"`{LibraryReadTool.NAME}`" in message.content
    assert LibraryReadTool.code_mode_exposure is CodeModeExposure.DIRECT
    assert LibraryReadTool in DOCUMENT_TOOLS


def test_a_folder_is_recorded_with_the_files_under_it(
    db_session: Session, file: CoeditFile
) -> None:
    root = get_or_create_my_files_root(db_session, file.owner.id)
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=file.owner.id)
    deep = create_folder(db_session, parent=plans, name="Q1", actor_id=file.owner.id)
    db_session.commit()
    saved = save_chat_artifact(
        b"budget",
        name="budget.md",
        mime_type=chat_output_file_type("budget.md"),
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactInFolder(
            folder_id=deep.id, name="budget.md", on_conflict=OnConflict.ASK
        ),
        actor_user_id=file.owner.id,
    )
    if saved.artifact_id is None:
        raise RuntimeError("Bug: the save made no file")
    budget = RecordedLibraryFileMention(artifact_id=saved.artifact_id, name="budget.md")

    # A file at any depth under the folder counts; one beside it does not.
    assert _accept(
        db_session, file.owner.id, LibraryFolderMention(folder_id=plans.id)
    ) == [
        RecordedLibraryFolderMention(folder_id=plans.id, name="Plans", files=[budget])
    ]

    [whole] = _accept(
        db_session, file.owner.id, LibraryFolderMention(folder_id=root.id)
    )
    assert isinstance(whole, RecordedLibraryFolderMention)
    assert {item.artifact_id for item in whole.files} == {
        file.file_id,
        budget.artifact_id,
    }


def test_a_folder_the_user_does_not_own_is_left_out(
    db_session: Session, file: CoeditFile, make_test_user: MakeTestUser
) -> None:
    root = get_or_create_my_files_root(db_session, file.owner.id)
    stranger = make_test_user("library_mention_folder_stranger")

    assert (
        _accept(db_session, stranger.id, LibraryFolderMention(folder_id=root.id)) == []
    )


def test_the_model_gets_the_folder_files_and_how_many_are_left_out() -> None:
    listed = RecordedLibraryFileMention(artifact_id=uuid4(), name="duck.md")
    recorded = RecordedLibraryFolderMention(
        folder_id=uuid4(), name="Ducks", files=[listed], more=3
    )

    [message] = mention_messages("m1", [recorded], [])

    assert "<name>Ducks</name>" in message.content
    assert f"<url>{library_folder_url(recorded.folder_id)}</url>" in message.content
    assert f"- duck.md: {library_file_url(listed.artifact_id)}" in message.content
    assert "3 older files are not listed" in message.content
    assert f"`{LibraryReadTool.NAME}`" in message.content
