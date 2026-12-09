from unittest.mock import MagicMock

from onyx.llm.constants import LlmProviderNames
from onyx.llm.well_known_providers.constants import AZURE_AI_PROVIDER_NAME
from onyx.server.manage.llm.api import fetch_custom_provider_names


def test_custom_provider_picker_leaves_azure_to_the_azure_form() -> None:
    """The Azure form adds Azure OpenAI and Azure AI Foundry deployments, so
    the custom picker offers neither azure nor azure_ai."""
    values = {option.value for option in fetch_custom_provider_names(MagicMock())}

    assert AZURE_AI_PROVIDER_NAME not in values
    assert LlmProviderNames.AZURE not in values
    assert "groq" in values
