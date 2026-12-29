"""The submit function of co-editing, through the real save and file store."""

import contextvars
import hashlib
import random
import re
import threading
from collections import Counter
from collections.abc import Callable, Generator
from typing import Any, ClassVar, override
from uuid import UUID, uuid4

import psycopg2
import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy import text as sql_text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.db import chat as chat_module
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import LibraryChangeStatus
from onyx.db.library_checkouts import (
    Checkout,
    get_checkout,
    mark_copy_in_flight,
    record_checkout,
)
from onyx.db.library_on_behalf import TITLE_MAX_CHARS
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatMessage,
    ChatSession,
    FileRecord,
    User,
)
from onyx.file_store.file_store import get_default_file_store
from onyx.library.collab import submit as submit_module
from onyx.library.collab.formats import registry as registry_module
from onyx.library.collab.formats.base import (
    CONFLICT_TEXT_MAX_CHARS,
    MAX_UNIT_CONFLICTS,
    WHOLE_FILE_KEY,
    CappedChanges,
    ChangeKind,
    FileFormat,
    UnitChange,
    cap_changes,
)
from onyx.library.collab.formats.text_encoding import MAX_TEXT_BYTES
from onyx.library.collab.submit import MAX_SAVE_ATTEMPTS, confirm_write_back, submit
from onyx.library.collab.submit_models import (
    Busy,
    Conflict,
    CopyUpdate,
    Merged,
    Saved,
    Stale,
    SubmitRefusal,
    SubmitRefused,
    SubmitRequest,
    SubmitResult,
    Unchanged,
)
from onyx.server.features.sandbox.harness_base import SandboxPathError
from onyx.tools.tool_implementations.sandbox.models import ArtifactVersionConflict
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.library_coedit_helpers import (
    CoeditFile,
    coedit_file,
    get_file_change,
    save_version,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

_V1 = b"# Plan\n\nalpha\n\nbeta\n\ngamma\n"
_COPY = "docs/notes.md"


@pytest.fixture(autouse=True)
def index_requests(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    """The index requests are recorded, not sent."""
    requested: list[UUID] = []
    monkeypatch.setattr(
        submit_module, "send_chat_artifact_index_tasks", requested.extend
    )
    return requested


@pytest.fixture
def file(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[CoeditFile, None, None]:
    owner = make_test_user("library_submit")
    # A name of its own, so a test counts the file records of this file only.
    name = f"notes-{uuid4().hex[:12]}.md"
    with coedit_file(db_session, owner, name=name, content=_V1) as created:
        yield created


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _chat_of(db_session: Session, user: User) -> UUID:
    chat = ChatSession(id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.commit()
    return chat.id


def _second_writer(db_session: Session, file: CoeditFile) -> CoeditFile:
    """The owner in a second chat."""
    return file.model_copy(update={"chat_id": _chat_of(db_session, file.owner)})


def _generation_at(file: CoeditFile, path: str) -> int | None:
    with get_session_with_current_tenant() as db_session:
        try:
            found = get_checkout(db_session, chat_session_id=file.chat_id, vm_path=path)
        except SandboxPathError:
            # The submit refuses the path.
            return None
    return None if found is None else found.generation


def _request(file: CoeditFile, content: bytes, **fields: object) -> SubmitRequest:
    """A request. With a `vm_path` and no `checkout_generation`, the request
    names the generation of the checkout now, as a caller reads it just before
    it reads its copy. The tests of the generation name it."""
    if "vm_path" in fields and "checkout_generation" not in fields:
        path = fields["vm_path"]
        assert isinstance(path, str)
        fields["checkout_generation"] = _generation_at(file, path)
    return SubmitRequest.model_validate(
        {
            "file_id": file.file_id,
            "user_id": file.owner.id,
            "chat_session_id": file.chat_id,
            "content": content,
            **fields,
        }
    )


def _check_out(
    db_session: Session,
    file: CoeditFile,
    version: int = 1,
    content: bytes = _V1,
    path: str = _COPY,
) -> None:
    """Record that the chat copied `content`, the version `version`, to `path`."""
    record_checkout(
        db_session,
        chat_session_id=file.chat_id,
        file_id=file.file_id,
        vm_path=path,
        base_version=version,
        base_sha256=_sha(content),
    )
    db_session.commit()


def _checkout(db_session: Session, file: CoeditFile, path: str = _COPY) -> Checkout:
    db_session.expire_all()
    found = get_checkout(db_session, chat_session_id=file.chat_id, vm_path=path)
    db_session.commit()
    assert found is not None
    return found


def _confirm(file: CoeditFile, disk: bytes, path: str = _COPY) -> int | None:
    return confirm_write_back(
        chat_session_id=file.chat_id,
        user_id=file.owner.id,
        vm_path=path,
        written_sha256=_sha(disk),
    )


def _follow(file: CoeditFile, result: SubmitResult, disk: bytes) -> bytes:
    """The caller's steps after a result: with a copy update, compare, write,
    read back and confirm. Gives the bytes of the copy."""
    assert not isinstance(result, (Stale, Busy))
    update = result.copy_update
    if update is None:
        return disk
    assert _sha(disk) == update.submitted_sha256
    assert _sha(update.content) == update.expected_sha256
    assert _confirm(file, update.content, update.vm_path) is not None
    return update.content


def _row(
    db_session: Session, file: CoeditFile, path: str = _COPY
) -> tuple[int, str, int | None, str | None]:
    checkout = _checkout(db_session, file, path)
    return (
        checkout.base_version,
        checkout.base_sha256,
        checkout.pending_base_version,
        checkout.pending_sha256,
    )


def _version_row(
    db_session: Session, file: CoeditFile, version: int
) -> ChatArtifactVersion:
    db_session.expire_all()
    row = db_session.get(ChatArtifactVersion, (file.file_id, version))
    assert row is not None
    return row


def _content(db_session: Session, file: CoeditFile, version: int) -> bytes:
    stored_file_id = _version_row(db_session, file, version).file_id
    return get_default_file_store().read_file(stored_file_id).read()


def _newest(db_session: Session, file: CoeditFile) -> tuple[int, bytes]:
    version = _written(db_session, file)[0][-1]
    return version, _content(db_session, file, version)


def _written(db_session: Session, file: CoeditFile) -> tuple[list[int], int, int]:
    """What the saves wrote for this file: its versions, and the counts of its
    changes and of the file records with its name."""
    db_session.expire_all()
    versions = db_session.scalars(
        select(ChatArtifactVersion.version)
        .where(ChatArtifactVersion.artifact_id == file.file_id)
        .order_by(ChatArtifactVersion.version)
    ).all()
    changes = db_session.scalar(
        select(func.count())
        .select_from(ChatArtifactVersion)
        .where(
            ChatArtifactVersion.artifact_id == file.file_id,
            ChatArtifactVersion.change_status.is_not(None),
        )
    )
    records = db_session.scalar(
        select(func.count())
        .select_from(FileRecord)
        .where(FileRecord.display_name == file.name)
    )
    db_session.commit()
    return list(versions), changes or 0, records or 0


def test_a_submit_from_the_newest_version_is_saved_with_the_chat_tag(
    db_session: Session, file: CoeditFile, index_requests: list[UUID]
) -> None:
    _check_out(db_session, file)
    content = _V1.replace(b"beta", b"BETA")

    result = submit(_request(file, content, vm_path=_COPY, purpose="Shout beta"))

    assert isinstance(result, Saved)
    assert (result.version, result.newest_version) == (2, 2)
    assert (result.base_source, result.base_version) == ("checkout", 1)
    assert _content(db_session, file, 2) == content
    row = _version_row(db_session, file, 2)
    assert row.file_id == result.stored_file_id
    assert row.chat_session_id == file.chat_id
    assert (row.created_by_user_id, row.on_behalf_of_user_id) == (None, file.owner.id)
    assert row.version_reason == "Shout beta"
    change = get_file_change(db_session, file_id=file.file_id, version=2)
    assert change is not None
    assert (change.status, change.base_version) == (LibraryChangeStatus.SAVED, 1)
    assert change.merged_over_version is None
    assert (change.format_name, change.purpose) == ("markdown", "Shout beta")
    assert change.chat_session_id == file.chat_id
    assert [(unit.before, unit.after) for unit in change.changes] == [
        ("beta\n\n", "BETA\n\n")
    ]
    assert result.changes.changes == change.changes
    assert index_requests == [file.file_id]

    # The copy holds the content: the save moved the checkout, with no confirm.
    assert (result.copy_update, result.content, result.next_base_version) == (
        None,
        None,
        2,
    )
    assert _row(db_session, file) == (2, _sha(content), None, None)
    # Nothing is pending, so a confirm changes nothing.
    assert _confirm(file, content) is None
    assert _row(db_session, file) == (2, _sha(content), None, None)


def test_a_merged_version_has_no_chat_tag_and_lists_its_change_over_the_newest(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    theirs = _V1.replace(b"alpha", b"ALPHA")
    assert save_version(file, theirs) == 2

    mine = _V1.replace(b"gamma", b"GAMMA")
    result = submit(_request(file, mine, vm_path=_COPY))

    both = b"# Plan\n\nALPHA\n\nbeta\n\nGAMMA\n"
    assert isinstance(result, Merged)
    assert (result.version, result.newest_version) == (3, 3)
    assert (result.base_version, result.merged_over_version) == (1, 2)
    assert _content(db_session, file, 3) == both
    row = _version_row(db_session, file, 3)
    # The readers of the chat must not get the text of the other writer.
    assert row.chat_session_id is None
    assert row.on_behalf_of_user_id == file.owner.id
    change = get_file_change(db_session, file_id=file.file_id, version=3)
    assert change is not None
    assert change.status == LibraryChangeStatus.MERGED
    assert (change.base_version, change.merged_over_version) == (1, 2)
    assert change.chat_session_id == file.chat_id
    # Relative to version 2: the change of the other writer is not listed.
    assert [(unit.before, unit.after) for unit in change.changes] == [
        ("gamma\n", "GAMMA\n")
    ]
    assert result.changes.changes == change.changes
    # The caller writes the merge to the copy. Until its confirm, the
    # checkout keeps its base and is pending.
    assert result.copy_update == CopyUpdate(
        vm_path=_COPY,
        submitted_sha256=_sha(mine),
        content=both,
        expected_sha256=_sha(both),
    )
    assert (result.content, result.next_base_version) == (both, 3)
    assert _row(db_session, file) == (1, _sha(_V1), 3, _sha(both))
    # A confirm with a different hash changes nothing.
    assert _confirm(file, mine) is None
    assert _row(db_session, file) == (1, _sha(_V1), 3, _sha(both))
    assert _follow(file, result, mine) == both
    assert _row(db_session, file) == (3, _sha(both), None, None)
    # One confirm only.
    assert _confirm(file, both) is None


def test_a_save_over_a_newer_version_is_merged_also_when_its_bytes_are_the_content(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    assert save_version(file, _V1.replace(b"alpha", b"ALPHA")) == 2
    # The copy has the change of version 2 already, and one more.
    content = b"# Plan\n\nALPHA\n\nbeta\n\nGAMMA\n"

    result = submit(_request(file, content, vm_path=_COPY))

    assert isinstance(result, Merged)
    assert (result.version, result.merged_over_version) == (3, 2)
    assert _content(db_session, file, 3) == content
    assert _version_row(db_session, file, 3).chat_session_id is None
    # The copy holds the merge already.
    assert (result.copy_update, result.content) == (None, None)
    assert _row(db_session, file) == (3, _sha(content), None, None)


def test_a_file_with_no_extension_keeps_its_type_and_merges_again(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    owner = make_test_user("library_submit_readme")
    name = f"README-{uuid4().hex[:12]}"
    with coedit_file(
        db_session, owner, name=name, content=_V1, mime_type="text/plain"
    ) as file:
        first = submit(_request(file, _V1.replace(b"alpha", b"ALPHA"), base_version=1))
        assert isinstance(first, Saved)
        stored = db_session.get_one(FileRecord, first.stored_file_id)
        assert stored.file_type == "text/plain"

        # A writer from version 1 merges over version 2.
        second = submit(_request(file, _V1.replace(b"gamma", b"GAMMA"), base_version=1))

        assert isinstance(second, Merged)
        assert second.format_name == "text"
        assert _content(db_session, file, 3) == b"# Plan\n\nALPHA\n\nbeta\n\nGAMMA\n"


@pytest.mark.parametrize("content", [_V1, _V1.replace(b"\n", b"\r\n")])
def test_a_copy_with_no_change_writes_nothing(
    db_session: Session, file: CoeditFile, index_requests: list[UUID], content: bytes
) -> None:
    _check_out(db_session, file)
    newest = _V1.replace(b"alpha", b"ALPHA")
    assert save_version(file, newest) == 2
    before = _written(db_session, file)

    result = submit(_request(file, content, vm_path=_COPY))

    assert isinstance(result, Unchanged)
    assert result.newest_version == 2
    # The copy gets the newest version, and then that is its base.
    assert result.copy_update is not None
    assert result.copy_update.content == result.content == newest
    assert _written(db_session, file) == before
    assert _follow(file, result, content) == newest
    assert _row(db_session, file) == (2, _sha(newest), None, None)
    # The copy is the newest version now: no write, and no pending state.
    again = submit(_request(file, newest, vm_path=_COPY))
    assert isinstance(again, Unchanged)
    assert (again.copy_update, again.content) == (None, None)
    assert _row(db_session, file) == (2, _sha(newest), None, None)
    assert index_requests == []


def test_a_conflict_gives_a_copy_with_the_text_of_the_newest_version(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    theirs = _V1.replace(b"alpha", b"ALPHA")
    assert save_version(file, theirs) == 2
    before = _written(db_session, file)
    # `beta` is between the two changes of the writer, one time in each file.
    mine = _V1.replace(b"alpha", b"mine").replace(b"gamma", b"GAMMA")

    conflict = submit(_request(file, mine, vm_path=_COPY))

    assert isinstance(conflict, Conflict)
    assert conflict.newest_version == 2
    [unit] = conflict.conflicts
    assert (unit.base, unit.newest, unit.yours) == ("alpha\n", "ALPHA\n", "mine\n")
    # The key addresses the line in the new copy, which holds the text of
    # the newest version there.
    assert unit.key == "lines:3+1"
    # The newest version, with the change of the writer that does not conflict.
    rebased = b"# Plan\n\nALPHA\n\nbeta\n\nGAMMA\n"
    assert conflict.copy_update is not None
    assert conflict.copy_update.content == conflict.content == rebased
    assert conflict.next_base_version == 2
    assert _written(db_session, file) == before
    assert _row(db_session, file) == (1, _sha(_V1), 2, _sha(rebased))
    assert _follow(file, conflict, mine) == rebased
    assert _row(db_session, file) == (2, _sha(rebased), None, None)

    # The writer submits the copy as it is: no text of the other writer goes.
    blind = submit(_request(file, rebased, vm_path=_COPY))
    assert isinstance(blind, Saved)
    assert (blind.version, blind.base_version) == (3, 2)
    assert _content(db_session, file, 3) == rebased
    assert _row(db_session, file) == (3, _sha(rebased), None, None)

    # The writer makes its change again at the conflict.
    resolved = rebased.replace(b"ALPHA", b"ALPHA and mine")
    again = submit(_request(file, resolved, vm_path=_COPY))
    assert isinstance(again, Saved)
    assert _content(db_session, file, 4) == resolved


def test_conflicts_that_a_result_cannot_give_in_full_are_stale(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    owner = make_test_user("library_submit_many")
    lines = [b"line %d" % number for number in range(4 * (MAX_UNIT_CONFLICTS + 5))]

    def text(mark: bytes) -> bytes:
        return b"\n\n".join(
            line + mark if number % 4 == 0 else line
            for number, line in enumerate(lines)
        )

    with coedit_file(db_session, owner, content=text(b"")) as many:
        _check_out(db_session, many, content=text(b""))
        assert save_version(many, text(b" theirs")) == 2
        before = _written(db_session, many)

        result = submit(_request(many, text(b" mine"), vm_path=_COPY))

        # A conflict result would list 50 of the 55 conflicts. A writer that
        # resolved those would remove the text of the other writer in the rest.
        assert isinstance(result, Stale)
        assert result.reason is not None and "55 conflicts" in result.reason
        assert result.changes_since_base is not None
        assert result.changes_since_base.total == MAX_UNIT_CONFLICTS + 5
        assert _written(db_session, many) == before
        assert _checkout(db_session, many).base_version == 1

    long_line = b"x" * (CONFLICT_TEXT_MAX_CHARS + 1)
    with coedit_file(db_session, owner, content=long_line + b" base\n") as long:
        _check_out(db_session, long, content=long_line + b" base\n")
        assert save_version(long, long_line + b" theirs\n") == 2
        clipped = submit(_request(long, long_line + b" mine\n", vm_path=_COPY))
        assert isinstance(clipped, Stale)
        assert clipped.reason is not None and "too long" in clipped.reason
        assert _written(db_session, long)[0] == [1, 2]

    # Each conflict is short enough, and together they are over a tool result.
    def three(mark: bytes) -> bytes:
        return b"\n\nkept\n\n".join(
            b"%d " % number + b"x" * 15_000 + mark for number in range(3)
        )

    with coedit_file(db_session, owner, content=three(b" base")) as large:
        _check_out(db_session, large, content=three(b" base"))
        assert save_version(large, three(b" theirs")) == 2
        over = submit(_request(large, three(b" mine"), vm_path=_COPY))
        assert isinstance(over, Stale)
        # The copy keeps the changes: nothing asks the caller to write over it.
        assert _checkout(db_session, large).base_version == 1
        assert not _checkout(db_session, large).is_pending


def test_a_submit_after_a_merge_that_was_not_confirmed_is_refused(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    assert save_version(file, b"# Plan\n\nnew\n\nalpha\n\nbeta\n\ngamma\n") == 2
    mine = _V1 + b"\nmine\n"
    merged = submit(_request(file, mine, vm_path=_COPY))
    assert isinstance(merged, Merged) and merged.copy_update is not None
    # The caller wrote the merge to the copy and stopped before the confirm.
    disk = merged.copy_update.content
    # A different writer removes `new`, and this writer goes on in its copy.
    assert save_version(file, _V1 + b"\nmine\n") == 4
    before = _written(db_session, file)

    # With the base 1, this save would bring `new` back.
    for content in (b"more\n\n" + disk, mine):
        with pytest.raises(SubmitRefused) as refused:
            submit(_request(file, content, vm_path=_COPY))
        assert refused.value.code == SubmitRefusal.COPY_NOT_CONFIRMED
        assert "Copy the file again" in refused.value.message
    assert _written(db_session, file) == before
    assert b"new" not in _newest(db_session, file)[1]

    # A late confirm with the right hash ends the pending state.
    assert _confirm(file, disk) is not None
    assert _row(db_session, file) == (3, _sha(disk), None, None)
    after = submit(_request(file, b"more\n\n" + disk, vm_path=_COPY))
    assert isinstance(after, Merged)
    assert b"new" not in _content(db_session, file, 5)


def test_a_forced_save_ends_the_pending_state_of_its_copy(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    assert save_version(file, _V1 + b"\nsecond\n") == 2
    merged = submit(_request(file, _V1.replace(b"alpha", b"mine"), vm_path=_COPY))
    assert isinstance(merged, Merged) and merged.copy_update is not None
    assert _checkout(db_session, file).is_pending
    mine = b"# Plan\n\nall of it is mine\n"

    forced = submit(_request(file, mine, vm_path=_COPY, force=True))

    # The copy holds the bytes of the new version, whatever it held before.
    assert isinstance(forced, Saved)
    assert _row(db_session, file) == (4, _sha(mine), None, None)
    after = submit(_request(file, mine + b"\nmore\n", vm_path=_COPY))
    assert isinstance(after, Saved)


def test_the_same_submit_again_after_a_save_that_the_caller_did_not_read(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    mine = _V1 + b"\nmine\n"
    # The caller stops before it reads this result.
    assert isinstance(submit(_request(file, mine, vm_path=_COPY)), Saved)
    # A different writer removes the line.
    assert save_version(file, _V1) == 3
    before = _written(db_session, file)

    again = submit(_request(file, mine, vm_path=_COPY))

    # The save moved the checkout, so the copy has no change over its base:
    # the line does not come back.
    assert isinstance(again, Unchanged)
    assert (again.base_source, again.base_version) == ("checkout", 2)
    assert again.content == _V1
    assert _written(db_session, file) == before


def test_a_new_copy_between_the_write_and_the_confirm_ends_the_pending_state(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    second = _V1 + b"\nsecond\n"
    assert save_version(file, second) == 2
    merged = submit(_request(file, _V1.replace(b"alpha", b"mine"), vm_path=_COPY))
    assert isinstance(merged, Merged) and merged.copy_update is not None
    # The caller wrote the merge and read it back. Then a second actor of the
    # chat wrote its copy of version 2 to the path and recorded it.
    _check_out(db_session, file, version=2, content=second)

    assert _confirm(file, merged.copy_update.content) is None

    # The checkout is right for the bytes that the copy holds.
    assert _row(db_session, file) == (2, _sha(second), None, None)
    after = submit(_request(file, second + b"\nmore\n", vm_path=_COPY))
    assert isinstance(after, Merged)
    assert b"mine" in _content(db_session, file, 4)


@pytest.mark.parametrize(
    "content",
    [_V1.replace(b"alpha", b"mine"), _V1],
    ids=["a save", "a result that saves nothing"],
)
def test_a_copy_that_was_replaced_during_the_submit_is_refused(
    db_session: Session,
    file: CoeditFile,
    content: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _check_out(db_session, file)
    second = _V1 + b"\nsecond\n"
    assert save_version(file, second) == 2
    before = _written(db_session, file)
    uploads: list[bytes] = []
    real_save = submit_module.save_chat_artifact

    def counted_save(content: bytes, *args: Any, **kwargs: Any) -> Any:
        uploads.append(content)
        return real_save(content, *args, **kwargs)

    monkeypatch.setattr(submit_module, "save_chat_artifact", counted_save)

    def replace_the_copy() -> None:
        _check_out(db_session, file, version=2, content=second)

    with pytest.raises(SubmitRefused) as refused:
        submit(
            _request(file, content, vm_path=_COPY),
            _test_hook_before_decision=replace_the_copy,
        )

    # The bytes came from the copy that is gone. The check before the
    # upload sees it, so nothing is uploaded.
    assert refused.value.code == SubmitRefusal.COPY_CHANGED
    assert uploads == []
    assert refused.value.message == "The copy changed. Copy the file again."
    assert _written(db_session, file) == before
    assert _row(db_session, file) == (2, _sha(second), None, None)


def test_a_new_copy_of_the_same_version_during_a_save_is_refused(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    before = _written(db_session, file)

    def copy_again() -> None:
        # The same version and the same bytes as the checkout that the submit read.
        _check_out(db_session, file)

    with pytest.raises(SubmitRefused) as refused:
        submit(
            _request(file, _V1 + b"\nmine\n", vm_path=_COPY),
            _test_hook_before_decision=copy_again,
        )

    # The new copy holds version 1, not the bytes of the submit.
    assert refused.value.code == SubmitRefusal.COPY_CHANGED
    assert _written(db_session, file) == before
    assert _row(db_session, file) == (1, _sha(_V1), None, None)


def test_a_confirm_needs_a_live_chat_of_the_user_and_a_pending_checkout(
    db_session: Session, make_test_user: MakeTestUser, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    assert save_version(file, _V1 + b"\nsecond\n") == 2
    merged = submit(_request(file, _V1.replace(b"alpha", b"mine"), vm_path=_COPY))
    assert isinstance(merged, Merged) and merged.copy_update is not None
    disk = merged.copy_update.content
    pending = _row(db_session, file)
    other = make_test_user("library_submit_confirm")

    def confirm(**fields: object) -> int | None:
        return confirm_write_back(
            **{
                "chat_session_id": file.chat_id,
                "user_id": file.owner.id,
                "vm_path": _COPY,
                "written_sha256": _sha(disk),
                **fields,
            }  # ty: ignore[invalid-argument-type]
        )

    assert confirm(user_id=other.id) is None
    assert confirm(chat_session_id=uuid4()) is None
    assert confirm(chat_session_id=_chat_of(db_session, file.owner)) is None
    for bad_path in ("../x", "/etc/passwd", "a\x00b", "x" * 2000, "", "other.md"):
        assert confirm(vm_path=bad_path) is None
    db_session.execute(
        update(ChatSession).where(ChatSession.id == file.chat_id).values(deleted=True)
    )
    db_session.commit()
    assert confirm() is None
    db_session.execute(
        update(ChatSession).where(ChatSession.id == file.chat_id).values(deleted=False)
    )
    db_session.commit()
    assert _row(db_session, file) == pending

    assert confirm(vm_path="./" + _COPY) is not None
    assert _row(db_session, file) == (3, _sha(disk), None, None)


def test_a_named_base_must_be_the_base_of_the_checkout_at_the_path(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    assert save_version(file, _V1.replace(b"alpha", b"ALPHA")) == 2
    before = _written(db_session, file)
    mine = _V1.replace(b"gamma", b"GAMMA")

    # With the base 2, the save would remove the change of version 2.
    with pytest.raises(SubmitRefused) as refused:
        submit(_request(file, mine, vm_path=_COPY, base_version=2))
    assert refused.value.code == SubmitRefusal.COPY_CHANGED
    assert _written(db_session, file) == before

    result = submit(_request(file, mine, vm_path=_COPY, base_version=1))
    assert isinstance(result, Merged)
    assert (result.base_source, result.base_version) == ("checkout", 1)
    assert _content(db_session, file, 3) == b"# Plan\n\nALPHA\n\nbeta\n\nGAMMA\n"


def test_the_named_version_is_the_base_when_the_path_has_no_checkout_of_the_file(
    db_session: Session, make_test_user: MakeTestUser, file: CoeditFile
) -> None:
    assert save_version(file, _V1.replace(b"alpha", b"ALPHA")) == 2
    mine = _V1.replace(b"gamma", b"GAMMA")
    with coedit_file(db_session, make_test_user("library_submit_other")) as other:
        # The path holds a checkout of a different file, with a base that is
        # not a version of this file.
        record_checkout(
            db_session,
            chat_session_id=file.chat_id,
            file_id=other.file_id,
            vm_path="other.md",
            base_version=7,
            base_sha256=_sha(b"version 1"),
        )
        db_session.commit()
        before = _written(db_session, file)
        with pytest.raises(SubmitRefused) as refused:
            submit(_request(file, mine, vm_path="other.md"))
        assert refused.value.code == SubmitRefusal.NO_BASE
        assert _written(db_session, file) == before

        result = submit(_request(file, mine, vm_path="./other.md", base_version=1))

        assert isinstance(result, Merged)
        assert (result.base_source, result.base_version) == ("explicit", 1)
        both = b"# Plan\n\nALPHA\n\nbeta\n\nGAMMA\n"
        assert _content(db_session, file, 3) == both
        # The submit records the copy at the path, so the next one has a base.
        assert result.copy_update is not None
        assert result.copy_update.vm_path == "other.md"
        recorded = _checkout(db_session, file, "other.md")
        assert recorded.file_id == file.file_id
        assert _row(db_session, file, "other.md") == (1, _sha(mine), 3, _sha(both))
        assert _follow(file, result, mine) == both
        assert _row(db_session, file, "other.md") == (3, _sha(both), None, None)
        after = submit(_request(file, both + b"\nomega\n", vm_path="other.md"))
        assert isinstance(after, Saved)
        assert (after.base_source, after.base_version) == ("checkout", 3)


@pytest.mark.parametrize("content", [_V1, _V1 + b"more\n"], ids=["same", "changed"])
@pytest.mark.parametrize("force", [False, True])
def test_a_submit_is_refused_while_a_copy_of_a_different_file_is_in_flight(
    db_session: Session,
    make_test_user: MakeTestUser,
    file: CoeditFile,
    content: bytes,
    force: bool,
) -> None:
    with coedit_file(db_session, make_test_user("library_submit_other")) as other:
        mark_copy_in_flight(
            db_session,
            chat_session_id=file.chat_id,
            file_id=other.file_id,
            vm_path=_COPY,
            version=1,
            sha256=_sha(b"version 1"),
        )
        before = _written(db_session, file)
        marked = _checkout(db_session, file)

        with pytest.raises(SubmitRefused) as refused:
            submit(
                _request(
                    file,
                    content,
                    vm_path=_COPY,
                    base_version=None if force else 1,
                    force=force,
                )
            )

        assert refused.value.code == SubmitRefusal.COPY_NOT_CONFIRMED
        assert _written(db_session, file) == before
        assert _checkout(db_session, file) == marked


def test_a_stored_version_that_is_not_valid_is_never_given_to_go_on_from(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    assert save_version(file, b"\xff\xfe") == 2
    before = _row(db_session, file)

    result = submit(_request(file, _V1, vm_path=_COPY))

    assert isinstance(result, Stale)
    assert result.reason == "The content is not UTF-8 text."
    assert _row(db_session, file) == before


def test_a_chat_that_is_deleted_during_the_save_is_refused(
    db_session: Session, file: CoeditFile
) -> None:
    before = _written(db_session, file)

    def delete_chat() -> None:
        db_session.execute(
            update(ChatSession)
            .where(ChatSession.id == file.chat_id)
            .values(deleted=True)
        )
        db_session.commit()

    with pytest.raises(SubmitRefused) as refused:
        submit(
            _request(file, _V1 + b"more\n", base_version=1),
            _test_hook_before_decision=delete_chat,
        )
    assert refused.value.code == SubmitRefusal.NO_CHAT
    assert _written(db_session, file) == before


def test_a_new_title_with_the_same_bytes_is_saved_one_time(
    db_session: Session, file: CoeditFile
) -> None:
    renamed = submit(_request(file, _V1, base_version=1, title="New title"))
    assert isinstance(renamed, Saved)
    assert _version_row(db_session, file, 2).title == "New title"
    assert _content(db_session, file, 2) == _V1

    again = submit(_request(file, _V1, base_version=2, title="New title"))
    assert isinstance(again, Unchanged)
    assert _written(db_session, file)[0] == [1, 2]


def test_with_no_path_only_the_named_version_is_the_base(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    row = _checkout(db_session, file)
    assert save_version(file, _V1.replace(b"alpha", b"ALPHA")) == 2
    before = _written(db_session, file)

    # A checkout of the file does not give the base of a submit with no path.
    with pytest.raises(SubmitRefused) as refused:
        submit(_request(file, _V1.replace(b"gamma", b"GAMMA")))
    assert refused.value.code == SubmitRefusal.NO_BASE
    assert _written(db_session, file) == before

    named = submit(_request(file, _V1.replace(b"gamma", b"GAMMA"), base_version=1))
    assert isinstance(named, Merged)
    assert (named.base_source, named.base_version) == ("explicit", 1)
    # The submit names no copy: no update of one, and no change of a checkout.
    assert (named.copy_update, named.checkout_generation) == (None, None)
    assert _checkout(db_session, file) == row

    # An edit of the newest version, as `library_edit` makes it.
    newest = _content(db_session, file, 3)
    again = submit(_request(file, newest + b"\nomega\n", base_version=3))
    assert isinstance(again, Saved)
    assert (again.base_source, again.version) == ("explicit", 4)
    assert (again.copy_update, again.content, again.next_base_version) == (
        None,
        None,
        4,
    )
    assert _checkout(db_session, file) == row


def test_a_writer_with_no_path_does_not_revert_a_change_of_a_different_writer(
    db_session: Session, file: CoeditFile
) -> None:
    # Review case T1: the only checkout of the chat was the base of each
    # submit with no path, and it never moved.
    _check_out(db_session, file)
    mine = _V1.replace(b"# Plan\n", b"# Plan\n\nMINE-1\n")
    first = submit(_request(file, mine, base_version=1))
    assert isinstance(first, Saved)
    # A different writer removes MINE-1 and adds a line.
    assert save_version(file, _V1 + b"\nTHEIRS\n") == 3
    mine = mine.replace(b"beta\n", b"beta\n\nMINE-2\n")

    with pytest.raises(SubmitRefused):
        submit(_request(file, mine))
    # The next base rule: the writer goes on from version 2.
    second = submit(_request(file, mine, base_version=first.next_base_version))

    assert isinstance(second, Merged)
    assert b"MINE-1" not in _content(db_session, file, second.version)


def test_a_writer_with_no_copy_goes_on_from_the_content_of_the_result(
    db_session: Session, file: CoeditFile
) -> None:
    theirs = b"# Plan\n\nother\n\nalpha\n\nbeta\n\ngamma\n"
    assert save_version(file, theirs) == 2
    mine = _V1 + b"\nmine 1\n"

    merged = submit(_request(file, mine, base_version=1))

    # The result has the merged bytes: the next base is right for them, and
    # not for the bytes that the writer sent.
    assert isinstance(merged, Merged)
    assert merged.content == theirs + b"\nmine 1\n"
    assert merged.next_base_version == 3
    next_one = submit(_request(file, merged.content + b"\nmine 2\n", base_version=3))
    assert isinstance(next_one, Saved)
    assert b"other" in _content(db_session, file, 4)

    # A conflict with no copy gives the copy to go on from.
    assert (
        save_version(file, _content(db_session, file, 4).replace(b"alpha", b"A")) == 5
    )
    conflict = submit(
        _request(
            file,
            _content(db_session, file, 4).replace(b"alpha", b"mine") + b"\nmine 3\n",
            base_version=4,
        )
    )
    assert isinstance(conflict, Conflict)
    assert conflict.copy_update is None
    assert conflict.next_base_version == 5
    assert conflict.content == _content(db_session, file, 5) + b"\nmine 3\n"
    resolved = submit(
        _request(
            file, conflict.content.replace(b"\nA\n", b"\nA mine\n"), base_version=5
        )
    )
    assert isinstance(resolved, Saved)
    assert _content(db_session, file, 6).count(b"mine 3") == 1


def test_a_line_that_the_writer_moved_is_once_in_the_merge(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    owner = make_test_user("library_submit_move")
    lines = [b"line %d" % number for number in range(1, 9)]
    base = b"\n".join(lines) + b"\n"
    with coedit_file(db_session, owner, name="move.txt", content=base) as move:
        _check_out(db_session, move, content=base)
        # A different writer adds a line far from the move.
        assert save_version(move, b"first\n" + base) == 2
        moved = b"\n".join([*lines[:5], *lines[6:], lines[5]]) + b"\n"

        result = submit(_request(move, moved, vm_path=_COPY))

        assert isinstance(result, Merged)
        assert _content(db_session, move, 3) == b"first\n" + moved


def test_no_base_is_refused_and_never_a_guess_from_the_versions(
    db_session: Session, file: CoeditFile
) -> None:
    other = _second_writer(db_session, file)
    # This chat saved version 2 from a file that it wrote: no checkout.
    report = _V1 + b"first\n"
    first = submit(_request(file, report, base_version=1))
    assert isinstance(first, Saved)
    # A different writer adds a line, and this chat edits the newest version.
    _check_out(db_session, other, version=2, content=report)
    theirs = submit(
        _request(other, report.replace(b"beta", b"beta\n\ntheirs"), vm_path=_COPY)
    )
    assert isinstance(theirs, Saved)
    version, newest = _newest(db_session, file)
    edit = submit(
        _request(file, newest.replace(b"gamma", b"gamma!"), base_version=version)
    )
    assert isinstance(edit, Saved)
    before = _written(db_session, file)

    # This chat wrote the newest version, but its old file does not come
    # from it: with the newest version as the base, the save removes `theirs`.
    with pytest.raises(SubmitRefused) as refused:
        submit(_request(file, report + b"second\n", vm_path="report.md"))

    assert refused.value.code == SubmitRefusal.NO_BASE
    assert "Copy the file" in refused.value.message
    assert _written(db_session, file) == before
    assert b"theirs" in _newest(db_session, file)[1]


def test_no_path_and_no_base_is_refused_but_not_for_a_forced_save(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    _check_out(db_session, file, path="second.md")
    before = _written(db_session, file)

    with pytest.raises(SubmitRefused) as refused:
        submit(_request(file, _V1 + b"more\n"))

    assert refused.value.code == SubmitRefusal.NO_BASE
    assert _written(db_session, file) == before
    # A forced save has the newest version as its base: it needs no copy.
    forced = submit(_request(file, _V1 + b"more\n", force=True))
    assert isinstance(forced, Saved)
    assert (forced.base_source, forced.copy_update) == ("forced", None)


def test_a_base_that_is_not_available_is_stale(
    db_session: Session, file: CoeditFile
) -> None:
    before = _written(db_session, file)

    result = submit(_request(file, _V1 + b"more\n", vm_path=_COPY, base_version=7))

    assert isinstance(result, Stale)
    assert (result.newest_version, result.changes_since_base) == (1, None)
    assert result.reason is not None and "7" in result.reason
    assert _written(db_session, file) == before


class _ListOnlyFormat(FileFormat):
    """Cannot merge, but lists one change."""

    name: ClassVar[str] = "list_only"
    mergeable: ClassVar[bool] = False

    @override
    def changes(self, old: bytes, new: bytes) -> CappedChanges:
        return cap_changes(
            [
                UnitChange(
                    kind=ChangeKind.CHANGED,
                    key="file",
                    before=old.decode(),
                    after=new.decode(),
                )
            ]
        )


def test_a_file_that_cannot_merge_is_stale_with_the_changes_since_the_base(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    owner = make_test_user("library_submit_binary")
    with coedit_file(db_session, owner, name="data.bin", content=b"one") as binary:
        _check_out(db_session, binary, content=b"one")
        assert save_version(binary, b"two") == 2
        before = _written(db_session, binary)

        # The built-in table gives the opaque format: no change list.
        opaque = submit(_request(binary, b"mine", vm_path=_COPY))
        assert isinstance(opaque, Stale)
        assert opaque.format_name == "opaque"
        assert opaque.changes_since_base is not None
        assert opaque.changes_since_base.total == 0
        with pytest.MonkeyPatch.context() as patched:
            patched.setitem(
                registry_module._FORMATS_BY_EXTENSION, ".bin", _ListOnlyFormat()
            )
            listed = submit(_request(binary, b"mine", vm_path=_COPY))
        assert isinstance(listed, Stale)
        assert listed.newest_version == 2
        assert listed.changes_since_base is not None
        assert [
            (unit.before, unit.after) for unit in listed.changes_since_base.changes
        ] == [("one", "two")]
        assert _written(db_session, binary) == before
        assert _checkout(db_session, binary).base_version == 1

        # From the newest version, a file that cannot merge saves.
        _check_out(db_session, binary, version=2, content=b"two")
        saved = submit(_request(binary, b"\x00\xff mine", vm_path=_COPY))
        assert isinstance(saved, Saved)
        assert _content(db_session, binary, 3) == b"\x00\xff mine"


def test_a_text_file_that_the_format_refuses_to_merge_is_stale_with_the_reason(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    # A CR with no LF after it: the text format does not merge such a file.
    assert save_version(file, _V1 + b"old\rstyle\n") == 2
    before = _written(db_session, file)

    result = submit(_request(file, _V1.replace(b"beta", b"BETA"), vm_path=_COPY))

    assert isinstance(result, Stale)
    assert result.reason is not None and "line endings" in result.reason
    assert result.changes_since_base is not None
    assert result.changes_since_base.total == 1
    assert _written(db_session, file) == before


def test_text_over_the_limits_of_the_format_saves_with_one_whole_file_change(
    db_session: Session, file: CoeditFile
) -> None:
    large = b"0123456789abcdef\n" * (MAX_TEXT_BYTES // 17 + 1)
    assert len(large) > MAX_TEXT_BYTES

    saved = submit(_request(file, large, base_version=1))

    # The save does not compare the lines of a file of this size.
    assert isinstance(saved, Saved)
    assert saved.changes.total == 1
    [change] = saved.changes.changes
    assert (change.kind, change.key) == (ChangeKind.CHANGED, WHOLE_FILE_KEY)
    assert (change.before, change.after) == (None, None)
    stored = get_file_change(db_session, file_id=file.file_id, version=2)
    assert stored is not None and stored.changes_total == 1

    # Over a newer version, the format does not merge it.
    assert save_version(file, large + b"theirs\n") == 3
    stale = submit(_request(file, large + b"mine\n", base_version=2))
    assert isinstance(stale, Stale)
    assert stale.changes_since_base is not None
    assert stale.changes_since_base.total == 1


def test_a_save_that_loses_the_version_check_merges_again(
    db_session: Session, file: CoeditFile
) -> None:
    other = _second_writer(db_session, file)
    calls: list[int] = []

    def lose_the_first_race() -> None:
        calls.append(len(calls))
        if len(calls) == 1:
            # The other writer saves after this writer read version 1.
            theirs = _request(other, _V1.replace(b"alpha", b"ALPHA"), base_version=1)
            assert isinstance(submit(theirs), Saved)

    result = submit(
        _request(file, _V1.replace(b"gamma", b"GAMMA"), base_version=1),
        _test_hook_before_decision=lose_the_first_race,
    )

    assert isinstance(result, Merged)
    assert (result.version, result.base_version) == (3, 1)
    assert result.merged_over_version == 2
    assert calls == [0, 1]
    assert _content(db_session, file, 3) == b"# Plan\n\nALPHA\n\nbeta\n\nGAMMA\n"
    assert _written(db_session, file)[0] == [1, 2, 3]


def test_a_forced_save_that_loses_the_version_check_overwrites_the_new_newest(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    mine = _V1.replace(b"alpha", b"mine")
    calls: list[int] = []

    def lose_the_first_race() -> None:
        calls.append(len(calls))
        if len(calls) == 1:
            assert save_version(file, _V1.replace(b"alpha", b"ALPHA")) == 2

    result = submit(
        _request(file, mine, vm_path=_COPY, force=True),
        _test_hook_before_decision=lose_the_first_race,
    )

    # Not a merge over version 2 from the base 1: a save with the base 2.
    assert isinstance(result, Saved)
    assert (result.version, result.base_source, result.base_version) == (
        3,
        "forced",
        2,
    )
    assert _content(db_session, file, 3) == mine
    assert _version_row(db_session, file, 3).chat_session_id == file.chat_id
    change = get_file_change(db_session, file_id=file.file_id, version=3)
    assert change is not None
    assert (change.status, change.base_version) == (LibraryChangeStatus.SAVED, 2)
    assert [(unit.before, unit.after) for unit in change.changes] == [
        ("ALPHA\n\n", "mine\n\n")
    ]
    # The copy holds the content: the forced save moved its checkout.
    assert result.copy_update is None
    assert _row(db_session, file) == (3, _sha(mine), None, None)


def test_two_writers_on_two_connections_both_save_and_no_edit_is_lost(
    db_session: Session, file: CoeditFile
) -> None:
    other = _second_writer(db_session, file)
    barrier = threading.Barrier(2)
    results: list[SubmitResult] = []
    errors: list[BaseException] = []

    def write(writer: CoeditFile, content: bytes) -> None:
        try:
            barrier.wait(timeout=30)
            results.append(submit(_request(writer, content, base_version=1)))
        except BaseException as error:
            errors.append(error)

    edits = [
        (file, _V1.replace(b"alpha", b"ALPHA")),
        (other, _V1.replace(b"gamma", b"GAMMA")),
    ]
    threads = [
        threading.Thread(target=contextvars.copy_context().run, args=(write, *edit))
        for edit in edits
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert errors == []
    assert sorted(result.status for result in results) == ["merged", "saved"]
    assert _content(db_session, file, 3) == b"# Plan\n\nALPHA\n\nbeta\n\nGAMMA\n"
    assert _written(db_session, file)[:2] == ([1, 2, 3], 2)


def test_a_writer_that_loses_each_version_check_is_busy(
    db_session: Session, file: CoeditFile, index_requests: list[UUID]
) -> None:
    saves_of_others: list[int] = []

    def lose_each_race() -> None:
        # A different writer saves after each read of the newest version.
        _, newest = _newest(db_session, file)
        saves_of_others.append(
            save_version(file, b"note %d\n\n" % len(saves_of_others) + newest)
        )

    result = submit(
        _request(file, _V1.replace(b"gamma", b"GAMMA"), base_version=1),
        _test_hook_before_decision=lose_each_race,
    )

    assert isinstance(result, Busy)
    assert len(saves_of_others) == MAX_SAVE_ATTEMPTS
    assert result.newest_version == saves_of_others[-1] == MAX_SAVE_ATTEMPTS + 1
    versions, changes, _ = _written(db_session, file)
    assert (versions, changes) == ([1, *saves_of_others], 0)
    assert index_requests == []


def test_a_rename_between_two_attempts_changes_the_format(
    db_session: Session, file: CoeditFile
) -> None:
    calls: list[int] = []

    def rename_and_save() -> None:
        calls.append(len(calls))
        if len(calls) == 1:
            assert save_version(file, _V1.replace(b"alpha", b"ALPHA")) == 2
            db_session.execute(
                update(ChatArtifact)
                .where(ChatArtifact.id == file.file_id)
                .values(name="notes.bin")
            )
            db_session.commit()

    result = submit(
        _request(file, _V1.replace(b"gamma", b"GAMMA"), base_version=1),
        _test_hook_before_decision=rename_and_save,
    )

    # The file is not Markdown any more, so the second attempt does not merge.
    assert isinstance(result, Stale)
    assert result.format_name == "opaque"
    assert _written(db_session, file)[0] == [1, 2]


@pytest.mark.parametrize(
    ("owner_writes", "code", "message"),
    [
        (False, SubmitRefusal.NOT_FOUND, "The file does not exist."),
        (True, SubmitRefusal.NO_ACCESS, "You need access to this file."),
    ],
    ids=["another_user", "deactivated_owner"],
)
def test_a_refused_writer_gets_a_typed_refusal_and_nothing_is_written(
    db_session: Session,
    make_test_user: MakeTestUser,
    file: CoeditFile,
    owner_writes: bool,
    code: SubmitRefusal,
    message: str,
) -> None:
    writer = file.owner if owner_writes else make_test_user("library_submit_writer")
    chat_id = _chat_of(db_session, writer)
    # A conflict: with no check before the merge, the result would hold the
    # text of the other version.
    assert save_version(file, _V1.replace(b"alpha", b"ALPHA")) == 2
    if owner_writes:
        db_session.execute(
            update(User).where(User.__table__.c.id == writer.id).values(is_active=False)
        )
        db_session.commit()
    before = _written(db_session, file)

    for force in (False, True):
        with pytest.raises(SubmitRefused) as refused:
            submit(
                _request(
                    file,
                    _V1.replace(b"alpha", b"mine"),
                    user_id=writer.id,
                    chat_session_id=chat_id,
                    base_version=1,
                    force=force,
                )
            )
        assert refused.value.code == code
        assert refused.value.args == (code, refused.value.message)
        assert refused.value.message == message

    assert _written(db_session, file) == before


def test_the_owner_saves_from_a_root_chat_of_its_own_only(
    db_session: Session, make_test_user: MakeTestUser, file: CoeditFile
) -> None:
    editor = file.owner
    other_chat = _chat_of(db_session, make_test_user("library_submit_other"))
    chat_id = _chat_of(db_session, editor)
    deleted_chat = _chat_of(db_session, editor)
    subagent_chat = _chat_of(db_session, editor)
    message = ChatMessage(
        chat_session_id=chat_id,
        message="spawn",
        token_count=1,
        message_type=MessageType.USER,
    )
    db_session.add(message)
    db_session.flush()
    db_session.execute(
        update(ChatSession)
        .where(ChatSession.id == subagent_chat)
        .values(spawned_by_message_id=message.id)
    )
    db_session.execute(
        update(ChatSession).where(ChatSession.id == deleted_chat).values(deleted=True)
    )
    db_session.commit()
    before = _written(db_session, file)

    try:
        # A chat of another user, a deleted chat, and the chat of a subagent.
        for bad_chat in (other_chat, deleted_chat, subagent_chat):
            for force in (False, True):
                with pytest.raises(SubmitRefused) as refused:
                    submit(
                        _request(
                            file,
                            _V1 + b"more\n",
                            user_id=editor.id,
                            chat_session_id=bad_chat,
                            base_version=1,
                            force=force,
                        )
                    )
                assert refused.value.code == SubmitRefusal.NO_CHAT
        assert _written(db_session, file) == before

        result = submit(
            _request(
                file,
                _V1 + b"more\n",
                user_id=editor.id,
                chat_session_id=chat_id,
                base_version=1,
            )
        )
        assert isinstance(result, Saved)
        row = _version_row(db_session, file, 2)
        assert (row.on_behalf_of_user_id, row.chat_session_id) == (editor.id, chat_id)
    finally:
        db_session.rollback()
        db_session.execute(
            update(ChatSession)
            .where(ChatSession.id == subagent_chat)
            .values(spawned_by_message_id=None)
        )
        db_session.execute(delete(ChatMessage).where(ChatMessage.id == message.id))
        db_session.commit()


def test_a_title_is_stored_without_bad_characters_and_clipped(
    db_session: Session, file: CoeditFile
) -> None:
    titled = submit(_request(file, _V1 + b"one\n", base_version=1, title=" a\x00b "))
    assert isinstance(titled, Saved)
    assert _version_row(db_session, file, 2).title == "ab"

    long = submit(_request(file, _V1 + b"two\n", base_version=2, title="t" * 1_000_000))
    assert isinstance(long, Saved)
    assert _version_row(db_session, file, 3).title == "t" * TITLE_MAX_CHARS

    # No title, or one with nothing to show, keeps the title of the newest version.
    for version, title in ((4, None), (5, " \x00 ")):
        kept = submit(
            _request(
                file, _V1 + b"%d\n" % version, base_version=version - 1, title=title
            )
        )
        assert isinstance(kept, Saved)
        assert _version_row(db_session, file, version).title == "t" * TITLE_MAX_CHARS

    purpose = submit(
        _request(file, _V1 + b"six\n", base_version=5, purpose="p\x00" * 100_000)
    )
    assert isinstance(purpose, Saved)
    reason = _version_row(db_session, file, 6).version_reason
    assert reason is not None and set(reason) == {"p"}


def test_content_that_is_not_valid_or_too_large_is_refused(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _written(db_session, file)

    with pytest.raises(SubmitRefused) as invalid:
        submit(_request(file, b"\xff\xfe not UTF-8", base_version=1))
    assert invalid.value.code == SubmitRefusal.INVALID_CONTENT
    assert "UTF-8" in invalid.value.message

    with pytest.raises(SubmitRefused) as bad_path:
        submit(_request(file, _V1, vm_path="../outside.md"))
    assert bad_path.value.code == SubmitRefusal.BAD_PATH

    # Refused before the submit reads a row or a version.
    def no_read(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the submit read before it checked the size")

    monkeypatch.setattr(submit_module, "MAX_CONTENT_BYTES", len(_V1))
    monkeypatch.setattr(submit_module, "load_submit_target", no_read)
    monkeypatch.setattr(submit_module, "_read_version", no_read)
    with pytest.raises(SubmitRefused) as too_large:
        submit(_request(file, _V1 + b"more\n", base_version=1))
    assert too_large.value.code == SubmitRefusal.TOO_LARGE
    assert _written(db_session, file) == before


_MARKER = re.compile(rb"^w\d+-\d+$", re.MULTILINE)


class _SimCopy:
    """The sandbox copy of one writer, and its edits that are not saved yet."""

    def __init__(self, disk: bytes, base_version: int, has_checkout: bool) -> None:
        self.disk = disk
        self.base_version = base_version
        self.has_checkout = has_checkout
        # A submit gave new bytes for the copy, and no confirm followed.
        self.unconfirmed = False
        self.added: set[bytes] = set()
        self.removed: set[bytes] = set()


class _Simulation:
    """Writers that copy, edit and submit one file, and follow `CopyUpdate`.
    Each writer adds and removes lines that no other line is equal to, so a
    line that a save loses or doubles shows in the newest version."""

    def __init__(self, db_session: Session, file: CoeditFile, seed: int) -> None:
        self.db_session = db_session
        self.random = random.Random(seed)
        self.writers = [file] + [_second_writer(db_session, file) for _ in range(2)]
        self.outside = _second_writer(db_session, file)
        self.copies: dict[int, _SimCopy] = {}
        # The lines that a save put in the file and that no save removed.
        self.live: set[bytes] = set()
        self.statuses: Counter[str] = Counter()
        self.lines = 0

    def new_line(self, writer: int) -> bytes:
        self.lines += 1
        return b"w%d-%d" % (writer, self.lines)

    def copy(self, writer: int, has_checkout: bool = True) -> None:
        file = self.writers[writer]
        version, content = _newest(self.db_session, file)
        if has_checkout:
            _check_out(self.db_session, file, version, content)
        self.copies[writer] = _SimCopy(content, version, has_checkout)

    def edit(self, writer: int) -> None:
        copy = self.copies[writer]
        paragraphs = copy.disk.strip(b"\n").split(b"\n\n")
        lines = [index for index, text in enumerate(paragraphs) if _MARKER.match(text)]
        if lines and self.random.random() < 0.3:
            removed = paragraphs.pop(self.random.choice(lines))
            if removed in copy.added:
                copy.added.discard(removed)
            else:
                copy.removed.add(removed)
        else:
            line = self.new_line(writer)
            paragraphs.insert(self.random.randrange(1, len(paragraphs) + 1), line)
            copy.added.add(line)
        copy.disk = b"\n\n".join(paragraphs) + b"\n"

    def check(self, versions_before: list[int], wrote: bool) -> None:
        versions = _written(self.db_session, self.writers[0])[0]
        assert (versions != versions_before) == wrote
        lines = _MARKER.findall(_newest(self.db_session, self.writers[0])[1])
        assert self.live <= set(lines), "a save lost a line of a different writer"
        assert len(lines) == len(set(lines)), "a save doubled a line"

    def save_from_outside(self) -> None:
        version, content = _newest(self.db_session, self.outside)
        line = self.new_line(9)
        saved = submit(
            _request(self.outside, content + b"\n" + line + b"\n", base_version=version)
        )
        assert isinstance(saved, Saved)
        self.live.add(line)

    def submit(self, writer: int) -> None:
        file = self.writers[writer]
        copy = self.copies[writer]
        content, added, removed = copy.disk, set(copy.added), set(copy.removed)
        during = self.random.choice(["nothing", "nothing", "save", "copy"])
        fired: list[bool] = []

        def hook() -> None:
            if fired or during == "nothing":
                return
            fired.append(True)
            if during == "save":
                self.save_from_outside()
            else:
                # A new copy replaces the copy that the submit is of.
                self.copy(writer)

        versions_before = _written(self.db_session, file)[0]
        fields: dict[str, object] = {"vm_path": _COPY}
        # The first writer does not name the base of a copy with no checkout.
        if not copy.has_checkout and writer:
            fields["base_version"] = copy.base_version
            if self.random.random() < 0.5:
                # A save with no copy to update: the writer keeps the base.
                del fields["vm_path"]
        try:
            result = submit(
                _request(file, content, **fields), _test_hook_before_decision=hook
            )
        except SubmitRefused as refused:
            if fired and during == "save":
                versions_before.append(versions_before[-1] + 1)
            self.refused(
                writer, refused.code, fields, replaced=self.copies[writer] is not copy
            )
            self.check(versions_before, False)
            return
        assert not (copy.unconfirmed and "vm_path" in fields)
        # A submit of a copy that a new copy replaced is refused.
        assert self.copies[writer] is copy or "vm_path" not in fields
        self.statuses[result.status] += 1
        if fired and during == "save":
            versions_before.append(versions_before[-1] + 1)
        wrote = isinstance(result, (Saved, Merged))
        if isinstance(result, (Saved, Merged)):
            saved_lines = set(
                _MARKER.findall(_content(self.db_session, file, result.version))
            )
            assert added <= saved_lines
            self.live = (self.live | added) - removed
        self.check(versions_before, wrote)
        if isinstance(result, (Busy, Stale)):
            # Nothing changes for the copy. After `stale`, the writer copies again.
            if isinstance(result, Stale):
                self.copy(writer)
            return
        if wrote or isinstance(result, Unchanged):
            added, removed = set(), set()
        update = result.copy_update
        if self.copies[writer] is not copy:
            # A writer with no path made a new copy during the submit.
            assert update is None
            return
        if "vm_path" in fields and update is None:
            # The copy holds the right bytes, or the submit had none for it.
            assert result.content is None
            copy.has_checkout = True
        elif update is not None:
            assert update.content == result.content
            if not self.write_back(writer, update):
                return
        elif result.content is not None:
            # A writer with no copy goes on from the content of the result.
            copy.disk = result.content
        copy.base_version = result.next_base_version
        copy.added, copy.removed = added, removed
        if not isinstance(result, Conflict):
            if not copy.unconfirmed:
                assert copy.disk == _content(
                    self.db_session, file, result.next_base_version
                )
            return
        self.resolve(copy, result, added, removed)

    def write_back(self, writer: int, update: CopyUpdate) -> bool:
        """The caller's steps for a copy update, with faults. False: the
        caller made a new copy."""
        copy = self.copies[writer]
        assert _sha(copy.disk) == update.submitted_sha256
        fault = self.random.choice(["write", "confirm", *["none"] * 5])
        if fault != "write":
            copy.disk = update.content
        if fault != "none" and self.random.random() < 0.5:
            # The caller knows that a step failed, and copies again.
            self.copy(writer)
            return False
        if fault != "none":
            # The caller lost the result. The writer goes on in the copy.
            copy.unconfirmed = True
        else:
            assert _confirm(self.writers[writer], copy.disk) is not None
            copy.has_checkout = True
        return True

    def refused(
        self,
        writer: int,
        code: SubmitRefusal,
        fields: dict[str, object],
        replaced: bool,
    ) -> None:
        copy = self.copies[writer]
        if code == SubmitRefusal.COPY_CHANGED:
            # A new copy replaced the copy during the submit, or the writer
            # named a base that is not the base of the checkout at the path.
            assert "vm_path" in fields
            assert replaced or "base_version" in fields
        elif code == SubmitRefusal.COPY_NOT_CONFIRMED:
            # The copy, or an older copy at the path, got new bytes from a
            # submit and no confirm.
            assert "vm_path" in fields
            assert copy.unconfirmed or not copy.has_checkout
        else:
            # The writer did not name the base of a copy with no checkout.
            assert code == SubmitRefusal.NO_BASE
            assert not copy.has_checkout and "base_version" not in fields
        self.statuses[code.value] += 1
        self.copy(writer)

    def resolve(
        self, copy: _SimCopy, result: Conflict, added: set[bytes], removed: set[bytes]
    ) -> None:
        """The writer makes its changes again in the copy of a conflict."""
        newest = _content(self.db_session, self.writers[0], result.next_base_version)
        assert result.content is not None
        # The copy is the newest version with the other changes of the writer.
        rebased = _MARKER.findall(result.content)
        assert set(_MARKER.findall(newest)) - removed <= set(rebased)
        assert len(rebased) == len(set(rebased))
        if copy.disk == result.content and self.random.random() < 0.7:
            # If not, the writer submits the copy as it is.
            paragraphs = [
                text
                for text in copy.disk.strip(b"\n").split(b"\n\n")
                if text not in removed
            ]
            for unit in result.conflicts:
                for line in _MARKER.findall((unit.yours or "").encode()):
                    if line in added and line not in paragraphs:
                        paragraphs.append(line)
            copy.disk = b"\n\n".join(paragraphs) + b"\n"
        on_disk = set(_MARKER.findall(copy.disk))
        copy.added &= on_disk
        copy.removed -= on_disk

    def step(self) -> None:
        writer = self.random.randrange(len(self.writers))
        action = self.random.random()
        if writer not in self.copies:
            self.copy(writer, has_checkout=False)
        elif action < 0.1:
            self.copy(writer, has_checkout=self.random.random() < 0.6)
        elif action < 0.6:
            self.edit(writer)
        else:
            self.submit(writer)


@pytest.mark.parametrize("seed", [20261211, 20261212])
def test_simulated_writers_lose_no_line_and_double_no_line(
    db_session: Session, file: CoeditFile, seed: int
) -> None:
    simulation = _Simulation(db_session, file, seed)

    for _ in range(250):
        simulation.step()

    # The run has each result that a copy update follows.
    assert all(
        simulation.statuses[status]
        for status in (
            "saved",
            "merged",
            "conflict",
            "unchanged",
            "no_base",
            "copy_not_confirmed",
            "copy_changed",
        )
    ), simulation.statuses


def test_bytes_read_before_a_new_copy_are_refused(
    db_session: Session, file: CoeditFile
) -> None:
    # Review case T2: a writer read its copy, then a second actor of the chat
    # copied version 2 to the same path.
    _check_out(db_session, file)
    read = _checkout(db_session, file).generation
    mine = _V1.replace(b"gamma", b"GAMMA")
    assert save_version(file, _V1.replace(b"alpha", b"ALPHA")) == 2
    _check_out(db_session, file, version=2, content=_content(db_session, file, 2))
    before = _written(db_session, file)

    for fields in ({"base_version": 1}, {}):
        with pytest.raises(SubmitRefused) as refused:
            submit(
                _request(file, mine, vm_path=_COPY, checkout_generation=read, **fields)
            )
        assert refused.value.code == SubmitRefusal.COPY_CHANGED

    # A forced save from these bytes is refused too.
    with pytest.raises(SubmitRefused) as refused:
        submit(
            _request(file, mine, vm_path=_COPY, checkout_generation=read, force=True)
        )
    assert refused.value.code == SubmitRefusal.COPY_CHANGED
    # With no generation, the path must have no checkout.
    with pytest.raises(SubmitRefused) as refused:
        submit(_request(file, mine, vm_path=_COPY, checkout_generation=None))
    assert refused.value.code == SubmitRefusal.COPY_CHANGED
    assert _written(db_session, file) == before
    assert _row(db_session, file)[:1] == (2,)


def test_bytes_read_before_the_write_back_of_a_second_actor_are_refused(
    db_session: Session, file: CoeditFile
) -> None:
    # Review case T2b: actor X read the copy; actor Y of the same chat got a
    # conflict, wrote it back and confirmed it.
    _check_out(db_session, file)
    read_by_x = _checkout(db_session, file).generation
    assert save_version(file, _V1.replace(b"alpha", b"ALPHA 2")) == 2
    y = submit(_request(file, _V1.replace(b"alpha", b"alpha Y"), vm_path=_COPY))
    assert isinstance(y, Conflict) and y.copy_update is not None
    assert y.checkout_generation == _checkout(db_session, file).generation
    confirmed = _confirm(file, y.copy_update.content)
    assert confirmed is not None and confirmed > y.checkout_generation
    before = _written(db_session, file)

    with pytest.raises(SubmitRefused) as refused:
        submit(
            _request(
                file,
                _V1.replace(b"gamma", b"GAMMA"),
                vm_path=_COPY,
                checkout_generation=read_by_x,
            )
        )

    assert refused.value.code == SubmitRefusal.COPY_CHANGED
    assert _written(db_session, file) == before


def test_each_result_gives_the_generation_for_the_next_submit(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    mine = _V1 + b"\nmine\n"
    saved = submit(_request(file, mine, vm_path=_COPY))
    assert isinstance(saved, Saved) and saved.checkout_generation is not None
    assert saved.checkout_generation == _checkout(db_session, file).generation

    assert save_version(file, _V1 + b"\nmine\n\ntheirs\n") == 3
    more = mine.replace(b"# Plan\n", b"# Plan\n\nfirst\n")
    merged = submit(
        _request(
            file, more, vm_path=_COPY, checkout_generation=saved.checkout_generation
        )
    )
    assert isinstance(merged, Merged) and merged.copy_update is not None
    # The checkout is pending: the generation of the result is for the
    # confirm, and a submit before it is refused.
    with pytest.raises(SubmitRefused) as refused:
        submit(
            _request(
                file,
                more,
                vm_path=_COPY,
                checkout_generation=merged.checkout_generation,
            )
        )
    assert refused.value.code == SubmitRefusal.COPY_NOT_CONFIRMED
    # A confirm that failed can be sent again while the checkout is pending.
    assert _confirm(file, b"other bytes") is None
    confirmed = _confirm(file, merged.copy_update.content)
    assert merged.checkout_generation is not None
    assert confirmed is not None and confirmed > merged.checkout_generation
    unchanged = submit(
        _request(
            file,
            merged.copy_update.content,
            vm_path=_COPY,
            checkout_generation=confirmed,
        )
    )
    assert isinstance(unchanged, Unchanged)
    assert unchanged.checkout_generation == _checkout(db_session, file).generation


def test_a_forced_save_with_no_generation_keeps_a_new_copy_made_during_it(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    mine = _V1.replace(b"gamma", b"GAMMA")
    fired: list[bool] = []

    def copy_again() -> None:
        if not fired:
            fired.append(True)
            _check_out(db_session, file)

    forced = submit(
        _request(file, mine, vm_path=_COPY, checkout_generation=None, force=True),
        _test_hook_before_decision=copy_again,
    )

    assert isinstance(forced, Saved)
    assert (forced.copy_update, forced.checkout_generation) == (None, None)
    # The new copy holds version 1, not the forced bytes.
    assert _row(db_session, file) == (1, _sha(_V1), None, None)


@pytest.mark.parametrize("error_code", ["deadlock_detected", "serialization_failure"])
def test_a_lock_failure_in_the_save_gives_busy_at_once(
    db_session: Session,
    file: CoeditFile,
    monkeypatch: pytest.MonkeyPatch,
    error_code: str,
) -> None:
    _check_out(db_session, file)
    before = _written(db_session, file)
    calls: list[int] = []

    def fail(*_args: object, **_kwargs: object) -> None:
        calls.append(len(calls))
        _raise_database_error(error_code)

    monkeypatch.setattr(chat_module, "move_checkout_after_submit", fail)
    result = submit(_request(file, _V1 + b"\nmine\n", vm_path=_COPY))

    assert isinstance(result, Busy)
    # No second attempt.
    assert calls == [0]
    assert _written(db_session, file) == before


@pytest.mark.parametrize(
    ("error_code", "sqlstate"),
    [("lock_not_available", "55P03"), ("division_by_zero", "22012")],
)
def test_a_database_error_that_is_not_a_lock_failure_escapes(
    db_session: Session,
    file: CoeditFile,
    monkeypatch: pytest.MonkeyPatch,
    error_code: str,
    sqlstate: str,
) -> None:
    _check_out(db_session, file)
    before = _written(db_session, file)

    def fail(*_args: object, **_kwargs: object) -> None:
        _raise_database_error(error_code)

    monkeypatch.setattr(chat_module, "move_checkout_after_submit", fail)
    with pytest.raises(DBAPIError) as escaped:
        submit(_request(file, _V1 + b"\nmine\n", vm_path=_COPY))

    assert isinstance(escaped.value.orig, psycopg2.Error)
    assert escaped.value.orig.pgcode == sqlstate
    assert _written(db_session, file) == before


def _raise_database_error(error_code: str) -> None:
    """Make Postgres raise the error `error_code`, as for the real event."""
    with get_session_with_current_tenant() as session:
        session.execute(
            sql_text(
                "DO $$ BEGIN RAISE EXCEPTION 'test' "
                f"USING ERRCODE = '{error_code}'; END $$"
            )
        )


# The longest wait of a thread of a test.
_WAIT_SECONDS = 30


def _wait_until_a_backend_waits_for(holder_pid: int) -> None:
    """Return when a backend waits for a lock of the backend `holder_pid`."""
    wait = threading.Event()
    with get_session_with_current_tenant() as session:
        for _ in range(3000):
            waiting = session.execute(
                sql_text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE :holder = ANY(pg_blocking_pids(pid))"
                ),
                {"holder": holder_pid},
            ).scalar_one()
            if waiting:
                return
            session.rollback()
            # A poll of the lock state, not a guess at a time.
            wait.wait(0.01)
    raise AssertionError("the second writer did not wait for the save")


def _save_while(
    request: SubmitRequest,
    monkeypatch: pytest.MonkeyPatch,
    second_writer: Callable[[], object],
) -> tuple[object, object]:
    """The save of `request` holds the file row and is about to write the
    checkout at its path, when `second_writer` writes checkouts. The save
    goes on when the second writer waits for a lock of the save. Gives the
    result or the error of each."""
    real_move = chat_module.move_checkout_after_submit
    save_holds_the_file = threading.Event()
    second: list[object] = []

    def move_after_the_second_writer_waits(
        session: Session, **kwargs: Any
    ) -> int | None:
        save_pid = session.execute(sql_text("SELECT pg_backend_pid()")).scalar_one()
        save_holds_the_file.set()
        _wait_until_a_backend_waits_for(save_pid)
        return real_move(session, **kwargs)

    def run_second() -> None:
        try:
            assert save_holds_the_file.wait(_WAIT_SECONDS)
            second.append(second_writer())
        except BaseException as error:
            second.append(error)

    monkeypatch.setattr(
        chat_module, "move_checkout_after_submit", move_after_the_second_writer_waits
    )
    thread = threading.Thread(target=contextvars.copy_context().run, args=(run_second,))
    thread.start()
    try:
        result: object = submit(request)
    except BaseException as error:
        result = error
    thread.join(_WAIT_SECONDS)
    assert not thread.is_alive()
    return result, second[0]


def _save_of_mine(file: CoeditFile) -> SubmitRequest:
    return _request(file, _V1 + b"\nmine\n", vm_path=_COPY, base_version=1)


def _record_a_new_copy(file: CoeditFile) -> int:
    with get_session_with_current_tenant() as session:
        recorded = record_checkout(
            session,
            chat_session_id=file.chat_id,
            file_id=file.file_id,
            vm_path=_COPY,
            base_version=1,
            base_sha256=_sha(_V1),
        )
        session.commit()
    return recorded.generation


def test_a_first_checkout_and_a_new_copy_do_not_deadlock(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review case T3a: the path has no checkout.
    result, recorded = _save_while(
        _save_of_mine(file), monkeypatch, lambda: _record_a_new_copy(file)
    )

    assert isinstance(recorded, int), recorded
    assert isinstance(result, Saved), result
    # The copy recorded after the save wins.
    assert _row(db_session, file) == (1, _sha(_V1), None, None)


def test_a_path_of_a_different_file_and_a_new_copy_do_not_deadlock(
    db_session: Session,
    make_test_user: MakeTestUser,
    file: CoeditFile,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review case T3b: the path holds a checkout of a different file.
    with coedit_file(db_session, make_test_user("coedit_other_file")) as other:
        record_checkout(
            db_session,
            chat_session_id=file.chat_id,
            file_id=other.file_id,
            vm_path=_COPY,
            base_version=1,
            base_sha256=_sha(b"other"),
        )
        db_session.commit()

        result, recorded = _save_while(
            _save_of_mine(file), monkeypatch, lambda: _record_a_new_copy(file)
        )

        assert isinstance(recorded, int), recorded
        assert isinstance(result, Saved), result
        assert _checkout(db_session, file).file_id == file.file_id
        assert _row(db_session, file) == (1, _sha(_V1), None, None)


def test_a_save_and_a_submit_that_saves_nothing_do_not_deadlock(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The second submit gives `unchanged` and makes the first checkout of the
    # path in its own transaction, while the save holds the file row.
    def submit_the_newest_version() -> object:
        return submit(
            _request(file, _V1, vm_path=_COPY, checkout_generation=None, base_version=1)
        )

    result, second = _save_while(
        _save_of_mine(file), monkeypatch, submit_the_newest_version
    )

    assert isinstance(result, Saved), result
    # The save made the checkout that the second submit did not read.
    assert isinstance(second, SubmitRefused), second
    assert second.code == SubmitRefusal.COPY_CHANGED
    assert _row(db_session, file) == (2, _sha(_V1 + b"\nmine\n"), None, None)


def test_a_forced_save_that_names_a_generation_is_bound_to_it(
    db_session: Session, file: CoeditFile
) -> None:
    _check_out(db_session, file)
    before = _written(db_session, file)

    def copy_again() -> None:
        _check_out(db_session, file)

    with pytest.raises(SubmitRefused) as refused:
        submit(
            _request(file, _V1 + b"\nmine\n", vm_path=_COPY, force=True),
            _test_hook_before_decision=copy_again,
        )

    # The generation was right when the submit read it; a new copy came after.
    assert refused.value.code == SubmitRefusal.COPY_CHANGED
    assert _written(db_session, file) == before


def test_a_record_of_two_paths_and_a_save_do_not_deadlock(
    db_session: Session, file: CoeditFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review case T3f: one caller records F at `_COPY` and then G at a second
    # path, while a save of G writes the checkout at `_COPY`. In one
    # transaction the caller held the row at `_COPY` while it waited for G.
    _check_out(db_session, file)
    with coedit_file(db_session, file.owner, name="other.md") as other_file:
        other = other_file.model_copy(update={"chat_id": file.chat_id})

        def record_two_paths() -> list[int]:
            with get_session_with_current_tenant() as session:
                return [
                    record_checkout(
                        session,
                        chat_session_id=file.chat_id,
                        file_id=copied.file_id,
                        vm_path=path,
                        base_version=1,
                        base_sha256=_sha(b"version 1"),
                    ).generation
                    for copied, path in ((file, _COPY), (other, "second.md"))
                ]

        result, recorded = _save_while(
            _request(other, b"version 1\nG\n", vm_path=_COPY, base_version=1),
            monkeypatch,
            record_two_paths,
        )

        assert isinstance(recorded, list), recorded
        # The new copy of F at `_COPY` came after the save read the path.
        assert isinstance(result, SubmitRefused), result
        assert result.code == SubmitRefusal.COPY_CHANGED
        assert _checkout(db_session, file).file_id == file.file_id


def test_a_record_before_the_write_of_the_copy_removes_the_changes_of_others(
    db_session: Session, file: CoeditFile
) -> None:
    # Review case T2c, the caller rule: write the bytes to the sandbox copy
    # first, then call `record_checkout`; if the write fails, do not record.
    # Here the record of version 2 came first and the write failed, so the
    # copy still holds the old bytes of the writer.
    _check_out(db_session, file)
    mine = _V1.replace(b"gamma", b"GAMMA")
    assert save_version(file, _V1.replace(b"alpha", b"ALPHA")) == 2
    _check_out(db_session, file, version=2, content=_content(db_session, file, 2))

    result = submit(_request(file, mine, vm_path=_COPY))

    # The generation is right, so no check can see that the bytes are older
    # than the checkout: the save takes the base 2 and removes ALPHA.
    assert isinstance(result, Saved)
    assert (result.base_source, result.base_version) == ("checkout", 2)
    assert _content(db_session, file, 3) == mine


def test_a_save_over_an_expected_version_refuses_a_newer_one(
    db_session: Session, file: CoeditFile
) -> None:
    save_version(file, _V1 + b"\ndelta\n")
    before = _written(db_session, file)
    with pytest.raises(ArtifactVersionConflict) as raised:
        submit(
            _request(
                file,
                _V1.replace(b"alpha", b"a1"),
                base_version=1,
                expected_newest_version=1,
            )
        )
    assert raised.value.current_version == 2
    assert _written(db_session, file) == before


def test_a_save_of_the_same_bytes_with_another_title_makes_a_version(
    db_session: Session, file: CoeditFile
) -> None:
    def save(**fields: object) -> SubmitResult:
        return submit(_request(file, _V1, **fields))

    titled = save(base_version=1, title="Plan")
    assert isinstance(titled, Saved) and titled.version == 2
    assert _version_row(db_session, file, 2).title == "Plan"
    assert isinstance(save(base_version=2, title="Plan"), Unchanged)
    assert isinstance(save(base_version=2), Unchanged)
    cleared = save(base_version=2, clear_title=True)
    assert isinstance(cleared, Saved) and cleared.version == 3
    assert _version_row(db_session, file, 3).title is None
