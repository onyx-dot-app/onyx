"""The prompt section that names the chat's Library files, and the VM paths
whose publish saves a new version of them."""

from collections.abc import Generator

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.chat import files
from onyx.chat.files import build_chat_files_prompt
from onyx.db import library_chat_files
from onyx.db.chat import save_chat_artifact
from onyx.db.library_chat_files import note_chat_files
from onyx.db.library_checkouts import mark_copy_in_flight, record_checkout
from onyx.db.library_files import save_chat_file_to_library
from onyx.db.models import ChatArtifactVersion
from onyx.file_store.models import SessionFile, SessionFileSource
from onyx.tools.tool_implementations.sandbox.models import ArtifactAtPath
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
    assert "version 1; the newest version is 2): copy" in prompt


def test_a_read_after_the_copy_gives_the_read_version_and_the_copys_own(
    db_session: Session, file: CoeditFile
) -> None:
    record_checkout(
        db_session,
        chat_session_id=file.chat_id,
        file_id=file.file_id,
        vm_path="poems/duck.txt",
        base_version=1,
        base_sha256="a" * 64,
    )
    save_version(file, b"version 2")
    note_chat_files(db_session, file.chat_id, [(file.file_id, 2)])
    db_session.commit()
    line = f"- {file.name} (library_file_id {file.file_id}, version 2)"
    prompt = build_chat_files_prompt(
        db_session, file.chat_id, [], library=True, vm=True
    )
    assert prompt is not None
    assert f"{line}: copy of version 1 in the VM at poems/duck.txt" in prompt
    without_vm = build_chat_files_prompt(
        db_session, file.chat_id, [], library=True, vm=False
    )
    assert without_vm is not None and line in without_vm


def test_a_file_that_the_chat_only_published_shows_a_newer_version(
    db_session: Session, file: CoeditFile
) -> None:
    published = save_chat_artifact(
        b"one",
        name="only.md",
        mime_type="text/markdown",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactAtPath(chat_session_id=file.chat_id, path="/w/only.md"),
    )
    assert published.artifact_id is not None
    save_chat_file_to_library(db_session, file.owner, published.artifact_id, None)
    db_session.commit()
    # A version that this chat did not make.
    save_version(
        file.model_copy(update={"file_id": published.artifact_id, "name": "only.md"}),
        b"two",
    )
    prompt = build_chat_files_prompt(
        db_session, file.chat_id, [], library=True, vm=True
    )
    assert prompt is not None
    assert "version 1; the newest version is 2)" in prompt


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


def test_a_file_with_more_copies_has_one_line(
    db_session: Session, file: CoeditFile
) -> None:
    save_version(file, b"version 2")
    for path, version in (("a.txt", 1), ("b.txt", 2)):
        record_checkout(
            db_session,
            chat_session_id=file.chat_id,
            file_id=file.file_id,
            vm_path=path,
            base_version=version,
            base_sha256="a" * 64,
        )
    prompt = build_chat_files_prompt(
        db_session, file.chat_id, [], library=True, vm=True
    )
    assert prompt is not None
    assert prompt.count(str(file.file_id)) == 1
    assert (
        "version 2): copy in the VM at b.txt; copy of version 1 in the VM at a.txt"
        in prompt
    )


def test_a_copy_keeps_the_read_version_when_the_chat_works_with_more_files(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(library_chat_files, "MAX_LISTED_CHAT_FILES", 1)
    save_version(file, b"version 2\n")
    with coedit_file(db_session, file.owner, name="other.txt") as other:
        record_checkout(
            db_session,
            chat_session_id=file.chat_id,
            file_id=file.file_id,
            vm_path="poems/duck.txt",
            base_version=1,
            base_sha256="a" * 64,
        )
        for each, version in ((file, 2), (other, 1)):
            note_chat_files(db_session, file.chat_id, [(each.file_id, version)])
            db_session.commit()
        prompt = build_chat_files_prompt(
            db_session, file.chat_id, [], library=True, vm=True
        )
    assert prompt is not None
    [line] = [line for line in prompt.splitlines() if "poems/duck.txt" in line]
    assert "the newest version is" not in line, line


def test_long_copy_paths_do_not_fill_the_prompt(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    with coedit_file(db_session, file.owner, name="other.txt") as other:
        for each in (file, other):
            record_checkout(
                db_session,
                chat_session_id=file.chat_id,
                file_id=each.file_id,
                vm_path=f"{'d' * 200}/{each.file_id}.txt",
                base_version=1,
                base_sha256="a" * 64,
            )
        monkeypatch.setattr(files, "SESSION_FILE_LIST_MAX_CHARS", 600)
        prompt = build_chat_files_prompt(
            db_session, file.chat_id, [], library=True, vm=True
        )
    assert prompt is not None
    # The latest copy is first.
    assert str(other.file_id) in prompt and str(file.file_id) not in prompt
    assert "- and 1 more files; library_list finds them" in prompt


def test_a_copy_that_did_not_finish_is_not_a_read_or_a_copy(
    db_session: Session, file: CoeditFile
) -> None:
    mark_copy_in_flight(
        db_session,
        chat_session_id=file.chat_id,
        file_id=file.file_id,
        vm_path="poems/duck.txt",
        version=1,
        sha256="a" * 64,
    )
    prompt = build_chat_files_prompt(
        db_session, file.chat_id, [], library=True, vm=True
    )
    assert prompt is not None
    assert f"(library_file_id {file.file_id}, not read yet" in prompt
    assert "poems/duck.txt" not in prompt
