from collections.abc import Iterable
from enum import Enum, auto

from pydantic import BaseModel, ConfigDict
from sqlalchemy import ColumnElement, and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, load_only, selectinload

from onyx.auth.permissions import Permission, has_global_permission
from onyx.db.enums import (
    IndexModelStatus,
    LLMModelFlowType,
    LLMProviderPurpose,
    ModelRole,
)
from onyx.db.image_generation import (
    add_image_generation_flow__no_commit,
    fetch_default_image_model_configuration_id,
    set_default_image_model__no_commit,
)
from onyx.db.model_configuration import (
    fetch_model_configuration_by_id,
    fetch_model_configuration_by_provider_id_and_name,
)
from onyx.db.models import CloudEmbeddingProvider as CloudEmbeddingProviderModel
from onyx.db.models import (
    LLMModelFlow,
    LLMProvider__Persona,
    LLMProvider__UserGroup,
    ModelConfiguration,
    ModelRoleAssignment,
    Persona,
    SearchSettings,
    User,
    User__UserGroup,
    UserGroup,
    UserPreferences,
)
from onyx.db.models import LLMProvider as LLMProviderModel
from onyx.db.persona import get_raw_personas_for_user
from onyx.db.token_limit import release_models_from_limits__no_commit
from onyx.db.user_group import assert_not_shared_with_default_group
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.capabilities import (
    NAMED_CAPABILITY_FLOW_TYPES,
    PURPOSE_FLOW_TYPES,
    VOICE_FLOW_TYPES,
    catalog_names_with,
    model_capabilities,
    provider_purposes,
    row_flow_types,
)
from onyx.llm.constants import (
    LLM_PROVIDER_MODEL_PAGE_SIZE,
    SOURCE_API_CONTEXT_LIMIT_PROVIDERS,
    LlmProviderNames,
)
from onyx.llm.model_capabilities import configured_model_max_input_tokens
from onyx.llm.model_catalog import (
    model_supports_decisions,
    provider_supports_voice_direction,
    voice_catalog_model,
    voice_models_for_provider,
)
from onyx.llm.models import ReasoningEffort
from onyx.llm.utils import model_supports_image_input
from onyx.natural_language_processing.embedding_auth import build_embedding_auth
from onyx.server.manage.embedding.models import (
    CloudEmbeddingProvider,
    CloudEmbeddingProviderCreationRequest,
)
from onyx.server.manage.llm.models import (
    DecisionProviderUpsertRequest,
    DefaultModel,
    ImageModelRequest,
    LLMProviderUpsertRequest,
    LLMProviderView,
    ModelConfigurationUpsertRequest,
    SyncModelEntry,
    ensure_default_within_max,
)
from onyx.utils.encryption import is_masked_credential, mask_string
from onyx.utils.logger import setup_logger
from onyx.utils.sensitive import SensitiveValue
from shared_configs.enums import EmbeddingProvider

logger = setup_logger()

# The capabilities a role's model needs: any one of the sets.
ROLE_REQUIREMENTS: dict[ModelRole, tuple[frozenset[LLMModelFlowType], ...]] = {
    ModelRole.CHAT: (frozenset({LLMModelFlowType.CHAT}),),
    ModelRole.IMAGE_PROCESSING: (
        frozenset({LLMModelFlowType.CHAT, LLMModelFlowType.VISION}),
    ),
    ModelRole.CHAT_NAMING: (frozenset({LLMModelFlowType.CHAT}),),
    # A chat model selects with its LLM, a decision-only model with a
    # DecisionClient.
    ModelRole.SEARCH_SELECTION: (
        frozenset({LLMModelFlowType.CHAT}),
        frozenset({LLMModelFlowType.DECISION}),
    ),
    # A decision model answers through a DecisionClient.
    ModelRole.AUTO_APPROVAL: (frozenset({LLMModelFlowType.DECISION}),),
    ModelRole.IMAGE_GENERATION: (frozenset({LLMModelFlowType.IMAGE_GENERATION}),),
    ModelRole.STT: (frozenset({LLMModelFlowType.STT}),),
    ModelRole.TTS: (frozenset({LLMModelFlowType.TTS}),),
    ModelRole.MEMORY_DREAMING: (frozenset({LLMModelFlowType.CHAT}),),
}

# Roles that only an enabled model may hold, so holding one enables the model
# and a save cannot disable it: the chat-side roles users pick from
# model lists, and the voice and image generation roles, whose models are
# selected per provider. The others run in the background.
_ENABLED_ROLES = frozenset(
    {
        ModelRole.CHAT,
        ModelRole.IMAGE_PROCESSING,
        ModelRole.STT,
        ModelRole.TTS,
        ModelRole.IMAGE_GENERATION,
    }
)


def model_capability_clause(
    flows: Iterable[LLMModelFlowType],
) -> ColumnElement[bool]:
    """SQL for a model_configuration whose capabilities include any of
    `flows`, as `model_capabilities` resolves them: its stored flows, or, for
    decision and voice, the static catalog by name (so a row saved before the
    catalog listed the capability still matches)."""
    wanted = list(flows)
    clauses: list[ColumnElement[bool]] = [
        ModelConfiguration.llm_model_flows.any(
            LLMModelFlow.llm_model_flow_type.in_(wanted)
        )
    ]
    for flow in wanted:
        if flow not in NAMED_CAPABILITY_FLOW_TYPES:
            continue
        for provider_type, names in catalog_names_with(flow).items():
            clauses.append(
                and_(
                    ModelConfiguration.llm_provider.has(
                        LLMProviderModel.provider == provider_type
                    ),
                    ModelConfiguration.name.in_(names),
                )
            )
    return or_(*clauses)


def model_has_voice_flow() -> ColumnElement[bool]:
    """A model_configuration with an STT or TTS capability."""
    return model_capability_clause(VOICE_FLOW_TYPES)


def voice_provider_clause() -> ColumnElement[bool]:
    """A voice row, which LLM listings leave out."""
    return LLMProviderModel.purpose == LLMProviderPurpose.VOICE


def chat_provider_clause() -> ColumnElement[bool]:
    """A chat row: the only rows that a lookup by provider type for an LLM
    call may return."""
    return LLMProviderModel.purpose == LLMProviderPurpose.CHAT


def model_can_hold_role(
    flows: set[LLMModelFlowType] | frozenset[LLMModelFlowType], role: ModelRole
) -> bool:
    """Whether a model with these capabilities can service `role`."""
    return any(required <= flows for required in ROLE_REQUIREMENTS[role])


def update_group_llm_provider_relationships__no_commit(
    llm_provider_id: int,
    group_ids: list[int] | None,
    db_session: Session,
) -> None:
    assert_not_shared_with_default_group(db_session, group_ids or [])

    # Delete existing relationships
    db_session.query(LLMProvider__UserGroup).filter(
        LLMProvider__UserGroup.llm_provider_id == llm_provider_id
    ).delete(synchronize_session="fetch")

    if group_ids:
        new_relationships = [
            LLMProvider__UserGroup(
                llm_provider_id=llm_provider_id,
                user_group_id=group_id,
            )
            for group_id in group_ids
        ]
        db_session.add_all(new_relationships)


def update_llm_provider_persona_relationships__no_commit(
    db_session: Session,
    llm_provider_id: int,
    persona_ids: list[int] | None,
) -> None:
    """Replace the persona restrictions for a provider within an open transaction."""
    db_session.execute(
        delete(LLMProvider__Persona).where(
            LLMProvider__Persona.llm_provider_id == llm_provider_id
        )
    )

    if persona_ids:
        db_session.add_all(
            LLMProvider__Persona(
                llm_provider_id=llm_provider_id,
                persona_id=persona_id,
            )
            for persona_id in persona_ids
        )


def fetch_user_group_ids(db_session: Session, user: User) -> set[int]:
    """Fetch the set of user group IDs for a given user.

    Args:
        db_session: Database session
        user: User to fetch groups for

    Returns:
        Set of user group IDs. Empty set for anonymous users.
    """
    if user.is_anonymous:
        return set()

    return set(
        db_session.scalars(
            select(User__UserGroup.user_group_id).where(
                User__UserGroup.user_id == user.id
            )
        ).all()
    )


def can_user_access_llm_provider(
    provider: LLMProviderModel,
    user_group_ids: set[int],
    persona: Persona | None,
    can_manage_llms: bool = False,
) -> bool:
    """Check if a user may use an LLM provider.

    Args:
        provider: The LLM provider to check access for
        user_group_ids: Set of user group IDs the user belongs to
        persona: The persona being used (if any)
        can_manage_llms: If True, bypass user group restrictions but still respect persona restrictions

    Access logic:
    - is_public controls USER access (group bypass): when True, all users can access
      regardless of group membership. When False, user must be in a whitelisted group
      (or hold MANAGE_LLMS).
    - Persona restrictions are ALWAYS enforced when set, regardless of is_public.
      This allows MANAGE_LLMS holders to make a provider available to all users
      while still restricting which personas (assistants) can use it.

    Decision matrix:
    1. is_public=True, no personas set → everyone has access
    2. is_public=True, personas set → all users, but only whitelisted personas
    3. is_public=False, groups+personas set → must satisfy BOTH (MANAGE_LLMS bypasses groups)
    4. is_public=False, only groups set → must be in group (MANAGE_LLMS bypasses)
    5. is_public=False, only personas set → must use whitelisted persona
    6. is_public=False, neither set → MANAGE_LLMS-only (locked)
    """
    provider_group_ids = {g.id for g in (provider.groups or [])}
    provider_persona_ids = {p.id for p in (provider.personas or [])}
    has_groups = bool(provider_group_ids)
    has_personas = bool(provider_persona_ids)

    # Persona restrictions are always enforced when set, regardless of is_public
    if has_personas and not (persona and persona.id in provider_persona_ids):
        return False

    if provider.is_public:
        return True

    if has_groups:
        return can_manage_llms or bool(user_group_ids & provider_group_ids)

    # No groups: either persona-whitelisted (already passed) or MANAGE_LLMS-only if locked
    return has_personas or can_manage_llms


def can_user_generate_images(
    db_session: Session,
    user: User,
    persona_id: int | None,
    image_model: ModelConfiguration | None,
) -> bool:
    """Whether the user, in this agent (none outside one), may use
    `image_model`: its LLM provider's groups and agents apply, as for chat.
    Callers pass the model they will generate with, so the check and the
    generation use the same model."""
    if image_model is None:
        return False
    return can_user_access_llm_provider(
        image_model.llm_provider,
        fetch_user_group_ids(db_session, user),
        db_session.get(Persona, persona_id) if persona_id is not None else None,
        has_global_permission(user, Permission.MANAGE_LLMS),
    )


def validate_persona_ids_exist(
    db_session: Session, persona_ids: list[int]
) -> tuple[set[int], list[int]]:
    """Validate that persona IDs exist in the database.

    Returns:
        Tuple of (fetched_persona_ids, missing_personas)
    """
    fetched_persona_ids = set(
        db_session.scalars(select(Persona.id).where(Persona.id.in_(persona_ids))).all()
    )
    missing_personas = sorted(set(persona_ids) - fetched_persona_ids)
    return fetched_persona_ids, missing_personas


def get_personas_using_provider(db_session: Session, provider_id: int) -> list[Persona]:
    """Get all non-deleted personas whose default_model_configuration references this provider."""
    return list(
        db_session.scalars(
            select(Persona)
            .join(
                ModelConfiguration,
                Persona.default_model_configuration_id == ModelConfiguration.id,
            )
            .where(
                ModelConfiguration.llm_provider_id == provider_id,
                Persona.deleted == False,  # noqa: E712
            )
        ).all()
    )


def fetch_persona_with_groups(db_session: Session, persona_id: int) -> Persona | None:
    """Fetch a persona with its groups eagerly loaded."""
    return db_session.scalar(
        select(Persona)
        .options(selectinload(Persona.groups))
        .where(Persona.id == persona_id, Persona.deleted == False)  # noqa: E712
    )


class ApiKeyIntent(Enum):
    """What a request states about the api_key it carries."""

    # A new key, taken as given. The only way to rotate to a value equal to the
    # stored key's mask, which UNSTATED reads as an unchanged echo.
    ROTATED = auto()
    # Keep the stored key and ignore whatever api_key holds. The admin UI sends
    # this with no api_key at all when the key is left alone.
    UNCHANGED = auto()
    # The caller does not set the flag, so the mask-echo heuristic decides. This
    # is what keeps callers predating the flag able to rotate a key.
    UNSTATED = auto()

    @classmethod
    def from_request_flag(cls, api_key_changed: bool | None) -> "ApiKeyIntent":
        if api_key_changed is None:
            return cls.UNSTATED
        return cls.ROTATED if api_key_changed else cls.UNCHANGED


def _resolve_embedding_api_key(
    incoming: str | None,
    existing: SensitiveValue[str] | None,
    intent: ApiKeyIntent,
) -> str | None:
    """Pick the api_key to store for an embedding provider."""
    if intent is ApiKeyIntent.ROTATED:
        return incoming
    if intent is ApiKeyIntent.UNCHANGED and existing is not None:
        return existing.get_value(apply_mask=False)
    # UNCHANGED with nothing stored says to keep a key that does not exist, so
    # read the request instead of creating a provider with no key at all.
    return _restore_masked_embedding_api_key(incoming, existing)


def _restore_masked_embedding_api_key(
    incoming: str | None,
    existing: SensitiveValue[str] | None,
) -> str | None:
    """Restore the stored key when the caller submits the masked placeholder.

    Reads mask the key, so a read-modify-write cycle would otherwise persist the
    mask itself as the real credential.
    """
    if incoming is None:
        return incoming

    stored = existing.get_value(apply_mask=False) if existing is not None else None

    if stored is not None:
        # Compare against this key's own mask rather than the general shape
        # test, so a real key that happens to look like a placeholder is still
        # stored instead of being swallowed. Whatever is stored is preserved:
        # the stored value cannot be told apart from a real key of the same
        # shape, so refusing it would break providers holding a valid one.
        #
        # A caller rotating to a key that equals this mask exactly is read as an
        # unchanged echo, and keeps the old key. Only api_key_changed on the
        # request separates the two.
        return stored if incoming == mask_string(stored) else incoming

    if is_masked_credential(incoming):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "api_key was submitted masked but has no stored value to restore — "
            "provide the actual key.",
        )
    return incoming


def ensure_embedding_url_unchanged(
    stored_api_url: str | None, requested_api_url: str | None
) -> None:
    """A stored API key may only go to the URL it was saved with, so a caller
    who does not know the key cannot send it to another host."""

    def normalize(url: str | None) -> str:
        return (url or "").strip().rstrip("/")

    if normalize(stored_api_url) != normalize(requested_api_url):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Enter the API key again to use a new API URL.",
        )


def upsert_cloud_embedding_provider(
    db_session: Session, provider: CloudEmbeddingProviderCreationRequest
) -> CloudEmbeddingProvider:
    existing_provider = (
        db_session.query(CloudEmbeddingProviderModel)
        .filter_by(provider_type=provider.provider_type)
        .first()
    )
    if existing_provider:
        # api_key_changed is a request-only flag; every remaining key is setattr'd
        # straight onto the model.
        updates = provider.model_dump(exclude={"api_key_changed"})
        updates["api_key"] = _resolve_embedding_api_key(
            provider.api_key,
            existing_provider.api_key,
            ApiKeyIntent.from_request_flag(provider.api_key_changed),
        )
        stored_key: str | None = (
            existing_provider.api_key.get_value(apply_mask=False)
            if existing_provider.api_key is not None
            else None
        )
        # Keeps the stored key without sending it, so the caller may not know it.
        if (
            stored_key is not None
            and updates["api_key"] == stored_key
            and provider.api_key != stored_key
        ):
            ensure_embedding_url_unchanged(existing_provider.api_url, provider.api_url)
        if "vertex_config" not in provider.model_fields_set:
            # Older clients do not send authentication metadata. Preserve it for
            # unrelated edits, but a supplied credential selects legacy auth.
            if (
                updates["api_key"] is not None
                and existing_provider.vertex_config is not None
                and not build_embedding_auth(
                    existing_provider.provider_type,
                    None,
                    existing_provider.vertex_config,
                ).uses_api_key
            ):
                updates["vertex_config"] = None
            else:
                updates.pop("vertex_config")
        for key, value in updates.items():
            setattr(existing_provider, key, value)
    else:
        creation = provider.model_dump(exclude={"api_key_changed"})
        creation["api_key"] = _resolve_embedding_api_key(
            provider.api_key,
            None,
            ApiKeyIntent.from_request_flag(provider.api_key_changed),
        )
        new_provider = CloudEmbeddingProviderModel(**creation)

        db_session.add(new_provider)
        existing_provider = new_provider
    db_session.commit()
    db_session.refresh(existing_provider)
    return CloudEmbeddingProvider.from_request(existing_provider)


def _stored_max_input_tokens(
    provider: str,
    deployment_name: str | None,
    model_name: str,
    base_model: str | None,
    max_input_tokens: int | None,
    existing_max_input_tokens: int | None,
) -> int | None:
    """Refuse to *create* an override that only echoes the live LiteLLM lookup.

    `ModelConfigurationView.from_model` serves `stored or configured_model_max_input_tokens(...)`,
    so a client that round-trips a provider it never edited sends the *resolved*
    number back. Persisting it freezes whatever LiteLLM knew at that moment, and
    `get_max_input_tokens_from_llm_provider` prefers the stored value forever — so
    a model LiteLLM has since learned stays pinned to the old fallback.

    Numeric equality cannot tell a deliberate pin from that echo, so this only
    declines to write a *new* override and never clears one that is already
    stored. That makes this purely preventive: rows already frozen by the old
    behaviour keep their value and need a targeted repair by an operator who can
    check the specific rows first.

    Providers that read a context limit from their own source API are exempt
    entirely: those values are authoritative, and Ollama feeds `num_ctx` from
    the stored value.
    """
    if max_input_tokens is None or provider in SOURCE_API_CONTEXT_LIMIT_PROVIDERS:
        return max_input_tokens

    if existing_max_input_tokens is not None:
        return max_input_tokens

    if max_input_tokens == configured_model_max_input_tokens(
        provider, model_name, deployment_name, base_model
    ):
        logger.info(
            "Not storing max_input_tokens=%s for %s/%s: it matches the current "
            "LiteLLM lookup, so it resolves to the same value at read time and "
            "would only freeze this model if LiteLLM's answer later changes.",
            max_input_tokens,
            provider,
            model_name,
        )
        return None

    return max_input_tokens


def _model_protocol_flows(
    provider: str,
    name: str,
    stored_flows: set[LLMModelFlowType] | None,
    purpose: LLMProviderPurpose,
) -> set[LLMModelFlowType]:
    """The model's protocol capabilities, from `model_capabilities` (the
    static catalog, else the stored facts, else the type's default), limited
    to the flows a row of `purpose` may hold."""
    protocol = {
        LLMModelFlowType.CHAT,
        LLMModelFlowType.DECISION,
        LLMModelFlowType.STT,
        LLMModelFlowType.TTS,
    }
    # A saved row's stored flows are its facts, even when empty; only a new
    # model takes the type's default.
    return (
        set(
            model_capabilities(
                provider, name, stored_flows or (), type_default=stored_flows is None
            )
        )
        & protocol
        & row_flow_types(provider, purpose)
    )


def _validate_provider_model_defaults(
    *,
    provider_type: str,
    existing_by_name: dict[str, ModelConfiguration],
    roles_by_model_id: dict[int, set[ModelRole]],
    removed_ids: list[int],
    contextual_rag_model_ids: set[int],
    requested_enabled: dict[str, bool],
    merged_capabilities: dict[str, set[LLMModelFlowType]],
) -> None:
    for name, mc in existing_by_name.items():
        if mc.id in removed_ids and mc.id in contextual_rag_model_ids:
            raise ValueError(
                f"Cannot remove '{name}'. Contextual Retrieval uses it. "
                "Please change the Contextual Retrieval model before removing."
            )
        held_roles = roles_by_model_id.get(mc.id)
        if not held_roles:
            continue
        held = ", ".join(sorted(role.value for role in held_roles))
        if mc.id in removed_ids:
            raise ValueError(
                f"Cannot remove the default model '{name}'. It is the default for: "
                f"{held}. Please change those defaults before removing."
            )
        if (
            held_roles & _ENABLED_ROLES
            and mc.is_enabled
            and not requested_enabled.get(name, True)
        ):
            raise ValueError(
                f"Cannot disable the default model '{name}'. It is the default for: "
                f"{held}. Please change those defaults before disabling."
            )
        if name not in merged_capabilities:
            continue
        # Check what the model can do after the save, as the resolver reads
        # it: the catalog's capabilities for a model the catalog knows, else
        # the flows the save stores.
        resolved = set(
            model_capabilities(
                provider_type, name, merged_capabilities[name], type_default=False
            )
        )
        for role in held_roles:
            if not model_can_hold_role(resolved, role):
                raise ValueError(
                    f"Cannot remove the capabilities that the {role.value} "
                    f"role needs from '{name}'. Please change that default first."
                )


def fetch_contextual_rag_model_ids(db_session: Session) -> set[int]:
    """The models that the current or next index uses for Contextual Retrieval."""
    return {
        model_id
        for model_id in db_session.scalars(
            select(SearchSettings.contextual_rag_model_configuration_id).where(
                SearchSettings.status.in_(
                    [IndexModelStatus.PRESENT, IndexModelStatus.FUTURE]
                ),
                SearchSettings.enable_contextual_rag.is_(True),
            )
        )
        if model_id is not None
    }


def _confirmed_decision_model(
    provider: str, model_name: str, decision_models: dict[str, bool] | None
) -> bool:
    """Whether a model sent as a decision model is one: in the live catalog's
    decision models, else the bundled catalog's. Refuses one that is not."""
    if (
        model_name in decision_models
        if decision_models is not None
        else model_supports_decisions(provider, model_name)
    ):
        return True
    raise OnyxError(
        OnyxErrorCode.VALIDATION_ERROR,
        f"'{model_name}' does not support decisions.",
    )


def _provider_model_capabilities(
    request: LLMProviderUpsertRequest,
    existing_by_name: dict[str, ModelConfiguration],
    purpose: LLMProviderPurpose,
    decision_models: dict[str, bool] | None = None,
) -> tuple[dict[str, set[LLMModelFlowType]], dict[str, bool]]:
    """Each requested model's capabilities after the save. A capability the
    row cannot hold (see `row_flow_types`) is refused. A model sent with
    `supports_decisions` gains DECISION once the catalog confirms it (see
    `_confirmed_decision_model`); otherwise its decision capability is the
    stored or catalog one."""
    allowed = row_flow_types(request.provider, purpose)
    capabilities: dict[str, set[LLMModelFlowType]] = {}
    enabled = {mc.name: mc.is_enabled for mc in request.model_configurations}
    for mc_request in request.model_configurations:
        existing = existing_by_name.get(mc_request.name)
        stored_flows = set(existing.stored_flow_types) if existing else set()
        merged = _model_protocol_flows(
            request.provider,
            mc_request.name,
            stored_flows if existing else None,
            purpose,
        )
        for capability_flow, sent in (
            (LLMModelFlowType.VISION, mc_request.supports_image_input),
            (LLMModelFlowType.REASONING, mc_request.supports_reasoning),
        ):
            keeps = sent if sent is not None else capability_flow in stored_flows
            if keeps:
                merged.add(capability_flow)
        # Voice capabilities: as sent, else stored, else the catalog's. A
        # catalog model keeps to its own direction: its client cannot serve
        # the other one.
        catalog_model = voice_catalog_model(request.provider, mc_request.name)
        for capability_flow, sent, direction in (
            (LLMModelFlowType.STT, mc_request.supports_stt, "stt"),
            (LLMModelFlowType.TTS, mc_request.supports_tts, "tts"),
        ):
            if sent is True and (
                (catalog_model is not None and catalog_model.direction != direction)
                or not provider_supports_voice_direction(request.provider, direction)
            ):
                raise OnyxError(
                    OnyxErrorCode.VALIDATION_ERROR,
                    f"'{mc_request.name}' does not support "
                    f"{'speech to text' if direction == 'stt' else 'text to speech'}.",
                )
            if sent is True:
                merged.add(capability_flow)
            elif sent is False or not provider_supports_voice_direction(
                request.provider, direction
            ):
                # An omitted flag keeps the stored flow, except one the
                # provider type cannot serve (e.g. after a type change).
                merged.discard(capability_flow)
        if (
            mc_request.supports_decisions
            and not mc_request.is_enabled
            and LLMModelFlowType.DECISION in stored_flows
        ):
            # A deselected saved model keeps its verified capability, so a
            # model the catalog has since retired does not block the save.
            merged.add(LLMModelFlowType.DECISION)
        elif mc_request.supports_decisions and _confirmed_decision_model(
            request.provider, mc_request.name, decision_models
        ):
            merged.add(LLMModelFlowType.DECISION)
            # The live catalog also says whether the model chats; a
            # decision-only one keeps no chat capability the bundled default
            # gave it.
            if decision_models is not None and not decision_models[mc_request.name]:
                merged.discard(LLMModelFlowType.CHAT)
        # A provider save never changes an image model's capability.
        if LLMModelFlowType.IMAGE_GENERATION in stored_flows:
            merged.add(LLMModelFlowType.IMAGE_GENERATION)
        outside = merged - allowed
        if outside:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                f"'{mc_request.name}' has capabilities that this "
                f"{purpose.value} provider cannot hold: "
                f"{', '.join(sorted(flow.value for flow in outside))}. "
                "Save it on a provider of its own section.",
            )
        if allowed == PURPOSE_FLOW_TYPES[LLMProviderPurpose.VOICE] and not (
            merged & set(VOICE_FLOW_TYPES)
        ):
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                f"'{mc_request.name}' is not a speech-to-text or text-to-speech "
                "model. A voice provider holds only voice models.",
            )
        if (
            not allowed & set(VOICE_FLOW_TYPES)
            and voice_catalog_model(request.provider, mc_request.name) is not None
        ):
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                f"'{mc_request.name}' is a voice model. Add it to a voice provider.",
            )
        capabilities[mc_request.name] = merged
    return capabilities, enabled


def resolve_upsert_purpose(
    request: LLMProviderUpsertRequest,
    existing: LLMProviderModel | None,
) -> LLMProviderPurpose:
    """The purpose a provider save writes: the stored one for an update, else
    the request's, else the type's first non-decision purpose. Decision rows
    save only through upsert_decision_provider."""
    allowed = provider_purposes(request.provider)
    if existing is not None:
        purpose = existing.purpose
        if request.purpose is not None and request.purpose != purpose:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                f"This is a {purpose.value} provider. A provider's purpose "
                "cannot change.",
            )
    elif request.purpose is not None:
        purpose = request.purpose
    else:
        purpose = next(
            (option for option in allowed if option != LLMProviderPurpose.DECISION),
            LLMProviderPurpose.DECISION,
        )
    if purpose == LLMProviderPurpose.DECISION:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Decision providers save through the decision provider API.",
        )
    if purpose not in allowed:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            f"A {request.provider} provider cannot serve {purpose.value}.",
        )
    if request.image_models and purpose != LLMProviderPurpose.CHAT:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Image models belong on a chat provider.",
        )
    return purpose


def upsert_decision_provider(
    request: DecisionProviderUpsertRequest,
    db_session: Session,
    discovered_models: dict[str, bool] | None = None,
) -> LLMProviderView:
    """Create or edit a decision row: its credentials, name and decision
    models. As on every other row, each listed model keeps a row with the
    DECISION capability, and `is_enabled` is its selection: deselecting disables
    a model, it never deletes it."""
    selected_names = set(request.selected_model_names)
    listed_names = selected_names | set(request.listed_model_names or ())
    for name in listed_names:
        if not (
            name in discovered_models
            if discovered_models is not None
            else model_supports_decisions(request.provider, name)
        ):
            raise ValueError(f"Model '{name}' does not support decisions")
    if LLMProviderPurpose.DECISION not in provider_purposes(request.provider):
        raise ValueError(f"A {request.provider} provider cannot serve decisions")
    provider = (
        fetch_existing_llm_provider_by_id(request.id, db_session)
        if request.id is not None
        else None
    )
    if request.id is not None and provider is None:
        raise ValueError(f"LLM provider {request.id} not found")
    if provider is not None and provider.purpose != LLMProviderPurpose.DECISION:
        raise ValueError(f"LLM provider {request.id} is not a decision provider")
    if provider is None:
        provider = LLMProviderModel(
            provider=request.provider,
            name=request.name,
            is_auto_mode=False,
            is_public=True,
            purpose=LLMProviderPurpose.DECISION,
        )
        db_session.add(provider)
        db_session.flush()
    existing = {model.name: model for model in provider.model_configurations}
    if "name" in request.model_fields_set:
        provider.name = request.name
    provider.api_key = request.api_key  # ty: ignore[invalid-assignment]
    if request.api_secret_changed or provider.api_secret is None:
        provider.api_secret = request.api_secret  # ty: ignore[invalid-assignment]
    provider.api_base = request.api_base
    provider.api_version = request.api_version
    provider.custom_config = request.custom_config
    # The listed models are verified decision models: they hold only the
    # DECISION capability. A saved row the form did not list keeps its flows.
    kept_ids = [model.id for name, model in existing.items() if name in listed_names]
    if kept_ids:
        db_session.execute(
            delete(LLMModelFlow).where(
                LLMModelFlow.model_configuration_id.in_(kept_ids),
                LLMModelFlow.llm_model_flow_type != LLMModelFlowType.DECISION,
            )
        )
        for model_id in kept_ids:
            create_new_flow_mapping__no_commit(
                db_session, model_id, LLMModelFlowType.DECISION
            )
    for name, model in existing.items():
        model.is_enabled = name in selected_names
    for name, display_name in request.display_names.items():
        kept = existing.get(name)
        if kept is not None:
            kept.display_name = stored_display_name(name, display_name)
    insert_new_model_configurations__no_commit(
        db_session,
        provider.id,
        [
            NewModelConfiguration(
                name=name,
                supported_flows=[LLMModelFlowType.DECISION],
                is_enabled=name in selected_names,
                max_input_tokens=None,
                # No name shows the suggested one.
                display_name=stored_display_name(name, request.display_names.get(name)),
            )
            for name in sorted(listed_names - existing.keys())
        ],
    )
    if request.default_changes:
        db_session.flush()
        apply_default_changes__no_commit(
            db_session,
            {
                role: (
                    DefaultModel(
                        provider_id=change.provider_id or provider.id,
                        model_name=change.model_name,
                    )
                    if change is not None
                    else None
                )
                for role, change in request.default_changes.items()
            },
        )
    provider_id = provider.id
    clear_personal_defaults_for_turned_off_models__no_commit(db_session, provider)
    db_session.commit()
    db_session.expire_all()
    saved = fetch_existing_llm_provider_by_id(provider_id, db_session)
    if saved is None:
        raise ValueError(f"LLM provider {provider_id} vanished after commit")
    return LLMProviderView.from_model(saved, include_voice_models=True)


def _first_enabled_voice_model(
    db_session: Session, provider_id: int, provider: str, flow: LLMModelFlowType
) -> ModelConfiguration | None:
    """The provider's first enabled model with `flow`: catalog order, then
    name."""
    models = db_session.scalars(
        select(ModelConfiguration).where(
            ModelConfiguration.llm_provider_id == provider_id,
            ModelConfiguration.is_enabled.is_(True),
            model_capability_clause([flow]),
        )
    ).all()
    catalog_order = {
        model.name: index
        for index, model in enumerate(voice_models_for_provider(provider))
    }
    # The SQL matches stored flows too; a catalog model whose resolved
    # capabilities lack `flow` cannot hold the role.
    ordered = sorted(
        (mc for mc in models if flow in mc.llm_model_flow_types),
        key=lambda mc: (catalog_order.get(mc.name, len(catalog_order)), mc.name),
    )
    return ordered[0] if ordered else None


def _assign_unset_voice_roles__no_commit(
    db_session: Session,
    provider_id: int,
    provider: str,
    roles_set_by_save: set[ModelRole],
) -> None:
    """On a new voice provider's first save, its first enabled voice model for
    a direction becomes that direction's default when none is set, unless the
    save sets or clears that role itself."""
    for role, flow in (
        (ModelRole.STT, LLMModelFlowType.STT),
        (ModelRole.TTS, LLMModelFlowType.TTS),
    ):
        if role in roles_set_by_save or fetch_role_model(db_session, role):
            continue
        db_session.flush()
        first = _first_enabled_voice_model(db_session, provider_id, provider, flow)
        if first is not None:
            set_role_model__no_commit(db_session, role, provider_id, first.name)


def _apply_deployment_serves_images(
    provider: LLMProviderModel, request: LLMProviderUpsertRequest
) -> None:
    """Whether image calls use the provider's deployment. A new provider takes
    the request's value; an update that omits it keeps the saved one."""
    if provider.id is None or "deployment_serves_images" in request.model_fields_set:
        provider.deployment_serves_images = request.deployment_serves_images


def _fixed_azure_deployment(provider: LLMProviderModel) -> bool:
    return provider.provider == LlmProviderNames.AZURE and bool(
        provider.deployment_name
    )


def _validate_azure_chat_selection(
    db_session: Session, provider: LLMProviderModel
) -> None:
    if not _fixed_azure_deployment(provider):
        return
    db_session.flush()
    second = db_session.scalar(
        select(ModelConfiguration.id)
        .where(
            ModelConfiguration.llm_provider_id == provider.id,
            ModelConfiguration.is_enabled.is_(True),
            model_capability_clause([LLMModelFlowType.CHAT]),
        )
        .offset(1)
        .limit(1)
    )
    if second is not None:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "An Azure deployment URI supports only one chat model. "
            "Use the resource endpoint for multiple deployments.",
        )


def upsert_llm_provider(
    llm_provider_upsert_request: LLMProviderUpsertRequest,
    db_session: Session,
    decision_models: dict[str, bool] | None = None,
) -> LLMProviderView:
    """`decision_models` is the live catalog's decision models, which a model
    sent with `supports_decisions` must be among; None checks the bundled
    catalog."""
    existing_llm_provider: LLMProviderModel | None = None
    if llm_provider_upsert_request.id:
        existing_llm_provider = fetch_existing_llm_provider_by_id(
            id=llm_provider_upsert_request.id, db_session=db_session
        )
        if not existing_llm_provider:
            raise ValueError(
                f"LLM provider with id {llm_provider_upsert_request.id} not found"
            )

    purpose = resolve_upsert_purpose(llm_provider_upsert_request, existing_llm_provider)
    # Refused before any write.
    image_model_names(llm_provider_upsert_request.image_models)
    if existing_llm_provider is None:
        existing_llm_provider = LLMProviderModel(
            name=llm_provider_upsert_request.name, purpose=purpose
        )
        db_session.add(existing_llm_provider)

    # Filter out empty strings and None values from custom_config to allow
    # providers like Bedrock to fall back to IAM roles when credentials are not provided.
    # NOTE: An empty dict ({}) is preserved as-is — it signals that the provider was
    # created via the custom modal and must be reopened with CustomModal, not a
    # provider-specific modal. Only None means "no custom config at all".
    custom_config = llm_provider_upsert_request.custom_config
    if custom_config:
        custom_config = {
            k: v for k, v in custom_config.items() if v is not None and v.strip() != ""
        }

    api_base = llm_provider_upsert_request.api_base or None
    # Only update name when it was explicitly present in the request payload.
    # Absent = "don't change"; explicit null = "clear"; string = "set".
    # Pydantic v2 only includes a field in model_fields_set when it appeared
    # in the input data, so absent and null are distinguishable.
    if "name" in llm_provider_upsert_request.model_fields_set:
        existing_llm_provider.name = llm_provider_upsert_request.name
    existing_llm_provider.provider = llm_provider_upsert_request.provider
    existing_llm_provider.api_key = (  # ty: ignore[invalid-assignment]
        llm_provider_upsert_request.api_key
    )
    # Absent keeps the stored secret, for callers that never send one.
    if "api_secret" in llm_provider_upsert_request.model_fields_set:
        existing_llm_provider.api_secret = (  # ty: ignore[invalid-assignment]
            llm_provider_upsert_request.api_secret
        )
    existing_llm_provider.api_base = api_base
    existing_llm_provider.api_version = llm_provider_upsert_request.api_version
    existing_llm_provider.custom_config = custom_config
    # Absent keeps the stored voice settings; null clears them.
    if "voice_config" in llm_provider_upsert_request.model_fields_set:
        existing_llm_provider.voice_config = llm_provider_upsert_request.voice_config

    existing_llm_provider.is_public = llm_provider_upsert_request.is_public
    # Only chat rows follow the chat catalog.
    existing_llm_provider.is_auto_mode = (
        llm_provider_upsert_request.is_auto_mode and purpose == LLMProviderPurpose.CHAT
    )
    existing_llm_provider.deployment_name = llm_provider_upsert_request.deployment_name
    _apply_deployment_serves_images(existing_llm_provider, llm_provider_upsert_request)

    if not existing_llm_provider.id:
        # If its not already in the db, we need to generate an ID by flushing
        db_session.flush()

    existing_by_name = {
        mc.name: mc for mc in existing_llm_provider.model_configurations
    }
    # Image selection before the chat writes below change any row: a row
    # enabled through both lists in this save is still a new image selection.
    prior_image_state = {
        name: ImageSelectionState(
            enabled=mc.is_enabled,
            image_selected=mc.is_enabled
            and LLMModelFlowType.IMAGE_GENERATION in mc.stored_flow_types,
        )
        for name, mc in existing_by_name.items()
    }

    models_to_exist = {
        mc.name for mc in llm_provider_upsert_request.model_configurations
    }

    merged_capabilities, requested_enabled = _provider_model_capabilities(
        llm_provider_upsert_request, existing_by_name, purpose, decision_models
    )

    # Delete removed models, unless the caller asked to keep what it did not send.
    # Image models save through `image_models`, so the chat list omits them.
    image_gen_model_ids = {
        mc.id
        for mc in existing_by_name.values()
        if LLMModelFlowType.IMAGE_GENERATION in mc.stored_flow_types
    }
    removed_ids = (
        []
        if llm_provider_upsert_request.keep_existing_models
        else [
            mc.id
            for name, mc in existing_by_name.items()
            if name not in models_to_exist and mc.id not in image_gen_model_ids
        ]
    )

    # Only the enabled-to-disabled transition is refused, not the steady state. A
    # default can already sit on a disabled model — sync_auto_mode_models disables
    # models dropped from the recommendations and re-points only the chat
    # default — and both the admin form and the auto-mode transition re-send
    # every model's stored is_enabled. Refusing the steady state would fail
    # unrelated edits such as an API key rotation.
    # An omitted image model keeps its row and selection but leaves chat.
    image_only_models = (
        []
        if llm_provider_upsert_request.keep_existing_models
        else [
            mc
            for name, mc in existing_by_name.items()
            if name not in models_to_exist and mc.id in image_gen_model_ids
        ]
    )

    # A role the save moves or clears never holds its old model in place.
    default_changes = llm_provider_upsert_request.default_changes
    roles_by_model_id = {
        model_id: roles - default_changes.keys()
        for model_id, roles in fetch_roles_by_model_id(db_session).items()
    }

    _validate_provider_model_defaults(
        provider_type=llm_provider_upsert_request.provider,
        existing_by_name=existing_by_name,
        roles_by_model_id=roles_by_model_id,
        removed_ids=removed_ids,
        contextual_rag_model_ids=fetch_contextual_rag_model_ids(db_session),
        requested_enabled=requested_enabled,
        # An omitted image model keeps its row and only its image capability.
        merged_capabilities=merged_capabilities
        | {
            mc.name: set(mc.stored_flow_types) & {LLMModelFlowType.IMAGE_GENERATION}
            for mc in image_only_models
        },
    )

    if removed_ids:
        release_models_from_limits__no_commit(db_session, removed_ids)
        db_session.query(ModelConfiguration).filter(
            ModelConfiguration.id.in_(removed_ids)
        ).delete(synchronize_session="fetch")
        db_session.flush()

    for mc in image_only_models:
        update_model_configuration__no_commit(
            db_session=db_session,
            model_configuration_id=mc.id,
            supported_flows=[],
            is_enabled=mc.is_enabled,
            max_input_tokens=mc.max_input_tokens,
            display_name=mc.display_name,
            base_model=mc.base_model,
            reasoning_effort_max=mc.reasoning_effort_max,
            reasoning_effort_default=mc.reasoning_effort_default,
            temperature_default=mc.temperature_default,
        )

    new_models: list[NewModelConfiguration] = []
    for model_config in llm_provider_upsert_request.model_configurations:
        supported_flows = list(merged_capabilities[model_config.name])

        existing = existing_by_name.get(model_config.name)
        if existing:
            # An omitted field keeps the stored value. Validate the merged
            # policy, not just what was sent.
            merged_reasoning_max = (
                model_config.reasoning_effort_max
                if model_config.reasoning_effort_max_provided
                else existing.reasoning_effort_max
            )
            merged_reasoning_default = (
                model_config.reasoning_effort_default
                if model_config.reasoning_effort_default_provided
                else existing.reasoning_effort_default
            )
            merged_temperature = (
                model_config.temperature_default
                if model_config.temperature_default_provided
                else existing.temperature_default
            )
            merged_base_model = (
                model_config.base_model
                if model_config.base_model_provided
                else existing.base_model
            )
            ensure_default_within_max(merged_reasoning_default, merged_reasoning_max)
            existing.is_router = existing.is_router or model_config.is_router
            update_model_configuration__no_commit(
                db_session=db_session,
                model_configuration_id=existing.id,
                supported_flows=supported_flows,
                is_enabled=model_config.is_enabled,
                max_input_tokens=_stored_max_input_tokens(
                    provider=llm_provider_upsert_request.provider,
                    deployment_name=llm_provider_upsert_request.deployment_name,
                    model_name=model_config.name,
                    base_model=merged_base_model,
                    max_input_tokens=model_config.max_input_tokens,
                    existing_max_input_tokens=existing.max_input_tokens,
                ),
                # An omitted name keeps the stored one.
                display_name=(
                    stored_display_name(model_config.name, model_config.display_name)
                    if "display_name" in model_config.model_fields_set
                    else existing.display_name
                ),
                base_model=merged_base_model,
                reasoning_effort_max=merged_reasoning_max,
                reasoning_effort_default=merged_reasoning_default,
                temperature_default=merged_temperature,
            )
            _apply_legacy_custom_name(existing, model_config)
        else:
            new_models.append(
                NewModelConfiguration(
                    name=model_config.name,
                    supported_flows=supported_flows,
                    is_enabled=model_config.is_enabled,
                    max_input_tokens=_stored_max_input_tokens(
                        provider=llm_provider_upsert_request.provider,
                        deployment_name=llm_provider_upsert_request.deployment_name,
                        model_name=model_config.name,
                        base_model=model_config.base_model,
                        max_input_tokens=model_config.max_input_tokens,
                        # New row, so there is no stored override to preserve.
                        existing_max_input_tokens=None,
                    ),
                    # No name shows the suggested one.
                    display_name=stored_display_name(
                        model_config.name, model_config.display_name
                    ),
                    base_model=model_config.base_model,
                    reasoning_effort_max=model_config.reasoning_effort_max,
                    reasoning_effort_default=model_config.reasoning_effort_default,
                    temperature_default=model_config.temperature_default,
                    is_router=model_config.is_router,
                    custom_display_name=model_config.custom_display_name,
                )
            )
    insert_new_model_configurations__no_commit(
        db_session, existing_llm_provider.id, new_models
    )

    db_session.flush()
    selected_image_model_ids = apply_image_model_changes__no_commit(
        db_session,
        existing_llm_provider.id,
        llm_provider_upsert_request.image_models,
        roles_by_model_id,
        prior_image_state,
    )
    if default_changes:
        db_session.flush()
        apply_default_changes__no_commit(
            db_session,
            {
                role: (
                    DefaultModel(
                        provider_id=change.provider_id or existing_llm_provider.id,
                        model_name=change.model_name,
                    )
                    if change is not None
                    else None
                )
                for role, change in default_changes.items()
            },
        )
    candidate = llm_provider_upsert_request.chat_default_candidate
    # The candidate only fills an unset chat default: a modal opened before
    # another admin set one must not replace it.
    if (
        candidate is not None
        and ModelRole.CHAT not in default_changes
        and fetch_role_model(db_session, ModelRole.CHAT) is None
    ):
        db_session.flush()
        candidate_model = fetch_model_configuration_by_provider_id_and_name(
            db_session, existing_llm_provider.id, candidate
        )
        if candidate_model is not None and model_can_hold_role(
            set(candidate_model.llm_model_flow_types), ModelRole.CHAT
        ):
            set_role_model__no_commit(
                db_session, ModelRole.CHAT, existing_llm_provider.id, candidate
            )
    # Only a new provider fills an unset voice default. Later saves keep an
    # admin's "No Default" choice.
    if (
        row_flow_types(llm_provider_upsert_request.provider, purpose)
        & set(VOICE_FLOW_TYPES)
        and llm_provider_upsert_request.id is None
    ):
        _assign_unset_voice_roles__no_commit(
            db_session,
            existing_llm_provider.id,
            llm_provider_upsert_request.provider,
            set(default_changes),
        )
    # Selecting one image model turns image generation on when nothing else
    # holds it, unless this save clears it on purpose. A save that selects
    # several leaves the choice to the admin.
    if (
        len(selected_image_model_ids) == 1
        and ModelRole.IMAGE_GENERATION not in default_changes
        and fetch_default_image_model_configuration_id(db_session) is None
    ):
        set_default_image_model__no_commit(db_session, selected_image_model_ids[0])

    update_group_llm_provider_relationships__no_commit(
        llm_provider_id=existing_llm_provider.id,
        group_ids=llm_provider_upsert_request.groups,
        db_session=db_session,
    )
    update_llm_provider_persona_relationships__no_commit(
        db_session=db_session,
        llm_provider_id=existing_llm_provider.id,
        persona_ids=llm_provider_upsert_request.personas,
    )

    # Defaults and image selections can enable rows after the chat writes.
    _validate_azure_chat_selection(db_session, existing_llm_provider)
    clear_personal_defaults_for_turned_off_models__no_commit(
        db_session, existing_llm_provider
    )
    try:
        db_session.commit()
    except Exception as e:
        db_session.rollback()
        raise ValueError(f"Failed to save LLM provider: {str(e)}") from e

    # Expire everything so the re-read refreshes the model collection and the
    # flows the Core statements changed behind the ORM, then load models and
    # flows eagerly: the view would otherwise lazy-load flows per model.
    provider_id = existing_llm_provider.id
    db_session.expire_all()
    saved_llm_provider = fetch_existing_llm_provider_by_id(provider_id, db_session)
    if saved_llm_provider is None:
        raise ValueError(f"LLM provider {provider_id} vanished after commit")
    return LLMProviderView.from_model(saved_llm_provider, include_voice_models=True)


def sync_model_configurations(
    db_session: Session,
    provider_id: int,
    models: list[SyncModelEntry],
) -> int:
    """Sync model configurations for a dynamic provider (OpenRouter, Bedrock, Ollama, etc.).

    Inserts NEW models and, for existing ones, adds any newly-reported capability
    flag (VISION/REASONING). Flags are only added, never removed; is_enabled and
    max_input_tokens are preserved. Caveat: an admin-removed flow is re-added on
    the next sync (ENG-4233).

    Args:
        db_session: Database session
        provider_id: Id of the LLM provider
        models: List of SyncModelEntry objects describing the fetched models

    Returns:
        Number of new models added
    """
    provider = fetch_existing_llm_provider_by_id(provider_id, db_session)
    if not provider:
        raise ValueError(f"LLM Provider with id={provider_id} not found")

    if provider.provider == LlmProviderNames.TYPESAFE and any(
        model.supports_chat for model in models
    ):
        raise ValueError("TypeSafe AI does not support chat model discovery")
    # Discovery stores models on chat rows only. A decision row's models come
    # from upsert_decision_provider.
    if provider.purpose != LLMProviderPurpose.CHAT:
        return 0

    existing_by_name = {mc.name: mc for mc in provider.model_configurations}
    roles_by_model_id: dict[int, set[ModelRole]] | None = None

    new_models: list[NewModelConfiguration] = []
    upgraded_count: int = 0
    for model in models:
        existing = existing_by_name.get(model.name)
        if existing is None:
            # A decision-only model belongs on a decision row; an image model
            # gets its row when the admin selects it.
            if (
                model.supports_decisions and not model.supports_chat
            ) or model.supports_image_generation:
                continue
            # Insert new model with is_enabled=False (user must explicitly enable)
            supported_flows = [LLMModelFlowType.CHAT] if model.supports_chat else []
            if model.supports_image_input:
                supported_flows.append(LLMModelFlowType.VISION)
            if model.supports_reasoning:
                supported_flows.append(LLMModelFlowType.REASONING)

            new_models.append(
                NewModelConfiguration(
                    name=model.name,
                    supported_flows=supported_flows,
                    is_enabled=False,
                    max_input_tokens=model.max_input_tokens,
                    display_name=model.display_name,
                    base_model=model.base_model,
                    is_router=model.is_router,
                )
            )
            continue

        # The deployment listing is the source of the model behind a
        # deployment, so a fetch that names it updates the row.
        if model.base_model and existing.base_model != model.base_model:
            existing.base_model = model.base_model
            upgraded_count += 1

        if model.is_router and not existing.is_router:
            existing.is_router = True
            upgraded_count += 1

        # Existing model: add newly-reported capability flags (additive only).
        # TODO(ENG-4233): durable admin flow removals.
        existing_flows = set(existing.stored_flow_types)
        missing_flows: list[LLMModelFlowType] = []
        if model.supports_chat and LLMModelFlowType.CHAT not in existing_flows:
            missing_flows.append(LLMModelFlowType.CHAT)
        if (
            model.supports_decisions
            and not model.supports_chat
            and LLMModelFlowType.CHAT in existing_flows
        ):
            if roles_by_model_id is None:
                roles_by_model_id = fetch_roles_by_model_id(db_session)
            held_roles = roles_by_model_id.get(existing.id, set())
            flows_without_chat = existing_flows - {LLMModelFlowType.CHAT}
            if any(
                not model_can_hold_role(flows_without_chat, role) for role in held_roles
            ):
                logger.warning(
                    "Keeping chat support on %s because it holds roles: %s",
                    existing.name,
                    ", ".join(sorted(role.value for role in held_roles)),
                )
            else:
                db_session.execute(
                    delete(LLMModelFlow).where(
                        LLMModelFlow.model_configuration_id == existing.id,
                        LLMModelFlow.llm_model_flow_type == LLMModelFlowType.CHAT,
                    )
                )
                upgraded_count += 1
        if model.supports_image_input and LLMModelFlowType.VISION not in existing_flows:
            missing_flows.append(LLMModelFlowType.VISION)
        if (
            model.supports_reasoning
            and LLMModelFlowType.REASONING not in existing_flows
        ):
            missing_flows.append(LLMModelFlowType.REASONING)

        for flow_type in missing_flows:
            create_new_flow_mapping__no_commit(
                db_session=db_session,
                model_configuration_id=existing.id,
                flow_type=flow_type,
            )
            upgraded_count += 1

    insert_new_model_configurations__no_commit(db_session, provider.id, new_models)
    new_count = len(new_models)

    if new_count > 0 or upgraded_count > 0:
        db_session.commit()

    return new_count


def fetch_existing_embedding_providers(
    db_session: Session,
) -> list[CloudEmbeddingProviderModel]:
    return list(db_session.scalars(select(CloudEmbeddingProviderModel)).all())


def fetch_existing_models(
    db_session: Session,
    flow_types: list[LLMModelFlowType],
) -> list[ModelConfiguration]:
    models = (
        select(ModelConfiguration)
        .where(model_capability_clause(flow_types))
        .options(selectinload(ModelConfiguration.llm_provider))
    )

    return list(db_session.scalars(models).all())


def fetch_existing_llm_providers(
    db_session: Session,
    flow_type_filter: list[LLMModelFlowType],
    only_public: bool = False,
    include_model_configurations: bool = True,
    include_voice_only: bool = False,
) -> list[LLMProviderModel]:
    """Fetch all LLM providers with optional filtering.

    Args:
        db_session: Database session
        flow_type_filter: List of flow types to filter by, empty list for no filter
        only_public: If True, only return public providers
        include_model_configurations: If False, leave model_configurations
            unloaded. A provider can hold tens of thousands of rows, so callers
            that only need a page use fetch_model_configurations_page instead.
        include_voice_only: Keep the voice rows (the admin listing). Chat-side
            callers leave them out.
    """
    stmt = select(LLMProviderModel)
    if not include_voice_only:
        stmt = stmt.where(~voice_provider_clause())

    if flow_type_filter:
        providers_with_flows = (
            select(ModelConfiguration.llm_provider_id)
            .where(model_capability_clause(flow_type_filter))
            .distinct()
        )
        stmt = stmt.where(LLMProviderModel.id.in_(providers_with_flows))

    stmt = stmt.options(
        selectinload(LLMProviderModel.groups),
        selectinload(LLMProviderModel.personas),
    )
    if include_model_configurations:
        stmt = stmt.options(selectinload(LLMProviderModel.model_configurations))

    providers = list(db_session.scalars(stmt).all())
    if only_public:
        return [provider for provider in providers if provider.is_public]
    return providers


class ModelConfigurationWindow(BaseModel):
    """One page of a provider's stored model rows and where the next starts."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    model_configurations: list[ModelConfiguration]
    next_offset: int | None


def fixed_azure_chat_model_ids(
    db_session: Session, providers: list[LLMProviderModel]
) -> dict[int, int | None]:
    """Resolve a sole alias or the deployment itself before search and paging.
    A missing match must still restrict the provider, even on an empty page."""
    fixed_ids = {p.id for p in providers if _fixed_azure_deployment(p)}
    if not fixed_ids:
        return {}
    rows = db_session.execute(
        select(
            ModelConfiguration.llm_provider_id,
            func.count(),
            func.min(ModelConfiguration.id),
            func.max(ModelConfiguration.id).filter(
                ModelConfiguration.name == LLMProviderModel.deployment_name
            ),
        )
        .join(
            LLMProviderModel, LLMProviderModel.id == ModelConfiguration.llm_provider_id
        )
        .where(
            ModelConfiguration.llm_provider_id.in_(fixed_ids),
            ModelConfiguration.is_enabled.is_(True),
            model_capability_clause([LLMModelFlowType.CHAT]),
        )
        .group_by(ModelConfiguration.llm_provider_id)
    )
    result: dict[int, int | None] = dict.fromkeys(fixed_ids)
    for provider_id, count, sole_id, matching_id in rows:
        result[provider_id] = sole_id if count == 1 else matching_id
    return result


def fetch_model_configurations_page(
    db_session: Session,
    provider_ids: list[int],
    offset: int = 0,
    name_query: str | None = None,
    flow_type: LLMModelFlowType | None = None,
    fixed_chat_ids: dict[int, int | None] | None = None,
) -> dict[int, ModelConfigurationWindow]:
    """The same LLM_PROVIDER_MODEL_PAGE_SIZE window of every provider's models,
    enabled first (routers before other enabled models, so a picker's router
    tab sees them all on page one) then by name. `name_query` narrows each
    provider to models whose name or display names contain it, so a picker can
    search models it has not paged in yet."""
    if not provider_ids:
        return {}

    row_number = (
        func.row_number()
        .over(
            partition_by=ModelConfiguration.llm_provider_id,
            order_by=(
                ModelConfiguration.is_enabled.desc(),
                ModelConfiguration.is_router.desc(),
                ModelConfiguration.name,
                ModelConfiguration.id,
            ),
        )
        .label("row_number")
    )
    ranked_stmt = select(ModelConfiguration.id.label("id"), row_number).where(
        ModelConfiguration.llm_provider_id.in_(provider_ids)
    )
    if flow_type is not None:
        ranked_stmt = ranked_stmt.where(model_capability_clause([flow_type]))
    if fixed_chat_ids:
        ranked_stmt = ranked_stmt.where(
            or_(
                ModelConfiguration.llm_provider_id.not_in(fixed_chat_ids.keys()),
                ModelConfiguration.id.in_(
                    [mid for mid in fixed_chat_ids.values() if mid is not None]
                ),
                ~model_capability_clause([LLMModelFlowType.CHAT]),
            )
        )
    if name_query:
        ranked_stmt = ranked_stmt.where(
            or_(
                ModelConfiguration.name.icontains(name_query, autoescape=True),
                ModelConfiguration.display_name.icontains(name_query, autoescape=True),
            )
        )
    ranked = ranked_stmt.subquery()

    # One row past the window says whether a next page exists, without a count.
    window_end = offset + LLM_PROVIDER_MODEL_PAGE_SIZE
    stmt = (
        select(ModelConfiguration)
        .join(ranked, ranked.c.id == ModelConfiguration.id)
        .where(ranked.c.row_number > offset, ranked.c.row_number <= window_end + 1)
        .order_by(ModelConfiguration.llm_provider_id, ranked.c.row_number)
    )
    rows_by_provider: dict[int, list[ModelConfiguration]] = {
        provider_id: [] for provider_id in provider_ids
    }
    for model_configuration in db_session.scalars(stmt):
        rows_by_provider[model_configuration.llm_provider_id].append(
            model_configuration
        )
    return {
        provider_id: ModelConfigurationWindow(
            model_configurations=rows[:LLM_PROVIDER_MODEL_PAGE_SIZE],
            next_offset=(
                window_end if len(rows) > LLM_PROVIDER_MODEL_PAGE_SIZE else None
            ),
        )
        for provider_id, rows in rows_by_provider.items()
    }


def fetch_first_accessible_llm_provider_by_type(
    provider_type: str,
    user: User,
    db_session: Session,
) -> LLMProviderModel | None:
    """Fetch the lowest-ID provider usable without a persona context.

    Load only the fields and relationships used by the existing access policy,
    then load the API key for the selected provider.
    """
    providers = db_session.scalars(
        select(LLMProviderModel)
        .where(
            LLMProviderModel.provider == provider_type,
            chat_provider_clause(),
        )
        .options(
            load_only(
                LLMProviderModel.id,
                LLMProviderModel.is_public,
            ),
            selectinload(LLMProviderModel.groups).load_only(UserGroup.id),
            selectinload(LLMProviderModel.personas).load_only(Persona.id),
        )
        .order_by(LLMProviderModel.id.asc())
    )
    user_group_ids = fetch_user_group_ids(db_session, user)
    can_manage_llms = has_global_permission(user, Permission.MANAGE_LLMS)
    provider = next(
        (
            provider
            for provider in providers
            if can_user_access_llm_provider(
                provider,
                user_group_ids,
                persona=None,
                can_manage_llms=can_manage_llms,
            )
        ),
        None,
    )
    if provider is not None:
        db_session.refresh(provider, attribute_names=["api_key"])
    return provider


def fetch_first_llm_provider(
    db_session: Session, provider: str
) -> LLMProviderModel | None:
    """The tenant's lowest-ID setup of this provider (the `provider` column,
    e.g. "openai"), for background work that runs for the whole tenant, not
    for one user."""
    return db_session.scalars(
        select(LLMProviderModel)
        .where(LLMProviderModel.provider == provider, chat_provider_clause())
        .order_by(LLMProviderModel.id.asc())
        .limit(1)
    ).first()


def fetch_all_accessible_llm_providers(
    db_session: Session, user: User
) -> list[LLMProviderView]:
    """Every provider the ``user`` can access (is_public / group rules).
    persona=None below: with no persona context, a provider restricted to
    specific personas is intentionally excluded even when otherwise public."""
    provider_models = db_session.scalars(
        select(LLMProviderModel)
        .where(~voice_provider_clause())
        .order_by(LLMProviderModel.id.asc())
        .options(
            selectinload(LLMProviderModel.model_configurations),
            selectinload(LLMProviderModel.groups),
            selectinload(LLMProviderModel.personas),
        )
    )
    user_group_ids = fetch_user_group_ids(db_session, user)
    can_manage_llms = has_global_permission(user, Permission.MANAGE_LLMS)
    # This per-turn catalog never uses the key (the gateway injects it per
    # selected model), so skip the per-provider decrypt + audit.
    return [
        LLMProviderView.from_model(p, include_api_key=False)
        for p in provider_models
        if can_user_access_llm_provider(
            p, user_group_ids, persona=None, can_manage_llms=can_manage_llms
        )
    ]


def fetch_all_llm_providers_accessible_in_any_context(
    db_session: Session, user: User
) -> list[LLMProviderView]:
    """Return providers usable globally or through any agent the user can access."""
    accessible_persona_ids = {
        persona.id
        for persona in get_raw_personas_for_user(
            user,
            db_session,
            get_editable=False,
            include_slack_bot_personas=True,
        )
    }
    provider_models = fetch_existing_llm_providers(db_session, [])
    user_group_ids = fetch_user_group_ids(db_session, user)
    can_manage_llms = has_global_permission(user, Permission.MANAGE_LLMS)

    def is_accessible(provider: LLMProviderModel) -> bool:
        if can_user_access_llm_provider(
            provider, user_group_ids, persona=None, can_manage_llms=can_manage_llms
        ):
            return True
        return any(
            persona.id in accessible_persona_ids
            and can_user_access_llm_provider(
                provider, user_group_ids, persona, can_manage_llms=can_manage_llms
            )
            for persona in provider.personas
        )

    return [
        LLMProviderView.from_model(provider, include_api_key=False)
        for provider in provider_models
        if is_accessible(provider)
    ]


def fetch_existing_llm_provider(
    name: str, db_session: Session, include_model_configurations: bool = True
) -> LLMProviderModel | None:
    # Duplicate names can predate upsert validation; order by id for determinism.
    stmt = (
        select(LLMProviderModel)
        .where(LLMProviderModel.name == name)
        .order_by(LLMProviderModel.id)
        .options(
            selectinload(LLMProviderModel.groups),
            selectinload(LLMProviderModel.personas),
        )
    )
    if include_model_configurations:
        stmt = stmt.options(selectinload(LLMProviderModel.model_configurations))

    return db_session.scalar(stmt)


def fetch_existing_llm_provider_by_id(
    id: int, db_session: Session, include_model_configurations: bool = True
) -> LLMProviderModel | None:
    stmt = (
        select(LLMProviderModel)
        .where(LLMProviderModel.id == id)
        .options(
            selectinload(LLMProviderModel.groups),
            selectinload(LLMProviderModel.personas),
        )
    )
    if include_model_configurations:
        stmt = stmt.options(selectinload(LLMProviderModel.model_configurations))

    return db_session.scalar(stmt)


def get_llm_provider_by_pk(
    db_session: Session, provider_id: int
) -> LLMProviderModel | None:
    """Primary-key lookup. Unlike `fetch_existing_llm_provider_by_id`, this returns
    the row the session already holds without a query, and adds no eager loads."""
    return db_session.get(LLMProviderModel, provider_id)


def add_llm_provider__no_commit(
    db_session: Session, llm_provider: LLMProviderModel
) -> None:
    """Add a newly built provider row as is. The caller flushes to get its id."""
    db_session.add(llm_provider)


def add_model_configuration__no_commit(
    db_session: Session, model_configuration: ModelConfiguration
) -> None:
    """Add a newly built model configuration row as is. The caller flushes to
    get its id."""
    db_session.add(model_configuration)


def fetch_accessible_llm_provider_by_id(
    db_session: Session, user: User, provider_id: int
) -> LLMProviderView | None:
    """``provider_id``'s view when ``user`` may access it (is_public / group
    rules; persona-restricted providers are excluded — no persona context)."""
    provider_model = fetch_existing_llm_provider_by_id(provider_id, db_session)
    if provider_model is None:
        return None
    user_group_ids = fetch_user_group_ids(db_session, user)
    if not can_user_access_llm_provider(
        provider_model,
        user_group_ids,
        persona=None,
        can_manage_llms=has_global_permission(user, Permission.MANAGE_LLMS),
    ):
        return None
    return LLMProviderView.from_model(provider_model)


def fetch_existing_llm_provider_by_name_and_type(
    name: str, provider_type: str, db_session: Session
) -> LLMProviderModel | None:
    """Return the provider matching both display name and provider type.

    Returns None if zero or multiple matches are found — multiple matches mean
    the name is ambiguous (user may have created a provider with the same name)
    so the caller should not assume which one to use.
    """
    results = list(
        db_session.scalars(
            select(LLMProviderModel)
            .where(
                LLMProviderModel.name == name,
                LLMProviderModel.provider == provider_type,
                chat_provider_clause(),
            )
            .options(
                selectinload(LLMProviderModel.model_configurations),
                selectinload(LLMProviderModel.groups),
                selectinload(LLMProviderModel.personas),
            )
        )
    )
    if len(results) > 1:
        logger.warning(
            "Found %d providers with name='%s' and type='%s'; skipping ambiguous match.",
            len(results),
            name,
            provider_type,
        )
        return None
    return results[0] if results else None


def fetch_existing_llm_provider_by_type_nameless(
    provider_type: str, db_session: Session
) -> LLMProviderModel | None:
    """Return the first unnamed provider of the given type (e.g. "openai").

    Logs a warning if more than one nameless provider of the type exists, since
    the choice is ambiguous.
    """
    results = list(
        db_session.scalars(
            select(LLMProviderModel)
            .where(
                LLMProviderModel.provider == provider_type,
                LLMProviderModel.name.is_(None),
                chat_provider_clause(),
            )
            .options(
                selectinload(LLMProviderModel.model_configurations),
                selectinload(LLMProviderModel.groups),
                selectinload(LLMProviderModel.personas),
            )
        )
    )
    if len(results) > 1:
        logger.warning(
            "Found %d nameless providers of type '%s'; returning the first (id=%d).",
            len(results),
            provider_type,
            results[0].id,
        )
    return results[0] if results else None


def fetch_embedding_provider(
    db_session: Session, provider_type: EmbeddingProvider
) -> CloudEmbeddingProviderModel | None:
    return db_session.scalar(
        select(CloudEmbeddingProviderModel).where(
            CloudEmbeddingProviderModel.provider_type == provider_type
        )
    )


def fetch_roles_by_model_id(db_session: Session) -> dict[int, set[ModelRole]]:
    """Which roles each model configuration holds. One model commonly holds
    several (the chat model often processes images too)."""
    rows = db_session.execute(
        select(
            ModelRoleAssignment.model_configuration_id, ModelRoleAssignment.role
        ).where(ModelRoleAssignment.model_configuration_id.is_not(None))
    ).all()

    roles: dict[int, set[ModelRole]] = {}
    for model_configuration_id, role in rows:
        roles.setdefault(model_configuration_id, set()).add(role)
    return roles


def fetch_role_model(
    db_session: Session,
    role: ModelRole,
) -> ModelConfiguration | None:
    """The model that holds `role`, or None when the role is empty."""
    return db_session.scalar(
        select(ModelConfiguration)
        .options(selectinload(ModelConfiguration.llm_provider))
        .join(
            ModelRoleAssignment,
            ModelRoleAssignment.model_configuration_id == ModelConfiguration.id,
        )
        .where(ModelRoleAssignment.role == role)
    )


def fetch_llm_providers_with_router_models(
    db_session: Session,
) -> list[LLMProviderModel]:
    """Providers that own at least one router model configuration, each with
    only its router rows loaded (`provider.model_configurations` is routers
    only). For pickers offering a routing target without paging a whole
    catalog."""
    return list(
        db_session.scalars(
            select(LLMProviderModel)
            .where(
                LLMProviderModel.model_configurations.any(
                    ModelConfiguration.is_router == True  # noqa: E712
                )
            )
            .options(
                selectinload(
                    LLMProviderModel.model_configurations.and_(
                        ModelConfiguration.is_router == True  # noqa: E712
                    )
                )
            )
            .order_by(LLMProviderModel.id)
        )
    )


def mark_model_configuration_enabled(
    db_session: Session, model_configuration: ModelConfiguration
) -> bool:
    """Flip `is_enabled` on and commit. False when it was already enabled, so
    the caller can skip downstream work like cache invalidation."""
    if model_configuration.is_enabled:
        return False
    model_configuration.is_enabled = True
    _validate_azure_chat_selection(db_session, model_configuration.llm_provider)
    db_session.commit()
    return True


def require_router_model_configuration(
    db_session: Session, model_configuration_id: int
) -> ModelConfiguration:
    model_configuration: ModelConfiguration | None = fetch_model_configuration_by_id(
        db_session, model_configuration_id
    )
    if model_configuration is None or not model_configuration.is_router:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Model routing requires a router model configuration.",
        )
    return model_configuration


def fetch_llm_provider_view(
    db_session: Session, provider_name: str
) -> LLMProviderView | None:
    provider_model = fetch_existing_llm_provider(
        name=provider_name, db_session=db_session
    )
    if not provider_model:
        return None
    return LLMProviderView.from_model(provider_model)


def remove_embedding_provider(
    db_session: Session, provider_type: EmbeddingProvider
) -> None:
    db_session.execute(
        delete(SearchSettings).where(SearchSettings.provider_type == provider_type)
    )

    # Delete the embedding provider
    db_session.execute(
        delete(CloudEmbeddingProviderModel).where(
            CloudEmbeddingProviderModel.provider_type == provider_type
        )
    )

    db_session.commit()


def clear_personal_defaults_for_turned_off_models__no_commit(
    db_session: Session, provider: LLMProviderModel
) -> int:
    """Clear each user's personal default model that names a model of this
    provider which is turned off. That user then follows the workspace
    default, also after the model is turned on again. Returns the number of
    users changed.

    A personal default is stored as
    "<provider display name>__<provider type>__<model name>", with an optional
    "__mc:<model configuration id>" at the end. See `remove_llm_provider` for
    the display names of a nameless provider."""
    display_names = [provider.name] if provider.name else ["", str(provider.id)]
    prefixes = [f"{name}__{provider.provider}__" for name in display_names]
    saved = db_session.execute(
        select(UserPreferences.user_id, UserPreferences.default_model).where(
            or_(
                *(
                    UserPreferences.default_model.startswith(prefix, autoescape=True)
                    for prefix in prefixes
                )
            )
        )
    ).all()
    if not saved:
        return 0

    db_session.flush()
    models = db_session.execute(
        select(
            ModelConfiguration.id,
            ModelConfiguration.name,
            ModelConfiguration.is_enabled,
        ).where(ModelConfiguration.llm_provider_id == provider.id)
    ).all()
    # Keyed by text: a saved value is user input, so its id is compared and
    # never converted.
    enabled_by_id = {str(model.id): model.is_enabled for model in models}
    enabled_by_name = {model.name: model.is_enabled for model in models}

    turned_off_user_ids = []
    for user_id, default_model in saved:
        prefix = next((p for p in prefixes if default_model.startswith(p)), None)
        if prefix is None:
            continue
        model_name = default_model[len(prefix) :]
        _, marker, id_text = model_name.rpartition("__mc:")
        # Another provider can have the same display name and type. The id
        # says whose model this is.
        enabled = (
            enabled_by_id.get(id_text) if marker else enabled_by_name.get(model_name)
        )
        if enabled is False:
            turned_off_user_ids.append(user_id)

    if turned_off_user_ids:
        db_session.execute(
            update(UserPreferences)
            .where(UserPreferences.user_id.in_(turned_off_user_ids))
            .values(default_model=None)
        )
    return len(turned_off_user_ids)


def remove_llm_provider(
    db_session: Session, provider_id: int, commit: bool = True
) -> None:
    provider = db_session.get(LLMProviderModel, provider_id)
    if not provider:
        raise ValueError("LLM Provider not found")

    for persona in get_personas_using_provider(db_session, provider_id):
        persona.default_model_configuration_id = None
    release_models_from_limits__no_commit(
        db_session, [model.id for model in provider.model_configurations]
    )

    # Clear personal default models referencing this provider. They are stored
    # as "<provider display name>__<provider type>__<model name>" strings, so
    # they'd otherwise dangle forever and silently resolve to an arbitrary
    # provider in the UI instead of the global default. Display names are not
    # unique at the DB level, so include the provider type in the match.
    # Nameless providers have been serialized with either an empty display
    # name or the provider id depending on the frontend writer, so match both.
    display_names = [provider.name] if provider.name else ["", str(provider.id)]
    db_session.execute(
        update(UserPreferences)
        .where(
            or_(
                *(
                    UserPreferences.default_model.startswith(
                        f"{display_name}__{provider.provider}__", autoescape=True
                    )
                    for display_name in display_names
                )
            )
        )
        .values(default_model=None)
    )

    db_session.execute(
        delete(LLMProvider__UserGroup).where(
            LLMProvider__UserGroup.llm_provider_id == provider_id
        )
    )
    db_session.execute(
        delete(LLMProviderModel).where(LLMProviderModel.id == provider_id)
    )
    if commit:
        db_session.commit()
    else:
        db_session.flush()


def update_default_vision_provider(
    provider_id: int, vision_model: str, db_session: Session
) -> None:
    provider = db_session.scalar(
        select(LLMProviderModel).where(
            LLMProviderModel.id == provider_id,
        )
    )

    if provider is None:
        raise ValueError(f"LLM Provider with id={provider_id} does not exist")

    if not model_supports_image_input(
        vision_model, provider.provider, provider.deployment_name
    ):
        raise ValueError(
            f"Model '{vision_model}' for provider '{provider.provider} does not support image input"
        )

    set_role_model(db_session, ModelRole.IMAGE_PROCESSING, provider_id, vision_model)


def fetch_auto_mode_providers(db_session: Session) -> list[LLMProviderModel]:
    """Fetch all LLM providers that are in Auto mode."""
    query = (
        select(LLMProviderModel)
        .where(LLMProviderModel.is_auto_mode.is_(True))
        .options(selectinload(LLMProviderModel.model_configurations))
    )
    return list(db_session.scalars(query).all())


def fetch_model_names_in_use(db_session: Session, provider_id: int) -> set[str]:
    """The provider's models that are enabled or hold a role. The model of a
    task role, such as chat naming, can be disabled."""
    return set(
        db_session.scalars(
            select(ModelConfiguration.name).where(
                ModelConfiguration.llm_provider_id == provider_id,
                or_(
                    ModelConfiguration.is_enabled.is_(True),
                    select(ModelRoleAssignment.role)
                    .where(
                        ModelRoleAssignment.model_configuration_id
                        == ModelConfiguration.id
                    )
                    .exists(),
                ),
            )
        ).all()
    )


def set_enabled_models(
    db_session: Session, provider: LLMProviderModel, enabled_names: set[str]
) -> int:
    """Enable exactly ``enabled_names`` among the provider's models, and
    disable the rest. Returns the number of models changed."""
    enabled = db_session.execute(
        update(ModelConfiguration)
        .where(
            ModelConfiguration.llm_provider_id == provider.id,
            ModelConfiguration.name.in_(enabled_names),
            ModelConfiguration.is_enabled == False,  # noqa: E712
        )
        .values(is_enabled=True)
        .execution_options(synchronize_session="fetch")
    )
    disabled = db_session.execute(
        update(ModelConfiguration)
        .where(
            ModelConfiguration.llm_provider_id == provider.id,
            ModelConfiguration.name.not_in(enabled_names),
            ModelConfiguration.is_enabled == True,  # noqa: E712
            # The chat recommendations do not manage voice or image models.
            ~model_has_voice_flow(),
            ~model_capability_clause([LLMModelFlowType.IMAGE_GENERATION]),
        )
        .values(is_enabled=False)
        .execution_options(synchronize_session="fetch")
    )
    changes = int(enabled.rowcount) + int(disabled.rowcount)  # ty: ignore[unresolved-attribute]
    clear_personal_defaults_for_turned_off_models__no_commit(db_session, provider)
    db_session.commit()
    if changes:
        db_session.refresh(provider)
    return changes


def sync_auto_mode_models(
    db_session: Session,
    provider: LLMProviderModel,
    released_model_names: list[str],
    retired_model_names: set[str],
) -> int:
    """Apply a lab's model releases and retirements to an auto-update provider.

    Released models the provider does not have yet are added and selected.
    Retired models are removed, unless they hold a default or are image
    models, which the chat catalog does not manage. A retired model an agent or contextual RAG uses is
    disabled instead. The admin's selection of every other model and all
    defaults stay as they are.

    Returns the number of changes made.
    """
    existing_names = set(
        db_session.scalars(
            select(ModelConfiguration.name).where(
                ModelConfiguration.llm_provider_id == provider.id
            )
        ).all()
    )

    changes = 0
    for model_name in released_model_names:
        # A chat row never gains a voice model.
        if (
            model_name in existing_names
            or voice_catalog_model(provider.provider, model_name) is not None
        ):
            continue
        insert_new_model_configuration__no_commit(
            db_session=db_session,
            llm_provider_id=provider.id,
            model_name=model_name,
            supported_flows=list(
                _model_protocol_flows(
                    provider.provider, model_name, None, provider.purpose
                )
            ),
            is_enabled=True,
            max_input_tokens=None,
            # No name shows the suggested one.
            display_name=None,
        )
        existing_names.add(model_name)
        changes += 1

    retired_names = existing_names & retired_model_names
    if retired_names:
        holds_a_role = (
            select(ModelRoleAssignment.role)
            .where(ModelRoleAssignment.model_configuration_id == ModelConfiguration.id)
            .exists()
        )
        is_image_model = (
            select(LLMModelFlow.model_configuration_id)
            .where(
                LLMModelFlow.model_configuration_id == ModelConfiguration.id,
                LLMModelFlow.llm_model_flow_type == LLMModelFlowType.IMAGE_GENERATION,
            )
            .exists()
        )
        chosen_elsewhere = or_(
            select(Persona.id)
            .where(Persona.default_model_configuration_id == ModelConfiguration.id)
            .exists(),
            select(SearchSettings.id)
            .where(
                SearchSettings.contextual_rag_model_configuration_id
                == ModelConfiguration.id
            )
            .exists(),
        )
        retired = (
            ModelConfiguration.llm_provider_id == provider.id,
            ModelConfiguration.name.in_(retired_names),
            ~holds_a_role,
            ~is_image_model,
            ~model_has_voice_flow(),
        )
        # Before any model row is written: the release takes card locks, then
        # model locks, in the order every other writer takes them.
        release_models_from_limits__no_commit(
            db_session,
            db_session.scalars(
                select(ModelConfiguration.id).where(*retired, ~chosen_elsewhere)
            ).all(),
        )
        disabled = db_session.execute(
            update(ModelConfiguration)
            .where(
                *retired,
                chosen_elsewhere,
                ModelConfiguration.is_enabled == True,  # noqa: E712
            )
            .values(is_enabled=False)
            .execution_options(synchronize_session="fetch")
        )
        changes += int(disabled.rowcount)  # ty: ignore[unresolved-attribute]
        removed = db_session.execute(
            delete(ModelConfiguration)
            .where(*retired, ~chosen_elsewhere)
            .execution_options(synchronize_session="fetch")
        )
        changes += int(removed.rowcount)  # ty: ignore[unresolved-attribute]

    clear_personal_defaults_for_turned_off_models__no_commit(db_session, provider)
    db_session.commit()
    if changes:
        db_session.refresh(provider)
    return changes


def create_new_flow_mapping__no_commit(
    db_session: Session,
    model_configuration_id: int,
    flow_type: LLMModelFlowType,
) -> LLMModelFlow:
    result = db_session.execute(
        insert(LLMModelFlow)
        .values(
            model_configuration_id=model_configuration_id,
            llm_model_flow_type=flow_type,
        )
        .on_conflict_do_nothing()
        .returning(LLMModelFlow)
    )

    flow = result.scalar()
    if not flow:
        flow = db_session.scalar(
            select(LLMModelFlow).where(
                LLMModelFlow.model_configuration_id == model_configuration_id,
                LLMModelFlow.llm_model_flow_type == flow_type,
            )
        )
    if not flow:
        raise ValueError(
            f"Failed to create or find flow mapping for model_configuration_id={model_configuration_id} and flow_type={flow_type}"
        )

    return flow


def _apply_legacy_custom_name(
    existing: ModelConfiguration, model_config: ModelConfigurationUpsertRequest
) -> None:
    """Keeps the deprecated column an older Terraform provider reads back. When
    that provider removes its custom name, the name it set is cleared too, as
    before the names were folded together."""
    if not model_config.legacy_custom_name_sent:
        return
    cleared = not (model_config.custom_display_name or "").strip()
    # Only clear a name the older provider set: compare its stored form, so a
    # different admin rename survives.
    if (
        cleared
        and existing.custom_display_name is not None
        and existing.display_name
        == stored_display_name(existing.name, existing.custom_display_name)
    ):
        existing.display_name = None
    existing.custom_display_name = model_config.custom_display_name


def stored_display_name(model_name: str, display_name: str | None) -> str | None:  # noqa: ARG001
    """An admin's display name as stored: trimmed, and null for an empty one.
    Null shows the model's suggested name, computed when read."""
    if display_name is None:
        return None
    return display_name.strip() or None


class NewModelConfiguration(BaseModel):
    """One model row to insert, with the flows it supports."""

    name: str
    supported_flows: list[LLMModelFlowType]
    is_enabled: bool
    max_input_tokens: int | None
    display_name: str | None
    base_model: str | None = None
    reasoning_effort_max: ReasoningEffort | None = None
    reasoning_effort_default: ReasoningEffort | None = None
    temperature_default: float | None = None
    is_router: bool = False
    # Deprecated; see ModelConfigurationUpsertRequest.custom_display_name.
    custom_display_name: str | None = None


# Rows per INSERT. Keeps bind-parameter counts modest while tens of
# thousands of models still take tens of statements, not thousands.
_MODEL_INSERT_CHUNK = 1000


def insert_new_model_configurations__no_commit(
    db_session: Session,
    llm_provider_id: int,
    models: list[NewModelConfiguration],
) -> dict[str, int]:
    """Bulk-insert model rows and their flow rows, a few statements per
    thousand models instead of several per model. Returns name -> id for the
    rows actually inserted. Names this provider already stores are skipped
    and get no flow rows."""
    inserted: dict[str, int] = {}
    for start in range(0, len(models), _MODEL_INSERT_CHUNK):
        chunk = models[start : start + _MODEL_INSERT_CHUNK]
        rows = db_session.execute(
            insert(ModelConfiguration)
            .values(
                [
                    {
                        "llm_provider_id": llm_provider_id,
                        "name": model.name,
                        "base_model": model.base_model,
                        "is_enabled": model.is_enabled,
                        "max_input_tokens": model.max_input_tokens,
                        "display_name": model.display_name,
                        "custom_display_name": model.custom_display_name,
                        "supports_image_input": LLMModelFlowType.VISION
                        in model.supported_flows,
                        "reasoning_effort_max": model.reasoning_effort_max,
                        "reasoning_effort_default": model.reasoning_effort_default,
                        "temperature_default": model.temperature_default,
                        "is_router": model.is_router,
                    }
                    for model in chunk
                ]
            )
            .on_conflict_do_nothing()
            .returning(ModelConfiguration.id, ModelConfiguration.name)
        ).all()
        inserted.update({name: model_id for model_id, name in rows})

    flow_rows = [
        {
            "model_configuration_id": inserted[model.name],
            "llm_model_flow_type": flow_type,
        }
        for model in models
        if model.name in inserted
        for flow_type in model.supported_flows
    ]
    for start in range(0, len(flow_rows), _MODEL_INSERT_CHUNK):
        db_session.execute(
            insert(LLMModelFlow)
            .values(flow_rows[start : start + _MODEL_INSERT_CHUNK])
            .on_conflict_do_nothing()
        )
    return inserted


def insert_new_model_configuration__no_commit(
    db_session: Session,
    llm_provider_id: int,
    model_name: str,
    supported_flows: list[LLMModelFlowType],
    is_enabled: bool,
    max_input_tokens: int | None,
    display_name: str | None,
    reasoning_effort_max: ReasoningEffort | None = None,
    reasoning_effort_default: ReasoningEffort | None = None,
    temperature_default: float | None = None,
) -> int | None:
    inserted = insert_new_model_configurations__no_commit(
        db_session,
        llm_provider_id,
        [
            NewModelConfiguration(
                name=model_name,
                supported_flows=supported_flows,
                is_enabled=is_enabled,
                max_input_tokens=max_input_tokens,
                display_name=display_name,
                reasoning_effort_max=reasoning_effort_max,
                reasoning_effort_default=reasoning_effort_default,
                temperature_default=temperature_default,
            )
        ],
    )
    return inserted.get(model_name)


def update_model_configuration__no_commit(
    db_session: Session,
    model_configuration_id: int,
    supported_flows: list[LLMModelFlowType],
    is_enabled: bool,
    max_input_tokens: int | None,
    display_name: str | None,
    base_model: str | None,
    reasoning_effort_max: ReasoningEffort | None = None,
    reasoning_effort_default: ReasoningEffort | None = None,
    temperature_default: float | None = None,
) -> None:
    result = db_session.execute(
        update(ModelConfiguration)
        .values(
            is_enabled=is_enabled,
            base_model=base_model,
            max_input_tokens=max_input_tokens,
            display_name=display_name,
            supports_image_input=LLMModelFlowType.VISION in supported_flows,
            reasoning_effort_max=reasoning_effort_max,
            reasoning_effort_default=reasoning_effort_default,
            temperature_default=temperature_default,
        )
        .where(ModelConfiguration.id == model_configuration_id)
        .returning(ModelConfiguration)
    )

    model_configuration = result.scalar()
    if not model_configuration:
        raise ValueError(
            f"Failed to update model configuration with id={model_configuration_id}"
        )

    new_flows = {
        flow_type
        for flow_type in supported_flows
        if flow_type not in model_configuration.stored_flow_types
    }
    # Without this filter an ordinary provider update deletes them, and the
    # deployment default each one carries goes with it.
    reconciled_flows = {
        LLMModelFlowType.CHAT,
        LLMModelFlowType.DECISION,
        LLMModelFlowType.VISION,
        LLMModelFlowType.REASONING,
        # The upsert keeps a stored voice flow unless the save turns it off.
        LLMModelFlowType.STT,
        LLMModelFlowType.TTS,
    }
    removed_flows = {
        flow_type
        for flow_type in model_configuration.stored_flow_types
        if flow_type not in supported_flows and flow_type in reconciled_flows
    }

    for flow_type in new_flows:
        create_new_flow_mapping__no_commit(
            db_session=db_session,
            model_configuration_id=model_configuration_id,
            flow_type=flow_type,
        )

    for flow_type in removed_flows:
        db_session.execute(
            delete(LLMModelFlow).where(
                LLMModelFlow.model_configuration_id == model_configuration_id,
                LLMModelFlow.llm_model_flow_type == flow_type,
            )
        )

    db_session.flush()
    # The writes above bypass the loaded collection; a later role check in this
    # session must read the new flows.
    db_session.expire(model_configuration, ["llm_model_flows"])


class ImageSelectionState(BaseModel):
    """A model row's state before a save: enabled, and selected for images
    (enabled with the image generation flow)."""

    enabled: bool
    image_selected: bool


def image_model_names(image_models: list[ImageModelRequest]) -> list[str]:
    """The requested image model names, stripped. Refuses an empty name and a
    name sent twice, before the save writes anything."""
    names = [image_model.name.strip() for image_model in image_models]
    if any(not name for name in names):
        raise ValueError("An image model needs a name")
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValueError(f"Image models sent more than once: {', '.join(duplicates)}")
    return names


def apply_image_model_changes__no_commit(
    db_session: Session,
    llm_provider_id: int,
    image_models: list[ImageModelRequest],
    roles_by_model_id: dict[int, set[ModelRole]],
    prior_state: dict[str, ImageSelectionState],
) -> list[int]:
    """Selects, deselects and renames a provider's image models. As for every
    other model, `is_enabled` is the selection: a deselected model keeps its
    row. Each model sent has the image generation capability. A model that
    holds a role it keeps (`roles_by_model_id`) cannot be disabled.
    `prior_state` is each row's state before the save, so writes earlier in
    the same save do not hide a new selection. Returns the models enabled at
    the end that were not selected for images before, in request order."""
    names = image_model_names(image_models)
    stored = {
        mc.name: mc
        for mc in db_session.scalars(
            select(ModelConfiguration).where(
                ModelConfiguration.llm_provider_id == llm_provider_id
            )
        )
    }
    touched: list[tuple[ModelConfiguration, bool]] = []
    for name, image_model in zip(names, image_models, strict=True):
        model_configuration = stored.get(name)
        renames = "display_name" in image_model.model_fields_set
        prior = prior_state.get(name)
        if model_configuration is None:
            # A model left unselected needs no row.
            if not image_model.is_enabled:
                continue
            model_configuration = ModelConfiguration(
                llm_provider_id=llm_provider_id,
                name=name,
                is_enabled=True,
                base_model=image_model.base_model,
                # No name shows the suggested one.
                display_name=(
                    stored_display_name(name, image_model.display_name)
                    if renames
                    else None
                ),
            )
            db_session.add(model_configuration)
            db_session.flush()
            stored[name] = model_configuration
        else:
            was_enabled = (
                prior.enabled if prior is not None else model_configuration.is_enabled
            )
            held_roles = (
                roles_by_model_id.get(model_configuration.id, set()) & _ENABLED_ROLES
            )
            if was_enabled and not image_model.is_enabled and held_roles:
                held = ", ".join(sorted(role.value for role in held_roles))
                raise ValueError(
                    f"Cannot disable the default model '{name}'. It is the default "
                    f"for: {held}. Please change those defaults before disabling."
                )
            model_configuration.is_enabled = image_model.is_enabled
            if "base_model" in image_model.model_fields_set:
                model_configuration.base_model = image_model.base_model
            if renames:
                model_configuration.display_name = stored_display_name(
                    name, image_model.display_name
                )
        add_image_generation_flow__no_commit(db_session, model_configuration.id)
        touched.append(
            (model_configuration, prior is not None and prior.image_selected)
        )
    db_session.flush()
    # The final state decides: a model enabled now that was not an enabled
    # image model before the save is a new selection.
    return [
        model_configuration.id
        for model_configuration, was_image_selected in touched
        if model_configuration.is_enabled and not was_image_selected
    ]


def apply_default_changes__no_commit(
    db_session: Session,
    default_changes: dict[ModelRole, DefaultModel | None],
) -> None:
    """Moves each listed role to its model, or clears it (None)."""
    for role, new_model in default_changes.items():
        if new_model is None:
            clear_role__no_commit(db_session, role)
        else:
            set_role_model__no_commit(
                db_session, role, new_model.provider_id, new_model.model_name
            )


def set_role_model__no_commit(
    db_session: Session,
    role: ModelRole,
    provider_id: int,
    model_name: str,
) -> None:
    """Gives `role` to a provider's model, after checking that the model's
    capabilities can service it."""
    model_config = fetch_model_configuration_by_provider_id_and_name(
        db_session, provider_id, model_name
    )
    if model_config is None:
        raise ValueError(
            f"Model '{model_name}' is not a valid model for provider_id={provider_id}"
        )
    if not model_can_hold_role(set(model_config.llm_model_flow_types), role):
        raise ValueError(
            f"Model '{model_name}' cannot be the {role.value} model: it lacks "
            "the capabilities that role needs"
        )
    db_session.execute(
        insert(ModelRoleAssignment)
        .values(role=role, model_configuration_id=model_config.id)
        .on_conflict_do_update(
            index_elements=[ModelRoleAssignment.role],
            set_={"model_configuration_id": model_config.id},
        )
    )
    if role in _ENABLED_ROLES and not model_config.is_enabled:
        model_config.is_enabled = True
        _validate_azure_chat_selection(db_session, model_config.llm_provider)


def set_role_model(
    db_session: Session,
    role: ModelRole,
    provider_id: int,
    model_name: str,
) -> None:
    set_role_model__no_commit(db_session, role, provider_id, model_name)
    db_session.commit()


def clear_role__no_commit(db_session: Session, role: ModelRole) -> None:
    """Leaves `role` empty, which turns its feature off."""
    db_session.execute(
        delete(ModelRoleAssignment).where(ModelRoleAssignment.role == role)
    )


def clear_role(db_session: Session, role: ModelRole) -> None:
    clear_role__no_commit(db_session, role)
    db_session.commit()
