"""A run uses the agent and the model of its task, and the defaults when the
owner can no longer use them."""

from collections.abc import Generator
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.enums import ScheduledTaskRunStatus, ScheduledTaskTriggerSource
from onyx.db.llm import remove_llm_provider, upsert_llm_provider
from onyx.db.models import (
    ChatSession,
    ModelConfiguration,
    Persona,
    ScheduledTask,
    ScheduledTaskRun,
    User,
)
from onyx.db.scheduled_task import create_scheduled_task, insert_run
from onyx.llm.factory import get_llm_for_persona
from onyx.scheduled_tasks import executor, operations
from onyx.scheduled_tasks.agent_choice import MODEL_UNAVAILABLE, agent_or_model_problem
from onyx.server.manage.llm.models import (
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)
from tests.common.models import CI_OPENAI_MODEL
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


@pytest.mark.usefixtures("default_llm_provider")
@pytest.mark.parametrize("lost", ["agent", "model_deleted"])
def test_a_run_whose_agent_or_model_is_gone_runs_with_the_defaults(
    db_session: Session, owner: User, cleanup: list[object], lost: str
) -> None:
    """A run does not fail for a lost agent or a deleted model: it chats with
    the default agent, and model selection gives the default model."""
    model_id = _model(db_session, cleanup)
    agent = create_test_persona(db_session, owner=None if lost == "agent" else owner)
    cleanup.append(agent)
    _, run = _task_and_run(db_session, owner, agent.id, model_id)
    if lost == "model_deleted":
        db_session.execute(
            delete(ModelConfiguration).where(ModelConfiguration.id == model_id)
        )
        db_session.commit()

    assert len(_execute(db_session, run)) == 1
    assert run.status == ScheduledTaskRunStatus.RUNNING
    chat = db_session.get_one(ChatSession, run.chat_session_id)
    if lost == "agent":
        assert chat.persona_id == DEFAULT_PERSONA_ID
    else:
        assert chat.persona_id == agent.id
        llm = get_llm_for_persona(
            persona=chat.persona,
            user=owner,
            user_defaults=None,
            llm_override=chat.llm_override,
        )
        assert llm.config.model_name == CI_OPENAI_MODEL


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
    """The detail gives no name of a model that the owner cannot use."""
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
