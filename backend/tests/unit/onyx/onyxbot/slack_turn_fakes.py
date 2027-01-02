from typing import Any
from unittest.mock import MagicMock

from slack_sdk import WebClient

from onyx.chat.models import (
    AnswerStreamPart,
    ChatResponseOutcome,
    ChatResponseSnapshot,
    PersistenceStatus,
)
from onyx.onyxbot.slack.models import SlackMessageInfo, ThreadMessage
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
THREAD_TS = "1700000000.000100"


def message_info(**overrides: Any) -> SlackMessageInfo:
    fields: dict[str, Any] = {
        "thread_messages": [ThreadMessage(message="question?", sender="User")],
        "channel_to_respond": "C123",
        "msg_to_respond": THREAD_TS,
        "thread_to_respond": THREAD_TS,
        "sender_id": "U123",
        "email": "user@test.com",
        "bypass_filters": True,
        "is_slash_command": False,
        "is_bot_dm": False,
    }
    return SlackMessageInfo.model_validate({**fields, **overrides})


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


def posted_text(client: MagicMock) -> str:
    """The text and blocks of every message the bot posted."""
    calls = (
        client.chat_postMessage.call_args_list
        + client.chat_postEphemeral.call_args_list
    )
    return str(
        [
            [call.kwargs["text"], *(b.to_dict() for b in call.kwargs["blocks"] or [])]
            for call in calls
        ]
    )
