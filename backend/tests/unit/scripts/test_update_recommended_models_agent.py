from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from scripts.update_recommended_models_agent import (
    CatalogModel,
    ProviderSection,
    RecommendedModel,
    RecommendedModelsFile,
    classify_failure,
    extract_failure_context,
    load_rules,
    validate_and_build,
)

RULES_PATH = (
    Path(__file__).resolve().parents[3]
    / "scripts"
    / "update_recommended_models_rules.json"
)

JOB = "provider-chat-test / provider-chat-test (vertex_ai, gemini-3.8-flash)"


def _log_line(text: str, job: str = JOB) -> str:
    return f"{job}\tUNKNOWN STEP\t2026-10-26T14:50:38.5144619Z {text}"


def _failed_attempt(error: str) -> list[str]:
    return [
        _log_line("FAILED [100%]"),
        _log_line("=" * 35 + " FAILURES " + "=" * 35),
        _log_line("_" * 20 + " test_nightly_provider_chat_workflow " + "_" * 20),
        _log_line("E   Failed: Nightly provider chat failures:"),
        _log_line(f"E   {error}"),
        _log_line("-" * 28 + " Captured stdout setup " + "-" * 29),
        _log_line("setup noise"),
    ]


def test_extract_failure_context_skips_teardown_tail() -> None:
    error = "provider=vertex_ai model=gemini-3.8-flash error=400 VALIDATION_ERROR"
    log = "\n".join(
        [
            "Failed jobs:",
            JOB,
            "",
            *_failed_attempt(error),
            *_failed_attempt(error),
            *[_log_line(f"teardown container log {i}") for i in range(5000)],
        ]
    )

    context = extract_failure_context(log)

    assert context.startswith(f"Failed jobs:\n{JOB}\n")
    assert f"[{JOB}]" in context
    assert context.count(error) == 1
    assert "teardown container log" not in context
    assert "setup noise" not in context


def test_extract_failure_context_keeps_tail_of_job_without_pytest_failure() -> None:
    error = "provider=vertex_ai model=gemini-3.8-flash error=400 VALIDATION_ERROR"
    setup_job = "provider-chat-test / provider-chat-test (anthropic, claude-opus-5-5)"
    log = "\n".join(
        [
            "Failed jobs:",
            JOB,
            setup_job,
            "",
            *_failed_attempt(error),
            *[_log_line(f"pull log {i}", job=setup_job) for i in range(500)],
            _log_line("Error: ANTHROPIC_API_KEY is not set", job=setup_job),
        ]
    )

    context = extract_failure_context(log)

    assert error in context
    assert f"[{setup_job}] (no pytest failure; last lines)" in context
    assert "Error: ANTHROPIC_API_KEY is not set" in context
    assert "pull log 0\n" not in context


def test_extract_failure_context_falls_back_to_tail() -> None:
    log = "\n".join(_log_line(f"build error {i}") for i in range(10))

    assert extract_failure_context(log, limit=40) == log[-40:]


def test_vertex_default_family_accepts_gemini_pro_and_argon() -> None:
    family = load_rules(RULES_PATH)["vertex_ai"].default_family

    def matches(model_id: str) -> bool:
        return family.matches(
            CatalogModel.from_json({"id": model_id, "name": model_id})
        )

    assert matches("google/gemini-4-argon")
    assert matches("google/gemini-3.1-pro-preview")
    assert not matches("google/gemini-4-argon-cyber-permissive")
    assert not matches("google/gemini-3.8-flash")


def test_classify_failure_reruns_transient_errors() -> None:
    log = "\n".join(
        [
            _log_line(
                "E   provider=vertex_ai model=gemini-4-carbon error=AssertionError: "
                'Provider test endpoint failed: 400 {"error_code":"VALIDATION_ERROR",'
                '"detail":"Request timed out"}'
            ),
            _log_line(
                "E   provider=openrouter model=moonshotai/kimi-k3.1-pro error=Failed: "
                "stream_error=The model provider could not complete this request"
            ),
        ]
    )

    assert classify_failure(log) == "rerun"


@pytest.mark.parametrize(
    "error",
    [
        '404 {"error":{"code":"model_not_found"}}',
        "400 The model `gpt-6.3-astra` does not exist or you do not have access to it.",
        "400 The model gpt-6.3-astra has been deprecated.",
    ],
)
def test_classify_failure_repairs_rejected_model(error: str) -> None:
    log = _log_line(
        f"E   provider=openai model=gpt-6.3-astra error=AssertionError: {error}"
    )

    assert classify_failure(log) == "repair"


def test_classify_failure_reruns_unsupported_request_option() -> None:
    log = _log_line(
        "E   provider=openai model=gpt-6.3-astra error=AssertionError: 400 "
        "temperature is not supported with this model. The reasoning_effort "
        "parameter is deprecated."
    )

    assert classify_failure(log) == "rerun"


def _created(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())


CATALOG = [
    CatalogModel.from_json(
        {
            "id": model_id,
            "name": model_id,
            "created": _created(day),
            "architecture": {"output_modalities": ["text"]},
        }
    )
    for model_id, day in [
        ("openai/gpt-5.5", "2026-04-24"),
        ("openai/gpt-6-luna", "2026-09-22"),
        ("openai/gpt-6.1-terra", "2026-10-26"),
        ("openai/gpt-6.2-sol", "2026-11-17"),
        ("openai/gpt-6.3-astra", "2026-12-11"),
        ("anthropic/claude-opus-5.5", "2026-11-01"),
        ("google/gemini-3.8-flash", "2026-09-02"),
        ("google/gemini-4-argon", "2026-10-13"),
        ("google/gemini-4-neon", "2026-11-18"),
        ("z-ai/glm-5.4", "2026-11-01"),
        ("moonshotai/kimi-k3", "2026-07-16"),
        ("moonshotai/kimi-k3.1-pro", "2026-10-23"),
    ]
]

PREVIOUS = RecommendedModelsFile(
    version="1.40",
    updated_at="2026-12-14T00:00:00Z",
    providers={
        "openai": ProviderSection(
            default_model="gpt-6.2-sol",
            additional_visible_models=[
                RecommendedModel(name=name)
                for name in [
                    "gpt-6.2-sol",
                    "gpt-6.3-astra",
                    "gpt-6.1-terra",
                    "gpt-6-luna",
                ]
            ],
        ),
        "anthropic": ProviderSection(
            default_model="claude-opus-5-5",
            additional_visible_models=[RecommendedModel(name="claude-opus-5-5")],
        ),
        "vertex_ai": ProviderSection(
            default_model="gemini-4-argon",
            additional_visible_models=[
                RecommendedModel(name="gemini-4-argon"),
                RecommendedModel(name="gemini-4-neon"),
            ],
        ),
        "openrouter": ProviderSection(
            default_model="z-ai/glm-5.4",
            additional_visible_models=[
                RecommendedModel(name="z-ai/glm-5.4"),
                RecommendedModel(name="moonshotai/kimi-k3.1-pro"),
            ],
        ),
    },
)


def _section(default: str, names: list[str]) -> dict[str, Any]:
    return {
        "default_model": default,
        "additional_visible_models": [
            {"name": name, "display_name": None} for name in names
        ],
        "rationale": "checked vendor docs",
    }


def _agent_output(**overrides: dict[str, Any]) -> dict[str, Any]:
    providers = {
        name: _section(
            section.default_model, [m.name for m in section.additional_visible_models]
        )
        for name, section in PREVIOUS.providers.items()
    }
    providers.update(overrides)
    return {"providers": providers, "summary": "summary"}


def _build(
    agent_output: dict[str, Any],
    previous: RecommendedModelsFile = PREVIOUS,
) -> RecommendedModelsFile:
    recommendations, _, _ = validate_and_build(
        agent_output, previous, PREVIOUS, CATALOG, RULES_PATH, date(2026, 12, 21)
    )
    return recommendations


def test_unchanged_picks_keep_the_version() -> None:
    assert _build(_agent_output()) is PREVIOUS


def test_rejects_an_older_generation() -> None:
    output = _agent_output(
        openai=_section("gpt-6.2-sol", ["gpt-6.2-sol", "gpt-6-luna", "gpt-5.5"]),
        vertex_ai=_section("gemini-4-argon", ["gemini-4-argon", "gemini-3.8-flash"]),
        openrouter=_section("z-ai/glm-5.4", ["z-ai/glm-5.4", "moonshotai/kimi-k3"]),
    )

    with pytest.raises(ValueError) as exc_info:
        _build(output)

    message = str(exc_info.value)
    assert "openai: 'gpt-5.5' (released 2026-04-24) is older" in message
    assert "vertex_ai: 'gemini-3.8-flash' (released 2026-09-02) is older" in message
    assert "openrouter: 'moonshotai/kimi-k3' (released 2026-07-16) is older" in message


def test_rejects_another_vendors_model() -> None:
    output = _agent_output(
        openai=_section("gpt-6.2-sol", ["gpt-6.2-sol", "claude-opus-5-5"])
    )

    with pytest.raises(ValueError, match="'claude-opus-5-5' is a anthropic model"):
        _build(output)


def test_accepts_a_newer_lineup() -> None:
    recommendations = _build(
        _agent_output(
            openai=_section("gpt-6.2-sol", ["gpt-6.3-astra", "gpt-6.1-terra"])
        )
    )

    openai = recommendations.providers["openai"]
    assert recommendations.version == "1.41"
    assert [m.name for m in openai.additional_visible_models] == [
        "gpt-6.2-sol",
        "gpt-6.3-astra",
        "gpt-6.1-terra",
    ]


def test_repair_can_restore_a_published_model() -> None:
    failed_draft = RecommendedModelsFile(
        version="1.41",
        updated_at="2026-12-21T00:00:00Z",
        providers={
            **PREVIOUS.providers,
            "openai": ProviderSection(
                default_model="gpt-6.2-sol",
                additional_visible_models=[
                    RecommendedModel(name="gpt-6.2-sol"),
                    RecommendedModel(name="gpt-6.3-astra"),
                ],
            ),
        },
    )

    recommendations = _build(
        _agent_output(openai=_section("gpt-6.2-sol", ["gpt-6.2-sol", "gpt-6-luna"])),
        previous=failed_draft,
    )

    assert [
        m.name for m in recommendations.providers["openai"].additional_visible_models
    ] == ["gpt-6.2-sol", "gpt-6-luna"]


def test_rejects_an_openrouter_vendor_outside_the_rules() -> None:
    output = _agent_output(
        openrouter=_section(
            "z-ai/glm-5.4", ["z-ai/glm-5.4", "anthropic/claude-opus-5.5"]
        )
    )

    with pytest.raises(
        ValueError, match="'anthropic/claude-opus-5.5' is a anthropic model"
    ):
        _build(output)
