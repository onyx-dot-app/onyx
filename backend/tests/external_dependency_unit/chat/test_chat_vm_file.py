"""GET /chat/sessions/{id}/vm-file: a scratch file that an answer linked,
read from the owner's VM."""

from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.models import ChatSession, User
from onyx.db.sandbox import get_or_create_sandbox
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.sandbox import harness_factory
from onyx.server.features.sandbox.harness_base import SandboxFileNotFoundError
from onyx.server.features.sandbox.models import HarnessSandboxRef, session_workspace
from onyx.server.query_and_chat.chat_backend import get_chat_vm_file
from tests.external_dependency_unit.conftest import MakeTestUser


class _Vm:
    """The files of the VM, by absolute path."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.refs: list[HarnessSandboxRef] = []

    def read_file(self, ref: HarnessSandboxRef, path: str, *, max_bytes: int) -> bytes:
        assert max_bytes > 0
        self.refs.append(ref)
        if path not in self.files:
            raise SandboxFileNotFoundError(path)
        return self.files[path]


@pytest.fixture
def chat(make_test_user: MakeTestUser, db_session: Session) -> ChatSession:
    owner = make_test_user("chat-vm-file")
    get_or_create_sandbox(db_session, owner.id)
    created = ChatSession(
        id=uuid4(), user_id=owner.id, persona_id=DEFAULT_PERSONA_ID, description=""
    )
    db_session.add(created)
    db_session.commit()
    return created


def _owner(db_session: Session, chat: ChatSession) -> User:
    user = db_session.get(User, chat.user_id)
    assert user is not None
    return user


def _vm(monkeypatch: pytest.MonkeyPatch, chat: ChatSession) -> _Vm:
    workspace = session_workspace(chat.id)
    vm = _Vm(
        {
            f"{workspace}/out/counts.csv": b"face,count\n1,3\n",
            f"{workspace}/page.html": b"<script>alert(1)</script>",
        }
    )
    monkeypatch.setattr(harness_factory, "get_harness_sandbox", lambda: vm)
    return vm


def test_the_owner_opens_a_linked_scratch_file(
    db_session: Session, chat: ChatSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    vm = _vm(monkeypatch, chat)
    response = get_chat_vm_file(
        chat.id, "out/counts.csv", _owner(db_session, chat), db_session
    )
    assert response.body == b"face,count\n1,3\n"
    assert response.headers["content-disposition"].startswith("inline")
    assert response.media_type == "text/plain"
    assert response.headers["content-security-policy"] == "sandbox"
    # The chat's own session directory in the owner's VM.
    assert [ref.session_id for ref in vm.refs] == [chat.id]


def test_a_link_opens_a_name_with_an_escaped_mark(
    db_session: Session, chat: ChatSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The web sends the link's target as the answer wrote it."""
    vm = _vm(monkeypatch, chat)
    vm.files[f"{session_workspace(chat.id)}/out/run #2?.csv"] = b"a,b\n"
    response = get_chat_vm_file(
        chat.id, "out/run%20%232%3F.csv#row", _owner(db_session, chat), db_session
    )
    assert response.body == b"a,b\n"


def test_a_file_that_a_browser_runs_downloads(
    db_session: Session, chat: ChatSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vm(monkeypatch, chat)
    response = get_chat_vm_file(
        chat.id, "page.html", _owner(db_session, chat), db_session
    )
    assert response.headers["content-disposition"].startswith("attachment")
    assert response.media_type != "text/html"


@pytest.mark.parametrize(
    "path", ["missing.csv", "../other/out/counts.csv", "/etc/passwd", "https://x.io/a"]
)
def test_a_missing_or_outside_file_is_not_found(
    db_session: Session,
    chat: ChatSession,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    vm = _vm(monkeypatch, chat)
    with pytest.raises(OnyxError) as raised:
        get_chat_vm_file(chat.id, path, _owner(db_session, chat), db_session)
    assert raised.value.status_code == 404
    if path != "missing.csv":
        assert vm.refs == []


def test_another_user_cannot_read_the_chat_vm(
    db_session: Session,
    chat: ChatSession,
    monkeypatch: pytest.MonkeyPatch,
    make_test_user: MakeTestUser,
) -> None:
    vm = _vm(monkeypatch, chat)
    with pytest.raises(OnyxError) as raised:
        get_chat_vm_file(
            chat.id, "out/counts.csv", make_test_user("chat-vm-file-other"), db_session
        )
    assert raised.value.status_code == 404
    assert vm.refs == []
