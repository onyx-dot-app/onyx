"""The agent and model of a task: the check at save, and the choice of a run."""

from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.enums import LLMModelFlowType, Permission
from onyx.db.llm import (
    can_user_access_llm_provider,
    fetch_persona_with_groups,
    fetch_user_group_ids,
)
from onyx.db.model_configuration import fetch_model_configuration_by_id
from onyx.db.models import User
from onyx.db.persona import user_can_access_persona
from onyx.llm.constants import VOICE_ONLY_PROVIDER_NAMES
from onyx.llm.override_models import LLMOverride

AGENT_UNAVAILABLE = "You cannot use this agent. Select another agent."
MODEL_UNAVAILABLE = "You cannot use this model. Select another model."


def agent_or_model_problem(
    db_session: Session,
    user: User,
    persona_id: int | None,
    model_configuration_id: int | None,
) -> str | None:
    """Why `user` cannot save a task with this agent and model, or None.
    The checks are those of a chat send, but a model that the user cannot
    use is refused here, not a fall back to the default model. With no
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


def task_run_persona_id(db_session: Session, user: User, persona_id: int | None) -> int:
    """The agent of a run: the task's agent, else the default agent when the
    task has none or the owner can no longer use it."""
    if persona_id is None or not user_can_access_persona(db_session, persona_id, user):
        return DEFAULT_PERSONA_ID
    return persona_id


def task_llm_override(model_configuration_id: int | None) -> LLMOverride | None:
    """The chat override that runs a task's model; None uses the agent's.
    Model selection falls back to the default model when the owner cannot
    use this model or it is gone."""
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
