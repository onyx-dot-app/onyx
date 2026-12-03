"""A response that the retired deep research agent saved still decodes and
replays as its plan, research agent card, intermediate report and answer."""

from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.agents.models import (
    ExecutionStatus,
    RunStatus,
    StepRecord,
    ToolExecutionRecord,
)
from onyx.chat.checkpoint import CHECKPOINT_PAYLOAD_TYPES, CheckpointSerializer
from onyx.chat.models import MessageRendering, PresentationMode, ResponseRecord
from onyx.chat.presentation import message_presentation, replay_response
from onyx.configs.constants import MessageType
from onyx.context.search.models import SearchDoc
from onyx.db.models import ChatMessage, Tool
from onyx.db.models import ToolCall as SavedToolCall
from onyx.llm.models import AssistantMessage, TextContent, ToolCall, ToolResultMessage
from onyx.server.query_and_chat.session_loading import (
    translate_assistant_message_to_packets,
)
from onyx.server.query_and_chat.streaming_models import (
    AgentResponseDelta,
    AgentResponseStart,
    CitationInfo,
    DeepResearchPlanDelta,
    DeepResearchPlanStart,
    IntermediateReportCitedDocs,
    IntermediateReportDelta,
    IntermediateReportStart,
    OverallStop,
    ReasoningDelta,
    ReasoningStart,
    ResearchAgentStart,
    SectionEnd,
)

_SOURCE: dict[str, JsonValue] = {
    "document_id": "doc",
    "chunk_ind": 0,
    "semantic_identifier": "Source",
    "link": "https://example.com/doc",
    "blurb": "Evidence",
    "source_type": "web",
    "boost": 1,
    "hidden": False,
    "metadata": {},
    "match_highlights": [],
}


# The documents that session loading reads for the response, by ID.
_DOCUMENTS = {"doc": SearchDoc.model_validate(_SOURCE)}


def _saved_metadata(value: dict[str, JsonValue]) -> JsonValue:
    return {"tag": "research.metadata.v1", "value": value}


def _saved_response() -> tuple[ResponseRecord, dict[str, MessageRendering]]:
    """The record and display settings of a saved run, decoded from the JSON
    that storage holds."""
    serializer = CheckpointSerializer(CHECKPOINT_PAYLOAD_TYPES)
    sources: JsonValue = {"1": _SOURCE}
    saved: dict[str, JsonValue] = {
        "clarify": _saved_metadata({"phase": "clarification"}),
        "plan": _saved_metadata({"phase": "planning", "elapsed_seconds": 2}),
        "orchestrate": _saved_metadata({"phase": "research"}),
        "child-search": _saved_metadata({"phase": "research"}),
        "child-report": _saved_metadata(
            {"phase": "report", "is_intermediate": True, "sources": sources}
        ),
        "finish": _saved_metadata({"phase": "research"}),
        "report": _saved_metadata(
            {"phase": "report", "sources": sources, "elapsed_seconds": 9}
        ),
    }
    settings = {
        message_id: message_presentation(serializer.decode_payload(payload))
        for message_id, payload in saved.items()
    }
    details = serializer.decode_payload(
        {
            "tag": "result.research_result.v1",
            "value": {
                "type": "research_result",
                "intermediate_report": "Finding [1]",
                "citation_mapping": sources,
            },
        }
    )

    def step(
        message_id: str,
        content: list[TextContent | ToolCall],
        tools: dict[str, ToolExecutionRecord] | None = None,
    ) -> StepRecord:
        return StepRecord(
            message=AssistantMessage(id=message_id, content=list(content)),
            generation_status=ExecutionStatus.COMPLETE,
            tools=tools or {},
        )

    child = ResponseRecord.model_validate(
        {
            "run_id": "child",
            "agent_id": "researcher",
            "agent_path": "/root/researcher",
            "restoration_config": {"language_section": "", "reasoning_effort": "low"},
            "parent_run_id": "root",
            "parent_message_id": "orchestrate",
            "parent_tool_call_id": "research",
            "status": RunStatus.COMPLETE,
            "steps": [
                step("child-search", [TextContent(text="Looking for evidence")]),
                step("child-report", [TextContent(text="Finding [1]")]),
            ],
        }
    )
    root = ResponseRecord(
        run_id="root",
        status=RunStatus.COMPLETE,
        steps=[
            step("clarify", [ToolCall(id="plan", name="generate_plan", arguments={})]),
            step("plan", [TextContent(text="1. Find evidence")]),
            step(
                "orchestrate",
                [
                    ToolCall(
                        id="research",
                        name="research_agent",
                        arguments={"task": "Find evidence"},
                    )
                ],
                {
                    "research": ToolExecutionRecord(
                        status=ExecutionStatus.COMPLETE,
                        result=ToolResultMessage(
                            tool_call_id="research",
                            tool_name="research_agent",
                            content="Finding [1]",
                            details=details,
                        ),
                    )
                },
            ),
            step("finish", [ToolCall(id="done", name="generate_report", arguments={})]),
            step("report", [TextContent(text="Answer [1]")]),
        ],
        answer_step_index=4,
        child_runs=[child],
    )
    return root, settings


def test_saved_metadata_decodes_to_the_display_settings_of_each_phase() -> None:
    _, settings = _saved_response()
    assert {key: value.mode for key, value in settings.items()} == {
        "clarify": PresentationMode.ANSWER,
        "plan": PresentationMode.PLAN,
        "orchestrate": PresentationMode.RESEARCH,
        "child-search": PresentationMode.RESEARCH,
        "child-report": PresentationMode.REPORT,
        "finish": PresentationMode.RESEARCH,
        "report": PresentationMode.ANSWER,
    }
    assert settings["clarify"].is_clarification
    assert settings["plan"].pre_answer_seconds == 2
    assert settings["child-report"].citation_documents == {1: "doc"}
    assert settings["report"].citation_documents == {1: "doc"}


def test_saved_deep_research_response_replays_its_packets() -> None:
    response, settings = _saved_response()
    packets = replay_response(response, {}, settings, _DOCUMENTS)

    plan = next(p for p in packets if isinstance(p.obj, DeepResearchPlanStart))
    assert [
        p.obj.content for p in packets if isinstance(p.obj, DeepResearchPlanDelta)
    ] == ["1. Find evidence"]

    card = next(p for p in packets if isinstance(p.obj, ResearchAgentStart))
    assert isinstance(card.obj, ResearchAgentStart)
    assert card.obj.research_task == "Find evidence"
    assert card.placement.turn_index > plan.placement.turn_index

    # The child's research step shows as reasoning inside the card.
    thinking = [p for p in packets if isinstance(p.obj, ReasoningDelta)]
    assert [p.obj.reasoning for p in thinking if isinstance(p.obj, ReasoningDelta)] == [
        "Looking for evidence"
    ]
    assert thinking[0].placement.turn_index == card.placement.turn_index
    assert thinking[0].placement.sub_turn_index is not None
    assert any(isinstance(p.obj, ReasoningStart) for p in packets)

    # The child's report replaces the copy in the call's saved result.
    reports = [p for p in packets if isinstance(p.obj, IntermediateReportDelta)]
    assert (
        "".join(
            p.obj.content for p in reports if isinstance(p.obj, IntermediateReportDelta)
        )
        == "Finding [1]"
    )
    assert reports[0].placement == card.placement
    assert sum(isinstance(p.obj, IntermediateReportStart) for p in packets) == 1
    assert [
        [doc.document_id for doc in p.obj.cited_docs or []]
        for p in packets
        if isinstance(p.obj, IntermediateReportCitedDocs)
    ] == [["doc"]]

    answer = next(p for p in packets if isinstance(p.obj, AgentResponseStart))
    assert isinstance(answer.obj, AgentResponseStart)
    assert answer.obj.pre_answer_processing_seconds == 9
    assert [doc.document_id for doc in answer.obj.final_documents or []] == ["doc"]
    assert "".join(
        p.obj.content for p in packets if isinstance(p.obj, AgentResponseDelta)
    ) == ("Answer [[1]](https://example.com/doc)")
    assert [
        (p.obj.citation_number, p.obj.document_id)
        for p in packets
        if isinstance(p.obj, CitationInfo)
    ] == [(1, "doc")]
    assert answer.placement.turn_index > card.placement.turn_index

    assert [type(p.obj) for p in packets][-1] is OverallStop
    # The control calls of the retired agent draw no card.
    assert len({p.placement.turn_index for p in packets}) == 3


def test_a_saved_research_call_without_its_child_shows_the_saved_report() -> None:
    response, settings = _saved_response()
    response.child_runs = []
    packets = replay_response(response, {}, settings, _DOCUMENTS)
    assert [
        p.obj.content for p in packets if isinstance(p.obj, IntermediateReportDelta)
    ] == ["Finding [1]"]
    assert [
        [doc.document_id for doc in p.obj.cited_docs or []]
        for p in packets
        if isinstance(p.obj, IntermediateReportCitedDocs)
    ] == [["doc"]]


def test_a_legacy_research_call_row_replays_its_task_and_report() -> None:
    response = ChatMessage(
        message="Saved answer",
        message_type=MessageType.ASSISTANT,
        tool_calls=[
            SavedToolCall(
                tool_id=1,
                tool_call_id="call",
                turn_number=0,
                tab_index=0,
                tool_call_arguments={"task": "Find evidence"},
                legacy_response="Saved report",
            )
        ],
    )
    research_tool = Tool(name="research_agent", in_code_tool_id="ResearchAgent")
    with Session() as session:
        packets = translate_assistant_message_to_packets(
            response, {1: research_tool}, session, child_responses={}
        )
    assert [p.obj for p in packets[:4]] == [
        ResearchAgentStart(research_task="Find evidence"),
        IntermediateReportStart(),
        IntermediateReportDelta(content="Saved report"),
        SectionEnd(),
    ]
    assert [
        p.obj.content for p in packets if isinstance(p.obj, AgentResponseDelta)
    ] == ["Saved answer"]
