from unittest.mock import MagicMock, patch

import pytest

from onyx import setup
from onyx.configs.model_configs import DEFAULT_OPENAI_MODEL


@pytest.mark.parametrize(
    "configured, expected",
    [
        ("gpt-5-mini", DEFAULT_OPENAI_MODEL),
        ("gpt-6-sol", "gpt-6-sol"),
        (None, DEFAULT_OPENAI_MODEL),
    ],
)
def test_setup_seeds_a_default_that_openai_serves(
    configured: str | None, expected: str
) -> None:
    """A retired GEN_AI_MODEL_VERSION must not stop the startup: the default
    has to be one of the seeded models."""
    with (
        patch.object(setup, "create_initial_public_credential"),
        patch.object(setup, "create_initial_default_connector"),
        patch.object(setup, "associate_default_cc_pair"),
        patch.object(setup, "GEN_AI_API_KEY", "test-key"),
        patch.object(setup, "GEN_AI_MODEL_VERSION", configured),
        patch.object(setup, "fetch_role_model", return_value=None),
        patch.object(setup, "fetch_existing_llm_provider", return_value=None),
        patch.object(setup, "upsert_llm_provider") as upsert,
        patch.object(setup, "set_role_model") as set_default,
    ):
        setup.setup_postgres(MagicMock())

    seeded = upsert.call_args.kwargs["llm_provider_upsert_request"]
    default = set_default.call_args.kwargs["model_name"]
    assert default == expected
    assert default in {model.name for model in seeded.model_configurations}
