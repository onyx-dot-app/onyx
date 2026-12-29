"""A publish of a new file from a chat, or from a scheduled-task run's chat,
makes a chat file, and its version records the chat. Only the owner's save
puts it in the Library."""

from uuid import UUID

from sqlalchemy import delete, select

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import (
    create_chat_session__no_commit,
    delete_chat_artifact_files,
    save_chat_artifact,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ChatArtifact, ChatArtifactVersion, LibraryFolder
from onyx.indexing.chat_artifact_index import delete_chat_artifacts_from_index
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    PublishedFile,
)
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.library import LibraryManager
from tests.integration.common_utils.test_models import (
    DATestLLMProvider,
    DATestUser,
)


def _publish(chat_session_id: UUID, path: str) -> PublishedFile:
    return save_chat_artifact(
        b"# Notes\n",
        name=path.rsplit("/", 1)[-1],
        mime_type="text/markdown",
        target=ArtifactAtPath(chat_session_id=chat_session_id, path=path),
        title=None,
        thumbnail=None,
        preview_pdf=None,
    )


def _scheduled_run_chat(user_id: UUID) -> UUID:
    """A chat made as a scheduled-task run makes its chat
    (scheduled_tasks/executor.py:_start_run)."""
    with get_session_with_current_tenant() as db_session:
        chat = create_chat_session__no_commit(
            db_session,
            description="Daily report",
            user_id=user_id,
            persona_id=DEFAULT_PERSONA_ID,
        )
        db_session.commit()
        return chat.id


def _artifact_id(published: PublishedFile) -> UUID:
    if published.artifact_id is None:
        raise RuntimeError("save_chat_artifact always sets the artifact")
    return published.artifact_id


def test_a_chat_publish_stays_in_its_chat_until_the_owner_saves_it(
    basic_user: DATestUser,
    llm_provider: DATestLLMProvider,  # noqa: ARG001
) -> None:
    user_id = UUID(basic_user.id)
    chat = ChatSessionManager.create(user_performing_action=basic_user)
    scheduled_chat_id = _scheduled_run_chat(user_id)
    published: list[PublishedFile] = []
    try:
        published.append(_publish(chat.id, "/workspace/report.md"))
        published.append(_publish(chat.id, "/workspace/report.md"))
        published.append(_publish(scheduled_chat_id, "/workspace/report.md"))
        first, second, scheduled = published
        # A second publish at the path is a new version of the same file.
        assert _artifact_id(second) == _artifact_id(first)
        assert (first.version, second.version) == (1, 2)

        with get_session_with_current_tenant() as db_session:
            for file, chat_id in ((first, chat.id), (scheduled, scheduled_chat_id)):
                artifact = db_session.get_one(ChatArtifact, _artifact_id(file))
                assert (artifact.folder_id, artifact.root_id) == (None, None)
                assert (artifact.chat_session_id, artifact.user_id) == (
                    chat_id,
                    user_id,
                )
            versions = db_session.execute(
                select(
                    ChatArtifactVersion.file_id, ChatArtifactVersion.chat_session_id
                ).where(
                    ChatArtifactVersion.artifact_id.in_(
                        [_artifact_id(first), _artifact_id(scheduled)]
                    )
                )
            ).all()
            assert {row.file_id: row.chat_session_id for row in versions} == {
                first.file_id: chat.id,
                second.file_id: chat.id,
                scheduled.file_id: scheduled_chat_id,
            }

        saved = [
            LibraryManager.save_to_library(_artifact_id(file), basic_user)
            for file in (first, scheduled)
        ]
        # The second file takes a free name in the root.
        assert [(view.name, view.newest_version) for view in saved] == [
            ("report.md", 2),
            ("report (2).md", 1),
        ]
        root_id = LibraryManager.get_drives(basic_user)[0].id
        assert {view.folder_id for view in saved} == {root_id}
    finally:
        artifact_ids = list({_artifact_id(file) for file in published})
        delete_chat_artifacts_from_index(artifact_ids)
        delete_chat_artifact_files([file.file_id for file in published])
        with get_session_with_current_tenant() as db_session:
            db_session.execute(
                delete(ChatArtifact).where(ChatArtifact.id.in_(artifact_ids))
            )
            # The root blocks a delete of its owner.
            db_session.execute(
                delete(LibraryFolder).where(LibraryFolder.owner_user_id == user_id)
            )
            db_session.commit()
