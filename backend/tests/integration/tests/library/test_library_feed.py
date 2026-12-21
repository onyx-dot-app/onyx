"""GET /library/files/{file_id}/feed against a running API server.

Agents in two chats of the owner save through the co-editing submit function
(the agent write path; no REST route submits yet), and the owner uploads a
version. The owner polls the feed. The route's access and cache rules are in
tests/external_dependency_unit/server/features/test_library_feed_api.py.
"""

from uuid import UUID

from onyx.db.enums import LibraryChangeStatus
from onyx.library.collab.submit import submit
from onyx.library.collab.submit_models import Merged, Saved, SubmitRequest
from onyx.server.features.library.models import (
    Uploaded,
)
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.library import LibraryManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.library.conftest import LibraryDrive

_V1 = (
    b"# Launch plan\n\n"
    b"## Goals\n\n"
    b"Ship the beta to ten teams.\n\n"
    b"The beta has no public announcement.\n\n"
    b"Each team gets one guide.\n\n"
    b"## Steps\n\n"
    b"Train support in May.\n"
)
_OWNER_EDIT = _V1.replace(b"ten teams", b"twelve teams")
_OTHER_CHAT_EDIT = _V1.replace(b"in May", b"in June")
_MERGED = _OWNER_EDIT.replace(b"in May", b"in June")
_UPLOAD = _MERGED + b"\nBook the launch call.\n"

_OWNER_PURPOSE = "Raise the number of teams"
_OTHER_CHAT_PURPOSE = "Move the support training"


def _agent_save(
    drive: LibraryDrive,
    file_id: UUID,
    user: DATestUser,
    chat_id: UUID,
    content: bytes,
    purpose: str,
) -> Saved | Merged:
    """What an agent's save of a copy of version 1 gives. The drive fixture
    deletes the blob of the version."""
    result = submit(
        SubmitRequest(
            file_id=file_id,
            user_id=UUID(user.id),
            chat_session_id=chat_id,
            content=content,
            base_version=1,
            purpose=purpose,
        )
    )
    if isinstance(result, (Saved, Merged)):
        drive.file_ids.append(result.stored_file_id)
    assert isinstance(result, (Saved, Merged)), result
    return result


def test_the_owner_sees_two_agent_saves_and_an_upload(drive: LibraryDrive) -> None:
    owner = drive.owner
    file = drive.upload("launch-plan.md", _V1)
    owner_chat = ChatSessionManager.create(owner).id
    other_chat = ChatSessionManager.create(owner).id

    saved = _agent_save(
        drive, file.id, drive.owner, owner_chat, _OWNER_EDIT, _OWNER_PURPOSE
    )
    assert isinstance(saved, Saved)
    assert saved.version == 2
    # The agent of the other chat copied version 1 too: its save merges over
    # version 2.
    merged = _agent_save(
        drive, file.id, owner, other_chat, _OTHER_CHAT_EDIT, _OTHER_CHAT_PURPOSE
    )
    assert isinstance(merged, Merged)
    assert (merged.version, merged.merged_over_version) == (3, 2)
    assert merged.content == _MERGED
    uploaded = LibraryManager.upload_version(
        file.id, _UPLOAD, 3, owner, name="launch-plan.md"
    )
    if isinstance(uploaded, Uploaded):
        drive.file_ids.append(uploaded.file.file_id)
    assert isinstance(uploaded, Uploaded), uploaded

    feed = LibraryManager.get_feed(file.id, owner, after=1)
    assert (feed.newest_version, feed.skipped) == (4, 0)
    by_owner, by_other_chat, upload = feed.entries
    assert [by_owner.version, by_other_chat.version, upload.version] == [2, 3, 4]

    assert by_owner.made_by_onyx and by_owner.created_by is None
    assert by_owner.on_behalf_of is not None
    assert by_owner.on_behalf_of.id == UUID(drive.owner.id)
    assert by_owner.change is not None
    assert by_owner.change.status == LibraryChangeStatus.SAVED
    assert (by_owner.change.base_version, by_owner.change.merged_over_version) == (
        1,
        None,
    )
    assert by_owner.change.format_name == "markdown"
    assert by_owner.change.purpose == _OWNER_PURPOSE
    assert [change.after for change in by_owner.change.changes] == [
        "Ship the beta to twelve teams.\n\n"
    ]

    assert by_other_chat.made_by_onyx
    assert by_other_chat.on_behalf_of is not None
    assert by_other_chat.on_behalf_of.id == UUID(owner.id)
    assert by_other_chat.change is not None
    assert by_other_chat.change.status == LibraryChangeStatus.MERGED
    assert (
        by_other_chat.change.base_version,
        by_other_chat.change.merged_over_version,
    ) == (
        1,
        2,
    )
    assert by_other_chat.change.purpose == _OTHER_CHAT_PURPOSE
    # What the merged version changed in version 2: the other chat's line only.
    assert [change.after for change in by_other_chat.change.changes] == [
        "Train support in June.\n"
    ]

    # An upload records no change row.
    assert not upload.made_by_onyx
    assert upload.created_by is not None
    assert upload.created_by.id == UUID(owner.id)
    assert upload.change is None
    assert upload.size == len(_UPLOAD)
