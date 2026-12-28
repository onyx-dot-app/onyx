"""The ACP translation of calls whose pre-start packets precede their start."""

from typing import Any

import pytest

from onyx.server.query_and_chat.acp_stream import ChatAcpTranslator
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    ApplyPatchStart,
    CodeModeStart,
    FileToolProgress,
    Packet,
    PacketObj,
    PostgresToolDocuments,
    PostgresToolStart,
    PythonToolDelta,
    PythonToolStart,
    SectionEnd,
    ToolCallArgumentDelta,
)


def test_file_tool_progress_opens_the_call_that_its_start_continues() -> None:
    translator = ChatAcpTranslator()

    def translate(obj: PacketObj) -> list[dict[str, Any]]:
        packet = Packet(placement=Placement(turn_index=0), obj=obj)
        return list(translator.translate(packet.model_dump(mode="json")))

    [opened] = translate(FileToolProgress(tool_name="write", paths=[]))
    assert {
        key: opened[key] for key in ("sessionUpdate", "kind", "title", "status")
    } == {
        "sessionUpdate": "tool_call",
        "kind": "edit",
        "title": "Editing files",
        "status": "in_progress",
    }
    call_id = opened["toolCallId"]

    # Later progress updates the open call; only the start names it again.
    [progress] = translate(FileToolProgress(tool_name="write", paths=["a.md"]))
    assert progress["sessionUpdate"] == "tool_call_update"
    assert progress["toolCallId"] == call_id
    assert "title" not in progress
    [started] = translate(ApplyPatchStart(patch="", tool_name="write"))
    assert (started["toolCallId"], started["title"]) == (call_id, "Editing files")
    [ended] = translate(SectionEnd())
    assert (ended["toolCallId"], ended["status"]) == (call_id, "completed")


def test_streamed_code_opens_a_call_that_its_start_renames() -> None:
    tool_type, start, title = (
        "execute_code",
        CodeModeStart(code="print(1)"),
        "Running code",
    )
    translator = ChatAcpTranslator()

    def translate(obj: PacketObj) -> list[dict[str, Any]]:
        packet = Packet(placement=Placement(turn_index=0), obj=obj)
        return list(translator.translate(packet.model_dump(mode="json")))

    [opened] = translate(
        ToolCallArgumentDelta(tool_type=tool_type, argument_deltas={"code": "print(1)"})
    )
    assert (opened["sessionUpdate"], opened["kind"], opened["title"]) == (
        "tool_call",
        "execute",
        "Writing code",
    )
    [started] = translate(start)
    assert (started["sessionUpdate"], started["title"]) == (
        "tool_call_update",
        title,
    )


def _end_status(start: PacketObj, result: PacketObj) -> str:
    translator = ChatAcpTranslator()

    def translate(obj: PacketObj) -> list[dict[str, Any]]:
        packet = Packet(placement=Placement(turn_index=0), obj=obj)
        return list(translator.translate(packet.model_dump(mode="json")))

    translate(start)
    translate(result)
    [ended] = translate(SectionEnd())
    return ended["status"]


@pytest.mark.parametrize(
    ("error", "status"),
    [
        ("'limit' must be an integer.", "failed"),
        ("", "failed"),
        (None, "completed"),
    ],
)
def test_knowledge_base_query_ends_by_its_error(error: str | None, status: str) -> None:
    result = PostgresToolDocuments(documents=[], error=error)

    assert _end_status(PostgresToolStart(), result) == status


@pytest.mark.parametrize(
    ("exit_code", "status"),
    [(1, "failed"), (0, "completed"), (None, "completed")],
)
def test_python_run_ends_by_its_exit_code(exit_code: int | None, status: str) -> None:
    result = PythonToolDelta(stdout="", stderr="", file_ids=[], exit_code=exit_code)

    assert _end_status(PythonToolStart(code="exit()"), result) == status
