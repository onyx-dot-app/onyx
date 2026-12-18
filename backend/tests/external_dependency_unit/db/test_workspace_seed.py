from collections.abc import Generator
from unittest.mock import patch

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from onyx.db.models import (
    ActionApproval,
    ApprovalRequest,
    ChatInput,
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
from onyx.db.seeding import catalog, chat_history_seeding, workspace
from onyx.db.seeding.models import DemoTransition, WorkspaceSeedRequest
from tests.external_dependency_unit.conftest import create_test_user


@pytest.fixture
def local(db_session: Session) -> Generator[Session]:
    with (
        Session(db_session.connection(), join_transaction_mode="rollback_only") as db,
        patch.object(chat_history_seeding, "LOCAL_SEEDING", True),
        patch.object(catalog, "LOCAL_SEEDING", True),
        patch.object(workspace, "has_global_permission", return_value=True),
        patch(
            "celery.Celery.send_task", side_effect=AssertionError("Dispatched a worker")
        ),
        patch(
            "socket.socket.connect", side_effect=AssertionError("Opened a connection")
        ),
        patch("litellm.completion", side_effect=AssertionError("Called an LLM")),
        patch("litellm.acompletion", side_effect=AssertionError("Called an LLM")),
    ):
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
    for transition in [
        DemoTransition(id="connector-1", action="retry"),
        DemoTransition(id="connector-1", action="cancel"),
        DemoTransition(id="dev-task-1", action="retry"),
        DemoTransition(id="dev-task-1", action="resume"),
        DemoTransition(id="dev-task-1", action="resume"),
        DemoTransition(id="dev-task-1", action="approve"),
    ]:
        workspace.change_workspace(db, user, transition)
        assert _worker_rows(db) == before
    with pytest.raises(ValueError):
        workspace.change_workspace(
            db, other, DemoTransition(id="dev-task-1", action="run")
        )
    cleared = workspace.change_workspace(
        db, user, request.model_copy(update={"preset": "empty"})
    )
    assert not cleared.records and not cleared.profiles and not cleared.history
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
        patch.object(chat_history_seeding, "LOCAL_SEEDING", False),
        pytest.raises(ValueError, match="local"),
    ):
        workspace.change_workspace(
            local,
            user,
            WorkspaceSeedRequest(scope="all", action="seed", preset="large"),
        )


def test_workspace_api_only_accepts_recorded_actions(local: Session) -> None:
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
            ("admin", "connector-1", "retry"),
            ("automations", "dev-task-0", "run"),
        ]:
            response = client.post(
                "/dev/workspace",
                json={"scope": scope, "preset": "populated", "action": "seed"},
            )
            assert response.status_code == 200, response.text
            command = {"id": key, "action": action}
            for extra in [
                {"url": "https://example.invalid"},
                {"prompt": "test"},
                {"action": "execute"},
            ]:
                assert (
                    client.post("/dev/workspace", json={**command, **extra}).status_code
                    == 422
                )
            changed = client.post("/dev/workspace", json=command)
            assert changed.status_code == 200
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


def test_chat_only_seed_supports_recorded_approvals(local: Session) -> None:
    user = create_test_user(local, "gallery-workspace")
    chat_history_seeding.dev_chat_history(local, user.id, "seed")
    request = DemoTransition(id="approval", action="approve")
    result = workspace.change_workspace(local, user, request)
    assert any(
        row.id == "approval" and row.state == "Succeeded" for row in result.records
    )
    chat_history_seeding.dev_chat_history(local, user.id, "clear")
    with pytest.raises(ValueError):
        workspace.change_workspace(
            local, user, DemoTransition(id="agent", action="cancel")
        )
