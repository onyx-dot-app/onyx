"""Live listing of the test Azure AI Foundry resource's deployments."""

from typing import cast
from urllib.parse import urlsplit

import pytest
from sqlalchemy.orm import Session

from onyx.db.models import User
from onyx.server.manage.llm.api import get_azure_available_models
from onyx.server.manage.llm.models import OpenAICompatibleModelsRequest
from tests.utils.secret_names import TestSecret


@pytest.mark.secrets(
    TestSecret.AZURE_AI_CLAUDE_API_KEY, TestSecret.AZURE_AI_CLAUDE_API_BASE
)
def test_azure_lists_chat_deployments(test_secrets: dict[TestSecret, str]) -> None:
    foundry_url = urlsplit(test_secrets[TestSecret.AZURE_AI_CLAUDE_API_BASE])
    models = get_azure_available_models(
        request=OpenAICompatibleModelsRequest(
            api_base=f"{foundry_url.scheme}://{foundry_url.netloc}",
            api_key=test_secrets[TestSecret.AZURE_AI_CLAUDE_API_KEY],
            provider_id=None,
        ),
        _=cast(User, None),
        db_session=cast(Session, None),
    )
    chat = {m.name: m.base_model for m in models if not m.supports_image_generation}
    image = {m.name for m in models if m.supports_image_generation}
    print(f"azure deployments: chat={sorted(chat)} image={sorted(image)}")

    assert chat["gpt-5-api-version-test"] == "gpt-5"
    assert {"gpt-6-luna", "claude-opus-5-5", "claude-haiku-5-5"} <= chat.keys()
    assert image == {"gpt-image-2"}
