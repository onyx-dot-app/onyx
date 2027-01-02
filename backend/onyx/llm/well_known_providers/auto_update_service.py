"""Auto-update for LLM providers from model labs.

A provider with auto-update on gets the models its lab releases after setup,
and loses the models the lab retires. The admin's selection and the global
defaults are never changed. See ``AUTO_UPDATE_PROVIDERS``.
"""

import httpx
from sqlalchemy.orm import Session

from onyx.configs.app_configs import AUTO_LLM_CONFIG_URL
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import LLMModelFlowType, ModelRole
from onyx.db.llm import (
    fetch_auto_mode_providers,
    fetch_model_names_in_use,
    fetch_role_model,
    get_llm_provider_by_pk,
    set_enabled_models,
    set_role_model,
    sync_auto_mode_models,
)
from onyx.db.models import LLMProvider
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.llm.constants import AUTO_UPDATE_PROVIDERS, LlmProviderNames
from onyx.llm.custom_config_mapping import map_custom_config_to_model_kwargs
from onyx.llm.playground_models import (
    is_offered_on_playground,
    playground_default_model,
)
from onyx.llm.well_known_providers.auto_update_models import LLMRecommendations
from onyx.server.usage_limits import is_onyx_managed_provider
from onyx.utils.background_refresh import fetch_within_deadline
from onyx.utils.logger import setup_logger
from shared_configs.configs import IS_PLAYGROUND, ONYX_AIRGAPPED

logger = setup_logger()

_SEEN_CATALOG_KEY_PREFIX = "llm_auto_update_seen_models_"

PLAYGROUND_RULE_ONLY_PROVIDERS: frozenset[str] = frozenset(
    {LlmProviderNames.OPENROUTER}
)


def _seen_catalog_key(provider_id: int) -> str:
    return f"{_SEEN_CATALOG_KEY_PREFIX}{provider_id}"


def reset_seen_catalog(provider_id: int) -> None:
    """Make the next sync record a new baseline instead of applying the
    releases since auto-update was last on."""
    try:
        get_kv_store().delete(_seen_catalog_key(provider_id))
    except KvKeyNotFoundError:
        pass


def _load_seen_catalog(provider: LLMProvider) -> set[str] | None:
    try:
        seen = get_kv_store().load(_seen_catalog_key(provider.id), refresh_cache=True)
    except KvKeyNotFoundError:
        return None
    if not isinstance(seen, list) or not all(isinstance(name, str) for name in seen):
        raise ValueError(f"Invalid seen catalog for provider {provider.id}")
    return {name for name in seen if isinstance(name, str)}


def fetch_llm_recommendations_from_github() -> LLMRecommendations | None:
    """Fetch the recommended models from GitHub. Returns None on error."""
    if ONYX_AIRGAPPED:
        logger.debug("ONYX_AIRGAPPED set, skipping LLM config fetch")
        return None
    if not AUTO_LLM_CONFIG_URL:
        logger.debug("AUTO_LLM_CONFIG_URL not configured, skipping fetch")
        return None

    try:
        response = fetch_within_deadline(AUTO_LLM_CONFIG_URL)
        response.raise_for_status()
        return LLMRecommendations.model_validate(response.json())
    except (httpx.HTTPError, TimeoutError) as e:
        logger.error("Failed to fetch LLM config from GitHub: %r", e)
        return None
    except Exception as e:
        logger.error("Error parsing LLM config: %s", e)
        return None


def sync_auto_update_providers() -> dict[str, int]:
    """Sync every auto-update provider with its lab's model catalog. On the
    playground, also apply the price rule to the providers it manages without
    a catalog (``PLAYGROUND_RULE_ONLY_PROVIDERS``).

    The catalog fetches hold no database connection: the providers are read
    in one short session, and each provider's changes are written in another.

    Returns a dict of provider id -> number of changes made.
    """
    from onyx.llm import model_catalog
    from onyx.llm.well_known_providers.llm_provider_options import (
        fetch_latest_models_for_provider,
        get_current_recommendations,
    )

    with get_session_with_current_tenant() as db_session:
        providers = [
            provider
            for provider in fetch_auto_mode_providers(db_session)
            if provider.provider in AUTO_UPDATE_PROVIDERS
            or (IS_PLAYGROUND and provider.provider in PLAYGROUND_RULE_ONLY_PROVIDERS)
        ]
    if not providers:
        return {}

    recommendations = get_current_recommendations()
    results: dict[str, int] = {}
    offered_by_provider: dict[int, set[str]] = {}
    for provider in providers:
        has_catalog = provider.provider in AUTO_UPDATE_PROVIDERS
        if IS_PLAYGROUND:
            # The price rule disables a model that has no price.
            model_catalog.wait_for_remote_refresh([provider.provider])
        catalog = (
            fetch_latest_models_for_provider(provider.provider) if has_catalog else None
        )
        if has_catalog and catalog is None:
            continue
        # Without the full listing, a model that changed mode looks retired,
        # so the catalog sync waits for a later run. The playground rule
        # still runs on the chat catalog.
        listed = (
            model_catalog.iter_latest_models(provider.provider) if has_catalog else None
        )
        with get_session_with_current_tenant() as db_session:
            current = get_llm_provider_by_pk(db_session, provider.id)
            # The admin can delete the provider or turn auto-update off
            # during the fetch.
            if current is None or not current.is_auto_mode:
                continue
            changes = (
                _sync_catalog(db_session, current, catalog, set(listed))
                if catalog is not None and listed is not None
                else 0
            )
            if IS_PLAYGROUND:
                offered = _offered_on_playground(current, recommendations, catalog)
                if offered is not None:
                    offered_by_provider[current.id] = offered
                    changes += set_enabled_models(db_session, current, offered)
        if changes:
            results[str(provider.id)] = changes
            logger.info(
                "Applied %s model changes to provider '%s'",
                changes,
                provider.name or provider.provider,
            )
    if offered_by_provider:
        with get_session_with_current_tenant() as db_session:
            _replace_unoffered_chat_default(
                db_session,
                [
                    provider
                    for provider in fetch_auto_mode_providers(db_session)
                    if provider.id in offered_by_provider
                ],
                recommendations,
                offered_by_provider,
            )
    return results


def _has_custom_endpoint(provider: LLMProvider) -> bool:
    # The custom config can supply the endpoint when ``api_base`` is unset.
    return bool(
        provider.api_base
        or map_custom_config_to_model_kwargs(
            model_provider=provider.provider,
            custom_config=provider.custom_config,
            api_key=None,
            api_base=None,
            validate=False,
        ).model_kwargs.get("api_base")
    )


def _sync_catalog(
    db_session: Session,
    provider: LLMProvider,
    catalog: list[str],
    listed: set[str],
) -> int:
    """Add the models the lab released since the last sync and remove the ones
    it retired. ``listed`` holds every model id in the lab catalog, in any
    mode: a model that moves from "chat" to "responses" leaves ``catalog`` but
    is still served, so it is not retired. Returns the number of changes."""
    try:
        seen = _load_seen_catalog(provider)
    except ValueError:
        # Keep the stored value for inspection; never overwrite it.
        logger.exception("Skipping auto-update for provider %s", provider.id)
        return 0
    kv_store = get_kv_store()
    # The first sync records the catalog the admin set up against.
    if seen is None:
        kv_store.store(_seen_catalog_key(provider.id), catalog)
        return 0

    # The two lists come from separate reads, so a model in either one is
    # still available.
    available = listed | set(catalog)
    retired = seen - available
    # A custom endpoint can serve a model after its lab shuts it down.
    keeps_retired = _has_custom_endpoint(provider)
    changes = sync_auto_mode_models(
        db_session=db_session,
        provider=provider,
        released_model_names=[name for name in catalog if name not in seen],
        retired_model_names=set() if keeps_retired else retired,
    )
    # Keep a model that only changed mode, so it is retired when the lab
    # later removes it. Also keep a retired model that the endpoint or a use,
    # such as the chat default, protects, so a later sync can remove it.
    protected = (
        retired
        if keeps_retired
        else retired & fetch_model_names_in_use(db_session, provider.id)
    )
    kv_store.store(
        _seen_catalog_key(provider.id),
        sorted((seen & available) | set(catalog) | protected),
    )
    return changes


def _offered_on_playground(
    provider: LLMProvider,
    recommendations: LLMRecommendations,
    catalog: list[str] | None,
) -> set[str] | None:
    """The provider's models the playground shows: exactly those its price
    rule offers. The rule owns is_enabled there, since playground admins cannot
    change models. Rechecked on every sync, so a model disabled on release
    appears once the recommended list includes it, and a model that stops
    qualifying is disabled.

    With a lab catalog, only models in it count: a retired model kept disabled
    because an agent still uses it stays disabled. A provider without a catalog
    (``catalog`` None) is judged on its saved models. None for a provider on
    the tenant's own key: the rule, like the playground's model check, only
    bounds what runs on Onyx's keys."""
    api_key = provider.api_key.get_value(apply_mask=False) if provider.api_key else None
    if not is_onyx_managed_provider(provider.provider, api_key, provider.custom_config):
        return None
    available = set(catalog) if catalog is not None else None
    return {
        model.name
        for model in provider.model_configurations
        if (available is None or model.name in available)
        and is_offered_on_playground(provider.provider, model.name, recommendations)
    }


def _replace_unoffered_chat_default(
    db_session: Session,
    providers: list[LLMProvider],
    recommendations: LLMRecommendations,
    offered_by_provider: dict[int, set[str]],
) -> None:
    """If the tenant's chat default is on a provider the rule manages and no
    longer offered, replace it with the playground default of the first
    provider that has one, so chat keeps working. The guard refuses the old
    model, which the rule has already disabled."""
    chat_default = fetch_role_model(db_session, ModelRole.CHAT)
    if chat_default is None:
        return
    offered = offered_by_provider.get(chat_default.llm_provider_id)
    if offered is None or chat_default.name in offered:
        return
    for provider in providers:
        offered_here = offered_by_provider.get(provider.id, set())
        # Only a chat model can be the chat default.
        candidates = {
            model.name
            for model in provider.model_configurations
            if model.name in offered_here
            and LLMModelFlowType.CHAT in model.llm_model_flow_types
        }
        if not candidates:
            continue
        replacement = playground_default_model(
            provider.provider, recommendations, candidates
        )
        if replacement is not None:
            set_role_model(
                db_session=db_session,
                role=ModelRole.CHAT,
                provider_id=provider.id,
                model_name=replacement,
            )
            logger.info(
                "Replaced chat default %s, which the playground no longer offers, "
                "with %s",
                chat_default.name,
                replacement,
            )
            return
    logger.error(
        "Chat default %s is not offered on the playground and no provider has "
        "a replacement",
        chat_default.name,
    )
