"""The library tools on the Library: a publish into a folder, and a delete
that deletes a file for good."""

from collections.abc import Generator
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import delete_chat_artifact_files, save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.library_delete import purge_items
from onyx.db.library_folders import create_folder
from onyx.db.library_roots import get_or_create_my_files_root, my_files_root_id
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    FileRecord,
    LibraryFolder,
    User,
)
from onyx.indexing import chat_artifact_index
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.server.features.sandbox.models import HarnessSandboxRef
from onyx.tools.models import ToolCallException
from onyx.tools.tool_implementations.sandbox import artifact_operations
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    ArtifactFileReference,
    LibraryListArguments,
    ManageResults,
    PublishedFiles,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    LibraryCreateLibraryFileTool,
    LibraryManageLibraryTool,
    LibraryReplaceLibraryFileTool,
    SandboxTool,
)
from onyx.tools.tool_implementations.sandbox.shapes import SHELL_SHAPES
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("library_publish_owner")


@pytest.fixture
def chat(db_session: Session, owner: User) -> Generator[ChatSession, None, None]:
    """A committed chat; the teardown deletes the owner's Library files."""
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


@pytest.fixture(autouse=True)
def no_index_calls(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    """Record the index deletes and send no indexing tasks."""
    deleted: list[UUID] = []
    monkeypatch.setattr(
        artifact_operations, "send_chat_artifact_index_tasks", lambda _ids: None
    )
    for module in (artifact_operations, chat_artifact_index):
        monkeypatch.setattr(
            module,
            "delete_chat_artifacts_from_index",
            lambda ids: deleted.extend(ids),
        )
    return deleted


def _turn(owner: User, chat: ChatSession, content: bytes = b"# Notes\n") -> MagicMock:
    turn = MagicMock(spec=SandboxTurn)
    turn.user_id = owner.id
    turn.chat_session_id = chat.id
    turn.shell = SHELL_SHAPES[ToolFamily.OPENAI]
    turn.start_call.return_value = HarnessSandboxRef(
        tenant_id="tenant", sandbox_id=uuid4(), session_id=chat.id
    )
    turn.sandbox.read_file.return_value = content
    return turn


def _run(tool: SandboxTool, arguments: dict[str, JsonValue]) -> ToolResult:
    result = tool._run(
        ToolInvocation(
            call_id="call",
            arguments=arguments,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        MagicMock(),
    )
    if not isinstance(result, ToolResult):
        raise TypeError(f"The library tools return a ToolResult, not {result!r}")
    return result


def _publish(chat: ChatSession, content: bytes) -> UUID:
    published = save_chat_artifact(
        content,
        name="report.md",
        mime_type="text/markdown",
        target=ArtifactAtPath(chat_session_id=chat.id, path="/w/report.md"),
        title=None,
        thumbnail=None,
        preview_pdf=None,
    )
    if published.artifact_id is None:
        raise RuntimeError("save_chat_artifact always sets the artifact")
    return published.artifact_id


def test_publish_to_folder(db_session: Session, owner: User, chat: ChatSession) -> None:
    root = get_or_create_my_files_root(db_session, owner.id)
    folder = create_folder(
        db_session, parent=root, name=f"Plans {uuid4().hex[:6]}", actor_id=owner.id
    )
    db_session.commit()

    results = [
        _run(
            LibraryCreateLibraryFileTool(_turn(owner, chat, content)),
            {"file": "notes.md", "folder_id": str(folder.id)},
        )
        for content in (b"v1", b"v2")
    ]

    [first, second] = [
        result.details.files[0]
        for result in results
        if isinstance(result.details, PublishedFiles)
    ]
    # A second publish of the name adds a version to the same file.
    assert first.artifact_id is not None
    assert second.artifact_id == first.artifact_id
    assert (first.version, second.version) == (1, 2)
    db_session.expire_all()
    artifact = db_session.get(ChatArtifact, first.artifact_id)
    assert artifact is not None
    assert artifact.folder_id == folder.id
    assert artifact.root_id == root.id
    assert artifact.ancestor_ids == [root.id, folder.id]
    assert artifact.name == "notes.md"
    versions = db_session.execute(
        select(
            ChatArtifactVersion.created_by_user_id,
            ChatArtifactVersion.on_behalf_of_user_id,
            ChatArtifactVersion.chat_session_id,
        )
        .where(ChatArtifactVersion.artifact_id == artifact.id)
        .order_by(ChatArtifactVersion.version)
    ).all()
    # The second publish saves through co-editing: Onyx made it for the owner.
    assert [tuple(row) for row in versions] == [
        (owner.id, None, chat.id),
        (None, owner.id, chat.id),
    ]
    # The new file has the chat's path, so the tools reach it.
    assert (artifact.user_id, artifact.chat_session_id) == (owner.id, chat.id)
    listed = artifact_operations.list_artifacts(owner.id, LibraryListArguments())
    assert artifact.id in [file.library_file_id for file in listed.files]
    replaced = _run(
        LibraryReplaceLibraryFileTool(_turn(owner, chat, b"v3")),
        {"library_file_id": str(artifact.id), "file": "notes.md"},
    )
    assert isinstance(replaced.details, PublishedFiles)
    [third] = replaced.details.files
    assert (third.artifact_id, third.version) == (artifact.id, 3)


def test_publish_to_folder_refuses_two_files_of_one_name(
    db_session: Session, owner: User, chat: ChatSession
) -> None:
    root = get_or_create_my_files_root(db_session, owner.id)
    db_session.commit()
    turn = _turn(owner, chat)

    with pytest.raises(ToolCallException) as refused:
        _run(
            LibraryCreateLibraryFileTool(turn),
            {"files": ["a/notes.md", "b/Notes.md"], "folder_id": str(root.id)},
        )

    assert "Notes.md" in refused.value.llm_facing_message
    turn.start_call.assert_not_called()


def test_publish_to_a_folder_of_another_user_fails(
    db_session: Session, owner: User, make_test_user: MakeTestUser
) -> None:
    root = get_or_create_my_files_root(db_session, owner.id)
    folder = create_folder(
        db_session, parent=root, name=f"Mine {uuid4().hex[:6]}", actor_id=owner.id
    )
    other = make_test_user(f"library_publish_other_{uuid4().hex[:6]}")
    other_chat = ChatSession(
        id=uuid4(), user_id=other.id, persona_id=DEFAULT_PERSONA_ID, description="B"
    )
    db_session.add(other_chat)
    db_session.commit()

    try:
        with pytest.raises(ToolCallException):
            _run(
                LibraryCreateLibraryFileTool(_turn(other, other_chat)),
                {"file": "notes.md", "folder_id": str(folder.id)},
            )
        assert (
            db_session.scalar(
                select(func.count())
                .select_from(ChatArtifact)
                .where(ChatArtifact.folder_id == folder.id)
            )
            == 0
        )
    finally:
        db_session.rollback()
        db_session.execute(delete(ChatSession).where(ChatSession.id == other_chat.id))
        db_session.commit()


def test_publish_to_a_deleted_folder_fails(
    db_session: Session, owner: User, chat: ChatSession
) -> None:
    root = get_or_create_my_files_root(db_session, owner.id)
    folder = create_folder(
        db_session, parent=root, name=f"Old {uuid4().hex[:6]}", actor_id=owner.id
    )
    db_session.commit()
    folder_id = folder.id
    purge_items([LibraryItemRef(kind=ItemKind.FOLDER, id=folder_id)])

    with pytest.raises(ToolCallException):
        _run(
            LibraryCreateLibraryFileTool(_turn(owner, chat)),
            {"file": "notes.md", "folder_id": str(folder_id)},
        )

    assert (
        db_session.scalar(
            select(func.count())
            .select_from(ChatArtifact)
            .where(ChatArtifact.folder_id == folder_id)
        )
        == 0
    )


def test_tool_delete_deletes_the_file_for_good(
    db_session: Session,
    owner: User,
    chat: ChatSession,
    no_index_calls: list[UUID],
) -> None:
    artifact_id = _publish(chat, b"v1")
    _publish(chat, b"v2")
    file_ids = db_session.scalars(
        select(ChatArtifactVersion.file_id).where(
            ChatArtifactVersion.artifact_id == artifact_id
        )
    ).all()
    assert len(file_ids) == 2
    turn = _turn(owner, chat)

    # An older version names the whole file.
    result = _run(
        LibraryManageLibraryTool(turn),
        {
            "operations": [
                {
                    "operation": "delete",
                    "target": {
                        "library_file_id": str(artifact_id),
                        "version_number": 1,
                    },
                }
            ]
        },
    )

    [outcome] = ManageResults.model_validate_json(result.content).results
    assert (outcome.ok, outcome.library_file_id, outcome.file_name) == (
        True,
        artifact_id,
        "report.md",
    )
    db_session.expire_all()
    assert db_session.get(ChatArtifact, artifact_id) is None
    # Every version and its files are gone.
    assert not db_session.scalars(
        select(ChatArtifactVersion.version).where(
            ChatArtifactVersion.artifact_id == artifact_id
        )
    ).all()
    assert not db_session.scalars(
        select(FileRecord.file_id).where(FileRecord.file_id.in_(file_ids))
    ).all()
    assert no_index_calls == [artifact_id]

    # The tools no longer reach it.
    listed = artifact_operations.list_artifacts(owner.id, LibraryListArguments())
    assert artifact_id not in [file.library_file_id for file in listed.files]
    with pytest.raises(ToolCallException):
        with get_session_with_current_tenant() as session:
            artifact_operations._published_file(
                session, owner.id, ArtifactFileReference(library_file_id=artifact_id)
            )
    # A second delete finds nothing.
    with pytest.raises(ToolCallException):
        _run(
            LibraryManageLibraryTool(turn),
            {
                "operations": [
                    {
                        "operation": "delete",
                        "target": {"library_file_id": str(artifact_id)},
                    }
                ]
            },
        )


def test_tool_rename_refuses_a_taken_name(
    db_session: Session, owner: User, chat: ChatSession
) -> None:
    artifact_id = _publish(chat, b"v1")
    other = save_chat_artifact(
        b"x",
        name="summary.md",
        mime_type="text/markdown",
        target=ArtifactAtPath(chat_session_id=chat.id, path="/w/summary.md"),
        title=None,
        thumbnail=None,
        preview_pdf=None,
    )
    assert other.artifact_id is not None

    with pytest.raises(ToolCallException) as refused:
        _run(
            LibraryManageLibraryTool(_turn(owner, chat)),
            {
                "operations": [
                    {
                        "operation": "rename",
                        "target": {"library_file_id": str(artifact_id)},
                        "new_name": "Summary.md",
                    }
                ]
            },
        )

    assert "summary" in refused.value.llm_facing_message.lower()
    db_session.expire_all()
    renamed = db_session.get(ChatArtifact, artifact_id)
    assert renamed is not None and renamed.name == "report.md"


def test_tool_rename_by_library_names(
    db_session: Session, owner: User, chat: ChatSession
) -> None:
    artifact_id = _publish(chat, b"v1")

    result = _run(
        LibraryManageLibraryTool(_turn(owner, chat)),
        {
            "operations": [
                {
                    "operation": "rename",
                    "target": {"library_file_id": str(artifact_id)},
                    "new_name": "q3.md",
                }
            ]
        },
    )

    [outcome] = ManageResults.model_validate_json(result.content).results
    assert (outcome.ok, outcome.file_name) == (True, "q3.md")
    db_session.expire_all()
    renamed = db_session.get(ChatArtifact, artifact_id)
    assert renamed is not None and renamed.name == "q3.md"
    folder = db_session.get(LibraryFolder, renamed.folder_id)
    assert folder is not None and folder.id == my_files_root_id(owner.id)


def test_an_update_refuses_a_file_name(
    db_session: Session, owner: User, chat: ChatSession
) -> None:
    artifact_id = _publish(chat, b"v1")
    save_chat_artifact(
        b"x",
        name="summary.md",
        mime_type="text/markdown",
        target=ArtifactAtPath(chat_session_id=chat.id, path="/w/summary.md"),
        title=None,
        thumbnail=None,
        preview_pdf=None,
    )
    file_id = db_session.scalar(
        select(ChatArtifactVersion.file_id).where(
            ChatArtifactVersion.artifact_id == artifact_id
        )
    )
    assert file_id is not None

    with pytest.raises(ToolCallException) as refused:
        _run(
            LibraryManageLibraryTool(_turn(owner, chat)),
            {
                "operations": [
                    {
                        "operation": "update",
                        "library_file_id": str(artifact_id),
                        "file_uri": {"file_id": file_id},
                        "file_name": "Summary.md",
                    }
                ]
            },
        )

    assert "give the new name in a rename operation" in (
        refused.value.llm_facing_message
    )
    db_session.expire_all()
    kept = db_session.get(ChatArtifact, artifact_id)
    assert kept is not None and kept.name == "report.md"
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(ChatArtifactVersion)
            .where(ChatArtifactVersion.artifact_id == artifact_id)
        )
        == 1
    )
