"""Chat's v2 wire: the v1 packet stream as ACP updates.

A client that sends ``protocol_version=2`` gets each streamed object as an
ACP-shaped update instead of a v1 packet:

- Answer text is an ``agent_message_chunk``; reasoning is an
  ``agent_thought_chunk``.
- A tool's start packet opens a ``tool_call``; every later packet at the same
  placement is a ``tool_call_update`` carrying that packet in
  ``_meta.onyx.packet``, and its ``section_end`` closes the call (``failed``
  after an ``error``). No v1 data is dropped, so a client can render tool
  bodies from the packets while typed payloads replace them tool by tool.
- Anything else (session ids, citations, stop, errors outside a call) is an
  ``_onyx/<type>`` extension notification with the v1 object as ``params``.
  ``message_start`` is one too, for its documents and timing, before its text.
  ``stop`` closes the calls still open before its notification: ``failed``
  when the user stopped (with ``cancelled``) or a deadline cut them off. A
  terminal stream error closes them as ``failed`` too.

Every update carries ``_meta.onyx.version = 2``. v1 stays the default and is
unchanged; this only re-shapes what the chat pipeline already yields.
"""

from collections.abc import Iterator
from typing import Any

from onyx.chat.renderer import CODE_ARGUMENT_TOOLS
from onyx.tools.tool_implementations.images.image_generation_tool import (
    ImageGenerationTool,
)

ONYX_CHAT_WIRE_VERSION = 2

# A tool's start packet: its ACP kind and title.
_TOOL_STARTS: dict[str, tuple[str, str]] = {
    "search_tool_start": ("search", "Searching"),
    "open_url_start": ("fetch", "Reading"),
    "image_generation_start": ("other", "Generating images"),
    "python_tool_start": ("execute", "Running Python"),
    "custom_tool_start": ("other", "Running tool"),
    "file_reader_start": ("read", "Reading file"),
    "postgres_tool_start": ("search", "Querying knowledge base"),
    "publish_files_start": ("other", "Publishing files"),
    "memory_tool_start": ("edit", "Updating memory"),
    "memory_tool_no_access": ("edit", "Memory"),
    "deep_research_plan_start": ("think", "Generating plan"),
    "research_agent_start": ("other", "Researching"),
    "code_mode_start": ("execute", "Running code"),
    "exec_command_start": ("execute", "Running command"),
    "write_stdin_start": ("execute", "Sending input"),
    "apply_patch_start": ("edit", "Editing files"),
}

# A pre-start packet (.agents/feature-map/components/streaming-protocol.md)
# opens its call before the call's start packet: its ACP kind and title until
# the start renames the call. Streamed code has its own.
_PRE_STARTS: dict[str, tuple[str, str]] = {
    "tool_call_argument_delta": ("other", "Running tool"),
    "file_tool_progress": ("edit", "Editing files"),
}
_CODE_ARGUMENTS = ("execute", "Writing code")
# The calls whose streamed arguments open them with their own start's title.
_ARGUMENT_STARTS: dict[str, tuple[str, str]] = {
    ImageGenerationTool.NAME: _TOOL_STARTS["image_generation_start"],
}

_MESSAGE_TYPES = {"message_start", "message_delta"}
_REASONING_TYPES = {"reasoning_start", "reasoning_delta", "reasoning_done"}


def _onyx_meta(**fields: Any) -> dict[str, Any]:
    return {"onyx": {"version": ONYX_CHAT_WIRE_VERSION, **fields}}


def _call_id(placement: dict[str, Any]) -> str:
    """The id the frontend's chat adapter uses: ``tc:<turn>-<tab>[/<sub>]``."""
    call_id = f"tc:{placement.get('turn_index', 0)}-{placement.get('tab_index', 0)}"
    sub = placement.get("sub_turn_index")
    return f"{call_id}/{sub}" if sub is not None else call_id


def _reports_failure(packet_type: str, packet: dict[str, Any]) -> bool:
    """Whether a packet inside a call says the call failed. Code mode and
    sandbox results report it themselves, before the call's section ends."""
    if packet_type == "error":
        return True
    if packet_type == "code_mode_delta":
        return packet.get("status") == "failed" or bool(packet.get("error"))
    if packet_type == "postgres_tool_documents":
        # An empty error is a failure whose text is withheld.
        return packet.get("error") is not None
    if packet_type == "python_tool_delta":
        exit_code = packet.get("exit_code")
        return type(exit_code) is int and exit_code != 0
    if packet_type in (
        "exec_end",
        "apply_patch_end",
        "publish_files_end",
        "custom_tool_delta",
    ):
        return bool(packet.get("error"))
    return False


class ChatAcpTranslator:
    """Turns chat's streamed objects (already dumped to dicts) into ACP
    updates. Holds the open tool calls, keyed by their placement."""

    def __init__(self) -> None:
        # Open tool calls: id -> whether an error arrived for it.
        self._open: dict[str, bool] = {}

    def translate(self, obj: dict[str, Any]) -> Iterator[dict[str, Any]]:
        packet = obj.get("obj")
        placement = obj.get("placement")
        if not isinstance(packet, dict) or not isinstance(placement, dict):
            # Not a packet: a session id, a message id, a stream error. A
            # stream error ends the stream, so the calls still open failed.
            if "error" in obj:
                yield from self._close_open(failed=True)
                yield self._notice(obj, "error")
                return
            yield self._notice(obj)
            return

        packet_type = packet.get("type")
        if not isinstance(packet_type, str):
            yield self._notice(obj)
            return

        if packet_type == "message_start":
            # It carries the answer's documents and timing, which ACP has no
            # field for; the notice keeps them.
            yield self._notice(obj, packet_type)
        if packet_type in _MESSAGE_TYPES or packet_type in _REASONING_TYPES:
            yield from self._text(packet_type, packet, placement)
            return

        if packet_type == "stop":
            # The stream's end, whatever its placement: close the calls still
            # open, then report the stop.
            stop_reason = packet.get("stop_reason")
            cancelled = stop_reason == "user_cancelled"
            # A user stop or a deadline interrupted the calls still open.
            yield from self._close_open(
                failed=cancelled or stop_reason == "timed_out", cancelled=cancelled
            )
            yield self._notice(obj, packet_type)
            return

        call_id = _call_id(placement)
        opening = _TOOL_STARTS.get(packet_type) or _PRE_STARTS.get(packet_type)
        if call_id not in self._open and opening is not None:
            tool_type = (
                packet.get("tool_type")
                if packet_type == "tool_call_argument_delta"
                else None
            )
            kind, title = (
                _CODE_ARGUMENTS
                if tool_type in CODE_ARGUMENT_TOOLS
                else _ARGUMENT_STARTS.get(str(tool_type), opening)
            )
            self._open[call_id] = False
            yield {
                "sessionUpdate": "tool_call",
                "toolCallId": call_id,
                "kind": kind,
                "title": title,
                "status": "in_progress",
                "_meta": _onyx_meta(packet=packet, placement=placement),
            }
            return

        if call_id in self._open:
            if _reports_failure(packet_type, packet):
                self._open[call_id] = True
            update: dict[str, Any] = {
                "sessionUpdate": "tool_call_update",
                "toolCallId": call_id,
                "_meta": _onyx_meta(packet=packet, placement=placement),
            }
            if packet_type in _TOOL_STARTS:
                # The start of a call that a pre-start packet opened.
                update["kind"], update["title"] = _TOOL_STARTS[packet_type]
            if packet_type == "section_end":
                failed = self._open.pop(call_id)
                update["status"] = "failed" if failed else "completed"
            yield update
            return

        # A packet outside any tool call (stop, a top-level error, citations).
        yield self._notice(obj, packet_type)

    def _close_open(
        self, failed: bool, cancelled: bool = False
    ) -> Iterator[dict[str, Any]]:
        """Closes every open call: ``failed`` when ``failed`` is set or an
        error arrived for the call, otherwise ``completed``."""
        for open_id in list(self._open):
            had_error = self._open.pop(open_id)
            yield {
                "sessionUpdate": "tool_call_update",
                "toolCallId": open_id,
                "status": "failed" if failed or had_error else "completed",
                "_meta": _onyx_meta(**({"cancelled": True} if cancelled else {})),
            }

    def _text(
        self, packet_type: str, packet: dict[str, Any], placement: dict[str, Any]
    ) -> Iterator[dict[str, Any]]:
        text = packet.get("content") if packet_type in _MESSAGE_TYPES else None
        if packet_type in _REASONING_TYPES:
            text = packet.get("reasoning")
        if not isinstance(text, str) or not text:
            return
        yield {
            "sessionUpdate": (
                "agent_message_chunk"
                if packet_type in _MESSAGE_TYPES
                else "agent_thought_chunk"
            ),
            "content": {"type": "text", "text": text},
            "_meta": _onyx_meta(placement=placement),
        }

    @staticmethod
    def _notice(obj: dict[str, Any], packet_type: str | None = None) -> dict[str, Any]:
        name = packet_type or obj.get("type") or "info"
        return {
            "method": f"_onyx/{name}",
            "params": obj,
            "_meta": _onyx_meta(),
        }
