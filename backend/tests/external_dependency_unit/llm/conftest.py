import os

import pytest

from onyx.llm.multi_llm import LitellmLLM
from onyx.llm.well_known_providers.constants import AZURE_AI_PROVIDER_NAME
from tests.utils.secret_names import TestSecret

# The Claude deployment on the test Azure AI Foundry resource.
AZURE_AI_CLAUDE_MODEL_ENV = "AZURE_AI_CLAUDE_MODEL"
DEFAULT_AZURE_AI_CLAUDE_MODEL = "claude-haiku-5-5"


@pytest.fixture
def azure_ai_claude_llm(test_secrets: dict[TestSecret, str]) -> LitellmLLM:
    """Claude on Azure AI Foundry. Tests that use it carry the
    AZURE_AI_CLAUDE_API_KEY and AZURE_AI_CLAUDE_API_BASE secrets marker."""
    return LitellmLLM(
        api_key=test_secrets[TestSecret.AZURE_AI_CLAUDE_API_KEY],
        api_base=test_secrets[TestSecret.AZURE_AI_CLAUDE_API_BASE],
        model_provider=AZURE_AI_PROVIDER_NAME,
        model_name=os.environ.get(
            AZURE_AI_CLAUDE_MODEL_ENV, DEFAULT_AZURE_AI_CLAUDE_MODEL
        ),
        max_input_tokens=200_000,
        supports_reasoning=True,
    )
