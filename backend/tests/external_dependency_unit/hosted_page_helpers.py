"""Helpers of the tests of hosted pages and of the automations that refresh
them: a hosted page of a user, a sandbox turn, and a tool call."""

from collections.abc import Callable
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.agents.models import RunStatus
from onyx.agents.tools import ToolInvocation
from onyx.background.celery.tasks.scheduled_tasks import tasks as dispatch_tasks
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db import hosted_page
from onyx.db import scheduled_task as scheduled_task_db
from onyx.db.chat import save_chat_artifact
from onyx.db.hosted_page import host_own_chat_artifact__no_commit
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatMessage,
    ChatSession,
    ScheduledTask,
    ScheduledTaskRun,
    User,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.scheduled_tasks import executor, operations
from onyx.scheduled_tasks.models import TaskCreate
from onyx.server.features.sandbox.models import HarnessSandboxRef
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.sandbox import page_data_tools, page_tools
from onyx.tools.tool_implementations.sandbox.models import ArtifactAtPath
from onyx.tools.tool_implementations.sandbox.sandbox_tools import SandboxTool
from onyx.tools.tool_implementations.sandbox.shapes import SHELL_SHAPES
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from tests.external_dependency_unit.scheduled_tasks.test_chat_runs import (
    _run_with_response,
)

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
