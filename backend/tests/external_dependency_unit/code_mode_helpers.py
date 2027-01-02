"""Helpers for code mode tests that run the chat flow against the DB."""

import json
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.chat.mention_models import Mention
from onyx.chat.models import AnswerStreamPart
from onyx.chat.process_message import handle_stream_message_objects
from onyx.db.models import ToolCall, User
from onyx.file_store.models import FileDescriptor
from onyx.llm.cancellation import check_cancelled, current_cancellation
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.model_request import ChatCompletionMessage, ToolMessage
from onyx.llm.model_response import (
    ChatCompletionDeltaToolCall,
    Delta,
    ModelResponseStream,
    ResponseFunctionCall,
)
from onyx.llm.models import TextContentPart
from onyx.server.query_and_chat.models import (
    AUTO_PLACE_AFTER_LATEST_MESSAGE,
    SendMessageRequest,
)
from onyx.server.query_and_chat.streaming_models import (
    CodeModeDelta,
    CodeModeStart,
    Packet,
)
from onyx.server.security.models import SSRFProtectionLevel
from onyx.tools.models import ToolOptions
from onyx.tools.tool_implementations.code_mode.models import CodeModeExecutionResult
from onyx.tools.tool_implementations.code_mode.shapes import CodeModeShape
from tests.unit.onyx.agents.fakes import ScriptedLLM

Step = Delta | Callable[[list[ChatCompletionMessage]], Delta]


class ChatLLM(ScriptedLLM):
    """A scripted model for chat flow tests.

    Step `n` starts only after `gates[n]` returns. With `hold_open`, a request
    after the script keeps the response busy until the response is cancelled.
    """

    def __init__(
        self,
        steps: Sequence[Step],
        *,
        gates: dict[int, Callable[[], None]] | None = None,
        hold_open: bool = False,
        family: ToolFamily = ToolFamily.OPENAI,
    ) -> None:
        super().__init__([], max_input_tokens=128000, family=family)
        self.script = list(steps)
        self.gates = gates or {}
        self.hold_open = hold_open

    def stream_raw(
        self, prompt: list[ChatCompletionMessage], *args: Any, **kwargs: Any
    ) -> Iterator[ModelResponseStream]:
        step = len(self.requests)
        if self.hold_open and step >= len(self.script):
            self.requests.append({"prompt": prompt, **kwargs})
            signal = current_cancellation()
            assert signal is not None
            end = time.monotonic() + 60
            while not signal.cancelled and time.monotonic() < end:
                time.sleep(0.05)
            check_cancelled()
            raise AssertionError("The response was not cancelled")
        gate = self.gates.get(step)
        if gate is not None:
            gate()
        reply = self.script[step]
        self.steps = iter([reply if isinstance(reply, Delta) else reply(prompt)])
        yield from super().stream_raw(prompt, *args, **kwargs)


def tool_step(name: str, call_id: str, arguments: dict[str, object]) -> Delta:
    return Delta(
        tool_calls=[
            ChatCompletionDeltaToolCall(
                id=call_id,
                index=0,
                function=ResponseFunctionCall(
                    name=name, arguments=json.dumps(arguments)
                ),
            )
        ]
    )


def code_step(
    shape: CodeModeShape, call_id: str, code: str, **arguments: object
) -> Delta:
    """A call of the shape's run tool."""
    return tool_step(shape.run_name, call_id, {"code": code, **arguments})


def wait_step(
    shape: CodeModeShape, call_id: str, cell_id: int, **arguments: object
) -> Delta:
    """A call of the shape's wait tool."""
    return tool_step(shape.wait_name, call_id, {"cell_id": cell_id, **arguments})


def send(
    chat_session_id: UUID,
    user: User,
    llm: ScriptedLLM,
    message: str,
    *,
    code_mode: bool = True,
    on_part: Callable[[AnswerStreamPart], None] = lambda _part: None,
    tool_options: ToolOptions | None = None,
    file_descriptors: Sequence[FileDescriptor] = (),
    parent_message_id: int | None = AUTO_PLACE_AFTER_LATEST_MESSAGE,
    accepts_follow_ups: bool = False,
    mentions: Sequence[Mention] = (),
) -> list[AnswerStreamPart]:
    """Send a message and read its stream; `on_part` sees each part as it arrives.
    `tool_options` limits the agent's tools; `file_descriptors` attaches
    files; `parent_message_id` picks the message to answer (a branch);
    `accepts_follow_ups` gives the agent its subagent tools, as the web chat
    does; `mentions` names agents with `@`."""
    parts: list[AnswerStreamPart] = []
    with (
        patch("onyx.chat.agent.CODE_MODE_ENABLED", code_mode),
        patch("onyx.chat.execution.CODE_MODE_ENABLED", code_mode),
        patch("onyx.chat.process_message.CODE_MODE_ENABLED", code_mode),
        patch("onyx.chat.process_message.get_llm_for_persona", return_value=llm),
        # The test MCP server listens on loopback, which only Disabled allows.
        patch(
            "onyx.server.features.mcp.ssrf.get_security_settings",
            return_value=MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED),
        ),
    ):
        for part in handle_stream_message_objects(
            new_msg_req=SendMessageRequest(
                message=message,
                chat_session_id=chat_session_id,
                stream=True,
                tool_options=tool_options,
                file_descriptors=list(file_descriptors),
                parent_message_id=parent_message_id,
                accepts_follow_ups=accepts_follow_ups,
                mentions=list(mentions),
            ),
            user=user,
        ):
            parts.append(part)
            on_part(part)
    return parts


def tool_text(prompt: Sequence[ChatCompletionMessage], call_id: str) -> str:
    """The tool result that `prompt` gives the model for `call_id`."""
    [message] = [
        message
        for message in prompt
        if isinstance(message, ToolMessage) and message.tool_call_id == call_id
    ]
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(p.text for p in content if isinstance(p, TextContentPart))


def last_tool_text(llm: ScriptedLLM, call_id: str) -> str:
    """The tool result for `call_id` in the model's last request."""
    return tool_text(llm.requests[-1]["prompt"], call_id)


def saved_cells(
    db_session: Session, chat_session_id: UUID
) -> list[CodeModeExecutionResult]:
    """The saved code mode observations of a chat, in order."""
    db_session.expire_all()
    rows = (
        db_session.query(ToolCall)
        .filter(ToolCall.chat_session_id == chat_session_id)
        .order_by(ToolCall.id)
        .all()
    )
    return [
        row.result.details
        for row in rows
        if row.result is not None
        and isinstance(row.result.details, CodeModeExecutionResult)
    ]


def final_deltas(packets: Sequence[object]) -> list[CodeModeDelta]:
    """The code mode deltas that end an observation or report a closing record."""
    return [
        packet.obj
        for packet in packets
        if isinstance(packet, Packet)
        and isinstance(packet.obj, CodeModeDelta)
        and packet.obj.status is not None
    ]


def code_mode_shape(packets: Sequence[object]) -> list[tuple[str, int, int | None]]:
    """Packet types and placements of the turns that show a code mode block.

    Replay has no streamed tool arguments and sends printed text with the final
    delta, so streamed arguments and stdout-only deltas are left out.
    """
    turns = {
        packet.placement.turn_index
        for packet in packets
        if isinstance(packet, Packet) and isinstance(packet.obj, CodeModeStart)
    }
    return [
        (packet.obj.type, packet.placement.turn_index, packet.placement.sub_turn_index)
        for packet in packets
        if isinstance(packet, Packet)
        and packet.placement.turn_index in turns
        and packet.obj.type != "tool_call_argument_delta"
        and not (isinstance(packet.obj, CodeModeDelta) and packet.obj.status is None)
    ]


def closing_deltas(packets: Sequence[object]) -> list[CodeModeDelta]:
    return [delta for delta in final_deltas(packets) if delta.response_ended]


def assert_cells_released() -> None:
    """No cell driver or nested call thread outlives the response."""
    end = time.monotonic() + 15
    while time.monotonic() < end and code_mode_threads():
        time.sleep(0.1)
    assert not code_mode_threads()


def code_mode_threads() -> list[str]:
    """Names of live cell driver and nested call threads."""
    return [
        thread.name
        for thread in threading.enumerate()
        if thread.name.startswith("code-mode-")
    ]
