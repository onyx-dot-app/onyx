"""An automation that names a hosted page: a run publishes only to the page
that the automation named when the run started and writes only that page's
saved data, it is a success only when it changed that page, and the automation pauses and cannot run while the page is
gone. While hosted pages are off it starts no run and stays as it is. An
automation without a page is as it was."""

import json
from collections.abc import Callable, Generator
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy import delete, event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from onyx.agents.models import RunStatus
from onyx.agents.tools import ToolInvocation
from onyx.background.celery.tasks.scheduled_tasks import tasks as dispatch_tasks
from onyx.configs.constants import DEFAULT_PERSONA_ID, NotificationType
from onyx.db import hosted_page
from onyx.db import scheduled_task as scheduled_task_db
from onyx.db.chat import delete_chat_session, save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    HostedPageRole,
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskSkipReason,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.hosted_page import (
    HOSTED_PAGE_MAX_BYTES,
    get_hosted_page_role,
    host_own_chat_artifact__no_commit,
    set_page_user_share__no_commit,
    user_can_edit_hosted_page,
)
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatMessage,
    ChatSession,
    HostedPageData,
    Notification,
    ScheduledTask,
    ScheduledTaskRun,
    User,
)
from onyx.db.scheduled_task import (
    PAGE_GONE_DETAIL,
    create_scheduled_task,
    insert_run,
    pause_tasks_whose_page_is_gone__no_commit,
    record_page_publish__no_commit,
    sync_chat_run__no_commit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.scheduled_tasks import executor, operations
from onyx.scheduled_tasks.executor import _page_context, _start_run
from onyx.scheduled_tasks.models import TaskCreate, TaskPage, TaskUpdate
from onyx.scheduled_tasks.operations import (
    PAGE_GONE_MESSAGE,
    PAGE_NOT_FOUND_MESSAGE,
    PAGES_OFF_MESSAGE,
)
from onyx.server.features.sandbox.models import HarnessSandboxRef
from onyx.server.features.scheduled_tasks.api import ScheduledTaskPatch, patch_task
from onyx.server.query_and_chat.chat_backend import (
    delete_hosted_page_as_admin,
    host_chat_artifact_as_page,
    list_own_hosted_pages,
    stop_hosting_chat_artifact,
)
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.sandbox import (
    artifact_operations,
    page_data_tools,
    page_tools,
)
from onyx.tools.tool_implementations.sandbox.artifact_operations import (
    PAGE_GONE_ERROR,
    PAGE_RUN_ERROR,
)
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    DeleteOperation,
    LibraryFileTarget,
    ManageLibraryArguments,
    PublishedFiles,
    artifact_url,
)
from onyx.tools.tool_implementations.sandbox.page_data_tools import (
    OTHER_PAGE_ERROR,
    ReadPageDataTool,
    WritePageDataTool,
    build_page_data_tools,
)
from onyx.tools.tool_implementations.sandbox.page_data_tools import (
    PAGE_CHANGED_ERROR as DATA_PAGE_CHANGED_ERROR,
)
from onyx.tools.tool_implementations.sandbox.page_tools import (
    NO_PAGE_ERROR,
    PAGE_CHANGED_ERROR,
    HostPageTool,
    PublishPageTool,
    build_page_tools,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    ArtifactTool,
    LibraryManageLibraryTool,
    LibraryReplaceLibraryFileTool,
    SandboxTool,
)
from onyx.tools.tool_implementations.sandbox.shapes import SHELL_SHAPES
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from tests.external_dependency_unit.background.test_hosted_page_retention import (
    _run as _run_page_retention,
)
from tests.external_dependency_unit.background.test_hosted_page_retention import (
    _set_page_times,
    _use_settings,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.scheduled_tasks.test_chat_runs import (
    _connect_card,
    _dispatch_with_fake_broker,
    _run_with_response,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

# Each module that reads the setting for a task with a page.
_SETTING_READERS = (
    hosted_page,
    scheduled_task_db,
    operations,
    executor,
    dispatch_tasks,
    page_tools,
    page_data_tools,
)
_RRULE = "DTSTART:20260101T000000\nRRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0"


def _set_hosted_pages(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    for module in _SETTING_READERS:
        monkeypatch.setattr(module, "load_hosted_pages_enabled", lambda: enabled)


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_refresh_owner")


@pytest.fixture
def other(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_refresh_other")


@pytest.fixture(autouse=True)
def hosted_pages_on(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_hosted_pages(monkeypatch, True)


@pytest.fixture(autouse=True)
def cleanup(db_session: Session, owner: User) -> Generator[None, None, None]:
    try:
        yield
    finally:
        db_session.rollback()
        db_session.execute(
            delete(ScheduledTask).where(ScheduledTask.user_id == owner.id)
        )
        db_session.execute(delete(Notification).where(Notification.user_id == owner.id))
        db_session.commit()


def _chat(db_session: Session, user: User) -> ChatSession:
    chat = ChatSession(id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.commit()
    return chat


def _page(
    db_session: Session, user: User, name: str = "report.html", *, hosted: bool = True
) -> UUID:
    """An HTML file that the user published in a new chat, hosted as a page
    unless `hosted` is false."""
    chat = _chat(db_session, user)
    artifact_id = save_chat_artifact(
        b"<h1>v1</h1>",
        name=name,
        mime_type="text/html",
        target=ArtifactAtPath(chat_session_id=chat.id, path=f"/w/{name}"),
        title="Report",
        thumbnail=None,
        preview_pdf=None,
    ).artifact_id
    assert artifact_id is not None
    if hosted:
        host_own_chat_artifact__no_commit(
            db_session, artifact_id, user.id, chat_id=None
        )
        db_session.commit()
    return artifact_id


def _chat_of(db_session: Session, artifact_id: UUID) -> ChatSession:
    artifact = db_session.get(ChatArtifact, artifact_id)
    assert artifact is not None
    chat = db_session.get(ChatSession, artifact.chat_session_id)
    assert chat is not None
    return chat


def _task(
    db_session: Session,
    owner: User,
    page_id: UUID | None = None,
    *,
    due: bool = False,
) -> ScheduledTask:
    """A task of `owner`. No check of `page_id`: the task operations check
    it."""
    task = create_scheduled_task(
        db_session=db_session,
        user_id=owner.id,
        name="Daily digest",
        prompt="Refresh the report",
        rrule=_RRULE,
        timezone="UTC",
        editor_mode="advanced",
        page_id=page_id,
    )
    if due:
        task.next_run_at = task.created_at
    db_session.commit()
    return task


def _create(db_session: Session, owner: User, page_id: UUID | None) -> UUID:
    """A task that the create operation makes, with its checks."""
    return UUID(
        operations.create_task(
            db_session,
            owner,
            TaskCreate(
                name="Daily digest",
                prompt="Refresh the report",
                rrule=_RRULE,
                timezone="UTC",
                editor_mode="advanced",
                page_id=page_id,
            ),
        ).id
    )


def _page_run(
    db_session: Session,
    task: ScheduledTask,
    response_status: RunStatus,
    *,
    message: str = "",
) -> tuple[ScheduledTaskRun, ChatMessage]:
    """`_run_with_response` for a run that started while the task named the
    page that it names now, as the executor starts one."""
    run, response = _run_with_response(
        db_session, task, response_status, message=message
    )
    run.page_id = task.page_id
    db_session.commit()
    return run, response


def _publish(turn: MagicMock, expected_current_version: int = 1) -> ToolResult:
    return _call(
        PublishPageTool(turn),
        {
            "file": "report.html",
            "expected_current_version": expected_current_version,
        },
    )


def _refused(
    db_session: Session,
    attempt: Callable[[], object],
    error_code: OnyxErrorCode,
    detail: str,
) -> bool:
    """Whether the operation raised this error. Any other error fails."""
    try:
        attempt()
    except OnyxError as error:
        db_session.rollback()
        assert (error.error_code, error.detail) == (error_code, detail)
        return True
    return False


def _turn(owner: User, chat_session_id: UUID | None) -> MagicMock:
    """A sandbox turn of the chat whose VM holds each file that a call
    reads."""
    assert chat_session_id is not None
    turn = MagicMock(spec=SandboxTurn)
    turn.shell = SHELL_SHAPES[ToolFamily.OPENAI]
    turn.user_id = owner.id
    turn.chat_session_id = chat_session_id
    turn.start_call.return_value = HarnessSandboxRef(
        tenant_id="tenant", sandbox_id=uuid4(), session_id=chat_session_id
    )
    turn.sandbox.read_file.return_value = b"<h1>new</h1>"
    return turn


def _call(tool: SandboxTool, arguments: dict[str, JsonValue]) -> ToolResult:
    result = tool.run(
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


def _refusal(result: ToolResult) -> str:
    assert result.is_error
    return str(result.content)


def _versions(db_session: Session, artifact_id: UUID) -> list[int]:
    return list(
        db_session.scalars(
            select(ChatArtifactVersion.version)
            .where(ChatArtifactVersion.artifact_id == artifact_id)
            .order_by(ChatArtifactVersion.version)
        )
    )


def _notifications(db_session: Session, owner: User) -> list[Notification]:
    db_session.expire_all()
    return list(
        db_session.scalars(select(Notification).where(Notification.user_id == owner.id))
    )


def _runs(db_session: Session, task: ScheduledTask) -> list[ScheduledTaskRun]:
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(ScheduledTaskRun).where(ScheduledTaskRun.task_id == task.id)
        )
    )


def test_only_the_owner_of_a_hosted_page_can_edit_it(
    db_session: Session, owner: User, other: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = _page(db_session, owner)
    plain = _page(db_session, owner, "notes.html", hosted=False)
    in_deleted_chat = _page(db_session, owner, "old.html")
    _chat_of(db_session, in_deleted_chat).deleted = True
    shared = _page(db_session, other, "shared.html")
    set_page_user_share__no_commit(db_session, shared, owner.id, HostedPageRole.EDITOR)
    db_session.commit()

    assert user_can_edit_hosted_page(db_session, page, owner)
    assert not user_can_edit_hosted_page(db_session, page, other)
    assert not user_can_edit_hosted_page(db_session, plain, owner)
    assert not user_can_edit_hosted_page(db_session, in_deleted_chat, owner)
    assert not user_can_edit_hosted_page(db_session, uuid4(), owner)
    # A share gives no edit, also not the highest one.
    assert get_hosted_page_role(db_session, shared, owner) is HostedPageRole.EDITOR
    assert not user_can_edit_hosted_page(db_session, shared, owner)

    _set_hosted_pages(monkeypatch, False)
    assert not user_can_edit_hosted_page(db_session, page, owner)


def test_the_page_list_has_the_users_own_hosted_pages(
    db_session: Session,
    owner: User,
    other: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    older = _page(db_session, owner, "older.html")
    newer = _page(db_session, owner, "newer.html")
    _page(db_session, owner, "plain.html", hosted=False)
    shared = _page(db_session, other, "theirs.html")
    set_page_user_share__no_commit(db_session, shared, owner.id, HostedPageRole.EDITOR)
    db_session.commit()

    def listed(page_num: int, page_size: int) -> tuple[list[tuple[UUID, str]], int]:
        pages = list_own_hosted_pages(
            page_num=page_num, page_size=page_size, user=owner, db_session=db_session
        )
        names = [(page.artifact_id, page.name) for page in pages.items]
        return names, pages.total_items

    assert listed(0, 25) == ([(newer, "newer.html"), (older, "older.html")], 2)
    assert listed(0, 1) == ([(newer, "newer.html")], 2)
    assert listed(1, 1) == ([(older, "older.html")], 2)
    assert listed(2, 1) == ([], 2)

    _set_hosted_pages(monkeypatch, False)
    with pytest.raises(OnyxError) as error:
        listed(0, 25)
    assert error.value.error_code is OnyxErrorCode.FEATURE_DISABLED


def test_a_task_names_only_a_page_that_its_owner_can_edit(
    db_session: Session, owner: User, other: User
) -> None:
    mine = _page(db_session, owner)
    second = _page(db_session, owner, "second.html")
    theirs = _page(db_session, other)

    def page_after(task_id: UUID, update: TaskUpdate) -> TaskPage | None:
        return operations.update_task(db_session, owner, task_id, update).page

    for page_id in (theirs, uuid4()):
        assert _refused(
            db_session,
            lambda page_id=page_id: _create(db_session, owner, page_id),
            OnyxErrorCode.INVALID_INPUT,
            PAGE_NOT_FOUND_MESSAGE,
        )

    task_id = _create(db_session, owner, mine)
    named = TaskPage(artifact_id=mine, name="Report", available=True)
    assert operations.get_task(db_session, owner, task_id).page == named
    [listed] = operations.list_tasks(db_session, owner)
    assert listed.page == named

    # An update without the field keeps the page.
    assert page_after(task_id, TaskUpdate(name="Renamed")) == named
    changed = page_after(task_id, TaskUpdate(page_id=second))
    assert changed is not None and changed.artifact_id == second
    assert page_after(task_id, TaskUpdate(page_id=None)) is None
    assert _create(db_session, owner, None) != task_id


@pytest.mark.parametrize(
    "page_of", ["another user", "a share as editor", "a file", "nothing"]
)
def test_an_update_gives_a_task_no_page_that_its_owner_cannot_edit(
    db_session: Session, owner: User, other: User, page_of: str
) -> None:
    mine = _page(db_session, owner)
    task = _task(db_session, owner, mine)
    without = _task(db_session, owner)
    if page_of == "a file":
        refused_page = _page(db_session, owner, "notes.html", hosted=False)
    elif page_of == "nothing":
        refused_page = uuid4()
    else:
        refused_page = _page(db_session, other, "theirs.html")
    if page_of == "a share as editor":
        set_page_user_share__no_commit(
            db_session, refused_page, owner.id, HostedPageRole.EDITOR
        )
        db_session.commit()

    for task_id in (task.id, without.id):
        assert _refused(
            db_session,
            lambda task_id=task_id: operations.update_task(
                db_session,
                owner,
                task_id,
                TaskUpdate(name="Renamed", page_id=refused_page),
            ),
            OnyxErrorCode.INVALID_INPUT,
            PAGE_NOT_FOUND_MESSAGE,
        )

    # A refused update changes nothing.
    db_session.expire_all()
    assert (task.name, task.page_id) == ("Daily digest", mine)
    assert (without.name, without.page_id) == ("Daily digest", None)


def test_a_patch_changes_the_page_only_when_its_body_has_the_field(
    db_session: Session, owner: User
) -> None:
    page = _page(db_session, owner)
    task = _task(db_session, owner, page)

    def patch(body: dict[str, JsonValue]) -> TaskPage | None:
        return patch_task(
            task.id,
            ScheduledTaskPatch.model_validate(body),
            user=owner,
            db_session=db_session,
        ).page

    kept = patch({"name": "Renamed"})
    assert kept is not None and kept.artifact_id == page
    assert patch({"page_id": None}) is None
    named = patch({"page_id": str(page)})
    assert named is not None and named.artifact_id == page


def test_the_task_list_reads_the_pages_of_its_tasks_in_one_query(
    db_session: Session, owner: User
) -> None:
    first = _page(db_session, owner)
    second = _page(db_session, owner, "second.html")
    gone = _page(db_session, owner, "gone.html")
    by_task = {
        _task(db_session, owner, first).id: TaskPage(
            artifact_id=first, name="Report", available=True
        ),
        _task(db_session, owner, second).id: TaskPage(
            artifact_id=second, name="Report", available=True
        ),
        _task(db_session, owner, first).id: TaskPage(
            artifact_id=first, name="Report", available=True
        ),
        _task(db_session, owner, gone).id: TaskPage(
            artifact_id=gone, name=None, available=False
        ),
        _task(db_session, owner).id: None,
    }
    _stop_hosting(db_session, owner, gone)
    page_reads: list[str] = []

    def record(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if "hosted_page" in statement:
            page_reads.append(statement)

    event.listen(Engine, "before_cursor_execute", record)
    try:
        listed = operations.list_tasks(db_session, owner)
    finally:
        event.remove(Engine, "before_cursor_execute", record)

    assert {UUID(task.id): task.page for task in listed} == by_task
    assert len(page_reads) == 1


def test_a_run_publishes_a_version_of_its_page_and_of_no_other_page(
    db_session: Session, owner: User
) -> None:
    page = _page(db_session, owner)
    other_page = _page(db_session, owner, "other.html")
    plain = _page(db_session, owner, "notes.html", hosted=False)
    task = _task(db_session, owner, page)
    run, _ = _page_run(db_session, task, RunStatus.RUNNING)
    turn = _turn(owner, run.chat_session_id)

    published = _call(
        PublishPageTool(turn),
        {
            "file": "out/report.html",
            "expected_current_version": 1,
            "version_reason": "Daily refresh",
        },
    )

    assert not published.is_error, published.content
    assert isinstance(published.details, PublishedFiles)
    [file] = published.details.files
    assert (file.artifact_id, file.version, file.name, file.title) == (
        page,
        2,
        "report.html",
        "Report",
    )
    assert _versions(db_session, page) == [1, 2]
    db_session.refresh(run)
    assert run.published_page_version == 2
    # A page has its own size limit, below a published file's.
    assert turn.sandbox.read_file.call_args.kwargs == {
        "max_bytes": HOSTED_PAGE_MAX_BYTES
    }

    # A publish that names an old version keeps nothing.
    assert _refusal(_publish(turn)).startswith(
        "The page is at version 2, not the one you named; nothing changed."
    )
    # A publish must name the version that it was built from.
    assert "expected_current_version" in _refusal(
        _call(PublishPageTool(turn), {"file": "out/report.html"})
    )
    # Another type of file is not a version of the page.
    assert "is not a file of the type of report.html" in _refusal(
        _call(
            PublishPageTool(turn),
            {"file": "out/report.csv", "expected_current_version": 2},
        )
    )

    # The tools over the user's files add no version to a hosted page here,
    # also not to the run's own page.
    for target in (other_page, page):
        replaced = _call(
            LibraryReplaceLibraryFileTool(turn),
            {"library_file_id": str(target), "file": "out/report.html"},
        )
        assert _refusal(replaced) == PAGE_RUN_ERROR
    restored = _call(
        LibraryManageLibraryTool(turn),
        {
            "operations": [
                {
                    "operation": "restore_version",
                    "library_file_id": str(other_page),
                    "version_number": 1,
                }
            ]
        },
    )
    assert _refusal(restored) == PAGE_RUN_ERROR
    # The artifact tool of Claude models runs the same operations.
    replaced = _call(
        ArtifactTool(turn),
        {"file_path": "out/report.html", "url": artifact_url(other_page, 1)},
    )
    assert _refusal(replaced) == PAGE_RUN_ERROR
    assert _versions(db_session, other_page) == [1]
    assert _versions(db_session, page) == [1, 2]

    # A file that is not a page keeps its replace.
    replaced = _call(
        LibraryReplaceLibraryFileTool(turn),
        {"library_file_id": str(plain), "file": "out/notes.html"},
    )
    assert not replaced.is_error, replaced.content
    assert _versions(db_session, plain) == [1, 2]


def test_a_run_publishes_nothing_to_a_page_that_its_owner_cannot_edit(
    db_session: Session,
    owner: User,
    other: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    theirs = _page(db_session, other)
    set_page_user_share__no_commit(db_session, theirs, owner.id, HostedPageRole.EDITOR)
    db_session.commit()
    mine = _page(db_session, owner)
    of_their_page, _ = _page_run(
        db_session, _task(db_session, owner, theirs), RunStatus.RUNNING
    )
    run, _ = _page_run(db_session, _task(db_session, owner, mine), RunStatus.RUNNING)
    their_turn = _turn(owner, of_their_page.chat_session_id)
    turn = _turn(owner, run.chat_session_id)

    # A share as editor does not let a run publish.
    assert _refusal(_publish(their_turn)) == PAGE_GONE_ERROR
    assert _versions(db_session, theirs) == [1]

    stop_hosting_chat_artifact(mine, user=owner, db_session=db_session)
    assert _refusal(_publish(turn)) == PAGE_GONE_ERROR

    host_chat_artifact_as_page(mine, user=owner, db_session=db_session)
    _set_hosted_pages(monkeypatch, False)
    assert _refusal(_publish(turn)) == "Hosted pages are turned off."

    # No refusal read a file of the VM.
    their_turn.start_call.assert_not_called()
    turn.start_call.assert_not_called()
    assert _versions(db_session, mine) == [1]
    db_session.refresh(run)
    assert run.published_page_version is None


def test_a_run_publishes_nothing_once_its_automation_names_another_page(
    db_session: Session, owner: User
) -> None:
    page = _page(db_session, owner)
    second = _page(db_session, owner, "second.html")
    task = _task(db_session, owner, page)
    run, _ = _page_run(db_session, task, RunStatus.COMPLETE, message="Done.")
    assert run.chat_session_id is not None
    turn = _turn(owner, run.chat_session_id)

    def name_page(page_id: UUID | None) -> None:
        operations.update_task(db_session, owner, task.id, TaskUpdate(page_id=page_id))

    # The owner changes the page while the run works on the first one.
    name_page(second)
    assert _refusal(_publish(turn)) == PAGE_CHANGED_ERROR
    # The agent of the run still reads which page the run started for.
    context = _page_context(run.chat_session_id)
    assert context is not None and str(page) in context

    db_session.refresh(run)
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    assert (run.status, run.error_class) == (
        ScheduledTaskRunStatus.FAILED,
        ScheduledTaskErrorClass.PAGE_NOT_UPDATED,
    )

    # A later turn in the chat of the finished run is refused too, also when
    # the task names no page.
    assert _refusal(_publish(turn)) == PAGE_CHANGED_ERROR
    name_page(None)
    assert _refusal(_publish(turn)) == PAGE_CHANGED_ERROR
    turn.start_call.assert_not_called()
    assert (_versions(db_session, page), _versions(db_session, second)) == ([1], [1])

    # With its own page again, the chat publishes to that page.
    name_page(page)
    assert not _publish(turn).is_error
    assert (_versions(db_session, page), _versions(db_session, second)) == (
        [1, 2],
        [1],
    )


def test_a_run_that_started_before_its_automation_named_a_page_is_no_page_run(
    db_session: Session, owner: User
) -> None:
    page = _page(db_session, owner)
    task = _task(db_session, owner)
    run, _ = _run_with_response(
        db_session, task, RunStatus.COMPLETE, message="Here is your digest."
    )
    operations.update_task(db_session, owner, task.id, TaskUpdate(page_id=page))
    assert run.chat_session_id is not None
    turn = _turn(owner, run.chat_session_id)

    assert _refusal(_publish(turn)) == NO_PAGE_ERROR
    turn.start_call.assert_not_called()
    assert _page_context(run.chat_session_id) is None
    # Its chat is a chat as any other: the replace of a page's file stays.
    replaced = _call(
        LibraryReplaceLibraryFileTool(turn),
        {"library_file_id": str(page), "file": "report.html"},
    )
    assert not replaced.is_error, replaced.content

    # It had no page to update, so its finished response is a success.
    db_session.refresh(run)
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    assert (run.status, run.error_class, run.summary) == (
        ScheduledTaskRunStatus.SUCCEEDED,
        None,
        "Here is your digest.",
    )


def test_a_chat_that_is_not_a_run_of_a_page_task_keeps_the_replace(
    db_session: Session, owner: User
) -> None:
    page = _page(db_session, owner)
    run, _ = _run_with_response(db_session, _task(db_session, owner), RunStatus.RUNNING)

    for chat_session_id in (run.chat_session_id, _chat(db_session, owner).id):
        turn = _turn(owner, chat_session_id)
        assert _refusal(_publish(turn)) == NO_PAGE_ERROR
        turn.start_call.assert_not_called()
        replaced = _call(
            LibraryReplaceLibraryFileTool(turn),
            {"library_file_id": str(page), "file": "report.html"},
        )
        assert not replaced.is_error, replaced.content

    assert _versions(db_session, page) == [1, 2, 3]


@pytest.mark.parametrize("response_status", [RunStatus.COMPLETE, RunStatus.LIMIT])
def test_a_run_of_a_page_task_succeeds_only_when_it_published_the_page(
    db_session: Session, owner: User, response_status: RunStatus
) -> None:
    task = _task(db_session, owner, _page(db_session, owner))

    unchanged, _ = _page_run(
        db_session, task, response_status, message="Nothing new today."
    )
    sync_chat_run__no_commit(db_session, unchanged)
    db_session.commit()

    assert (unchanged.status, unchanged.error_class, unchanged.summary) == (
        ScheduledTaskRunStatus.FAILED,
        ScheduledTaskErrorClass.PAGE_NOT_UPDATED,
        None,
    )
    assert [note.notif_type for note in _notifications(db_session, owner)] == [
        NotificationType.SCHEDULED_TASK_FAILED
    ]

    changed, _ = _page_run(
        db_session, task, response_status, message="The report has today's data."
    )
    assert changed.chat_session_id is not None
    record_page_publish__no_commit(db_session, changed.chat_session_id, 2)
    sync_chat_run__no_commit(db_session, changed)
    db_session.commit()

    assert (changed.status, changed.error_class, changed.summary) == (
        ScheduledTaskRunStatus.SUCCEEDED,
        ScheduledTaskErrorClass.STEP_LIMIT
        if response_status is RunStatus.LIMIT
        else None,
        "The report has today's data.",
    )
    [listed] = operations.list_tasks(db_session, owner)
    assert listed.last_run is not None
    assert (listed.last_run.id, listed.last_run.published_page_version) == (
        str(changed.id),
        2,
    )


def test_a_run_of_a_page_task_that_waits_shows_as_waiting_and_one_that_needs_a_sign_in_fails(
    db_session: Session, owner: User
) -> None:
    task = _task(db_session, owner, _page(db_session, owner))

    waiting, _ = _page_run(db_session, task, RunStatus.SUSPENDED)
    sync_chat_run__no_commit(db_session, waiting)
    db_session.commit()
    assert (waiting.status, waiting.error_class) == (
        ScheduledTaskRunStatus.AWAITING_APPROVAL,
        None,
    )

    needs_sign_in, response = _page_run(db_session, task, RunStatus.COMPLETE)
    _connect_card(db_session, response)
    db_session.commit()
    with patch("onyx.db.scheduled_task.signed_in", return_value=False):
        sync_chat_run__no_commit(db_session, needs_sign_in)
    db_session.commit()
    assert (needs_sign_in.status, needs_sign_in.error_class) == (
        ScheduledTaskRunStatus.FAILED,
        ScheduledTaskErrorClass.NEEDS_INTEGRATION,
    )


def _stop_hosting(db_session: Session, owner: User, page: UUID) -> None:
    stop_hosting_chat_artifact(page, user=owner, db_session=db_session)


def _delete_the_file(db_session: Session, owner: User, page: UUID) -> None:  # noqa: ARG001
    """What the agent's delete of a published file runs, after the owner
    approves it."""
    [result] = artifact_operations.manage(
        owner.id,
        CancellationSignal(),
        ManageLibraryArguments(
            operations=[
                DeleteOperation(
                    operation="delete", target=LibraryFileTarget(library_file_id=page)
                )
            ]
        ),
        conflict_message=str,
    ).results
    assert result.ok


def _let_retention_delete(db_session: Session, owner: User, page: UUID) -> None:  # noqa: ARG001
    _set_page_times(db_session, page, unused_days=83, warned_days_ago=None)
    _run_page_retention()
    _set_page_times(db_session, page, unused_days=91, warned_days_ago=8)
    _run_page_retention()


def _delete_as_admin(db_session: Session, owner: User, page: UUID) -> None:  # noqa: ARG001
    delete_hosted_page_as_admin(page, user=owner)


def _delete_the_chat(db_session: Session, owner: User, page: UUID) -> None:
    delete_chat_session(
        owner.id, _chat_of(db_session, page).id, db_session, hard_delete=False
    )
    db_session.commit()


def _hard_delete_the_chat(db_session: Session, owner: User, page: UUID) -> None:
    delete_chat_session(
        owner.id, _chat_of(db_session, page).id, db_session, hard_delete=True
    )
    db_session.commit()


@pytest.mark.parametrize(
    "remove_page",
    [
        _stop_hosting,
        _delete_the_file,
        _let_retention_delete,
        _delete_as_admin,
        _delete_the_chat,
        _hard_delete_the_chat,
    ],
)
def test_an_automation_pauses_and_cannot_run_while_its_page_is_gone(
    db_session: Session,
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
    remove_page: Callable[[Session, User, UUID], None],
) -> None:
    _use_settings(monkeypatch)
    page = _page(db_session, owner)
    task = _task(db_session, owner, page, due=True)

    remove_page(db_session, owner, page)
    db_session.expire_all()
    assert not user_can_edit_hosted_page(db_session, page, owner)

    def refused(attempt: Callable[[], object]) -> bool:
        return _refused(
            db_session, attempt, OnyxErrorCode.INVALID_INPUT, PAGE_GONE_MESSAGE
        )

    def run_now() -> object:
        return operations.run_task_now(db_session, owner, task.id)

    def resume() -> object:
        return operations.update_task(
            db_session, owner, task.id, TaskUpdate(status=ScheduledTaskStatus.ACTIVE)
        )

    # At once, before the dispatcher's next tick.
    assert refused(run_now) and refused(resume)

    _dispatch_with_fake_broker()

    # The due fire did not run, and the owner is told one time.
    assert _runs(db_session, task) == []
    assert (task.status, task.next_run_at) == (ScheduledTaskStatus.PAUSED, None)
    _dispatch_with_fake_broker()
    [paused] = [
        note
        for note in _notifications(db_session, owner)
        if note.notif_type == NotificationType.SCHEDULED_TASK_PAUSED
    ]
    assert paused.title == 'Automation "Daily digest" is paused: its page is gone'
    assert (paused.additional_data or {})["link"] == f"/app/automations/{task.id}"
    view = operations.get_task(db_session, owner, task.id)
    assert (view.status, view.page) == (
        ScheduledTaskStatus.PAUSED,
        TaskPage(artifact_id=page, name=None, available=False),
    )
    assert refused(run_now) and refused(resume)

    # Without the page, the automation resumes.
    resumed = operations.update_task(
        db_session,
        owner,
        task.id,
        TaskUpdate(page_id=None, status=ScheduledTaskStatus.ACTIVE),
    )
    assert (resumed.status, resumed.page) == (ScheduledTaskStatus.ACTIVE, None)


def test_an_automation_resumes_when_its_page_is_hosted_again(
    db_session: Session, owner: User
) -> None:
    page = _page(db_session, owner)
    task = _task(db_session, owner, page)
    _stop_hosting(db_session, owner, page)
    assert pause_tasks_whose_page_is_gone__no_commit(db_session) == [task.id]
    db_session.commit()

    host_chat_artifact_as_page(page, user=owner, db_session=db_session)
    # A page that is back does not resume the automation by itself.
    assert pause_tasks_whose_page_is_gone__no_commit(db_session) == []
    db_session.refresh(task)
    assert task.status == ScheduledTaskStatus.PAUSED

    resumed = operations.update_task(
        db_session, owner, task.id, TaskUpdate(status=ScheduledTaskStatus.ACTIVE)
    )
    assert resumed.status == ScheduledTaskStatus.ACTIVE
    assert resumed.page == TaskPage(artifact_id=page, name="Report", available=True)


def test_the_sweep_leaves_a_task_that_another_transaction_holds(
    db_session: Session, owner: User
) -> None:
    """A save of the task holds its row while it changes the page. The sweep
    does not wait for it and does not pause the task from what it read
    before: it takes the task at its next call, as the task is then."""
    page = _page(db_session, owner)
    second = _page(db_session, owner, "second.html")
    healthy = _task(db_session, owner, page)
    stays_gone = _task(db_session, owner, page)
    _stop_hosting(db_session, owner, page)

    with get_session_with_current_tenant() as saving:
        for task in (healthy, stays_gone):
            held = operations.get_scheduled_task(
                db_session=saving, task_id=task.id, user_id=owner.id, lock=True
            )
            if task is healthy:
                held.page_id = second
        # A sweep that waited for the rows would end here, on the timeout.
        db_session.execute(text("SET LOCAL lock_timeout = '2s'"))
        try:
            assert pause_tasks_whose_page_is_gone__no_commit(db_session) == []
        except OperationalError:
            pytest.fail("The sweep waited for a task that a save holds")
        db_session.commit()
        saving.commit()

    assert pause_tasks_whose_page_is_gone__no_commit(db_session) == [stays_gone.id]
    db_session.commit()
    db_session.refresh(healthy)
    assert (healthy.status, healthy.page_id) == (ScheduledTaskStatus.ACTIVE, second)


@pytest.mark.parametrize(
    "trigger_source",
    [ScheduledTaskTriggerSource.SCHEDULED, ScheduledTaskTriggerSource.MANUAL_RUN_NOW],
)
def test_a_queued_run_does_not_start_once_its_page_is_gone(
    db_session: Session, owner: User, trigger_source: ScheduledTaskTriggerSource
) -> None:
    page = _page(db_session, owner)
    task = _task(db_session, owner, page)
    run = insert_run(
        db_session=db_session, task_id=task.id, trigger_source=trigger_source
    )
    db_session.commit()
    _stop_hosting(db_session, owner, page)

    assert _start_run(run.id) is None

    db_session.expire_all()
    assert (run.status, run.error_class, run.error_detail, run.chat_session_id) == (
        ScheduledTaskRunStatus.CANCELLED,
        ScheduledTaskErrorClass.PAGE_GONE,
        PAGE_GONE_DETAIL,
        None,
    )
    assert task.status == ScheduledTaskStatus.PAUSED
    assert [note.notif_type for note in _notifications(db_session, owner)] == [
        NotificationType.SCHEDULED_TASK_PAUSED
    ]


def test_a_run_of_a_page_task_starts_with_its_page_and_tells_its_agent_the_page(
    db_session: Session, owner: User
) -> None:
    page = _page(db_session, owner)
    task = _task(db_session, owner, page)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    db_session.commit()
    assert run.page_id is None

    started = _start_run(run.id)

    assert started is not None
    db_session.refresh(run)
    assert run.page_id == page
    context = _page_context(started[1])
    assert context is not None
    assert f'"Report" (library file {page}, now at version 1)' in context


def test_a_fire_of_a_page_task_is_skipped_and_the_task_stays_active_while_hosted_pages_are_off(
    db_session: Session, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = _page(db_session, owner)
    gone = _page(db_session, owner, "gone.html")
    task = _task(db_session, owner, page, due=True)
    of_gone_page = _task(db_session, owner, gone)
    without_page = _task(db_session, owner, due=True)
    due_at = task.next_run_at
    _stop_hosting(db_session, owner, gone)
    waiting = insert_run(
        db_session=db_session,
        task_id=of_gone_page.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()
    _set_hosted_pages(monkeypatch, False)

    def sent_tasks() -> set[UUID]:
        sent = _dispatch_with_fake_broker()
        run_ids = [UUID(message["kwargs"]["run_id"]) for message in sent]
        db_session.expire_all()
        return set(
            db_session.scalars(
                select(ScheduledTaskRun.task_id).where(ScheduledTaskRun.id.in_(run_ids))
            )
        )

    # Only the task without a page fires.
    assert sent_tasks() == {without_page.id}
    [skipped] = _runs(db_session, task)
    assert (
        skipped.status,
        skipped.skip_reason,
        skipped.error_class,
        skipped.chat_session_id,
    ) == (
        ScheduledTaskRunStatus.SKIPPED,
        ScheduledTaskSkipReason.HOSTED_PAGES_OFF,
        None,
        None,
    )
    # The task keeps its schedule, and a gone page pauses nothing meanwhile.
    assert task.status == ScheduledTaskStatus.ACTIVE
    assert task.next_run_at is not None and due_at is not None
    assert task.next_run_at > due_at
    assert of_gone_page.status == ScheduledTaskStatus.ACTIVE

    # A run that waited in the queue does not start.
    assert _start_run(waiting.id) is None
    db_session.expire_all()
    assert (waiting.status, waiting.skip_reason, waiting.chat_session_id) == (
        ScheduledTaskRunStatus.SKIPPED,
        ScheduledTaskSkipReason.HOSTED_PAGES_OFF,
        None,
    )
    assert of_gone_page.status == ScheduledTaskStatus.ACTIVE
    assert _notifications(db_session, owner) == []

    # With hosted pages on again, the task fires at its next time, and the
    # task whose page is gone pauses.
    _set_hosted_pages(monkeypatch, True)
    task.next_run_at = due_at
    db_session.commit()
    assert sent_tasks() == {task.id}
    assert task.status == ScheduledTaskStatus.ACTIVE
    assert of_gone_page.status == ScheduledTaskStatus.PAUSED
    assert [note.notif_type for note in _notifications(db_session, owner)] == [
        NotificationType.SCHEDULED_TASK_PAUSED
    ]


def test_run_once_and_resume_are_refused_while_hosted_pages_are_off(
    db_session: Session, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(operations, "send_scheduled_run", lambda *_args: True)
    page = _page(db_session, owner)
    task = _task(db_session, owner, page)
    without_page = _task(db_session, owner)

    def update(task_id: UUID, **fields: str | ScheduledTaskStatus) -> TaskPage | None:
        return operations.update_task(
            db_session, owner, task_id, TaskUpdate.model_validate(fields)
        ).page

    def run_now(task_id: UUID) -> ScheduledTaskRunStatus:
        return operations.run_task_now(db_session, owner, task_id).status

    update(task.id, status=ScheduledTaskStatus.PAUSED)
    update(without_page.id, status=ScheduledTaskStatus.PAUSED)
    _set_hosted_pages(monkeypatch, False)

    for attempt in (
        lambda: run_now(task.id),
        lambda: update(task.id, status=ScheduledTaskStatus.ACTIVE),
    ):
        assert _refused(
            db_session, attempt, OnyxErrorCode.FEATURE_DISABLED, PAGES_OFF_MESSAGE
        )
    assert _runs(db_session, task) == []
    assert task.status == ScheduledTaskStatus.PAUSED
    # An edit that starts no run stays, and the page is not gone.
    assert update(task.id, name="Renamed") == TaskPage(
        artifact_id=page, name="Report", available=True
    )
    # A task without a page runs and resumes as before.
    update(without_page.id, status=ScheduledTaskStatus.ACTIVE)
    assert run_now(without_page.id) == ScheduledTaskRunStatus.QUEUED

    _set_hosted_pages(monkeypatch, True)
    update(task.id, status=ScheduledTaskStatus.ACTIVE)
    assert run_now(task.id) == ScheduledTaskRunStatus.QUEUED
    db_session.refresh(task)
    assert task.status == ScheduledTaskStatus.ACTIVE


def test_a_task_gets_no_page_while_hosted_pages_are_off(
    db_session: Session, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = _page(db_session, owner)
    second = _page(db_session, owner, "second.html")
    with_page = _task(db_session, owner, page)
    without_page = _task(db_session, owner)
    _set_hosted_pages(monkeypatch, False)

    def name_page(task: ScheduledTask, page_id: UUID | None) -> TaskPage | None:
        return operations.update_task(
            db_session, owner, task.id, TaskUpdate(page_id=page_id)
        ).page

    for attempt in (
        lambda: _create(db_session, owner, page),
        lambda: name_page(without_page, page),
        lambda: name_page(with_page, second),
    ):
        assert _refused(
            db_session,
            attempt,
            OnyxErrorCode.FEATURE_DISABLED,
            "Hosted pages are turned off.",
        )
    db_session.expire_all()
    assert (with_page.page_id, without_page.page_id) == (page, None)

    # A save that names the same page, or no page, stays.
    kept = name_page(with_page, page)
    assert kept is not None and kept.artifact_id == page
    assert name_page(with_page, None) is None
    _create(db_session, owner, None)


def test_an_automation_without_a_page_runs_as_before(
    db_session: Session, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosted = _page(db_session, owner)
    with_page = _task(db_session, owner, hosted)
    task = _task(db_session, owner, due=True)
    assert operations.get_task(db_session, owner, task.id).page is None

    # No task pauses: one has no page, and the other's page is there.
    sent = _dispatch_with_fake_broker()
    [fire] = _runs(db_session, task)
    assert str(fire.id) in [message["kwargs"]["run_id"] for message in sent]
    assert (task.status, with_page.status) == (
        ScheduledTaskStatus.ACTIVE,
        ScheduledTaskStatus.ACTIVE,
    )
    assert _notifications(db_session, owner) == []

    started = _start_run(fire.id)
    assert started is not None
    assert _page_context(started[1]) is None
    db_session.refresh(fire)
    assert fire.page_id is None

    # A finished response is a success, with no page to update.
    finished, _ = _run_with_response(
        db_session, task, RunStatus.COMPLETE, message="Here is your digest."
    )
    sync_chat_run__no_commit(db_session, finished)
    db_session.commit()
    assert (finished.status, finished.summary, finished.published_page_version) == (
        ScheduledTaskRunStatus.SUCCEEDED,
        "Here is your digest.",
        None,
    )

    # It pauses and resumes, and a paused one runs by hand.
    monkeypatch.setattr(operations, "send_scheduled_run", lambda *_args: True)
    by_hand = _task(db_session, owner)
    for status in (
        ScheduledTaskStatus.PAUSED,
        ScheduledTaskStatus.ACTIVE,
        ScheduledTaskStatus.PAUSED,
    ):
        updated = operations.update_task(
            db_session, owner, by_hand.id, TaskUpdate(status=status)
        )
        assert updated.status == status
    assert (
        operations.run_task_now(db_session, owner, by_hand.id).status
        == ScheduledTaskRunStatus.QUEUED
    )


def _read_data(turn: MagicMock, page: UUID) -> ToolResult:
    return _call(
        ReadPageDataTool(turn), {"library_file_id": str(page), "name": "metrics"}
    )


def _write_data(turn: MagicMock, page: UUID, revision: int | None = None) -> ToolResult:
    return _call(
        WritePageDataTool(turn),
        {
            "library_file_id": str(page),
            "name": "metrics",
            "value": {"open": 4},
            "revision": revision,
        },
    )


def _saved_names(db_session: Session, page: UUID) -> list[str]:
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(HostedPageData.name).where(HostedPageData.artifact_id == page)
        )
    )


def _ended(
    db_session: Session, run: ScheduledTaskRun
) -> tuple[ScheduledTaskRunStatus, str | None]:
    """The run's status and error class once its finished response counts."""
    db_session.refresh(run)
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    return run.status, run.error_class


def test_the_chat_of_a_page_run_gets_the_saved_data_tools_and_not_the_host_tool() -> (
    None
):
    turn = MagicMock(spec=SandboxTurn)
    turn.shell = SHELL_SHAPES[ToolFamily.OPENAI]

    def offered(*, host: bool, publish: bool) -> set[type[SandboxTool]]:
        return {
            type(tool)
            for build in (build_page_tools, build_page_data_tools)
            for tool in build(turn, host=host, publish=publish)
        }

    data_tools = {ReadPageDataTool, WritePageDataTool}
    assert offered(host=False, publish=True) == {PublishPageTool} | data_tools
    assert offered(host=True, publish=False) == {HostPageTool} | data_tools
    # Hosted pages are off, or the turn has no sandbox tools.
    assert offered(host=False, publish=False) == set()


def test_a_saved_data_write_makes_a_page_run_a_success(
    db_session: Session, owner: User
) -> None:
    page = _page(db_session, owner)
    task = _task(db_session, owner, page)
    run, _ = _page_run(db_session, task, RunStatus.COMPLETE, message="Refreshed.")
    turn = _turn(owner, run.chat_session_id)

    written = _write_data(turn, page)

    assert not written.is_error, written.content
    assert _saved_names(db_session, page) == ["metrics"]
    assert _ended(db_session, run) == (ScheduledTaskRunStatus.SUCCEEDED, None)
    assert run.published_page_version is None
    [listed] = operations.list_tasks(db_session, owner)
    assert listed.last_run is not None
    assert listed.last_run.page_data_revision == run.page_data_revision
    assert run.page_data_revision is not None
    assert _versions(db_session, page) == [1]


def test_a_page_run_that_only_reads_the_saved_data_did_not_update_the_page(
    db_session: Session, owner: User
) -> None:
    page = _page(db_session, owner)
    task = _task(db_session, owner, page)
    earlier, _ = _page_run(db_session, task, RunStatus.COMPLETE)
    assert not _write_data(_turn(owner, earlier.chat_session_id), page).is_error
    run, _ = _page_run(db_session, task, RunStatus.COMPLETE, message="No news.")
    turn = _turn(owner, run.chat_session_id)

    assert not _read_data(turn, page).is_error
    # A write that names no revision is stale now, and lands nothing.
    assert _write_data(turn, page).is_error

    assert _ended(db_session, run) == (
        ScheduledTaskRunStatus.FAILED,
        ScheduledTaskErrorClass.PAGE_NOT_UPDATED,
    )
    assert run.page_data_revision is None


def test_a_page_run_uses_the_saved_data_of_its_page_and_of_no_other_page(
    db_session: Session, owner: User
) -> None:
    page = _page(db_session, owner)
    other_page = _page(db_session, owner, "other.html")
    task = _task(db_session, owner, page)
    run, _ = _page_run(db_session, task, RunStatus.COMPLETE, message="Done.")
    turn = _turn(owner, run.chat_session_id)

    for refused in (_read_data(turn, other_page), _write_data(turn, other_page)):
        assert _refusal(refused) == OTHER_PAGE_ERROR
    assert _saved_names(db_session, other_page) == []

    # The owner takes the page out of the automation while the run works.
    operations.update_task(db_session, owner, task.id, TaskUpdate(page_id=other_page))
    for refused in (_read_data(turn, page), _write_data(turn, page)):
        assert _refusal(refused) == DATA_PAGE_CHANGED_ERROR
    assert _refusal(_write_data(turn, other_page)) == OTHER_PAGE_ERROR
    assert (_saved_names(db_session, page), _saved_names(db_session, other_page)) == (
        [],
        [],
    )
    assert _ended(db_session, run) == (
        ScheduledTaskRunStatus.FAILED,
        ScheduledTaskErrorClass.PAGE_NOT_UPDATED,
    )

    # A chat that is no page run writes the data of each page of its user,
    # and that is no update by a run.
    assert not _write_data(_turn(owner, _chat(db_session, owner).id), page).is_error
    plain_run, _ = _run_with_response(
        db_session, _task(db_session, owner), RunStatus.RUNNING
    )
    entry = _read_data(_turn(owner, plain_run.chat_session_id), page)
    revision = json.loads(str(entry.content))["revision"]
    written = _write_data(_turn(owner, plain_run.chat_session_id), page, revision)
    assert not written.is_error, written.content
    for no_update in (run, plain_run):
        db_session.refresh(no_update)
        assert no_update.page_data_revision is None


def test_a_page_run_gets_no_saved_data_of_a_page_that_its_owner_cannot_edit(
    db_session: Session, owner: User, other: User
) -> None:
    theirs = _page(db_session, other)
    set_page_user_share__no_commit(db_session, theirs, owner.id, HostedPageRole.EDITOR)
    db_session.commit()
    mine = _page(db_session, owner)
    of_their_page, _ = _page_run(
        db_session, _task(db_session, owner, theirs), RunStatus.COMPLETE
    )
    run, _ = _page_run(db_session, _task(db_session, owner, mine), RunStatus.COMPLETE)
    their_turn = _turn(owner, of_their_page.chat_session_id)
    turn = _turn(owner, run.chat_session_id)
    stop_hosting_chat_artifact(mine, user=owner, db_session=db_session)

    # A share as editor does not let a run read or write, and a page whose
    # hosting stopped has no data.
    for refused in (
        _read_data(their_turn, theirs),
        _write_data(their_turn, theirs),
        _read_data(turn, mine),
        _write_data(turn, mine),
    ):
        assert _refusal(refused) == "Page not found"
    assert _saved_names(db_session, theirs) == []
    for ended in (of_their_page, run):
        assert _ended(db_session, ended) == (
            ScheduledTaskRunStatus.FAILED,
            ScheduledTaskErrorClass.PAGE_NOT_UPDATED,
        )
        assert ended.page_data_revision is None


def test_a_write_in_the_chat_of_a_finished_page_run_does_not_change_the_run(
    db_session: Session, owner: User
) -> None:
    """The owner can go on in the chat of a run that ended. A write there
    lands, and the run keeps what it ended with."""
    page = _page(db_session, owner)
    task = _task(db_session, owner, page)
    failed, _ = _page_run(db_session, task, RunStatus.COMPLETE)
    assert _ended(db_session, failed)[0] is ScheduledTaskRunStatus.FAILED
    succeeded, _ = _page_run(db_session, task, RunStatus.COMPLETE)
    in_the_run = _turn(owner, succeeded.chat_session_id)
    assert not _write_data(in_the_run, page).is_error
    assert _ended(db_session, succeeded)[0] is ScheduledTaskRunStatus.SUCCEEDED
    ended_with = succeeded.page_data_revision
    assert ended_with is not None

    for turn in (_turn(owner, failed.chat_session_id), in_the_run):
        revision = json.loads(str(_read_data(turn, page).content))["revision"]
        written = _write_data(turn, page, revision)
        assert not written.is_error, written.content
        assert json.loads(str(written.content))["revision"] > ended_with

    for run in (failed, succeeded):
        db_session.refresh(run)
    assert (failed.page_data_revision, succeeded.page_data_revision) == (
        None,
        ended_with,
    )
