"""Deliver live chat packets and retain resumable chunks in the shared cache.

Missing chunks require fallback to persisted conversation history.
"""

import queue
import threading
import time
import zlib
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, ValidationError

from onyx.agents.concurrency import EventDispatcher
from onyx.cache.interface import CacheBackend
from onyx.chat.models import AnswerStreamPart
from onyx.configs.chat_configs import (
    CHAT_HEARTBEAT_INTERVAL_S,
    CHAT_STREAM_BUFFER_DONE_TTL_S,
    CHAT_STREAM_BUFFER_MAX_BYTES,
    CHAT_STREAM_BUFFER_TTL_S,
)
from onyx.server.query_and_chat.streaming_models import (
    Packet,
    ReplayEnd,
    StreamingError,
    heartbeat_packet,
)
from onyx.server.stream_body import NotifyingQueue, StreamPause
from onyx.server.utils import get_json_line
from onyx.utils.fleet_query_telemetry import QueryObservation
from onyx.utils.logger import setup_logger

logger = setup_logger()

_PREFIX = "chatstream"
# Idle flushes bound latency below the chunk-size threshold.
_FLUSH_THRESHOLD_BYTES = 32 * 1024
_REPLAY_BACKLOG_MAX_BYTES = 4 * 1024 * 1024
_TRUNCATION_RETRY_INTERVAL_S = 1.0
# A longer line, such as search results, is serialized in a thread, not on the
# event loop of the API.
_SHORT_LINE_CHARS = 4 * 1024


class StreamBufferMeta(BaseModel):
    chunk_count: int = 0
    done: bool = False
    truncated: bool = False
    # The chunk count when a stream that continues a suspended response has
    # written its replay of the saved output (through `ReplayEnd`).
    replay_end: int | None = None


class StreamChunkRead(BaseModel):
    """One reader pass over the buffer. ``gap`` means the sequence is unrecoverable
    (evicted/truncated) and the caller must fall back to the persisted message."""

    blocks: list[str]
    next_cursor: int
    chunk_count: int
    done: bool
    gap: bool
    replay_end: int | None = None


def _chunk_key(chat_session_id: UUID, stream_id: int, chunk_n: int) -> str:
    return f"{_PREFIX}_{chat_session_id}_{stream_id}:{chunk_n}"


def _meta_key(chat_session_id: UUID, stream_id: int) -> str:
    return f"{_PREFIX}_{chat_session_id}_{stream_id}:meta"


def stream_buffer_key_pattern(chat_session_id: UUID) -> str:
    """Glob matching every buffered chunk and meta key of the session's streams."""
    return f"{_PREFIX}_{chat_session_id}_*"


class StreamBufferWriter:
    """Append-only writer for one chat turn. Errors never propagate into the stream
    path — a broken cache downgrades the run to non-resumable (truncated)."""

    def __init__(
        self,
        cache: CacheBackend,
        chat_session_id: UUID,
        stream_id: int,
        delete_on_done: bool = False,
        session_ended: Callable[[], bool] | None = None,
    ) -> None:
        self._cache = cache
        self._chat_session_id = chat_session_id
        self._stream_id = stream_id
        # Content-free incognito runs: completion deletes the run's keys, so a
        # flush racing the session teardown still cleans itself up. Costs
        # post-completion resume.
        self._delete_on_done = delete_on_done
        # Teardown scans the session's keys once. Without this the run keeps
        # writing answer chunks behind it, which then live out the buffer TTL
        # if the run never reaches completion.
        self._session_ended = session_ended
        self._meta = StreamBufferMeta()
        self._truncation_persisted = False
        self._next_truncation_retry_at = 0.0
        self._pending: list[str] = []
        self._pending_bytes = 0
        self._compressed_total = 0
        self._replay_ends = False

    @property
    def stream_id(self) -> int:
        return self._stream_id

    @property
    def truncated(self) -> bool:
        return self._meta.truncated

    def open(self) -> None:
        """Save the empty buffer, so a resume of the published stream finds it
        before the first flush. A cache failure makes the run non-resumable."""
        try:
            self._write_meta(CHAT_STREAM_BUFFER_TTL_S)
        except Exception:
            logger.exception(
                "stream buffer open failed for session %s stream %d; "
                "run continues non-resumable",
                self._chat_session_id,
                self._stream_id,
            )
            self._meta.truncated = True

    def append_line(self, line: str) -> None:
        if self._meta.truncated or self._meta.done:
            return
        self._pending.append(line)
        self._pending_bytes += len(line)
        if self._pending_bytes >= _FLUSH_THRESHOLD_BYTES:
            self.flush()

    def flush(self) -> None:
        if self._meta.done:
            return
        if self._meta.truncated:
            self.mark_truncated()
            return
        if not self._pending and not self._replay_ends:
            return
        if self._session_ended is not None and self._session_ended():
            self._pending = []
            self._pending_bytes = 0
            self.mark_done()
            return
        payload = (
            zlib.compress("".join(self._pending).encode("utf-8"))
            if self._pending
            else None
        )
        self._pending = []
        self._pending_bytes = 0
        try:
            if payload is not None:
                if self._compressed_total + len(payload) > CHAT_STREAM_BUFFER_MAX_BYTES:
                    self._meta.truncated = True
                    self._write_meta(CHAT_STREAM_BUFFER_TTL_S)
                    logger.warning(
                        "stream buffer for session %s stream %d exceeded %d bytes; "
                        "marking truncated",
                        self._chat_session_id,
                        self._stream_id,
                        CHAT_STREAM_BUFFER_MAX_BYTES,
                    )
                    return
                self._cache.set(
                    _chunk_key(
                        self._chat_session_id, self._stream_id, self._meta.chunk_count
                    ),
                    payload,
                    ex=CHAT_STREAM_BUFFER_TTL_S,
                )
                self._compressed_total += len(payload)
                self._meta.chunk_count += 1
            if self._replay_ends:
                self._meta.replay_end = self._meta.chunk_count
                self._replay_ends = False
            self._write_meta(CHAT_STREAM_BUFFER_TTL_S)
        except Exception:
            logger.exception(
                "stream buffer flush failed for session %s stream %d; "
                "run continues non-resumable",
                self._chat_session_id,
                self._stream_id,
            )
            self._meta.truncated = True
            try:
                self._write_meta(CHAT_STREAM_BUFFER_TTL_S)
            except Exception:
                logger.exception(
                    "stream buffer meta update failed after flush error for session %s stream %d",
                    self._chat_session_id,
                    self._stream_id,
                )

    def end_replay(self, line: str) -> None:
        """Append the `ReplayEnd` line, end its chunk and record that chunk as
        the end of the replay in the same metadata write, so a reader that gets
        the chunk also gets the end of the replay."""
        if self._meta.truncated or self._meta.done:
            return
        self._pending.append(line)
        self._pending_bytes += len(line)
        self._replay_ends = True
        self.flush()

    def mark_truncated(self) -> None:
        """Require persisted-history fallback when stream delivery loses data."""
        if self._meta.done or self._truncation_persisted:
            return
        if time.monotonic() < self._next_truncation_retry_at:
            return
        self._meta.truncated = True
        self._pending.clear()
        self._pending_bytes = 0
        try:
            self._write_meta(CHAT_STREAM_BUFFER_TTL_S)
        except Exception:
            logger.exception(
                "stream buffer truncation update failed for session %s stream %d",
                self._chat_session_id,
                self._stream_id,
            )

    def mark_done(self) -> None:
        if self._delete_on_done:
            if self._meta.done:
                return
            self._meta.done = True
            try:
                self._cache.delete(_meta_key(self._chat_session_id, self._stream_id))
                for chunk_n in range(self._meta.chunk_count):
                    self._cache.delete(
                        _chunk_key(self._chat_session_id, self._stream_id, chunk_n)
                    )
            except Exception:
                logger.exception(
                    "stream buffer deletion failed for session %s stream %d",
                    self._chat_session_id,
                    self._stream_id,
                )
            return
        self.flush()
        if self._meta.done:
            return
        self._meta.done = True
        try:
            self._write_meta(CHAT_STREAM_BUFFER_DONE_TTL_S)
            for chunk_n in range(self._meta.chunk_count):
                self._cache.expire(
                    _chunk_key(self._chat_session_id, self._stream_id, chunk_n),
                    CHAT_STREAM_BUFFER_DONE_TTL_S,
                )
        except Exception:
            logger.exception(
                "stream buffer done-marking failed for session %s stream %d",
                self._chat_session_id,
                self._stream_id,
            )

    def _write_meta(self, ttl: int) -> None:
        if self._meta.truncated:
            self._next_truncation_retry_at = (
                time.monotonic() + _TRUNCATION_RETRY_INTERVAL_S
            )
        self._cache.set(
            _meta_key(self._chat_session_id, self._stream_id),
            self._meta.model_dump_json(),
            ex=ttl,
        )
        self._truncation_persisted = self._meta.truncated


def read_stream_chunks(
    cache: CacheBackend,
    chat_session_id: UUID,
    stream_id: int,
    cursor: int,
    max_chunks: int | None = None,
    stop_at_replay_end: bool = False,
) -> StreamChunkRead | None:
    """Read buffered stream blocks from ``cursor``. Returns None when no buffer
    exists for the stream (never started, or fully expired). ``max_chunks`` bounds
    memory per call — a capped read may return ``done=True`` with chunks still
    pending, so callers must re-read until ``blocks`` comes back empty.
    ``stop_at_replay_end`` ends a read that starts in the replay of a
    continued response at the end of that replay."""
    meta_raw = cache.get(_meta_key(chat_session_id, stream_id))
    if meta_raw is None:
        return None
    try:
        meta = StreamBufferMeta.model_validate_json(
            meta_raw.decode("utf-8") if isinstance(meta_raw, bytes) else str(meta_raw)
        )
    except (ValidationError, UnicodeDecodeError):
        logger.warning(
            "stream buffer meta corrupt for session %s stream %d; treating as missing",
            chat_session_id,
            stream_id,
        )
        return None

    blocks: list[str] = []
    chunk_n = cursor
    gap = meta.truncated
    end = (
        meta.replay_end
        if stop_at_replay_end
        and meta.replay_end is not None
        and cursor < meta.replay_end
        else meta.chunk_count
    )
    while chunk_n < end:
        if max_chunks is not None and len(blocks) >= max_chunks:
            break
        raw = cache.get(_chunk_key(chat_session_id, stream_id, chunk_n))
        if raw is None or not isinstance(raw, bytes):
            gap = True
            break
        try:
            blocks.append(zlib.decompress(raw).decode("utf-8"))
        except (zlib.error, UnicodeDecodeError):
            logger.warning(
                "stream buffer chunk decode failed for session %s stream %d chunk %d",
                chat_session_id,
                stream_id,
                chunk_n,
            )
            gap = True
            break
        chunk_n += 1

    return StreamChunkRead(
        blocks=blocks,
        next_cursor=chunk_n,
        chunk_count=meta.chunk_count,
        done=meta.done,
        gap=gap,
        replay_end=meta.replay_end,
    )


class _StreamStatus(str, Enum):
    DONE = "done"


class ChatStream(Iterator[AnswerStreamPart]):
    """Buffer live packets until consumed; closing detaches only the reader."""

    def __init__(self) -> None:
        # Each item with whether it is short to serialize.
        self._queue: NotifyingQueue[tuple[AnswerStreamPart | _StreamStatus, bool]] = (
            NotifyingQueue()
        )
        self._lock = threading.Lock()
        self._closed = False

    def publish(
        self, item: AnswerStreamPart | _StreamStatus, *, is_short: bool = False
    ) -> None:
        with self._lock:
            if self._closed:
                return
            self._queue.put_nowait((item, is_short))

    @property
    def is_ready(self) -> bool:
        """Whether the next read returns at once."""
        return not self._queue.empty()

    def pause(self) -> StreamPause:
        """The wait of an HTTP body for the next packet or heartbeat."""
        return StreamPause(
            CHAT_HEARTBEAT_INTERVAL_S, self._queue.notify, self._next_is_short
        )

    def _next_is_short(self) -> bool:
        head = self._queue.peek()
        return head is None or head[1]

    def __next__(self) -> AnswerStreamPart:
        try:
            item, _ = self._queue.get(timeout=CHAT_HEARTBEAT_INTERVAL_S)
        except queue.Empty:
            return heartbeat_packet()
        if item is _StreamStatus.DONE:
            self.close()
            raise StopIteration
        return item

    def close(self) -> None:
        with self._lock:
            self._closed = True
            while True:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break
            self._queue.put_nowait((_StreamStatus.DONE, False))


class ChatDelivery:
    """Own live packets and replay storage for one chat turn.

    One worker delivers agent events to packet producers and flushes replay batches.
    Direct control packets use the same publication lock to preserve replay order.
    """

    def __init__(
        self,
        buffer: StreamBufferWriter | None,
        *,
        query_observation: QueryObservation | None = None,
    ) -> None:
        self._query_observation = query_observation
        self.reader = ChatStream()
        self.finished: Future[None] = Future()
        self._buffer = buffer
        # Each line with whether it ends a replayed response's saved output.
        self._pending_replay: list[tuple[str, bool]] = []
        self._pending_replay_bytes = 0
        self._finished = threading.Event()
        self._closing = False
        self._live_gap_reported = False
        self._replay_unavailable = threading.Event()
        self._publish_lock = threading.RLock()
        self.events = EventDispatcher(flush=self._flush_replay)

    @property
    def is_closing(self) -> bool:
        with self._publish_lock:
            return self._closing

    def publish(self, item: AnswerStreamPart) -> None:
        line = (
            get_json_line(item.model_dump())
            if self._buffer is not None and not self._replay_unavailable.is_set()
            else None
        )
        # Concurrent model writers must produce the same order in both destinations.
        with self._publish_lock:
            if self._finished.is_set():
                return
            if self._query_observation is not None:
                self._query_observation.observe_packet(item)
            self.reader.publish(
                item, is_short=line is not None and len(line) <= _SHORT_LINE_CHARS
            )
            if line is None or self._replay_unavailable.is_set():
                return
            pending_bytes = self._pending_replay_bytes + len(line.encode("utf-8"))
            if pending_bytes > _REPLAY_BACKLOG_MAX_BYTES:
                logger.warning(
                    "Chat cache delivery exceeded its %d-byte backlog limit",
                    _REPLAY_BACKLOG_MAX_BYTES,
                )
                self._replay_unavailable.set()
                self._pending_replay.clear()
                self._pending_replay_bytes = 0
                return
            self._pending_replay.append(
                (line, isinstance(item, Packet) and isinstance(item.obj, ReplayEnd))
            )
            self._pending_replay_bytes = pending_bytes
            flush_replay = pending_bytes >= _FLUSH_THRESHOLD_BYTES
        # Control publishers must not wait for cache I/O.
        if flush_replay and self.events.is_dispatch_thread:
            self._flush_replay(False)

    def report_gap(self) -> None:
        with self._publish_lock:
            if self._live_gap_reported:
                return
            self._live_gap_reported = True
            self._replay_unavailable.set()
            self._pending_replay.clear()
            self._pending_replay_bytes = 0
            error = StreamingError(
                error="The live stream is incomplete. Reload this conversation.",
                error_code="STREAM_GAP",
                is_retryable=True,
            )
            if self._query_observation is not None:
                self._query_observation.observe_packet(error)
            self.reader.publish(error)

    def finish(self) -> None:
        with self._publish_lock:
            if self._closing:
                return
            self._closing = True
        try:
            self.events.close()
        except Exception:
            logger.exception("Chat delivery could not finalize")
            self.report_gap()
            self._flush_replay(final=True)
            return
        if not self.events.has_pending_events:
            self._finish_live()

    def _finish_live(self) -> None:
        with self._publish_lock:
            if self._finished.is_set():
                return
            self._finished.set()
        if self._query_observation is not None:
            self._query_observation.finish()
        self.reader.publish(_StreamStatus.DONE)

    def _flush_replay(self, final: bool) -> None:
        with self._publish_lock:
            if self.finished.done():
                return
            # Seal publication before taking the final replay batch.
            if final:
                self._finish_live()
            lines = self._pending_replay
            self._pending_replay = []
            self._pending_replay_bytes = 0
        # Cache I/O must leave control and error packet producers free to publish.
        buffer = self._buffer
        try:
            if buffer is not None:
                for line, ends_replay in lines:
                    if self._replay_unavailable.is_set():
                        break
                    if ends_replay:
                        buffer.end_replay(line)
                    else:
                        buffer.append_line(line)
                if self._replay_unavailable.is_set() and not buffer.truncated:
                    buffer.mark_truncated()
                buffer.flush()
                if buffer.truncated:
                    self._replay_unavailable.set()
        except Exception:
            logger.exception("Chat cache delivery failed")
            self._replay_unavailable.set()
        if not final:
            return
        try:
            if buffer is not None:
                if self._replay_unavailable.is_set() and not buffer.truncated:
                    buffer.mark_truncated()
                buffer.mark_done()
        except Exception:
            logger.exception("Chat cache delivery could not finalize")
            self._replay_unavailable.set()
        finally:
            self.finished.set_result(None)
