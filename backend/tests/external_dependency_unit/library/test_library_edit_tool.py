"""`library_edit` and the forced replace with co-editing on, through the real
database, file store and submit function, on the fake sandbox of
test_coedit_tools.py."""

import json
from collections.abc import Callable, Generator, Mapping
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import LibraryChangeStatus
from onyx.integrations.models import (
    LIBRARY_FORCED_WRITE_ACTION,
    LIBRARY_UNRULED_WRITE_ACTION,
)
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.tools.models import (
    APPROVAL_BOUND_KEY,
    ToolApprovalScope,
    ToolContext,
)
from onyx.tools.tool_implementations.sandbox import (
    artifact_operations,
    library_coedit,
)
from onyx.tools.tool_implementations.sandbox.artifact_operations import (
    _FORCED_KEY,
    _FORCED_LINE,
    NOT_APPROVED_FORCED,
    approval_cards,
)
from onyx.tools.tool_implementations.sandbox.library_coedit import (
    TELL_USER_OF_MERGE,
)
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactsRead,
    ForcedReplaceArguments,
    LibraryEditArguments,
    LibraryReadArguments,
    LibraryReplaceLibraryFileArguments,
    PublishedFiles,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import LibraryEditTool
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.library_coedit_helpers import (
    CoeditFile,
    coedit_file,
    get_file_change,
    save_version,
)
from tests.external_dependency_unit.library.test_coedit_tools import (
    _APPROVED,
    _V1,
    _Agent,
    _chat_of,
    _content,
    _editor,
    _Indexed,
    _no_identity,
    _published,
    _versions,
    coedit_on,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


@pytest.fixture(autouse=True)
def indexed(monkeypatch: pytest.MonkeyPatch) -> _Indexed:
    return coedit_on(monkeypatch)


@pytest.fixture
def file(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[CoeditFile, None, None]:
    owner = make_test_user("library_edit_owner")
    with coedit_file(
        db_session, owner, name=f"notes-{uuid4().hex[:8]}.md", content=_V1
    ) as created:
        yield created


_PURPOSE = "Name the owner of each step."


def _edit_arguments(
    file_id: UUID | str,
    edits: Mapping[str, str],
    version: int | None = 1,
) -> dict[str, object]:
    return {
        "file": str(file_id),
        **({} if version is None else {"version_number": version}),
        "edits": [{"old_text": old, "new_text": new} for old, new in edits.items()],
        "purpose": _PURPOSE,
    }


def _edit(
    agent: _Agent,
    file_id: UUID | str,
    edits: Mapping[str, str],
    version: int | None = 1,
    approval_id: str | None = _APPROVED,
) -> ToolResult:
    return agent.run(
        LibraryEditArguments, _edit_arguments(file_id, edits, version), approval_id
    )


def _edit_error(
    agent: _Agent,
    file_id: UUID | str,
    edits: Mapping[str, str],
    version: int | None = 1,
    approval_id: str | None = _APPROVED,
) -> str:
    return agent.error(
        LibraryEditArguments, _edit_arguments(file_id, edits, version), approval_id
    )


def test_an_edit_of_the_users_own_file_saves_with_no_vm(
    db_session: Session, file: CoeditFile, indexed: _Indexed
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    result = _edit(owner, file.file_id, {"alpha": "alpha (Ana)"})
    assert isinstance(result.details, PublishedFiles)
    shown = _published(result)
    assert ([f.version_number for f in shown.files], shown.note) == ([2], None)
    assert _content(db_session, file.file_id, 2) == _V1.replace(
        b"alpha", b"alpha (Ana)"
    )
    owner.turn.start_call.assert_not_called()
    with get_session_with_current_tenant() as session:
        change = get_file_change(session, file_id=file.file_id, version=2)
    assert change is not None
    assert (change.status, change.base_version, change.purpose) == (
        LibraryChangeStatus.SAVED,
        1,
        _PURPOSE,
    )
    assert indexed.by_submit == [file.file_id]


def test_an_edit_of_a_file_of_another_user_is_refused(
    db_session: Session, make_test_user: MakeTestUser, file: CoeditFile
) -> None:
    other_user = make_test_user("library_edit_other")
    other = _Agent(other_user, _chat_of(db_session, other_user))
    request = LibraryEditArguments.model_validate(
        _edit_arguments(file.file_id, {"beta": "beta, checked"})
    )
    assert approval_cards(other_user.id, request, in_chat=other.chat_id) == (
        None,
        None,
    )
    message = _edit_error(other, file.file_id, {"beta": "beta, checked"})
    assert message == f"No file {file.file_id} that you can change"
    _no_identity(message, file.owner)
    assert _versions(db_session, file.file_id) == [1]


def test_an_edit_that_names_no_version_starts_from_the_newest(
    db_session: Session, file: CoeditFile
) -> None:
    """A chat that read no version of the file edits the newest: the edit
    quotes the text it changes, so it drops nothing it did not see."""
    owner = _Agent(file.owner, file.chat_id)
    tool = LibraryEditTool(owner.turn)
    arguments: dict[str, JsonValue] = {
        "file": str(file.file_id),
        "edits": [{"old_text": "alpha", "new_text": "alpha!"}],
        "purpose": _PURPOSE,
    }
    assert tool.approval_details(arguments, run_id="run", call_id="call") is None
    tool._run(
        ToolInvocation(
            call_id="approved-call",
            arguments=arguments,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        ToolContext(),
    )
    assert _versions(db_session, file.file_id) == [1, 2]
    assert b"alpha!" in _content(db_session, file.file_id, 2)


def test_an_edit_of_an_older_version_merges_or_gives_the_conflict(
    db_session: Session, file: CoeditFile
) -> None:
    editor = _editor(db_session, file)
    save_version(file, _V1.replace(b"gamma", b"gamma by the owner"))
    merged = _published(_edit(editor, file.file_id, {"alpha": "alpha by the editor"}))
    assert [f.version_number for f in merged.files] == [3]
    assert merged.note is not None
    assert TELL_USER_OF_MERGE in merged.note
    assert "version 3 has them and yours" in merged.note
    newest = _content(db_session, file.file_id, 3)
    assert b"alpha by the editor" in newest and b"gamma by the owner" in newest
    with get_session_with_current_tenant() as session:
        change = get_file_change(session, file_id=file.file_id, version=3)
    assert change is not None
    assert (change.status, change.base_version, change.merged_over_version) == (
        LibraryChangeStatus.MERGED,
        1,
        2,
    )

    save_version(file, newest.replace(b"beta", b"beta by the owner"))
    message = _edit_error(
        editor, file.file_id, {"beta": "beta by the editor"}, version=3
    )
    assert message.startswith(
        "Nothing changed: 1 of your changes conflict with changes saved after "
        "version 3 (the newest is version 4). Read version 4"
    )
    assert "beta by the editor" in message
    _no_identity(message, file.owner)
    assert _versions(db_session, file.file_id) == [1, 2, 3, 4]


def test_an_edit_whose_text_is_not_in_its_version_changes_nothing(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    message = _edit_error(owner, file.file_id, {"alpha": "a", "delta": "d"})
    assert message.startswith("Nothing changed: edit 2 of 2: The quote is not in")
    assert "apply to version 1" in message
    assert _versions(db_session, file.file_id) == [1]


@pytest.fixture
def docx(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[CoeditFile, None, None]:
    with coedit_file(
        db_session,
        make_test_user("library_edit_docx_owner"),
        name="plan.docx",
        content=b"PK not really a document",
    ) as created:
        yield created


def test_an_office_file_is_refused(db_session: Session, docx: CoeditFile) -> None:
    owner = _Agent(docx.owner, docx.chat_id)
    assert _edit_error(owner, docx.file_id, {"really": "truly"}) == (
        library_coedit.EDIT_TEXT_ONLY.format(name="plan.docx")
    )
    assert _versions(db_session, docx.file_id) == [1]


def test_two_users_edit_one_version_and_both_changes_stay(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    editor = _editor(db_session, file)
    first = _published(_edit(owner, file.file_id, {"alpha": "alpha by the owner"}))
    second = _published(_edit(editor, file.file_id, {"gamma": "gamma by the editor"}))
    assert [f.version_number for f in first.files + second.files] == [2, 3]
    assert first.note is None and second.note is not None
    _no_identity(second.model_dump_json(), file.owner)
    newest = _content(db_session, file.file_id, 3)
    assert newest == _V1.replace(b"alpha", b"alpha by the owner").replace(
        b"gamma", b"gamma by the editor"
    )


def test_a_pasted_library_url_names_the_file_and_its_version(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    page = f"{WEB_DOMAIN}/app/library/files/{file.file_id}"
    read = ArtifactsRead.model_validate_json(
        owner.run(LibraryReadArguments, {"read": [{"file_id": page}]}).content
    )
    assert [item.file.version_number for item in read.items] == [1]
    saved = _published(
        _edit(owner, f"{page}?version=1", {"alpha": "alpha, read"}, version=None)
    )
    assert [f.version_number for f in saved.files] == [2]
    assert _versions(db_session, file.file_id) == [1, 2]


def _replace_after_a_save(
    agent: _Agent,
    file: CoeditFile,
    model: type[LibraryReplaceLibraryFileArguments],
) -> str:
    """The agent copies the file, the owner saves a change to gamma, the
    agent changes alpha in its copy and replaces from it with `model`."""
    path = agent.copy(file.file_id)
    save_version(file, _V1.replace(b"gamma", b"gamma by the owner"))
    agent.edit(path, b"alpha", b"alpha by the agent")
    return agent.run(
        model, {"library_file_id": str(file.file_id), "file": path}
    ).content


@pytest.mark.parametrize("own_chat", [True, False], ids=["file_chat", "other_chat"])
def test_a_forced_replace_overwrites_with_no_merge(
    db_session: Session, file: CoeditFile, own_chat: bool
) -> None:
    agent = _Agent(file.owner, file.chat_id) if own_chat else _editor(db_session, file)
    shown = json.loads(_replace_after_a_save(agent, file, ForcedReplaceArguments))
    assert [f["version_number"] for f in shown["files"]] == [3]
    assert "note" not in shown
    assert _content(db_session, file.file_id, 3) == _V1.replace(
        b"alpha", b"alpha by the agent"
    )
    with get_session_with_current_tenant() as session:
        change = get_file_change(session, file_id=file.file_id, version=3)
    assert change is not None
    assert (change.status, change.merged_over_version) == (
        LibraryChangeStatus.SAVED,
        None,
    )


def test_a_replace_that_is_not_forced_merges(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    _replace_after_a_save(owner, file, LibraryReplaceLibraryFileArguments)
    newest = _content(db_session, file.file_id, 3)
    assert b"alpha by the agent" in newest and b"gamma by the owner" in newest


def _approves(
    action: str, card: dict[str, JsonValue]
) -> Callable[[Session, str | None, ToolApprovalScope], MagicMock | None]:
    """An `approved_request` whose approved request has `card` under
    `action` only."""
    return lambda _db, _approval_id, scope: (
        MagicMock(arguments=card) if scope.builtin_action == action else None
    )


def test_a_forced_replace_of_the_users_own_file_needs_the_forced_card(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    path = owner.copy(file.file_id)
    owner.edit(path, b"alpha", b"alpha, forced")
    forced = {"library_file_id": str(file.file_id), "file": path}
    # The approved card must be the forced card with its line: a card of
    # another action, or one without the line, approves nothing.
    bound: dict[str, JsonValue] = {
        APPROVAL_BOUND_KEY: {"file_ids": [str(file.file_id)]}
    }
    for approved in (
        _approves(LIBRARY_UNRULED_WRITE_ACTION, {_FORCED_KEY: _FORCED_LINE}),
        _approves(LIBRARY_FORCED_WRITE_ACTION, bound),
    ):
        monkeypatch.setattr(artifact_operations, "approved_request", approved)
        assert owner.error(ForcedReplaceArguments, forced) == NOT_APPROVED_FORCED
    assert _versions(db_session, file.file_id) == [1]
    monkeypatch.setattr(
        artifact_operations,
        "approved_request",
        _approves(LIBRARY_FORCED_WRITE_ACTION, {_FORCED_KEY: _FORCED_LINE}),
    )
    shown = json.loads(owner.run(ForcedReplaceArguments, forced).content)
    assert [f["version_number"] for f in shown["files"]] == [2]
