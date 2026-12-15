"""The cache keeps a message's trace for each of its responses, for a
limited time, and apart from other chats."""

from uuid import uuid4

import pytest

from onyx.chat.message_trace import (
    MESSAGE_TRACE_TTL_SECONDS,
    keep_message_trace,
    read_message_trace,
)
from tests.unit.fakes import FakeCache


def test_each_response_of_a_message_reads_its_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = FakeCache()
    monkeypatch.setattr("onyx.chat.message_trace.get_cache_backend", lambda: cache)
    chat, other_chat = uuid4(), uuid4()
    keep_message_trace(chat, [3, 4], "trace_message")

    assert read_message_trace(chat, 3) == read_message_trace(chat, 4) == "trace_message"
    assert read_message_trace(chat, 5) is None
    assert read_message_trace(other_chat, 3) is None
    assert set(cache.expiries.values()) == {MESSAGE_TRACE_TTL_SECONDS}
