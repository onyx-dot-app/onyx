from __future__ import annotations

from functools import cached_property
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from onyx.db.enums import LLMModelFlowType, LLMProviderPurpose, ModelRole
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.api_surfaces import resolve_api_surface, resolve_serving_provider
from onyx.llm.capabilities import static_capabilities
from onyx.llm.constants import DYNAMIC_LLM_PROVIDERS, LlmProviderNames
from onyx.llm.model_capabilities import (
    anthropic_supports_thinking,
    catalog_model_supports_image_input,
    configured_model_max_input_tokens,
    model_is_reasoning_model,
    supported_reasoning_efforts,
)
from onyx.llm.model_capabilities import (
    model_identity_names as resolve_model_identity_names,
)
from onyx.llm.models import (
    ReasoningEffort,
    parse_user_selectable_reasoning_effort,
    reasoning_effort_exceeds,
)
from onyx.server.manage.llm.utils import (
    extract_vendor_from_model_name,
    filter_model_configurations,
    is_reasoning_model,
)

if TYPE_CHECKING:
    from onyx.db.models import LLMProvider as LLMProviderModel
    from onyx.db.models import ModelConfiguration as ModelConfigurationModel

T = TypeVar("T", "LLMProviderDescriptor", "LLMProviderView", "VisionProviderResponse")


class EnabledModelFields(BaseModel):
    """`is_enabled`: the admin enabled this model on this provider, so model
    pickers show it. `is_visible` is its deprecated name, kept for pinned
    Terraform and API clients: accepted as input (when both are sent,
    `is_enabled` wins) and echoed in responses."""

    is_enabled: bool

    @model_validator(mode="before")
    @classmethod
    def _accept_deprecated_is_visible(cls, data: Any) -> Any:
        if isinstance(data, dict) and "is_visible" in data:
            data = dict(data)
            deprecated = data.pop("is_visible")
            data.setdefault("is_enabled", deprecated)
        return data

    # Deprecated: use is_enabled.
    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_visible(self) -> bool:
        return self.is_enabled


def ensure_default_within_max(
    default: ReasoningEffort | None, maximum: ReasoningEffort | None
) -> None:
    """Reject a policy whose default the cap would immediately override.

    Pass the values that end up STORED, not just those a request carried.
    """
    if (
        default is not None
        and maximum is not None
        and reasoning_effort_exceeds(default, maximum)
    ):
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST,
            "reasoning_effort_default cannot exceed reasoning_effort_max",
        )


# Shown for a stored api_secret, which is never returned in clear.
STORED_API_SECRET_PLACEHOLDER = "********"
_VOICE_CONFIG_CREDENTIAL_KEYS = frozenset({"api_key", "api_secret"})


def _contains_credential_key(value: dict[str, Any] | list[Any]) -> bool:
    items = value.items() if isinstance(value, dict) else enumerate(value)
    for key, nested in items:
        if isinstance(key, str) and key.lower() in _VOICE_CONFIG_CREDENTIAL_KEYS:
            return True
        if isinstance(nested, (dict, list)) and _contains_credential_key(nested):
            return True
    return False


def reject_voice_config_credentials(
    voice_config: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Credentials live only in the encrypted api_key / api_secret columns."""
    if voice_config is not None and _contains_credential_key(voice_config):
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "voice_config cannot contain API credentials.",
        )
    return voice_config


def _strip_credentials(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_credentials(nested)
            for key, nested in value.items()
            if not (
                isinstance(key, str) and key.lower() in _VOICE_CONFIG_CREDENTIAL_KEYS
            )
        }
    if isinstance(value, list):
        return [_strip_credentials(item) for item in value]
    return value


def voice_config_to_view(
    voice_config: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """The stored voice settings, with any credential key an old row holds
    removed."""
    if voice_config is None:
        return None
    return _strip_credentials(voice_config)


class CustomProviderOption(BaseModel):
    """A provider slug + human-friendly label for the custom-provider picker."""

    value: str
    label: str


class CatalogModelCapabilities(BaseModel):
    """Whether Onyx's model catalog sets a model's capabilities. When it does,
    the catalog's values win over what an admin saves for the model."""

    model_name: str
    capabilities_from_catalog: bool
    # The catalog's value, or null when the catalog does not know the model.
    supports_image_input: bool | None


class TestLLMRequest(BaseModel):
    id: int | None = None
    provider: str
    model: str
    api_key: str | None = None
    api_secret: str | None = None
    api_base: str | None = None
    api_version: str | None = None
    custom_config: dict[str, str] | None = None
    voice_config: dict[str, Any] | None = None
    purpose: LLMProviderPurpose | None = None

    deployment_name: str | None = None
    # The model behind the tested deployment, when it is an alias.
    base_model: str | None = None

    api_key_changed: bool
    custom_config_changed: bool
    api_secret_changed: bool = False

    @field_validator("voice_config")
    @classmethod
    def _reject_voice_config_credentials(
        cls, value: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        return reject_voice_config_credentials(value)

    @field_validator("provider", mode="before")
    @classmethod
    def normalize_provider(cls, value: str) -> str:
        """Normalize provider name by stripping whitespace and lowercasing."""
        return value.strip().lower()


def enabled_chat_models(provider: LLMProviderModel) -> list[ModelConfigurationModel]:
    """Keep a sole alias. Older Azure providers can have several labels for
    one deployment, in which case only its own name is unambiguous."""
    selected = [
        model
        for model in provider.model_configurations
        if model.is_enabled and LLMModelFlowType.CHAT in model.llm_model_flow_types
    ]
    if (
        provider.provider == LlmProviderNames.AZURE
        and provider.deployment_name
        and len(selected) > 1
    ):
        return [model for model in selected if model.name == provider.deployment_name]
    return selected


def build_model_configuration_views(
    llm_provider_model: "LLMProviderModel",
    model_configurations: list["ModelConfigurationModel"],
) -> list["ModelConfigurationView"]:
    """Views over one page of a provider's rows, dated duplicates dropped and
    the provider's recommended default marked."""
    from onyx.llm.well_known_providers.llm_provider_options import (
        fetch_default_model_for_provider,
    )

    provider = llm_provider_model.provider
    deployment = llm_provider_model.deployment_name
    if provider == LlmProviderNames.AZURE and deployment:
        # A search page may contain only one of several conflicting aliases.
        names = {model.name for model in enabled_chat_models(llm_provider_model)}
        model_configurations = [
            model
            for model in model_configurations
            if model.name in names
            or LLMModelFlowType.CHAT not in model.llm_model_flow_types
        ]
    views = filter_model_configurations(
        model_configurations,
        provider,
        use_stored_display_name=llm_provider_model.custom_config is not None,
        custom_config=llm_provider_model.custom_config,
        deployment_name=llm_provider_model.deployment_name,
    )
    default_model = fetch_default_model_for_provider(provider)
    for view in views:
        view.is_recommended_default = view.name == default_model
    return views


class LLMProviderDescriptor(BaseModel):
    """A descriptor for an LLM provider that can be safely viewed by
    non-admin users. Used when giving a list of available LLMs."""

    id: int
    name: str | None
    provider: str
    provider_display_name: str
    model_configurations: list["ModelConfigurationView"]
    # First stored row the listing left out, None when every row is included.
    # Required (no default) so pre-paging cache entries fail validation and
    # rebuild instead of hiding the rest of a large provider.
    next_model_configuration_offset: int | None

    @classmethod
    def from_model(
        cls,
        llm_provider_model: "LLMProviderModel",
        model_configurations: list["ModelConfigurationModel"],
        next_model_configuration_offset: int | None,
    ) -> "LLMProviderDescriptor":
        """`model_configurations` is one page of the provider's rows, passed
        explicitly so a provider loaded without them never lazy-loads all."""
        from onyx.llm.well_known_providers.llm_provider_options import (
            get_provider_display_name,
        )

        provider = llm_provider_model.provider
        return cls(
            id=llm_provider_model.id,
            name=llm_provider_model.name,
            provider=provider,
            provider_display_name=get_provider_display_name(provider),
            model_configurations=build_model_configuration_views(
                llm_provider_model, model_configurations
            ),
            next_model_configuration_offset=next_model_configuration_offset,
        )


class LLMProvider(BaseModel):
    name: str | None = None
    provider: str
    api_key: str | None = None
    # Second credential for providers that sign with a key pair (Zoom). Write
    # only: views return STORED_API_SECRET_PLACEHOLDER when one is stored.
    api_secret: str | None = None
    api_base: str | None = None
    api_version: str | None = None
    custom_config: dict[str, str] | None = None
    voice_config: dict[str, Any] | None = None
    is_public: bool = True
    is_auto_mode: bool = False
    groups: list[int] = Field(default_factory=list)
    personas: list[int] = Field(default_factory=list)
    deployment_name: str | None = None
    # The deployment is an image model's (an Azure image target URI): image
    # calls use it. Otherwise they call the model by name. An update that
    # omits it keeps the saved value.
    deployment_serves_images: bool = False


class DecisionProviderConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int | None = None
    name: str | None = None
    provider: str
    api_key: str | None = None
    api_key_changed: bool = False
    api_secret: str | None = None
    api_secret_changed: bool = False
    api_base: str | None = None
    api_version: str | None = None
    custom_config: dict[str, str] | None = None
    custom_config_changed: bool = False


class DecisionProviderUpsertRequest(DecisionProviderConnection):
    selected_model_names: list[str]
    # Every model the form lists, selected or not; each keeps a row, disabled
    # when unselected. Saved models left out keep their rows.
    listed_model_names: list[str] | None = None
    # The names listed models show, by model name. None shows the model's
    # name. A model left out keeps its stored name, or takes its starter name
    # when new.
    display_names: dict[str, str | None] = {}
    # Defaults this save moves or clears, as in LLMProviderUpsertRequest.
    default_changes: dict[ModelRole, "DefaultModelRequest | None"] = {}


class TestDecisionProviderRequest(DecisionProviderConnection):
    model: str


class LLMProviderUpsertRequest(LLMProvider):
    # should only be used for a "custom" provider
    # for default providers, the built-in model names are used
    id: int | None = None
    api_key_changed: bool = False
    api_secret_changed: bool = False
    custom_config_changed: bool = False
    # The write replaces model_configurations, and the read hides obsolete and
    # dated-duplicate models, so a read-modify-write drops the disabled rows. With
    # this set, models absent from the request are left alone and the request
    # only adds or updates.
    keep_existing_models: bool = False
    model_configurations: list["ModelConfigurationUpsertRequest"] = []
    # Deployment defaults this save moves (a model) or clears (None), by role.
    # A save that hides or removes a role's model names each such role here;
    # the changes apply in the same transaction, and a role listed here never
    # blocks the save.
    default_changes: dict[ModelRole, "DefaultModelRequest | None"] = {}
    image_models: list["ImageModelRequest"] = []
    # A model of this provider to make the chat default, if it can serve chat:
    # a first provider's model, whose capabilities the client cannot know.
    chat_default_candidate: str | None = None
    # The section a new provider serves (chat or voice; decision providers save
    # through PUT /decision-provider). None takes the type's first one. An
    # update keeps the stored purpose and refuses another.
    purpose: LLMProviderPurpose | None = None

    @model_validator(mode="after")
    def validate_typesafe_configuration(self) -> LLMProviderUpsertRequest:
        if self.provider == LlmProviderNames.TYPESAFE:
            if any(model.supports_chat is True for model in self.model_configurations):
                raise ValueError(
                    "TypeSafe AI does not support chat model configuration"
                )
            if self.api_base or self.custom_config:
                raise ValueError("TypeSafe AI uses its hosted System One API")
            self.is_auto_mode = False
        return self

    @field_validator("voice_config")
    @classmethod
    def _reject_voice_config_credentials(
        cls, value: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        return reject_voice_config_credentials(value)

    @field_validator("provider", mode="before")
    @classmethod
    def normalize_provider(cls, value: str) -> str:
        """Normalize provider name by stripping whitespace and lowercasing."""
        return value.strip().lower()


class LLMProviderView(LLMProvider):
    """Stripped down representation of LLMProvider for display / limited access info only"""

    id: int
    # The AI Providers section this row serves; its models carry only that
    # section's capabilities.
    purpose: LLMProviderPurpose = LLMProviderPurpose.CHAT
    model_configurations: list["ModelConfigurationView"]
    # Set when the response holds only a page of the models (the admin
    # listing with page_models). None means every model is included.
    next_model_configuration_offset: int | None = None

    @classmethod
    def from_model(
        cls,
        llm_provider_model: "LLMProviderModel",
        include_api_key: bool = True,
        model_configurations: list["ModelConfigurationModel"] | None = None,
        next_model_configuration_offset: int | None = None,
        include_image_generation_models: bool = False,
        include_voice_models: bool = False,
    ) -> "LLMProviderView":
        # ``model_configurations`` is one page of the provider's rows when the
        # caller paged them, otherwise the loaded relationship is used.

        # ``include_api_key=False`` skips the decrypt + credential-access audit
        # for callers that only need catalog metadata (e.g. the Craft gateway
        # model list, which never uses the real key — the proxy injects it).
        # Safely get groups - handle detached instance case
        try:
            groups = [group.id for group in llm_provider_model.groups]
        except Exception:
            # If groups relationship can't be loaded (detached instance), use empty list
            groups = []
        # Safely get personas - similar handling as groups
        try:
            personas = [persona.id for persona in llm_provider_model.personas]
        except Exception:
            personas = []

        provider = llm_provider_model.provider

        api_key: str | None = None
        if include_api_key and llm_provider_model.api_key:
            # NOTE: this decrypts the stored LLM provider key (chat hot path).
            # No user is in scope here, so attribution relies on
            # request_id / client_ip context. Audit is best-effort and never
            # raises into this read path.
            from onyx.utils.credential_audit import emit_credential_access

            emit_credential_access(
                credential_type="llm_provider",
                provider=provider,
                row_id=llm_provider_model.id,
                user_id=None,
            )
            api_key = llm_provider_model.api_key.get_value(apply_mask=False)

        return cls(
            id=llm_provider_model.id,
            name=llm_provider_model.name,
            provider=provider,
            api_key=api_key,
            api_secret=(
                STORED_API_SECRET_PLACEHOLDER if llm_provider_model.api_secret else None
            ),
            api_base=llm_provider_model.api_base,
            api_version=llm_provider_model.api_version,
            custom_config=llm_provider_model.custom_config,
            voice_config=voice_config_to_view(llm_provider_model.voice_config),
            is_public=llm_provider_model.is_public,
            is_auto_mode=llm_provider_model.is_auto_mode,
            # An unsaved row has no purpose yet; the column default is chat.
            purpose=llm_provider_model.purpose or LLMProviderPurpose.CHAT,
            groups=groups,
            personas=personas,
            deployment_name=llm_provider_model.deployment_name,
            deployment_serves_images=llm_provider_model.deployment_serves_images,
            model_configurations=filter_model_configurations(
                (
                    llm_provider_model.model_configurations
                    if model_configurations is None
                    else model_configurations
                ),
                provider,
                use_stored_display_name=llm_provider_model.custom_config is not None,
                custom_config=llm_provider_model.custom_config,
                deployment_name=llm_provider_model.deployment_name,
                include_image_generation=include_image_generation_models,
                include_voice=include_voice_models,
            ),
            next_model_configuration_offset=next_model_configuration_offset,
        )


class ModelConfigurationUpsertRequest(EnabledModelFields):
    name: str
    # The model behind an aliased deployment; null means the name is the model.
    base_model: str | None = None
    supports_decisions: bool | None = None
    supports_chat: bool | None = None
    # Speech to text / text to speech. None keeps the stored capability, or
    # takes the voice catalog's for a new model.
    supports_stt: bool | None = None
    supports_tts: bool | None = None
    max_input_tokens: int | None = None
    # Stored for every model, but used only when the catalog does not know
    # the model (see `ModelConfigurationView.capabilities_from_catalog`).
    supports_image_input: bool | None = None
    supports_reasoning: bool | None = None
    # The admin's name for the model; null shows its suggested name. Omitted
    # keeps a saved model's name.
    display_name: str | None = None
    # Deprecated: Terraform providers before the display_name contract send
    # the admin's name here. See `_accept_legacy_custom_display_name`.
    custom_display_name: str | None = None
    is_router: bool = False
    reasoning_effort_max: ReasoningEffort | None = None
    reasoning_effort_default: ReasoningEffort | None = None
    temperature_default: float | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_custom_display_name(cls, data: Any) -> Any:
        """Older clients send the admin's name as `custom_display_name`, and a
        `display_name` (usually null) that meant something else. Their custom
        name, when set, is the name; otherwise their `display_name` is
        ignored, so the saved name stays."""
        if not isinstance(data, dict) or "custom_display_name" not in data:
            return data
        data = dict(data)
        custom = data.get("custom_display_name")
        if isinstance(custom, str) and custom.strip():
            data["display_name"] = custom
        else:
            data.pop("display_name", None)
        return data

    @property
    def legacy_custom_name_sent(self) -> bool:
        return "custom_display_name" in self.model_fields_set

    @field_validator("reasoning_effort_max", "reasoning_effort_default", mode="before")
    @classmethod
    def _validate_reasoning_effort(cls, value: Any) -> Any:
        if value is None:
            return value
        try:
            return parse_user_selectable_reasoning_effort(
                value.value if isinstance(value, ReasoningEffort) else value
            )
        except ValueError as e:
            raise OnyxError(OnyxErrorCode.BAD_REQUEST, str(e))

    @field_validator("temperature_default")
    @classmethod
    def _validate_temperature(cls, value: float | None) -> float | None:
        if value is not None and not 0 <= value <= 2:
            raise OnyxError(
                OnyxErrorCode.BAD_REQUEST,
                f"temperature_default must be between 0 and 2, got {value}",
            )
        return value

    @model_validator(mode="after")
    def _validate_default_within_max(self) -> "ModelConfigurationUpsertRequest":
        ensure_default_within_max(
            self.reasoning_effort_default, self.reasoning_effort_max
        )
        return self

    # Provided distinguishes an omitted field from an explicit null, so an
    # older client that omits the settings cannot clear an admin's cap.
    @property
    def reasoning_effort_max_provided(self) -> bool:
        return "reasoning_effort_max" in self.model_fields_set

    @property
    def reasoning_effort_default_provided(self) -> bool:
        return "reasoning_effort_default" in self.model_fields_set

    @property
    def temperature_default_provided(self) -> bool:
        return "temperature_default" in self.model_fields_set

    @property
    def base_model_provided(self) -> bool:
        return "base_model" in self.model_fields_set


def suggested_display_name(provider_name: str, model_name: str) -> str | None:
    """The name a model shows while it has no admin name."""
    # Imported here: the provider options build these views.
    from onyx.llm.well_known_providers.llm_provider_options import (
        starter_display_name,
    )

    return starter_display_name(provider_name, model_name)


class ModelConfigurationView(EnabledModelFields):
    id: int | None = None
    name: str
    # The model behind an aliased deployment; null means the name is the model.
    base_model: str | None = None
    supports_decisions: bool = False
    supports_chat: bool = True
    supports_image_generation: bool = False
    supports_stt: bool = False
    supports_tts: bool = False
    max_input_tokens: int | None = None
    # The persisted override/source value, before static-provider capability
    # enrichment. Internal consumers use this to distinguish an intentional
    # limit from a fallback inferred from the display model name.
    configured_max_input_tokens: int | None = Field(default=None, exclude=True)
    supports_image_input: bool
    # The catalog knows the model, so its capabilities come from the catalog
    # and the admin's saved values for them have no effect.
    capabilities_from_catalog: bool = False
    supports_reasoning: bool = False
    # Effort levels this model tells apart, ascending. Read alongside
    # supports_reasoning: an empty list on a reasoning model means the model
    # takes no effort parameter. The model picker offers exactly these.
    supported_reasoning_efforts: list[ReasoningEffort] = Field(default_factory=list)
    reasoning_effort_max: ReasoningEffort | None = None
    reasoning_effort_default: ReasoningEffort | None = None
    temperature_default: float | None = None
    is_router: bool = False
    is_recommended_default: bool = False
    # The name an admin gave the model, or null to show the suggested name.
    display_name: str | None = None
    # Deprecated: the name older Terraform providers last saved, which they
    # read back. Newer clients use `display_name`.
    custom_display_name: str | None = None
    # The suggested name (curated, else built from the id), which the model
    # shows while display_name is null. Computed when read, never stored.
    starter_display_name: str | None = None
    vendor: str | None = None
    version: str | None = None
    region: str | None = None

    @classmethod
    def from_model(
        cls,
        model_configuration_model: "ModelConfigurationModel",
        provider_name: str,
        use_stored_display_name: bool = False,
        custom_config: dict[str, str] | None = None,
        deployment_name: str | None = None,
    ) -> "ModelConfigurationView":
        base_model = model_configuration_model.base_model
        model_identity_names = resolve_model_identity_names(
            model_configuration_model.name, deployment_name, base_model
        )
        # Capabilities come from the catalog of the provider that serves the
        # model, e.g. anthropic for a Claude deployment on an azure row.
        serving_provider = resolve_serving_provider(
            provider_name, model_configuration_model.name, deployment_name, base_model
        )
        # The admin's chosen wire protocol decides which reasoning parameters
        # reach the model, so it decides which effort levels are selectable.
        reasoning_efforts = supported_reasoning_efforts(
            serving_provider,
            model_identity_names,
            resolve_api_surface(serving_provider, custom_config),
        )

        flows = model_configuration_model.llm_model_flow_types
        # The same lookup `llm_model_flow_types` resolves with.
        capabilities_from_catalog = (
            static_capabilities(provider_name, model_configuration_model.name)
            is not None
        )
        if (LLMModelFlowType.STT in flows or LLMModelFlowType.TTS in flows) and not (
            set(flows) - {LLMModelFlowType.STT, LLMModelFlowType.TTS}
        ):
            return cls(
                id=model_configuration_model.id,
                name=model_configuration_model.name,
                starter_display_name=suggested_display_name(
                    provider_name, model_configuration_model.name
                ),
                base_model=base_model,
                supports_chat=False,
                supports_stt=LLMModelFlowType.STT in flows,
                supports_tts=LLMModelFlowType.TTS in flows,
                is_enabled=model_configuration_model.is_enabled,
                max_input_tokens=None,
                supports_image_input=False,
                capabilities_from_catalog=capabilities_from_catalog,
                display_name=model_configuration_model.display_name,
                custom_display_name=model_configuration_model.custom_display_name,
            )

        if (
            provider_name in DYNAMIC_LLM_PROVIDERS or use_stored_display_name
        ) and model_configuration_model.display_name:
            # Extract vendor from model name for grouping (e.g., "Anthropic", "OpenAI")
            vendor = extract_vendor_from_model_name(
                model_configuration_model.name, provider_name
            )

            return cls(
                id=model_configuration_model.id,
                name=model_configuration_model.name,
                starter_display_name=suggested_display_name(
                    provider_name, model_configuration_model.name
                ),
                base_model=base_model,
                supports_decisions=LLMModelFlowType.DECISION
                in model_configuration_model.llm_model_flow_types,
                supports_chat=LLMModelFlowType.CHAT
                in model_configuration_model.llm_model_flow_types,
                supports_image_generation=LLMModelFlowType.IMAGE_GENERATION
                in model_configuration_model.llm_model_flow_types,
                supports_stt=LLMModelFlowType.STT
                in model_configuration_model.llm_model_flow_types,
                supports_tts=LLMModelFlowType.TTS
                in model_configuration_model.llm_model_flow_types,
                is_enabled=model_configuration_model.is_enabled,
                max_input_tokens=model_configuration_model.max_input_tokens,
                configured_max_input_tokens=model_configuration_model.max_input_tokens,
                # Dynamic/custom-config providers under-report vision; fall back
                # to the model catalog when no VISION flow is stored.
                supports_image_input=(
                    LLMModelFlowType.VISION
                    in model_configuration_model.llm_model_flow_types
                    or any(
                        catalog_model_supports_image_input(name, serving_provider)
                        for name in model_identity_names
                    )
                ),
                # Prefer the stored flow, then the Claude version parse, then
                # the model catalog, then a name/display-name substring
                # heuristic. Mirrors multi_llm.py's is_reasoning.
                supports_reasoning=(
                    LLMModelFlowType.REASONING
                    in model_configuration_model.llm_model_flow_types
                    or any(
                        anthropic_supports_thinking(name)
                        for name in model_identity_names
                    )
                    or any(
                        model_is_reasoning_model(name, serving_provider)
                        for name in model_identity_names
                    )
                    or any(
                        is_reasoning_model(
                            name, model_configuration_model.display_name or ""
                        )
                        for name in model_identity_names
                    )
                ),
                supported_reasoning_efforts=reasoning_efforts,
                reasoning_effort_max=model_configuration_model.reasoning_effort_max,
                reasoning_effort_default=model_configuration_model.reasoning_effort_default,
                temperature_default=model_configuration_model.temperature_default,
                is_router=model_configuration_model.is_router,
                capabilities_from_catalog=capabilities_from_catalog,
                display_name=model_configuration_model.display_name,
                custom_display_name=model_configuration_model.custom_display_name,
                vendor=vendor,
                version=None,
                region=None,
            )

        # For static providers (OpenAI, Anthropic, etc.), the parsed name gives
        # the vendor, version and region; the name shown is the stored one.
        from onyx.llm.model_name_parser import parse_litellm_model_name

        # Include provider prefix if not already present (enrichments use full keys like "vertex_ai/...")
        model_name = model_configuration_model.name
        if provider_name and not model_name.startswith(f"{provider_name}/"):
            model_name = f"{provider_name}/{model_name}"
        parsed = parse_litellm_model_name(model_name)

        return cls(
            id=model_configuration_model.id,
            name=model_configuration_model.name,
            starter_display_name=suggested_display_name(
                provider_name, model_configuration_model.name
            ),
            base_model=base_model,
            supports_decisions=LLMModelFlowType.DECISION
            in model_configuration_model.llm_model_flow_types,
            supports_chat=LLMModelFlowType.CHAT
            in model_configuration_model.llm_model_flow_types,
            supports_image_generation=LLMModelFlowType.IMAGE_GENERATION
            in model_configuration_model.llm_model_flow_types,
            supports_stt=LLMModelFlowType.STT
            in model_configuration_model.llm_model_flow_types,
            supports_tts=LLMModelFlowType.TTS
            in model_configuration_model.llm_model_flow_types,
            is_enabled=model_configuration_model.is_enabled,
            max_input_tokens=(
                model_configuration_model.max_input_tokens
                or configured_model_max_input_tokens(
                    provider_name,
                    model_configuration_model.name,
                    deployment_name,
                    base_model,
                )
            ),
            configured_max_input_tokens=model_configuration_model.max_input_tokens,
            supports_image_input=(
                True
                if LLMModelFlowType.VISION
                in model_configuration_model.llm_model_flow_types
                else any(
                    catalog_model_supports_image_input(name, serving_provider)
                    for name in model_identity_names
                )
            ),
            # Prefer the stored flow, then the Claude version parse, then
            # LiteLLM-based detection for legacy rows saved before the flow
            # existed. Mirrors multi_llm.py's is_reasoning.
            supports_reasoning=(
                LLMModelFlowType.REASONING
                in model_configuration_model.llm_model_flow_types
                or any(
                    anthropic_supports_thinking(name) for name in model_identity_names
                )
                or any(
                    model_is_reasoning_model(name, serving_provider)
                    for name in model_identity_names
                )
            ),
            supported_reasoning_efforts=reasoning_efforts,
            reasoning_effort_max=model_configuration_model.reasoning_effort_max,
            reasoning_effort_default=model_configuration_model.reasoning_effort_default,
            temperature_default=model_configuration_model.temperature_default,
            is_router=model_configuration_model.is_router,
            capabilities_from_catalog=capabilities_from_catalog,
            display_name=model_configuration_model.display_name,
            custom_display_name=model_configuration_model.custom_display_name,
            vendor=parsed.vendor,
            version=parsed.version,
            region=parsed.region,
        )


class VisionProviderResponse(LLMProviderView):
    """Response model for vision providers endpoint, including vision-specific fields."""

    vision_models: list[str]


class LLMCost(BaseModel):
    provider_name: str
    model_name: str
    cost: float


class BedrockModelsRequest(BaseModel):
    aws_region_name: str
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None
    aws_bearer_token_bedrock: str | None = None
    # Cross-account: role to assume (via the credentials above) before listing
    aws_role_name: str | None = None
    aws_external_id: str | None = None
    # Existing provider id; resolves the stored key and syncs fetched models on edit
    provider_id: int | None = None


class BedrockFinalModelResponse(BaseModel):
    name: str
    display_name: str
    max_input_tokens: int
    supports_image_input: bool


class OllamaModelsRequest(BaseModel):
    api_base: str
    # Existing provider id; resolves the stored key and syncs fetched models on edit
    provider_id: int | None = None


class OllamaFinalModelResponse(BaseModel):
    name: str
    display_name: str
    max_input_tokens: int | None
    supports_image_input: bool


class OllamaModelDetails(BaseModel):
    """Response model for Ollama /api/show endpoint"""

    model_info: dict[str, Any]
    capabilities: list[str] = []
    parameters: str | None = None

    def supports_completion(self) -> bool:
        """Check if this model supports completion/chat"""
        return "completion" in self.capabilities

    def supports_image_input(self) -> bool:
        """Check if this model supports image input"""
        return "vision" in self.capabilities

    @cached_property
    def _parsed_parameters(self) -> dict[str, str]:
        parsed: dict[str, str] = {}
        for line in (self.parameters or "").splitlines():
            tokens = line.split(maxsplit=1)
            if len(tokens) == 2:
                parsed[tokens[0]] = tokens[1].strip()
        return parsed

    @property
    def num_ctx(self) -> int | None:
        raw = self._parsed_parameters.get("num_ctx")
        if raw is None:
            return None
        try:
            value = int(raw)
        except ValueError:
            return None
        return value if value > 0 else None


class TypeSafeModelsRequest(BaseModel):
    api_key: str | None = None
    provider_id: int | None = None


class OpenRouterModelsRequest(BaseModel):
    api_base: str
    api_key: str
    # Existing provider id; resolves the stored key and syncs fetched models on edit
    provider_id: int | None = None


class OpenRouterModelDetails(BaseModel):
    """Response model for OpenRouter /api/v1/models endpoint"""

    model_config = {"extra": "ignore"}

    id: str
    display_name: str = Field(alias="name")
    # context_length may be missing or 0 for some models
    context_length: int | None = None
    architecture: dict[str, Any] = {}
    # Router entries bill at the routed upstream's rate, reported as "-1".
    pricing: dict[str, Any] | None = None

    @property
    def supports_decisions(self) -> bool:
        output_modalities = self.architecture.get("output_modalities", [])
        return isinstance(output_modalities, list) and "decisions" in output_modalities

    @property
    def supports_chat(self) -> bool:
        output_modalities = self.architecture.get("output_modalities")
        if output_modalities is None:
            return True
        return isinstance(output_modalities, list) and "text" in output_modalities

    @property
    def supports_image_input(self) -> bool:
        input_modalities = self.architecture.get("input_modalities", [])
        return isinstance(input_modalities, list) and "image" in input_modalities

    @property
    def is_embedding_model(self) -> bool:
        output_modalities = self.architecture.get("output_modalities", [])
        return isinstance(output_modalities, list) and "embeddings" in output_modalities

    @property
    def is_router(self) -> bool:
        """Virtual models that delegate to an upstream (openrouter/auto, fusion, ...).
        OpenRouter marks them with tokenizer "Router" and prices them at -1."""
        if self.architecture.get("tokenizer") == "Router":
            return True
        pricing: dict[str, Any] = self.pricing or {}
        return pricing.get("prompt") == "-1" or pricing.get("completion") == "-1"


class OpenRouterFinalModelResponse(BaseModel):
    name: str
    display_name: str
    max_input_tokens: int | None
    supports_image_input: bool
    supports_decisions: bool = False
    supports_chat: bool = True
    is_router: bool = False


class LMStudioModelsRequest(BaseModel):
    api_base: str
    api_key: str | None = None
    api_key_changed: bool = False
    # Existing provider id; resolves the stored key and syncs fetched models on edit
    provider_id: int | None = None


class LMStudioFinalModelResponse(BaseModel):
    name: str
    display_name: str
    max_input_tokens: int | None
    supports_image_input: bool
    supports_reasoning: bool


class DefaultModel(BaseModel):
    provider_id: int
    model_name: str

    @classmethod
    def from_model_config(
        cls, model_config: ModelConfigurationModel | None
    ) -> DefaultModel | None:
        if not model_config:
            return None
        return cls(
            provider_id=model_config.llm_provider_id,
            model_name=model_config.name,
        )


class DefaultModelRequest(BaseModel):
    """A role's new model in a provider save. With no provider_id, the model
    is on the provider being saved, which a new provider has no id for yet."""

    provider_id: int | None = None
    model_name: str


class ImageModelRequest(EnabledModelFields):
    """One of a provider's image models, as a provider save leaves it."""

    name: str
    # The name the model shows. An absent field keeps the stored name (or
    # gives a new row its starter name), and null shows the model's name.
    display_name: str | None = None
    # The model behind an aliased deployment (an Azure image deployment's
    # model), stored on the model row. Absent keeps the stored value; null
    # clears it, as for a chat model.
    base_model: str | None = None


class DefaultModelChanges(BaseModel):
    """Roles to move (a model) or clear (None) in one transaction: e.g.
    before a provider that holds them is deleted."""

    default_changes: dict[ModelRole, DefaultModel | None]


class LLMProviderResponse(BaseModel, Generic[T]):
    providers: list[T]
    default_text: DefaultModel | None = None
    default_vision: DefaultModel | None = None
    default_chat_naming: DefaultModel | None = None
    default_search_selection: DefaultModel | None = None
    default_auto_approval: DefaultModel | None = None
    default_stt: DefaultModel | None = None
    default_tts: DefaultModel | None = None
    default_memory_dreaming: DefaultModel | None = None
    default_image_generation: DefaultModel | None = None

    @classmethod
    def from_models(
        cls,
        providers: list[T],
        default_text: DefaultModel | None = None,
        default_vision: DefaultModel | None = None,
        default_chat_naming: DefaultModel | None = None,
        default_search_selection: DefaultModel | None = None,
        default_auto_approval: DefaultModel | None = None,
        default_stt: DefaultModel | None = None,
        default_tts: DefaultModel | None = None,
        default_memory_dreaming: DefaultModel | None = None,
        default_image_generation: DefaultModel | None = None,
    ) -> LLMProviderResponse[T]:
        return cls(
            providers=providers,
            default_text=default_text,
            default_vision=default_vision,
            default_chat_naming=default_chat_naming,
            default_search_selection=default_search_selection,
            default_auto_approval=default_auto_approval,
            default_stt=default_stt,
            default_tts=default_tts,
            default_memory_dreaming=default_memory_dreaming,
            default_image_generation=default_image_generation,
        )


class VoiceOption(BaseModel):
    """A voice a text-to-speech provider offers."""

    id: str
    name: str


class ModelConfigurationPage(BaseModel):
    """One window of a provider's models, past what the listing returned."""

    model_configurations: list[ModelConfigurationView]
    # Offset of the next stored row, None at the end of the list or, for a
    # name search, of the matches.
    next_offset: int | None

    @classmethod
    def from_model(
        cls,
        llm_provider_model: "LLMProviderModel",
        model_configurations: list["ModelConfigurationModel"],
        next_offset: int | None,
    ) -> "ModelConfigurationPage":
        return cls(
            model_configurations=build_model_configuration_views(
                llm_provider_model, model_configurations
            ),
            next_offset=next_offset,
        )


class SyncModelEntry(BaseModel):
    """Typed model for syncing fetched models to the DB."""

    name: str
    base_model: str | None = None
    supports_decisions: bool = False
    supports_chat: bool = True
    display_name: str
    max_input_tokens: int | None = None
    supports_image_input: bool = False
    supports_reasoning: bool = False
    is_router: bool = False
    # An image deployment refreshes the model behind an existing row only; it
    # gets its row when the admin selects it.
    supports_image_generation: bool = False


class LitellmModelsRequest(BaseModel):
    api_key: str
    api_base: str
    # Existing provider id; resolves the stored key and syncs fetched models on edit
    provider_id: int | None = None


class LitellmModelDetails(BaseModel):
    """Response model for LiteLLM proxy /v1/model/info endpoint."""

    model_name: str
    litellm_params: dict[str, Any] | None = None
    model_info: dict[str, Any] | None = None

    def get_custom_llm_provider(self) -> str:
        """Returns the LiteLLM provider for this model.

        Preference order:
        1. litellm_params.custom_llm_provider (explicit override)
        2. model_info.litellm_provider (reported by LiteLLM, e.g. "auto_router")
        3. "" (empty string fallback)
        """
        if self.litellm_params:
            provider = self.litellm_params.get("custom_llm_provider", "")
            if provider:
                return provider

        if self.model_info:
            provider = self.model_info.get("litellm_provider", "")
            if provider:
                return provider

        return ""

    def get_litellm_params_model(self) -> str:
        """Returns .litellm_params.model if available, otherwise falls back to
        model_name."""
        if self.litellm_params:
            litellm_params_model = self.litellm_params.get("model")
            if litellm_params_model:
                return litellm_params_model

        return self.model_name

    def get_max_input_tokens(self) -> int | None:
        if not self.model_info:
            return None

        for key in ("max_input_tokens", "max_tokens"):
            value = self.model_info.get(key)

            if isinstance(value, bool):
                continue

            if isinstance(value, int) and value > 0:
                return value

        return None

    def supports_image_input(self) -> bool:
        return self._supports_feature("supports_vision")

    def supports_reasoning(self) -> bool:
        return self._supports_feature("supports_reasoning")

    def _supports_feature(self, feature_name: str) -> bool:
        if not self.model_info:
            return False

        return bool(self.model_info.get(feature_name, False))


class LitellmFinalModelResponse(BaseModel):
    provider_name: str
    model_name: str
    litellm_params_model: str
    max_input_tokens: int | None = None
    supports_image_input: bool = False
    supports_reasoning: bool = False


class BifrostModelsRequest(BaseModel):
    api_base: str
    api_key: str | None = None
    # Existing provider id; resolves the stored key and syncs fetched models on edit
    provider_id: int | None = None


class BifrostFinalModelResponse(BaseModel):
    name: str
    display_name: str
    max_input_tokens: int | None
    supports_image_input: bool
    supports_reasoning: bool


class NebiusTokenfactoryModelsRequest(BaseModel):
    api_base: str
    api_key: str | None = None
    # Existing provider id; resolves the stored key and syncs fetched models on edit
    provider_id: int | None = None


class NebiusTokenfactoryFinalModelResponse(BaseModel):
    name: str
    display_name: str
    max_input_tokens: int | None
    supports_image_input: bool
    supports_reasoning: bool
    # Display-only metadata shown in the model picker (not persisted).
    quantization: str | None = None
    country_code: str | None = None
    requests_per_minute: float | None = None
    supported_features: list[str] = []


# OpenAI Compatible dynamic models fetch
class OpenAICompatibleModelsRequest(BaseModel):
    api_base: str
    api_key: str | None = None
    # Existing provider id; resolves the stored key and syncs fetched models on edit
    provider_id: int | None = None


class OpenAICompatibleFinalModelResponse(BaseModel):
    name: str
    display_name: str
    max_input_tokens: int | None
    supports_image_input: bool
    supports_reasoning: bool
    # The model behind an aliased deployment (Azure), when the source names it.
    base_model: str | None = None
    # An image generation model, listed for opt-in image generation, not chat.
    supports_image_generation: bool = False


class VercelAIGatewayModelsRequest(BaseModel):
    # The catalog is public, so api_base alone is enough to list models.
    api_base: str | None = None
    api_key: str | None = None
    # Existing provider id; syncs fetched models on edit
    provider_id: int | None = None


class VercelAIGatewayFinalModelResponse(BaseModel):
    name: str
    display_name: str
    max_input_tokens: int | None
    supports_image_input: bool
    supports_reasoning: bool
    supports_chat: bool = True
    supports_decisions: bool = False


class PortkeyModelsRequest(BaseModel):
    api_base: str
    api_key: str | None = None
    # Existing provider id; resolves the stored key and syncs fetched models on edit
    provider_id: int | None = None


class PortkeyFinalModelResponse(BaseModel):
    name: str
    display_name: str
    max_input_tokens: int | None
    supports_image_input: bool
    supports_reasoning: bool


class ModelRoutingUpdateRequest(BaseModel):
    model_routing_enabled: bool | None = None
    model_routing_model_configuration_id: int | None = None
