"""The end of a resumed response's replay frames its stream: the buffer ends a
chunk there and records it."""

from uuid import uuid4

from onyx.chat.stream_buffer import (
    _FLUSH_THRESHOLD_BYTES,
    ChatDelivery,
    StreamBufferMeta,
    StreamBufferWriter,
    read_stream_chunks,
)
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    AgentResponseDelta,
    Packet,
    ReplayEnd,
)
from onyx.server.utils import get_json_line
from tests.unit.fakes import FakeCache


def _text(content: str) -> Packet:
    return Packet(
        placement=Placement(turn_index=1), obj=AgentResponseDelta(content=content)
    )


def _replay_end() -> Packet:
    return Packet(placement=Placement(turn_index=0), obj=ReplayEnd())


def test_the_buffer_ends_a_chunk_at_the_replay_end() -> None:
    cache = FakeCache()
    session_id = uuid4()
    delivery = ChatDelivery(StreamBufferWriter(cache, session_id, 42))
    delivery.publish(_text("saved"))
    delivery.publish(_replay_end())
    delivery.publish(_text("live"))
    delivery._flush_replay(final=False)

    read = read_stream_chunks(cache, session_id, 42, 0)
    assert read is not None
    assert read.replay_end == 1
    assert len(read.blocks) == 2
    assert '"replay_end"' in read.blocks[0] and '"live"' not in read.blocks[0]
    assert '"live"' in read.blocks[1]

    in_replay = read_stream_chunks(cache, session_id, 42, 0, stop_at_replay_end=True)
    assert in_replay is not None and in_replay.next_cursor == 1


def test_the_chunk_that_holds_the_replay_end_records_it() -> None:
    """A reader that gets the chunk with `ReplayEnd` also gets the replay end,
    also when that packet fills the chunk."""
    metas: list[StreamBufferMeta] = []

    class RecordingCache(FakeCache):
        def set(
            self, key: str, value: str | bytes | int | float, ex: int | None = None
        ) -> None:
            super().set(key, value, ex=ex)
            if key.endswith(":meta"):
                metas.append(StreamBufferMeta.model_validate_json(self.store[key]))

    cache = RecordingCache()
    session_id = uuid4()
    delivery = ChatDelivery(StreamBufferWriter(cache, session_id, 42))
    # One byte short of a full chunk, so `ReplayEnd` fills it.
    filler = _FLUSH_THRESHOLD_BYTES - len(get_json_line(_text("").model_dump())) - 1
    delivery.publish(_text("s" * filler))
    delivery.publish(_replay_end())
    delivery.publish(_text("live"))
    delivery._flush_replay(final=False)

    assert [meta.replay_end for meta in metas if meta.chunk_count > 0] == [1, 1]
