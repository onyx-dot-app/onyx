import hashlib
import re

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from onyx.db.enums import LLMModelFlowType, ModelRole
from onyx.db.model_configuration import (
    fetch_model_configuration_by_provider_id_and_name,
)
from onyx.db.models import (
    ImageGenerationConfig,
    LLMModelFlow,
    LLMProvider,
    ModelConfiguration,
    ModelRoleAssignment,
)
from onyx.llm.model_capabilities import get_max_input_tokens
from onyx.utils.logger import setup_logger

logger = setup_logger()

DEFAULT_IMAGE_PROVIDER_ID = "openai_gpt_image_2_5_flare"
DEFAULT_IMAGE_MODEL_NAME = "gpt-image-2.5-flare"
DEFAULT_IMAGE_PROVIDER = "openai"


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


def move_default_image_model__no_commit(
    db_session: Session,
    from_model_configuration_id: int,
    to_model_configuration_id: int,
) -> None:
    """Moves the IMAGE_GENERATION role to another model, only if it still holds
    `from_model_configuration_id`, so a concurrent default change wins."""
    db_session.execute(
        update(ModelRoleAssignment)
        .where(
            ModelRoleAssignment.role == ModelRole.IMAGE_GENERATION,
            ModelRoleAssignment.model_configuration_id == from_model_configuration_id,
        )
        .values(model_configuration_id=to_model_configuration_id)
    )


def _clear_default_image_model__no_commit(
    db_session: Session, model_configuration_id: int
) -> None:
    db_session.execute(
        delete(ModelRoleAssignment).where(
            ModelRoleAssignment.role == ModelRole.IMAGE_GENERATION,
            ModelRoleAssignment.model_configuration_id == model_configuration_id,
        )
    )


def fetch_default_image_model_configuration_id(db_session: Session) -> int | None:
    """The model that holds the IMAGE_GENERATION role, if any."""
    return db_session.scalar(
        select(ModelRoleAssignment.model_configuration_id).where(
            ModelRoleAssignment.role == ModelRole.IMAGE_GENERATION
        )
    )


def add_image_generation_flow__no_commit(
    db_session: Session, model_configuration_id: int
) -> None:
    """Give a model the image generation capability, which every model behind
    an image generation config needs to hold the IMAGE_GENERATION role."""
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


def create_image_generation_config__no_commit(
    db_session: Session,
    image_provider_id: str,
    model_configuration_id: int,
    is_default: bool = False,
    llm_provider_owned: bool = True,
) -> ImageGenerationConfig:
    """Create a new image generation config."""
    new_config = ImageGenerationConfig(
        image_provider_id=image_provider_id,
        model_configuration_id=model_configuration_id,
        llm_provider_owned=llm_provider_owned,
    )
    db_session.add(new_config)
    db_session.flush()
    add_image_generation_flow__no_commit(db_session, model_configuration_id)
    if is_default:
        set_default_image_model__no_commit(db_session, model_configuration_id)
    return new_config


def get_all_image_generation_configs(
    db_session: Session,
) -> list[ImageGenerationConfig]:
    """Get all image generation configs.

    Returns:
        List of all ImageGenerationConfig objects
    """
    stmt = select(ImageGenerationConfig)
    return list(db_session.scalars(stmt).all())


def get_image_generation_config(
    db_session: Session,
    image_provider_id: str,
) -> ImageGenerationConfig | None:
    """Get a single image generation config by image_provider_id with relationships loaded.

    Args:
        db_session: Database session
        image_provider_id: The image provider ID (primary key)

    Returns:
        The ImageGenerationConfig or None if not found
    """
    stmt = (
        select(ImageGenerationConfig)
        .where(ImageGenerationConfig.image_provider_id == image_provider_id)
        .options(
            selectinload(ImageGenerationConfig.model_configuration).selectinload(
                ModelConfiguration.llm_provider
            )
        )
    )
    return db_session.scalar(stmt)


def get_default_image_generation_config(
    db_session: Session,
) -> ImageGenerationConfig | None:
    """Get the default image generation config.

    Returns:
        The default ImageGenerationConfig or None if not set
    """
    stmt = (
        select(ImageGenerationConfig)
        .join(
            ModelRoleAssignment,
            ModelRoleAssignment.model_configuration_id
            == ImageGenerationConfig.model_configuration_id,
        )
        .where(ModelRoleAssignment.role == ModelRole.IMAGE_GENERATION)
        .options(
            selectinload(ImageGenerationConfig.model_configuration).selectinload(
                ModelConfiguration.llm_provider
            )
        )
    )
    return db_session.scalar(stmt)


def set_default_image_generation_config(
    db_session: Session,
    image_provider_id: str,
) -> None:
    """Set a config as the default (clears previous default).

    Args:
        db_session: Database session
        image_provider_id: The image provider ID to set as default

    Raises:
        ValueError: If config not found
    """
    # Locked, so a concurrent update_config commits first and its new model is
    # read here, not the model it deletes.
    new_default = db_session.get(
        ImageGenerationConfig, image_provider_id, with_for_update=True
    )
    if not new_default:
        raise ValueError(
            f"ImageGenerationConfig with image_provider_id {image_provider_id} not found"
        )

    set_default_image_model__no_commit(db_session, new_default.model_configuration_id)
    db_session.commit()


def unset_default_image_generation_config(
    db_session: Session,
    image_provider_id: str,
) -> None:
    """Unset a config as the default."""
    config = db_session.get(
        ImageGenerationConfig, image_provider_id, with_for_update=True
    )
    if not config:
        raise ValueError(
            f"ImageGenerationConfig with image_provider_id {image_provider_id} not found"
        )
    _clear_default_image_model__no_commit(db_session, config.model_configuration_id)
    db_session.commit()


def delete_image_generation_config__no_commit(
    db_session: Session,
    image_provider_id: str,
) -> None:
    """Delete an image generation config by image_provider_id."""
    config = db_session.get(ImageGenerationConfig, image_provider_id)
    if not config:
        raise ValueError(
            f"ImageGenerationConfig with image_provider_id {image_provider_id} not found"
        )

    _clear_default_image_model__no_commit(db_session, config.model_configuration_id)
    db_session.delete(config)
    db_session.flush()


def create_default_image_gen_config_from_api_key(
    db_session: Session,
    api_key: str,
    provider: str = DEFAULT_IMAGE_PROVIDER,
    image_provider_id: str = DEFAULT_IMAGE_PROVIDER_ID,
    model_name: str = DEFAULT_IMAGE_MODEL_NAME,
) -> ImageGenerationConfig | None:
    """Create default image gen config using an API key directly.

    This function is used during tenant provisioning to automatically create
    a default image generation config when an OpenAI provider is configured.

    Args:
        db_session: Database session
        api_key: API key for the LLM provider
        provider: Provider name (default: openai)
        image_provider_id: Static unique key for the config (default: openai_gpt_image_2_5_flare)
        model_name: Model name for image generation (default: gpt-image-2.5-flare)

    Returns:
        The created ImageGenerationConfig, or None if:
        - image_generation_config table already has records
    """
    # Check if any image generation configs already exist (optimization to avoid work)
    existing_configs = get_all_image_generation_configs(db_session)
    if existing_configs:
        logger.info("Image generation config already exists, skipping default creation")
        return None

    try:
        new_provider = LLMProvider(
            name=f"Image Gen - {image_provider_id}",
            provider=provider,
            api_key=api_key,
            api_base=None,
            api_version=None,
            deployment_name=None,
            is_public=True,
        )
        db_session.add(new_provider)
        db_session.flush()

        max_input_tokens = get_max_input_tokens(
            model_name=model_name,
            model_provider=provider,
        )

        model_config = ModelConfiguration(
            llm_provider_id=new_provider.id,
            name=model_name,
            is_visible=True,
            max_input_tokens=max_input_tokens,
        )
        db_session.add(model_config)
        db_session.flush()

        config = create_image_generation_config__no_commit(
            db_session=db_session,
            image_provider_id=image_provider_id,
            model_configuration_id=model_config.id,
            is_default=True,
        )

        db_session.commit()

        logger.info("Created default image generation config: %s", image_provider_id)

        return config

    except Exception:
        db_session.rollback()
        logger.exception(
            "Failed to create default image generation config %s", image_provider_id
        )
        return None


def is_model_used_for_image_generation(
    db_session: Session, llm_provider_id: int, model_name: str
) -> bool:
    """Whether an image generation config already points at this model. The
    default is held per model, so two configs must not share one."""
    return (
        db_session.scalar(
            select(ImageGenerationConfig.image_provider_id)
            .join(
                ModelConfiguration,
                ModelConfiguration.id == ImageGenerationConfig.model_configuration_id,
            )
            .where(
                ModelConfiguration.llm_provider_id == llm_provider_id,
                ModelConfiguration.name == model_name,
            )
            .limit(1)
        )
        is not None
    )


def linked_image_provider_id(llm_provider_id: int, model_name: str) -> str:
    """The id of the config that links a provider's model for image generation."""
    slug = re.sub(r"[^a-z0-9._-]+", "-", model_name.lower()).strip("-")
    digest = hashlib.sha256(model_name.encode()).hexdigest()[:8]
    return f"llm-{llm_provider_id}-{slug}-{digest}"


def link_image_generation_model__no_commit(
    db_session: Session,
    image_provider_id: str,
    llm_provider_id: int,
    model_name: str,
    is_default: bool = False,
    display_name: str | None = None,
    rename_existing: bool = False,
) -> ImageGenerationConfig:
    """Point a new image generation config at a model on an existing LLM
    provider. The provider's own credentials are used at call time. A model
    row created here takes `display_name`; an existing row takes it only with
    `rename_existing`, and keeps its name otherwise."""
    model_configuration = fetch_model_configuration_by_provider_id_and_name(
        db_session, llm_provider_id, model_name
    )
    if model_configuration is not None and rename_existing:
        model_configuration.display_name = display_name
    if model_configuration is None:
        model_configuration = ModelConfiguration(
            llm_provider_id=llm_provider_id,
            name=model_name,
            is_visible=False,
            display_name=display_name,
        )
        db_session.add(model_configuration)
        db_session.flush()

    return create_image_generation_config__no_commit(
        db_session=db_session,
        image_provider_id=image_provider_id,
        model_configuration_id=model_configuration.id,
        is_default=is_default,
        llm_provider_owned=False,
    )


def unlink_image_generation_model__no_commit(
    db_session: Session,
    config: ImageGenerationConfig,
) -> None:
    """Delete a linked config. The model row is removed only when nothing
    else uses it; the LLM provider is never touched."""
    model_configuration = config.model_configuration
    _clear_default_image_model__no_commit(db_session, model_configuration.id)
    db_session.delete(config)
    db_session.execute(
        delete(LLMModelFlow).where(
            LLMModelFlow.model_configuration_id == model_configuration.id,
            LLMModelFlow.llm_model_flow_type == LLMModelFlowType.IMAGE_GENERATION,
        )
    )
    db_session.flush()
    db_session.refresh(model_configuration)
    if not model_configuration.is_visible and not model_configuration.llm_model_flows:
        db_session.delete(model_configuration)
    db_session.flush()


def rename_image_generation_model__no_commit(
    config: ImageGenerationConfig, display_name: str | None
) -> None:
    """Sets the name a connected image model shows, on its model row. None
    shows the model's name."""
    config.model_configuration.display_name = display_name


def get_image_generation_configs_for_provider(
    db_session: Session, llm_provider_id: int
) -> list[ImageGenerationConfig]:
    """The image generation configs behind a provider's models."""
    return list(
        db_session.scalars(
            select(ImageGenerationConfig)
            .join(ModelConfiguration)
            .where(ModelConfiguration.llm_provider_id == llm_provider_id)
            .options(selectinload(ImageGenerationConfig.model_configuration))
        )
    )
