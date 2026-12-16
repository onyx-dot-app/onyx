"""Chat response persistence: referenced files and text sanitization."""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import JsonValue, ValidationError
from pytest import MonkeyPatch

from onyx.agents.models import RunFailure, RunFailureKind, RunStatus
from onyx.chat.errors import chat_error
from onyx.chat.models import ChatResponseSnapshot, ResponseRecord
from onyx.configs.constants import MessageType
from onyx.db import chat_response
from onyx.db.chat import translate_db_message_to_chat_message_detail
from onyx.db.chat_response import _extract_referenced_file_descriptors
from onyx.db.models import ChatMessage, ChatSession, Persona
from onyx.file_store.models import ChatFileType
from onyx.llm.models import (
    GenerationRequestParams,
    LLMErrorInfo,
    ReasoningEffort,
    ToolChoiceOptions,
)
from onyx.tools.models import PythonExecutionFile, ToolCallInfo


def _make_tool_call_info(
    generated_files: list[PythonExecutionFile] | None = None,
    tool_name: str = "run_python",
) -> ToolCallInfo:
    return ToolCallInfo(
        message_id="test-run:0",
        parent_tool_call_id=None,
        turn_index=0,
        tab_index=0,
        tool_name=tool_name,
        tool_call_id="tc_1",
        tool_id=1,
        reasoning_tokens=None,
        tool_call_arguments={"code": "print('hi')"},
        tool_call_response="{}",
        generated_files=generated_files,
    )


def test_returns_empty_when_no_generated_files() -> None:
    tool_call = _make_tool_call_info(generated_files=None)
    result = _extract_referenced_file_descriptors([tool_call], "some message")
    assert result == []


def test_returns_empty_when_file_not_referenced() -> None:
    files = [
        PythonExecutionFile(
            filename="chart.png",
            file_link="http://localhost/api/chat/file/abc-123",
        )
    ]
    tool_call = _make_tool_call_info(generated_files=files)
    result = _extract_referenced_file_descriptors([tool_call], "Here is your answer.")
    assert result == []


def test_extracts_referenced_file() -> None:
    file_id = "abc-123-def"
    files = [
        PythonExecutionFile(
            filename="chart.png",
            file_link=f"http://localhost/api/chat/file/{file_id}",
        )
    ]
    tool_call = _make_tool_call_info(generated_files=files)
    message = (
        f"Here is the chart: [chart.png](http://localhost/api/chat/file/{file_id})"
    )

    result = _extract_referenced_file_descriptors([tool_call], message)

    assert len(result) == 1
    assert result[0]["id"] == file_id
    assert result[0]["type"] == ChatFileType.IMAGE
    assert result[0]["name"] == "chart.png"


def test_generated_spreadsheet_is_tabular_without_system_mime_types(
    monkeypatch: MonkeyPatch,
) -> None:
    # Simulate a server image without /etc/mime.types.
    monkeypatch.setattr("mimetypes.guess_type", lambda *_a, **_k: (None, None))
    file_id = "xlsx-123"
    files = [
        PythonExecutionFile(
            filename="report.xlsx",
            file_link=f"http://localhost/api/chat/file/{file_id}",
        )
    ]
    tool_call = _make_tool_call_info(generated_files=files)
    message = f"[report.xlsx](http://localhost/api/chat/file/{file_id})"

    result = _extract_referenced_file_descriptors([tool_call], message)

    assert len(result) == 1
    assert result[0]["type"] == ChatFileType.TABULAR


def test_filters_unreferenced_files() -> None:
    referenced_id = "ref-111"
    unreferenced_id = "unref-222"
    files = [
        PythonExecutionFile(
            filename="chart.png",
            file_link=f"http://localhost/api/chat/file/{referenced_id}",
        ),
        PythonExecutionFile(
            filename="data.csv",
            file_link=f"http://localhost/api/chat/file/{unreferenced_id}",
        ),
    ]
    tool_call = _make_tool_call_info(generated_files=files)
    message = f"Here is the chart: [chart.png](http://localhost/api/chat/file/{referenced_id})"

    result = _extract_referenced_file_descriptors([tool_call], message)

    assert len(result) == 1
    assert result[0]["id"] == referenced_id
    assert result[0]["name"] == "chart.png"


def test_extracts_from_multiple_tool_calls() -> None:
    id_1 = "file-aaa"
    id_2 = "file-bbb"
    tc1 = _make_tool_call_info(
        generated_files=[
            PythonExecutionFile(
                filename="plot.png",
                file_link=f"http://localhost/api/chat/file/{id_1}",
            )
        ]
    )
    tc2 = _make_tool_call_info(
        generated_files=[
            PythonExecutionFile(
                filename="report.csv",
                file_link=f"http://localhost/api/chat/file/{id_2}",
            )
        ]
    )
    message = f"[plot.png](http://localhost/api/chat/file/{id_1}) and [report.csv](http://localhost/api/chat/file/{id_2})"

    result = _extract_referenced_file_descriptors([tc1, tc2], message)

    assert len(result) == 2
    ids = {d["id"] for d in result}
    assert ids == {id_1, id_2}


def test_csv_file_type() -> None:
    file_id = "csv-123"
    files = [
        PythonExecutionFile(
            filename="data.csv",
            file_link=f"http://localhost/api/chat/file/{file_id}",
        )
    ]
    tool_call = _make_tool_call_info(generated_files=files)
    message = f"[data.csv](http://localhost/api/chat/file/{file_id})"

    result = _extract_referenced_file_descriptors([tool_call], message)

    assert len(result) == 1
    assert result[0]["type"] == ChatFileType.TABULAR


def test_unknown_extension_defaults_to_plain_text() -> None:
    file_id = "bin-456"
    files = [
        PythonExecutionFile(
            filename="output.xyz",
            file_link=f"http://localhost/api/chat/file/{file_id}",
        )
    ]
    tool_call = _make_tool_call_info(generated_files=files)
    message = f"[output.xyz](http://localhost/api/chat/file/{file_id})"

    result = _extract_referenced_file_descriptors([tool_call], message)

    assert len(result) == 1
    assert result[0]["type"] == ChatFileType.PLAIN_TEXT


def test_skips_tool_calls_without_generated_files() -> None:
    file_id = "img-789"
    tc_no_files = _make_tool_call_info(generated_files=None)
    tc_empty = _make_tool_call_info(generated_files=[])
    tc_with_files = _make_tool_call_info(
        generated_files=[
            PythonExecutionFile(
                filename="result.png",
                file_link=f"http://localhost/api/chat/file/{file_id}",
            )
        ]
    )
    message = f"[result.png](http://localhost/api/chat/file/{file_id})"

    result = _extract_referenced_file_descriptors(
        [tc_no_files, tc_empty, tc_with_files], message
    )

    assert len(result) == 1
    assert result[0]["id"] == file_id


def test_save_chat_turn_sanitizes_message_and_reasoning(
    monkeypatch: MonkeyPatch,
) -> None:
    mock_tokenizer = MagicMock()
    mock_tokenizer.encode.return_value = [1, 2, 3]
    monkeypatch.setattr(
        chat_response, "get_tokenizer", lambda *_a, **_kw: mock_tokenizer
    )

    mock_msg = MagicMock()
    mock_msg.id = 1
    mock_msg.chat_session_id = "test"
    mock_msg.files = None

    mock_session = MagicMock()

    chat_response.save_chat_turn(
        message_text="hello\x00world\ud800",
        reasoning_tokens="think\x00ing\udfff",
        tool_calls=[],
        citation_to_doc={},
        all_search_docs={},
        db_session=mock_session,
        assistant_message=mock_msg,
        request_params=GenerationRequestParams(
            model_name="test",
            model_provider="openai",
            reasoning_effort=ReasoningEffort.LOW,
            max_tokens=None,
            sent_kwargs={"temperature": 0.2},
        ),
    )

    assert mock_msg.message == "helloworld"
    assert mock_msg.reasoning_tokens == "thinking"

    assert mock_msg.request_params == {
        "model_name": "test",
        "model_provider": "openai",
        "reasoning_effort": "low",
        "max_tokens": None,
        "sent_kwargs": {"temperature": 0.2},
    }


def test_chat_detail_validates_stored_request_parameters() -> None:
    message = ChatMessage(
        is_multi_model_response=False,
        mentions=[],
        id=1,
        chat_session_id=uuid4(),
        message="answer",
        token_count=1,
        message_type=MessageType.ASSISTANT,
        persona_id=0,
        time_sent=datetime.now(timezone.utc),
        search_docs=[],
        chat_message_feedbacks=[],
        request_params={
            "model_name": "test",
            "model_provider": "openai",
            "reasoning_effort": "low",
            "max_tokens": None,
            "sent_kwargs": {"temperature": 0.2},
        },
    )
    detail = translate_db_message_to_chat_message_detail(message)
    assert detail.request_params is not None
    assert detail.request_params.model_dump(mode="json") == message.request_params
    assert message.request_params is not None
    stored_params = dict(message.request_params)
    message.request_params = {**stored_params, "stream": True}
    legacy_detail = translate_db_message_to_chat_message_detail(message)
    assert legacy_detail.request_params == detail.request_params
    assert message.request_params is not None
    assert message.request_params["stream"] is True
    with pytest.raises(ValidationError):
        GenerationRequestParams.model_validate(message.request_params)
    message.request_params = None
    assert translate_db_message_to_chat_message_detail(message).request_params is None
    invalid_params: dict[str, JsonValue] = {"model_name": "incomplete"}
    message.request_params = invalid_params
    with pytest.raises(ValidationError):
        translate_db_message_to_chat_message_detail(message)


@pytest.mark.parametrize("structured", [True, False])
def test_history_returns_failure_separately_from_partial_answer(
    structured: bool,
) -> None:
    failure = RunFailure(
        kind=RunFailureKind.LLM,
        message="Provider declined the request",
        llm_error=LLMErrorInfo(
            message="Provider declined the request",
            error_code="MODEL_REFUSAL",
            is_retryable=False,
            tool_choice=ToolChoiceOptions.AUTO,
            finish_reason="content_filter",
        ),
    )
    message = ChatMessage(
        is_multi_model_response=False,
        mentions=[],
        id=1,
        chat_session_id=uuid4(),
        message="Partial answer",
        token_count=2,
        message_type=MessageType.ASSISTANT,
        persona_id=0,
        time_sent=datetime.now(timezone.utc),
        search_docs=[],
        chat_message_feedbacks=[],
        error=failure.message,
        response_failure=RunFailure.model_validate_json(failure.model_dump_json())
        if structured
        else None,
        model_display_name="Test model",
        request_params={
            "model_name": "test",
            "model_provider": "openai",
            "reasoning_effort": "low",
            "max_tokens": None,
            "sent_kwargs": {},
        },
    )
    detail = translate_db_message_to_chat_message_detail(message)
    assert detail.message == "Partial answer"
    assert detail.error == failure.message
    assert detail.error_info is not None
    assert detail.error_info.stack_trace is None
    assert detail.error_info.details is not None
    assert detail.error_info.details["model"] == "test"
    assert detail.error_info.details["provider"] == "openai"
    if structured:
        live = chat_error(failure)
        assert detail.error_info.error_code == live.error_code == "MODEL_REFUSAL"
        assert detail.error_info.is_retryable == live.is_retryable is False
        assert detail.error_info.details["finish_reason"] == "content_filter"
    else:
        assert detail.error_info.error_code is None
    message.error = None
    message.response_failure = None
    assert translate_db_message_to_chat_message_detail(message).error_info is None


@pytest.mark.parametrize("status", [None, *RunStatus])
def test_message_detail_exposes_saved_response_status(status: RunStatus | None) -> None:
    response = ChatMessage(
        is_multi_model_response=False,
        mentions=[],
        id=1,
        chat_session_id=uuid4(),
        message="Response was terminated prior to completion, try regenerating.",
        token_count=15,
        message_type=MessageType.ASSISTANT,
        persona_id=0,
        time_sent=datetime.now(timezone.utc),
        response_status=status,
        response_items=[],
        chat_message_feedbacks=[],
        search_docs=[],
    )
    detail = translate_db_message_to_chat_message_detail(response)
    assert detail.response_status == status
    assert detail.model_dump()["response_status"] == status


@pytest.mark.parametrize("deadline", [False, True])
def test_saved_cancelled_answer_preserves_the_stop_reason(
    monkeypatch: MonkeyPatch, deadline: bool
) -> None:
    session_id = uuid4()
    session = MagicMock()
    session.get.return_value.chat_session_id = session_id
    session.get.return_value.time_sent = datetime.now(UTC) - timedelta(seconds=5)
    monkeypatch.setattr(
        chat_response, "get_session_with_current_tenant", lambda: nullcontext(session)
    )
    monkeypatch.setattr(chat_response, "record_mode_persists_content", lambda _: True)
    monkeypatch.setattr(chat_response, "finish_checkpoint__no_commit", lambda *_: None)
    save = MagicMock()
    monkeypatch.setattr(chat_response, "save_chat_turn", save)
    response = ChatResponseSnapshot(
        answer="Partial answer",
        reasoning=None,
        request_params=None,
        citation_to_doc={},
        tool_calls=[],
        is_clarification=False,
        all_search_docs={},
        pre_answer_processing_time=None,
        cancelled=True,
        response=ResponseRecord(
            run_id="1",
            status=RunStatus.CANCELLED,
            failure=RunFailure(kind=RunFailureKind.DEADLINE, message="deadline")
            if deadline
            else None,
        ),
    )
    answer = chat_response.save_chat_response_to_db(
        message_id=1,
        chat_session_id=session_id,
        expected_persist_content=True,
        response=response,
    )
    reason = (
        "The response stopped because it reached its time limit."
        if deadline
        else "Generation was stopped by the user."
    )
    assert answer == "Partial answer ... \n\n" + reason
    assert save.call_args.kwargs["message_text"] == answer
    assert save.call_args.kwargs["pre_answer_processing_time"] >= 5


@pytest.mark.parametrize(
    "kind", [RunFailureKind.DEADLINE, RunFailureKind.STOPPED_BY_USER]
)
def test_history_keeps_a_stop_out_of_error_fields(kind: RunFailureKind) -> None:
    failure = RunFailure(kind=kind, message="Stopped")
    message = ChatMessage(
        is_multi_model_response=False,
        mentions=[],
        id=1,
        chat_session_id=uuid4(),
        message="Partial answer",
        token_count=2,
        message_type=MessageType.ASSISTANT,
        persona_id=0,
        time_sent=datetime.now(timezone.utc),
        search_docs=[],
        chat_message_feedbacks=[],
        error=failure.message,
        response_failure=RunFailure.model_validate_json(failure.model_dump_json()),
        model_display_name="Test model",
        request_params={
            "model_name": "test",
            "model_provider": "openai",
            "reasoning_effort": "low",
            "max_tokens": None,
            "sent_kwargs": {},
        },
    )
    message.response_status = RunStatus.CANCELLED
    detail = translate_db_message_to_chat_message_detail(message)
    assert detail.message == "Partial answer"
    assert detail.error is None
    assert detail.error_info is None
    assert message.response_failure == failure


def test_answer_without_an_agent_shows_the_session_agent() -> None:
    session_id = uuid4()
    question = ChatMessage(
        id=1,
        chat_session_id=session_id,
        message="question",
        token_count=1,
        message_type=MessageType.USER,
        time_sent=datetime.now(timezone.utc),
        search_docs=[],
        chat_message_feedbacks=[],
        mentions=[],
        is_multi_model_response=False,
    )
    answer = ChatMessage(
        id=2,
        chat_session_id=session_id,
        message="answer",
        token_count=1,
        message_type=MessageType.ASSISTANT,
        time_sent=datetime.now(timezone.utc),
        search_docs=[],
        chat_message_feedbacks=[],
        mentions=[],
        is_multi_model_response=False,
        chat_session=ChatSession(
            id=session_id, persona=Persona(id=7, name="Budget", icon_name="chart")
        ),
    )

    assert translate_db_message_to_chat_message_detail(question).persona_id is None
    detail = translate_db_message_to_chat_message_detail(answer)
    assert (detail.persona_id, detail.persona_name, detail.persona_icon_name) == (
        7,
        "Budget",
        "chart",
    )
