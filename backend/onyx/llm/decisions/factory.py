from collections.abc import Callable
from functools import partial

from onyx.llm.decisions.client import DEFAULT_DECISION_TIMEOUT_S, DecisionClient
from onyx.llm.decisions.models import DecisionProvider, DecisionUsage
from onyx.voice.providers.zoom import build_zoom_scribe_jwt


def build_decision_client(
    *,
    provider: str,
    model: str,
    api_key: str | None,
    api_secret: str | None = None,
    api_base: str | None = None,
    extra_headers: dict[str, str] | None = None,
    model_configuration_id: int | None = None,
    timeout: float = DEFAULT_DECISION_TIMEOUT_S,
    on_usage: Callable[[DecisionUsage, str], None] | None = None,
) -> DecisionClient:
    """A decision client with the provider's own credentials. Zoom signs a
    fresh JWT from its key and secret for each request."""
    api_key_resolver = None
    if provider == DecisionProvider.ZOOM_AI:
        if not api_key or not api_secret:
            raise ValueError("Zoom Decisions requires an API key and secret")
        api_key_resolver = partial(build_zoom_scribe_jwt, api_key, api_secret)
    return DecisionClient(
        provider=DecisionProvider(provider),
        model=model,
        api_key=api_key or "",
        api_base=api_base,
        extra_headers=extra_headers,
        api_key_resolver=api_key_resolver,
        model_configuration_id=model_configuration_id,
        timeout=timeout,
        on_usage=on_usage,
    )
