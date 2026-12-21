"""The images that a code mode program shows with image() reach the model with
the program's observation; the images of the calls that it makes do not. A
direct tool call still gives its images. A chat's delete deletes the images
that a program saved from the VM."""

import json
from collections.abc import Iterator, Sequence
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image
from sqlalchemy import select

from onyx.chat.prompt_formatting import prepare_model_messages
from onyx.chat.tool_images import NOT_SUPPORTED, _prepared_image
from onyx.chat.tool_results import restored_result_details, saved_result_details
from onyx.db.chat import _tool_result_file_ids
from onyx.db.models import ChatSession, StoredToolResult
from onyx.llm.interfaces import LLMConfig
from onyx.llm.models import (
    AssistantMessage,
    ImageContentPart,
    Message,
    TextContentPart,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from onyx.tools.models import CustomToolCallSummary, ToolResultFile
from onyx.tools.tool_implementations.code_mode.models import (
    CellClosing,
    CodeModeCall,
    CodeModeExecutionResult,
    ShownImage,
)


def _png(color: str) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (8, 8), color).save(buffer, format="PNG")
    return buffer.getvalue()


IMAGES = {
    "unshown-id": _png("red"),
    "shown-id": _png("blue"),
    "late-id": _png("green"),
    "direct-id": _png("white"),
}


@pytest.fixture(autouse=True)
def file_store() -> Iterator[None]:
    store = MagicMock()
    store.read_file_record.side_effect = lambda file_id: MagicMock(
        file_size=len(IMAGES[file_id])
    )
    store.read_file.side_effect = lambda file_id, **_kwargs: BytesIO(IMAGES[file_id])
    _prepared_image.cache_clear()
    with patch("onyx.chat.tool_images.get_default_file_store", return_value=store):
        yield
    _prepared_image.cache_clear()


def _summary(file_id: str) -> CustomToolCallSummary:
    return CustomToolCallSummary(
        tool_name="paint",
        response_type="json",
        tool_result={},
        files=[
            ToolResultFile(
                file_id=file_id, name=f"{file_id}.png", mime_type="image/png"
            )
        ],
    )


# A program called `paint`, which returned an image, and showed another image
# in its observation and one more after it.
PROGRAM = CodeModeExecutionResult(
    cell_id=1,
    status="running",
    calls=[
        CodeModeCall(
            index=0,
            id="program:0",
            tool_name="paint",
            function_name="paint",
            arguments={},
            state="ok",
            details=_summary("unshown-id"),
        )
    ],
    images=[ShownImage(file_id="shown-id")],
    closing=CellClosing(
        reason="response_ended",
        status="completed",
        images=[ShownImage(file_id="late-id", saved=True)],
    ),
)


def _history(program: CodeModeExecutionResult) -> list[Message]:
    return [
        UserMessage(content="Paint."),
        AssistantMessage(
            content=[
                ToolCall(id="program", name="execute_code", arguments={}),
                ToolCall(id="direct", name="paint", arguments={}),
            ]
        ),
        ToolResultMessage(
            tool_call_id="program",
            tool_name="execute_code",
            content="Execution completed.",
            details=program,
        ),
        ToolResultMessage(
            tool_call_id="direct",
            tool_name="paint",
            content=json.dumps({"tool_result": "painted"}),
            details=_summary("direct-id"),
        ),
    ]


def _config(*, images: bool) -> LLMConfig:
    return LLMConfig(
        model_provider="anthropic",
        model_name="claude-haiku-4-5",
        temperature=0,
        max_input_tokens=100_000,
        supports_images=images,
    )


def _parts(
    messages: Sequence[Message], call_id: str
) -> list[TextContentPart | ImageContentPart]:
    [message] = [
        message
        for message in messages
        if isinstance(message, ToolResultMessage) and message.tool_call_id == call_id
    ]
    return list(message.model_parts or [])


def _image_count(parts: Sequence[TextContentPart | ImageContentPart]) -> int:
    return sum(isinstance(part, ImageContentPart) for part in parts)


def _texts(parts: Sequence[TextContentPart | ImageContentPart]) -> str:
    return "\n".join(part.text for part in parts if isinstance(part, TextContentPart))


def test_a_program_gives_the_model_only_the_images_that_it_shows() -> None:
    messages = prepare_model_messages(_history(PROGRAM), _config(images=True))

    program = _parts(messages, "program")
    assert _image_count(program) == 2
    labels = _texts(program)
    assert "shown-id" in labels and "late-id" in labels
    assert "unshown-id" not in labels
    # A direct call still gives the image that it returned.
    direct = _parts(messages, "direct")
    assert _image_count(direct) == 1
    assert "direct-id" in _texts(direct)


def test_a_model_without_vision_gets_a_marker_for_each_shown_image() -> None:
    messages = prepare_model_messages(_history(PROGRAM), _config(images=False))

    parts = _parts(messages, "program")
    assert _image_count(parts) == 0
    markers = _texts(parts)
    assert NOT_SUPPORTED in markers
    assert "shown-id" in markers and "late-id" in markers
    assert "unshown-id" not in markers


def test_shown_images_stay_after_the_chat_is_saved_and_restored() -> None:
    saved = saved_result_details(PROGRAM)
    stored = StoredToolResult.model_validate_json(
        ToolResultMessage(
            tool_call_id="program",
            tool_name="execute_code",
            content="Execution completed.",
            details=saved,
        ).model_dump_json()
    )
    assert isinstance(stored.details, CodeModeExecutionResult)
    restored = restored_result_details(stored.details, {})

    messages = prepare_model_messages(_history(restored), _config(images=True))

    parts = _parts(messages, "program")
    assert _image_count(parts) == 2
    assert "shown-id" in _texts(parts) and "late-id" in _texts(parts)


def test_a_saved_program_without_shown_images_gives_no_images() -> None:
    saved = json.loads(PROGRAM.model_dump_json())
    del saved["images"], saved["closing"]["images"]
    older = CodeModeExecutionResult.model_validate(saved)

    messages = prepare_model_messages(_history(older), _config(images=True))

    # Its call returned an image, which the program did not show.
    assert _parts(messages, "program") == []


def test_a_chat_delete_deletes_the_images_that_a_program_saved_from_the_vm() -> None:
    db_session = MagicMock()
    db_session.scalars.return_value = [
        StoredToolResult(
            tool_call_id="program",
            tool_name="execute_code",
            content="Execution completed.",
            details=PROGRAM,
        )
    ]

    file_ids = _tool_result_file_ids(select(ChatSession.id).cte(), db_session)

    # The call's own image and the image saved from the VM; the shown chat
    # file stays, as it can be a file of another chat or of the user.
    assert file_ids == ["unshown-id", "late-id"]
