from unittest.mock import patch

import pytest

from onyx.agents.runtime import Agent
from onyx.chat.models import PromptMetadata
from onyx.chat.prompt_utils import prepare_prompt
from onyx.db.seeding import environment
from onyx.db.seeding.mock_llm import DemoLLM
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import GenerationRequest, TextDeltaEvent, UserMessage
from onyx.tracing.flows import LLMFlow


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> DemoLLM:
    monkeypatch.setattr(environment, "LOCAL_SEEDING", True)
    return DemoLLM("## Release notes\n\n• Ready for review. ✅")


def test_demo_can_run_an_agent_without_a_provider(model: DemoLLM) -> None:
    request = GenerationRequest(messages=[UserMessage(content="Review the release.")])
    context = GenerationContext(flow=LLMFlow.CHAT_RESPONSE)
    with (
        patch("socket.socket.connect", side_effect=AssertionError("Network request")),
        patch("litellm.completion", side_effect=AssertionError("Provider request")),
    ):
        agent = Agent(model, generation_context=context)
        run = agent.start(messages=request.messages, background=False, max_steps=1)
        result = run.result()
        response = model.invoke(request, context)
        events = list(model.stream(request, context))
    assert result.steps == 1
    assert (
        result.output.text
        == response.text
        == "## Release notes\n\n• Ready for review. ✅"
    )
    assert result.output.stop_reason == "stop"
    assert not result.output.tool_calls
    assert events[0].type == "start" and events[-1].type == "done"
    assert len(events) > 3
    assert all(isinstance(event, TextDeltaEvent) for event in events[1:-1])


def test_cancellation_stops_the_stream(model: DemoLLM) -> None:
    signal = CancellationSignal()
    events = model.stream(GenerationRequest(), GenerationContext(cancellation=signal))
    assert next(events).type == "start"
    assert next(events).type == "text_delta"
    signal.cancel()
    with pytest.raises(AgentCancelled):
        next(events)


def test_non_local_demos_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(environment, "LOCAL_SEEDING", False)
    with pytest.raises(ValueError, match="local"):
        DemoLLM("An answer")


@pytest.mark.parametrize(
    ("keyword", "expected"),
    [
        ("TABLE", "| Area |"),
        ("Code", "```python"),
        ("long list", "25. Verify"),
        ("Markdown", "## Release notes"),
        ("hello", "local mock response"),
    ],
)
def test_prompt_samples_do_not_echo_arbitrary_input(
    keyword: str, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(environment, "LOCAL_SEEDING", True)
    response = DemoLLM().invoke(
        GenerationRequest(messages=[UserMessage(content=f"Show {keyword} <example>")])
    )
    assert expected in response.text
    assert "<example>" not in response.text
    assert not response.tool_calls


@pytest.mark.parametrize("formatted", [False, True])
def test_demo_uses_latest_user_query_before_reminder(
    monkeypatch: pytest.MonkeyPatch, formatted: bool
) -> None:
    monkeypatch.setattr(environment, "LOCAL_SEEDING", True)
    model = DemoLLM()
    messages = prepare_prompt(
        [UserMessage(content="Show code"), UserMessage(content="Show a table")],
        system_prompt=None,
        custom_agent_prompt=None,
        reminder_message=UserMessage(
            content="Respond with Markdown", metadata=PromptMetadata(is_reminder=True)
        ),
        context_files=None,
        token_counter=len,
        search_passage_cache={},
        llm_config=model.config if formatted else None,
    )
    response = model.invoke(GenerationRequest(messages=messages))
    assert "| Area |" in response.text
