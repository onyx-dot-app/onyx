from collections import Counter
from collections.abc import Sequence
from typing import Any

from onyx.llm.api_surfaces import resolve_serving_provider
from onyx.llm.model_capabilities import (
    find_model_obj,
    get_llm_max_output_tokens,
    get_model_map,
    llm_max_input_tokens,
    model_identity_names,
)
from onyx.llm.well_known_providers.llm_provider_options import (
    get_provider_display_name,
)
from onyx.server.gateway.models import (
    GatewayModality,
    GatewayModelCapabilities,
    GatewayModelDescriptor,
)
from onyx.server.manage.llm.models import LLMProviderView, ModelConfigurationView
from onyx.utils.logger import setup_logger

logger = setup_logger()


def gateway_provider_label(provider: LLMProviderView) -> str:
    return provider.name or get_provider_display_name(provider.provider)


def ordered_gateway_providers(
    providers: Sequence[LLMProviderView],
) -> list[LLMProviderView]:
    return sorted(
        providers,
        key=lambda provider: (gateway_provider_label(provider).casefold(), provider.id),
    )


def _model_display_name(model: ModelConfigurationView) -> str:
    return model.display_name or model.name


def _capability_model_name(
    model_map: dict[str, Any],
    serving_provider: str,
    deployment_name: str | None,
    model: ModelConfigurationView,
) -> str:
    identity_names = model_identity_names(model.name, deployment_name, model.base_model)
    for name in identity_names:
        if find_model_obj(model_map, serving_provider, name) is not None:
            if name != model.name:
                logger.info(
                    "Using %r capabilities for gateway model alias %r",
                    name,
                    model.name,
                )
            return name
    # A base_model the catalog lacks still names the model; the alias does not.
    return identity_names[0] if identity_names else model.name


def _gateway_token_limits(
    model_map: dict[str, Any],
    provider: LLMProviderView,
    model: ModelConfigurationView,
) -> tuple[int | None, int | None]:
    serving_provider = resolve_serving_provider(
        provider.provider, model.name, provider.deployment_name, model.base_model
    )
    capability_model_name = _capability_model_name(
        model_map, serving_provider, provider.deployment_name, model
    )
    if find_model_obj(model_map, serving_provider, capability_model_name) is None:
        return None, None

    max_input_tokens = model.configured_max_input_tokens or llm_max_input_tokens(
        model_map=model_map,
        model_name=capability_model_name,
        model_provider=serving_provider,
    )
    max_output_tokens = get_llm_max_output_tokens(
        model_map=model_map,
        model_name=capability_model_name,
        model_provider=serving_provider,
    )
    return max_input_tokens, max_output_tokens


def build_gateway_model_catalog(
    providers: Sequence[LLMProviderView],
) -> list[GatewayModelDescriptor]:
    """Build provider-neutral metadata for every enabled accessible model.

    The order is deterministic because consumers reconcile serialized catalogs.
    """
    enabled_models = [
        (provider, model)
        for provider in ordered_gateway_providers(providers)
        for model in sorted(
            (
                model
                for model in provider.model_configurations
                if model.is_enabled and model.supports_chat
            ),
            key=lambda model: model.name,
        )
    ]
    display_name_counts = Counter(
        _model_display_name(model) for _, model in enabled_models
    )
    model_map = get_model_map()

    catalog: list[GatewayModelDescriptor] = []
    for provider, model in enabled_models:
        display_name = _model_display_name(model)
        if display_name_counts[display_name] > 1:
            display_name = f"{display_name} ({gateway_provider_label(provider)})"

        input_modalities: tuple[GatewayModality, ...] = (
            ("text", "image") if model.supports_image_input else ("text",)
        )
        max_input_tokens, max_output_tokens = _gateway_token_limits(
            model_map, provider, model
        )
        catalog.append(
            GatewayModelDescriptor(
                id=f"{provider.id}/{model.name}",
                display_name=display_name,
                provider=provider.provider,
                capabilities=GatewayModelCapabilities(
                    input_modalities=input_modalities,
                    supports_reasoning=model.supports_reasoning,
                ),
                max_input_tokens=max_input_tokens,
                max_output_tokens=max_output_tokens,
            )
        )
    return catalog
