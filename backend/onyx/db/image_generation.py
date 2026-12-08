from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from onyx.db.enums import LLMModelFlowType, ModelRole
from onyx.db.models import (
    LLMModelFlow,
    LLMProvider,
    ModelConfiguration,
    ModelRoleAssignment,
)

# The image model a provisioned tenant's OpenAI provider selects.
DEFAULT_IMAGE_MODEL_NAME = "gpt-image-2.5-flare"


def set_default_image_model__no_commit(
    db_session: Session, model_configuration_id: int
) -> None:
    db_session.execute(
        insert(ModelRoleAssignment)
        .values(
            role=ModelRole.IMAGE_GENERATION,
            model_configuration_id=model_configuration_id,
        )
        .on_conflict_do_update(
            index_elements=[ModelRoleAssignment.role],
            set_={"model_configuration_id": model_configuration_id},
        )
    )


def fetch_default_image_model_configuration_id(db_session: Session) -> int | None:
    """The model that holds the IMAGE_GENERATION role, if any."""
    return db_session.scalar(
        select(ModelRoleAssignment.model_configuration_id).where(
            ModelRoleAssignment.role == ModelRole.IMAGE_GENERATION
        )
    )


def fetch_default_image_model(db_session: Session) -> ModelConfiguration | None:
    """The model that holds the IMAGE_GENERATION role, with its provider and
    the provider's models loaded, or None when image generation is off."""
    return db_session.scalar(
        select(ModelConfiguration)
        .join(
            ModelRoleAssignment,
            ModelRoleAssignment.model_configuration_id == ModelConfiguration.id,
        )
        .where(ModelRoleAssignment.role == ModelRole.IMAGE_GENERATION)
        .options(
            selectinload(ModelConfiguration.llm_provider).selectinload(
                LLMProvider.model_configurations
            )
        )
    )


def add_image_generation_flow__no_commit(
    db_session: Session, model_configuration_id: int
) -> None:
    """Give a model the image generation capability, which a model needs to
    hold the IMAGE_GENERATION role."""
    db_session.execute(
        insert(LLMModelFlow)
        .values(
            llm_model_flow_type=LLMModelFlowType.IMAGE_GENERATION,
            model_configuration_id=model_configuration_id,
        )
        .on_conflict_do_nothing()
    )
    # The insert bypasses a loaded model's flows; a role check later in this
    # session must see the new one.
    model_configuration = db_session.get(ModelConfiguration, model_configuration_id)
    if model_configuration is not None:
        db_session.expire(model_configuration, ["llm_model_flows"])
