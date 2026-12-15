from unittest.mock import MagicMock, patch

import httpx
import jwt
import pytest

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.decisions import factory
from onyx.llm.decisions.client import DecisionClient
from onyx.llm.decisions.models import (
    DecisionProvider,
    DecisionRequest,
    PredicateQuestion,
)
from onyx.llm.well_known_providers import llm_provider_options
from onyx.server.manage.llm import api
from onyx.server.manage.llm.models import (
    DecisionProviderUpsertRequest,
    LLMProviderUpsertRequest,
)
from onyx.server.manage.llm.models import (
    TestDecisionProviderRequest as DecisionTestRequest,
)
from onyx.server.manage.llm.models import TestLLMRequest as LLMTestRequest
from onyx.tracing.flows import LLMFlow
from onyx.voice.providers.zoom import build_zoom_scribe_jwt


def test_zoom_setup_options_include_decision_and_scribe_models() -> None:
    with patch.object(
        llm_provider_options,
        "get_recommendations",
        return_value=llm_provider_options._load_bundled_recommendations(),
    ):
        options = api.fetch_llm_provider_options("zoom_ai", MagicMock())
    assert options.name == "zoom_ai"
    decision_models = [m for m in options.known_models if m.supports_decisions]
    assert [model.name for model in decision_models] == [
        "zoom-decisions",
        "zoom-decisions-pro",
    ]
    assert [m.name for m in options.known_models if m.supports_stt] == ["scribe-live"]
    assert all(not model.supports_chat for model in options.known_models)


def test_zoom_client_signs_a_fresh_token_for_each_request() -> None:
    tokens: list[str] = []
    issued_at = iter([1000, 2000])

    def handle(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.zoom.us/v2/aiservices/decisions/decide"
        tokens.append(request.headers["Authorization"].removeprefix("Bearer "))
        return httpx.Response(
            200,
            json={
                "model": "zoom-decisions",
                "answers": [{"type": "predicate", "name": "check", "probability": 0.9}],
            },
        )

    original_client = httpx.Client
    with (
        patch(
            "onyx.llm.decisions.client.SSRFGuardClient",
            side_effect=lambda _policy, **kwargs: original_client(
                transport=httpx.MockTransport(handle), **kwargs
            ),
        ),
        patch.object(
            factory,
            "build_zoom_scribe_jwt",
            side_effect=lambda key, secret: build_zoom_scribe_jwt(
                key, secret, now=next(issued_at)
            ),
        ),
    ):
        client = factory.build_decision_client(
            provider="zoom_ai",
            model="zoom-decisions",
            api_key="scribe-key",
            api_secret="scribe-secret" * 4,
        )
        request = DecisionRequest(
            input="The sky is blue",
            questions=[
                PredicateQuestion(name="check", instructions="Is the sky blue?")
            ],
        )
        client.decide(request, flow=LLMFlow.MODEL_VALIDATION)
        client.decide(request, flow=LLMFlow.MODEL_VALIDATION)

    for token in tokens:
        assert (
            jwt.decode(
                token,
                "scribe-secret" * 4,
                algorithms=["HS256"],
                options={"verify_exp": False, "verify_iat": False},
            )["iss"]
            == "scribe-key"
        )
    assert tokens[0] != tokens[1]


@pytest.mark.parametrize(
    "api_key,api_secret", [(None, None), ("key", None), (None, "secret")]
)
def test_zoom_client_requires_key_and_secret(
    api_key: str | None, api_secret: str | None
) -> None:
    with pytest.raises(ValueError):
        factory.build_decision_client(
            provider="zoom_ai",
            model="zoom-decisions",
            api_key=api_key,
            api_secret=api_secret,
        )


@pytest.mark.parametrize(
    "api_base,custom_config,api_key,api_secret",
    [
        ("https://example.com", None, "key", "secret"),
        (None, {"region": "us"}, "key", "secret"),
        (None, None, None, "secret"),
        (None, None, "key", None),
    ],
)
@pytest.mark.parametrize(
    "operation", ["test", "update", "decision_test", "decision_update"]
)
def test_routes_reject_invalid_zoom_provider(
    api_base: str | None,
    custom_config: dict[str, str] | None,
    api_key: str | None,
    api_secret: str | None,
    operation: str,
) -> None:
    with patch.object(api, "build_decision_client") as build:
        with pytest.raises(OnyxError) as error:
            if operation == "test":
                api.test_llm_configuration(
                    LLMTestRequest(
                        provider="zoom_ai",
                        model="zoom-decisions",
                        api_key=api_key,
                        api_secret=api_secret,
                        api_base=api_base,
                        custom_config=custom_config,
                        api_key_changed=True,
                        api_secret_changed=True,
                        custom_config_changed=True,
                    ),
                    MagicMock(),
                    MagicMock(),
                )
            elif operation == "decision_test":
                api.test_decision_provider(
                    DecisionTestRequest(
                        provider="zoom_ai",
                        model="zoom-decisions",
                        api_key=api_key,
                        api_secret=api_secret,
                        api_base=api_base,
                        custom_config=custom_config,
                        api_key_changed=True,
                        api_secret_changed=True,
                        custom_config_changed=True,
                    ),
                    MagicMock(),
                    MagicMock(),
                )
            elif operation == "decision_update":
                api.put_decision_provider(
                    DecisionProviderUpsertRequest(
                        provider="zoom_ai",
                        selected_model_names=["zoom-decisions"],
                        api_key=api_key,
                        api_secret=api_secret,
                        api_base=api_base,
                        custom_config=custom_config,
                        api_key_changed=True,
                        api_secret_changed=True,
                    ),
                    MagicMock(),
                    MagicMock(),
                )
            else:
                api.put_llm_provider(
                    LLMProviderUpsertRequest(
                        provider="zoom_ai",
                        api_key=api_key,
                        api_secret=api_secret,
                        api_base=api_base,
                        custom_config=custom_config,
                        api_key_changed=True,
                        api_secret_changed=True,
                    ),
                    True,
                    MagicMock(),
                    MagicMock(),
                )
    assert error.value.error_code == OnyxErrorCode.VALIDATION_ERROR
    build.assert_not_called()


def test_zoom_client_rejects_custom_destination() -> None:
    with pytest.raises(ValueError, match="fixed hosted endpoint"):
        DecisionClient(
            DecisionProvider.ZOOM_AI,
            "zoom-decisions",
            "secret",
            api_base="https://example.com",
        )


def test_decision_scope_tests_dual_capability_openai_model_with_decision_protocol() -> (
    None
):
    with (
        patch.object(api, "build_decision_client") as build,
        patch.object(api, "get_llm") as chat,
    ):
        api.test_decision_provider(
            DecisionTestRequest(
                provider="openai",
                model="gpt-6-luna",
                api_key="test-key",
                api_key_changed=True,
                custom_config_changed=True,
            ),
            MagicMock(),
            MagicMock(),
        )
    build.assert_called_once_with(
        provider="openai",
        model="gpt-6-luna",
        api_key="test-key",
        api_secret=None,
        api_base=None,
    )
    build.return_value.decide.assert_called_once()
    chat.assert_not_called()


def test_decision_scope_test_rejects_chat_model_even_with_client_decision_flag() -> (
    None
):
    with (
        patch.object(api, "build_decision_client") as build,
        patch.object(api, "get_llm") as chat,
    ):
        with pytest.raises(OnyxError, match="does not support decisions"):
            api.test_decision_provider(
                DecisionTestRequest(
                    provider="openai",
                    model="gpt-6-sol",
                    api_key="test-key",
                    api_key_changed=True,
                    custom_config_changed=True,
                ),
                MagicMock(),
                MagicMock(),
            )
    build.assert_not_called()
    chat.assert_not_called()
