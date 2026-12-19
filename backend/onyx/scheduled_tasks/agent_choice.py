"""The access check of a task's agent and model, at save and at each run."""

from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import LLMModelFlowType, Permission, ScheduledTaskErrorClass
from onyx.db.llm import (
    can_user_access_llm_provider,
    fetch_persona_with_groups,
    fetch_user_group_ids,
)
from onyx.db.model_configuration import fetch_model_configuration_by_id
from onyx.db.models import ChatSession, ScheduledTaskRun, User
from onyx.db.persona import user_can_access_persona
from onyx.db.scheduled_task import (
    CHAT_IN_FLIGHT,
    fail_and_pause_run__no_commit,
    get_run,
    lock_task_of_run,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.constants import VOICE_ONLY_PROVIDER_NAMES
from onyx.llm.override_models import LLMOverride

AGENT_UNAVAILABLE = (
    "You cannot use the agent of this automation. "
    "Choose another agent in the automation settings."
)
MODEL_UNAVAILABLE = (
    "You cannot use the model of this automation. "
    "Choose another model in the automation settings."
)


def agent_or_model_problem(
    db_session: Session,
    user: User,
    persona_id: int | None,
    model_configuration_id: int | None,
) -> str | None:
    """Why `user` cannot run a task with this agent and model, or None.
    The checks are those of a chat send, but a model that the user cannot
    use is a problem here, not a fall back to the default model. With no
    model, the run uses the agent's model, so that model gets the checks."""
    if (
        persona_id is not None
        and persona_id != DEFAULT_PERSONA_ID
        and not user_can_access_persona(db_session, persona_id, user)
    ):
        return AGENT_UNAVAILABLE
    persona = fetch_persona_with_groups(db_session, persona_id or DEFAULT_PERSONA_ID)
    if model_configuration_id is None and persona is not None:
        model_configuration_id = persona.default_model_configuration_id
    if model_configuration_id is None:
        return None
    model = fetch_model_configuration_by_id(db_session, model_configuration_id)
    if (
        model is None
        or not model.is_enabled
        or model.llm_provider is None
        # A run is a chat turn, so a model that cannot chat (a voice or an
        # image model) would fail each run.
        or model.llm_provider.provider in VOICE_ONLY_PROVIDER_NAMES
        or LLMModelFlowType.CHAT not in model.llm_model_flow_types
    ):
        return MODEL_UNAVAILABLE
    if not can_user_access_llm_provider(
        model.llm_provider,
        fetch_user_group_ids(db_session, user),
        persona,
        has_global_permission(user, Permission.MANAGE_LLMS),
    ):
        return MODEL_UNAVAILABLE
    return None


def check_run_agent_and_model(
    db_session: Session,
    user: User,
    chat_session: ChatSession,
    run: ScheduledTaskRun | None,
    llm_override: LLMOverride | None,
) -> None:
    """Refuse a turn of an in-flight run's chat whose agent or model the
    owner cannot use, and fail the run and pause its task, as at run start.
    A run starts each of its turns (the first, an approval resume, a Connect
    follow-up), so none of them falls back to another model. Other chats
    keep the fall back of model selection."""
    if run is None or run.status not in CHAT_IN_FLIGHT:
        return
    override = llm_override or chat_session.llm_override
    problem = agent_or_model_problem(
        db_session,
        user,
        chat_session.persona_id,
        override.model_configuration_id if override else None,
    )
    if problem is None:
        return
    # The turn rolls back its own transaction, so the run fails in another.
    # The task lock comes first, as at run start: the pause skips a task that
    # another transaction holds, and nothing retries it for a failed run.
    with get_session_with_current_tenant() as run_session:
        lock_task_of_run(run_session, run.id)
        locked_run = get_run(db_session=run_session, run_id=run.id, for_update=True)
        if locked_run.status in CHAT_IN_FLIGHT:
            fail_and_pause_run__no_commit(
                run_session,
                locked_run,
                ScheduledTaskErrorClass.AGENT_OR_MODEL_UNAVAILABLE,
                problem,
            )
            run_session.commit()
    raise OnyxError(OnyxErrorCode.INSUFFICIENT_PERMISSIONS, problem)


def task_llm_override(model_configuration_id: int | None) -> LLMOverride | None:
    """The chat override that runs a task's model; None uses the agent's."""
    if model_configuration_id is None:
        return None
    return LLMOverride(model_configuration_id=model_configuration_id)


def task_picker_model(
    db_session: Session, model_configuration_id: int | None
) -> str | None:
    """The task's model in the chat's `current_alternate_model` form
    (name__provider__model__mc:id). The web composer restores the model of a
    chat from this field, so a follow-up in a run chat keeps the task's model."""
    if model_configuration_id is None:
        return None
    model = fetch_model_configuration_by_id(db_session, model_configuration_id)
    if model is None or model.llm_provider is None:
        return None
    provider = model.llm_provider
    return f"{provider.name}__{provider.provider}__{model.name}__mc:{model.id}"
