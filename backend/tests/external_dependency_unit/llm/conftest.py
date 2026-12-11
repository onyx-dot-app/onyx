import os
from urllib.parse import urlsplit

import pytest

from onyx.llm.constants import LlmProviderNames
from onyx.llm.factory import get_llm
from onyx.llm.multi_llm import LitellmLLM
from tests.utils.secret_names import TestSecret

# The Claude deployment on the test Azure AI Foundry resource.
AZURE_CLAUDE_MODEL_ENV = "AZURE_CLAUDE_MODEL"
DEFAULT_AZURE_CLAUDE_MODEL = "claude-haiku-5-5"


@pytest.fixture
def azure_claude_llm(test_secrets: dict[TestSecret, str]) -> LitellmLLM:
    """A Claude deployment on an Azure provider, saved the way the Azure form
    saves a Foundry URL: the resource origin, api_version v1, and the
    deployment name as the model. Tests that use it carry the
    AZURE_AI_CLAUDE_API_KEY and AZURE_AI_CLAUDE_API_BASE secrets marker."""
    foundry_url = urlsplit(test_secrets[TestSecret.AZURE_AI_CLAUDE_API_BASE])
    return get_llm(
        provider=LlmProviderNames.AZURE,
        model=os.environ.get(AZURE_CLAUDE_MODEL_ENV, DEFAULT_AZURE_CLAUDE_MODEL),
        deployment_name=None,
        api_key=test_secrets[TestSecret.AZURE_AI_CLAUDE_API_KEY],
        api_base=f"{foundry_url.scheme}://{foundry_url.netloc}",
        api_version="v1",
        max_input_tokens=200_000,
        supports_reasoning=True,
    )
