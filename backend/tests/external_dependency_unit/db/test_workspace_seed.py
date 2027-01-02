from collections.abc import Generator
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from onyx.db.models import (
    ActionApproval,
    ApprovalRequest,
    ChatInput,
    ChatSession,
    CloudEmbeddingProvider,
    Connector,
    ConnectorCredentialPair,
    ConnectorEventInbox,
    Credential,
    IndexAttempt,
    IntegrationConnection,
    IntegrationOAuthClient,
    LLMProvider,
    MCPServer,
    ScheduledTask,
    ScheduledTaskRun,
    TargetedReindexJob,
)
from onyx.db.seeding import environment, workspace
from onyx.db.seeding.models import DemoCommand, WorkspaceSeedRequest
from onyx.error_handling.exceptions import OnyxError
from tests.external_dependency_unit.conftest import MakeTestUser, create_test_user


@pytest.fixture
def local(db_session: Session) -> Generator[Session]:
    with (
        Session(db_session.connection(), join_transaction_mode="rollback_only") as db,
        patch.object(environment, "LOCAL_SEEDING", True),
        patch.object(workspace, "has_global_permission", return_value=True),
        patch.object(workspace, "datetime") as clock,
        patch(
            "celery.Celery.send_task", side_effect=AssertionError("Dispatched a worker")
        ),
        patch(
            "socket.socket.connect", side_effect=AssertionError("Opened a connection")
        ),
        patch("litellm.completion", side_effect=AssertionError("Called an LLM")),
        patch("litellm.acompletion", side_effect=AssertionError("Called an LLM")),
    ):
        # Keep next-run previews stable during repeated seed and status calls.
        clock.now.return_value = datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc)
        yield db


def _worker_rows(db: Session) -> list[int]:
    return [
        db.execute(select(func.count()).select_from(table)).scalar_one()
        for table in (
            ScheduledTask,
            ScheduledTaskRun,
            Connector,
            IndexAttempt,
            ApprovalRequest,
            ActionApproval,
            ConnectorCredentialPair,
            ConnectorEventInbox,
            TargetedReindexJob,
            CloudEmbeddingProvider,
            MCPServer,
            ChatInput,
            Credential,
            IntegrationConnection,
            IntegrationOAuthClient,
            LLMProvider,
        )
    ]


def test_no_worker_queue_or_credentials_and_scoped_cleanup(local: Session) -> None:
    db = local
    user = create_test_user(db, "workspace")
    other = create_test_user(db, "other-workspace")
    before = _worker_rows(db)
    request = WorkspaceSeedRequest(scope="all", preset="populated", action="seed")
    seeded = workspace.change_workspace(db, user, request)
    assert all(seeded.ids[scope] for scope in workspace.SCOPES)
    assert seeded.run_chats
    assert _worker_rows(db) == before
    assert workspace.change_workspace(db, user, request) == seeded
    assert not workspace.workspace_status(db, other).profiles
    for command in [
        DemoCommand(id="connector-1", action="sync"),
        DemoCommand(id="dev-task-1", action="pause"),
        DemoCommand(id="dev-task-1", action="resume"),
    ]:
        updated = workspace.change_workspace(
            db, user, command.model_copy(update={"revision": seeded.revision})
        )
        assert _worker_rows(db) == before
        assert not updated.runs
    assert "Read 2 documents" in next(
        r.detail for r in updated.records if r.id == "connector-1"
    )
    result = workspace.change_workspace(
        db, user, DemoCommand(id="dev-task-1", action="run", revision=seeded.revision)
    )
    assert len(result.runs) == 1
    report = result.runs[0]
    assert report.task_id == "dev-task-1"
    assert not result.mock_chats
    assert "Northwind" in report.summary
    assert _worker_rows(db) == before
    with pytest.raises(ValueError):
        workspace.change_workspace(
            db, other, DemoCommand(id="dev-task-1", action="run")
        )
    cleared = workspace.change_workspace(
        db, user, request.model_copy(update={"preset": "empty"})
    )
    assert (
        not cleared.records
        and not cleared.profiles
        and not cleared.runs
        and not cleared.mock_chats
    )
    assert db.get_one(ChatSession, report.chat_session_id).deleted
    assert not any(cleared.ids.values())
    assert _worker_rows(db) == before


def test_demo_presets_never_schedule_work(local: Session) -> None:
    user = create_test_user(local, "inert")
    before = _worker_rows(local)
    for preset in ("populated", "large", "degraded", "restricted", "empty"):
        for scope in ("automations", "admin"):
            workspace.change_workspace(
                local,
                user,
                WorkspaceSeedRequest.model_validate(
                    {"scope": scope, "preset": preset, "action": "seed"}
                ),
            )
            assert _worker_rows(local) == before


def test_workspace_rejects_nonlocal_database(local: Session) -> None:
    user = create_test_user(local, "guard")
    with (
        patch.object(environment, "LOCAL_SEEDING", False),
        pytest.raises(ValueError, match="local"),
    ):
        workspace.change_workspace(
            local,
            user,
            WorkspaceSeedRequest(scope="all", action="seed", preset="large"),
        )


def test_workspace_api_only_accepts_bounded_commands(local: Session) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from onyx.auth.users import current_user
    from onyx.db.engine.sql_engine import get_session
    from onyx.server.query_and_chat.dev_examples import router

    user = create_test_user(local, "recordings")
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_user] = lambda: user
    app.dependency_overrides[get_session] = lambda: local
    before = _worker_rows(local)
    with TestClient(app) as client:
        for scope, key, action in [
            ("admin", "connector-1", "sync"),
            ("automations", "dev-task-0", "run"),
        ]:
            revision = client.get("/dev/workspace").json()["revision"]
            response = client.post(
                "/dev/workspace",
                json={
                    "scope": scope,
                    "preset": "populated",
                    "action": "seed",
                    "revision": revision,
                },
            )
            assert response.status_code == 200, response.text
            command = {
                "id": key,
                "action": action,
                "revision": response.json()["revision"],
            }
            for extra in [
                {"url": "https://example.invalid"},
                {"prompt": "test"},
                {"action": "execute"},
                {"action": "approve"},
            ]:
                assert (
                    client.post("/dev/workspace", json={**command, **extra}).status_code
                    == 422
                )
            changed = client.post("/dev/workspace", json=command)
            assert changed.status_code == 200
            assert client.get("/dev/workspace").json() == changed.json()
            clear = {"scope": scope, "action": "clear", "preset": "populated"}
            with pytest.raises(OnyxError, match="revision"):
                client.post("/dev/workspace", json=clear)
            with pytest.raises(OnyxError, match="changed"):
                client.post("/dev/workspace", json={**clear, "revision": revision})
            assert client.get("/dev/workspace").json() == changed.json()
            assert _worker_rows(local) == before


def test_token_scope_limits_persistent_catalog(local: Session) -> None:
    user = create_test_user(local, "scoped")
    result = workspace.change_workspace(
        local,
        user,
        WorkspaceSeedRequest(scope="plugins", preset="populated", action="seed"),
        allowed=set(),
    )
    assert result.profiles == {"plugins": "populated"}
    assert not result.ids["plugins"]


def test_deleted_mock_chats_free_workspace_capacity(local: Session) -> None:
    user = create_test_user(local, "mock-capacity")
    create = DemoCommand(id="chat", action="create")
    for _ in range(50):
        state = workspace.change_workspace(local, user, create)
    with pytest.raises(ValueError, match="Clear demo chats"):
        workspace.change_workspace(local, user, create)
    deleted = state.mock_chats[0]
    local.get_one(ChatSession, deleted).deleted = True
    local.flush()

    remaining = workspace.workspace_status(local, user).mock_chats
    assert remaining == state.mock_chats[1:]
    repaired = workspace.change_workspace(local, user, create)
    assert len(repaired.mock_chats) == 50
    assert repaired.mock_chats[1:] == remaining
    assert deleted not in repaired.mock_chats


@pytest.mark.usefixtures("tenant_context")
def test_model_stream_through_chat_api(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    import json
    from uuid import uuid4

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from onyx.auth.users import current_chat_accessible_user
    from onyx.chat.execution import chat_turn_work
    from onyx.db.chat import get_selected_branch
    from onyx.hooks.executor import HookSkipped
    from onyx.server.query_and_chat import chat_backend
    from onyx.skills.models import ActivePluginHook, PluginHook
    from onyx.tracing.framework.provider import SynchronousMultiTracingProcessor

    blocker = ActivePluginHook(
        plugin_id=uuid4(),
        version_id=uuid4(),
        plugin_name="guard",
        bundle_file_id="guard",
        hook=PluginHook(
            event="UserPromptSubmit",
            type="command",
            command="exit 2",
            block_on_failure=True,
        ),
    )
    user = make_test_user("mock-stream")
    before = _worker_rows(db_session)
    app = FastAPI()
    app.include_router(chat_backend.router)
    app.dependency_overrides[current_chat_accessible_user] = lambda: user
    app.dependency_overrides[chat_backend.check_token_rate_limits] = lambda: None
    app.dependency_overrides[chat_backend.check_api_key_usage] = lambda: None
    with (
        patch.object(environment, "LOCAL_SEEDING", True),
        patch.object(workspace, "has_global_permission", return_value=True),
        patch(
            "onyx.chat.process_message.get_llm_for_persona",
            side_effect=AssertionError("provider"),
        ) as provider,
        patch(
            "celery.Celery.send_task", side_effect=AssertionError("worker")
        ) as worker,
        patch(
            "onyx.chat.process_message.execute_hook", return_value=HookSkipped()
        ) as query_hook,
        patch(
            "onyx.chat.execution.active_plugin_hooks", return_value=[blocker]
        ) as plugin_hooks,
        patch.object(SynchronousMultiTracingProcessor, "on_trace_start") as trace_start,
        patch.object(SynchronousMultiTracingProcessor, "on_span_start") as span_start,
        TestClient(app) as client,
    ):
        create = DemoCommand(id="chat", action="create")
        chat_id = workspace.change_workspace(db_session, user, create).mock_chats[0]
        other = workspace.change_workspace(db_session, user, create).mock_chats[0]
        assert chat_id != other
        db_session.commit()
        first, _ = get_selected_branch(db_session, chat_id)
        assert first
        response = client.post(
            "/chat/send-chat-message",
            json={
                "chat_session_id": str(chat_id),
                "message": "Show a table",
                "stream": True,
                "origin": "webapp",
                "accepts_follow_ups": True,
            },
        )
        assert chat_turn_work.wait_idle(timeout=30)
        provider.assert_not_called()
        worker.assert_not_called()
        query_hook.assert_not_called()
        plugin_hooks.assert_not_called()
        trace_start.assert_not_called()
        span_start.assert_not_called()
        assert response.status_code == 200, response.text
        packets = [json.loads(line) for line in response.iter_lines() if line]
        assert packets[-1].get("obj", {}).get("type") == "stop", response.text
        db_session.expire_all()
        saved, _ = get_selected_branch(db_session, chat_id)
        assert saved and "Release readiness" in saved.message
        assert (
            saved.parent_message and saved.parent_message.parent_message_id == first.id
        )
        assert saved.response_items
        deltas = [
            packet["obj"]["content"]
            for packet in packets
            if packet.get("obj", {}).get("type") == "message_delta"
        ]
        assert len(deltas) > 1
        assert "".join(deltas) == saved.message
        assert packets[0]["reserved_assistant_message_id"] == saved.id
        assert _worker_rows(db_session) == before
        result = workspace.change_workspace(
            db_session,
            user,
            WorkspaceSeedRequest(scope="chats", action="clear", preset="empty"),
        )
        assert not result.mock_chats
        assert result.retained["chats"] == [str(chat_id)]
        assert not db_session.get_one(ChatSession, chat_id).deleted
        assert db_session.get_one(ChatSession, other).deleted


def test_automations_own_their_saved_reports(local: Session) -> None:
    from onyx.db.chat import get_selected_branch
    from onyx.db.seeding.automations import AUTOMATIONS

    user = create_test_user(local, "standalone-reports")
    before = _worker_rows(local)
    request = WorkspaceSeedRequest(
        scope="automations", action="seed", preset="populated"
    )
    seeded = workspace.change_workspace(local, user, request)
    assert not seeded.ids["projects"]
    assert not seeded.mock_chats
    assert not seeded.runs
    assert len(seeded.run_chats) == len(seeded.ids["automations"]) > 0
    for task_id, chat_id in seeded.run_chats.items():
        saved, _ = get_selected_branch(local, chat_id)
        assert saved and saved.message == AUTOMATIONS[task_id].answer
    assert workspace.change_workspace(local, user, request) == seeded
    for scope in ("projects", "chats"):
        cleared = workspace.change_workspace(
            local, user, request.model_copy(update={"scope": scope, "action": "clear"})
        )
        assert cleared.run_chats == seeded.run_chats
    cleared = workspace.change_workspace(
        local, user, request.model_copy(update={"action": "clear"})
    )
    assert not cleared.run_chats
    assert all(
        local.get_one(ChatSession, id_).deleted for id_ in seeded.run_chats.values()
    )
    assert _worker_rows(local) == before


def test_seed_repairs_one_report_and_reset_rebuilds_scope(local: Session) -> None:
    user = create_test_user(local, "repair-reports")
    before = _worker_rows(local)
    seed = WorkspaceSeedRequest(scope="automations", action="seed", preset="populated")
    initial = workspace.change_workspace(local, user, seed)
    task, missing = next(iter(initial.run_chats.items()))
    local.get_one(ChatSession, missing).deleted = True
    local.flush()
    repaired = workspace.change_workspace(local, user, seed)
    assert repaired.run_chats[task] != missing
    assert repaired.run_chats == {**initial.run_chats, task: repaired.run_chats[task]}
    assert workspace.change_workspace(local, user, seed) == repaired

    paused = workspace.change_workspace(
        local, user, DemoCommand(id=task, action="pause", revision=repaired.revision)
    )
    assert workspace.change_workspace(local, user, seed) == paused
    reset = workspace.change_workspace(
        local, user, seed.model_copy(update={"action": "reset"})
    )
    with pytest.raises(OnyxError, match="changed"):
        workspace.change_workspace(
            local, user, DemoCommand(id=task, action="run", revision=repaired.revision)
        )
    assert reset.records == initial.records
    assert reset.run_chats.keys() == initial.run_chats.keys()
    assert all(
        local.get_one(ChatSession, key).deleted for key in repaired.run_chats.values()
    )
    assert _worker_rows(local) == before


def test_opt_in_only_discards_gallery_title_edits(local: Session) -> None:
    from onyx.db.enums import ChatSessionSharedStatus

    user = create_test_user(local, "reset-gallery")
    seed = WorkspaceSeedRequest(scope="chats", action="seed", preset="populated")
    original = workspace.change_workspace(local, user, seed)
    renamed, shared, configured = [
        local.get_one(ChatSession, id_) for id_ in original.gallery.ids[:3]
    ]
    title = renamed.description
    renamed.description = shared.description = configured.description = "My title"
    shared.shared_status = ChatSessionSharedStatus.PUBLIC
    configured.use_chrome = True
    local.flush()
    clear = seed.model_copy(update={"action": "clear"})
    assert workspace.change_workspace(local, user, clear).gallery.kept == 3
    reset = WorkspaceSeedRequest(
        scope="chats", preset="populated", action="reset", include_modified=True
    )
    restored = workspace.change_workspace(local, user, reset)
    assert restored.gallery.kept == 2
    assert local.get_one(ChatSession, renamed.id).description == title
    renamed.description = "New title"
    local.flush()
    clear = reset.model_copy(update={"action": "clear"})
    cleared = workspace.change_workspace(local, user, clear)
    assert set(cleared.gallery.ids) == {shared.id, configured.id}
    assert workspace.change_workspace(local, user, clear) == cleared
    assert (
        workspace.change_workspace(local, user, seed).gallery.ids
        == original.gallery.ids
    )


def test_clear_distinguishes_retained_records_from_deleted(local: Session) -> None:
    from onyx.db.models import Integration, UserProject

    user = create_test_user(local, "retained")
    seed = WorkspaceSeedRequest(scope="all", action="seed", preset="populated")
    initial = workspace.change_workspace(local, user, seed)
    integration = local.get_one(Integration, int(initial.ids["integrations"][0]))
    integration.name = "Keep this example"
    project = local.get_one(UserProject, int(initial.ids["projects"][0]))
    project.name = "Keep this project"
    local.flush()
    cleared = workspace.change_workspace(
        local, user, seed.model_copy(update={"action": "clear"})
    )
    assert cleared.retained["integrations"] == [str(integration.id)]
    assert cleared.retained["projects"] == [str(project.id)]
    assert initial.ids["project_chats"][0] in cleared.retained["chats"]
    assert not any(cleared.ids.values())


def test_clear_and_replace_require_the_original_grant(local: Session) -> None:
    user = create_test_user(local, "scoped-clear")
    seed = WorkspaceSeedRequest(scope="all", action="seed", preset="populated")
    initial = workspace.change_workspace(local, user, seed)
    for update in ({"action": "clear"}, {"action": "reset"}, {"preset": "restricted"}):
        with pytest.raises(OnyxError):
            workspace.change_workspace(
                local, user, seed.model_copy(update=update), allowed=set()
            )
        assert workspace.workspace_status(local, user) == initial


def test_service_account_cannot_access_demo_workspace(local: Session) -> None:
    from onyx.db.enums import AccountType

    user = create_test_user(
        local,
        "service",
        account_type=AccountType.SERVICE_ACCOUNT,
        assign_default_group=False,
    )
    with pytest.raises(OnyxError):
        workspace.workspace_status(local, user)
    with pytest.raises(OnyxError):
        workspace.change_workspace(local, user, DemoCommand(id="chat", action="create"))


def test_confirmation_cannot_overwrite_a_replacement_workspace(local: Session) -> None:
    user = create_test_user(local, "reviewed-generation")
    seed = WorkspaceSeedRequest(scope="automations", action="seed", preset="populated")
    reviewed = workspace.change_workspace(local, user, seed)
    replacement = workspace.change_workspace(
        local, user, seed.model_copy(update={"action": "reset"})
    )
    for action in ("clear", "reset", "seed"):
        stale = WorkspaceSeedRequest.model_validate(
            {
                "revision": reviewed.revision,
                "scope": "automations",
                "action": action,
                "preset": "degraded",
            }
        )
        with pytest.raises(OnyxError, match="changed"):
            workspace.change_workspace(local, user, stale)
        assert workspace.workspace_status(local, user) == replacement
    fresh = WorkspaceSeedRequest.model_validate(
        {
            "revision": replacement.revision,
            "scope": "automations",
            "action": "clear",
            "preset": "populated",
        }
    )
    assert not workspace.change_workspace(local, user, fresh).run_chats


@pytest.mark.parametrize("scope", ["projects", "plugins", "automations"])
def test_confirmations_track_repairs_even_when_counts_do_not_change(
    local: Session, scope: str
) -> None:
    from uuid import UUID

    from onyx.db.models import Plugin
    from onyx.db.skill import delete_skill

    user = create_test_user(local, "repair-generation")
    seed = WorkspaceSeedRequest.model_validate(
        {"scope": scope, "action": "seed", "preset": "populated"}
    )
    reviewed = workspace.change_workspace(local, user, seed)
    if scope == "plugins":
        delete_skill(local.get_one(Plugin, UUID(reviewed.ids[scope][0])), local)
    else:
        chat = (
            UUID(reviewed.ids["project_chats"][0])
            if scope == "projects"
            else next(iter(reviewed.run_chats.values()))
        )
        local.get_one(ChatSession, chat).deleted = True
    local.flush()
    repaired = workspace.change_workspace(local, user, seed)
    assert workspace.change_workspace(local, user, seed) == repaired
    stale = seed.model_copy(update={"action": "clear", "revision": reviewed.revision})
    with pytest.raises(OnyxError, match="changed"):
        workspace.change_workspace(local, user, stale)
    assert workspace.workspace_status(local, user) == repaired


def test_automation_views_share_schedule_and_history(local: Session) -> None:
    from onyx.db.enums import ScheduledTaskRunStatus, ScheduledTaskStatus
    from onyx.server.features.scheduled_tasks.models import TaskIntegrationProblemKind

    user = create_test_user(local, "automation-views")
    before = _worker_rows(local)
    seed = WorkspaceSeedRequest(scope="automations", action="seed", preset="large")
    state = workspace.change_workspace(local, user, seed)
    tasks = state.automations
    assert {task.status for task in tasks} == set(ScheduledTaskStatus)
    assert {task.last_run.status for task in tasks if task.last_run} == set(
        ScheduledTaskRunStatus
    )
    assert {
        task.editor_state.mode if task.editor_state else None for task in tasks
    } == {"advanced", "daily_weekly", "interval", None}
    assert {issue.kind for task in tasks for issue in task.integration_problems} == set(
        TaskIntegrationProblemKind
    )
    for task in tasks:
        if task.last_run:
            assert (
                len(task.history)
                == len({run.id for run in task.history})
                == (1 if task.status == ScheduledTaskStatus.COMPLETED else 41)
            )
            assert task.last_run == task.history[0]
            for run in task.history:
                assert run.status.is_terminal() == (run.finished_at is not None)
                assert run.chat_session_id == (
                    str(state.run_chats[task.id])
                    if run.status == ScheduledTaskRunStatus.SUCCEEDED
                    else None
                )
        else:
            assert not task.history
    task = next(
        task
        for task in tasks
        if task.last_run and task.last_run.status == ScheduledTaskRunStatus.CANCELLED
    )
    assert task.status == ScheduledTaskStatus.PAUSED
    resumed = workspace.change_workspace(
        local, user, DemoCommand(id=task.id, action="resume", revision=state.revision)
    )
    active = next(row for row in resumed.automations if row.id == task.id)
    assert active.status == ScheduledTaskStatus.ACTIVE
    assert active.history == task.history
    ran = workspace.change_workspace(
        local, user, DemoCommand(id=task.id, action="run", revision=resumed.revision)
    )
    updated = next(row for row in ran.automations if row.id == task.id)
    assert updated.history[1:] == active.history
    assert updated.last_run == updated.history[0]
    assert updated.last_run.chat_session_id == str(ran.runs[0].chat_session_id)
    assert _worker_rows(local) == before


def test_saved_automation_choices_survive_reload_and_report_repair(
    local: Session,
) -> None:
    from onyx.db.enums import ScheduledTaskStatus
    from onyx.db.models import KVStore
    from onyx.db.seeding.automations import AUTOMATIONS
    from onyx.db.seeding.models import DemoRecord

    user = create_test_user(local, "saved-automations")
    before = _worker_rows(local)
    seed = WorkspaceSeedRequest(scope="automations", action="seed", preset="populated")
    initial = workspace.change_workspace(local, user, seed)
    key = f"dev/workspace/{user.id}"
    stored = local.get_one(KVStore, key)
    # The workspace persisted task choices in records before it exposed schedules.
    choices = {"dev-task-0": "Paused", "dev-task-2": "Ready"}
    original = workspace._Preview.model_validate(stored.value)
    original.records = [
        DemoRecord(
            scope="automations",
            category="Automations",
            id=task_id,
            title=task.name,
            detail=task.prompt,
            state=choices.get(task_id, ""),
        )
        for task_id, task in AUTOMATIONS.items()
    ]
    fields = {"revision", "profiles", "runs", "run_chats", "snapshots", "records"}
    stored.value = original.model_dump(mode="json", include=fields)
    local.commit()
    restored = workspace.workspace_status(local, user)
    tasks = {row.id: row for row in restored.automations}
    assert list(tasks) == restored.ids["automations"]
    assert tasks["dev-task-0"].status == ScheduledTaskStatus.PAUSED
    assert tasks["dev-task-2"].status == ScheduledTaskStatus.ACTIVE
    assert restored.run_chats == initial.run_chats
    assert restored.automations[0].updated_at == initial.automations[0].updated_at
    assert workspace.change_workspace(local, user, seed) == restored
    changed = workspace.change_workspace(
        local,
        user,
        DemoCommand(id="dev-task-0", action="resume", revision=restored.revision),
    )
    assert changed.automations[0].status == ScheduledTaskStatus.ACTIVE
    stored = local.get_one(KVStore, key)
    saved = workspace._Preview.model_validate(stored.value)
    assert next(row.state for row in saved.records if row.id == "dev-task-0") == "Ready"
    # A write from an older checkout retains only its known fields.
    stored.value = saved.model_dump(mode="json", include=fields)
    local.commit()
    assert workspace.workspace_status(local, user) == changed

    workspace.change_workspace(
        local, user, seed.model_copy(update={"scope": "admin", "action": "reset"})
    )
    for chat in restored.run_chats.values():
        local.get_one(ChatSession, chat).deleted = True
    local.flush()
    missing = workspace.workspace_status(local, user)
    assert not missing.run_chats
    assert all(
        run.chat_session_id is None
        for task in missing.automations
        for run in task.history
    )
    repaired = workspace.change_workspace(local, user, seed)
    assert [row.updated_at for row in repaired.automations] == [
        row.updated_at for row in restored.automations
    ]
    assert [row.status for row in repaired.automations] == [
        row.status for row in changed.automations
    ]
    assert not set(repaired.run_chats.values()).intersection(
        restored.run_chats.values()
    )
    assert _worker_rows(local) == before
