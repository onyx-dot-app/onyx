from typing import cast
from unittest.mock import MagicMock, patch

from sqlalchemy.orm import Session

from onyx.db.models import User
from onyx.server.manage.llm.api import get_provider_contextual_cost


def _provider(
    provider_id: int, provider: str, model: str, api_key: str | None
) -> MagicMock:
    row = MagicMock()
    row.id = provider_id
    row.name = f"{provider}-{provider_id}"
    row.provider = provider
    row.deployment_name = None
    row.api_base = "https://my-resource.services.ai.azure.com"
    row.api_version = "v1"
    row.custom_config = {"AZURE_AD_TOKEN": "token"} if api_key is None else None
    stored_key = MagicMock()
    stored_key.get_value.return_value = api_key
    row.api_key = None if api_key is None else stored_key
    model_configuration = MagicMock()
    model_configuration.name = model
    model_configuration.base_model = None
    row.model_configurations = [model_configuration]
    return row


def test_a_model_get_llm_refuses_is_left_out_of_the_listing() -> None:
    """An Azure Claude deployment with only an Azure AD token cannot be
    served, so it is skipped; the other providers' models are still priced."""
    providers = [
        _provider(1, "azure", "claude-haiku-5-5", None),
        _provider(2, "openai", "gpt-6-luna", "sk-test"),
    ]
    with (
        patch(
            "onyx.server.manage.llm.api.fetch_existing_llm_providers",
            return_value=providers,
        ),
        patch(
            "onyx.server.manage.llm.api.LLMProviderView.from_model",
            return_value=MagicMock(model_configurations=[]),
        ),
        patch("onyx.server.manage.llm.api.get_llm_contextual_cost", return_value=1.5),
    ):
        costs = get_provider_contextual_cost(
            _=cast(User, None), db_session=cast(Session, None)
        )

    assert [(c.model_name, c.cost) for c in costs] == [("gpt-6-luna", 1.5)]
