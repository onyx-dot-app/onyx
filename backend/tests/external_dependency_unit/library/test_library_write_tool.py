"""`library_write` and the append edit of `library_edit`, with co-editing on,
through the real database, file store and submit function, on the fake
sandbox of test_coedit_tools.py."""

import posixpath
from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.chat.files import build_chat_files_prompt
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.library_checkouts import list_checkouts_for_chat
from onyx.db.library_placement import chat_file_at_path
from onyx.db.library_roots import ensure_my_files_root
from onyx.db.models import ChatArtifact
from onyx.server.features.sandbox.models import session_workspace
from onyx.tools.tool_implementations.sandbox.artifact_operations import (
    approval_cards,
)
from onyx.tools.tool_implementations.sandbox.models import (
    LibraryCreateLibraryFileArguments,
    LibraryEditArguments,
    LibraryWriteArguments,
    PublishedFiles,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.library_coedit_helpers import (
    CoeditFile,
    coedit_file,
    save_version,
)
from tests.external_dependency_unit.library.test_coedit_tools import (
    _V1,
    _Agent,
    _content,
    _Indexed,
    _published,
    _versions,
    coedit_on,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

_POEM = "# Duck\n\nA duck on the pond.\n"


@pytest.fixture(autouse=True)
def indexed(monkeypatch: pytest.MonkeyPatch) -> _Indexed:
    return coedit_on(monkeypatch)


@pytest.fixture
def file(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[CoeditFile, None, None]:
    owner = make_test_user("library_write_owner")
    with coedit_file(
        db_session, owner, name=f"plan-{uuid4().hex[:8]}.md", content=_V1
    ) as created:
        yield created


def _write_new(agent: _Agent, name: str, content: str = _POEM) -> UUID:
    result = agent.run(LibraryWriteArguments, {"name": name, "content": content})
    assert isinstance(result.details, PublishedFiles)
    [shown] = _published(result).files
    assert shown.version_number == 1
    return shown.library_file_id


def test_a_new_document_goes_to_my_files_with_no_vm(
    db_session: Session, file: CoeditFile, indexed: _Indexed
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    file_id = _write_new(owner, "duck.md")
    owner.turn.start_call.assert_not_called()
    assert _content(db_session, file_id, 1) == _POEM.encode()
    path = posixpath.join(session_workspace(file.chat_id), "duck.md")
    with get_session_with_current_tenant() as session:
        assert chat_file_at_path(session, chat_session_id=file.chat_id, path=path) == (
            file_id
        )
        # No VM copy: nothing to record.
        assert list_checkouts_for_chat(session, chat_session_id=file.chat_id) == []
        # A document is kept: it is in the top of the owner's My files.
        placed = session.execute(
            select(ChatArtifact.folder_id, ChatArtifact.root_id).where(
                ChatArtifact.id == file_id
            )
        ).one()
        root_id = ensure_my_files_root(session, file.owner.id)
        assert (placed.folder_id, placed.root_id) == (root_id, root_id)
    assert indexed.by_tools == [file_id]

    # A later turn's prompt names the document, with no VM path.
    prompt = build_chat_files_prompt(
        db_session, file.chat_id, [], library=True, vm=True
    )
    assert prompt is not None
    assert f"- duck.md (library_file_id {file_id}, version 1)\n" in prompt + "\n"


@pytest.mark.parametrize("name", ["count_to_10.py", "rows.csv"])
def test_new_code_or_data_goes_to_my_files_too(file: CoeditFile, name: str) -> None:
    owner = _Agent(file.owner, file.chat_id)
    file_id = _write_new(owner, name, "print(1)\n")
    with get_session_with_current_tenant() as session:
        placed = session.execute(
            select(ChatArtifact.folder_id, ChatArtifact.root_id).where(
                ChatArtifact.id == file_id
            )
        ).one()
        root_id = ensure_my_files_root(session, file.owner.id)
    assert (placed.folder_id, placed.root_id) == (root_id, root_id)


def test_a_second_new_document_of_the_same_name_changes_nothing(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    file_id = _write_new(owner, "duck.md")
    error = owner.error(LibraryWriteArguments, {"name": "duck.md", "content": "x"})
    assert error.startswith("Nothing changed: this chat has a file named duck.md")
    assert f"(library_file_id {file_id})" in error
    assert _versions(db_session, file_id) == [1]


def test_a_new_version_merges_a_change_saved_after_its_base(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    save_version(file, _V1.replace(b"gamma", b"gamma (done)"))
    result = owner.run(
        LibraryWriteArguments,
        {
            "file": str(file.file_id),
            "version_number": 1,
            "content": _V1.replace(b"alpha", b"alpha (Ana)").decode(),
            "purpose": "Name the owner.",
        },
    )
    shown = _published(result)
    assert [f.version_number for f in shown.files] == [3]
    assert shown.note is not None and "version 3 has them and yours" in shown.note
    assert _content(db_session, file.file_id, 3) == _V1.replace(
        b"alpha", b"alpha (Ana)"
    ).replace(b"gamma", b"gamma (done)")
    owner.turn.start_call.assert_not_called()


def test_a_new_text_needs_a_version_that_the_chat_read(
    db_session: Session, file: CoeditFile
) -> None:
    """A whole new text with no version, in a chat that read none, would drop
    the changes that the model did not see."""
    owner = _Agent(file.owner, file.chat_id)
    message = owner.error(
        LibraryWriteArguments,
        {"file": str(file.file_id), "content": "x", "purpose": "Rewrite."},
    )
    assert "read the file first" in message
    assert _versions(db_session, file.file_id) == [1]


def test_a_new_document_of_an_unshared_chat_asks_nothing(file: CoeditFile) -> None:
    request = LibraryWriteArguments(name="duck.md", content=_POEM)
    assert approval_cards(file.owner.id, request, in_chat=file.chat_id) == (
        None,
        None,
    )


def test_an_edit_with_no_quote_adds_its_text_at_the_end(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    owner.run(
        LibraryEditArguments,
        {
            "file": str(file.file_id),
            "version_number": 1,
            "edits": [{"new_text": "\ndelta\n"}],
            "purpose": "Add a step.",
        },
    )
    assert _content(db_session, file.file_id, 2) == _V1 + b"\ndelta\n"


def test_a_vm_file_at_the_documents_path_does_not_replace_it_unseen(
    db_session: Session, file: CoeditFile
) -> None:
    """The VM has no copy of a document, so a file there of the same name
    is not taken as one: the model copies the document first."""
    owner = _Agent(file.owner, file.chat_id)
    file_id = _write_new(owner, "duck.md")
    owner.vm.files[owner.vm._path("duck.md")] = b"# Duck\n\nTwo ducks.\n"
    error = owner.error(LibraryCreateLibraryFileArguments, {"file": "duck.md"})
    assert "there is no copy of this file at duck.md" in error
    assert _versions(db_session, file_id) == [1]
