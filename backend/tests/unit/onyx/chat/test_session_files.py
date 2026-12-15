"""The chat's file list: one entry per file, with the names of a content-free
turn from the live request, and a prompt that stays inside its budget."""

from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from onyx.chat.files import (
    build_session_files_prompt,
    chat_session_stored_file_ids,
    collect_available_file_ids,
    list_session_files,
)
from onyx.chat.models import ContextUserFiles
from onyx.configs.constants import MessageType
from onyx.db.models import ChatMessage, ChatSession, Persona, User, UserFile
from onyx.file_store.models import (
    ChatFileType,
    FileDescriptor,
    SessionFile,
    SessionFileSource,
)


def _message(*descriptors: FileDescriptor) -> ChatMessage:
    return ChatMessage(message_type=MessageType.USER, files=list(descriptors))


def test_an_attachment_of_a_project_file_is_listed_once_by_its_user_file_id() -> None:
    project_file = UserFile(id=uuid4(), file_id="stored-plan", name="plan.pdf")
    upper_id = uuid4()
    files = list_session_files(
        [
            _message(
                # A project file attached by its stored file ID.
                FileDescriptor(id="stored-plan", type=ChatFileType.DOC),
                FileDescriptor(
                    id="stored-notes",
                    type=ChatFileType.DOC,
                    name="notes.txt",
                    user_file_id=str(upper_id).upper(),
                ),
            )
        ],
        ContextUserFiles(project=[project_file], agent=[]),
    )

    assert [(f.file_id, f.filename, f.source) for f in files] == [
        (str(project_file.id), "plan.pdf", SessionFileSource.CHAT),
        (str(upper_id), "notes.txt", SessionFileSource.CHAT),
    ]


def test_a_content_free_turn_takes_the_names_from_the_live_request() -> None:
    stored = FileDescriptor(id="stored-front", type=ChatFileType.IMAGE)
    live = FileDescriptor(id="stored-front", type=ChatFileType.IMAGE, name="front.png")

    files = list_session_files(
        [_message(stored)], ContextUserFiles(project=[], agent=[]), [live]
    )

    assert [f.filename for f in files] == ["front.png"]


@pytest.mark.parametrize(
    ("name_length", "count", "listed"),
    [(10, 3, True), (100_000, 1, True), (150, 199, False)],
)
def test_the_prompt_lists_files_only_inside_its_budget(
    name_length: int, count: int, listed: bool
) -> None:
    files = [
        SessionFile(
            file_id=str(uuid4()),
            filename="x" * name_length,
            source=SessionFileSource.CHAT,
        )
        for _ in range(count)
    ]

    prompt = build_session_files_prompt(uuid4(), files)

    assert prompt is not None
    assert (f"- {files[0].file_id}: " in prompt) is listed
    # A long name is cut, so one line stays small.
    assert len(prompt) < 30_000


def test_the_file_reader_accepts_an_attachments_user_file_id() -> None:
    user_file_id = uuid4()
    stored_id = uuid4()

    available = collect_available_file_ids(
        [
            _message(
                FileDescriptor(
                    id=str(stored_id),
                    type=ChatFileType.DOC,
                    user_file_id=str(user_file_id),
                )
            )
        ],
        [],
    )

    assert available.chat_file_ids == [stored_id]
    assert available.user_file_ids == [UUID(str(user_file_id))]


@pytest.mark.parametrize("owner_can_use_agent", [True, False])
def test_a_project_file_stays_downloadable_when_it_is_also_an_agent_file(
    monkeypatch: pytest.MonkeyPatch, owner_can_use_agent: bool
) -> None:
    shared = UserFile(id=uuid4(), file_id="stored-shared", name="shared.pdf")
    agent_only = UserFile(id=uuid4(), file_id="stored-agent", name="agent.pdf")
    persona = Persona(id=7, user_files=[shared, agent_only])
    chat_session = ChatSession(
        id=uuid4(), user=User(id=uuid4()), persona=persona, persona_id=7, project_id=3
    )
    monkeypatch.setattr(
        "onyx.chat.files.get_chat_session_file_descriptors", lambda *_args: []
    )
    monkeypatch.setattr(
        "onyx.chat.files.get_user_files_from_project", lambda **_kwargs: [shared]
    )
    monkeypatch.setattr(
        "onyx.chat.files.user_can_access_persona",
        lambda *_args: owner_can_use_agent,
    )
    monkeypatch.setattr(
        "onyx.chat.files.get_chat_session_agent_ids", lambda *_args: {7}
    )
    monkeypatch.setattr(
        "onyx.chat.files.get_persona_for_chat_turn", lambda *_args: persona
    )

    stored_ids = chat_session_stored_file_ids(
        chat_session, MagicMock(), attachments_only=False
    )

    assert stored_ids == (
        {"stored-shared", "stored-agent"} if owner_can_use_agent else {"stored-shared"}
    )
