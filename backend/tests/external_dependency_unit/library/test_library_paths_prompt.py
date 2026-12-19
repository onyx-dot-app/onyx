"""The prompt section that names the chat's Library files, and the VM paths
whose publish saves a new version of them."""

from collections.abc import Generator

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.chat.files import build_chat_files_prompt
from onyx.db.library_checkouts import record_checkout
from onyx.db.models import ChatArtifactVersion
from onyx.file_store.models import SessionFile, SessionFileSource
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.library_coedit_helpers import (
    CoeditFile,
    coedit_file,
    save_version,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


@pytest.fixture
def file(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[CoeditFile, None, None]:
    with coedit_file(db_session, make_test_user("library_paths_prompt")) as created:
        yield created


def test_a_chat_without_a_copy_gets_no_section(
    db_session: Session, file: CoeditFile
) -> None:
    assert (
        build_chat_files_prompt(db_session, file.chat_id, [], library=True, vm=True)
        is None
    )


def test_a_copy_names_its_path_file_and_version(
    db_session: Session, file: CoeditFile
) -> None:
    """A model published a user's change to a file of the chat as a new
    file: the prompt did not say which path saves into which file."""
    record_checkout(
        db_session,
        chat_session_id=file.chat_id,
        file_id=file.file_id,
        vm_path="poems/duck.txt",
        base_version=1,
        base_sha256="a" * 64,
    )
    prompt = build_chat_files_prompt(
        db_session, file.chat_id, [], library=True, vm=True
    )
    assert prompt is not None
    assert (
        f"- {file.name} (library_file_id {file.file_id}, version 1): copy in the "
        "VM at poems/duck.txt"
    ) in prompt

    save_version(file, b"version 2")
    prompt = build_chat_files_prompt(
        db_session, file.chat_id, [], library=True, vm=True
    )
    assert prompt is not None
    assert "version 1; the Library has version 2): copy" in prompt


def test_a_turn_without_a_vm_names_no_copy(
    db_session: Session, file: CoeditFile
) -> None:
    """A turn with only the document tools cannot change a VM copy."""
    record_checkout(
        db_session,
        chat_session_id=file.chat_id,
        file_id=file.file_id,
        vm_path="poems/duck.txt",
        base_version=1,
        base_sha256="a" * 64,
    )
    prompt = build_chat_files_prompt(
        db_session, file.chat_id, [], library=True, vm=False
    )
    assert prompt is not None
    assert f"- {file.name} (library_file_id {file.file_id}, version 1)\n" in (
        prompt + "\n"
    )
    assert "VM" not in prompt


def test_the_chat_files_prompt_names_a_library_file_once(
    db_session: Session, file: CoeditFile
) -> None:
    """A published version is a file of its message too: the chat files
    section leaves out each version of a file that the Library section
    lists, and keeps the chat session ID."""
    record_checkout(
        db_session,
        chat_session_id=file.chat_id,
        file_id=file.file_id,
        vm_path="poems/duck.txt",
        base_version=1,
        base_sha256="a" * 64,
    )
    save_version(file, b"version 2")
    versions = db_session.scalars(
        select(ChatArtifactVersion.file_id).where(
            ChatArtifactVersion.artifact_id == file.file_id
        )
    ).all()
    assert len(versions) == 2
    published = [
        SessionFile(file_id=stored, filename=file.name, source=SessionFileSource.CHAT)
        for stored in versions
    ]
    upload = SessionFile(
        file_id="upload-1", filename="notes.pdf", source=SessionFileSource.CHAT
    )

    prompt = build_chat_files_prompt(
        db_session, file.chat_id, [*published, upload], library=True, vm=True
    )
    assert prompt is not None
    assert "- upload-1: notes.pdf (chat)" in prompt
    assert prompt.count(file.name) == 1
    assert f"library_file_id {file.file_id}" in prompt

    only_published = build_chat_files_prompt(
        db_session, file.chat_id, published, library=True, vm=True
    )
    assert only_published is not None
    assert f"Chat session ID: {file.chat_id}" in only_published
    assert only_published.count(file.name) == 1

    # Without the Library section, the versions stay in the chat files.
    without = build_chat_files_prompt(
        db_session, file.chat_id, published, library=False, vm=True
    )
    assert without is not None
    assert all(stored in without for stored in versions)
