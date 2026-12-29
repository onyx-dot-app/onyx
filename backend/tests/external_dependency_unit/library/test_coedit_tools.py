"""The Library tools with co-editing on, through the real database, file
store and submit function, on a fake sandbox: a copy records its checkout
after its write, and each new version goes through the submit function."""

import contextvars
import hashlib
import json
import posixpath
import threading
from collections.abc import Callable, Generator, Mapping
from io import BytesIO
from typing import IO, Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import grpc
import pptx
import pytest
from pydantic import BaseModel, JsonValue
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from onyx.configs import app_configs
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db import library_files
from onyx.db.chat import attach_chat_artifact_renders, save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import LibraryChangeStatus
from onyx.db.library_chat_files import list_chat_files
from onyx.db.library_checkouts import (
    Checkout,
    get_checkout,
    record_checkout_if_unchanged,
)
from onyx.db.models import ChatArtifact, ChatArtifactVersion, ChatSession, User
from onyx.file_store.file_store import get_default_file_store
from onyx.integrations.models import LIBRARY_FORCED_WRITE_ACTION
from onyx.library.collab import submit as submit_module
from onyx.library.collab.submit_models import SubmitRequest
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.llm.models import ToolResult
from onyx.microvm.daemon_client import SandboxDaemonError, SandboxDaemonErrorReason
from onyx.microvm.models import FileEntry, FileListing, FileType
from onyx.server.features.sandbox.harness_base import (
    ONYX_VM_FILES_ROOT,
    SandboxFileNotFoundError,
    session_relative_path,
)
from onyx.server.features.sandbox.models import (
    HarnessSandboxRef,
    RenderedPreview,
    session_workspace,
)
from onyx.tools.models import APPROVAL_BOUND_KEY, ToolApprovalScope, ToolCallException
from onyx.tools.tool_implementations.sandbox import (
    artifact_operations,
    file_copies,
    library_coedit,
)
from onyx.tools.tool_implementations.sandbox.errors import tool_error
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    ArtifactById,
    ArtifactPublished,
    LibraryCreateLibraryFileArguments,
    LibraryPrepareMaterializeArguments,
    LibraryReadArguments,
    LibraryReplaceLibraryFileArguments,
    LibraryRequest,
    ManageLibraryArguments,
    ManageResult,
    ManageResults,
    MaterializedItems,
    PublishedFiles,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.library_coedit_helpers import (
    CoeditFile,
    coedit_file,
    get_file_change,
    save_version,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

_V1 = b"# Plan\n\nalpha\n\nbeta\n\ngamma\n"
_DIR = "docs"
_APPROVED = "approved-call"


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


class _SessionFiles:
    """The file calls of one fake VM in one chat session."""

    def __init__(self, vm: "_Vm") -> None:
        self.vm = vm

    def write(
        self, path: str, data: IO[bytes], *, timeout_seconds: float, overwrite: bool
    ) -> None:
        del timeout_seconds
        if self.vm.fail_copies:
            raise RuntimeError("the disk is full")
        hook, self.vm.before_write = self.vm.before_write, None
        if hook is not None:
            hook()
        if not overwrite and path in self.vm.files:
            raise SandboxDaemonError(
                grpc.StatusCode.ALREADY_EXISTS,
                path,
                SandboxDaemonErrorReason.FILE_EXISTS,
            )
        self.vm.files[path] = data.read()

    def list_files(
        self, directory: str, *, max_entries: int, include_hidden: bool = False
    ) -> FileListing:
        del max_entries, include_hidden
        return FileListing(
            entries=[
                FileEntry(
                    path=path,
                    name=posixpath.basename(path),
                    type=FileType.REGULAR,
                    size=len(data),
                    mode=0o644,
                    modified_at=None,
                    link_target="",
                )
                for path, data in self.vm.files.items()
                if posixpath.dirname(path) == directory
            ],
            truncated=False,
        )

    def mark_busy(self, seconds: float | None) -> None:
        del seconds


class _Vm:
    """A fake sandbox of one chat: its files by session-relative path."""

    def __init__(self, chat_id: UUID) -> None:
        self.chat_id = chat_id
        self.files: dict[str, bytes] = {}
        self.fail_copies = False
        self.fail_write_back = False
        # A write-back that stores other bytes than it was given.
        self.garble_write_back = False
        # Runs once at the next read of a file, before the read.
        self.before_read: Callable[[], None] | None = None
        # Runs once at the next copy into the VM, before the write.
        self.before_write: Callable[[], None] | None = None
        self.renders = 0
        # The converter rejects every file, as it does a damaged one.
        self.reject_renders = False

    def _path(self, path: str) -> str:
        return session_relative_path(self.chat_id, path)

    def read_file(self, ref: HarnessSandboxRef, path: str, *, max_bytes: int) -> bytes:
        del ref, max_bytes
        hook, self.before_read = self.before_read, None
        if hook is not None:
            hook()
        try:
            return self.files[self._path(path)]
        except KeyError:
            raise SandboxFileNotFoundError(path) from None

    def write_file(
        self,
        ref: HarnessSandboxRef,
        path: str,
        data: bytes,
        *,
        mode: int = 0o644,
        timeout_seconds: float | None = None,
    ) -> None:
        del ref, mode, timeout_seconds
        if self.fail_write_back:
            raise RuntimeError("the write failed")
        self.files[self._path(path)] = data + (b"\r" if self.garble_write_back else b"")

    def session_files(self, ref: HarnessSandboxRef) -> _SessionFiles:
        del ref
        return _SessionFiles(self)

    def render_preview(
        self, *_args: object, **_kwargs: object
    ) -> RenderedPreview | None:
        self.renders += 1
        if self.reject_renders:
            return None
        return RenderedPreview(first_page=b"jpeg", pdf=None)


class _Agent:
    """The Library tools of one user in one chat, on a fake sandbox."""

    def __init__(self, user: User, chat_id: UUID) -> None:
        self.user = user
        self.chat_id = chat_id
        self.vm = _Vm(chat_id)
        self.turn = MagicMock()
        self.turn.user_id = user.id
        self.turn.chat_session_id = chat_id
        self.turn.sandbox = self.vm
        self.turn.can_ask = True
        self.turn.start_call.return_value = HarnessSandboxRef(
            tenant_id="public", sandbox_id=uuid4(), session_id=chat_id
        )

    def run(
        self,
        model: type[BaseModel],
        arguments: Mapping[str, object],
        approval_id: str | None = _APPROVED,
        cancellation: CancellationSignal | None = None,
    ) -> ToolResult:
        request = model.model_validate(arguments)
        assert isinstance(request, LibraryRequest)
        return artifact_operations.run_operation(
            self.turn,
            cancellation or CancellationSignal(),
            request,
            conflict_message=lambda error: f"conflict {error.current_version}",
            approval_id=approval_id,
        )

    def error(
        self,
        model: type[BaseModel],
        arguments: Mapping[str, object],
        approval_id: str | None = _APPROVED,
    ) -> str:
        with pytest.raises(ToolCallException) as raised:
            self.run(model, arguments, approval_id)
        return raised.value.llm_facing_message

    def save_to_library(self, file_id: UUID) -> None:
        """Save this chat's file to the Library, so other chats reach it."""
        [result] = ManageResults.model_validate_json(
            self.run(
                ManageLibraryArguments,
                {
                    "operations": [
                        {
                            "operation": "save_to_library",
                            "target": {"library_file_id": str(file_id)},
                        }
                    ]
                },
            ).content
        ).results
        assert result.ok, result.error

    def copy(self, file_id: UUID) -> str:
        items = MaterializedItems.model_validate_json(
            self.run(
                LibraryPrepareMaterializeArguments,
                {
                    "items": [{"library_file_id": str(file_id)}],
                    "destination": {"directory": _DIR, "conflict_policy": "overwrite"},
                },
            ).content
        ).items
        [item] = items
        assert item.status == "written", item.error
        assert item.path is not None
        return item.path

    def replace(
        self, file_id: UUID, path: str, approval_id: str | None = _APPROVED
    ) -> ToolResult:
        return self.run(
            LibraryReplaceLibraryFileArguments,
            {"library_file_id": str(file_id), "file": path},
            approval_id,
        )

    def replace_error(self, file_id: UUID, path: str) -> str:
        return self.error(
            LibraryReplaceLibraryFileArguments,
            {"library_file_id": str(file_id), "file": path},
        )

    def edit(self, path: str, old: bytes, new: bytes) -> None:
        assert old in self.vm.files[path]
        self.vm.files[path] = self.vm.files[path].replace(old, new)

    def checkout(self, path: str) -> Checkout | None:
        with get_session_with_current_tenant() as db_session:
            return get_checkout(db_session, chat_session_id=self.chat_id, vm_path=path)


class _Indexed(BaseModel):
    by_submit: list[UUID] = []
    by_tools: list[UUID] = []


@pytest.fixture(autouse=True)
def indexed(monkeypatch: pytest.MonkeyPatch) -> _Indexed:
    return coedit_on(monkeypatch)


def coedit_on(monkeypatch: pytest.MonkeyPatch) -> _Indexed:
    """The approved request `_APPROVED` names each file; a copy write is
    tried once; index requests are recorded, not sent."""
    indexed = _Indexed()
    monkeypatch.setattr(
        submit_module, "send_chat_artifact_index_tasks", indexed.by_submit.extend
    )
    for module in (artifact_operations, library_files):
        monkeypatch.setattr(
            module, "send_chat_artifact_index_tasks", indexed.by_tools.extend
        )

    def approved(
        _db_session: Session, approval_id: str | None, scope: ToolApprovalScope
    ) -> MagicMock | None:
        if approval_id != _APPROVED:
            return None
        card: dict[str, JsonValue] = {
            APPROVAL_BOUND_KEY: {
                "file_ids": [str(file_id) for file_id in _every_file_id()]
            }
        }
        if scope.builtin_action == LIBRARY_FORCED_WRITE_ACTION:
            card[artifact_operations._FORCED_KEY] = artifact_operations._FORCED_LINE
        return MagicMock(arguments=card)

    monkeypatch.setattr(artifact_operations, "approved_request", approved)
    monkeypatch.setattr(file_copies, "COPY_TRIES", 1)
    return indexed


def _every_file_id() -> list[UUID]:
    with get_session_with_current_tenant() as db_session:
        return list(
            db_session.scalars(select(ChatArtifactVersion.artifact_id).distinct())
        )


@pytest.fixture
def file(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[CoeditFile, None, None]:
    owner = make_test_user("coedit_tools_owner")
    with coedit_file(
        db_session, owner, name=f"notes-{uuid4().hex[:8]}.md", content=_V1
    ) as created:
        yield created


def _chat_of(db_session: Session, user: User) -> UUID:
    chat = ChatSession(id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.commit()
    return chat.id


def _editor(db_session: Session, file: CoeditFile) -> _Agent:
    """The file's owner in a second chat: another agent of the same user."""
    return _Agent(file.owner, _chat_of(db_session, file.owner))


def _content(db_session: Session, file_id: UUID, version: int) -> bytes:
    db_session.expire_all()
    row = db_session.get(ChatArtifactVersion, (file_id, version))
    assert row is not None
    return get_default_file_store().read_file(row.file_id).read()


def _versions(db_session: Session, file_id: UUID) -> list[int]:
    db_session.expire_all()
    versions = db_session.scalars(
        select(ChatArtifactVersion.version)
        .where(ChatArtifactVersion.artifact_id == file_id)
        .order_by(ChatArtifactVersion.version)
    ).all()
    db_session.commit()
    return list(versions)


def _published(result: ToolResult) -> ArtifactPublished:
    return ArtifactPublished.model_validate_json(result.content)


def _no_identity(text: str, *users: User) -> None:
    for user in users:
        assert user.email not in text
        assert str(user.id) not in text


def test_two_agents_copy_one_file_and_both_replace_with_no_change_lost(
    db_session: Session,
    file: CoeditFile,
    indexed: _Indexed,
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    editor = _editor(db_session, file)
    owner_copy = owner.copy(file.file_id)
    editor_copy = editor.copy(file.file_id)
    assert owner_copy == editor_copy == f"{_DIR}/{file.name}"
    for agent in (owner, editor):
        checkout = agent.checkout(owner_copy)
        assert checkout is not None
        assert (checkout.base_version, checkout.base_sha256) == (1, _sha(_V1))

    owner.edit(owner_copy, b"alpha", b"alpha by the owner")
    editor.edit(editor_copy, b"gamma", b"gamma by the editor")
    saved = owner.replace(file.file_id, owner_copy)
    assert isinstance(saved.details, PublishedFiles)
    assert [(f.version_number, f.file_id) for f in _published(saved).files] == [
        (2, saved.details.files[0].file_id)
    ]
    assert _published(saved).note is None

    merged = editor.replace(file.file_id, editor_copy)
    shown = _published(merged)
    assert [f.version_number for f in shown.files] == [3]
    assert shown.note is not None and "version 3 has them and yours" in shown.note
    assert f"{editor_copy} now holds version 3" in shown.note
    _no_identity(merged.content, file.owner)
    # Both copies and the file end correct: each change is in version 3, and
    # the editor's copy holds it.
    newest = _content(db_session, file.file_id, 3)
    assert b"alpha by the owner" in newest and b"gamma by the editor" in newest
    assert editor.vm.files[editor_copy] == newest
    checkout = editor.checkout(editor_copy)
    assert checkout is not None and not checkout.is_pending
    assert checkout.base_version == 3

    with get_session_with_current_tenant() as session:
        first = get_file_change(session, file_id=file.file_id, version=2)
        second = get_file_change(session, file_id=file.file_id, version=3)
    assert first is not None and second is not None
    assert (first.status, first.base_version, first.merged_over_version) == (
        LibraryChangeStatus.SAVED,
        1,
        None,
    )
    assert (second.status, second.base_version, second.merged_over_version) == (
        LibraryChangeStatus.MERGED,
        1,
        2,
    )
    assert (first.chat_session_id, second.chat_session_id) == (
        owner.chat_id,
        editor.chat_id,
    )
    # One index request for each saved version, from the submit only.
    assert indexed.by_submit == [file.file_id, file.file_id]
    assert indexed.by_tools == []

    # The editor goes on in its updated copy: the next replace saves. The
    # checkout is the base when the call names its version.
    editor.edit(editor_copy, b"beta", b"beta by the editor")
    again = _published(
        editor.run(
            LibraryReplaceLibraryFileArguments,
            {
                "library_file_id": str(file.file_id),
                "file": editor_copy,
                "expected_current_version": 3,
            },
        )
    )
    assert ([f.version_number for f in again.files], again.note) == ([4], None)
    assert b"alpha by the owner" in _content(db_session, file.file_id, 4)


def test_a_conflict_gives_the_copy_the_rebased_text_and_a_resolution_saves(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    editor = _editor(db_session, file)
    path = owner.copy(file.file_id)
    editor.copy(file.file_id)
    owner.edit(path, b"beta", b"beta by the owner")
    editor.edit(path, b"beta", b"beta by the editor")
    editor.edit(path, b"# Plan", b"# Plan of the editor")
    owner.replace(file.file_id, path)

    message = editor.replace_error(file.file_id, path)
    assert message.startswith("Nothing changed: 1 of your changes conflict")
    assert f"{path} now holds version 2" in message
    assert "beta by the editor" in message
    _no_identity(message, file.owner)
    # The copy: the newest text at the conflict, and the change that did
    # not conflict. The confirm moved the base.
    assert editor.vm.files[path] == (
        b"# Plan of the editor\n\nalpha\n\nbeta by the owner\n\ngamma\n"
    )
    checkout = editor.checkout(path)
    assert checkout is not None and not checkout.is_pending
    assert checkout.base_version == 2
    assert _versions(db_session, file.file_id) == [1, 2]

    editor.edit(path, b"beta by the owner", b"beta by the owner and the editor")
    resolved = _published(editor.replace(file.file_id, path))
    assert ([f.version_number for f in resolved.files], resolved.note) == ([3], None)
    assert _content(db_session, file.file_id, 3) == editor.vm.files[path]


def test_a_failed_write_back_refuses_the_next_replace_until_a_new_copy(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    editor = _editor(db_session, file)
    path = owner.copy(file.file_id)
    editor.copy(file.file_id)
    owner.edit(path, b"alpha", b"alpha by the owner")
    owner.replace(file.file_id, path)
    editor.edit(path, b"gamma", b"gamma by the editor")

    editor.vm.fail_write_back = True
    merged = _published(editor.replace(file.file_id, path))
    assert [f.version_number for f in merged.files] == [3]
    assert merged.note is not None
    assert f"{path} could not be updated: copy the file again" in merged.note
    editor.vm.fail_write_back = False
    checkout = editor.checkout(path)
    assert checkout is not None and checkout.is_pending

    # The copy lacks the owner's change: a replace of it is refused.
    editor.edit(path, b"beta", b"beta by the editor")
    assert editor.replace_error(file.file_id, path) == (
        library_coedit.COPY_AGAIN.format(path=path)
    )
    assert _versions(db_session, file.file_id) == [1, 2, 3]

    # A new copy ends the pending state.
    editor.copy(file.file_id)
    editor.edit(path, b"beta", b"beta by the editor")
    saved = _published(editor.replace(file.file_id, path))
    assert [f.version_number for f in saved.files] == [4]
    newest = _content(db_session, file.file_id, 4)
    for line in (b"alpha by the owner", b"gamma by the editor", b"beta by the editor"):
        assert line in newest


def test_a_copy_between_the_read_of_the_generation_and_the_submit_is_refused(
    db_session: Session, file: CoeditFile
) -> None:
    editor = _editor(db_session, file)
    path = editor.copy(file.file_id)
    editor.edit(path, b"alpha", b"alpha by the editor")
    save_version(file, _V1 + b"\ndelta\n")
    # A second subagent of the chat copies the file again, after the replace
    # read the generation of the checkout and before it read the copy.

    def copy_again() -> None:
        editor.copy(file.file_id)

    editor.vm.before_read = copy_again

    assert editor.replace_error(file.file_id, path) == (
        library_coedit.COPY_AGAIN.format(path=path)
    )
    assert _versions(db_session, file.file_id) == [1, 2]
    checkout = editor.checkout(path)
    assert checkout is not None and checkout.base_version == 2


def test_a_failed_copy_leaves_no_base(db_session: Session, file: CoeditFile) -> None:
    editor = _editor(db_session, file)
    editor.vm.fail_copies = True
    message = editor.error(
        LibraryPrepareMaterializeArguments,
        {
            "items": [{"library_file_id": str(file.file_id)}],
            "destination": {"directory": _DIR, "conflict_policy": "overwrite"},
        },
    )
    assert message.startswith("No file was copied")
    # The mark of the copy stays, so a replace from the path has no base.
    checkout = editor.checkout(f"{_DIR}/{file.name}")
    assert checkout is not None and checkout.is_pending
    editor.vm.files[f"{_DIR}/{file.name}"] = _V1 + b"\nmine\n"
    assert editor.replace_error(file.file_id, f"{_DIR}/{file.name}") == (
        library_coedit.COPY_AGAIN.format(path=f"{_DIR}/{file.name}")
    )
    assert _versions(db_session, file.file_id) == [1]


def test_a_file_in_place_is_written_again_and_recorded(
    db_session: Session, file: CoeditFile
) -> None:
    editor = _editor(db_session, file)
    # The default place: the chat file name of the version, which a file of
    # the same size in place would make a cached copy with co-editing off.
    first = MaterializedItems.model_validate_json(
        editor.run(
            LibraryPrepareMaterializeArguments,
            {"items": [{"library_file_id": str(file.file_id)}]},
        ).content
    ).items[0]
    assert first.path is not None
    edited = _V1.replace(b"alpha", b"alpah")
    editor.vm.files[first.path] = edited
    before = editor.checkout(first.path)
    second = MaterializedItems.model_validate_json(
        editor.run(
            LibraryPrepareMaterializeArguments,
            {"items": [{"library_file_id": str(file.file_id)}]},
        ).content
    ).items[0]
    assert (second.path, second.status) == (first.path, "written")
    assert editor.vm.files[first.path] == _V1
    after = editor.checkout(first.path)
    assert before is not None and after is not None
    assert after.generation != before.generation


def test_a_replace_with_no_copy_and_no_version_is_refused(
    db_session: Session, file: CoeditFile
) -> None:
    editor = _editor(db_session, file)
    editor.vm.files["mine.md"] = b"# Mine\n"
    assert editor.replace_error(file.file_id, "mine.md") == (
        library_coedit.COPY_FIRST.format(path="mine.md")
    )
    # A version that the call names is the base of a file with no copy.
    named = editor.run(
        LibraryReplaceLibraryFileArguments,
        {
            "library_file_id": str(file.file_id),
            "file": "mine.md",
            "expected_current_version": 1,
        },
    )
    assert [f.version_number for f in _published(named).files] == [2]
    assert _versions(db_session, file.file_id) == [1, 2]


def test_a_restore_of_a_file_of_another_owner_saves_through_the_submit(
    db_session: Session,
    file: CoeditFile,
    indexed: _Indexed,
) -> None:
    editor = _editor(db_session, file)
    save_version(file, _V1 + b"\ndelta\n")
    restore = {
        "operation": "restore_version",
        "library_file_id": str(file.file_id),
        "version_number": 1,
    }
    stale = {**restore, "expected_current_version": 1}
    assert editor.error(ManageLibraryArguments, {"operations": [stale]}).endswith(
        "conflict 2"
    )
    [result] = ManageResults.model_validate_json(
        editor.run(ManageLibraryArguments, {"operations": [restore]}).content
    ).results
    assert (result.ok, result.version_number) == (True, 3)
    assert _content(db_session, file.file_id, 3) == _V1
    with get_session_with_current_tenant() as session:
        change = get_file_change(session, file_id=file.file_id, version=3)
    assert change is not None
    assert (change.status, change.base_version) == (LibraryChangeStatus.SAVED, 2)
    assert indexed.by_submit == [file.file_id]
    assert indexed.by_tools == []
    _no_identity(json.dumps(result.model_dump(mode="json")), file.owner)


def test_a_rename_of_a_file_of_another_owner_reports_its_success(
    db_session: Session, file: CoeditFile
) -> None:
    editor = _editor(db_session, file)
    rename = {
        "operation": "rename",
        "target": {"library_file_id": str(file.file_id)},
        "new_name": "renamed.md",
    }
    [result] = ManageResults.model_validate_json(
        editor.run(ManageLibraryArguments, {"operations": [rename]}).content
    ).results
    assert (result.ok, result.file_name, result.version_number) == (
        True,
        "renamed.md",
        1,
    )


def test_the_users_own_chat_file_also_saves_through_the_submit(
    db_session: Session, file: CoeditFile, indexed: _Indexed
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    pdf = b"%PDF-1.4 a report"
    saved = save_chat_artifact(
        pdf,
        name="report.pdf",
        mime_type="application/pdf",
        title="Report",
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactAtPath(
            chat_session_id=file.chat_id,
            path=f"{session_workspace(file.chat_id)}/out/report.pdf",
        ),
    )
    assert saved.artifact_id is not None
    path = owner.copy(saved.artifact_id)
    owner.vm.files[path] = pdf + b" with a change"
    result = owner.replace(saved.artifact_id, path)
    assert isinstance(result.details, PublishedFiles)
    [published] = result.details.files
    assert (published.version, published.path) == (
        2,
        f"{session_workspace(file.chat_id)}/out/report.pdf",
    )
    # The thumbnail is drawn after the save and linked to the version.
    assert owner.vm.renders == 1
    assert published.thumbnail_file_id is not None
    db_session.expire_all()
    version = db_session.get(ChatArtifactVersion, (saved.artifact_id, 2))
    assert version is not None
    assert version.thumbnail_file_id == published.thumbnail_file_id
    assert version.on_behalf_of_user_id == file.owner.id
    with get_session_with_current_tenant() as session:
        change = get_file_change(session, file_id=saved.artifact_id, version=2)
    assert change is not None and change.status == LibraryChangeStatus.SAVED
    assert indexed.by_submit == [saved.artifact_id]
    assert indexed.by_tools == []


def _pdf_of_owner(file: CoeditFile, path: str = "out/report.pdf") -> UUID:
    saved = save_chat_artifact(
        b"%PDF-1.4 a report",
        name=posixpath.basename(path),
        mime_type="application/pdf",
        title="Report",
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactAtPath(
            chat_session_id=file.chat_id,
            path=f"{session_workspace(file.chat_id)}/{path}",
        ),
    )
    assert saved.artifact_id is not None
    return saved.artifact_id


def _create(agent: _Agent, path: str) -> ArtifactPublished:
    return _published(agent.run(LibraryCreateLibraryFileArguments, {"file": path}))


def test_a_new_publish_puts_the_file_in_my_files(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    owner.vm.files["out/squares.py"] = b"print(1)\n"
    [created] = _create(owner, "out/squares.py").files
    folder_id, root_id = db_session.execute(
        select(ChatArtifact.folder_id, ChatArtifact.root_id).where(
            ChatArtifact.id == created.library_file_id
        )
    ).one()
    assert root_id is not None and folder_id == root_id


def test_a_publish_with_no_library_keeps_a_chat_file(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    owner.vm.files["out/squares.py"] = b"print(1)\n"
    with patch.object(app_configs, "LIBRARY_ENABLED", False):
        [created] = _create(owner, "out/squares.py").files
    assert (
        db_session.scalar(
            select(ChatArtifact.root_id).where(
                ChatArtifact.id == created.library_file_id
            )
        )
        is None
    )


def test_with_no_library_a_replace_changes_only_chat_files(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    owner.vm.files["out/saved.md"] = b"# R\n\none\n"
    [saved] = _create(owner, "out/saved.md").files
    owner.vm.files["out/saved.md"] = b"# R\n\ntwo\n"
    with patch.object(app_configs, "LIBRARY_ENABLED", False):
        refused = owner.replace_error(saved.library_file_id, "out/saved.md")
        owner.vm.files["out/chat.md"] = b"# R\n\none\n"
        [in_chat] = _create(owner, "out/chat.md").files
        owner.vm.files["out/chat.md"] = b"# R\n\ntwo\n"
        replaced = _published(owner.replace(in_chat.library_file_id, "out/chat.md"))
    assert "that you can change" in refused
    assert (
        db_session.scalar(
            select(func.max(ChatArtifactVersion.version)).where(
                ChatArtifactVersion.artifact_id == saved.library_file_id
            )
        )
        == 1
    )
    assert [f.version_number for f in replaced.files] == [2]


def test_a_publish_records_its_file_as_a_copy_so_a_replace_has_a_base(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    owner.vm.files["out/r.md"] = b"# R\n\none\n"
    [created] = _create(owner, "out/r.md").files
    checkout = owner.checkout("out/r.md")
    assert checkout is not None
    assert (checkout.file_id, checkout.base_version, checkout.base_sha256) == (
        created.library_file_id,
        1,
        _sha(b"# R\n\none\n"),
    )
    owner.vm.files["out/r.md"] = b"# R\n\none\ntwo\n"
    replaced = _published(owner.replace(created.library_file_id, "out/r.md"))
    assert [f.version_number for f in replaced.files] == [2]
    assert _content(db_session, created.library_file_id, 2) == b"# R\n\none\ntwo\n"


def test_a_publish_to_a_file_that_exists_merges_the_changes_of_other_writers(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    owner.vm.files["out/r.md"] = b"# R\n\none\n\ntwo\n"
    [created] = _create(owner, "out/r.md").files
    file_id = created.library_file_id
    owner.save_to_library(file_id)
    editor = _Agent(file.owner, _chat_of(db_session, file.owner))
    path = editor.copy(file_id)
    editor.edit(path, b"two", b"two by the editor")
    editor.replace(file_id, path)

    owner.edit("out/r.md", b"one", b"one by the owner")
    again = _create(owner, "out/r.md")
    assert [(f.library_file_id, f.version_number) for f in again.files] == [
        (file_id, 3)
    ]
    assert again.note is not None and "version 3 has them and yours" in again.note
    assert _content(db_session, file_id, 3) == (
        b"# R\n\none by the owner\n\ntwo by the editor\n"
    )
    # The write-back gave the copy the merged text.
    assert owner.vm.files["out/r.md"] == _content(db_session, file_id, 3)
    with get_session_with_current_tenant() as session:
        change = get_file_change(session, file_id=file_id, version=3)
    assert change is not None and change.status == LibraryChangeStatus.MERGED


def _deck(title: str) -> bytes:
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[0])
    slide.shapes.title.text = title
    output = BytesIO()
    presentation.save(output)
    return output.getvalue()


def test_a_new_version_that_the_converter_rejects_gets_a_note(
    file: CoeditFile,
) -> None:
    """A publish to a deck that exists says when the VM could not open the
    new version, as a publish of a new deck does: the file is likely
    damaged."""
    owner = _Agent(file.owner, file.chat_id)
    owner.vm.files["out/deck.pptx"] = _deck("Q3 results")
    first = _create(owner, "out/deck.pptx")
    assert first.note is None
    owner.vm.files["out/deck.pptx"] = _deck("Q3 review")
    owner.vm.reject_renders = True
    again = _create(owner, "out/deck.pptx")
    assert [f.version_number for f in again.files] == [2]
    assert again.note is not None
    assert library_coedit.UNREADABLE_FILE_NOTE.format(name="deck.pptx") in again.note


def test_a_publish_to_a_file_with_no_copy_is_refused(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    pdf_id = _pdf_of_owner(file)
    owner.vm.files["out/report.pdf"] = b"%PDF-1.4 another report"
    assert owner.error(
        LibraryCreateLibraryFileArguments, {"file": "out/report.pdf"}
    ) == library_coedit.COPY_FIRST.format(path="out/report.pdf")
    assert _versions(db_session, pdf_id) == [1]


def test_a_publish_does_not_record_over_a_copy_made_after_its_read(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    owner.vm.files["docs/new.md"] = b"# New\n"

    def copy_over_it() -> None:
        owner.run(
            LibraryPrepareMaterializeArguments,
            {
                "items": [
                    {"library_file_id": str(file.file_id), "file_name": "new.md"}
                ],
                "destination": {"directory": _DIR, "conflict_policy": "overwrite"},
            },
        )

    owner.vm.before_read = copy_over_it
    shown = _create(owner, "docs/new.md")
    [created] = shown.files
    # The publish saved the bytes that it read, the copy's.
    assert _content(db_session, created.library_file_id, 1) == _V1
    checkout = owner.checkout("docs/new.md")
    assert checkout is not None
    assert (checkout.file_id, checkout.base_version) == (file.file_id, 1)
    assert shown.note is not None and "is not recorded as a copy" in shown.note


def test_a_named_version_older_than_the_copy_is_refused(
    db_session: Session, file: CoeditFile
) -> None:
    editor = _editor(db_session, file)
    path = editor.copy(file.file_id)
    from_memory = _V1.replace(b"alpha", b"alpha by an agent")
    save_version(file, _V1.replace(b"gamma", b"gamma by the owner"))
    editor.copy(file.file_id)
    editor.vm.files[path] = from_memory
    assert editor.error(
        LibraryReplaceLibraryFileArguments,
        {
            "library_file_id": str(file.file_id),
            "file": path,
            "expected_current_version": 1,
        },
    ) == library_coedit.OLDER_COPY.format(path=path, named=1, base=2)
    assert _versions(db_session, file.file_id) == [1, 2]


def test_a_failed_record_leaves_no_base(
    db_session: Session,
    file: CoeditFile,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    editor = _editor(db_session, file)
    save_version(file, _V1.replace(b"gamma", b"gamma by the owner"))
    path = editor.copy(file.file_id)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the database failed")

    monkeypatch.setattr(library_coedit, "record_marked_copy", fail)
    message = editor.error(
        LibraryPrepareMaterializeArguments,
        {
            "items": [{"library_file_id": str(file.file_id), "version_number": 1}],
            "destination": {"directory": _DIR, "conflict_policy": "overwrite"},
        },
    )
    assert "could not be recorded as a copy of version 1" in message
    assert editor.vm.files[path] == _V1
    # The mark of the copy stays: the checkout of version 2 is no base.
    checkout = editor.checkout(path)
    assert checkout is not None and checkout.is_pending
    assert checkout.pending_base_version == 1
    editor.edit(path, b"alpha", b"alpha by the editor")
    assert editor.replace_error(file.file_id, path) == (
        library_coedit.COPY_AGAIN.format(path=path)
    )
    assert _versions(db_session, file.file_id) == [1, 2]


def test_a_copy_that_another_copy_overlapped_records_no_base(
    db_session: Session,
    file: CoeditFile,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    editor = _editor(db_session, file)
    save_version(file, _V1.replace(b"gamma", b"gamma by the owner"))
    path = f"{_DIR}/{file.name}"
    real_record = library_coedit.record_marked_copy
    overlapped = False

    def copy_version_1_first(db_session: Session, **kwargs: object) -> object:
        # A second copy of version 1 marks, writes and records the path
        # after the copy of version 2 wrote and before it records.
        nonlocal overlapped
        if not overlapped:
            overlapped = True
            editor.run(
                LibraryPrepareMaterializeArguments,
                {
                    "items": [
                        {"library_file_id": str(file.file_id), "version_number": 1}
                    ],
                    "destination": {"directory": _DIR, "conflict_policy": "overwrite"},
                },
            )
        return real_record(db_session, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(library_coedit, "record_marked_copy", copy_version_1_first)
    message = editor.error(
        LibraryPrepareMaterializeArguments,
        {
            "items": [{"library_file_id": str(file.file_id)}],
            "destination": {"directory": _DIR, "conflict_policy": "overwrite"},
        },
    )
    assert library_coedit.COPY_OVERLAPPED.format(path=path) in message
    assert editor.vm.files[path] == _V1
    checkout = editor.checkout(path)
    assert checkout is not None and checkout.is_pending
    # A replace from the path saves nothing, so it cannot remove the
    # owner's change to version 2.
    editor.edit(path, b"alpha", b"alpha by the editor")
    assert editor.replace_error(file.file_id, path) == (
        library_coedit.COPY_AGAIN.format(path=path)
    )
    assert _versions(db_session, file.file_id) == [1, 2]


def test_a_copy_of_an_older_version_is_the_base_of_its_replace(
    db_session: Session, file: CoeditFile
) -> None:
    editor = _editor(db_session, file)
    save_version(file, _V1.replace(b"gamma", b"gamma by the owner"))
    path = editor.copy(file.file_id)
    editor.run(
        LibraryPrepareMaterializeArguments,
        {
            "items": [{"library_file_id": str(file.file_id), "version_number": 1}],
            "destination": {"directory": _DIR, "conflict_policy": "overwrite"},
        },
    )
    checkout = editor.checkout(path)
    assert checkout is not None and checkout.base_version == 1
    editor.edit(path, b"alpha", b"alpha by the editor")
    merged = _published(editor.replace(file.file_id, path))
    assert [f.version_number for f in merged.files] == [3]
    newest = _content(db_session, file.file_id, 3)
    assert b"alpha by the editor" in newest and b"gamma by the owner" in newest


def test_a_replace_from_outside_the_working_directory_says_to_copy_it_in(
    db_session: Session, file: CoeditFile
) -> None:
    editor = _editor(db_session, file)
    message = editor.replace_error(file.file_id, "/tmp/notes.md")
    assert message.startswith("Nothing changed: /tmp/notes.md is not a file in")
    assert message.endswith(
        "Copy the file into the working directory first, make your change in "
        "that copy, then replace from it."
    )


def test_a_restore_says_when_it_merged_or_saved_nothing(
    db_session: Session,
    file: CoeditFile,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    editor = _editor(db_session, file)
    save_version(file, _V1.replace(b"alpha", b"alpha 2"))

    def restore(version: int) -> ManageResult:
        [result] = ManageResults.model_validate_json(
            editor.run(
                ManageLibraryArguments,
                {
                    "operations": [
                        {
                            "operation": "restore_version",
                            "library_file_id": str(file.file_id),
                            "version_number": version,
                        }
                    ]
                },
            ).content
        ).results
        return result

    unchanged = restore(2)
    assert unchanged.version_number == 2
    assert unchanged.note == "No new version: version 2 already has this content."
    assert _versions(db_session, file.file_id) == [1, 2]

    real_submit = library_coedit.submit

    def submit_after_a_save(request: SubmitRequest) -> object:
        save_version(file, _V1.replace(b"alpha", b"alpha 2").replace(b"gamma", b"g3"))
        return real_submit(request)

    monkeypatch.setattr(library_coedit, "submit", submit_after_a_save)
    merged = restore(1)
    assert merged.version_number == 4
    assert merged.note is not None and "version 4 has them and this change" in (
        merged.note
    )
    assert _content(db_session, file.file_id, 4) == _V1.replace(b"gamma", b"g3")


def test_the_owners_restore_saves_through_the_submit_and_keeps_its_link(
    db_session: Session, file: CoeditFile, indexed: _Indexed
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    save_version(file, _V1 + b"\ndelta\n")
    [result] = ManageResults.model_validate_json(
        owner.run(
            ManageLibraryArguments,
            {
                "operations": [
                    {
                        "operation": "restore_version",
                        "library_file_id": str(file.file_id),
                        "version_number": 1,
                    }
                ]
            },
        ).content
    ).results
    assert (result.ok, result.version_number) == (True, 3)
    db_session.expire_all()
    version = db_session.get(ChatArtifactVersion, (file.file_id, 3))
    assert version is not None
    assert (version.restored_from_version, version.on_behalf_of_user_id) == (
        1,
        file.owner.id,
    )
    with get_session_with_current_tenant() as session:
        assert get_file_change(session, file_id=file.file_id, version=3) is not None
    assert indexed.by_submit == [file.file_id]
    assert indexed.by_tools == []


def test_a_restore_larger_than_a_submit_takes_is_refused(
    db_session: Session,
    file: CoeditFile,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    save_version(file, _V1 + b"\ndelta\n")
    monkeypatch.setattr(library_coedit, "MAX_CONTENT_BYTES", 8)
    reads: list[str] = []
    store = get_default_file_store()
    real_read = store.read_file

    def read_file(file_id: str, *args: object, **kwargs: object) -> object:
        reads.append(file_id)
        return real_read(file_id, *args, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(store, "read_file", read_file)
    monkeypatch.setattr(library_coedit, "get_default_file_store", lambda: store)
    message = owner.error(
        ManageLibraryArguments,
        {
            "operations": [
                {
                    "operation": "restore_version",
                    "library_file_id": str(file.file_id),
                    "version_number": 1,
                }
            ]
        },
    )
    assert message.endswith("Nothing changed: the file is larger than 0 MiB")
    # The stored size refused it before a read.
    assert reads == []
    assert _versions(db_session, file.file_id) == [1, 2]


def test_a_copy_changed_after_the_submit_is_not_written_over(
    db_session: Session,
    file: CoeditFile,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    editor = _editor(db_session, file)
    path = owner.copy(file.file_id)
    editor.copy(file.file_id)
    owner.edit(path, b"alpha", b"alpha by the owner")
    owner.replace(file.file_id, path)
    editor.edit(path, b"gamma", b"gamma by the editor")
    real_submit = library_coedit.submit

    def submit_then_edit(request: SubmitRequest) -> object:
        result = real_submit(request)
        editor.vm.files[path] += b"\nlate edit\n"
        return result

    monkeypatch.setattr(library_coedit, "submit", submit_then_edit)
    merged = _published(editor.replace(file.file_id, path))
    assert [f.version_number for f in merged.files] == [3]
    assert editor.vm.files[path].endswith(b"\nlate edit\n")
    assert merged.note is not None
    assert f"{path} could not be updated: copy the file again" in merged.note
    checkout = editor.checkout(path)
    assert checkout is not None and checkout.is_pending


def test_a_copy_during_a_write_back_does_not_record_over_its_bytes(
    db_session: Session, file: CoeditFile
) -> None:
    """A second actor of the chat copies version 1 to the path after the
    write-back checked the copy and before it wrote. The copy waits for the
    write-back, so the checkout names the bytes that the path holds."""
    owner = _Agent(file.owner, file.chat_id)
    editor = _editor(db_session, file)
    path = owner.copy(file.file_id)
    editor.copy(file.file_id)
    owner.edit(path, b"alpha", b"alpha by the owner")
    owner.replace(file.file_id, path)
    editor.edit(path, b"gamma", b"gamma by the editor")
    # The second actor works in the same chat and sandbox as the editor.
    second = _Agent(file.owner, editor.chat_id)
    second.vm = editor.vm
    second.turn.sandbox = editor.vm
    copy_errors: list[BaseException] = []
    copiers: list[threading.Thread] = []

    def copy_version_1() -> None:
        try:
            second.run(
                LibraryPrepareMaterializeArguments,
                {
                    "items": [
                        {"library_file_id": str(file.file_id), "version_number": 1}
                    ],
                    "destination": {"directory": _DIR, "conflict_policy": "overwrite"},
                },
            )
        except BaseException as e:
            copy_errors.append(e)

    real_write = editor.vm.write_file

    def copy_then_write(*args: object, **kwargs: object) -> None:
        if not copiers:
            context = contextvars.copy_context()
            copier = threading.Thread(target=lambda: context.run(copy_version_1))
            copier.start()
            copiers.append(copier)
            # With no lock, the copy ends here; with the lock, it waits.
            copier.join(timeout=1)
        real_write(*args, **kwargs)  # ty: ignore[invalid-argument-type]

    editor.vm.write_file = copy_then_write  # ty: ignore[invalid-assignment]
    editor.replace(file.file_id, path)
    copiers[0].join(timeout=10)
    assert not copiers[0].is_alive()
    assert copy_errors == []

    checkout = editor.checkout(path)
    assert checkout is not None and not checkout.is_pending
    assert checkout.base_sha256 == _sha(editor.vm.files[path])
    assert editor.vm.files[path] == _V1


def test_a_write_back_that_reads_back_other_bytes_is_not_confirmed(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    editor = _editor(db_session, file)
    path = owner.copy(file.file_id)
    editor.copy(file.file_id)
    owner.edit(path, b"alpha", b"alpha by the owner")
    owner.replace(file.file_id, path)
    editor.edit(path, b"gamma", b"gamma by the editor")
    editor.vm.garble_write_back = True
    merged = _published(editor.replace(file.file_id, path))
    assert merged.note is not None
    assert f"{path} could not be updated: copy the file again" in merged.note
    checkout = editor.checkout(path)
    assert checkout is not None and checkout.is_pending


def test_renders_link_only_to_the_version_that_holds_their_file(
    db_session: Session, file: CoeditFile
) -> None:
    stale_version = save_version(file, _V1 + b"\ndelta\n")
    with get_session_with_current_tenant() as session:
        row = session.get(ChatArtifactVersion, (file.file_id, stale_version))
        assert row is not None
        stored_file_id = row.file_id
    newest = save_version(file, _V1 + b"\nepsilon\n")
    # The version number of a newer save with the file of the older one.
    linked = attach_chat_artifact_renders(
        artifact_id=file.file_id,
        version=newest,
        stored_file_id=stored_file_id,
        name=file.name,
        thumbnail=b"jpeg",
        preview_pdf=None,
    )
    assert linked is None
    db_session.expire_all()
    version = db_session.get(ChatArtifactVersion, (file.file_id, newest))
    assert version is not None and version.thumbnail_file_id is None


def test_a_stop_after_the_submit_still_writes_back_and_confirms(
    db_session: Session,
    file: CoeditFile,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    editor = _editor(db_session, file)
    path = owner.copy(file.file_id)
    editor.copy(file.file_id)
    owner.edit(path, b"alpha", b"alpha by the owner")
    owner.replace(file.file_id, path)
    editor.edit(path, b"gamma", b"gamma by the editor")
    cancellation = CancellationSignal()
    real_submit = library_coedit.submit

    def submit_then_stop(request: SubmitRequest) -> object:
        result = real_submit(request)
        cancellation.cancel()
        return result

    monkeypatch.setattr(library_coedit, "submit", submit_then_stop)
    try:
        editor.run(
            LibraryReplaceLibraryFileArguments,
            {"library_file_id": str(file.file_id), "file": path},
            cancellation=cancellation,
        )
    except BaseException as stopped:
        if not cancellation.cancelled:
            raise
        del stopped
    assert editor.vm.files[path] == _content(db_session, file.file_id, 3)
    checkout = editor.checkout(path)
    assert checkout is not None and not checkout.is_pending
    assert checkout.base_version == 3


def test_a_publish_does_not_record_over_a_copy_in_flight(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _Agent(file.owner, file.chat_id)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the database failed")

    # A copy whose record fails (as after a Stop between its write and its
    # record) leaves its write in place and its path marked.
    real_record = library_coedit.record_marked_copy
    monkeypatch.setattr(library_coedit, "record_marked_copy", fail)
    owner.error(
        LibraryPrepareMaterializeArguments,
        {
            "items": [{"library_file_id": str(file.file_id), "file_name": "new.md"}],
            "destination": {"directory": _DIR, "conflict_policy": "overwrite"},
        },
    )
    monkeypatch.setattr(library_coedit, "record_marked_copy", real_record)
    assert owner.vm.files["docs/new.md"] == _V1
    # A publish of the path then makes a new file of the copy's bytes, and
    # records nothing over the mark.
    shown = _create(owner, "docs/new.md")
    [created] = shown.files
    assert shown.note is not None and "is not recorded as a copy" in shown.note
    checkout = owner.checkout("docs/new.md")
    assert checkout is not None and checkout.is_pending
    assert checkout.file_id == file.file_id
    # No replace from the path saves: neither as the copied file nor as the
    # new one.
    owner.edit("docs/new.md", b"alpha", b"alpha by the owner")
    assert owner.replace_error(file.file_id, "docs/new.md") == (
        library_coedit.COPY_AGAIN.format(path="docs/new.md")
    )
    assert owner.replace_error(created.library_file_id, "docs/new.md") == (
        library_coedit.COPY_FIRST.format(path="docs/new.md")
    )
    assert _versions(db_session, file.file_id) == [1]
    assert _versions(db_session, created.library_file_id) == [1]


def test_a_record_after_a_publish_keeps_a_row_inserted_during_it(
    file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    from onyx.db import library_checkouts

    real_upsert = library_checkouts._upsert_checkout

    def copy_lands_first(db_session: Session, **kwargs: object) -> object:
        # A row of a copy is there after the generation read of the record
        # and before its upsert. A second session would wait for the file
        # lock of the record, so the row goes in through its session.
        real_upsert(
            db_session,
            chat_session_id=file.chat_id,
            file_id=file.file_id,
            stored_path="docs/raced.md",
            base_version=1,
            base_sha256=_sha(_V1),
            replace=True,
        )
        return real_upsert(db_session, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(library_checkouts, "_upsert_checkout", copy_lands_first)
    with get_session_with_current_tenant() as db_session:
        recorded = record_checkout_if_unchanged(
            db_session,
            chat_session_id=file.chat_id,
            file_id=file.file_id,
            vm_path="docs/raced.md",
            base_version=1,
            base_sha256=_sha(b"the bytes of the publish"),
            read_generation=None,
        )
    assert recorded is None
    owner = _Agent(file.owner, file.chat_id)
    checkout = owner.checkout("docs/raced.md")
    assert checkout is not None and checkout.base_sha256 == _sha(_V1)


def test_two_publishes_of_one_new_path_save_one_file(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    owner.vm.files["out/n.md"] = b"# N\n\nfirst\n"
    created: list[ArtifactPublished] = []

    def other_call() -> None:
        created.append(_create(owner, "out/n.md"))

    owner.vm.before_read = other_call
    message = owner.error(LibraryCreateLibraryFileArguments, {"file": "out/n.md"})
    assert message == (
        "Nothing changed: another call published n.md at the same time. Make "
        "the same call again."
    )
    [first] = created[0].files
    assert _versions(db_session, first.library_file_id) == [1]


def test_a_partial_publish_lists_the_saved_versions_and_their_notes(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    owner.vm.files["out/a.md"] = b"# A\n\none\n\ntwo\n"
    [created] = _create(owner, "out/a.md").files
    file_id = created.library_file_id
    owner.save_to_library(file_id)
    editor = _Agent(file.owner, _chat_of(db_session, file.owner))
    path = editor.copy(file_id)
    editor.edit(path, b"two", b"two by the editor")
    editor.replace(file_id, path)
    owner.edit("out/a.md", b"one", b"one by the owner")
    message = owner.error(
        LibraryCreateLibraryFileArguments, {"files": ["out/a.md", "out/missing.md"]}
    )
    assert "These new versions were saved before the error, and they stay: " in message
    assert "a.md version 3" in message
    assert "a.md: Other changes were saved after your copy" in message
    assert "out/a.md now holds version 3" in message
    assert _versions(db_session, file_id) == [1, 2, 3]


def test_a_restore_copies_the_stored_renders(
    db_session: Session, file: CoeditFile
) -> None:
    rendered = save_chat_artifact(
        _V1 + b"\nwith a thumbnail\n",
        name=file.name,
        mime_type="text/markdown",
        title=None,
        thumbnail=b"jpeg",
        preview_pdf=None,
        target=ArtifactById(artifact_id=file.file_id),
        actor_user_id=file.owner.id,
    )
    assert (rendered.version, rendered.thumbnail_file_id is not None) == (2, True)

    def restore(agent: _Agent) -> int:
        [result] = ManageResults.model_validate_json(
            agent.run(
                ManageLibraryArguments,
                {
                    "operations": [
                        {
                            "operation": "restore_version",
                            "library_file_id": str(file.file_id),
                            "version_number": 2,
                        }
                    ]
                },
            ).content
        ).results
        assert result.version_number is not None
        return result.version_number

    def thumbnail_of(version: int) -> str | None:
        db_session.expire_all()
        row = db_session.get(ChatArtifactVersion, (file.file_id, version))
        assert row is not None
        return row.thumbnail_file_id

    save_version(file, _V1)
    owned = restore(_Agent(file.owner, file.chat_id))
    assert thumbnail_of(owned) is not None
    save_version(file, _V1)
    from_another_chat = restore(_editor(db_session, file))
    assert from_another_chat == owned + 2
    assert thumbnail_of(from_another_chat) is not None


def _placement(db_session: Session, chat_id: UUID, path: str) -> UUID | None | bool:
    """The root of the chat's file at `path`; False when no file is there."""
    row = db_session.execute(
        select(ChatArtifact.root_id).where(
            ChatArtifact.chat_session_id == chat_id,
            ChatArtifact.path == f"{session_workspace(chat_id)}/{path}",
        )
    ).one_or_none()
    return False if row is None else row.root_id


def _restore(agent: _Agent, file: CoeditFile, version: int, **fields: object) -> str:
    return agent.run(
        ManageLibraryArguments,
        {
            "operations": [
                {
                    "operation": "restore_version",
                    "library_file_id": str(file.file_id),
                    "version_number": version,
                    **fields,
                }
            ]
        },
    ).content


def test_a_restore_over_a_named_version_does_not_merge_a_later_save(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor = _editor(db_session, file)
    save_version(file, _V1.replace(b"alpha", b"alpha 2"))
    real_submit = library_coedit.submit

    def submit_after_a_save(request: SubmitRequest) -> object:
        save_version(file, _V1.replace(b"gamma", b"g3"))
        return real_submit(request)

    monkeypatch.setattr(library_coedit, "submit", submit_after_a_save)
    with pytest.raises(ToolCallException) as raised:
        _restore(editor, file, 1, expected_current_version=2)
    assert "conflict 3" in raised.value.llm_facing_message
    assert _versions(db_session, file.file_id) == [1, 2, 3]


def test_a_restore_takes_the_title_of_its_version(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    path = owner.copy(file.file_id)
    owner.edit(path, b"alpha", b"alpha 2")
    owner.run(
        LibraryReplaceLibraryFileArguments,
        {"library_file_id": str(file.file_id), "file": path, "title": "Draft"},
    )

    def title(version: int) -> str | None:
        db_session.expire_all()
        row = db_session.get(ChatArtifactVersion, (file.file_id, version))
        assert row is not None
        return row.title

    assert (title(1), title(2)) == (None, "Draft")
    _restore(owner, file, 1)
    assert title(3) is None
    _restore(owner, file, 2)
    assert title(4) == "Draft"


def test_a_file_under_the_onyx_directory_publishes_and_replaces_again(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    monkeypatch.setattr(owner.vm, "_path", lambda path: path)
    path = f"{ONYX_VM_FILES_ROOT}/out/report.md"
    owner.vm.files[path] = b"# A\n\none\n"
    [first] = _create(owner, path).files
    owner.vm.files[path] = b"# A\n\ntwo\n"
    [second] = _create(owner, path).files
    assert (second.library_file_id, second.version_number) == (
        first.library_file_id,
        2,
    )
    owner.vm.files[path] = b"# A\n\nthree\n"
    owner.replace(first.library_file_id, path)
    assert _versions(db_session, first.library_file_id) == [1, 2, 3]


def test_a_merged_replace_counts_the_lines_that_were_saved(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)
    path = owner.copy(file.file_id)
    save_version(file, b"# Top\n\nintro\n\n" + _V1)
    owner.edit(path, b"gamma", b"gamma 2")
    [saved] = _published(owner.replace(file.file_id, path)).files
    merged = _content(db_session, file.file_id, 3)
    assert saved.line_count == len(merged.splitlines())


def test_a_publish_reports_the_name_that_the_library_gave(
    db_session: Session, file: CoeditFile
) -> None:
    other = _editor(db_session, file)
    other.vm.files[f"out/{file.name}"] = b"another file"
    [made] = _create(other, f"out/{file.name}").files
    stem, suffix = posixpath.splitext(file.name)
    assert made.file_name == f"{stem} (2){suffix}"


def test_a_read_past_the_end_does_not_count_as_a_read_of_the_version(
    db_session: Session, file: CoeditFile
) -> None:
    owner = _Agent(file.owner, file.chat_id)

    def read(start_line: int) -> None:
        owner.run(
            LibraryReadArguments,
            {
                "read": [
                    {"library_file_id": str(file.file_id), "start_line": start_line}
                ]
            },
        )

    def seen() -> int | None:
        db_session.expire_all()
        [row] = list_chat_files(db_session, file.chat_id)
        return row.seen_version

    read(1)
    save_version(file, _V1 + b"\ndelta\n")
    read(500)
    assert seen() == 1
    read(1)
    assert seen() == 2


def test_a_copy_to_a_new_name_does_not_take_a_later_copys_bytes_as_its_own(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy of version 2 makes the file, and a copy of version 1 writes
    over it before the record: with the base 2, a replace from the path would
    undo version 2."""
    editor = _editor(db_session, file)
    save_version(file, _V1.replace(b"gamma", b"gamma by the owner"))
    path = f"{_DIR}/{file.name}"
    real_record = library_coedit.record_copy
    overlapped = False

    def copy_version_1_first(*args: object, **kwargs: object) -> None:
        nonlocal overlapped
        if not overlapped:
            overlapped = True
            editor.run(
                LibraryPrepareMaterializeArguments,
                {
                    "items": [
                        {"library_file_id": str(file.file_id), "version_number": 1}
                    ],
                    "destination": {"directory": _DIR, "conflict_policy": "overwrite"},
                },
            )
        real_record(*args, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(library_coedit, "record_copy", copy_version_1_first)
    message = editor.error(
        LibraryPrepareMaterializeArguments,
        {
            "items": [{"library_file_id": str(file.file_id)}],
            "destination": {"directory": _DIR, "conflict_policy": "error"},
        },
    )
    assert library_coedit.COPY_OVERLAPPED.format(path=path) in message
    checkout = editor.checkout(path)
    assert checkout is not None and checkout.base_version == 1
    editor.edit(path, b"alpha", b"alpha by the editor")
    editor.replace(file.file_id, path)
    newest = _content(db_session, file.file_id, 3)
    assert b"alpha by the editor" in newest and b"gamma by the owner" in newest


def _copy_with_no_replace(editor: _Agent, file: CoeditFile) -> str:
    return editor.error(
        LibraryPrepareMaterializeArguments,
        {
            "items": [{"library_file_id": str(file.file_id), "version_number": 1}],
            "destination": {"directory": _DIR, "conflict_policy": "error"},
        },
    )


def test_a_copy_to_a_removed_path_that_is_not_recorded_leaves_no_base(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The path still has the checkout of version 2, whose file is gone. With
    that base, a save of the new bytes of version 1 would undo version 2."""
    editor = _editor(db_session, file)
    save_version(file, _V1.replace(b"gamma", b"gamma by the owner"))
    path = editor.copy(file.file_id)
    del editor.vm.files[path]

    def stop(*_args: object, **_kwargs: object) -> None:
        raise tool_error("the turn stopped")

    monkeypatch.setattr(library_coedit, "record_copy", stop)
    assert "the turn stopped" in _copy_with_no_replace(editor, file)
    assert editor.vm.files[path] == _V1
    checkout = editor.checkout(path)
    assert checkout is not None and checkout.is_pending
    assert editor.replace_error(file.file_id, path) == (
        library_coedit.COPY_AGAIN.format(path=path)
    )


def test_a_copy_that_finds_a_file_in_place_keeps_its_base(
    db_session: Session, file: CoeditFile
) -> None:
    editor = _editor(db_session, file)
    save_version(file, _V1.replace(b"gamma", b"gamma by the owner"))
    path = editor.copy(file.file_id)
    content = editor.vm.files.pop(path)

    def put_back() -> None:
        editor.vm.files[path] = content

    editor.vm.before_write = put_back
    assert "already exists" in _copy_with_no_replace(editor, file)
    checkout = editor.checkout(path)
    assert checkout is not None and not checkout.is_pending
    assert checkout.base_version == 2


def test_a_failed_copy_does_not_restore_a_checkout_from_before_another_copy(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another copy records version 2 just before this copy marks the path."""
    editor = _editor(db_session, file)
    path = editor.copy(file.file_id)
    save_version(file, _V1.replace(b"gamma", b"gamma by the owner"))
    content = editor.vm.files.pop(path)
    real_mark = library_coedit.mark_copy_in_flight
    overlapped = False

    def copy_version_2_first(db_session: Session, **kwargs: object) -> object:
        nonlocal overlapped
        if not overlapped:
            overlapped = True
            editor.copy(file.file_id)
            # The listing of the first copy has no file here.
        return real_mark(db_session, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(library_coedit, "mark_copy_in_flight", copy_version_2_first)
    assert "already exists" in _copy_with_no_replace(editor, file)
    assert editor.vm.files[path] != content
    checkout = editor.checkout(path)
    assert checkout is not None and not checkout.is_pending
    assert checkout.base_version == 2


def test_a_stopped_copy_that_lands_late_leaves_no_base(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor = _editor(db_session, file)
    cancellation = CancellationSignal()
    release, marked = threading.Event(), threading.Event()
    real_mark = library_coedit.mark_late_write

    def mark_late_write(*args: Any) -> None:
        real_mark(*args)
        marked.set()

    def stop_the_turn() -> None:
        cancellation.cancel()
        assert release.wait(30)

    monkeypatch.setattr(library_coedit, "mark_late_write", mark_late_write)
    editor.vm.before_write = stop_the_turn
    with pytest.raises(AgentCancelled):
        editor.run(
            LibraryPrepareMaterializeArguments,
            {
                "items": [{"library_file_id": str(file.file_id)}],
                "destination": {"directory": _DIR, "conflict_policy": "overwrite"},
            },
            cancellation=cancellation,
        )
    save_version(file, _V1.replace(b"gamma", b"gamma by the owner"))
    path = editor.copy(file.file_id)
    release.set()
    assert marked.wait(30)
    # The bytes of version 1 landed over the copy of version 2.
    assert editor.vm.files[path] == _V1
    assert editor.replace_error(file.file_id, path) == (
        library_coedit.COPY_AGAIN.format(path=path)
    )


def test_a_save_that_the_newest_version_already_holds_names_the_other_changes(
    db_session: Session, file: CoeditFile
) -> None:
    editor = _editor(db_session, file)
    path = editor.copy(file.file_id)
    save_version(
        file,
        _V1.replace(b"alpha", b"alpha 2").replace(b"gamma", b"gamma by the owner"),
    )
    editor.edit(path, b"alpha", b"alpha 2")
    note = ArtifactPublished.model_validate_json(
        editor.replace(file.file_id, path).content
    ).note
    assert note is not None
    assert "version 2 already has your changes, and also other changes" in note
    assert _versions(db_session, file.file_id) == [1, 2]


def test_a_publish_that_names_a_file_twice_changes_nothing(file: CoeditFile) -> None:
    owner = _Agent(file.owner, file.chat_id)
    owner.vm.files |= {"out/a.md": b"a", "out/b.md": b"b"}
    message = owner.error(
        LibraryCreateLibraryFileArguments,
        {"files": ["out/b.md", "out/a.md", "./out/a.md"]},
    )
    assert message.startswith("Nothing changed: the call names a.md more than once")
    assert _create(owner, "out/b.md").files[0].version_number == 1


def test_a_publish_of_a_chat_file_puts_it_in_my_files(
    db_session: Session, file: CoeditFile
) -> None:
    """A file that a publish with no Library made stays a chat file; a later
    publish of its path keeps it, also when the bytes are the same."""
    owner = _Agent(file.owner, file.chat_id)
    owner.vm.files["out/chart.csv"] = b"a,b\n1,2\n"
    with patch.object(app_configs, "LIBRARY_ENABLED", False):
        _create(owner, "out/chart.csv")
    assert _placement(db_session, file.chat_id, "out/chart.csv") is None
    _create(owner, "out/chart.csv")
    db_session.expire_all()
    assert _placement(db_session, file.chat_id, "out/chart.csv") not in (None, False)
