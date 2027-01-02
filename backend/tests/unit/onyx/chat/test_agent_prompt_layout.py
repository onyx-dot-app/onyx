"""Each agent path sends its instructions in the system messages, first, and
all other text in later messages: Qwen's chat template on vLLM refuses a
system message after a user message."""

from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any, cast

import pytest

from onyx.agents.compaction import working_messages
from onyx.agents.models import (
    AgentState,
    AgentStep,
    CompactionCheckpoint,
    InputMessageMetadata,
    InputSource,
    StepInput,
)
from onyx.chat.agent import ChatFeature
from onyx.chat.agent_mentions import expand_mention_answers, other_agent_label
from onyx.chat.delegation import _definition, mention_definition
from onyx.db.models import Persona
from onyx.file_store.models import ExtractedContextFiles
from onyx.llm.interfaces import LLMConfig
from onyx.llm.model_request import ChatCompletionMessage
from onyx.llm.models import (
    AssistantMessage,
    Message,
    TextContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from onyx.llm.multi_llm import prepare_request_messages
from onyx.prompts.chat_prompts import (
    MENTION_RESULT_NOTE,
    MENTIONED_AGENT_ROLE,
    OTHER_AGENT_ANSWER_LABEL,
    SUBAGENT_ROLE,
    SUBAGENT_SPAWN_LINE,
)
from onyx.prompts.connector_tools import CONNECTED_FOR_AGENT_NOTICE
from onyx.tools.constants import ASK_MENTIONED_AGENT_TOOL_NAME
from onyx.tools.tool_implementations.subagents.models import MentionAnswerDetails
from onyx.tools.tool_implementations.subagents.subagent_tools import AgentType
from tests.unit.onyx.agents.fakes import EchoTool, ScriptedLLM

QWEN = LLMConfig(
    model_provider="openai_compatible",
    model_name="Qwen/Qwen3.8-Flash-Next-FP8",
    temperature=0,
    max_input_tokens=100_000,
)
AGENT_RULES = "Answer in two sentences."
# The typed subagent's sentence: right only when the parent reads the answer.
PARENT_READS = "Your parent agent reads your answer"


def _persona() -> Persona:
    return cast(
        Persona,
        cast(Any, SimpleNamespace(id=3, name="Reviewer", description="Reviews.")),
    )


def _feature(**kwargs: Any) -> ChatFeature:
    return ChatFeature(
        messages=[],
        tools=[EchoTool()],
        base_system_prompt="Base instructions.",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=None,
        user_memory_context=None,
        llm=ScriptedLLM([]),
        **kwargs,
    )


def _root(**kwargs: Any) -> ChatFeature:
    return _feature(
        custom_agent_prompt=None,
        create_subagent=lambda: pytest.fail("No agent starts"),
        agent_types=[
            AgentType(
                definition=_definition(_persona()),
                create_agent=lambda: pytest.fail("No agent starts"),
            )
        ],
        **kwargs,
    )


def _provider_messages(
    feature: ChatFeature,
    *,
    history: Sequence[Message] = (),
    inputs: Sequence[Message] = (),
    steps: Sequence[Message] = (),
) -> list[ChatCompletionMessage]:
    agent = feature.agent(AgentState())
    prepared = feature._prepare_step(
        StepInput(
            history=tuple(history),
            input_messages=tuple(inputs),
            messages=tuple(steps),
            step=AgentStep(index=len(steps), limit=5),
        )
    )
    request = prepared.generation_request(
        [*history, *inputs, *steps], tools=[tool.definition for tool in agent.tools]
    )
    messages, _ = prepare_request_messages(request, QWEN)
    assert [message.role == "system" for message in messages] == [True] + [False] * (
        len(messages) - 1
    )
    return messages


def _scripted_turn() -> tuple[ToolCall, list[Message]]:
    call = ToolCall(
        id="onyx_mention_0", name=ASK_MENTIONED_AGENT_TOOL_NAME, arguments={}
    )
    return call, [
        AssistantMessage(id="r:0", content=[call]),
        ToolResultMessage(
            id="result",
            tool_call_id=call.id,
            tool_name=ASK_MENTIONED_AGENT_TOOL_NAME,
            content="Looks fine.",
            details=MentionAnswerDetails(
                agent_name="Reviewer", connect_apps=["Orders"]
            ),
        ),
    ]


def _text(messages: Sequence[ChatCompletionMessage]) -> str:
    return "\n".join(str(message.content) for message in messages)


def test_root_with_callable_agents() -> None:
    first = _provider_messages(_root(), inputs=[UserMessage(content="Question")])
    assert "# Working With Agents" in str(first[0].content)
    assert "- agent:3:" in _text(first[1:])
    # The instructions are the cached prefix: a later turn keeps them.
    later = _provider_messages(
        _root(),
        history=[
            UserMessage(content="Question"),
            AssistantMessage(content=[TextContent(text="Answer")]),
        ],
        inputs=[UserMessage(content="Follow-up")],
    )
    assert later[0] == first[0]


def test_root_after_named_answers() -> None:
    call, steps = _scripted_turn()
    messages = _provider_messages(
        _root(mention_calls=[call]),
        inputs=[UserMessage(id="q", content="@Reviewer check this")],
        steps=steps,
    )
    assert MENTION_RESULT_NOTE.format(name="Reviewer") in _text(messages[1:])
    assert "Orders" in _text(messages[1:])


@pytest.mark.parametrize("resumed", [False, True])
def test_called_child(resumed: bool) -> None:
    """Resumed: after an approval and a connect card of the child."""
    call = ToolCall(id="echo-1", name="echo", arguments={"text": "x"})
    steps: list[Message] = (
        [
            AssistantMessage(content=[call]),
            ToolResultMessage(tool_call_id=call.id, tool_name="echo", content="x"),
            UserMessage(
                content=CONNECTED_FOR_AGENT_NOTICE.format(name="Orders", agent="B"),
                metadata=InputMessageMetadata(source=InputSource.CONNECTION),
            ),
        ]
        if resumed
        else []
    )
    messages = _provider_messages(
        _feature(
            custom_agent_prompt=AGENT_RULES,
            definition=_definition(_persona()),
            is_subagent=True,
        ),
        inputs=[UserMessage(content="Task")],
        steps=steps,
    )
    system = str(messages[0].content)
    # General to specific: role, the agent's own instructions, its job.
    assert (
        system.index(SUBAGENT_ROLE)
        < system.index(AGENT_RULES)
        < system.index(PARENT_READS)
        < system.index(SUBAGENT_SPAWN_LINE)
    )


def test_named_child_keeps_the_format_rules_for_the_user() -> None:
    messages = _provider_messages(
        _feature(
            custom_agent_prompt=AGENT_RULES,
            definition=mention_definition(_persona()),
            is_subagent=True,
        ),
        history=[
            UserMessage(content="Write a poem"),
            other_agent_label("label", "Poet", len),
            AssistantMessage(id="poem", content=[TextContent(text="A poem.")]),
        ],
        inputs=[UserMessage(content="@Reviewer check the poem")],
    )
    system = str(messages[0].content)
    assert (
        system.index(MENTIONED_AGENT_ROLE)
        < system.index(AGENT_RULES)
        < system.index(SUBAGENT_SPAWN_LINE)
    )
    # The user reads its answer, so no rule lifts the format rules.
    assert PARENT_READS not in system
    assert OTHER_AGENT_ANSWER_LABEL.format(name="Poet") in _text(messages[1:])


def test_chat_after_compaction_with_named_answers() -> None:
    _, saved = _scripted_turn()
    answers, rest = expand_mention_answers(
        [*saved, AssistantMessage(id="r:1", content=[TextContent(text="Done.")])],
        response_id=9,
        turn_agent_id=1,
        names={3: "Reviewer"},
        token_counter=len,
    )
    history: list[Message] = [
        UserMessage(id="q1", content="@Reviewer check this"),
        *answers,
        *rest,
        UserMessage(id="q2", content="Earlier follow-up"),
        AssistantMessage(id="a2", content=[TextContent(text="Answer.")]),
    ]
    checkpoint = CompactionCheckpoint(
        summary="The user asked Reviewer for a check.",
        covered_through_message_id="result",
    )
    messages = _provider_messages(
        _feature(
            custom_agent_prompt=AGENT_RULES,
            create_subagent=lambda: pytest.fail("No agent starts"),
        ),
        history=working_messages(history, checkpoint),
        inputs=[UserMessage(content="Next question")],
    )
    assert AGENT_RULES in str(messages[0].content)
    assert "The user asked Reviewer for a check." in _text(messages[1:])
    assert "Earlier follow-up" in _text(messages[1:])
