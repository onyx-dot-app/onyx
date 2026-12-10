"""The end of a resumed response's replay frames its stream: the buffer ends a
chunk there and records it."""

from uuid import uuid4

from onyx.chat.stream_buffer import ChatDelivery, StreamBufferWriter, read_stream_chunks
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    AgentResponseDelta,
    Packet,
    ReplayEnd,
)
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
