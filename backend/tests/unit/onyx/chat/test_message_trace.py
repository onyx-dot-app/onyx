"""Every part of the work that answers one user message records one trace:
the turn that starts the answer and the turns that continue it, such as a
results turn after its agents report."""

from collections.abc import Generator
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest

from onyx.chat.tracing import chat_trace, message_answer_id, message_trace
from onyx.configs.constants import MessageType
from onyx.db.models import ChatMessage
from onyx.tracing.framework.provider import DefaultTraceProvider
from onyx.tracing.framework.setup import get_trace_provider, set_trace_provider
from tests.unit.onyx.tracing.capture import CaptureProcessor


def _message(message_id: int, message_type: MessageType) -> ChatMessage:
    return cast(ChatMessage, SimpleNamespace(id=message_id, message_type=message_type))


@pytest.fixture
def processor() -> Generator[CaptureProcessor, None, None]:
    previous = get_trace_provider()
    provider = DefaultTraceProvider()
    capture = CaptureProcessor()
    provider.register_processor(capture)
    set_trace_provider(provider)
    yield capture
    set_trace_provider(previous)


def test_parts_of_one_message_record_one_trace(processor: CaptureProcessor) -> None:
    chat_session_id = uuid4()
    question = _message(1, MessageType.USER)
    answer = _message(2, MessageType.ASSISTANT)
    results = _message(3, MessageType.AGENT_RESULTS)

    # The first part reserves the answer; the results turn finds it on its branch.
    first_answer = message_answer_id([question])
    later_answer = message_answer_id([question, answer, results])
    assert first_answer is None
    assert later_answer == answer.id
    first = message_trace(chat_session_id, answer.id, continues=False)
    later = message_trace(chat_session_id, later_answer, continues=True)

    with chat_trace(first, chat_session_id=chat_session_id, user_id="user"):
        pass
    with chat_trace(later, chat_session_id=chat_session_id, user_id="user"):
        pass

    root, part = processor.started_traces
    assert root.root_trace_id is None
    assert part.root_trace_id == root.trace_id
    # Parts can overlap in one process, so each keeps its own trace ID.
    assert part.trace_id != root.trace_id


def test_regenerated_answer_records_its_own_trace() -> None:
    chat_session_id = uuid4()
    question = _message(1, MessageType.USER)
    regenerated = _message(4, MessageType.ASSISTANT)

    answer_id = message_answer_id([question, regenerated])
    assert answer_id == regenerated.id
    original = message_trace(chat_session_id, 2, continues=False)
    continued = message_trace(chat_session_id, answer_id, continues=True)

    assert continued.trace_id != original.trace_id
