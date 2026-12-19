import pytest

from onyx.llm.model_capabilities import model_needs_formatting_reenabled


@pytest.mark.parametrize(
    "model",
    [
        "gpt-5",
        "gpt-5.1",
        "o1",
        "o3",
        "openai/gpt-5",
        "openai/o1-preview",
        "openai/o3-mini",
        "gpt-5 preview",
        "provider o3",
        "prefix/o1/suffix",
        "prefix-gpt-5-suffix",
    ],
)
def test_reasoning_model_names_match_at_word_boundaries(model: str) -> None:
    assert model_needs_formatting_reenabled(model)


@pytest.mark.parametrize(
    "model",
    [
        "",
        "openai/gpt-6-luna",
        "gpt-3.5-turbo",
        "o2",
        "o4-mini",
        "anthropic/claude-3-5-sonnet-20241022",
        "GPT-5",
        "O3",
        "gpt-50",
        "o10",
        "o30",
        "somethingo3",
        "o3something",
    ],
)
def test_unrelated_models_and_partial_names_do_not_match(model: str) -> None:
    assert not model_needs_formatting_reenabled(model)
