"""Saved SDK results render without tool definitions; legacy history keeps its reader."""

import json
from datetime import datetime, timezone

import pytest
from pydantic import BaseModel, JsonValue, ValidationError
from sqlalchemy.orm import Session

from onyx.agents.models import (
    ExecutionStatus,
    RunState,
    RunStatus,
    StepRecord,
    ToolExecutionRecord,
)
from onyx.chat.checkpoint import CHECKPOINT_PAYLOAD_TYPES, CheckpointSerializer
from onyx.chat.models import (
    ChatSearchResult,
    PresentationMode,
    ToolReplayData,
    read_message_rendering,
)
from onyx.chat.presentation import _collect_tool_history, replay_response
from onyx.chat.renderer import ToolRenderer
from onyx.chat.response import response_record
from onyx.configs.constants import DocumentSource, MessageType
from onyx.context.search.models import SavedSearchDoc, SearchDoc, SearchDocsResponse
from onyx.db.chat import translate_db_search_doc_to_saved_search_doc
from onyx.db.enums import IntegrationKind
from onyx.db.models import ChatMessage, StoredToolResult, Tool, ToolCall
from onyx.db.models import SearchDoc as DbSearchDoc
from onyx.llm.models import AssistantMessage, ToolResultMessage
from onyx.llm.models import ToolCall as ModelToolCall
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.session_loading import (
    translate_assistant_message_to_packets,
)
from onyx.server.query_and_chat.streaming_models import (
    AgentResponseDelta,
    MemoryToolDelta,
    MemoryToolNoAccess,
    MemoryToolStart,
    OverallStop,
    PacketException,
    PublishFilesEnd,
    PublishFilesStart,
    PythonToolDelta,
    PythonToolStart,
    ReasoningDelta,
    SearchToolDocumentsDelta,
    SectionEnd,
)
from onyx.tools.models import (
    ChatFile,
    CustomToolCallSummary,
    CustomToolUserFileSnapshot,
    MemoryStepCommand,
    ToolExecutionError,
)
from onyx.tools.tool_implementations.images.image_generation_tool import (
    ImageGenerationTool,
)
from onyx.tools.tool_implementations.sandbox.library_coedit import published_result
from onyx.tools.tool_implementations.sandbox.models import PublishFileArgument
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    ArtifactTool,
    LibraryCreateLibraryFileTool,
    LibraryWriteTool,
)
from onyx.tools.tool_implementations.search.search_tool import SearchTool


@pytest.mark.parametrize(
    "kind", ["search", "custom", "error", "display_error", "no_details"]
)
def test_live_and_saved_tool_cards_share_public_content_without_tool_definition(
    kind: str,
) -> None:
    call = ModelToolCall(
        id="call",
        name="lookup",
        arguments={"queries": ["question"], "requestBody": "private input"},
    )
    details: BaseModel | None
    if kind == "search":
        details = ChatSearchResult(
            queries=["question"],
            sources=["file"],
            time_filter_start=datetime(2025, 1, 1, tzinfo=timezone.utc),
            search_docs=[],
            citation_mapping={},
            staged_files=[ChatFile(filename="private.txt", content=b"private content")],
        )
    elif kind == "custom":
        details = CustomToolCallSummary(
            tool_name="lookup", response_type="json", tool_result={"value": "found"}
        )
    elif kind == "display_error":
        details = ToolExecutionError(message="lookup failed")
    else:
        details = None
    result = ToolResultMessage(
        tool_call_id=call.id,
        tool_name=call.name,
        content="lookup failed" if "error" in kind else "model output",
        details=details,
        is_error="error" in kind,
    )
    renderer = ToolRenderer(call, Placement(turn_index=0), tool_id=1)
    live = renderer.start() + renderer.complete(result)
    response = response_record(
        RunState(
            run_id="run",
            status=RunStatus.COMPLETE,
            steps=[
                StepRecord(
                    message=AssistantMessage(id="run:0", content=[call]),
                    generation_status=ExecutionStatus.COMPLETE,
                    tools={
                        call.id: ToolExecutionRecord(
                            status=ExecutionStatus.COMPLETE, result=result
                        )
                    },
                )
            ],
        )
    )
    stored = response.steps[0].tools[call.id].result
    assert stored is not None
    response.steps[0].tools[call.id].result = StoredToolResult.model_validate_json(
        stored.model_dump_json()
    )
    record = ToolCall(
        id=1,
        tool_id=1,
        tool_call_arguments=call.arguments,
        search_docs=[],
        tool_call_response='{"type":"search_result","queries":["stale"]}',
    )
    restored = replay_response(
        response, {("run:0", call.id): ToolReplayData(tool_id=record.tool_id)}, {}, {}
    )
    assert [
        packet.model_dump()
        for packet in restored
        if not isinstance(packet.obj, OverallStop)
    ] == [packet.model_dump() for packet in live]
    public_json = "".join(packet.model_dump_json() for packet in restored)
    assert "staged_files" not in public_json
    assert "private" not in public_json
    assert "stale" not in public_json
    if kind == "error":
        assert "lookup failed" not in public_json
    if kind == "display_error":
        errors = [
            packet.obj for packet in restored if isinstance(packet.obj, PacketException)
        ]
        assert len(errors) == 1
        assert str(errors[0].exception) == "lookup failed"


@pytest.mark.parametrize(
    ("response_type", "payload"),
    [
        ("json", {"file_ids": ["report"], "other": 1}),
        ("json", {"file_ids": ["report"]}),
        ("image", {"file_ids": ["report"]}),
        ("csv", {"file_ids": ["report"]}),
    ],
)
def test_custom_result_file_type_survives_storage(
    response_type: str, payload: dict[str, JsonValue]
) -> None:
    call = ModelToolCall(id="call", name="custom", arguments={})
    result = ToolResultMessage(
        tool_call_id=call.id,
        tool_name=call.name,
        content="model output",
        details=CustomToolCallSummary(
            tool_name=call.name,
            integration_kind=IntegrationKind.MCP,
            response_type=response_type,
            tool_result=payload,
        ),
    )
    stored = StoredToolResult.model_validate_json(result.model_dump_json())
    assert isinstance(stored.details, CustomToolCallSummary)
    if response_type == "json":
        assert stored.details.tool_result == payload
    else:
        assert isinstance(stored.details.tool_result, CustomToolUserFileSnapshot)
        assert stored.details.tool_result.file_ids == ["report"]
    live_packets = ToolRenderer(call, Placement(turn_index=0)).complete(result)
    saved_packets = ToolRenderer(call, Placement(turn_index=0)).complete(stored)
    assert [packet.model_dump() for packet in saved_packets] == [
        packet.model_dump() for packet in live_packets
    ]


@pytest.mark.parametrize("select_none", [False, True])
def test_saved_search_selection_uses_document_links_without_mutating_result(
    select_none: bool,
) -> None:
    doc = SearchDoc(
        document_id="retrieved",
        chunk_ind=0,
        semantic_identifier="Retrieved document",
        blurb="content",
        source_type=DocumentSource.FILE,
        boost=1,
        hidden=False,
        metadata={},
        match_highlights=[],
    )
    call = ModelToolCall(id="search-1", name=SearchTool.NAME, arguments={})
    result = ToolResultMessage(
        tool_call_id=call.id,
        tool_name=call.name,
        content="result",
        details=SearchDocsResponse(
            search_docs=[doc],
            displayed_docs=[] if select_none else None,
            citation_mapping={},
        ),
    )
    state = RunState(
        run_id="run",
        status=RunStatus.COMPLETE,
        steps=[
            StepRecord(
                message=AssistantMessage(id="message", content=[call]),
                generation_status=ExecutionStatus.COMPLETE,
                tools={
                    call.id: ToolExecutionRecord(
                        status=ExecutionStatus.COMPLETE, result=result
                    )
                },
            )
        ],
    )
    history = _collect_tool_history(state, {call.name: 1})
    assert history.tool_calls[0].search_docs == ([] if select_none else [doc])
    response = response_record(state)
    saved_result = response.steps[0].tools[call.id].result
    assert saved_result is not None
    saved_result = StoredToolResult.model_validate_json(saved_result.model_dump_json())
    response.steps[0].tools[call.id].result = saved_result
    before = saved_result.model_dump_json()
    record = ToolCall(
        tool_id=1,
        search_docs=[]
        if select_none
        else [
            DbSearchDoc(
                id=42,
                document_id=doc.document_id,
                chunk_ind=0,
                semantic_id=doc.semantic_identifier,
                blurb=doc.blurb,
                source_type=doc.source_type,
                boost=1,
                hidden=False,
                doc_metadata={},
                match_highlights=[],
                is_internet=False,
            )
        ],
    )
    packets = replay_response(
        response,
        {
            ("message", call.id): ToolReplayData(
                tool_id=record.tool_id,
                search_docs=[
                    translate_db_search_doc_to_saved_search_doc(doc)
                    for doc in record.search_docs
                ],
            )
        },
        {},
        {},
    )
    documents = [
        doc
        for packet in packets
        if isinstance(packet.obj, SearchToolDocumentsDelta)
        for doc in packet.obj.documents
    ]
    assert [doc.document_id for doc in documents] == (
        [] if select_none else ["retrieved"]
    )
    if documents:
        assert isinstance(documents[0], SavedSearchDoc)
        assert documents[0].db_doc_id == 42
    assert saved_result.model_dump_json() == before


@pytest.mark.parametrize("display_error", [False, True])
def test_image_failure_renders_error_at_tool_placement(display_error: bool) -> None:
    placement = Placement(turn_index=2, tab_index=1, model_index=1)
    call = ModelToolCall(id="image", name=ImageGenerationTool.NAME, arguments={})
    result = ToolResultMessage(
        tool_call_id=call.id,
        tool_name=call.name,
        content="Tool failed with error: The image request was rejected by the content policy.",
        is_error=True,
        details=ToolExecutionError(
            message="The image request was rejected by the content policy."
        )
        if display_error
        else None,
    )
    packets = ToolRenderer(call, placement).complete(result)
    errors = [packet for packet in packets if isinstance(packet.obj, PacketException)]
    assert len(errors) == int(display_error)
    assert all(packet.placement == placement for packet in packets)
    assert packets[-1].obj.type == "section_end"
    if errors:
        assert isinstance(errors[0].obj, PacketException)
        assert errors[0].model_dump()["obj"] == {"type": "error"}
        assert (
            str(errors[0].obj.exception)
            == "The image request was rejected by the content policy."
        )


@pytest.mark.parametrize(
    "arguments",
    [{}, {"files": "report.csv"}, {"files": [{"name": "report.csv"}]}],
)
def test_a_publish_with_invalid_arguments_renders_an_empty_publish_card(
    arguments: dict[str, JsonValue],
) -> None:
    call = ModelToolCall(
        id="publish", name=LibraryCreateLibraryFileTool.NAME, arguments=arguments
    )
    result = ToolResultMessage(
        tool_call_id=call.id,
        tool_name=call.name,
        content="Invalid tool arguments: files: Field required",
        is_error=True,
    )

    packets = ToolRenderer(call, Placement(turn_index=0)).complete(result)

    assert [packet.obj for packet in packets] == [
        PublishFilesStart(),
        PublishFilesEnd(error="Invalid tool arguments: files: Field required"),
        SectionEnd(),
    ]


@pytest.mark.parametrize("action", [{}, {"action": None}, {"action": "publish"}])
def test_an_artifact_publish_shows_the_publish_card_live_and_replayed(
    action: dict[str, JsonValue],
) -> None:
    """A missing or null action is a publish, as the tool reads it."""
    call = ModelToolCall(
        id="publish",
        name=ArtifactTool.NAME,
        arguments={**action, "file_path": "report.csv"},
    )
    result = ToolResultMessage(
        tool_call_id=call.id, tool_name=call.name, content="published"
    )
    renderer = ToolRenderer(call, Placement(turn_index=0), tool_id=1)
    live = renderer.start() + renderer.complete(result)
    response = response_record(
        RunState(
            run_id="run",
            status=RunStatus.COMPLETE,
            steps=[
                StepRecord(
                    message=AssistantMessage(id="run:0", content=[call]),
                    generation_status=ExecutionStatus.COMPLETE,
                    tools={
                        call.id: ToolExecutionRecord(
                            status=ExecutionStatus.COMPLETE, result=result
                        )
                    },
                )
            ],
        )
    )
    replayed = replay_response(
        response, {("run:0", call.id): ToolReplayData(tool_id=1)}, {}, {}
    )

    for packets in (live, replayed):
        assert [
            packet.obj
            for packet in packets
            if isinstance(packet.obj, PublishFilesStart)
        ] == [PublishFilesStart(files=[PublishFileArgument(path="report.csv")])]


def test_a_save_with_no_new_version_ends_its_card_live_and_replayed() -> None:
    """A write that found its text saved already ends the card with no
    file, not as a stopped call."""
    call = ModelToolCall(
        id="write",
        name=LibraryWriteTool.NAME,
        arguments={"file": "c2f1d3a4-0000-0000-0000-000000000000", "content": "x"},
    )
    written = published_result([], "No new version.")
    result = ToolResultMessage(
        tool_call_id=call.id,
        tool_name=call.name,
        content=written.content,
        details=written.details,
    )
    renderer = ToolRenderer(call, Placement(turn_index=0), tool_id=1)
    live = renderer.start() + renderer.complete(result)
    response = response_record(
        RunState(
            run_id="run",
            status=RunStatus.COMPLETE,
            steps=[
                StepRecord(
                    message=AssistantMessage(id="run:0", content=[call]),
                    generation_status=ExecutionStatus.COMPLETE,
                    tools={
                        call.id: ToolExecutionRecord(
                            status=ExecutionStatus.COMPLETE, result=result
                        )
                    },
                )
            ],
        )
    )
    replayed = replay_response(
        response, {("run:0", call.id): ToolReplayData(tool_id=1)}, {}, {}
    )

    for packets in (live, replayed):
        assert [
            packet.obj for packet in packets if isinstance(packet.obj, PublishFilesEnd)
        ] == [PublishFilesEnd(files=[])]


def test_memory_failure_does_not_claim_access_was_denied() -> None:
    call = ModelToolCall(id="memory", name="memory", arguments={})
    result = ToolResultMessage(
        tool_call_id=call.id,
        tool_name=call.name,
        content="Tool failed with error: memory provider unavailable",
        is_error=True,
    )
    packets = ToolRenderer(call, Placement(turn_index=0)).complete(result)
    assert not any(
        isinstance(packet.obj, (MemoryToolNoAccess, PacketException))
        for packet in packets
    )
    assert packets[-1].obj.type == "section_end"


@pytest.mark.parametrize(
    (
        "first_reasoning",
        "second_reasoning",
        "final_reasoning",
        "expected",
        "final_turn",
    ),
    [
        (
            "First parallel thought",
            "Second parallel thought",
            "Final thought",
            [("First parallel thought", 1), ("Final thought", 3)],
            4,
        ),
        (
            None,
            "Second parallel thought",
            "Final thought",
            [("Second parallel thought", 1), ("Final thought", 3)],
            4,
        ),
        (
            "",
            "Second parallel thought",
            "Final thought",
            [("Second parallel thought", 1), ("Final thought", 3)],
            4,
        ),
        (None, None, None, [], 3),
    ],
)
def test_legacy_thinking_precedes_tool_groups_and_final_answer(
    first_reasoning: str | None,
    second_reasoning: str | None,
    final_reasoning: str | None,
    expected: list[tuple[str, int]],
    final_turn: int,
) -> None:
    response = ChatMessage(
        id=10,
        message="Final answer",
        message_type=MessageType.ASSISTANT,
        response_status=None,
        reasoning_tokens=final_reasoning,
        citations=None,
        search_docs=[],
        tool_calls=[
            ToolCall(
                id=call_id,
                tool_id=1,
                turn_number=2,
                tab_index=index,
                tool_call_arguments={},
                tool_call_response="Tool output",
                reasoning_tokens=first_reasoning if index == 0 else second_reasoning,
            )
            for index, call_id in enumerate((11, 12))
        ],
    )
    with Session() as session:
        packets = translate_assistant_message_to_packets(
            response,
            {1: Tool(name="lookup", display_name="Lookup")},
            session,
            child_responses={},
        )

    assert [
        (packet.obj.reasoning, packet.placement.turn_index)
        for packet in packets
        if isinstance(packet.obj, ReasoningDelta)
    ] == expected
    assert [
        (packet.obj.content, packet.placement.turn_index)
        for packet in packets
        if isinstance(packet.obj, AgentResponseDelta)
    ] == [("Final answer", final_turn)]
    assert isinstance(packets[-1].obj, OverallStop)
    assert packets[-1].placement.turn_index == final_turn


def test_unknown_saved_display_mode_stays_hidden_and_cannot_resume() -> None:
    raw: dict[str, JsonValue] = {"mode": "unavailable"}
    assert read_message_rendering(raw).mode == PresentationMode.SILENT
    with pytest.raises(ValidationError):
        CheckpointSerializer(CHECKPOINT_PAYLOAD_TYPES).decode_payload(
            {"tag": "chat.rendering.v1", "value": raw}
        )
    with pytest.raises(ValidationError):
        read_message_rendering({**raw, "citation_mode": "invalid"})


def test_legacy_deleted_tool_keeps_only_the_final_answer() -> None:
    response = ChatMessage(
        message="Saved answer",
        message_type=MessageType.ASSISTANT,
        tool_calls=[
            ToolCall(
                tool_id=1,
                tool_call_id="call",
                turn_number=0,
                tab_index=0,
                tool_call_arguments={"input": "sensitive input"},
                result=StoredToolResult(
                    tool_call_id="call",
                    tool_name="removed",
                    content="sensitive model result",
                    is_error=True,
                ),
                legacy_response="sensitive legacy text",
            )
        ],
    )
    with Session() as session:
        packets = translate_assistant_message_to_packets(
            response, {}, session, child_responses={}
        )
    assert [
        p.obj.content for p in packets if isinstance(p.obj, AgentResponseDelta)
    ] == ["Saved answer"]
    assert not any("sensitive" in p.model_dump_json() for p in packets)


def test_legacy_python_call_of_the_retired_tool_keeps_its_code_and_output() -> None:
    response = ChatMessage(
        message="Saved answer",
        message_type=MessageType.ASSISTANT,
        tool_calls=[
            ToolCall(
                tool_id=1,
                tool_call_id="call",
                turn_number=0,
                tab_index=0,
                tool_call_arguments={"code": "print(1)"},
                legacy_response=json.dumps(
                    {
                        "stdout": "1\n",
                        "stderr": "",
                        "generated_files": [
                            {"filename": "out.csv", "file_link": "/api/chat/file/out"}
                        ],
                    }
                ),
            )
        ],
    )
    with Session() as session:
        packets = translate_assistant_message_to_packets(
            response, {}, session, child_responses={}
        )
    assert [p.obj for p in packets if isinstance(p.obj, PythonToolStart)] == [
        PythonToolStart(code="print(1)")
    ]
    deltas = [p.obj for p in packets if isinstance(p.obj, PythonToolDelta)]
    assert [(d.stdout, d.file_ids, d.exit_code) for d in deltas] == [
        ("1\n", ["out"], None)
    ]
    assert [
        p.obj.content for p in packets if isinstance(p.obj, AgentResponseDelta)
    ] == ["Saved answer"]


@pytest.mark.parametrize(
    ("saved", "exit_code"),
    [
        ({"exit_code": 3}, 3),
        ({"exit_code": 0}, 0),
        ({}, None),
        ({"exit_code": True}, None),
    ],
)
def test_legacy_python_call_keeps_its_saved_exit_code(
    saved: dict[str, int | bool], exit_code: int | None
) -> None:
    response = ChatMessage(
        message="Saved answer",
        message_type=MessageType.ASSISTANT,
        tool_calls=[
            ToolCall(
                tool_id=1,
                tool_call_id="call",
                turn_number=0,
                tab_index=0,
                tool_call_arguments={"code": "exit(3)"},
                legacy_response=json.dumps({"stdout": "", "stderr": "", **saved}),
            )
        ],
    )
    with Session() as session:
        packets = translate_assistant_message_to_packets(
            response, {}, session, child_responses={}
        )
    deltas = [p.obj for p in packets if isinstance(p.obj, PythonToolDelta)]
    assert [d.exit_code for d in deltas] == [exit_code]


def test_a_saved_call_of_the_earlier_memory_tool_replays_as_a_memory_step() -> None:
    call = ModelToolCall(id="call", name="add_memory", arguments={"memory": "tea"})
    stored = StoredToolResult.model_validate(
        {
            "tool_call_id": "call",
            "tool_name": "add_memory",
            "content": "",
            "details": {
                "type": "memory_result",
                "memory_text": "Prefers tea",
                "operation": "update",
                "memory_id": 3,
                "index": 0,
            },
        }
    )
    renderer = ToolRenderer(call, Placement(turn_index=0))
    objects = [packet.obj for packet in renderer.start() + renderer.complete(stored)]
    assert objects[0] == MemoryToolStart(command="append", path="MEMORY.md")
    assert MemoryToolDelta(command="append", path="MEMORY.md", changed=True) in objects


@pytest.mark.parametrize(
    "name, arguments, details, step",
    [
        # The single `memory` tool, OpenAI shape, saved with the file hash.
        (
            "memory",
            {"command": "str_replace", "path": "MEMORY.md", "old_str": "- a"},
            {
                "type": "memory_file_result",
                "command": "str_replace",
                "path": "MEMORY.md",
                "hash": "0" * 64,
            },
            ("str_replace", "MEMORY.md"),
        ),
        # The single `memory` tool, Claude shape, with /memories paths.
        (
            "memory",
            {"command": "view", "path": "/memories"},
            {"type": "memory_file_result", "command": "view", "path": None},
            ("view", None),
        ),
        (
            "memory",
            {
                "command": "rename",
                "old_path": "/memories/a.md",
                "new_path": "/memories/b.md",
            },
            {"type": "memory_file_result", "command": "rename", "path": "b.md"},
            ("rename", "b.md"),
        ),
        (
            "memory_write",
            {"path": "/projects/a.md", "content": "- a", "if_version": "new"},
            {"type": "memory_file_result", "command": "write", "path": "projects/a.md"},
            ("write", "projects/a.md"),
        ),
        (
            "memory_read",
            {"path": ["MEMORY.md", "a.md"]},
            {"type": "memory_file_result", "command": "read", "path": None},
            ("read", None),
        ),
        (
            "memory_delete",
            {"path": "a.md", "if_version": "0123456789ab"},
            {"type": "memory_file_result", "command": "delete", "path": "a.md"},
            ("delete", "a.md"),
        ),
        (
            "bio",
            {"new_information": "The user keeps bees"},
            {"type": "memory_file_result", "command": "remember", "path": "MEMORY.md"},
            ("remember", None),
        ),
    ],
)
def test_saved_memory_calls_replay_as_memory_steps(
    name: str,
    arguments: dict[str, JsonValue],
    details: dict[str, JsonValue],
    step: tuple[MemoryStepCommand, str | None],
) -> None:
    """Each memory function's saved call, and both shapes of the single
    `memory` tool that saved chats hold, replay as a memory step with the
    change it made."""
    call = ModelToolCall(id="call", name=name, arguments=arguments)
    stored = StoredToolResult.model_validate(
        {"tool_call_id": "call", "tool_name": name, "content": "", "details": details}
    )
    renderer = ToolRenderer(call, Placement(turn_index=0))
    objects = [packet.obj for packet in renderer.start() + renderer.complete(stored)]
    command, path = step
    assert objects[0] == MemoryToolStart(command=command, path=path)
    assert (
        MemoryToolDelta.model_validate(
            {"command": details["command"], "path": details["path"]}
        )
        in objects
    )
