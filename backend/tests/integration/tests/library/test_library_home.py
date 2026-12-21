"""The Library home: GET /library/suggested and the list row details."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import update

from onyx.db.chat import save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.library_types import OnConflict
from onyx.db.models import ChatArtifact, ChatArtifactVersion
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactById,
    ArtifactInFolder,
)
from tests.integration.common_utils.managers.library import LibraryManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.library.conftest import LibraryDrive


def _save_version(drive: LibraryDrive, file_id: UUID, name: str, actor: UUID) -> None:
    saved = save_chat_artifact(
        b"changed",
        name=name,
        mime_type="text/markdown",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactById(artifact_id=file_id),
        actor_user_id=actor,
    )
    drive.file_ids.append(saved.file_id)


def _set_file(file_id: UUID, **values: object) -> None:
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(ChatArtifact).where(ChatArtifact.id == file_id).values(**values)
        )
        db_session.commit()


def _set_versions(file_id: UUID, **values: object) -> None:
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(ChatArtifactVersion)
            .where(ChatArtifactVersion.artifact_id == file_id)
            .values(**values)
        )
        db_session.commit()


def test_suggested_onyx_changes_first_then_own(
    drive: LibraryDrive, user_factory: Callable[[], DATestUser]
) -> None:
    long_ago = datetime.now(UTC) - timedelta(days=30)

    old_onyx = drive.add_file(drive.root_id, "old_onyx.md")
    _set_versions(old_onyx, created_by_user_id=None, created_at=long_ago)
    _set_file(old_onyx, updated_at=long_ago)
    own = drive.add_file(drive.root_id, "own.md")
    onyx = drive.add_file(drive.root_id, "onyx.md")
    _set_versions(onyx, created_by_user_id=None)
    _set_file(onyx, updated_at=long_ago)

    # Onyx's recent changes first; then the owner's most recently changed
    # files (an Onyx change of long ago is only a recent file).
    suggested = LibraryManager.get_suggested(drive.owner)
    assert [child.id for child in suggested] == [onyx, own, old_onyx]
    made_by_onyx, by_owner = suggested[:2]
    assert made_by_onyx.newest_version == 1
    assert made_by_onyx.newest_made_by_onyx
    assert made_by_onyx.newest_author is None
    assert [crumb.name for crumb in made_by_onyx.location] == ["My files"]
    assert not by_owner.newest_made_by_onyx
    assert by_owner.newest_author is not None
    assert by_owner.newest_author.id == UUID(drive.owner.id)

    # Another user gets none of the owner's files.
    assert LibraryManager.get_suggested(user_factory()) == []


def test_row_details_and_another_user_finds_nothing(
    drive: LibraryDrive, user_factory: Callable[[], DATestUser]
) -> None:
    team = drive.add_folder(drive.root_id, "Team")
    inner = drive.add_folder(team, "Inner")
    saved = save_chat_artifact(
        b"notes",
        name="home_notes.md",
        mime_type="text/markdown",
        title=None,
        thumbnail=b"jpeg",
        preview_pdf=None,
        target=ArtifactInFolder(
            folder_id=inner, name="home_notes.md", on_conflict=OnConflict.ASK
        ),
        actor_user_id=UUID(drive.owner.id),
    )
    if saved.artifact_id is None or saved.thumbnail_file_id is None:
        raise RuntimeError("The save sets the artifact and the thumbnail")
    file_id = saved.artifact_id
    drive.artifact_ids.append(file_id)
    drive.file_ids.extend([saved.file_id, saved.thumbnail_file_id])

    # The location starts at My files.
    owned = LibraryManager.get_children(inner, drive.owner).items[0]
    assert owned.id == file_id
    assert [crumb.name for crumb in owned.location] == ["My files", "Team", "Inner"]
    assert owned.thumbnail_file_id == saved.thumbnail_file_id
    assert owned.newest_version == 1
    assert not owned.newest_made_by_onyx
    assert owned.newest_author is not None
    assert owned.newest_author.id == UUID(drive.owner.id)
    recent = LibraryManager.get_recent(drive.owner).items
    assert [crumb.id for crumb in recent[0].location] == [drive.root_id, team, inner]
    found = LibraryManager.search("home_notes", drive.owner).items
    assert [child.id for child in found] == [file_id]

    other = user_factory()
    assert LibraryManager.search("home_notes", other).items == []
    assert LibraryManager.get_recent(other).items == []
