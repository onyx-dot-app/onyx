"""The integrations of a scheduled task: the write checks the access of the
owner and the action ids, and the read gives the stored settings."""

from collections.abc import Collection, Generator
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, object_session

import onyx.integrations.craft as craft
from onyx.agents.tools import InputMode, PendingToolInput, ToolInvocation
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType, NotificationType
from onyx.db.chat import create_chat_session
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    LinkValue,
    PluginInstallationPolicy,
    QuestionOutcome,
    ScheduledTaskRunStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.integration import (
    delete_integration__no_commit,
    get_integration_by_id,
)
from onyx.db.models import (
    ChatMessage,
    Integration,
    Notification,
    QuestionRequest,
    ScheduledTask,
    ScheduledTask__RemovedIntegration,
    User,
)
from onyx.db.scheduled_task import (
    create_scheduled_task,
    get_scheduled_task,
    insert_run,
    mark_run_status,
    record_removed_task_integration__no_commit,
    soft_delete_scheduled_task,
    update_scheduled_task,
)
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.chat_tools import build_integration_chat_tools
from onyx.integrations.connection_models import IntegrationStatus
from onyx.integrations.craft import (
    list_task_integration_views,
    task_integration_problems,
)
from onyx.integrations.models import ActionSettings, ApprovalMode
from onyx.integrations.service import member_view
from onyx.llm.cancellation import CancellationSignal
from onyx.scheduled_tasks.operations import remove_deleted_integration
from onyx.server.features.integrations.models import IntegrationStateReason
from onyx.server.features.scheduled_tasks.models import (
    TaskIntegrationProblem,
    TaskIntegrationProblemKind,
    TaskIntegrationView,
)
from onyx.tools.models import (
    IntegrationChatRequest,
    IntegrationLinkConfiguration,
    ToolContext,
)
from onyx.tools.tool_name import model_tool_name
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
    stored_action_id,
)

INDIVIDUAL = IntegrationAuthMode.INDIVIDUAL
SHARED = IntegrationAuthMode.SHARED
REMOVED_NOTICE = NotificationType.SCHEDULED_TASK_INTEGRATION_REMOVED


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("task_integrations_owner")


@pytest.fixture
def created(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
) -> Generator[list[int], None, None]:
    integration_ids: list[int] = []
    try:
        yield integration_ids
    finally:
        db_session.rollback()
        db_session.execute(
            delete(ScheduledTask).where(ScheduledTask.user_id == owner.id)
        )
        db_session.commit()
        delete_integrations(db_session, integration_ids)


def _mcp(
    db_session: Session,
    created: list[int],
    owner: User,
    *,
    published: bool = True,
    auth_mode: IntegrationAuthMode = IntegrationAuthMode.NONE,
    auth_method: IntegrationAuthMethod = IntegrationAuthMethod.API_KEY,
) -> Integration:
    # A key that nobody saved.
    keyed = auth_mode is not IntegrationAuthMode.NONE
    integration, _ = make_mcp_integration(
        db_session,
        server_url=f"https://api-{uuid4().hex[:8]}.example.com/mcp",
        name=f"task-mcp-{uuid4().hex[:8]}",
        tools=("search", "send_report"),
        auth_mode=auth_mode,
        auth_method=auth_method if keyed else None,
        header_template={"X-Api-Key": "{api_key}"} if keyed else None,
    )
    created.append(integration.id)
    give_access(
        db_session,
        [integration],
        for_everyone=published,
        turned_on_for=[owner.id] if published else [],
    )
    return integration


def _refs(
    integration: Integration, actions: dict[str, LinkValue]
) -> dict[int, LinkValue]:
    """``actions`` by tool name, by action id as settings name them."""
    if not actions:
        return {}
    session = object_session(integration)
    assert session is not None
    return {
        stored_action_id(session, integration.id, tool): value
        for tool, value in actions.items()
    }


def _link(
    integration: Integration, actions: dict[str, LinkValue]
) -> IntegrationLinkConfiguration:
    return IntegrationLinkConfiguration(
        integration_id=integration.id,
        action_settings=ActionSettings(actions=_refs(integration, actions)),
    )


def _views(
    db_session: Session, owner: User, task_id: UUID
) -> dict[int, TaskIntegrationView]:
    return {
        view.id: view
        for view in list_task_integration_views(db_session, owner, task_id)
    }


def _create(
    db_session: Session, owner: User, links: list[IntegrationLinkConfiguration]
) -> UUID:
    task = create_scheduled_task(
        db_session=db_session,
        user_id=owner.id,
        name="Report",
        prompt="Create a report",
        rrule="DTSTART:20260101T000000\nRRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        timezone="UTC",
        editor_mode="advanced",
        integrations=links,
    )
    db_session.commit()
    return task.id


def test_a_task_stores_and_replaces_its_integrations(
    db_session: Session, created: list[int], owner: User
) -> None:
    first = _mcp(db_session, created, owner, published=True)
    second = _mcp(db_session, created, owner, published=True)
    allow = {"send_report": LinkValue.ALLOW}
    task_id = _create(db_session, owner, [_link(first, allow)])

    views = _views(db_session, owner, task_id)
    assert views[first.id].enabled is True
    assert views[first.id].action_settings == ActionSettings(
        actions=_refs(first, allow)
    )
    assert views[second.id].enabled is False
    assert views[second.id].action_settings is None

    update_scheduled_task(
        db_session=db_session,
        task=get_scheduled_task(
            db_session=db_session, task_id=task_id, user_id=owner.id, lock=True
        ),
        integrations=[_link(second, {})],
    )
    db_session.commit()
    views = _views(db_session, owner, task_id)
    assert views[first.id].action_settings is None
    assert views[second.id].action_settings == ActionSettings()


def test_a_task_refuses_an_integration_with_no_access_and_an_unknown_action(
    db_session: Session, created: list[int], owner: User
) -> None:
    usable = _mcp(db_session, created, owner, published=True)
    private = _mcp(db_session, created, owner, published=False)

    for links, status in (
        ([_link(private, {})], 404),
        (
            [
                IntegrationLinkConfiguration(
                    integration_id=usable.id,
                    action_settings=ActionSettings(
                        actions={
                            stored_action_id(
                                db_session, private.id, "search"
                            ): LinkValue.ALLOW
                        }
                    ),
                )
            ],
            400,
        ),
        ([_link(usable, {}), _link(usable, {})], 400),
    ):
        with pytest.raises(OnyxError) as error:
            _create(db_session, owner, links)
        assert error.value.status_code == status
        db_session.rollback()


def test_a_task_loses_an_integration_when_its_owner_loses_access(
    db_session: Session, created: list[int], owner: User
) -> None:
    integration = _mcp(db_session, created, owner, published=True)
    task_id = _create(db_session, owner, [_link(integration, {})])
    assert _views(db_session, owner, task_id)[integration.id].enabled is True

    integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    db_session.commit()

    assert integration.id not in _views(db_session, owner, task_id)


def test_a_save_keeps_a_link_the_owner_lost_access_to(
    db_session: Session, created: list[int], owner: User
) -> None:
    integration = _mcp(db_session, created, owner, published=True)
    allow = {"send_report": LinkValue.ALLOW}
    task_id = _create(db_session, owner, [_link(integration, allow)])

    integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    db_session.commit()
    # The catalog leaves the link out, so the editor saves without it.
    assert integration.id not in _views(db_session, owner, task_id)
    update_scheduled_task(
        db_session=db_session,
        task=get_scheduled_task(
            db_session=db_session, task_id=task_id, user_id=owner.id, lock=True
        ),
        integrations=[],
    )
    db_session.commit()

    integration.installation_policy = PluginInstallationPolicy.AVAILABLE
    db_session.commit()
    assert _views(db_session, owner, task_id)[
        integration.id
    ].action_settings == ActionSettings(actions=_refs(integration, allow))


def _notices(db_session: Session, owner: User, kind: NotificationType) -> list[str]:
    return [
        (notice.additional_data or {})["task_id"]
        for notice in db_session.scalars(
            select(Notification).where(
                Notification.user_id == owner.id, Notification.notif_type == kind
            )
        )
    ]


def test_task_integration_problems_name_each_case(
    db_session: Session, created: list[int], owner: User
) -> None:
    ok, lost, removed = (_mcp(db_session, created, owner) for _ in range(3))
    signed_out = _mcp(db_session, created, owner, auth_mode=INDIVIDUAL)
    org_key = _mcp(db_session, created, owner, auth_mode=SHARED)
    sso = _mcp(
        db_session,
        created,
        owner,
        auth_mode=INDIVIDUAL,
        auth_method=IntegrationAuthMethod.ONYX_LOGIN,
    )
    catalog = {view.id for view in list_task_integration_views(db_session, owner, None)}
    assert ok.id in catalog and signed_out.id not in catalog
    task_id = _create(
        db_session,
        owner,
        [_link(i, {}) for i in (ok, signed_out, org_key, sso, lost, removed)],
    )
    # A task that uses it shows it, so the owner can connect it or turn it off.
    view = _views(db_session, owner, task_id)[signed_out.id]
    assert view.enabled is True and view.status.state == "not_connected"

    lost.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    record_removed_task_integration__no_commit(db_session, removed.id, removed.name)
    delete_integration__no_commit(removed, db_session)
    db_session.commit()
    created.remove(removed.id)
    assert _notices(db_session, owner, REMOVED_NOTICE) == [str(task_id)]

    def problems() -> dict[str, TaskIntegrationProblem]:
        found = task_integration_problems(db_session, owner, [task_id])[task_id]
        return {problem.name: problem for problem in found}

    found = problems()
    assert {name: problem.kind for name, problem in found.items()} == {
        signed_out.name: TaskIntegrationProblemKind.NEEDS_SIGN_IN,
        sso.name: TaskIntegrationProblemKind.NEEDS_SIGN_IN,
        org_key.name: TaskIntegrationProblemKind.NEEDS_ADMIN,
        lost.name: TaskIntegrationProblemKind.NO_ACCESS,
        removed.name: TaskIntegrationProblemKind.REMOVED,
    }
    removed_id = found[removed.name].removed_id
    assert removed_id is not None
    remove_deleted_integration(db_session, owner, task_id, removed_id)
    assert removed.name not in problems()


def test_a_task_integration_has_the_access_of_its_member_row(
    db_session: Session, created: list[int], owner: User
) -> None:
    signed_out = _mcp(db_session, created, owner, auth_mode=INDIVIDUAL)
    org_key = _mcp(db_session, created, owner, auth_mode=SHARED)
    sso = _mcp(
        db_session,
        created,
        owner,
        auth_mode=INDIVIDUAL,
        auth_method=IntegrationAuthMethod.ONYX_LOGIN,
    )
    task_id = _create(
        db_session, owner, [_link(i, {}) for i in (signed_out, org_key, sso)]
    )

    views = _views(db_session, owner, task_id)

    assert [views[i.id].access.reason for i in (signed_out, org_key, sso)] == [
        IntegrationStateReason.NEVER_CONNECTED,
        IntegrationStateReason.NOT_SET_UP,
        IntegrationStateReason.ONYX_LOGIN_UNAVAILABLE,
    ]
    for integration in (signed_out, org_key, sso):
        assert (
            views[integration.id].access
            == member_view(owner, integration, db_session).access
        )


def _run_chat(db_session: Session, task_id: UUID, owner: User) -> UUID:
    """The chat of a running run of the task."""
    chat = create_chat_session(
        db_session,
        description="Report",
        user_id=owner.id,
        persona_id=DEFAULT_PERSONA_ID,
    )
    run = insert_run(
        db_session=db_session,
        task_id=task_id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    mark_run_status(
        db_session=db_session,
        run_id=run.id,
        status=ScheduledTaskRunStatus.RUNNING,
        chat_session_id=chat.id,
    )
    db_session.commit()
    return chat.id


def _connect_tool_ids(db_session: Session, owner: User, chat_id: UUID) -> set[str]:
    return {
        tool.name
        for tool in build_integration_chat_tools(
            db_session,
            owner,
            IntegrationChatRequest(
                persona_id=DEFAULT_PERSONA_ID,
                integration_links=[],
                approval_mode=ApprovalMode.INTERACTIVE,
                chat_session_id=chat_id,
            ),
        )
    }


@pytest.mark.parametrize(
    "not_available", [False, True], ids=["sign-in", "not available"]
)
def test_a_run_asks_once_and_never_for_a_link_that_blocks_each_action(
    db_session: Session, created: list[int], owner: User, not_available: bool
) -> None:
    blocked = _mcp(db_session, created, owner, auth_mode=INDIVIDUAL)
    asked = _mcp(db_session, created, owner, auth_mode=INDIVIDUAL)
    each_blocked = {"search": LinkValue.BLOCKED, "send_report": LinkValue.BLOCKED}
    task_id = _create(
        db_session, owner, [_link(blocked, each_blocked), _link(asked, {})]
    )
    if not_available:
        blocked.installation_policy = asked.installation_policy = (
            PluginInstallationPolicy.NOT_AVAILABLE
        )
        db_session.commit()
    chat_id = _run_chat(db_session, task_id, owner)
    assert _connect_tool_ids(db_session, owner, chat_id) & {
        model_tool_name(blocked.name, "connect"),
        model_tool_name(asked.name, "connect"),
    } == {model_tool_name(asked.name, "connect")}

    def connect_request(outcome: QuestionOutcome) -> None:
        db_session.add(
            QuestionRequest(
                id=uuid4(),
                chat_session_id=chat_id,
                chat_message_id=response.id,
                tool_call_id=f"call-{uuid4().hex}",
                questions=[
                    {
                        "id": "connect",
                        "header": "Connect",
                        "question": "Connect it to continue.",
                        "options": [],
                        "connect": {"integration_id": asked.id, "name": asked.name},
                    }
                ],
                outcome=outcome,
            )
        )
        db_session.commit()

    response = db_session.scalars(
        select(ChatMessage).where(ChatMessage.chat_session_id == chat_id)
    ).first() or ChatMessage(
        chat_session_id=chat_id,
        message="Report",
        token_count=1,
        message_type=MessageType.USER,
    )
    db_session.add(response)
    db_session.flush()
    # A request that a cancel closed is no answer: the run asks again.
    connect_request(QuestionOutcome.CANCELLED)
    assert model_tool_name(asked.name, "connect") in _connect_tool_ids(
        db_session, owner, chat_id
    )
    connect_request(QuestionOutcome.ANSWERED)

    assert model_tool_name(asked.name, "connect") not in _connect_tool_ids(
        db_session, owner, chat_id
    )


@pytest.mark.parametrize(
    "auth_mode, admin_change, needs_admin",
    [
        (INDIVIDUAL, None, False),
        (SHARED, None, True),
        (IntegrationAuthMode.NONE, "not_available", True),
    ],
    ids=["own sign-in", "shared sign-in", "not available"],
)
def test_a_run_waits_for_a_task_integration_it_cannot_use(
    db_session: Session,
    created: list[int],
    owner: User,
    auth_mode: IntegrationAuthMode,
    admin_change: str | None,
    needs_admin: bool,
) -> None:
    integration = _mcp(db_session, created, owner, auth_mode=auth_mode)
    task_id = _create(db_session, owner, [_link(integration, {})])
    if admin_change == "not_available":
        integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    chat = create_chat_session(
        db_session,
        description="Report",
        user_id=owner.id,
        persona_id=DEFAULT_PERSONA_ID,
    )
    run = insert_run(
        db_session=db_session,
        task_id=task_id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    mark_run_status(
        db_session=db_session,
        run_id=run.id,
        status=ScheduledTaskRunStatus.RUNNING,
        chat_session_id=chat.id,
    )
    db_session.commit()

    tools = build_integration_chat_tools(
        db_session,
        owner,
        IntegrationChatRequest(
            persona_id=DEFAULT_PERSONA_ID,
            integration_links=[],
            approval_mode=ApprovalMode.INTERACTIVE,
            chat_session_id=chat.id,
        ),
    )

    [tool] = [
        tool
        for tool in tools
        if tool.name == model_tool_name(integration.name, "connect")
    ]
    asked: list[tuple[int, bool]] = []
    pending = PendingToolInput(
        request_id="request", prompt="Connect", mode=InputMode.RESULT
    )

    def ask(
        call_id: str,  # noqa: ARG001
        integration_id: int,
        name: str,  # noqa: ARG001
        admin: bool,
    ) -> PendingToolInput:
        asked.append((integration_id, admin))
        return pending

    invocation = ToolInvocation(
        call_id="call",
        arguments={},
        cancellation=CancellationSignal(),
        update=lambda _: None,
    )
    assert tool.run(invocation, ToolContext(ask_to_connect=ask)) is pending
    assert asked == [(integration.id, needs_admin)]


def test_an_integration_deleted_during_the_check_does_not_block_the_run(
    db_session: Session, created: list[int], owner: User
) -> None:
    integration = _mcp(db_session, created, owner, auth_mode=INDIVIDUAL)
    task_id = _create(db_session, owner, [_link(integration, {})])
    read_statuses = craft.integration_statuses

    def delete_then_read(
        integrations: Collection[Integration], user: User | None, session: Session
    ) -> dict[int, IntegrationStatus]:
        with get_session_with_current_tenant() as other:
            row = get_integration_by_id(integration.id, other)
            assert row is not None
            record_removed_task_integration__no_commit(other, row.id, row.name)
            delete_integration__no_commit(row, other)
            other.commit()
        return read_statuses(integrations, user, session)

    with patch.object(craft, "integration_statuses", delete_then_read):
        found = task_integration_problems(db_session, owner, [task_id])[task_id]
    created.remove(integration.id)
    assert [problem.kind for problem in found] == [TaskIntegrationProblemKind.REMOVED]


def test_deleting_a_task_deletes_its_removed_integration_records(
    db_session: Session, created: list[int], owner: User
) -> None:
    integration = _mcp(db_session, created, owner)
    task_id = _create(db_session, owner, [_link(integration, {})])
    record_removed_task_integration__no_commit(
        db_session, integration.id, integration.name
    )
    db_session.commit()

    def records() -> list[str]:
        return list(
            db_session.scalars(
                select(ScheduledTask__RemovedIntegration.integration_name).where(
                    ScheduledTask__RemovedIntegration.scheduled_task_id == task_id
                )
            )
        )

    assert records() == [integration.name]
    soft_delete_scheduled_task(db_session=db_session, task_id=task_id, user_id=owner.id)
    db_session.commit()
    assert records() == []


@pytest.mark.parametrize(
    "default, allowed, offered",
    [
        (LinkValue.INHERIT, None, True),
        (LinkValue.BLOCKED, None, False),
        (LinkValue.INHERIT, frozenset(), False),
    ],
    ids=["unloaded actions", "blocked default", "no allowed action"],
)
def test_a_not_available_integration_gets_a_connect_tool_only_with_an_action_left(
    db_session: Session,
    created: list[int],
    owner: User,
    default: LinkValue,
    allowed: frozenset[int] | None,
    offered: bool,
) -> None:
    integration, _ = make_mcp_integration(
        db_session,
        server_url=f"https://api-{uuid4().hex[:8]}.example.com/mcp",
        name=f"task-mcp-{uuid4().hex[:8]}",
        tools=(),
    )
    created.append(integration.id)
    give_access(db_session, [integration])
    task_id = _create(
        db_session,
        owner,
        [
            IntegrationLinkConfiguration(
                integration_id=integration.id,
                action_settings=ActionSettings(default=default),
            )
        ],
    )
    integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    db_session.commit()
    chat_id = _run_chat(db_session, task_id, owner)

    names = {
        tool.name
        for tool in build_integration_chat_tools(
            db_session,
            owner,
            IntegrationChatRequest(
                persona_id=DEFAULT_PERSONA_ID,
                integration_links=[],
                approval_mode=ApprovalMode.INTERACTIVE,
                chat_session_id=chat_id,
                allowed_integrations=(
                    None if allowed is None else {integration.id: allowed}
                ),
            ),
        )
    }
    assert (model_tool_name(integration.name, "connect") in names) is offered
