"""A hosted page's saved data against Postgres: the routes, the revision
rule, the limits under concurrent writes, who can read and write, what a
delete of the page removes, and the agent's tools."""

import asyncio
import contextvars
import json
import threading
from collections.abc import Callable
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import Request, Response
from fastapi.routing import APIRoute
from pydantic import JsonValue
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from starlette.types import Message

from onyx.agents.tools import ToolInvocation
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db import hosted_page, hosted_page_data
from onyx.db.chat import delete_chat_artifact, save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import HostedPageRole
from onyx.db.hosted_page_data import (
    delete_page_data__no_commit,
    write_page_data__no_commit,
)
from onyx.db.models import ChatSession, HostedPageData, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.server.query_and_chat import chat_backend
from onyx.server.query_and_chat.chat_backend import (
    delete_hosted_page_as_admin,
    delete_hosted_page_data,
    get_hosted_page_data,
    host_chat_artifact_as_page,
    list_hosted_page_data,
    remove_hosted_page_user_share,
    share_hosted_page_with_user,
    stop_hosting_chat_artifact,
    write_hosted_page_data,
)
from onyx.server.query_and_chat.models import (
    HostedPageDataEntry,
    HostedPageDataValue,
    HostedPageDataWrite,
    HostedPageShareRequest,
)
from onyx.tools.models import CustomToolCallSummary, ToolContext
from onyx.tools.tool_implementations.code_mode.shapes import CODE_MODE_SHAPES
from onyx.tools.tool_implementations.code_mode.stubs import (
    MAX_TOOL_ARGUMENT_BYTES,
    build_tool_stubs,
    tool_arguments,
)
from onyx.tools.tool_implementations.sandbox import page_data_tools
from onyx.tools.tool_implementations.sandbox.models import ArtifactAtPath
from onyx.tools.tool_implementations.sandbox.page_data_tools import (
    ReadPageDataTool,
    WritePageDataTool,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import SandboxTool
from onyx.tools.tool_implementations.sandbox.shapes import SHELL_SHAPES
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from tests.external_dependency_unit.conftest import (
    MakeTestUser,
    wait_for_lock_waiter,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


@pytest.fixture(autouse=True)
def hosted_pages_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)
    monkeypatch.setattr(page_data_tools, "load_hosted_pages_enabled", lambda: True)


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_data_owner")


@pytest.fixture
def other(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_data_other")


def _file(db_session: Session, user: User, path: str = "/w/board.html") -> UUID:
    """An HTML file that a chat of the user published at `path`, or the next
    version of that file."""
    chat = db_session.scalar(select(ChatSession).where(ChatSession.user_id == user.id))
    if chat is None:
        chat = ChatSession(id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID)
        db_session.add(chat)
        db_session.commit()
    artifact_id = save_chat_artifact(
        b"<h1>Board</h1>",
        name="board.html",
        mime_type="text/html",
        target=ArtifactAtPath(chat_session_id=chat.id, path=path),
        title="Board",
        thumbnail=None,
        preview_pdf=None,
    ).artifact_id
    assert artifact_id is not None
    return artifact_id


@pytest.fixture
def page(db_session: Session, owner: User) -> UUID:
    artifact_id = _file(db_session, owner)
    host_chat_artifact_as_page(artifact_id, user=owner, db_session=db_session)
    return artifact_id


@pytest.fixture
def viewer(
    db_session: Session, make_test_user: MakeTestUser, owner: User, page: UUID
) -> User:
    """A user that the owner shared the page with as a viewer."""
    user = make_test_user("page_data_viewer")
    share_hosted_page_with_user(
        page,
        user.id,
        HostedPageShareRequest.model_validate({"role": HostedPageRole.VIEWER}),
        user=owner,
        db_session=db_session,
    )
    return user


class _Store:
    """The saved data routes of one page as one user calls them. A refused
    call returns its error code."""

    def __init__(self, db_session: Session, page: UUID, user: User) -> None:
        self._db_session = db_session
        self._page = page
        self._user = user

    def _call[T](self, route: Callable[[], T]) -> T | OnyxErrorCode:
        try:
            return route()
        except OnyxError as error:
            # A request's session ends with it. This one lives on.
            self._db_session.rollback()
            return error.error_code

    def names(self) -> list[HostedPageDataEntry] | OnyxErrorCode:
        return self._call(
            lambda: list_hosted_page_data(
                self._page, Response(), user=self._user, db_session=self._db_session
            )
        )

    def read(self, name: str) -> HostedPageDataValue | None | OnyxErrorCode:
        return self._call(
            lambda: get_hosted_page_data(
                self._page,
                name,
                Response(),
                user=self._user,
                db_session=self._db_session,
            )
        )

    def write(
        self, name: str, value: JsonValue, revision: int | None
    ) -> HostedPageDataEntry | OnyxErrorCode:
        return self._call(
            lambda: write_hosted_page_data(
                self._page,
                name,
                HostedPageDataWrite(value=value, revision=revision),
                user=self._user,
                db_session=self._db_session,
            )
        )

    def written(self, name: str, value: JsonValue, revision: int | None) -> int:
        """The new revision of a write that must land."""
        entry = self.write(name, value, revision)
        assert isinstance(entry, HostedPageDataEntry), entry
        return entry.revision

    def delete(self, name: str, revision: int) -> OnyxErrorCode | None:
        return self._call(
            lambda: delete_hosted_page_data(
                self._page,
                name,
                revision=revision,
                user=self._user,
                db_session=self._db_session,
            )
        )

    def value(self, name: str) -> JsonValue:
        found = self.read(name)
        assert isinstance(found, HostedPageDataValue), found
        return found.value


def _rows(db_session: Session, page: UUID) -> int:
    db_session.expire_all()
    return len(
        db_session.scalars(
            select(HostedPageData.name).where(HostedPageData.artifact_id == page)
        ).all()
    )


def test_the_owner_reads_writes_and_deletes_named_values(
    db_session: Session, owner: User, page: UUID
) -> None:
    store = _Store(db_session, page, owner)
    assert store.names() == []
    assert store.read("tasks") is None

    tasks: JsonValue = [{"title": "Écrire", "done": False, "note": "a\x00b"}]
    first = store.write("tasks", tasks, None)
    assert isinstance(first, HostedPageDataEntry)
    as_saved = json.dumps(tasks, ensure_ascii=False, separators=(",", ":"))
    assert (first.name, first.size) == ("tasks", len(as_saved.encode()))
    read = store.read("tasks")
    assert isinstance(read, HostedPageDataValue)
    assert (read.value, read.revision, read.size, read.updated_at) == (
        tasks,
        first.revision,
        first.size,
        first.updated_at,
    )
    store.written("settings", None, None)
    assert store.value("settings") is None
    names = store.names()
    assert isinstance(names, list)
    assert [entry.name for entry in names] == ["settings", "tasks"]
    assert names[1] == first

    assert store.delete("tasks", first.revision) is None
    assert store.read("tasks") is None
    # A name that has no value stays so.
    assert store.delete("tasks", first.revision) is None
    assert _rows(db_session, page) == 1


def test_a_read_is_never_stored_and_each_write_records_its_writer(
    db_session: Session, owner: User, page: UUID
) -> None:
    _Store(db_session, page, owner).written("tasks", [], None)
    for route in (
        lambda response: list_hosted_page_data(
            page, response, user=owner, db_session=db_session
        ),
        lambda response: get_hosted_page_data(
            page, "tasks", response, user=owner, db_session=db_session
        ),
    ):
        response = Response()
        route(response)
        assert response.headers["Cache-Control"] == "no-store"
    assert db_session.scalars(
        select(HostedPageData.updated_by).where(HostedPageData.artifact_id == page)
    ).all() == [owner.id]


def test_a_stale_write_is_refused_and_a_fresh_one_lands(
    db_session: Session, owner: User, page: UUID
) -> None:
    store = _Store(db_session, page, owner)
    first = store.written("tasks", ["a"], None)
    # A first write of a name that has a value.
    assert store.write("tasks", ["b"], None) is OnyxErrorCode.CONFLICT
    second = store.written("tasks", ["a", "b"], first)
    assert second > first

    assert store.write("tasks", ["c"], first) is OnyxErrorCode.CONFLICT
    assert store.delete("tasks", first) is OnyxErrorCode.CONFLICT
    assert store.value("tasks") == ["a", "b"]
    # A refused write takes no revision.
    assert store.written("tasks", ["a", "b", "c"], second) == second + 1

    # A name that was deleted and saved again has none of its old revisions.
    assert store.delete("tasks", second + 1) is None
    assert store.write("tasks", ["d"], second + 1) is OnyxErrorCode.CONFLICT
    again = store.written("tasks", ["d"], None)
    assert again > second + 1
    for old in (first, second, second + 1):
        assert store.write("tasks", ["e"], old) is OnyxErrorCode.CONFLICT
    assert store.value("tasks") == ["d"]


def _after_a_waiting_writer[T](
    db_session: Session,
    first: Callable[[Session], object],
    second: Callable[[Session], T],
) -> T | OnyxErrorCode:
    """What `second` returns when it starts while the transaction of `first`
    is open, and so waits for it. Each runs in its own session."""
    outcomes: list[T | OnyxErrorCode] = []

    def run_second() -> None:
        with get_session_with_current_tenant() as session:
            try:
                outcome = second(session)
                session.commit()
                outcomes.append(outcome)
            except OnyxError as error:
                outcomes.append(error.error_code)

    with get_session_with_current_tenant() as holder:
        first(holder)
        holder_pid = holder.scalar(text("SELECT pg_backend_pid()"))
        thread = threading.Thread(
            target=contextvars.copy_context().run, args=(run_second,)
        )
        thread.start()
        wait_for_lock_waiter(db_session, holder_pid)
        holder.commit()
    thread.join(timeout=30)
    assert not thread.is_alive()
    [outcome] = outcomes
    return outcome


def test_of_two_writers_that_read_the_same_revision_one_loses(
    db_session: Session, owner: User, page: UUID
) -> None:
    store = _Store(db_session, page, owner)
    read = store.written("tasks", ["a"], None)

    def write(value: JsonValue) -> Callable[[Session], HostedPageDataEntry]:
        return lambda session: write_page_data__no_commit(
            session, page, "tasks", value, revision=read, user_id=owner.id
        )

    assert (
        _after_a_waiting_writer(db_session, write(["a", "b"]), write(["a", "c"]))
        is OnyxErrorCode.CONFLICT
    )
    assert store.value("tasks") == ["a", "b"]

    # A delete waits the same way, so a write cannot bring the value back.
    current = store.read("tasks")
    assert isinstance(current, HostedPageDataValue)
    assert (
        _after_a_waiting_writer(
            db_session,
            lambda session: delete_page_data__no_commit(
                session, page, "tasks", revision=current.revision
            ),
            lambda session: write_page_data__no_commit(
                session,
                page,
                "tasks",
                ["late"],
                revision=current.revision,
                user_id=owner.id,
            ),
        )
        is OnyxErrorCode.CONFLICT
    )
    assert store.read("tasks") is None


def test_the_limits_refuse_a_write_that_would_pass_them(
    db_session: Session,
    owner: User,
    page: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _Store(db_session, page, owner)
    monkeypatch.setattr(hosted_page_data, "HOSTED_PAGE_DATA_VALUE_MAX_BYTES", 12)
    monkeypatch.setattr(hosted_page_data, "HOSTED_PAGE_DATA_MAX_BYTES", 20)
    monkeypatch.setattr(hosted_page_data, "HOSTED_PAGE_DATA_MAX_NAMES", 3)

    # A JSON string of ten characters has 12 bytes.
    assert store.write("big", "x" * 11, None) is OnyxErrorCode.PAYLOAD_TOO_LARGE
    a = store.written("a", "x" * 10, None)
    assert store.write("b", "x" * 7, None) is OnyxErrorCode.PAYLOAD_TOO_LARGE
    b = store.written("b", "x" * 6, None)
    names = store.names()
    assert isinstance(names, list)
    assert sum(entry.size for entry in names) == 20

    # A new value of a name takes the place of its old one.
    a = store.written("a", "y" * 10, a)
    assert store.write("b", "x" * 7, b) is OnyxErrorCode.PAYLOAD_TOO_LARGE
    b = store.written("b", 1, b)
    store.written("c", 2, None)
    assert store.write("d", 3, None) is OnyxErrorCode.PAYLOAD_TOO_LARGE
    assert store.delete("c", b + 1) is None
    store.written("d", 3, None)
    assert _rows(db_session, page) == 3


def test_two_writers_cannot_pass_the_page_limit_together(
    db_session: Session,
    owner: User,
    page: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hosted_page_data, "HOSTED_PAGE_DATA_MAX_BYTES", 20)

    def write(name: str) -> Callable[[Session], HostedPageDataEntry]:
        return lambda session: write_page_data__no_commit(
            session, page, name, "x" * 10, revision=None, user_id=owner.id
        )

    assert (
        _after_a_waiting_writer(db_session, write("a"), write("b"))
        is OnyxErrorCode.PAYLOAD_TOO_LARGE
    )
    names = _Store(db_session, page, owner).names()
    assert isinstance(names, list)
    assert [entry.name for entry in names] == ["a"]


@pytest.mark.parametrize(
    "name", ["", ".", "..", "-a", "a/b", "a b", "tâche", "a" * 129, "a%2Fb"]
)
def test_a_name_that_is_not_a_plain_path_segment_is_refused(
    db_session: Session, owner: User, page: UUID, name: str
) -> None:
    store = _Store(db_session, page, owner)
    assert store.write(name, 1, None) is OnyxErrorCode.INVALID_INPUT
    assert _rows(db_session, page) == 0


def test_a_value_that_is_not_json_or_is_too_deep_is_refused(
    db_session: Session, owner: User, page: UUID
) -> None:
    store = _Store(db_session, page, owner)
    for value in (float("nan"), [float("inf")], "\ud800"):
        assert store.write("a", value, None) is OnyxErrorCode.INVALID_INPUT
    store.written("a." + "b" * 126, {"n": 1.5, "s": "😀"}, None)

    def nested(levels: int) -> JsonValue:
        value: JsonValue = "leaf"
        for level in range(levels):
            value = [value] if level % 2 else {"in": value}
        return value

    assert store.write("deep", nested(65), None) is OnyxErrorCode.INVALID_INPUT
    store.written("deep", nested(64), None)
    assert store.value("deep") == nested(64)


def test_the_role_decides_who_reads_and_who_writes_the_saved_data(
    db_session: Session,
    owner: User,
    viewer: User,
    other: User,
    page: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revision = _Store(db_session, page, owner).written("tasks", ["a"], None)

    def every_call(store: _Store) -> list[object]:
        return [
            store.names(),
            store.read("tasks"),
            store.write("tasks", ["b"], revision),
            store.delete("tasks", revision),
        ]

    assert every_call(_Store(db_session, page, other)) == [OnyxErrorCode.NOT_FOUND] * 4
    # A file of the caller that is not hosted has no saved data.
    plain = _file(db_session, other)
    assert every_call(_Store(db_session, plain, other)) == [OnyxErrorCode.NOT_FOUND] * 4

    # A user with a share reads and does not write.
    shared = _Store(db_session, page, viewer)
    names, read, write, delete = every_call(shared)
    assert isinstance(names, list) and len(names) == 1
    assert isinstance(read, HostedPageDataValue) and read.value == ["a"]
    assert (write, delete) == (OnyxErrorCode.INSUFFICIENT_PERMISSIONS,) * 2
    assert shared.value("tasks") == ["a"]

    owned = _Store(db_session, page, owner)
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: False)
    assert every_call(owned) == [OnyxErrorCode.FEATURE_DISABLED] * 4
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)

    # The share ends, and the user is one with no role again.
    remove_hosted_page_user_share(page, viewer.id, user=owner, db_session=db_session)
    assert every_call(shared) == [OnyxErrorCode.NOT_FOUND] * 4
    assert owned.value("tasks") == ["a"]


def test_a_change_finds_no_page_once_its_hosting_stopped(
    db_session: Session, owner: User
) -> None:
    """The route's check can come before a stop of the hosting, and the
    change after it."""
    stopped = _file(db_session, owner)
    changes: list[Callable[[], object]] = [
        lambda: write_page_data__no_commit(
            db_session, stopped, "tasks", [], revision=None, user_id=owner.id
        ),
        lambda: delete_page_data__no_commit(db_session, stopped, "tasks", revision=1),
    ]
    for change in changes:
        with pytest.raises(OnyxError) as refused:
            change()
        assert refused.value.error_code is OnyxErrorCode.NOT_FOUND
        db_session.rollback()


def test_the_saved_data_outlives_a_version_and_goes_with_its_page(
    db_session: Session, owner: User, other: User
) -> None:
    def page_with_data(path: str) -> UUID:
        artifact_id = _file(db_session, owner, path)
        host_chat_artifact_as_page(artifact_id, user=owner, db_session=db_session)
        _Store(db_session, artifact_id, owner).written("tasks", ["a"], None)
        return artifact_id

    kept = page_with_data("/w/kept.html")
    # A new version of the page.
    assert _file(db_session, owner, "/w/kept.html") == kept
    assert _Store(db_session, kept, owner).value("tasks") == ["a"]

    # The delete of an unused page and an admin's delete remove the file.
    assert delete_chat_artifact(kept) == 2
    assert _rows(db_session, kept) == 0
    by_admin = page_with_data("/w/by_admin.html")
    delete_hosted_page_as_admin(by_admin, user=other)
    assert _rows(db_session, by_admin) == 0

    stopped = page_with_data("/w/stopped.html")
    stop_hosting_chat_artifact(stopped, user=owner, db_session=db_session)
    assert _rows(db_session, stopped) == 0
    host_chat_artifact_as_page(stopped, user=owner, db_session=db_session)
    assert _Store(db_session, stopped, owner).names() == []


def test_a_file_that_is_hosted_again_repeats_no_revision(
    db_session: Session, owner: User
) -> None:
    """A tab that read the old store cannot land a stale write once the new
    store counts as far."""
    artifact_id = _file(db_session, owner)
    host_chat_artifact_as_page(artifact_id, user=owner, db_session=db_session)
    store = _Store(db_session, artifact_id, owner)
    old = store.written("tasks", ["a"], None)

    stop_hosting_chat_artifact(artifact_id, user=owner, db_session=db_session)
    host_chat_artifact_as_page(artifact_id, user=owner, db_session=db_session)
    assert store.write("tasks", ["stale"], old) is OnyxErrorCode.CONFLICT
    assert store.written("tasks", ["b"], None) > old


def _call(
    tool: type[SandboxTool], user: User, arguments: dict[str, JsonValue]
) -> ToolResult:
    turn = MagicMock(spec=SandboxTurn)
    turn.shell = SHELL_SHAPES[ToolFamily.OPENAI]
    turn.user_id = user.id
    turn.chat_session_id = uuid4()
    result = tool(turn).run(
        ToolInvocation(
            call_id="call",
            arguments=arguments,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        ToolContext(),
    )
    assert isinstance(result, ToolResult)
    return result


def test_the_agent_reads_and_writes_the_data_of_a_page_its_user_can_edit(
    db_session: Session,
    owner: User,
    viewer: User,
    other: User,
    page: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def read(user: User, name: str | None, of: UUID = page) -> ToolResult:
        return _call(ReadPageDataTool, user, {"library_file_id": str(of), "name": name})

    def write(user: User, value: JsonValue, revision: int | None) -> ToolResult:
        return _call(
            WritePageDataTool,
            user,
            {
                "library_file_id": str(page),
                "name": "metrics",
                "value": value,
                "revision": revision,
            },
        )

    assert json.loads(read(owner, None).content) == {"values": []}
    assert json.loads(read(owner, "metrics").content) == {
        "name": "metrics",
        "revision": None,
        "value": None,
    }

    written = write(owner, {"open": 4}, None)
    assert not written.is_error
    revision = json.loads(written.content)["revision"]
    assert written.details == CustomToolCallSummary(
        tool_name="write_page_data",
        response_type="json",
        tool_result={"library_file_id": str(page), "name": "metrics"},
    )
    found = json.loads(read(owner, "metrics").content)
    assert (found["value"], found["revision"]) == ({"open": 4}, revision)
    [listed] = json.loads(read(owner, None).content)["values"]
    assert (listed["name"], listed["revision"]) == ("metrics", revision)
    assert db_session.scalars(
        select(HostedPageData.updated_by).where(HostedPageData.artifact_id == page)
    ).all() == [owner.id]

    # The agent's write goes through the revision rule of every write.
    stale = write(owner, {"open": 5}, None)
    assert (stale.is_error, stale.content) == (
        True,
        f'"metrics" already has a saved value, at revision {revision}.',
    )
    assert not write(owner, {"open": 5}, revision).is_error
    stale = write(owner, {"open": 6}, revision)
    assert (stale.is_error, stale.content) == (
        True,
        f'"metrics" changed after revision {revision}. It is at revision '
        f"{revision + 1} now.",
    )

    for refused in (
        read(other, None),
        read(other, "metrics"),
        write(other, {"open": 0}, revision + 1),
        # A user who can open the page through a share cannot edit it.
        read(viewer, "metrics"),
        write(viewer, {"open": 0}, revision + 1),
        # A file of another user, and a file of the user that is not hosted.
        read(owner, None, of=_file(db_session, other)),
        read(other, None, of=_file(db_session, other)),
    ):
        assert (refused.is_error, refused.content) == (True, "Artifact not found")

    monkeypatch.setattr(page_data_tools, "load_hosted_pages_enabled", lambda: False)
    for refused in (read(owner, None), write(owner, {"open": 0}, revision + 1)):
        assert (refused.is_error, refused.content) == (
            True,
            "Published artifacts are turned off.",
        )
    monkeypatch.setattr(page_data_tools, "load_hosted_pages_enabled", lambda: True)
    assert json.loads(read(owner, "metrics").content)["value"] == {"open": 5}


def test_the_agent_saves_null_from_a_tool_call_and_from_a_program(
    db_session: Session, owner: User, page: UUID
) -> None:
    """null is a JSON value as any other, also from code mode, which leaves
    out a None argument unless the tool's schema accepts null."""
    turn = MagicMock(spec=SandboxTurn)
    turn.shell = SHELL_SHAPES[ToolFamily.OPENAI]
    [function] = build_tool_stubs(
        CODE_MODE_SHAPES[ToolFamily.OPENAI], [WritePageDataTool(turn)]
    ).functions.values()

    def arguments(name: str) -> dict[str, JsonValue]:
        return {
            "library_file_id": str(page),
            "name": name,
            "value": None,
            "revision": None,
        }

    written = _call(WritePageDataTool, owner, arguments("direct"))
    assert not written.is_error, written.content
    from_program = tool_arguments(function, arguments("program")).value
    assert isinstance(from_program, dict)
    assert from_program == arguments("program")
    written = _call(WritePageDataTool, owner, from_program)
    assert not written.is_error, written.content

    store = _Store(db_session, page, owner)
    for name in ("direct", "program"):
        found = store.read(name)
        assert isinstance(found, HostedPageDataValue) and found.value is None


def test_a_tool_call_saves_at_most_the_size_that_a_program_can_pass(
    db_session: Session, owner: User, page: UUID
) -> None:
    """Code mode bounds the arguments of a call. A tool call that is not from
    a program has the same bound on its value."""

    def write(name: str, characters: int) -> ToolResult:
        return _call(
            WritePageDataTool,
            owner,
            {
                "library_file_id": str(page),
                "name": name,
                "value": "x" * characters,
                "revision": None,
            },
        )

    # The JSON text of a string has two quotes.
    assert not write("fits", MAX_TOOL_ARGUMENT_BYTES - 2).is_error
    refused = write("large", MAX_TOOL_ARGUMENT_BYTES - 1)
    assert (refused.is_error, refused.content) == (
        True,
        f"One call can save a value of at most {MAX_TOOL_ARGUMENT_BYTES >> 10} "
        "KiB. Save larger data under several names.",
    )
    assert _rows(db_session, page) == 1


def test_the_write_route_refuses_a_body_over_its_limit_before_it_reads_it() -> None:
    route = next(
        route
        for route in chat_backend.router.routes
        if isinstance(route, APIRoute)
        and route.path == "/chat/pages/{artifact_id}/data/{name}"
        and "PUT" in route.methods
    )
    limit = hosted_page_data.HOSTED_PAGE_DATA_VALUE_MAX_BYTES + 1024
    read: list[int] = []

    async def receive() -> Message:
        read.append(1)
        return {"type": "http.request", "body": b"", "more_body": False}

    request = Request(
        {
            "type": "http",
            "method": "PUT",
            "path": f"/chat/pages/{uuid4()}/data/tasks",
            "headers": [(b"content-length", str(limit + 1).encode())],
            "query_string": b"",
        },
        receive=receive,
    )
    with pytest.raises(OnyxError) as refused:
        asyncio.run(route.get_route_handler()(request))
    assert refused.value.error_code is OnyxErrorCode.PAYLOAD_TOO_LARGE
    assert read == []


def test_the_write_tool_states_the_size_that_a_program_can_pass() -> None:
    """Code mode refuses larger arguments before the tool runs, so the tool's
    own limits are not the ones that the agent meets."""
    turn = MagicMock(spec=SandboxTurn)
    turn.shell = SHELL_SHAPES[ToolFamily.OPENAI]
    tool = WritePageDataTool(turn)
    [function] = build_tool_stubs(
        CODE_MODE_SHAPES[ToolFamily.OPENAI], [tool]
    ).functions.values()

    def arguments(value_characters: int) -> dict[str, JsonValue]:
        return {
            "library_file_id": str(uuid4()),
            "name": "metrics",
            "value": "x" * value_characters,
            "revision": None,
        }

    tool_arguments(function, arguments(MAX_TOOL_ARGUMENT_BYTES // 2))
    with pytest.raises(ValueError):
        tool_arguments(function, arguments(MAX_TOOL_ARGUMENT_BYTES))
    assert f"at most {MAX_TOOL_ARGUMENT_BYTES >> 10} KiB" in tool.description
