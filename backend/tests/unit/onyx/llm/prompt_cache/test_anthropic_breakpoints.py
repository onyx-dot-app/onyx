from copy import deepcopy
from itertools import product
from typing import Any

import pytest

from onyx.llm.interfaces import LLMConfig
from onyx.llm.model_request import (
    AssistantMessage,
    ChatCompletionMessage,
    SystemMessage,
    ToolMessage,
    UserMessage,
)
from onyx.llm.models import ImageContentPart, ImageUrlDetail, TextContentPart
from onyx.llm.prompt_cache.processor import process_with_prompt_cache
from onyx.llm.prompt_cache.providers import anthropic

_IMAGE = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aJ1cAAAAASUVORK5CYII="
)


def _prepare(
    prefix: list[ChatCompletionMessage],
    suffix: list[ChatCompletionMessage] | None = None,
    tool_markers: int = 0,
) -> list[ChatCompletionMessage]:
    prepared = process_with_prompt_cache(
        LLMConfig(
            model_provider="anthropic",
            model_name="claude-haiku-4-5",
            temperature=0,
            max_input_tokens=200_000,
        ),
        prefix,
        suffix or [],
        tool_markers=tool_markers,
    )
    return prepared


@pytest.mark.parametrize("image_last", [False, True])
def test_multimodal_breakpoint_survives_anthropic_serialization(
    image_last: bool,
) -> None:
    from litellm.llms.anthropic.chat.transformation import AnthropicConfig

    content: list[TextContentPart | ImageContentPart] = [
        TextContentPart(text="Describe this image"),
        ImageContentPart(image_url=ImageUrlDetail(url=_IMAGE)),
    ]
    if not image_last:
        content.reverse()
    prefix: list[ChatCompletionMessage] = [UserMessage(content=content)]
    original = deepcopy(prefix)
    prepared = _prepare(prefix)
    body: dict[str, Any] = AnthropicConfig().transform_request(
        model="claude-haiku-4-5",
        messages=[message.model_dump(exclude_none=True) for message in prepared],
        optional_params={"max_tokens": 32},
        litellm_params={},
        headers={},
    )
    blocks = body["messages"][0]["content"]
    assert blocks[-1]["cache_control"] == {"type": "ephemeral"}
    assert blocks[0].get("cache_control") is None
    assert blocks[-1]["type"] == ("image" if image_last else "text")
    assert prefix == original


def test_shared_context_has_identical_breakpoint_for_different_questions() -> None:
    context = [
        SystemMessage(content="System instructions"),
        UserMessage(content="Shared project documents"),
    ]
    first = _prepare([*context, UserMessage(content="First question")])
    second = _prepare([*context, UserMessage(content="Different question")])
    assert first[:2] == second[:2]
    assert first[1].cache_control == {"type": "ephemeral"}
    assert first[-1].cache_control == {"type": "ephemeral"}
    assert second[-1].cache_control == {"type": "ephemeral"}
    assert all(message.cache_control is None for message in context)


def test_tool_round_keeps_context_question_and_tail_breakpoints() -> None:
    prefix: list[ChatCompletionMessage] = [
        SystemMessage(content="System instructions"),
        UserMessage(content="Shared project documents"),
        UserMessage(content="Question"),
        AssistantMessage(content="Checking a tool"),
        ToolMessage(content="Tool result", tool_call_id="call_1"),
    ]
    prepared = _prepare(prefix)
    assert [
        index for index, message in enumerate(prepared) if message.cache_control
    ] == [0, 1, 2, 4]
    assert all(message.cache_control is None for message in prefix)


def _tool_steps(count: int) -> list[ChatCompletionMessage]:
    return [
        message
        for index in range(count)
        for message in (
            AssistantMessage(content=f"Step {index}"),
            ToolMessage(content="Tool result", tool_call_id=f"call_{index}"),
        )
    ]


@pytest.mark.parametrize("reminder", [None, "opening", "mid-turn", "request-only"])
def test_new_turn_marks_the_end_of_the_previous_turns_first_request(
    reminder: str | None,
) -> None:
    """After a long tool loop, only a marker there reads that request's entry."""
    message = UserMessage(content="Skills changed")
    opening: list[ChatCompletionMessage] = [message] if reminder == "opening" else []
    middle: list[ChatCompletionMessage] = [message] if reminder == "mid-turn" else []
    suffix: list[ChatCompletionMessage] = (
        [message] if reminder == "request-only" else []
    )
    first: list[ChatCompletionMessage] = [
        SystemMessage(content="System instructions"),
        UserMessage(content="First question"),
        *opening,
    ]
    second: list[ChatCompletionMessage] = [
        *first,
        *_tool_steps(12),
        *middle,
        *_tool_steps(1),
        AssistantMessage(content="Answer"),
        UserMessage(content="Second question"),
        *opening,
    ]
    ephemeral = {"type": "ephemeral"}
    assert _prepare(first, suffix)[len(first) - 1].cache_control == ephemeral
    prepared = _prepare(second, suffix)
    assert prepared[len(first) - 1].cache_control == ephemeral
    assert prepared[len(second) - 1].cache_control == ephemeral
    assert sum(item.cache_control is not None for item in prepared) == 4
    assert prepared[len(second) :] == suffix


def test_a_top_level_marker_of_the_operator_takes_one_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix: list[ChatCompletionMessage] = [
        SystemMessage(content="System instructions"),
        UserMessage(content="First question"),
        AssistantMessage(content="Answer"),
        UserMessage(content="Second question"),
    ]
    monkeypatch.setattr(anthropic, "_MAX_BREAKPOINTS", 3)
    prepared = _prepare(prefix)
    assert [m.cache_control is not None for m in prepared] == [True, False, True, True]


_MARKERS: list[dict[str, Any] | None] = [
    None,
    {"type": "ephemeral"},
    {"type": "ephemeral", "ttl": "1h"},
]


@pytest.mark.parametrize("tool_markers", range(5))
def test_caller_and_added_markers_keep_the_limit_and_the_ttl_order(
    tool_markers: int,
) -> None:
    for markers in product(_MARKERS, repeat=6):
        caller = [marker for marker in markers if marker]
        ttls = [str(marker.get("ttl", "5m")) for marker in caller]
        if len(caller) + tool_markers > 4 or ttls != sorted(ttls):
            continue
        messages: list[ChatCompletionMessage] = [
            SystemMessage(content="Instructions", cache_control=markers[0]),
            UserMessage(content="First question", cache_control=markers[1]),
            AssistantMessage(content="Answer", cache_control=markers[2]),
            UserMessage(content="Second question", cache_control=markers[3]),
            AssistantMessage(content="Answer", cache_control=markers[4]),
            UserMessage(content="Reminder", cache_control=markers[5]),
        ]
        prepared = _prepare(messages[:5], messages[5:], tool_markers)
        sent = [message.cache_control for message in prepared]
        sent_ttls = [str(marker.get("ttl", "5m")) for marker in sent if marker]
        assert len(sent_ttls) + tool_markers <= 4
        assert sent_ttls == sorted(sent_ttls)
        assert all(
            after == before
            for before, after in zip(markers, sent, strict=True)
            if before is not None
        )


@pytest.mark.parametrize(
    ("prefix_markers", "suffix_marker"), [(2, True), (3, False), (3, True), (4, False)]
)
def test_existing_markers_share_the_request_breakpoint_budget(
    prefix_markers: int, suffix_marker: bool
) -> None:
    from litellm.llms.anthropic.chat.transformation import AnthropicConfig

    content: list[TextContentPart | ImageContentPart] = [
        TextContentPart(
            text=f"Shared context {index}",
            cache_control={"type": "ephemeral", "ttl": "1h"}
            if index == 0
            else {"type": "ephemeral"},
        )
        for index in range(prefix_markers - 1)
    ]
    content.append(
        ImageContentPart(
            image_url=ImageUrlDetail(url=_IMAGE),
            cache_control={"type": "ephemeral"},
        )
    )
    prefix: list[ChatCompletionMessage] = [
        SystemMessage(content="Instructions"),
        UserMessage(content=content),
        UserMessage(content="Question"),
    ]
    suffix: list[ChatCompletionMessage] = (
        [UserMessage(content="Reminder", cache_control={"type": "ephemeral"})]
        if suffix_marker
        else []
    )
    original = deepcopy([*prefix, *suffix])
    prepared = _prepare(prefix, suffix)
    assert prepared[1] == prefix[1]
    if suffix:
        assert prepared[-1] == suffix[0]
    assert [*prefix, *suffix] == original

    body: dict[str, Any] = AnthropicConfig().transform_request(
        model="claude-haiku-4-5",
        messages=[message.model_dump(exclude_none=True) for message in prepared],
        optional_params={"max_tokens": 32},
        litellm_params={},
        headers={},
    )
    markers = [
        block["cache_control"]
        for message in body["messages"]
        for block in message["content"]
        if block.get("cache_control") is not None
    ]
    markers.extend(
        block["cache_control"]
        for block in body.get("system", [])
        if block.get("cache_control") is not None
    )
    assert len(markers) == 4
    assert markers[0] == {"type": "ephemeral", "ttl": "1h"}
    assert prepared[0].cache_control is None
    assert prepared[2].cache_control == (
        {"type": "ephemeral"} if prefix_markers + int(suffix_marker) < 4 else None
    )


def test_existing_message_marker_keeps_its_lifetime() -> None:
    prefix: list[ChatCompletionMessage] = [
        SystemMessage(
            content="Instructions", cache_control={"type": "ephemeral", "ttl": "1h"}
        ),
        UserMessage(content="Question"),
    ]
    prepared = _prepare(prefix)
    assert prepared[0] == prefix[0]
    assert prepared[-1].cache_control == {"type": "ephemeral"}


@pytest.mark.parametrize("multimodal", [False, True])
def test_continuation_preserves_prefix_and_suffix_markers_on_wire(
    multimodal: bool,
) -> None:
    from litellm.llms.anthropic.chat.transformation import AnthropicConfig

    prefix: list[ChatCompletionMessage] = [
        UserMessage(
            content="Shared context",
            cache_control={"type": "ephemeral", "ttl": "1h"},
        )
    ]
    suffix: list[ChatCompletionMessage] = [
        UserMessage(
            content=[
                TextContentPart(text="Question"),
                ImageContentPart(image_url=ImageUrlDetail(url=_IMAGE)),
            ]
            if multimodal
            else "Question",
            cache_control={"type": "ephemeral"},
        )
    ]
    original = deepcopy((prefix, suffix))
    prepared = process_with_prompt_cache(
        LLMConfig(
            model_provider="anthropic",
            model_name="claude-haiku-4-5",
            temperature=0,
            max_input_tokens=200_000,
        ),
        prefix,
        suffix,
        continuation=True,
    )
    assert len(prepared) == 1
    body: dict[str, Any] = AnthropicConfig().transform_request(
        model="claude-haiku-4-5",
        messages=[message.model_dump(exclude_none=True) for message in prepared],
        optional_params={"max_tokens": 32},
        litellm_params={},
        headers={},
    )
    blocks = body["messages"][0]["content"]
    assert blocks[0]["text"] == "Shared context"
    assert blocks[0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert blocks[-1]["cache_control"] == {"type": "ephemeral"}
    assert sum("cache_control" in block for block in blocks) == 2
    assert (prefix, suffix) == original


@pytest.mark.parametrize("one_hour_in_suffix", [False, True])
def test_added_markers_follow_caller_one_hour_markers_on_wire(
    one_hour_in_suffix: bool,
) -> None:
    from litellm.llms.anthropic.chat.transformation import AnthropicConfig

    one_hour = {"type": "ephemeral", "ttl": "1h"}
    prefix: list[ChatCompletionMessage] = [
        SystemMessage(content="Instructions"),
        UserMessage(content="Shared project documents"),
        AssistantMessage(content="Read them"),
        UserMessage(
            content="Question", cache_control=None if one_hour_in_suffix else one_hour
        ),
        AssistantMessage(content="Checking a tool"),
    ]
    suffix: list[ChatCompletionMessage] = (
        [UserMessage(content="Follow-up", cache_control=one_hour)]
        if one_hour_in_suffix
        else []
    )
    prepared = _prepare(prefix, suffix)
    body: dict[str, Any] = AnthropicConfig().transform_request(
        model="claude-haiku-4-5",
        messages=[message.model_dump(exclude_none=True) for message in prepared],
        optional_params={"max_tokens": 32},
        litellm_params={},
        headers={},
    )
    ttls = [
        block["cache_control"].get("ttl", "5m")
        for block in [
            *body.get("system", []),
            *(block for message in body["messages"] for block in message["content"]),
        ]
        if block.get("cache_control") is not None
    ]
    assert ttls == (["1h"] if one_hour_in_suffix else ["1h", "5m"])
