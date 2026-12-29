"""A shared chat shows the steps that read Library files without their text."""

import json

from pydantic import JsonValue

from onyx.server.query_and_chat import chat_backend
from onyx.server.query_and_chat.streaming_models import (
    CodeModeDelta,
    CustomToolDelta,
    ExecEnd,
    ExecOutputDelta,
    Packet,
    Placement,
    ToolApprovalRequest,
)
from onyx.tools.tool_implementations.sandbox.models import (
    ARTIFACT_TOOL_NAME,
    FILE_PLACE_TOOL_NAMES,
    FILE_TEXT_RESULT_KEYS,
    FILE_TEXT_TOOL_NAMES,
    LIBRARY_FIND_TOOL_NAME,
    LIBRARY_READ_TOOL_NAME,
    LIBRARY_SEARCH_TOOL_NAME,
    FindMatch,
    LibrarySearchHit,
    ReadText,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    ArtifactTool,
    LibraryFindTool,
    LibraryManageLibraryTool,
    LibraryReadTool,
    LibrarySearchTool,
)

_SECRET = "the private text"
_FILE = {"library_file_id": "f1", "file_name": "plan.md", "path": "/plan.md"}
_RESULTS: dict[str, JsonValue] = {
    LIBRARY_READ_TOOL_NAME: {
        "items": [{"file": _FILE, "start_line": 1, "end_line": 1, "text": _SECRET}]
    },
    LIBRARY_FIND_TOOL_NAME: {
        "items": [
            {
                "file": _FILE,
                "matches": [
                    {"line": 2, "text": _SECRET, "before": [_SECRET], "after": []}
                ],
            }
        ]
    },
    LIBRARY_SEARCH_TOOL_NAME: {
        "results": [{"file": _FILE, "snippets": [_SECRET]}],
        "complete": True,
    },
    ARTIFACT_TOOL_NAME: {
        "items": [{"file": _FILE, "start_line": 1, "end_line": 1, "text": _SECRET}]
    },
}


def _packet(tool_name: str, data: JsonValue) -> Packet:
    return Packet(
        placement=Placement(turn_index=0),
        obj=CustomToolDelta(tool_name=tool_name, response_type="json", data=data),
    )


def test_the_names_and_keys_match_the_tools_and_results() -> None:
    assert FILE_TEXT_TOOL_NAMES == {
        ArtifactTool.NAME,
        LibraryReadTool.NAME,
        LibraryFindTool.NAME,
        LibrarySearchTool.NAME,
    }
    fields = (
        set(ReadText.model_fields)
        | set(FindMatch.model_fields)
        | set(LibrarySearchHit.model_fields)
    )
    assert FILE_TEXT_RESULT_KEYS <= fields


def test_a_shared_view_shows_no_text_of_a_read_file() -> None:
    for tool_name, result in _RESULTS.items():
        # The timeline gives a tool's result as its JSON text.
        for data in (result, json.dumps(result)):
            redacted = chat_backend._redact_shared_packet(_packet(tool_name, data))
            assert isinstance(redacted.obj, CustomToolDelta)
            assert isinstance(redacted.obj.data, type(data))
            shown = json.dumps(redacted.obj.data)
            assert _SECRET not in shown, tool_name
            # The step still names the file it read.
            assert "plan.md" in shown, tool_name


def test_a_spilled_result_and_a_live_stream_hide_the_text_too() -> None:
    spilled = chat_backend._redact_shared_packet(
        _packet(LIBRARY_READ_TOOL_NAME, f"head {_SECRET} tail")
    )
    assert isinstance(spilled.obj, CustomToolDelta)
    assert spilled.obj.data == chat_backend.SHARED_FILE_TEXT_NOTE

    line = json.dumps(
        _packet(LIBRARY_READ_TOOL_NAME, _RESULTS[LIBRARY_READ_TOOL_NAME]).model_dump()
    )
    assert _SECRET not in chat_backend._redact_shared_lines(line + "\n")


def test_other_tools_keep_their_output() -> None:
    packet = _packet("library_list", {"files": [{"text": "a listed name"}]})
    assert chat_backend._redact_shared_packet(packet) == packet


def test_a_shared_view_shows_no_output_of_a_program() -> None:
    """A program can print or return the text that its functions read."""
    for delta in (
        CodeModeDelta(stdout=_SECRET),
        CodeModeDelta(result=_SECRET, status="completed"),
        CodeModeDelta(error=_SECRET, status="failed"),
    ):
        packet = Packet(placement=Placement(turn_index=0), obj=delta)
        redacted = chat_backend._redact_shared_packet(packet)
        assert isinstance(redacted.obj, CodeModeDelta)
        assert _SECRET not in redacted.obj.model_dump_json()
        assert chat_backend.SHARED_PROGRAM_OUTPUT_NOTE in redacted.obj.model_dump_json()
        assert redacted.obj.status == delta.status
        line = json.dumps(packet.model_dump()) + "\n"
        assert _SECRET not in chat_backend._redact_shared_lines(line)


def test_a_shared_view_shows_no_folder_or_chat_of_an_approval_card() -> None:
    assert FILE_PLACE_TOOL_NAMES == {ArtifactTool.NAME, LibraryManageLibraryTool.NAME}
    for tool_name in FILE_PLACE_TOOL_NAMES:
        packet = Packet(
            placement=Placement(turn_index=0),
            obj=ToolApprovalRequest(
                approval_id="a1",
                tool_call_id="c1",
                tool_name=tool_name,
                display_name="Delete plan.md",
                arguments={"Delete": [f"plan.md from My files / {_SECRET}"]},
            ),
        )
        redacted = chat_backend._redact_shared_packet(packet)
        assert _SECRET not in redacted.model_dump_json()
        line = json.dumps(packet.model_dump()) + "\n"
        assert _SECRET not in chat_backend._redact_shared_lines(line)


def test_a_shared_view_shows_no_output_of_a_command() -> None:
    """A command can print a Library file that the chat copied to its VM."""
    for obj in (
        ExecOutputDelta(text=_SECRET),
        ExecEnd(output=_SECRET, exit_code=0),
        ExecEnd(error=_SECRET),
    ):
        packet = Packet(placement=Placement(turn_index=0), obj=obj)
        redacted = chat_backend._redact_shared_packet(packet)
        assert _SECRET not in redacted.model_dump_json()
        line = json.dumps(packet.model_dump()) + "\n"
        assert _SECRET not in chat_backend._redact_shared_lines(line)
        if isinstance(obj, ExecEnd) and isinstance(redacted.obj, ExecEnd):
            assert redacted.obj.exit_code == obj.exit_code
            shown = redacted.obj.output or redacted.obj.error
            assert shown == chat_backend.SHARED_COMMAND_OUTPUT_NOTE
