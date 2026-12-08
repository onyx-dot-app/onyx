from unittest.mock import MagicMock

from slack_sdk import WebClient

from onyx.chat.models import (
    AnswerStreamPart,
    ChatResponseOutcome,
    ChatResponseSnapshot,
    PersistenceStatus,
)
from onyx.server.query_and_chat.models import MessageResponseIDInfo
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    AgentResponseDelta,
    AgentResponseStart,
    OverallStop,
    Packet,
    PacketObj,
)

MESSAGE_ID = 7


def packet(
    obj: PacketObj, turn: int = 0, tab: int = 0, sub: int | None = None
) -> Packet:
    return Packet(
        placement=Placement(turn_index=turn, tab_index=tab, sub_turn_index=sub),
        obj=obj,
    )


def turn_parts(
    *texts: str,
    before: list[AnswerStreamPart] | None = None,
    stop_reason: str = "finished",
) -> list[AnswerStreamPart]:
    return [
        MessageResponseIDInfo(
            user_message_id=MESSAGE_ID - 1,
            reserved_assistant_message_id=MESSAGE_ID,
            mentions=[],
        ),
        *(before or []),
        packet(AgentResponseStart(), turn=9),
        *(packet(AgentResponseDelta(content=text), turn=9) for text in texts),
        packet(OverallStop(stop_reason=stop_reason)),
    ]


def chat_outcome(answer: str) -> ChatResponseOutcome:
    return ChatResponseOutcome(
        response=ChatResponseSnapshot(
            answer=answer,
            reasoning=None,
            request_params=None,
            citation_to_doc={},
            tool_calls=[],
            is_clarification=False,
            all_search_docs={},
            pre_answer_processing_time=None,
            response=None,
            cancelled=False,
        ),
        persistence_status=PersistenceStatus.SAVED,
    )


def slack_client() -> MagicMock:
    client = MagicMock(spec=WebClient)
    client.token = "xoxb-test"
    return client


def api_calls(client: MagicMock) -> list[str]:
    return [name for name, _args, _kwargs in client.method_calls]
