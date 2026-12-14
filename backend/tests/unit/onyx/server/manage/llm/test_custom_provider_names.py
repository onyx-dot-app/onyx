from unittest.mock import MagicMock

from onyx.llm.constants import LlmProviderNames
from onyx.llm.well_known_providers.constants import AZURE_AI_PROVIDER_NAME
from onyx.server.manage.llm.api import (
    fetch_catalog_capabilities,
    fetch_custom_provider_names,
)


def test_custom_provider_picker_leaves_azure_to_the_azure_form() -> None:
    """The Azure form adds Azure OpenAI and Azure AI Foundry deployments, so
    the custom picker offers neither azure nor azure_ai."""
    values = {option.value for option in fetch_custom_provider_names(MagicMock())}

    assert AZURE_AI_PROVIDER_NAME not in values
    assert LlmProviderNames.AZURE not in values
    assert "groq" in values


def test_catalog_capabilities_reports_known_and_unknown_models() -> None:
    """The custom provider form reads which typed model names the catalog
    owns, and the catalog's image input value for them."""
    results = fetch_catalog_capabilities(
        provider_type=LlmProviderNames.ANTHROPIC,
        model_names=["claude-sonnet-4-5", "my-private-finetune"],
        _=MagicMock(),
    )

    assert [result.model_dump() for result in results] == [
        {
            "model_name": "claude-sonnet-4-5",
            "capabilities_from_catalog": True,
            "supports_image_input": True,
        },
        {
            "model_name": "my-private-finetune",
            "capabilities_from_catalog": False,
            "supports_image_input": None,
        },
    ]
