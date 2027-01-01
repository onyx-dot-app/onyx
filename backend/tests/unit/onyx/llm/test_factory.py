import json
from collections.abc import Callable, Mapping
from functools import partial
from typing import Any, cast
from unittest.mock import MagicMock, patch

import httpx
import pytest
from litellm.exceptions import BadRequestError
from litellm.types.utils import ModelResponse as LiteLLMModelResponse
from pydantic import JsonValue

from onyx.chat.incognito import (
    BIFROST_DISABLE_CONTENT_LOGGING_HEADER,
    incognito_llm_request_policy,
)
from onyx.db.enums import IncognitoRecordMode, LLMModelFlowType, ModelRole
from onyx.db.models import LLMModelFlow, ModelConfiguration
from onyx.db.models import LLMProvider as LLMProviderModel
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.constants import LlmProviderNames
from onyx.llm.factory import (
    _build_provider_extra_headers,
    get_default_llm,
    get_default_utility_llm,
    get_llm,
    get_llm_for_persona,
    get_search_selection_llm,
    llm_from_provider,
)
from onyx.llm.interfaces import LLM, LLMConfig, LlmRequestPolicy
from onyx.llm.model_capabilities import ToolFamily, get_max_input_tokens
from onyx.llm.model_request import ChatCompletionMessage
from onyx.llm.model_request import UserMessage as ModelUserMessage
from onyx.llm.models import GenerationRequest, ReasoningEffort, UserMessage
from onyx.llm.multi_llm import LitellmLLM
from onyx.llm.override_models import LLMOverride
from onyx.llm.utils import get_max_input_tokens_from_llm_provider
from onyx.llm.well_known_providers.constants import (
    AZURE_AI_PROVIDER_NAME,
    BIFROST_PROVIDER_NAME,
    LM_STUDIO_API_KEY_CONFIG_KEY,
)
from onyx.server.manage.llm.models import LLMProviderView, ModelConfigurationView


def test_build_provider_extra_headers_adds_bearer_for_lm_studio_api_key() -> None:
    headers = _build_provider_extra_headers(
        LlmProviderNames.LM_STUDIO,
        {LM_STUDIO_API_KEY_CONFIG_KEY: "  test-key  "},
    )

    assert headers == {"Authorization": "Bearer test-key"}


def test_build_provider_extra_headers_keeps_existing_bearer_prefix() -> None:
    headers = _build_provider_extra_headers(
        LlmProviderNames.LM_STUDIO,
        {LM_STUDIO_API_KEY_CONFIG_KEY: "bearer test-key"},
    )

    assert headers == {"Authorization": "bearer test-key"}


def test_build_provider_extra_headers_ignores_empty_lm_studio_api_key() -> None:
    headers = _build_provider_extra_headers(
        LlmProviderNames.LM_STUDIO,
        {LM_STUDIO_API_KEY_CONFIG_KEY: "   "},
    )

    assert headers == {}


def test_build_provider_extra_headers_ignores_legacy_ollama_custom_config() -> None:
    # Ollama now carries its key in the standard api_key field, which LiteLLM
    # turns into a Bearer header itself; custom_config must not add one.
    headers = _build_provider_extra_headers(
        LlmProviderNames.OLLAMA_CHAT,
        {"OLLAMA_API_KEY": "test-key"},
    )

    assert headers == {}


def _build_provider_view(
    provider: str,
    max_input_tokens: int | None,
) -> LLMProviderView:
    return LLMProviderView(
        id=1,
        name="test-provider",
        provider=provider,
        model_configurations=[
            ModelConfigurationView(
                name="test-model",
                is_enabled=True,
                max_input_tokens=max_input_tokens,
                supports_image_input=False,
            )
        ],
        api_key=None,
        api_base="http://localhost:11434",
        api_version=None,
        custom_config=None,
        is_public=True,
        is_auto_mode=False,
        groups=[],
        personas=[],
        deployment_name=None,
    )


def test_search_selection_unset_preserves_fallback_instance() -> None:
    fallback = MagicMock(spec=LLM)
    with (
        patch("onyx.llm.factory.get_session_with_current_tenant"),
        patch("onyx.llm.factory.fetch_role_model", return_value=None),
        patch("onyx.llm.factory.llm_from_provider") as build_llm,
        patch("onyx.llm.factory.check_llm_cost_limit_for_provider") as check_cost,
    ):
        assert get_search_selection_llm(fallback=fallback) is fallback
    build_llm.assert_not_called()
    check_cost.assert_not_called()


@pytest.mark.parametrize(
    ("resolve", "role"),
    [
        (
            partial(get_default_utility_llm, ModelRole.CHAT_NAMING),
            ModelRole.CHAT_NAMING,
        ),
        (get_search_selection_llm, ModelRole.SEARCH_SELECTION),
    ],
)
def test_utility_llm_uses_designated_provider_policy_headers_and_cost_key(
    resolve: Callable[..., LLM | None], role: ModelRole
) -> None:
    utility_llm = MagicMock(spec=LLM)
    model = MagicMock()
    model.name = "test-model"
    provider = _build_provider_view(LlmProviderNames.OPENAI, 16384)
    provider.api_key = "utility-provider-key"
    headers = {"X-Request-ID": "utility-request"}
    policy_fn = partial(incognito_llm_request_policy, IncognitoRecordMode.USAGE_ONLY)
    with (
        patch("onyx.llm.factory.get_session_with_current_tenant") as session_factory,
        patch("onyx.llm.factory.fetch_role_model", return_value=model) as fetch,
        patch("onyx.llm.factory.LLMProviderView.from_model", return_value=provider),
        patch("onyx.llm.factory.llm_from_provider", return_value=utility_llm) as build,
        patch("onyx.llm.factory.check_llm_cost_limit_for_provider") as check_cost,
        patch("onyx.llm.factory.get_current_tenant_id", return_value="utility-tenant"),
        patch("onyx.llm.factory.can_user_access_llm_provider") as check_visibility,
    ):
        if role == ModelRole.SEARCH_SELECTION:
            result = resolve(
                fallback=MagicMock(spec=LLM),
                additional_headers=headers,
                policy_fn=policy_fn,
            )
        else:
            result = resolve(additional_headers=headers, policy_fn=policy_fn)
        assert result is utility_llm
        session = session_factory.return_value.__enter__.return_value
        fetch.assert_called_once_with(session, role)
        check_cost.assert_called_once_with(
            db_session=session,
            tenant_id="utility-tenant",
            llm_provider_api_key="utility-provider-key",
            provider=provider.provider,
            custom_config=provider.custom_config,
        )
        build.assert_called_once_with(
            model_name="test-model",
            llm_provider=provider,
            additional_headers=headers,
            policy_fn=policy_fn,
        )
        check_visibility.assert_not_called()


def test_search_selection_unset_does_not_use_naming_designation() -> None:
    fallback = MagicMock(spec=LLM)
    with (
        patch("onyx.llm.factory.get_session_with_current_tenant") as sessions,
        patch(
            "onyx.llm.factory.fetch_role_model",
            side_effect=lambda _, role: (
                MagicMock() if role == ModelRole.CHAT_NAMING else None
            ),
        ) as fetch,
        patch("onyx.llm.factory.llm_from_provider") as build,
        patch("onyx.llm.factory.check_llm_cost_limit_for_provider") as cost,
    ):
        assert get_search_selection_llm(fallback=fallback) is fallback
    fetch.assert_called_once_with(
        sessions.return_value.__enter__.return_value, ModelRole.SEARCH_SELECTION
    )
    build.assert_not_called()
    cost.assert_not_called()


@pytest.mark.parametrize(
    "resolve",
    [
        partial(get_default_utility_llm, ModelRole.CHAT_NAMING),
        get_search_selection_llm,
    ],
)
def test_utility_llm_preserves_selected_dated_model_configuration(
    resolve: Callable[..., LLM | None],
) -> None:
    model = ModelConfiguration(
        id=2,
        name="gpt-6-luna-2024-07-18",
        is_enabled=False,
        max_input_tokens=2048,
        temperature_default=0.4,
        reasoning_effort_default=ReasoningEffort.LOW,
        reasoning_effort_max=ReasoningEffort.HIGH,
        is_router=True,
        llm_model_flows=[
            LLMModelFlow(llm_model_flow_type=LLMModelFlowType.CHAT),
            LLMModelFlow(llm_model_flow_type=LLMModelFlowType.REASONING),
        ],
    )
    LLMProviderModel(
        id=1,
        name="test-provider",
        provider=LlmProviderNames.OPENAI,
        is_public=True,
        is_auto_mode=False,
        deployment_serves_images=False,
        model_configurations=[
            ModelConfiguration(
                id=1,
                name="gpt-6-luna",
                is_enabled=True,
                max_input_tokens=128000,
                is_router=False,
            ),
            model,
        ],
    )
    with (
        patch("onyx.llm.factory.get_session_with_current_tenant"),
        patch("onyx.llm.factory.fetch_role_model", return_value=model),
        patch("onyx.llm.factory.check_llm_cost_limit_for_provider"),
        patch("onyx.llm.factory.get_current_tenant_id", return_value="utility-tenant"),
        patch("onyx.llm.factory.get_llm") as build,
    ):
        result = (
            resolve(fallback=MagicMock(spec=LLM))
            if resolve is get_search_selection_llm
            else resolve()
        )
        assert result is build.return_value
    kwargs = build.call_args.kwargs
    assert kwargs["model"] == "gpt-6-luna-2024-07-18"
    assert kwargs["max_input_tokens"] == 2048
    assert kwargs["temperature"] == 0.4
    assert kwargs["reasoning_effort_default"] == ReasoningEffort.LOW
    assert kwargs["reasoning_effort_max"] == ReasoningEffort.HIGH
    assert kwargs["supports_reasoning"] is True
    assert kwargs["is_router"] is True


def test_get_llm_sets_ollama_num_ctx_model_kwarg() -> None:
    with patch("onyx.llm.factory.LitellmLLM") as mock_litellm_llm:
        model = get_llm(
            provider=LlmProviderNames.OLLAMA_CHAT,
            model="test-model",
            deployment_name=None,
            max_input_tokens=4096,
            model_kwargs={"num_ctx": 8192},
        )

        assert model is mock_litellm_llm.return_value
        kwargs = mock_litellm_llm.call_args.kwargs
        assert kwargs["model_kwargs"] == {"num_ctx": 8192}


def test_get_llm_does_not_set_ollama_num_ctx_for_non_ollama_provider() -> None:
    with patch("onyx.llm.factory.LitellmLLM") as mock_litellm_llm:
        get_llm(
            provider=LlmProviderNames.OPENAI,
            model="gpt-6-luna",
            deployment_name=None,
            max_input_tokens=4096,
        )

        kwargs = mock_litellm_llm.call_args.kwargs
        assert kwargs["model_kwargs"] == {}


def test_llm_from_provider_passes_configured_ollama_num_ctx() -> None:
    provider = _build_provider_view(
        provider=LlmProviderNames.OLLAMA_CHAT,
        max_input_tokens=16384,
    )

    with patch("onyx.llm.factory.get_llm") as mock_get_llm:
        llm_from_provider(
            model_name="test-model",
            llm_provider=provider,
        )

        kwargs = mock_get_llm.call_args.kwargs
        assert kwargs["max_input_tokens"] == 16384
        assert kwargs["model_kwargs"] == {"num_ctx": 16384}


def test_llm_from_provider_omits_ollama_num_ctx_when_model_context_unknown() -> None:
    provider = _build_provider_view(
        provider=LlmProviderNames.OLLAMA_CHAT,
        max_input_tokens=None,
    )

    with (
        patch(
            "onyx.llm.factory.get_max_input_tokens_from_llm_provider",
            return_value=32000,
        ),
        patch("onyx.llm.factory.get_llm") as mock_get_llm,
    ):
        llm_from_provider(
            model_name="test-model",
            llm_provider=provider,
        )

        kwargs = mock_get_llm.call_args.kwargs
        assert kwargs["max_input_tokens"] == 32000
        assert kwargs["model_kwargs"] == {}


def test_llm_from_provider_never_sets_ollama_num_ctx_for_non_ollama_provider() -> None:
    provider = _build_provider_view(
        provider=LlmProviderNames.OPENAI,
        max_input_tokens=16384,
    )

    with patch("onyx.llm.factory.get_llm") as mock_get_llm:
        llm_from_provider(
            model_name="test-model",
            llm_provider=provider,
        )

        kwargs = mock_get_llm.call_args.kwargs
        assert kwargs["max_input_tokens"] == 16384
        assert kwargs["model_kwargs"] == {}


def test_get_llm_policy_headers_win_over_every_other_source() -> None:
    """Policy headers must be the final merge. The request and deployment-env
    sources set the same header to false here."""
    header = BIFROST_DISABLE_CONTENT_LOGGING_HEADER
    with (
        patch("onyx.llm.factory.LitellmLLM") as mock_litellm_llm,
        patch("onyx.utils.headers.LITELLM_EXTRA_HEADERS", {header: "false"}),
    ):
        get_llm(
            provider=BIFROST_PROVIDER_NAME,
            model="gpt-6-sol",
            deployment_name=None,
            max_input_tokens=4096,
            additional_headers={header: "false"},
            policy_fn=partial(
                incognito_llm_request_policy, IncognitoRecordMode.USAGE_ONLY
            ),
        )

        kwargs = mock_litellm_llm.call_args.kwargs
        assert kwargs["extra_headers"][header] == "true"


def test_get_llm_without_policy_headers_keeps_the_existing_merge() -> None:
    with patch("onyx.llm.factory.LitellmLLM") as mock_litellm_llm:
        get_llm(
            provider="openai",
            model="gpt-6-sol",
            deployment_name=None,
            max_input_tokens=4096,
            additional_headers={"x-request-scoped": "a"},
        )

        kwargs = mock_litellm_llm.call_args.kwargs
        assert kwargs["extra_headers"] == {"x-request-scoped": "a"}


def test_llm_from_provider_resolves_policy_headers_for_the_winning_provider() -> None:
    """The caller hands policy as a provider-keyed function because persona
    resolution decides the provider inside the factory."""
    provider = _build_provider_view(
        provider=BIFROST_PROVIDER_NAME,
        max_input_tokens=4096,
    )

    with patch("onyx.llm.factory.LitellmLLM") as mock_litellm_llm:
        llm_from_provider(
            model_name="gpt-6-sol",
            llm_provider=provider,
            policy_fn=partial(
                incognito_llm_request_policy, IncognitoRecordMode.USAGE_ONLY
            ),
        )

        kwargs = mock_litellm_llm.call_args.kwargs
        assert kwargs["extra_headers"][BIFROST_DISABLE_CONTENT_LOGGING_HEADER] == (
            "true"
        )


@pytest.mark.parametrize(
    ("provider", "model", "deployment_name", "base_model", "serving_provider"),
    [
        (
            LlmProviderNames.AZURE,
            "claude-haiku-5-5",
            None,
            None,
            LlmProviderNames.ANTHROPIC,
        ),
        (
            LlmProviderNames.AZURE,
            "alias",
            "Team-Claude-Haiku",
            None,
            LlmProviderNames.ANTHROPIC,
        ),
        (
            LlmProviderNames.AZURE,
            "my-sonnet",
            None,
            "claude-sonnet-4-6",
            LlmProviderNames.ANTHROPIC,
        ),
        # The model behind the deployment wins over its name.
        (
            LlmProviderNames.AZURE,
            "claude-lookalike",
            None,
            "gpt-5",
            LlmProviderNames.AZURE,
        ),
        (LlmProviderNames.AZURE, "gpt-6-sol", None, None, LlmProviderNames.AZURE),
        # A provider-level deployment receives every request, so a model's
        # base model does not apply.
        (
            LlmProviderNames.AZURE,
            "my-sonnet",
            "gpt-6-sol",
            "claude-sonnet-4-6",
            LlmProviderNames.AZURE,
        ),
        (
            LlmProviderNames.AZURE,
            "claude-alias",
            "gpt-6-sol",
            None,
            LlmProviderNames.AZURE,
        ),
        (
            AZURE_AI_PROVIDER_NAME,
            "claude-haiku-5-5",
            None,
            None,
            AZURE_AI_PROVIDER_NAME,
        ),
        (
            LlmProviderNames.ANTHROPIC,
            "claude-haiku-5-5",
            None,
            None,
            LlmProviderNames.ANTHROPIC,
        ),
    ],
)
def test_get_llm_serves_claude_deployments_on_azure_through_foundry(
    provider: str,
    model: str,
    deployment_name: str | None,
    base_model: str | None,
    serving_provider: str,
) -> None:
    """An Azure resource serves Claude deployments on Foundry's Anthropic
    Messages API, which LiteLLM's anthropic provider reaches. The model behind
    the deployment decides, else the routed name; other providers pass
    through."""
    client: LitellmLLM = get_llm(
        provider=provider,
        model=model,
        deployment_name=deployment_name,
        api_key="resource-key",
        api_base="https://my-resource.services.ai.azure.com",
        api_version="v1",
        max_input_tokens=4096,
        base_model=base_model,
    )

    assert client.config.model_provider == serving_provider


@pytest.mark.parametrize(
    ("model", "expected_model_kwargs"),
    [
        ("claude-haiku-5-5", {}),
        ("gpt-6-sol", {"store": False}),
    ],
)
def test_incognito_policy_follows_the_serving_provider_on_azure(
    model: str, expected_model_kwargs: dict[str, JsonValue]
) -> None:
    """Anthropic's Messages API has no store param; Azure OpenAI deployments
    on the same row still opt out of stored completions."""
    provider = _build_provider_view(
        provider=LlmProviderNames.AZURE, max_input_tokens=4096
    ).model_copy(update={"api_key": "resource-key"})

    with patch("onyx.llm.factory.LitellmLLM") as mock_litellm_llm:
        llm_from_provider(
            model_name=model,
            llm_provider=provider,
            policy_fn=partial(
                incognito_llm_request_policy, IncognitoRecordMode.USAGE_ONLY
            ),
        )

        assert mock_litellm_llm.call_args.kwargs["model_kwargs"] == (
            expected_model_kwargs
        )


def test_aliased_claude_deployment_on_azure_calls_foundry_anthropic_api() -> None:
    """A Claude deployment whose name does not say Claude routes by its base
    model, and the request names the deployment."""
    llm = get_llm(
        provider=LlmProviderNames.AZURE,
        model="my-sonnet",
        deployment_name=None,
        api_key="resource-key",
        api_base="https://my-resource.services.ai.azure.com/",
        api_version="v1",
        max_input_tokens=128_000,
        base_model="claude-sonnet-4-6",
    )

    with (
        patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False),
        patch("litellm.completion") as mock_completion,
    ):
        mock_completion.return_value = []
        messages: list[ChatCompletionMessage] = [ModelUserMessage(content="Hi")]
        list(llm.stream_raw(messages))
    kwargs = dict(mock_completion.call_args.kwargs)

    assert kwargs["model"] == "anthropic/my-sonnet"
    assert kwargs["base_url"] == "https://my-resource.services.ai.azure.com/anthropic"
    assert kwargs["api_key"] == "resource-key"
    assert kwargs.get("api_version") is None
    assert llm.config.tool_family is ToolFamily.CLAUDE


def test_azure_claude_deployment_without_an_endpoint_is_refused() -> None:
    """Without the resource endpoint, LiteLLM would send the Azure key to
    api.anthropic.com."""
    with pytest.raises(OnyxError) as error:
        get_llm(
            provider=LlmProviderNames.AZURE,
            model="claude-haiku-5-5",
            deployment_name=None,
            api_key="resource-key",
            api_base=None,
            max_input_tokens=128_000,
        )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT


def test_azure_claude_deployment_without_an_api_key_is_refused() -> None:
    """Without a key, LiteLLM's Anthropic route would read the server's own
    ANTHROPIC_API_KEY and send it to the Azure endpoint."""
    with pytest.raises(OnyxError) as error:
        get_llm(
            provider=LlmProviderNames.AZURE,
            model="claude-haiku-5-5",
            deployment_name=None,
            api_key=None,
            api_base="https://my-resource.services.ai.azure.com",
            max_input_tokens=128_000,
        )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT


def test_aliased_claude_deployment_context_window_comes_from_its_base_model() -> None:
    """With no saved limit, the base model's catalog entry under the serving
    provider (anthropic) sets the context window."""
    provider = _build_provider_view(LlmProviderNames.AZURE, None)
    provider.model_configurations = [
        ModelConfigurationView(
            name="my-opus",
            base_model="claude-opus-4-8",
            is_enabled=True,
            max_input_tokens=None,
            supports_image_input=False,
        )
    ]

    assert get_max_input_tokens_from_llm_provider(
        llm_provider=provider, model_name="my-opus"
    ) == get_max_input_tokens(
        model_name="claude-opus-4-8", model_provider=LlmProviderNames.ANTHROPIC
    )


def _azure_anthropic_request_body(
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    base_model: str | None,
    reasoning_effort: ReasoningEffort,
    structured_response_format: dict[str, JsonValue] | None = None,
) -> dict[str, Any]:
    """The Anthropic Messages body an Azure row's Claude deployment sends,
    without the messages."""
    bodies: list[dict[str, Any]] = []

    def send(
        _client: httpx.Client, request: httpx.Request, **_kwargs: Any
    ) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(400, request=request, json={"error": "stop"})

    monkeypatch.setattr(httpx.Client, "send", send)
    llm = get_llm(
        provider=LlmProviderNames.AZURE,
        model=model,
        deployment_name=None,
        api_key="resource-key",
        api_base="https://my-resource.services.ai.azure.com",
        api_version="v1",
        max_input_tokens=200_000,
        base_model=base_model,
    )
    with patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False):
        with pytest.raises(BadRequestError):
            list(
                llm.stream_raw(
                    [ModelUserMessage(content="Hi")],
                    reasoning_effort=reasoning_effort,
                    structured_response_format=structured_response_format,
                )
            )
    body = bodies[0]
    body.pop("messages")
    return body


_JSON_FORMAT: dict[str, JsonValue] = {
    "type": "json_schema",
    "json_schema": {
        "name": "answer",
        "schema": {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
            "additionalProperties": False,
        },
        "strict": True,
    },
}


def test_claude_deployment_named_for_its_model_keeps_its_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = _azure_anthropic_request_body(
        monkeypatch, "claude-opus-4-7", None, ReasoningEffort.LOW
    )

    assert body == {
        "model": "claude-opus-4-7",
        "max_tokens": 128000,
        "output_config": {"effort": "low"},
        "stream": True,
        "thinking": {"type": "adaptive", "display": "summarized"},
    }


@pytest.mark.parametrize(
    ("base_model", "reasoning_effort", "structured_response_format"),
    [
        ("claude-opus-4-7", ReasoningEffort.LOW, None),
        ("claude-opus-4-7", ReasoningEffort.AUTO, _JSON_FORMAT),
        ("claude-opus-4-7", ReasoningEffort.OFF, None),
        ("claude-sonnet-4-6", ReasoningEffort.HIGH, _JSON_FORMAT),
    ],
)
def test_aliased_claude_deployment_sends_its_base_models_request(
    monkeypatch: pytest.MonkeyPatch,
    base_model: str,
    reasoning_effort: ReasoningEffort,
    structured_response_format: dict[str, JsonValue] | None,
) -> None:
    """LiteLLM shapes an Anthropic request by the model name it receives. A
    deployment with a name of its own sends the request of the model behind
    it, under the deployment's name."""
    alias = _azure_anthropic_request_body(
        monkeypatch,
        "prod-chat",
        base_model,
        reasoning_effort,
        structured_response_format,
    )
    named = _azure_anthropic_request_body(
        monkeypatch, base_model, None, reasoning_effort, structured_response_format
    )

    assert alias.pop("model") == "prod-chat"
    assert named.pop("model") == base_model
    assert alias == named


def test_aliased_adaptive_claude_deployment_keeps_adaptive_thinking_and_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = _azure_anthropic_request_body(
        monkeypatch, "prod-chat", "claude-opus-4-7", ReasoningEffort.HIGH
    )

    assert body["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert body["output_config"] == {"effort": "high"}


def _sentinel_policy_fn(_provider: str) -> LlmRequestPolicy:
    return LlmRequestPolicy()


class TestPolicyFnForwarding:
    """Every exit of the persona chain must forward the policy function.

    A dropped forward is a silent policy loss on a fallback path, invisible to
    the precedence test, which only guards the final merge inside get_llm.
    """

    def test_no_persona_exit_forwards(self) -> None:
        with patch("onyx.llm.factory.get_default_llm") as mock_default:
            get_llm_for_persona(
                persona=None,
                user=MagicMock(),
                user_defaults=None,
                policy_fn=_sentinel_policy_fn,
            )
            assert mock_default.call_args.kwargs["policy_fn"] is _sentinel_policy_fn

    def test_unconfigured_persona_exit_forwards(self) -> None:
        persona = MagicMock()
        persona.default_model_configuration_id = None
        with patch("onyx.llm.factory.get_default_llm") as mock_default:
            get_llm_for_persona(
                persona=persona,
                user=MagicMock(),
                user_defaults=None,
                policy_fn=_sentinel_policy_fn,
            )
            assert mock_default.call_args.kwargs["policy_fn"] is _sentinel_policy_fn

    def test_failed_resolution_exit_forwards(self) -> None:
        persona = MagicMock()
        persona.default_model_configuration_id = 123
        with (
            patch("onyx.llm.factory.get_session_with_current_tenant"),
            patch("onyx.llm.factory._resolve_provider_and_model", return_value=None),
            patch("onyx.llm.factory.get_default_llm") as mock_default,
        ):
            get_llm_for_persona(
                persona=persona,
                user=MagicMock(),
                user_defaults=None,
                policy_fn=_sentinel_policy_fn,
            )
            assert mock_default.call_args.kwargs["policy_fn"] is _sentinel_policy_fn

    def test_access_denied_exit_forwards(self) -> None:
        persona = MagicMock()
        persona.default_model_configuration_id = 123
        with (
            patch("onyx.llm.factory.get_session_with_current_tenant"),
            patch(
                "onyx.llm.factory._resolve_provider_and_model",
                return_value=(MagicMock(), "some-model", MagicMock()),
            ),
            patch("onyx.llm.factory.fetch_user_group_ids", return_value=[]),
            patch("onyx.llm.factory.can_user_access_llm_provider", return_value=False),
            patch("onyx.llm.factory.get_default_llm") as mock_default,
        ):
            get_llm_for_persona(
                persona=persona,
                user=MagicMock(),
                user_defaults=None,
                policy_fn=_sentinel_policy_fn,
            )
            assert mock_default.call_args.kwargs["policy_fn"] is _sentinel_policy_fn

    def test_resolved_provider_exit_forwards(self) -> None:
        persona = MagicMock()
        persona.default_model_configuration_id = 123
        with (
            patch("onyx.llm.factory.get_session_with_current_tenant"),
            patch(
                "onyx.llm.factory._resolve_provider_and_model",
                return_value=(MagicMock(), "some-model", MagicMock()),
            ),
            patch("onyx.llm.factory.fetch_user_group_ids", return_value=[]),
            patch("onyx.llm.factory.can_user_access_llm_provider", return_value=True),
            patch("onyx.llm.factory.LLMProviderView"),
            patch("onyx.llm.factory.llm_from_provider") as mock_from_provider,
        ):
            get_llm_for_persona(
                persona=persona,
                user=MagicMock(),
                user_defaults=None,
                policy_fn=_sentinel_policy_fn,
            )
            assert (
                mock_from_provider.call_args.kwargs["policy_fn"] is _sentinel_policy_fn
            )

    def test_turned_off_model_falls_back_to_default(self) -> None:
        persona = MagicMock()
        persona.default_model_configuration_id = 123
        turned_off = MagicMock(is_enabled=False, is_router=False)
        with (
            patch("onyx.llm.factory.get_session_with_current_tenant"),
            patch(
                "onyx.llm.factory._resolve_provider_and_model",
                return_value=(MagicMock(), "some-model", turned_off),
            ),
            patch("onyx.llm.factory.fetch_user_group_ids", return_value=[]),
            patch("onyx.llm.factory.can_user_access_llm_provider", return_value=True),
            patch("onyx.llm.factory.llm_from_provider") as mock_from_provider,
            patch("onyx.llm.factory.get_default_llm") as mock_default,
        ):
            llm = get_llm_for_persona(
                persona=persona,
                user=MagicMock(),
                user_defaults=None,
                policy_fn=_sentinel_policy_fn,
            )
            assert llm is mock_default.return_value
            mock_from_provider.assert_not_called()
            assert mock_default.call_args.kwargs["policy_fn"] is _sentinel_policy_fn

    def test_turned_off_router_still_serves(self) -> None:
        persona = MagicMock()
        persona.default_model_configuration_id = 123
        router = MagicMock(is_enabled=False, is_router=True)
        with (
            patch("onyx.llm.factory.get_session_with_current_tenant"),
            patch(
                "onyx.llm.factory._resolve_provider_and_model",
                return_value=(MagicMock(), "auto", router),
            ),
            patch("onyx.llm.factory.fetch_user_group_ids", return_value=[]),
            patch("onyx.llm.factory.can_user_access_llm_provider", return_value=True),
            patch("onyx.llm.factory.LLMProviderView"),
            patch("onyx.llm.factory.llm_from_provider") as mock_from_provider,
        ):
            llm = get_llm_for_persona(
                persona=persona,
                user=MagicMock(),
                user_defaults=None,
                policy_fn=_sentinel_policy_fn,
            )
            assert llm is mock_from_provider.return_value

    def test_get_default_llm_forwards(self) -> None:
        with (
            patch("onyx.llm.factory.get_session_with_current_tenant"),
            patch("onyx.llm.factory.fetch_role_model", return_value=MagicMock()),
            patch("onyx.llm.factory.LLMProviderView"),
            patch("onyx.llm.factory.llm_from_provider") as mock_from_provider,
        ):
            get_default_llm(policy_fn=_sentinel_policy_fn)
            assert (
                mock_from_provider.call_args.kwargs["policy_fn"] is _sentinel_policy_fn
            )


class TestUnconfiguredOverrideModel:
    """An override naming a model with no saved configuration is rejected,
    but only after the provider access check passes."""

    @staticmethod
    def _override(model_version: str) -> LLMOverride:
        return LLMOverride(model_provider="Gateway", model_version=model_version)

    def test_unconfigured_model_is_rejected(self) -> None:
        with (
            patch("onyx.llm.factory.get_session_with_current_tenant"),
            patch(
                "onyx.llm.factory._resolve_provider_and_model",
                return_value=(MagicMock(), "gateway/unlisted-model", None),
            ),
            patch("onyx.llm.factory.fetch_user_group_ids", return_value=[]),
            patch("onyx.llm.factory.can_user_access_llm_provider", return_value=True),
            patch("onyx.llm.factory.llm_from_provider") as from_provider,
            pytest.raises(OnyxError) as exc_info,
        ):
            get_llm_for_persona(
                persona=MagicMock(),
                user=MagicMock(),
                user_defaults=None,
                llm_override=self._override("gateway/unlisted-model"),
            )
        assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT
        from_provider.assert_not_called()

    def test_configured_model_is_used(self) -> None:
        with (
            patch("onyx.llm.factory.get_session_with_current_tenant"),
            patch(
                "onyx.llm.factory._resolve_provider_and_model",
                return_value=(MagicMock(), "gateway/gpt-model", MagicMock()),
            ),
            patch("onyx.llm.factory.fetch_user_group_ids", return_value=[]),
            patch("onyx.llm.factory.can_user_access_llm_provider", return_value=True),
            patch("onyx.llm.factory.LLMProviderView"),
            patch("onyx.llm.factory.llm_from_provider") as from_provider,
        ):
            get_llm_for_persona(
                persona=MagicMock(),
                user=MagicMock(),
                user_defaults=None,
                llm_override=self._override("gateway/gpt-model"),
            )
        assert from_provider.call_args.kwargs["model_name"] == "gateway/gpt-model"

    def test_no_access_falls_back_to_default(self) -> None:
        with (
            patch("onyx.llm.factory.get_session_with_current_tenant"),
            patch(
                "onyx.llm.factory._resolve_provider_and_model",
                return_value=(MagicMock(), "gateway/unlisted-model", None),
            ),
            patch("onyx.llm.factory.fetch_user_group_ids", return_value=[]),
            patch("onyx.llm.factory.can_user_access_llm_provider", return_value=False),
            patch("onyx.llm.factory.get_default_llm") as default_llm,
        ):
            get_llm_for_persona(
                persona=MagicMock(),
                user=MagicMock(),
                user_defaults=None,
                llm_override=self._override("gateway/unlisted-model"),
            )
        default_llm.assert_called_once()


def test_client_config_resolves_capabilities() -> None:
    from onyx.llm.multi_llm import LitellmLLM

    with patch(
        "onyx.llm.multi_llm.get_model_map",
        return_value={"custom-model": {"supports_vision": True}},
    ):
        client: LitellmLLM = LitellmLLM(
            api_key="secret-key",
            model_provider="openai",
            model_name="custom-model",
            max_input_tokens=1000,
        )
    metadata: LLMConfig = client.config
    assert client.config == metadata
    assert client.config is not metadata
    assert metadata.supports_images is True
    assert metadata.api_key == "secret-key"


def test_factory_carries_configured_vision_support_to_client() -> None:
    provider: LLMProviderView = _build_provider_view("openai", 4096)
    provider.model_configurations[0].supports_image_input = True
    with patch("onyx.llm.factory.LitellmLLM") as create_client:
        llm_from_provider("test-model", provider)
    assert create_client.call_args.kwargs["supports_images"] is True


def test_factory_falls_back_to_catalog_without_configured_vision() -> None:
    provider: LLMProviderView = _build_provider_view("openai", 4096)
    provider.model_configurations[0].supports_image_input = False
    with patch(
        "onyx.llm.multi_llm.get_model_map",
        return_value={"test-model": {"supports_vision": True}},
    ):
        client: LitellmLLM = llm_from_provider("test-model", provider)
    assert client.config.supports_images is True


def test_client_config_is_a_defensive_snapshot() -> None:
    from onyx.llm.multi_llm import LitellmLLM

    settings: dict[str, str] = {"custom_api_key": "original-key"}
    client: LitellmLLM = LitellmLLM(
        api_key="secret-key",
        model_provider="openai",
        model_name="gpt-6-astra",
        max_input_tokens=1000,
        custom_config=settings,
    )
    settings["custom_api_key"] = "changed-input"
    snapshot: LLMConfig = client.config
    assert snapshot.custom_config == {"custom_api_key": "original-key"}
    snapshot.custom_config["custom_api_key"] = "changed-snapshot"
    assert client.config.custom_config == {"custom_api_key": "original-key"}


@pytest.mark.parametrize(
    "catalog, override, expected",
    [
        ({}, None, None),
        ({"supports_vision": None}, None, None),
        ({"supports_vision": False}, None, False),
        ({"supports_vision": True}, False, False),
        ({"supports_vision": False}, True, True),
    ],
)
def test_client_image_capability_fallback(
    catalog: dict[str, bool | None], override: bool | None, expected: bool | None
) -> None:
    with patch(
        "onyx.llm.multi_llm.get_model_map", return_value={"test-model": catalog}
    ) as model_map:
        client: LitellmLLM = get_llm(
            provider="openai",
            model="test-model",
            deployment_name=None,
            max_input_tokens=4096,
            supports_images=override,
        )
    assert client.config.supports_images is expected
    if override is not None:
        model_map.assert_not_called()
    else:
        model_map.assert_called_once()


def test_client_resolves_image_capability_from_deployment_name() -> None:
    with patch(
        "onyx.llm.multi_llm.get_model_map",
        return_value={"known-model": {"supports_vision": True}},
    ):
        client: LitellmLLM = get_llm(
            provider="openai",
            model="deployment-alias",
            deployment_name="known-model",
            max_input_tokens=4096,
        )
    assert client.config.supports_images is True


def test_factory_captures_nested_request_and_policy_settings() -> None:
    metadata: dict[str, JsonValue] = {"source": "caller"}
    kwargs: dict[str, JsonValue] = {"metadata": metadata}
    policy_body: dict[str, JsonValue] = {"store": False}
    policy_kwargs: dict[str, JsonValue] = {"extra_body": policy_body}
    client: LitellmLLM = get_llm(
        provider="openai",
        model="gpt-6-astra",
        deployment_name=None,
        max_input_tokens=4096,
        model_kwargs=kwargs,
        policy_fn=lambda _provider: LlmRequestPolicy(model_kwargs=policy_kwargs),
    )
    metadata["source"] = "changed"
    policy_body["store"] = True
    response: LiteLLMModelResponse = LiteLLMModelResponse(
        id="captured-settings",
        created=1,
        choices=[
            {
                "message": {"role": "assistant", "content": "done"},
                "finish_reason": "stop",
            }
        ],
    )
    with (
        patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False),
        patch("litellm.completion", return_value=response) as completion,
    ):
        assert (
            client.invoke(
                GenerationRequest(messages=[UserMessage(content="test")])
            ).text
            == "done"
        )
    sent: Mapping[str, object] = completion.call_args.kwargs
    assert sent["metadata"] == {"source": "caller"}
    body: Mapping[str, object] = cast(Mapping[str, object], sent["extra_body"])
    assert body["store"] is False


def test_client_does_not_modify_caller_model_kwargs() -> None:
    metadata: dict[str, JsonValue] = {"source": "caller"}
    kwargs: dict[str, JsonValue] = {"metadata": metadata}
    LitellmLLM(
        api_key=None,
        model_provider="ollama_chat",
        model_name="unknown-model",
        max_input_tokens=4096,
        model_kwargs=kwargs,
    )
    assert kwargs == {"metadata": {"source": "caller"}}


def test_client_captures_nested_deployment_settings_after_merging() -> None:
    deployment: list[JsonValue] = ["original"]
    defaults: dict[str, JsonValue] = {"enabled": True}
    deployment_body: dict[str, JsonValue] = {
        "metadata": {"deployment": deployment, "source": "deployment"},
        "default_only": defaults,
    }
    request_metadata: dict[str, JsonValue] = {"source": "request"}
    kwargs: dict[str, JsonValue] = {
        "extra_body": {"metadata": request_metadata},
    }
    client: LitellmLLM = LitellmLLM(
        api_key="secret-key",
        model_provider="openai",
        model_name="gpt-6-astra",
        max_input_tokens=4096,
        extra_body=deployment_body,
        model_kwargs=kwargs,
    )
    assert deployment_body == {
        "metadata": {"deployment": ["original"], "source": "deployment"},
        "default_only": {"enabled": True},
    }
    assert kwargs == {"extra_body": {"metadata": {"source": "request"}}}
    deployment.append("changed")
    defaults["enabled"] = False
    request_metadata["source"] = "changed"
    response: LiteLLMModelResponse = LiteLLMModelResponse(
        choices=[{"message": {"role": "assistant", "content": "done"}}],
    )
    with (
        patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False),
        patch("litellm.completion", return_value=response) as completion,
    ):
        assert (
            client.invoke(
                GenerationRequest(messages=[UserMessage(content="test")])
            ).text
            == "done"
        )
    sent: Mapping[str, object] = completion.call_args.kwargs
    assert sent["extra_body"] == {
        "metadata": {"deployment": ["original"], "source": "request"},
        "default_only": {"enabled": True},
    }


@pytest.mark.parametrize(
    ("playground", "managed_key", "offered", "refused"),
    [
        (True, True, False, True),
        (True, True, True, False),
        (True, False, False, False),  # the tenant's own key is not limited
        (False, True, False, False),  # cloud is unchanged
    ],
)
def test_playground_refuses_models_its_price_rule_does_not_offer(
    playground: bool, managed_key: bool, offered: bool, refused: bool
) -> None:
    """A hidden model is not shown, but a request can name it directly. On the
    playground, a model on Onyx's keys that the rule does not offer is refused."""
    provider = _build_provider_view(
        provider=LlmProviderNames.ANTHROPIC, max_input_tokens=None
    )
    with (
        patch("onyx.llm.factory.IS_PLAYGROUND", playground),
        patch("onyx.llm.factory.is_onyx_managed_provider", return_value=managed_key),
        patch("onyx.llm.factory.is_offered_on_playground", return_value=offered),
        patch("onyx.llm.factory.get_recommendations"),
        patch("onyx.llm.factory.get_llm") as build,
    ):
        if refused:
            with pytest.raises(OnyxError) as exc_info:
                llm_from_provider(model_name="test-model", llm_provider=provider)
            assert exc_info.value.error_code == OnyxErrorCode.PLAYGROUND_RESTRICTED
            build.assert_not_called()
        else:
            llm_from_provider(model_name="test-model", llm_provider=provider)
            build.assert_called_once()
