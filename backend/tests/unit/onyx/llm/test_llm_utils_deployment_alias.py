"""Unit tests for `onyx.llm.utils` helpers that must consider a custom
provider's deployment alias, not just the stored model name, when resolving
model identity (e.g. Azure AI Foundry, where the alias is the string
actually sent to LiteLLM).
"""

from unittest.mock import MagicMock, patch

from onyx.db.enums import LLMModelFlowType
from onyx.llm.model_capabilities import model_needs_formatting_reenabled
from onyx.llm.utils import model_supports_image_input


def test_model_supports_image_input_via_deployment_alias() -> None:
    """The model row's own name is opaque; only the deployment alias reveals
    a real vision-capable model. This is what the live chat path
    (llm_step.py, llm_loop.py) checks before dropping images from history."""
    assert (
        model_supports_image_input(
            "friendly-deploy-8", "azure", deployment_name="gpt-5.1"
        )
        is True
    )


def test_model_supports_image_input_false_without_alias() -> None:
    """Without the alias, an opaque name correctly resolves to no vision
    support rather than silently guessing."""
    assert model_supports_image_input("friendly-deploy-8", "azure") is False


def test_model_supports_image_input_reads_the_foundry_catalog_for_claude_on_azure() -> (
    None
):
    """An azure row serves a Claude deployment as anthropic, whose catalog
    knows this model's vision support."""
    assert model_supports_image_input("claude-opus-4-1", "azure") is True


def test_model_supports_image_input_reads_the_saved_model_by_id() -> None:
    """A client reports the provider that serves the model (anthropic for a
    Claude deployment on an azure row), so the saved model is found by id."""
    saved = MagicMock()
    saved.llm_model_flow_types = [LLMModelFlowType.CHAT, LLMModelFlowType.VISION]
    with (
        patch("onyx.llm.utils.get_session_with_current_tenant"),
        patch(
            "onyx.llm.utils.fetch_model_configuration_by_id", return_value=saved
        ) as fetch,
    ):
        assert model_supports_image_input(
            "team-deployment", "anthropic", None, model_configuration_id=7
        )
    assert fetch.call_args.args[1] == 7


def test_model_needs_formatting_reenabled_via_deployment_alias() -> None:
    """Same identity gap: the reasoning-model markdown-formatting fix must
    also fire when the real model name lives only in the deployment alias."""
    assert (
        model_needs_formatting_reenabled("friendly-deploy-9", deployment_name="gpt-5.1")
        is True
    )


def test_model_needs_formatting_reenabled_false_without_alias() -> None:
    assert model_needs_formatting_reenabled("friendly-deploy-9") is False
