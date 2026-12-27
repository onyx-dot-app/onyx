"""A response's context compaction reaches the chat stream."""

from onyx.agents.events import ContextCompactedEvent
from onyx.chat.emitter import Emitter
from onyx.chat.presentation import ResponsePresenter
from onyx.server.query_and_chat.streaming_models import ContextCompaction, Packet


def test_only_the_top_level_response_streams_its_compaction() -> None:
    live: list[Packet] = []
    presenter = ResponsePresenter(Emitter(live.append))

    presenter.consume(ContextCompactedEvent(run_id="child", parent_run_id="root"))
    assert live == []

    presenter.consume(ContextCompactedEvent(run_id="root"))
    assert [type(packet.obj) for packet in live] == [ContextCompaction]
