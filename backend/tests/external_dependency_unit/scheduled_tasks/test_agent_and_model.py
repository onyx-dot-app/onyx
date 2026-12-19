"""A run uses the agent and the model of its task, and fails when the owner
can no longer use them."""

import contextvars
from collections.abc import Generator
from datetime import datetime
from threading import Thread
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import create_chat_session__no_commit
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.llm import remove_llm_provider, upsert_llm_provider
from onyx.db.models import (
    ChatSession,
    ModelConfiguration,
    Notification,
    Persona,
    ScheduledTask,
    ScheduledTaskRun,
    User,
)
from onyx.db.scheduled_task import create_scheduled_task, get_run, insert_run
from onyx.error_handling.exceptions import OnyxError
from onyx.scheduled_tasks import executor, operations
from onyx.scheduled_tasks.agent_choice import (
    AGENT_UNAVAILABLE,
    MODEL_UNAVAILABLE,
    agent_or_model_problem,
    check_run_agent_and_model,
    task_llm_override,
)
from onyx.server.manage.llm.models import (
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.agent_sharing_helpers import create_test_persona


@pytest.fixture
def owner(
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> User:
    return make_test_user("scheduled_agent_owner")


@pytest.fixture
def cleanup(db_session: Session, owner: User) -> Generator[list[object], None, None]:
    """Collects the personas and providers that a test makes."""
    made: list[object] = []
    try:
        yield made
    finally:
        db_session.rollback()
        db_session.execute(
            delete(ScheduledTask).where(ScheduledTask.user_id == owner.id)
        )
        db_session.execute(delete(Notification).where(Notification.user_id == owner.id))
        db_session.execute(delete(ChatSession).where(ChatSession.user_id == owner.id))
        db_session.commit()
        for row in made:
            if isinstance(row, Persona):
                db_session.delete(row)
            else:
                remove_llm_provider(db_session, int(str(row)))
        db_session.commit()


def _model(
    db_session: Session,
    made: list[object],
    *,
    is_public: bool = True,
    provider_name: str = "anthropic",
    model_name: str = "claude-haiku-4-5",
) -> int:
    provider = upsert_llm_provider(
        LLMProviderUpsertRequest(
            name=f"task-model-{uuid4().hex[:8]}",
            provider=provider_name,
            api_key="sk-ant-not-used",
            api_key_changed=True,
            is_public=is_public,
            model_configurations=[
                ModelConfigurationUpsertRequest(name=model_name, is_enabled=True)
            ],
        ),
        db_session,
    )
    db_session.commit()
    made.append(provider.id)
    return db_session.scalars(
        select(ModelConfiguration.id).where(
            ModelConfiguration.llm_provider_id == provider.id
        )
    ).one()


def _task_and_run(
    db_session: Session,
    owner: User,
    persona_id: int | None = None,
    model_configuration_id: int | None = None,
) -> tuple[ScheduledTask, ScheduledTaskRun]:
    task = create_scheduled_task(
        db_session=db_session,
        user_id=owner.id,
        name="Daily digest",
        prompt="Summarize my day",
        rrule="DTSTART:20260101T000000\nRRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        timezone="UTC",
        editor_mode="advanced",
        persona_id=persona_id,
        model_configuration_id=model_configuration_id,
    )
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()
    return task, run


def _execute(db_session: Session, run: ScheduledTaskRun) -> list[object]:
    """Run once with the turn captured; give the turns."""
    turns: list[object] = []
    with patch(
        "onyx.scheduled_tasks.executor.run_chat_turn",
        lambda **kwargs: turns.append(kwargs),
    ):
        executor.run_scheduled_task_logic(run.id)
    db_session.expire_all()
    return turns


def test_a_run_chats_with_the_agent_and_the_model_of_its_task(
    db_session: Session, owner: User, cleanup: list[object]
) -> None:
    agent = create_test_persona(db_session, owner=owner)
    cleanup.append(agent)
    model_id = _model(db_session, cleanup)
    _, run = _task_and_run(db_session, owner, agent.id, model_id)

    assert len(_execute(db_session, run)) == 1
    assert run.status == ScheduledTaskRunStatus.RUNNING
    chat = db_session.get_one(ChatSession, run.chat_session_id)
    assert chat.persona_id == agent.id
    # The chat keeps the model, so its turns and follow-ups use it.
    assert chat.llm_override is not None
    assert chat.llm_override.model_configuration_id == model_id
    # The web composer restores this field, so a follow-up keeps the model.
    assert chat.current_alternate_model is not None
    assert chat.current_alternate_model.endswith(f"__claude-haiku-4-5__mc:{model_id}")


@pytest.mark.parametrize(
    "lost",
    [
        "agent",
        "model",
        "model_off",
        # A provider sync deletes a retired model; the task keeps its id.
        "model_deleted",
        # With no task model, a run uses the agent's model; a chat falls back
        # to the default model, a run fails.
        "agent_model",
        "agent_model_off",
    ],
)
def test_a_run_with_an_agent_or_model_the_owner_cannot_use_fails_and_pauses(
    db_session: Session, owner: User, cleanup: list[object], lost: str
) -> None:
    model_id = _model(
        db_session, cleanup, is_public=lost not in ("model", "agent_model")
    )
    db_session.get_one(ModelConfiguration, model_id).is_enabled = not lost.endswith(
        "_off"
    )
    agent = create_test_persona(db_session, owner=None if lost == "agent" else owner)
    cleanup.append(agent)
    if lost.startswith("agent_model"):
        agent.default_model_configuration_id = model_id
    task_model = model_id if lost.startswith("model") else None
    task, run = _task_and_run(
        db_session, owner, agent.id if lost.startswith("agent") else None, task_model
    )
    if lost == "model_deleted":
        db_session.execute(
            delete(ModelConfiguration).where(ModelConfiguration.id == model_id)
        )
        db_session.commit()

    assert _execute(db_session, run) == []
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.chat_session_id is None
    assert run.error_class == ScheduledTaskErrorClass.AGENT_OR_MODEL_UNAVAILABLE
    assert run.error_detail == (
        AGENT_UNAVAILABLE if lost == "agent" else MODEL_UNAVAILABLE
    )
    assert task.status == ScheduledTaskStatus.PAUSED
    assert task.model_configuration_id == task_model


@pytest.mark.parametrize(
    ("provider_name", "model_name", "on_agent"),
    [
        ("elevenlabs", "eleven_multilingual_v2", False),
        ("openai", "gpt-image-1", False),
        ("openai", "gpt-image-1", True),
    ],
)
def test_a_save_refuses_a_model_that_cannot_chat(
    db_session: Session,
    owner: User,
    cleanup: list[object],
    provider_name: str,
    model_name: str,
    on_agent: bool,
) -> None:
    """A voice or an image model cannot chat, so each run would fail. The
    check covers the task's model and, with no task model, the agent's."""
    model_id = _model(
        db_session, cleanup, provider_name=provider_name, model_name=model_name
    )
    agent = create_test_persona(db_session, owner=owner)
    cleanup.append(agent)
    if on_agent:
        agent.default_model_configuration_id = model_id
        db_session.commit()

    assert (
        agent_or_model_problem(
            db_session, owner, agent.id, None if on_agent else model_id
        )
        == MODEL_UNAVAILABLE
    )


def test_the_detail_names_only_a_model_that_the_owner_can_use(
    db_session: Session, owner: User, cleanup: list[object]
) -> None:
    """The editor shows a model without a name as unavailable."""
    names = [
        operations.get_task(
            db_session,
            owner,
            _task_and_run(
                db_session, owner, None, _model(db_session, cleanup, is_public=public)
            )[0].id,
        ).model_name
        for public in (True, False)
    ]

    assert names[0] is not None
    assert names[1] is None


def test_a_model_deleted_after_the_run_starts_fails_the_turn(
    db_session: Session, owner: User, cleanup: list[object]
) -> None:
    """The start checks the model, then the turn selects it. A model deleted
    between the two fails the run; the turn does not fall back."""
    model_id = _model(db_session, cleanup)
    task, run = _task_and_run(db_session, owner, None, model_id)
    start_run = executor._start_run

    def start_then_delete_model(
        run_id: UUID, fire_at: datetime | None = None
    ) -> tuple[User, UUID, str, str] | None:
        started = start_run(run_id, fire_at)
        db_session.execute(
            delete(ModelConfiguration).where(ModelConfiguration.id == model_id)
        )
        db_session.commit()
        return started

    with (
        patch.object(executor, "_start_run", start_then_delete_model),
        patch("onyx.chat.process_message._select_models") as select_models,
    ):
        executor.run_scheduled_task_logic(run.id)
    db_session.expire_all()

    select_models.assert_not_called()
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.chat_session_id is not None
    assert run.error_class == ScheduledTaskErrorClass.AGENT_OR_MODEL_UNAVAILABLE
    assert run.error_detail == MODEL_UNAVAILABLE
    assert task.status == ScheduledTaskStatus.PAUSED


def test_a_turn_check_waits_for_an_edit_and_pauses_the_task(
    db_session: Session, owner: User, cleanup: list[object]
) -> None:
    """The pause skips a task that another transaction holds, and nothing
    retries it after the run fails, so the turn check waits for the task."""
    private_model = _model(db_session, cleanup, is_public=False)
    task, run = _task_and_run(db_session, owner, None, private_model)
    chat = create_chat_session__no_commit(
        db_session,
        description=task.name,
        user_id=owner.id,
        persona_id=DEFAULT_PERSONA_ID,
        llm_override=task_llm_override(private_model),
    )
    db_session.flush()
    run.chat_session_id = chat.id
    run.status = ScheduledTaskRunStatus.RUNNING
    db_session.commit()
    run_id, chat_id = run.id, chat.id

    def turn() -> None:
        with (
            get_session_with_current_tenant() as turn_session,
            pytest.raises(OnyxError),
        ):
            check_run_agent_and_model(
                turn_session,
                turn_session.get_one(User, owner.id),
                turn_session.get_one(ChatSession, chat_id),
                get_run(db_session=turn_session, run_id=run_id),
                None,
            )

    with get_session_with_current_tenant() as edit_session:
        # An edit holds the task row as `get_scheduled_task(lock=True)` does.
        edit_session.execute(
            select(ScheduledTask)
            .where(ScheduledTask.id == task.id)
            .with_for_update(key_share=True)
        )
        thread = Thread(target=contextvars.copy_context().run, args=(turn,))
        thread.start()
        # The check waits for the edit; without the task lock it ends now.
        thread.join(timeout=1)
        edit_session.commit()
    thread.join(timeout=10)
    db_session.expire_all()

    assert not thread.is_alive()
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert task.status == ScheduledTaskStatus.PAUSED
