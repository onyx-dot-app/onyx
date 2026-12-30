"""An editor of a hosted page publishes versions of it from their own chat.
The version joins the owner's file, goes live at once and names its
publisher. Everything else stays the owner's."""

from collections.abc import Callable, Generator
from uuid import UUID, uuid4

import pytest
from fastapi import Response
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ee.onyx.db import hosted_page as ee_hosted_page
from onyx.access.access import user_can_access_chat_file
from onyx.agents.models import RunStatus
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db import hosted_page
from onyx.db.chat import delete_chat_session, save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    HostedPageRole,
    HostedPageShareRole,
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.hosted_page import (
    HOSTED_PAGE_MAX_BYTES,
    remove_page_user_share__no_commit,
    set_page_user_share__no_commit,
    user_can_edit_hosted_page,
)
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    HostedPage,
    HostedPage__UserGroup,
    Notification,
    ScheduledTask,
    User,
    User__UserGroup,
    UserGroup,
)
from onyx.db.scheduled_task import (
    insert_run,
    page_is_gone,
    pause_tasks_whose_page_is_gone__no_commit,
)
from onyx.db.users import delete_user_from_db
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.scheduled_tasks import operations
from onyx.scheduled_tasks.executor import PAGE_NOT_EDITABLE_DETAIL, _start_run
from onyx.scheduled_tasks.operations import PAGE_GONE_MESSAGE
from onyx.server.query_and_chat.chat_backend import (
    get_chat_artifact,
    get_hosted_page,
    get_hosted_page_state,
    list_editable_hosted_pages,
    list_hosted_page_shares,
    remove_hosted_page_user_share,
    share_hosted_page_with_user,
    stop_hosting_chat_artifact,
)
from onyx.server.query_and_chat.models import HostedPageShareRequest, HostedPageView
from onyx.server.settings.models import Tier
from onyx.tools.models import ToolCallException
from onyx.tools.tool_implementations.sandbox import artifact_operations, page_tools
from onyx.tools.tool_implementations.sandbox.artifact_operations import PAGE_GONE_ERROR
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactById,
    DeleteOperation,
    LibraryFileTarget,
    ManageLibraryArguments,
    ManageOperation,
    PublishedFiles,
    PublishedPageVersion,
    RestoreVersionOperation,
)
from onyx.tools.tool_implementations.sandbox.page_tools import (
    CopyPageTool,
    PublishPageTool,
    PublishPageVersionTool,
    build_page_tools,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    LibraryCreateLibraryFileTool,
    LibraryReplaceLibraryFileTool,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.hosted_page_helpers import (
    _call,
    _chat,
    _chat_of,
    _create,
    _page,
    _page_run,
    _refusal,
    _refused,
    _set_hosted_pages,
    _turn,
    _versions,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


@pytest.fixture(autouse=True)
def hosted_pages_on(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_hosted_pages(monkeypatch, True)


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_editors_owner")


@pytest.fixture
def editor(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_editors_editor")


@pytest.fixture(autouse=True)
def cleanup(
    db_session: Session, owner: User, editor: User
) -> Generator[None, None, None]:
    try:
        yield
    finally:
        db_session.rollback()
        users = [owner.id, editor.id]
        db_session.execute(
            delete(ScheduledTask).where(ScheduledTask.user_id.in_(users))
        )
        db_session.execute(delete(Notification).where(Notification.user_id.in_(users)))
        db_session.commit()


def _share(
    db_session: Session,
    page: UUID,
    user: User,
    role: HostedPageShareRole = HostedPageRole.EDITOR,
) -> None:
    set_page_user_share__no_commit(db_session, page, user.id, role)
    db_session.commit()


def _publish(
    db_session: Session,
    user: User,
    page: UUID,
    expected_current_version: int = 1,
    *,
    chat_session_id: UUID | None = None,
) -> ToolResult:
    """A publish to the page from a chat of the user, by default a new one."""
    turn = _turn(user, chat_session_id or _chat(db_session, user).id)
    return _call(
        PublishPageVersionTool(turn),
        {
            "page_id": str(page),
            "file": "out/report.html",
            "expected_current_version": expected_current_version,
        },
    )


@pytest.fixture
def published_versions(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[UUID, UUID, int, int]]:
    """Each call that a page publish makes to tell of its new version."""
    calls: list[tuple[UUID, UUID, int, int]] = []
    monkeypatch.setattr(
        page_tools, "note_page_version_published", lambda *call: calls.append(call)
    )
    return calls


def _publishers(db_session: Session, page: UUID) -> list[UUID | None]:
    return list(
        db_session.scalars(
            select(ChatArtifactVersion.published_by)
            .where(ChatArtifactVersion.artifact_id == page)
            .order_by(ChatArtifactVersion.version)
        )
    )


def _open(page: UUID, user: User) -> HostedPageView:
    return get_hosted_page(page, Response(), user=user)


def _code(call: Callable[[], object]) -> OnyxErrorCode | None:
    try:
        call()
    except OnyxError as error:
        return error.error_code
    return None


def _manage(user: User, operation: ManageOperation) -> str | None:
    """The error of the operation on the user's published files, if any."""
    try:
        [result] = artifact_operations.manage(
            user.id,
            CancellationSignal(),
            ManageLibraryArguments(operations=[operation]),
            conflict_message=str,
        ).results
    except ToolCallException as error:
        return error.llm_facing_message
    return result.error


def test_an_editor_publishes_a_version_that_is_live_at_once(
    db_session: Session,
    owner: User,
    editor: User,
    published_versions: list[tuple[UUID, UUID, int, int]],
) -> None:
    page = _page(db_session, owner)
    owner_chat = _chat_of(db_session, page)
    _share(db_session, page, editor)
    editor_chat = _chat(db_session, editor)

    published = _publish(db_session, editor, page, chat_session_id=editor_chat.id)

    assert not published.is_error, published.content
    assert _versions(db_session, page) == [1, 2]
    assert _publishers(db_session, page) == [None, editor.id]
    # The version is a version of the owner's file, in the owner's chat.
    db_session.expire_all()
    artifact = db_session.get(ChatArtifact, page)
    assert artifact is not None
    assert (artifact.chat_session_id, artifact.user_id) == (owner_chat.id, owner.id)
    file_id = db_session.scalars(
        select(ChatArtifactVersion.file_id).where(
            ChatArtifactVersion.artifact_id == page, ChatArtifactVersion.version == 2
        )
    ).one()
    assert user_can_access_chat_file(file_id, owner, db_session)
    assert not user_can_access_chat_file(file_id, editor, db_session)

    for reader in (owner, editor):
        view = _open(page, reader)
        assert (view.version, view.html, view.published_by_email) == (
            2,
            "<h1>new</h1>",
            editor.email,
        )

    # The editor's chat gets the page's link, and no file or chat of the owner.
    assert published.details == PublishedFiles(
        files=[],
        page=PublishedPageVersion(
            page_id=page,
            name="report.html",
            title="Report",
            version_number=2,
            url=f"{WEB_DOMAIN.rstrip('/')}/artifacts/{page}",
        ),
    )
    assert isinstance(published.details, PublishedFiles)
    assert published.details.page is not None
    assert published.content == published.details.page.model_dump_json()
    for text in (str(published.content), published.details.model_dump_json()):
        assert str(owner_chat.id) not in text
        assert file_id not in text
    assert _open(page, editor).chat_id is None
    # The publish names the page, the publisher and the old and new version.
    assert published_versions == [(page, editor.id, 1, 2)]
    # A publish is not an open, so it does not keep an unused page.
    hosted = db_session.get(HostedPage, page)
    assert hosted is not None and hosted.last_opened_at is None


@pytest.mark.parametrize(
    "role", [None, HostedPageRole.VIEWER, HostedPageRole.COMMENTER]
)
def test_a_user_below_editor_publishes_and_copies_nothing(
    db_session: Session, owner: User, editor: User, role: HostedPageShareRole | None
) -> None:
    page = _page(db_session, owner)
    if role is not None:
        _share(db_session, page, editor, role)
    turn = _turn(editor, _chat(db_session, editor).id)

    def publish(page_id: UUID) -> str:
        return _refusal(
            _call(
                PublishPageVersionTool(turn),
                {
                    "page_id": str(page_id),
                    "file": "report.html",
                    "expected_current_version": 1,
                },
            )
        )

    def copy(page_id: UUID) -> str:
        return _refusal(_call(CopyPageTool(turn), {"page_id": str(page_id)}))

    # A page that the user cannot edit reads as a page that does not exist.
    unknown = uuid4()
    assert publish(page) == publish(unknown) == PAGE_GONE_ERROR
    assert copy(page).replace(str(page), "") == copy(unknown).replace(str(unknown), "")
    assert copy(page).startswith(f"No published artifact {page} that you can edit")

    turn.start_call.assert_not_called()
    turn.sandbox.write_file.assert_not_called()
    assert _versions(db_session, page) == [1]


def test_a_publish_names_the_version_that_it_was_built_from(
    db_session: Session, owner: User, editor: User
) -> None:
    page = _page(db_session, owner)
    _share(db_session, page, editor)
    assert not _publish(db_session, owner, page).is_error

    stale = _publish(db_session, editor, page, expected_current_version=1)

    assert _refusal(stale).startswith(
        "The artifact is at version 2, not the one you named; nothing changed."
    )
    turn = _turn(editor, _chat(db_session, editor).id)
    unnamed = _call(
        PublishPageVersionTool(turn), {"page_id": str(page), "file": "report.html"}
    )
    assert "expected_current_version" in _refusal(unnamed)
    assert _versions(db_session, page) == [1, 2]

    assert not _publish(db_session, editor, page, expected_current_version=2).is_error
    assert _publishers(db_session, page) == [None, owner.id, editor.id]


@pytest.mark.parametrize(
    "ended_by",
    ["a removed share", "a lower role", "a stop of the hosting", "pages off"],
)
def test_an_editor_whose_right_ends_while_the_vm_works_publishes_nothing(
    db_session: Session,
    owner: User,
    editor: User,
    monkeypatch: pytest.MonkeyPatch,
    ended_by: str,
) -> None:
    page = _page(db_session, owner)
    _share(db_session, page, editor)
    turn = _turn(editor, _chat(db_session, editor).id)

    def read_file(*_args: object, **_kwargs: object) -> bytes:
        # The publish passed its first check and reads the file from the VM.
        with get_session_with_current_tenant() as session:
            if ended_by == "a removed share":
                remove_page_user_share__no_commit(session, page, editor.id)
            elif ended_by == "a lower role":
                set_page_user_share__no_commit(
                    session, page, editor.id, HostedPageRole.COMMENTER
                )
            elif ended_by == "a stop of the hosting":
                stop_hosting_chat_artifact(page, user=owner, db_session=session)
            else:
                monkeypatch.setattr(
                    hosted_page, "load_hosted_pages_enabled", lambda: False
                )
            session.commit()
        # The owner also published meanwhile. The refusal names no version
        # of a page that the user can no longer open.
        save_chat_artifact(
            b"<h1>v2</h1>",
            name="report.html",
            mime_type="text/html",
            target=ArtifactById(artifact_id=page),
            title="Report",
            thumbnail=None,
            preview_pdf=None,
        )
        return b"<h1>late</h1>"

    turn.sandbox.read_file.side_effect = read_file

    published = _call(
        PublishPageVersionTool(turn),
        {"page_id": str(page), "file": "report.html", "expected_current_version": 1},
    )

    assert _refusal(published) == PAGE_GONE_ERROR
    turn.sandbox.read_file.assert_called_once()
    assert _versions(db_session, page) == [1, 2]
    assert _publishers(db_session, page) == [None, None]


def test_sharing_hosting_restore_and_delete_stay_the_owners(
    db_session: Session, owner: User, editor: User, make_test_user: MakeTestUser
) -> None:
    third = make_test_user("page_editors_third")
    page = _page(db_session, owner)
    _share(db_session, page, editor)
    assert not _publish(db_session, editor, page).is_error
    share = HostedPageShareRequest.model_validate({"role": HostedPageRole.EDITOR})

    # The editor reads the page and manages nothing of it.
    assert _open(page, editor).role is HostedPageRole.EDITOR
    for manage_shares in (
        lambda: list_hosted_page_shares(page, user=editor, db_session=db_session),
        lambda: share_hosted_page_with_user(
            page, third.id, share, user=editor, db_session=db_session
        ),
        lambda: remove_hosted_page_user_share(
            page, editor.id, user=editor, db_session=db_session
        ),
    ):
        assert _code(manage_shares) is OnyxErrorCode.INSUFFICIENT_PERMISSIONS
        db_session.rollback()
    for of_the_file in (
        lambda: stop_hosting_chat_artifact(page, user=editor, db_session=db_session),
        lambda: get_hosted_page_state(page, user=editor, db_session=db_session),
        # The file and its versions open only through the owner's chat, also
        # the version that the editor published.
        lambda: get_chat_artifact(page, None, user=editor, db_session=db_session),
        lambda: get_chat_artifact(page, 2, user=editor, db_session=db_session),
    ):
        assert _code(of_the_file) is OnyxErrorCode.NOT_FOUND
        db_session.rollback()
    assert user_can_edit_hosted_page(db_session, page, editor)
    assert not user_can_edit_hosted_page(db_session, page, third)

    # The tools over a user's own files do not reach the page.
    restore = RestoreVersionOperation(
        operation="restore_version", library_file_id=page, version_number=1
    )
    remove = DeleteOperation(
        operation="delete", target=LibraryFileTarget(library_file_id=page)
    )
    for operation in (restore, remove):
        error = _manage(editor, operation)
        assert error is not None and f"No published file {page}" in error
    replaced = _call(
        LibraryReplaceLibraryFileTool(_turn(editor, _chat(db_session, editor).id)),
        {"library_file_id": str(page), "file": "report.html"},
    )
    assert f"No published file {page}" in _refusal(replaced)
    assert _versions(db_session, page) == [1, 2]

    # The owner restores the version from before the editor's.
    assert _manage(owner, restore) is None
    assert _versions(db_session, page) == [1, 2, 3]
    assert _publishers(db_session, page) == [None, editor.id, owner.id]
    restored = _open(page, owner)
    assert (restored.version, restored.html, restored.published_by_email) == (
        3,
        "<h1>v1</h1>",
        owner.email,
    )
    assert _manage(owner, remove) is None
    assert _code(lambda: _open(page, editor)) is OnyxErrorCode.NOT_FOUND


def test_an_editors_version_stays_when_the_editors_chat_share_or_account_is_gone(
    db_session: Session, owner: User, make_test_user: MakeTestUser
) -> None:
    leaver = make_test_user("page_editors_leaver")
    page = _page(db_session, owner)
    _share(db_session, page, leaver)
    leaver_chat = _chat(db_session, leaver)
    assert not _publish(
        db_session, leaver, page, chat_session_id=leaver_chat.id
    ).is_error

    def live() -> tuple[int, str, str | None]:
        view = _open(page, owner)
        return view.version, view.html, view.published_by_email

    delete_chat_session(leaver.id, leaver_chat.id, db_session, hard_delete=True)
    db_session.commit()
    assert live() == (2, "<h1>new</h1>", leaver.email)

    remove_hosted_page_user_share(page, leaver.id, user=owner, db_session=db_session)
    assert live() == (2, "<h1>new</h1>", leaver.email)
    assert _code(lambda: _open(page, leaver)) is OnyxErrorCode.NOT_FOUND
    assert _refusal(_publish(db_session, leaver, page, 2)) == PAGE_GONE_ERROR

    leaver_id = leaver.id
    delete_user_from_db(leaver, db_session)
    db_session.expire_all()
    assert live() == (2, "<h1>new</h1>", None)
    assert _publishers(db_session, page) == [None, leaver_id]
    assert _versions(db_session, page) == [1, 2]


def test_the_owners_own_publish_gets_the_file_and_the_page(
    db_session: Session,
    owner: User,
    published_versions: list[tuple[UUID, UUID, int, int]],
) -> None:
    page = _page(db_session, owner)

    own = _publish(db_session, owner, page)

    assert isinstance(own.details, PublishedFiles)
    [file] = own.details.files
    assert (file.chat_id, file.version) == (_chat_of(db_session, page).id, 2)
    assert own.details.page is not None and own.details.page.version_number == 2
    assert published_versions == [(page, owner.id, 1, 2)]


def test_a_publish_and_a_replace_of_a_chat_file_record_their_publisher(
    db_session: Session, owner: User
) -> None:
    turn = _turn(owner, _chat(db_session, owner).id)

    created = _call(LibraryCreateLibraryFileTool(turn), {"file": "out/notes.html"})
    assert isinstance(created.details, PublishedFiles), created.content
    artifact_id = created.details.files[0].artifact_id
    assert artifact_id is not None
    replaced = _call(
        LibraryReplaceLibraryFileTool(turn),
        {"library_file_id": str(artifact_id), "file": "out/notes.html"},
    )

    assert not replaced.is_error, replaced.content
    assert _publishers(db_session, artifact_id) == [owner.id, owner.id]


def test_an_editors_automation_refreshes_the_shared_page_until_the_share_ends(
    db_session: Session, owner: User, editor: User
) -> None:
    page = _page(db_session, owner)
    own = _page(db_session, editor, "mine.html")
    _share(db_session, page, editor)

    listed = list_editable_hosted_pages(
        page_num=0, page_size=25, user=editor, db_session=db_session
    )
    assert listed.total_items == 2
    assert {
        (item.artifact_id, item.owner_email, item.role) for item in listed.items
    } == {
        (page, owner.email, HostedPageRole.EDITOR),
        (own, editor.email, HostedPageRole.OWNER),
    }

    task_id = _create(db_session, editor, page)
    task = db_session.get(ScheduledTask, task_id)
    assert task is not None
    run, _ = _page_run(db_session, task, RunStatus.RUNNING)
    turn = _turn(editor, run.chat_session_id)
    arguments = {"file": "report.html", "expected_current_version": 1}

    published = _call(PublishPageTool(turn), dict(arguments))

    assert not published.is_error, published.content
    # The chat of an editor's run gets no file of the owner either.
    assert isinstance(published.details, PublishedFiles)
    assert published.details.files == []
    assert str(_chat_of(db_session, page).id) not in published.details.model_dump_json()
    assert _publishers(db_session, page) == [None, editor.id]
    db_session.refresh(run)
    assert run.published_page_version == 2
    assert pause_tasks_whose_page_is_gone__no_commit(db_session) == []

    remove_hosted_page_user_share(page, editor.id, user=owner, db_session=db_session)

    assert _refusal(_call(PublishPageTool(turn), dict(arguments))) == PAGE_GONE_ERROR
    assert _refused(
        db_session,
        lambda: operations.run_task_now(db_session, editor, task_id),
        OnyxErrorCode.INVALID_INPUT,
        PAGE_GONE_MESSAGE,
    )
    assert pause_tasks_whose_page_is_gone__no_commit(db_session) == [task_id]
    db_session.commit()
    db_session.refresh(task)
    assert task.status == ScheduledTaskStatus.PAUSED
    assert _versions(db_session, page) == [1, 2]


@pytest.fixture
def editors_group(
    db_session: Session,
    editor: User,
    enable_ee: None,  # noqa: ARG001
) -> Generator[UserGroup, None, None]:
    """A user group with the editor in it. The tests share pages with it by
    its row, as a tier below Enterprise refuses the route."""
    group = UserGroup(name=f"page-editors-{uuid4().hex[:8]}", is_up_to_date=True)
    db_session.add(group)
    db_session.flush()
    db_session.add(User__UserGroup(user_group_id=group.id, user_id=editor.id))
    db_session.commit()
    try:
        yield group
    finally:
        db_session.rollback()
        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_group_id == group.id)
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id == group.id))
        db_session.commit()


def _share_with_group(db_session: Session, page: UUID, group: UserGroup) -> None:
    db_session.add(
        HostedPage__UserGroup(
            artifact_id=page, user_group_id=group.id, role=HostedPageRole.EDITOR
        )
    )
    db_session.commit()


def test_a_group_share_as_editor_gives_the_edit_only_on_the_enterprise_tier(
    db_session: Session,
    owner: User,
    editor: User,
    editors_group: UserGroup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _page(db_session, owner)
    _share_with_group(db_session, page, editors_group)

    def edits() -> tuple[bool, bool]:
        listed = list_editable_hosted_pages(
            page_num=0, page_size=25, user=editor, db_session=db_session
        )
        return (
            user_can_edit_hosted_page(db_session, page, editor),
            page in [item.artifact_id for item in listed.items],
        )

    monkeypatch.setattr(ee_hosted_page, "get_tier", lambda: Tier.ENTERPRISE)
    assert edits() == (True, True)
    assert not _publish(db_session, editor, page).is_error

    # The license went without the downgrade that removes the group shares.
    monkeypatch.setattr(ee_hosted_page, "get_tier", lambda: Tier.COMMUNITY)
    assert edits() == (False, False)
    assert _refusal(_publish(db_session, editor, page, 2)) == PAGE_GONE_ERROR
    assert _versions(db_session, page) == [1, 2]


def test_a_tier_that_reads_community_pauses_no_automation_and_its_run_publishes_nothing(
    db_session: Session,
    owner: User,
    editor: User,
    editors_group: UserGroup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _page(db_session, owner)
    _share_with_group(db_session, page, editors_group)
    monkeypatch.setattr(ee_hosted_page, "get_tier", lambda: Tier.ENTERPRISE)
    task_id = _create(db_session, editor, page)
    task = db_session.get(ScheduledTask, task_id)
    assert task is not None
    started, _ = _page_run(db_session, task, RunStatus.RUNNING)
    queued = insert_run(
        db_session=db_session,
        task_id=task_id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    db_session.commit()

    # A database error or a gated license reads as Community for a time.
    monkeypatch.setattr(ee_hosted_page, "get_tier", lambda: Tier.COMMUNITY)

    assert pause_tasks_whose_page_is_gone__no_commit(db_session) == []
    assert not page_is_gone(db_session, editor.id, page)
    view = operations.get_task(db_session, editor, task_id)
    assert view.page is not None and view.page.available
    # A run that is under way publishes nothing, and a new one does not start.
    turn = _turn(editor, started.chat_session_id)
    published = _call(
        PublishPageTool(turn), {"file": "report.html", "expected_current_version": 1}
    )
    assert _refusal(published) == PAGE_GONE_ERROR
    assert _start_run(queued.id) is None
    db_session.expire_all()
    assert (queued.status, queued.error_class, queued.error_detail) == (
        ScheduledTaskRunStatus.FAILED,
        ScheduledTaskErrorClass.PAGE_NOT_UPDATED,
        PAGE_NOT_EDITABLE_DETAIL,
    )
    assert task.status == ScheduledTaskStatus.ACTIVE
    assert _versions(db_session, page) == [1]

    # A share that is removed still pauses the automation.
    db_session.execute(
        delete(HostedPage__UserGroup).where(HostedPage__UserGroup.artifact_id == page)
    )
    db_session.commit()
    assert pause_tasks_whose_page_is_gone__no_commit(db_session) == [task_id]
    db_session.commit()


def test_a_copy_gives_an_editor_the_newest_version_of_the_page_under_its_own_name(
    db_session: Session, owner: User, editor: User
) -> None:
    page = _page(db_session, owner)
    same_name = _page(db_session, owner)
    for shared in (page, same_name):
        _share(db_session, shared, editor)
    chat = _chat(db_session, editor)
    turn = _turn(editor, chat.id)

    copies = [
        _call(CopyPageTool(turn), {"page_id": str(copied)})
        for copied in (page, same_name, page)
    ]

    # Each page has its own folder outside the chat files, so the agent edits
    # the copy in place and publishes a file with the page's name.
    written = [call.args[1:] for call in turn.sandbox.write_file.call_args_list]
    assert [path.rpartition(f"/{chat.id}/")[2] for path, _ in written] == [
        f"pages/{page}/report.html",
        f"pages/{same_name}/report.html",
        f"pages/{page}/report.html",
    ]
    assert {data for _, data in written} == {b"<h1>v1</h1>"}
    for copy, copied in zip(copies, (page, same_name, page), strict=True):
        assert not copy.is_error, copy.content
        assert f'"version_number":1,"path":"pages/{copied}/report.html"' in str(
            copy.content
        )
        assert str(_chat_of(db_session, copied).id) not in str(copy.content)

    # A page past the size limit of a page is not copied, as it is not served.
    save_chat_artifact(
        b"x" * (HOSTED_PAGE_MAX_BYTES + 1),
        name="report.html",
        mime_type="text/html",
        target=ArtifactById(artifact_id=page),
        title="Report",
        thumbnail=None,
        preview_pdf=None,
    )
    assert "at most 5 MiB" in _refusal(
        _call(CopyPageTool(turn), {"page_id": str(page)})
    )
    assert turn.sandbox.write_file.call_count == 3

    # A publish reads the copy, and at most a page's size of it.
    published = _call(
        PublishPageVersionTool(turn),
        {
            "page_id": str(page),
            "file": f"pages/{page}/report.html",
            "expected_current_version": 2,
        },
    )
    assert not published.is_error, published.content
    assert turn.sandbox.read_file.call_args.kwargs == {
        "max_bytes": HOSTED_PAGE_MAX_BYTES
    }


def test_no_page_tool_publishes_or_copies_while_hosted_pages_are_off(
    db_session: Session, owner: User, editor: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = _page(db_session, owner)
    _share(db_session, page, editor)
    turn = _turn(editor, _chat(db_session, editor).id)
    _set_hosted_pages(monkeypatch, False)

    assert (
        _refusal(_publish(db_session, editor, page))
        == "Published artifacts are turned off."
    )
    copied = _call(CopyPageTool(turn), {"page_id": str(page)})
    assert _refusal(copied) == "Published artifacts are turned off."
    assert not user_can_edit_hosted_page(db_session, page, editor)
    assert _versions(db_session, page) == [1]


def test_a_chat_gets_the_page_tools_of_its_kind(owner: User) -> None:
    turn = _turn(owner, uuid4())

    def names(*, host: bool, publish: bool) -> list[str]:
        return [
            tool.NAME for tool in build_page_tools(turn, host=host, publish=publish)
        ]

    assert names(host=True, publish=False) == [
        "host_page",
        "publish_page_version",
        "copy_page",
    ]
    # A run with a page publishes to its own page only.
    assert names(host=False, publish=True) == ["publish_page", "copy_page"]
    assert names(host=False, publish=False) == []
