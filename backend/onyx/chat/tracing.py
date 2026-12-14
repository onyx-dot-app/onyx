"""One trace for each user message.

The work that answers a message can run in parts: the turn that starts the
answer, then turns that resume its parked response, answer its agents'
results, or host its agents. Each part can run on another pod. The first part
records the message's trace, and each later part records a trace that
continues it (`Trace.root_trace_id`), so exporters show one trace.
"""

import uuid
from collections.abc import Sequence
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from onyx.configs.constants import MessageType
from onyx.db.models import ChatMessage
from onyx.tracing.framework.create import ChatTraceMetadata, trace
from onyx.tracing.framework.traces import Trace

_MESSAGE_TRACE_NAMESPACE = uuid.UUID("5d0f4f0e-5c43-4b0a-9a8e-2f1d6c3b7a91")


class MessageTrace(BaseModel):
    """The trace of the user message that a turn's work answers."""

    model_config = ConfigDict(frozen=True)

    # The same for every part of the message's work.
    trace_id: str
    # True for every part but the first.
    continues: bool


def message_answer_id(branch: Sequence[ChatMessage]) -> int | None:
    """The response that answers the latest user message on `branch`, a
    turn's chat history, or None when the turn reserves that response itself.
    Its ID identifies the message's work, so a regenerated answer gets its
    own trace."""
    for index in range(len(branch) - 1, -1, -1):
        if branch[index].message_type == MessageType.USER:
            return branch[index + 1].id if index + 1 < len(branch) else None
    return None


def message_trace(
    chat_session_id: UUID, answer_id: int, *, continues: bool
) -> MessageTrace:
    seed = f"{chat_session_id}:{answer_id}"
    return MessageTrace(
        trace_id=f"trace_{uuid.uuid5(_MESSAGE_TRACE_NAMESPACE, seed).hex}",
        continues=continues,
    )


def chat_trace(
    message: MessageTrace, *, chat_session_id: UUID, user_id: str | None
) -> Trace:
    """A trace for one part of a message's work."""
    return trace(
        "chat",
        trace_id=None if message.continues else message.trace_id,
        root_trace_id=message.trace_id if message.continues else None,
        group_id=str(chat_session_id),
        metadata=ChatTraceMetadata(
            chat_session_id=str(chat_session_id), user_id=user_id
        ).model_dump(),
    )
