"""Replay cursors retain an exact prefix while cache writes continue, and a
cursor that cannot be served is a 404 before any stream starts."""

import json
import time
from collections.abc import Callable
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from onyx.chat.chat_processing_checker import ProcessingStream
from onyx.chat.stream_buffer import (
    StreamBufferMeta,
    StreamBufferWriter,
    StreamChunkRead,
    _chunk_key,
    _meta_key,
)
from onyx.db.models import User
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat import chat_backend
from tests.unit.fakes import FakeCache


@pytest.mark.parametrize(("initial_chunks", "cursor"), [(0, 0), (3, 0), (3, 2), (3, 3)])
def test_resume_freezes_backlog_boundary_and_returns_cursors(
    initial_chunks: int, cursor: int
) -> None:
    cache = FakeCache()
    session_id = uuid4()
    writer = StreamBufferWriter(cache, session_id, 42)
    for index in range(initial_chunks):
        writer.append_line(json.dumps({"content": str(index)}) + "\n")
        writer.flush()
    if not initial_chunks:
        cache.set(_meta_key(session_id, 42), StreamBufferMeta().model_dump_json())
    original_read = chat_backend.read_stream_chunks

    def read_with_concurrent_write(
        cache: FakeCache,
        chat_session_id: UUID,
        stream_id: int,
        cursor: int,
        *,
        max_chunks: int | None = None,
        stop_at_replay_end: bool = False,
    ) -> StreamChunkRead | None:
        read = original_read(
            cache,
            chat_session_id,
            stream_id,
            cursor,
            max_chunks=max_chunks,
            stop_at_replay_end=stop_at_replay_end,
        )
        if read is not None and read.chunk_count == initial_chunks:
            writer.append_line('{"content":"live"}\n')
            writer.mark_done()
        return read

    app = FastAPI()

    @app.get("/resume")
    def resume() -> StreamingResponse:
        return chat_backend.resume_chat_stream(
            session_id, cursor=cursor, expected_stream_id=42, user=User(id=uuid4())
        )

    with (
        patch.object(chat_backend, "get_session_with_current_tenant"),
        patch.object(chat_backend, "get_chat_session_by_id"),
        patch.object(chat_backend, "get_cache_backend", return_value=cache),
        patch.object(
            chat_backend,
            "get_processing_stream",
            return_value=ProcessingStream(42, [], False),
        ),
        patch.object(chat_backend, "_RESUME_MAX_CHUNKS_PER_READ", 1),
        patch.object(
            chat_backend, "read_stream_chunks", side_effect=read_with_concurrent_write
        ),
        TestClient(app) as client,
    ):
        response = client.get("/resume")
    assert response.status_code == 200
    records = [json.loads(line) for line in response.text.splitlines()]
    contents = [record["content"] for record in records if "content" in record]
    assert contents == [str(index) for index in range(cursor, initial_chunks)] + [
        "live"
    ]
    checkpoints = [record for record in records if "next_cursor" in record]
    assert (
        records[0]
        == checkpoints[0]
        == {
            "stream_id": 42,
            "next_cursor": cursor,
            "replay_complete": cursor >= initial_chunks,
        }
    )
    assert checkpoints[-1] == {
        "stream_id": 42,
        "next_cursor": initial_chunks + 1,
        "replay_complete": True,
    }
    restored = next(record for record in checkpoints if record["replay_complete"])
    assert restored["next_cursor"] == initial_chunks
    live_index = records.index({"content": "live"})
    assert records.index(restored) < live_index


def test_resume_rejects_cursor_for_a_different_stream() -> None:
    with (
        patch.object(chat_backend, "get_session_with_current_tenant"),
        patch.object(chat_backend, "get_chat_session_by_id"),
        patch.object(chat_backend, "get_cache_backend", return_value=FakeCache()),
        patch.object(
            chat_backend,
            "get_processing_stream",
            return_value=ProcessingStream(43, [], False),
        ),
        patch.object(chat_backend, "read_stream_chunks") as read,
        pytest.raises(OnyxError, match="No resumable stream"),
    ):
        chat_backend.resume_chat_stream(
            uuid4(), cursor=2, expected_stream_id=42, user=User(id=uuid4())
        )
    read.assert_not_called()


@pytest.mark.parametrize("gap", ["evicted_chunk", "truncated", "past_end", "no_buffer"])
def test_resume_is_not_found_when_the_cursor_cannot_be_served(gap: str) -> None:
    cache = FakeCache()
    session_id = uuid4()
    if gap != "no_buffer":
        writer = StreamBufferWriter(cache, session_id, 42)
        for index in range(3):
            writer.append_line(json.dumps({"content": str(index)}) + "\n")
            writer.flush()
    if gap == "evicted_chunk":
        cache.delete(_chunk_key(session_id, 42, 1))
    elif gap == "truncated":
        cache.set(
            _meta_key(session_id, 42),
            StreamBufferMeta(chunk_count=3, truncated=True).model_dump_json(),
        )
    with (
        patch.object(chat_backend, "get_session_with_current_tenant"),
        patch.object(chat_backend, "get_chat_session_by_id"),
        patch.object(chat_backend, "get_cache_backend", return_value=cache),
        patch.object(
            chat_backend,
            "get_processing_stream",
            return_value=ProcessingStream(42, [], False),
        ),
        pytest.raises(OnyxError, match="No resumable stream"),
    ):
        chat_backend.resume_chat_stream(
            session_id,
            cursor=4 if gap == "past_end" else 1,
            expected_stream_id=42,
            user=User(id=uuid4()),
        )


def _resume_after_release(
    on_read_after_release: Callable[[StreamBufferWriter, int], None],
    *,
    resumed: bool = False,
) -> list[dict[str, Any]]:
    """The records of a resume whose writer releases the chat after the
    reader's first check. `on_read_after_release` gets the writer and the
    number of reads since the reader saw the chat idle, before each such
    read."""
    cache = FakeCache()
    session_id = uuid4()
    writer = StreamBufferWriter(cache, session_id, 42)
    writer.append_line('{"content":"card"}\n')
    writer.flush()
    checks = 0
    released = False
    reads_after_release = 0
    original_read = chat_backend.read_stream_chunks

    def writer_live(_session_id: UUID, _cache: FakeCache) -> bool:
        nonlocal checks, released
        checks += 1
        released = checks > 1
        return not released

    def read(
        cache: FakeCache,
        chat_session_id: UUID,
        stream_id: int,
        cursor: int,
        *,
        max_chunks: int | None = None,
        stop_at_replay_end: bool = False,
    ) -> StreamChunkRead | None:
        nonlocal reads_after_release
        if released:
            reads_after_release += 1
            on_read_after_release(writer, reads_after_release)
        return original_read(
            cache,
            chat_session_id,
            stream_id,
            cursor,
            max_chunks=max_chunks,
            stop_at_replay_end=stop_at_replay_end,
        )

    app = FastAPI()

    @app.get("/resume")
    def resume() -> StreamingResponse:
        return chat_backend.resume_chat_stream(
            session_id, cursor=0, expected_stream_id=42, user=User(id=uuid4())
        )

    with (
        patch.object(chat_backend, "get_session_with_current_tenant"),
        patch.object(chat_backend, "get_chat_session_by_id"),
        patch.object(chat_backend, "get_cache_backend", return_value=cache),
        patch.object(
            chat_backend,
            "get_processing_stream",
            return_value=ProcessingStream(42, [], resumed),
        ),
        patch.object(chat_backend, "is_chat_session_processing", writer_live),
        patch.object(chat_backend, "read_stream_chunks", side_effect=read),
        patch.object(chat_backend, "CHAT_RESUME_POLL_INTERVAL_S", 0.01),
        patch.object(chat_backend, "_WRITER_FINAL_FLUSH_GRACE_S", 0.2),
        patch.object(chat_backend, "CHAT_HEARTBEAT_INTERVAL_S", 0.05),
        TestClient(app) as client,
    ):
        response = client.get("/resume")
    return [json.loads(line) for line in response.text.splitlines()]


def _contents(records: list[dict[str, Any]]) -> list[str]:
    return [record["content"] for record in records if "content" in record]


def test_resume_ends_with_the_flush_that_follows_the_release_of_the_chat() -> None:
    """A turn releases its chat before its final flush, so a reader that sees
    the chat idle keeps reading until the buffer is done: the stop packet of
    the final flush, after an empty read, is not lost."""

    def final_flush(writer: StreamBufferWriter, reads: int) -> None:
        if reads == 2:
            writer.append_line('{"content":"stop"}\n')
            writer.mark_done()

    assert _contents(_resume_after_release(final_flush)) == ["card", "stop"]


def test_resume_ends_after_the_grace_when_the_writer_never_finishes() -> None:
    """A writer that released the chat and never marks the buffer done died:
    the stream ends with what the buffer holds, and no stop packet, after the
    grace. Heartbeats keep the connection alive during the grace."""
    started = time.monotonic()
    records = _resume_after_release(lambda _writer, _reads: None)
    assert time.monotonic() - started >= 0.2
    assert _contents(records) == ["card"]
    assert any(
        record.get("obj", {}).get("type") == "chat_heartbeat" for record in records
    )


def test_a_resumed_stream_completes_its_replay_only_at_the_replay_end() -> None:
    """The resume of a suspended response writes its replay of the saved
    output after the stream is named. A reader that attaches first gets no
    `replay_complete` until the buffer holds the end of the replay, and the
    output after that end is live."""
    cache = FakeCache()
    session_id = uuid4()
    writer = StreamBufferWriter(cache, session_id, 42)
    writer.open()
    reads = 0
    original_read = chat_backend.read_stream_chunks

    def read(
        cache: FakeCache,
        chat_session_id: UUID,
        stream_id: int,
        cursor: int,
        *,
        max_chunks: int | None = None,
        stop_at_replay_end: bool = False,
    ) -> StreamChunkRead | None:
        nonlocal reads
        reads += 1
        if reads == 2:
            writer.append_line('{"content":"saved"}\n')
            writer.flush()
            writer.append_line('{"content":"replay end"}\n')
            writer.end_replay()
            writer.append_line('{"content":"live"}\n')
            writer.flush()
        elif reads == 4:
            writer.append_line('{"content":"stop"}\n')
            writer.mark_done()
        return original_read(
            cache,
            chat_session_id,
            stream_id,
            cursor,
            max_chunks=max_chunks,
            stop_at_replay_end=stop_at_replay_end,
        )

    app = FastAPI()

    @app.get("/resume")
    def resume() -> StreamingResponse:
        return chat_backend.resume_chat_stream(
            session_id, cursor=0, expected_stream_id=42, user=User(id=uuid4())
        )

    with (
        patch.object(chat_backend, "get_session_with_current_tenant"),
        patch.object(chat_backend, "get_chat_session_by_id"),
        patch.object(chat_backend, "get_cache_backend", return_value=cache),
        patch.object(
            chat_backend,
            "get_processing_stream",
            return_value=ProcessingStream(42, [], True),
        ),
        patch.object(chat_backend, "is_chat_session_processing", return_value=True),
        patch.object(chat_backend, "read_stream_chunks", side_effect=read),
        patch.object(chat_backend, "CHAT_RESUME_POLL_INTERVAL_S", 0.01),
        TestClient(app) as client,
    ):
        response = client.get("/resume")

    records = [json.loads(line) for line in response.text.splitlines()]
    order = [
        record["content"]
        if "content" in record
        else ("complete" if record["replay_complete"] else "cursor")
        for record in records
        if "content" in record or "next_cursor" in record
    ]
    assert order == [
        "cursor",
        "saved",
        "replay end",
        "complete",
        "live",
        "complete",
        "stop",
        "complete",
    ]


def test_a_resumed_stream_that_ends_without_a_replay_end_completes_its_replay() -> None:
    """A resume whose buffer ends before the end of its replay still completes
    the replay, so a client shows what the stream held."""
    cache = FakeCache()
    session_id = uuid4()
    writer = StreamBufferWriter(cache, session_id, 42)
    writer.append_line('{"content":"saved"}\n')
    writer.mark_done()
    app = FastAPI()

    @app.get("/resume")
    def resume() -> StreamingResponse:
        return chat_backend.resume_chat_stream(
            session_id, cursor=0, expected_stream_id=42, user=User(id=uuid4())
        )

    with (
        patch.object(chat_backend, "get_session_with_current_tenant"),
        patch.object(chat_backend, "get_chat_session_by_id"),
        patch.object(chat_backend, "get_cache_backend", return_value=cache),
        patch.object(
            chat_backend,
            "get_processing_stream",
            return_value=ProcessingStream(42, [], True),
        ),
        TestClient(app) as client,
    ):
        response = client.get("/resume")

    records = [json.loads(line) for line in response.text.splitlines()]
    cursors = [record for record in records if "next_cursor" in record]
    assert _contents(records) == ["saved"]
    assert [cursor["replay_complete"] for cursor in cursors] == [False, False, True]


def test_a_resumed_stream_whose_writer_dies_completes_its_replay() -> None:
    """A resume whose writer dies before the end of its replay still ends its
    stream after the grace, with a cursor that completes the replay."""
    records = _resume_after_release(lambda _writer, _reads: None, resumed=True)
    cursors = [record for record in records if "next_cursor" in record]
    assert _contents(records) == ["card"]
    assert not cursors[0]["replay_complete"]
    assert cursors[-1]["replay_complete"]


def test_a_reader_that_reattaches_in_the_replay_reads_to_its_end_first() -> None:
    """A reader that reattaches inside the replay reads to the end of the
    replay, then the backlog after it, and completes the replay with the
    backlog."""
    cache = FakeCache()
    session_id = uuid4()
    writer = StreamBufferWriter(cache, session_id, 42)
    writer.append_line('{"content":"saved a"}\n')
    writer.flush()
    writer.append_line('{"content":"saved b"}\n')
    writer.end_replay()
    writer.append_line('{"content":"live"}\n')
    writer.mark_done()
    app = FastAPI()

    @app.get("/resume")
    def resume() -> StreamingResponse:
        return chat_backend.resume_chat_stream(
            session_id, cursor=1, expected_stream_id=42, user=User(id=uuid4())
        )

    with (
        patch.object(chat_backend, "get_session_with_current_tenant"),
        patch.object(chat_backend, "get_chat_session_by_id"),
        patch.object(chat_backend, "get_cache_backend", return_value=cache),
        patch.object(
            chat_backend,
            "get_processing_stream",
            return_value=ProcessingStream(42, [], True),
        ),
        TestClient(app) as client,
    ):
        response = client.get("/resume")

    records = [json.loads(line) for line in response.text.splitlines()]
    order = [
        record["content"]
        if "content" in record
        else (record["next_cursor"], record["replay_complete"])
        for record in records
        if "content" in record or "next_cursor" in record
    ]
    assert order == [(1, False), "saved b", (2, False), "live", (3, True)]
