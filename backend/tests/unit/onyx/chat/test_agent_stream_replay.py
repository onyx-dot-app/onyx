"""A resumed agent's live stream replays its claimed response as suspended."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from onyx.agents.models import RunStatus
from onyx.chat import agent_stream
from onyx.chat.agent_stream import BackgroundRunStream
from onyx.chat.models import AgentStreamPointer
from onyx.chat.stream_buffer import read_stream_chunks
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import Packet, ReplayEnd
from tests.unit.fakes import FakeCache


@contextmanager
def _session(tenant_id: str) -> Iterator[MagicMock]:  # noqa: ARG001
    yield MagicMock()


def test_a_claimed_response_replays_with_its_unfinished_calls_open() -> None:
    response = SimpleNamespace(status=RunStatus.RUNNING)
    response.model_copy = lambda update: SimpleNamespace(**{**vars(response), **update})
    execution = SimpleNamespace(response=response, presentation={})
    presenter = MagicMock()
    # Only the fields that `_replay_saved` reads; no run or cache is needed.
    stream = object.__new__(BackgroundRunStream)
    stream._response_id = 7
    stream._root_session_id = uuid4()
    stream._presenter = presenter
    stream._lock = threading.Lock()
    stream._buffer = MagicMock()
    with (
        patch.object(agent_stream, "get_session_with_tenant", _session),
        patch.object(
            agent_stream,
            "read_suspended_response_replay",
            return_value=(execution, MagicMock()),
        ),
    ):
        stream._replay_saved("tenant")

    replayed = presenter.replay.call_args.args[0]
    assert replayed.status == RunStatus.SUSPENDED


class _PointerWatchingCache(FakeCache):
    """Records what the buffer holds when the stream pointer is first saved."""

    def __init__(self, agent_id: str) -> None:
        super().__init__()
        self._agent_id = agent_id
        self.blocks_at_pointer: list[str] | None = None

    def set(
        self,
        key: str,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> None:
        super().set(key, value, ex=ex)
        if key.startswith("chatagentstream_") and self.blocks_at_pointer is None:
            pointer = AgentStreamPointer.model_validate_json(self.store[key])
            read = read_stream_chunks(self, UUID(self._agent_id), pointer.stream_id, 0)
            self.blocks_at_pointer = read.blocks if read is not None else []


def test_a_resumed_agent_stream_holds_its_saved_output_before_readers_find_it() -> None:
    agent_id = str(uuid4())
    cache = _PointerWatchingCache(agent_id)
    run = MagicMock()
    run.id = "7"
    run.agent_id = agent_id
    run.snapshot.return_value = SimpleNamespace(steps=[object()])

    def replay_saved(self: BackgroundRunStream, _tenant_id: str) -> None:
        self._write(Packet(placement=Placement(turn_index=0), obj=ReplayEnd()))

    with patch.object(BackgroundRunStream, "_replay_saved", replay_saved):
        stream = BackgroundRunStream(cache, "tenant", uuid4(), run, {})
    stream.close()

    assert cache.blocks_at_pointer is not None
    assert any('"replay_end"' in block for block in cache.blocks_at_pointer)
