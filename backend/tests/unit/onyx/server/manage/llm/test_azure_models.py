"""Tests for the Azure deployments fetcher."""

from typing import cast
from unittest.mock import MagicMock, patch

import httpx
import pytest
from sqlalchemy.orm import Session

from onyx.db.models import User
from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.llm.api import get_azure_available_models
from onyx.server.manage.llm.models import (
    OpenAICompatibleFinalModelResponse,
    OpenAICompatibleModelsRequest,
)

_DEPLOYMENTS = {
    "data": [
        {"id": "gpt-6-luna", "model": "gpt-6-luna", "status": "succeeded"},
        {"id": "gpt-image-1", "model": "gpt-image-1", "status": "succeeded"},
        {"id": "gpt-5-api-version-test", "model": "gpt-5", "status": "succeeded"},
        {"id": "claude-opus-4-1", "model": "claude-opus-4-1", "status": "succeeded"},
        {"id": "embed", "model": "text-embedding-3-small", "status": "succeeded"},
        {
            "id": "team-private-model",
            "model": "team-private-model",
            "status": "succeeded",
        },
        {"id": "gpt-6-luna", "model": "gpt-6-luna", "status": "creating"},
    ]
}


def _fetch(
    deployments: dict[str, list[dict[str, str]]] = _DEPLOYMENTS,
) -> tuple[list[OpenAICompatibleFinalModelResponse], str, dict[str, str]]:
    response = httpx.Response(
        200,
        json=deployments,
        request=httpx.Request("GET", "https://my-resource.openai.azure.com"),
    )
    with (
        patch("onyx.server.manage.llm.api._resolve_api_key", return_value="key"),
        patch("onyx.server.manage.llm.api.SSRFGuardClient") as client_cls,
    ):
        client: MagicMock = client_cls.return_value.__enter__.return_value
        client.get.return_value = response
        results = get_azure_available_models(
            request=OpenAICompatibleModelsRequest(
                api_base="https://my-resource.openai.azure.com/",
                api_key="key",
                provider_id=None,
            ),
            _=cast(User, None),
            db_session=cast(Session, None),
        )
        url: str = client.get.call_args.args[0]
        headers: dict[str, str] = client.get.call_args.kwargs["headers"]
        return results, url, headers


def test_lists_ready_deployments_by_deployment_name_with_their_base_model() -> None:
    results, _, _ = _fetch()

    assert [(r.name, r.base_model, r.supports_image_generation) for r in results] == [
        ("claude-opus-4-1", "claude-opus-4-1", False),
        ("gpt-5-api-version-test", "gpt-5", False),
        ("gpt-6-luna", "gpt-6-luna", False),
        ("team-private-model", "team-private-model", False),
        # Image deployments come last, for opt-in image generation.
        ("gpt-image-1", "gpt-image-1", True),
    ]


def test_capabilities_come_from_the_model_behind_each_deployment() -> None:
    results, _, _ = _fetch()
    by_name = {r.name: r for r in results}

    # gpt-5 reasons; its deployment name alone does not say so.
    assert by_name["gpt-5-api-version-test"].supports_reasoning is True
    # The Anthropic catalog knows this Claude model's vision support.
    assert by_name["claude-opus-4-1"].supports_image_input is True


def test_calls_the_deployments_listing_with_the_api_key_header() -> None:
    _, url, headers = _fetch()

    assert url == (
        "https://my-resource.openai.azure.com/openai/deployments"
        "?api-version=2023-03-15-preview"
    )
    assert headers["api-key"] == "key"
    assert "Authorization" not in headers


def test_a_resource_with_only_image_deployments_lists_them() -> None:
    results, _, _ = _fetch(
        {"data": [{"id": "team-images", "model": "gpt-image-1", "status": "succeeded"}]}
    )

    assert [(r.name, r.base_model, r.supports_image_generation) for r in results] == [
        ("team-images", "gpt-image-1", True)
    ]


def test_a_resource_without_chat_or_image_deployments_is_rejected() -> None:
    with pytest.raises(OnyxError):
        _fetch(
            {
                "data": [
                    {
                        "id": "embed",
                        "model": "text-embedding-3-small",
                        "status": "succeeded",
                    }
                ]
            }
        )


def _synced_entries(saved_api_base: str) -> list[tuple[str, str | None, bool]]:
    """Fetch for saved provider 3, whose endpoint is `saved_api_base`, and return
    the (name, base_model, supports_image_generation) entries synced to it."""
    response = httpx.Response(
        200,
        json=_DEPLOYMENTS,
        request=httpx.Request("GET", "https://my-resource.openai.azure.com"),
    )
    with (
        patch("onyx.server.manage.llm.api._resolve_api_key", return_value="key"),
        patch("onyx.server.manage.llm.api.SSRFGuardClient") as client_cls,
        patch(
            "onyx.server.manage.llm.api.fetch_existing_llm_provider_by_id",
            return_value=MagicMock(id=3, api_base=saved_api_base),
        ),
        patch("onyx.server.manage.llm.api._sync_fetched_models") as sync,
    ):
        client_cls.return_value.__enter__.return_value.get.return_value = response
        get_azure_available_models(
            request=OpenAICompatibleModelsRequest(
                api_base="https://my-resource.openai.azure.com/",
                api_key="key",
                provider_id=3,
            ),
            _=cast(User, None),
            db_session=cast(Session, None),
        )
    return [
        (entry.name, entry.base_model, entry.supports_image_generation)
        for call in sync.call_args_list
        for entry in call.kwargs["models"]
    ]


def test_an_edit_refreshes_the_base_model_of_saved_deployments() -> None:
    entries = _synced_entries("https://my-resource.openai.azure.com")

    assert ("gpt-5-api-version-test", "gpt-5", False) in entries
    assert ("gpt-image-1", "gpt-image-1", True) in entries


def test_a_fetch_from_an_unsaved_endpoint_leaves_the_saved_rows_alone() -> None:
    assert _synced_entries("https://other-resource.openai.azure.com") == []
