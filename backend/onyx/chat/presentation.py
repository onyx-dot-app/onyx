"""Attach chat metadata to agent output and build saved response summaries."""

from collections.abc import Mapping, Sequence
from types import MappingProxyType

from pydantic import BaseModel

from onyx.agents.events import (
    AgentEndEvent,
    AgentEvent,
    ContextCompactedEvent,
    InputEndedEvent,
    InputRequiredEvent,
    MessageEndEvent,
    MessageStartEvent,
    MessageUpdateEvent,
    ToolEndEvent,
    ToolResultAmendedEvent,
    ToolStartEvent,
    ToolUpdateEvent,
)
from onyx.agents.models import (
    AgentInfo,
    ExecutionStatus,
    InputMessageMetadata,
    InputSource,
    RunFailure,
    RunFailureKind,
    RunState,
    RunStatus,
    ToolExecutionRecord,
)
from onyx.chat.citation_processor import CitationMapping, DynamicCitationProcessor
from onyx.chat.emitter import Emitter
from onyx.chat.models import (
    ChatMessageMetadata,
    ChatResponseSnapshot,
    CitationMode,
    MessageRendering,
    PresentationMode,
    ResponseRecord,
    ResponseReplayData,
    RunDocuments,
    SavedToolApproval,
    SavedToolQuestion,
    ToolHistorySnapshot,
    ToolReplayData,
    recorded_mentions,
)
from onyx.chat.renderer import (
    MessageRenderer,
    ResponseLayout,
    ToolRenderer,
    approval_outcome,
    is_hidden_call,
    question_resolved,
    tool_renderer,
)
from onyx.chat.research_models import ResearchMessageMetadata, ResearchPhase
from onyx.chat.response import response_record, tool_arguments_for_display
from onyx.chat.tool_approvals import ended_answer
from onyx.chat.tool_questions import question_answer
from onyx.chat.tool_results import (
    restored_result_details,
    tool_result_parts,
    tool_result_sources,
)
from onyx.context.search.models import SearchDoc, SearchDocsResponse
from onyx.db.enums import ApprovalDecidedVia
from onyx.integrations.policy import always_asks
from onyx.llm.models import AssistantMessage, ToolCall, ToolResultMessage, UserMessage
from onyx.prompts.connector_tools import CONNECTED_NOTICE
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    APPROVAL_EXPIRED,
    AWAITING_USER,
    USER_CANCELLED,
    ContextCompaction,
    IntegrationConnected,
    OverallStop,
    Packet,
    ReplayEnd,
    ToolApprovalRequest,
    ToolQuestionRequest,
    UserMessagePacket,
)
from onyx.tools.constants import ASK_MENTIONED_AGENT_TOOL_NAME
from onyx.tools.models import (
    CONNECTION_OFFER_RESPONSE_TYPE,
    CustomToolCallSummary,
    LlmPythonExecutionResult,
    ToolCallInfo,
)
from onyx.tools.tool_implementations.code_mode.models import (
    CodeModeExecutionResult,
    nested_call_index,
)
from onyx.tools.tool_implementations.connectors.models import ConnectionOffer
from onyx.tools.tool_implementations.images.models import FinalImageGenerationResponse
from onyx.tools.tool_implementations.question.models import ElicitationPrompt
from onyx.tools.tool_implementations.sandbox.models import PublishedFiles
from onyx.tools.tool_implementations.subagents.mention_tools import (
    scripted_mention_agent_id,
)
from onyx.tools.tool_implementations.subagents.shapes import (
    AGENT_START_TOOL_NAMES,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

_NO_APPROVALS: Mapping[tuple[str, str], Sequence[SavedToolApproval]] = MappingProxyType(
    {}
)
_NO_QUESTIONS: Mapping[tuple[str, str], list[SavedToolQuestion]] = MappingProxyType({})


def _message_identity(message: AssistantMessage) -> str:
    if not message.id:
        raise ValueError("Accepted response message has no identity")
    return message.id


def _collect_tool_history(
    snapshot: RunState,
    tool_ids: Mapping[str, int | None],
    initial_citations: CitationMapping | None = None,
    *,
    include_parent: bool = False,
) -> ToolHistorySnapshot:
    """Project completed and interrupted operations from one execution tree.

    `tool_ids` names the application tools to record, with their tool row ids; a
    tool without a row maps to None. Calls of other tools are skipped.
    """
    records: list[ToolCallInfo] = []
    documents: dict[str, SearchDoc] = {}
    citations = DynamicCitationProcessor(citation_mode=CitationMode.HYPERLINK)
    citations.update_citation_mapping(initial_citations or {})
    for step_index, step in enumerate(snapshot.steps):
        message = step.message
        documents.update(message_documents(message.metadata))
        if isinstance(message.metadata, (ChatMessageMetadata, ResearchMessageMetadata)):
            citations.update_citation_mapping(
                message.metadata.sources, update_duplicate_keys=True
            )
        for index, call in enumerate(message.tool_calls):
            if call.name not in tool_ids:
                continue
            execution = step.tools.get(call.id)
            result = execution.result if execution is not None else None
            records.append(
                _tool_record(
                    tool_ids[call.name],
                    message,
                    result,
                    executed_call(call, execution),
                    snapshot,
                    step_index,
                    index,
                    include_parent=include_parent,
                )
            )
            sources = tool_result_sources(result.details) if result else None
            if sources is None:
                continue
            for document in sources.documents:
                documents.setdefault(document.document_id, document)
            citations.update_citation_mapping(sources.citations)
    for child in snapshot.child_runs:
        child_history = _collect_tool_history(child, tool_ids, include_parent=True)
        records.extend(child_history.tool_calls)
        documents.update(child_history.all_search_docs)
    return ToolHistorySnapshot(
        tool_calls=records,
        all_search_docs=documents,
        citation_to_doc=citations.citation_to_doc,
    )


def executed_call(call: ToolCall, execution: ToolExecutionRecord | None) -> ToolCall:
    """The call as it ran, for the user's display: with the arguments after a
    plugin hook changed them. The model's history keeps ``call``."""
    if execution is None or execution.executed_arguments is None:
        return call
    return call.model_copy(
        update={
            "arguments": execution.executed_arguments,
            "raw_arguments": None,
            "arguments_complete": True,
        }
    )


def _tool_record(
    tool_id: int | None,
    output: AssistantMessage,
    tool_response: ToolResultMessage | None,
    tool_call: ToolCall,
    snapshot: RunState,
    turn: int,
    index: int,
    *,
    include_parent: bool,
) -> ToolCallInfo:
    data = tool_response.details if tool_response else None
    sources = tool_result_sources(data)
    parts = (
        [part.details for part in tool_result_parts(tool_response)]
        if tool_response
        else []
    )
    generated_images = [
        image
        for part in parts
        if isinstance(part, FinalImageGenerationResponse)
        for image in part.generated_images
    ] or None
    generated_files = [
        file
        for part in parts
        if isinstance(part, LlmPythonExecutionResult)
        for file in part.generated_files
    ] or None
    tool_files = [
        file
        for part in parts
        if isinstance(part, CustomToolCallSummary)
        for file in part.files or []
    ] or None
    published_files = [
        file
        for part in parts
        if isinstance(part, PublishedFiles)
        for file in part.files
    ] or None

    return ToolCallInfo(
        message_id=_message_identity(output),
        parent_message_id=snapshot.parent_message_id if include_parent else None,
        parent_tool_call_id=snapshot.parent_tool_call_id if include_parent else None,
        turn_index=turn,
        tab_index=index,
        tool_name=tool_call.name,
        tool_call_id=tool_call.id,
        tool_id=tool_id,
        reasoning_tokens=output.thinking,  # Calls from one assistant message share its thinking.
        tool_call_arguments=tool_arguments_for_display(tool_call),
        tool_call_response=tool_response.text if tool_response else "",
        search_docs=sources.displayed if sources is not None else None,
        generated_images=generated_images,
        generated_files=generated_files,
        tool_files=tool_files,
        published_files=published_files,
    )


def message_presentation(metadata: BaseModel | None) -> MessageRendering:
    """Resolve feature metadata into display settings retained for history replay."""
    if isinstance(metadata, MessageRendering):
        return metadata.model_copy(deep=True)
    presentation = MessageRendering()
    if isinstance(metadata, ChatMessageMetadata):
        presentation.citation_mode = (
            CitationMode.HYPERLINK
            if metadata.include_citations
            else CitationMode.REMOVE
        )
        presentation.citation_documents = {
            number: doc.document_id for number, doc in metadata.sources.items()
        }
        presentation.document_ids = [doc.document_id for doc in metadata.documents]
        presentation.pre_answer_seconds = metadata.elapsed_seconds
        presentation.context = metadata.context
        presentation.ends_quietly = metadata.ends_quietly
    elif isinstance(metadata, ResearchMessageMetadata):
        presentation.pre_answer_seconds = metadata.elapsed_seconds
        presentation.is_clarification = metadata.phase == ResearchPhase.CLARIFICATION
        if metadata.phase == ResearchPhase.PLANNING:
            presentation.mode = PresentationMode.PLAN
        elif metadata.phase == ResearchPhase.RESEARCH:
            presentation.mode = PresentationMode.RESEARCH
        elif metadata.phase == ResearchPhase.REPORT:
            presentation.mode = (
                PresentationMode.REPORT
                if metadata.is_intermediate
                else PresentationMode.ANSWER
            )
            presentation.citation_mode = (
                CitationMode.KEEP_MARKERS
                if metadata.is_intermediate
                else CitationMode.HYPERLINK
            )
            presentation.citation_documents = {
                number: doc.document_id for number, doc in metadata.sources.items()
            }
            presentation.document_ids = [
                doc.document_id for doc in metadata.sources.values()
            ]
    return presentation


def message_documents(metadata: BaseModel | None) -> dict[str, SearchDoc]:
    """The documents of one step's metadata by ID: the sources and documents
    that it adds to its run (see RunDocuments)."""
    if isinstance(metadata, ChatMessageMetadata):
        return {
            doc.document_id: doc
            for doc in [*metadata.sources.values(), *metadata.documents]
        }
    if isinstance(metadata, ResearchMessageMetadata):
        return {doc.document_id: doc for doc in metadata.sources.values()}
    return {}


def project_response(
    snapshot: RunState,
    *,
    tool_ids: Mapping[str, int | None],
    initial_citations: CitationMapping | None = None,
    registrations: Sequence[AgentInfo] = (),
) -> ChatResponseSnapshot:
    """Build saved output from a snapshot, independently of live packet delivery.

    Message conversion shares citation and text handling with the live stream, so saved
    answers match streamed answers. Canonical content survives display failures.
    """
    record = response_record(snapshot, registrations)
    response = ChatResponseSnapshot(
        answer=record.steps[record.answer_step_index].message.text
        if record.answer_step_index is not None
        else "",
        reasoning=None,
        request_params=snapshot.request_params,
        citation_to_doc={},
        tool_calls=[],
        is_clarification=False,
        all_search_docs={},
        pre_answer_processing_time=None,
        response=record,
        cancelled=snapshot.status == RunStatus.CANCELLED,
        delivery_failed=False,
    )
    try:
        tool_history = _collect_tool_history(snapshot, tool_ids, initial_citations)
        response = response.model_copy(
            update={
                "citation_to_doc": tool_history.citation_to_doc,
                "tool_calls": tool_history.tool_calls,
                "all_search_docs": tool_history.all_search_docs,
            }
        )
    except Exception:
        logger.exception("Could not collect tool history: %s", snapshot.run_id)
    try:
        return _project_response_display(snapshot, response)
    except Exception:
        logger.exception("Could not format accepted response: %s", snapshot.run_id)
        return response.model_copy(
            update={
                "error": "Response formatting failed. The accepted content has been retained.",
            }
        )


def _project_response_display(
    snapshot: RunState, response: ChatResponseSnapshot
) -> ChatResponseSnapshot:
    presentation: dict[str, MessageRendering] = {}
    record = response.response
    if record is None:
        raise ValueError("Saved response content is required for display projection")
    pending = [snapshot]
    while pending:
        node = pending.pop()
        run_documents = RunDocuments()
        for step_index, step in enumerate(node.steps):
            message = step.message
            message_id = _message_identity(message)
            setting = message_presentation(message.metadata)
            presentation[message_id] = setting
            if node is not snapshot:
                continue
            run_documents = run_documents.add_steps(
                [(setting, message_documents(message.metadata))]
            )
            if setting.mode not in (
                PresentationMode.ANSWER,
                PresentationMode.RESEARCH,
            ):
                continue
            renderer = MessageRenderer(setting, run_documents, ResponseLayout())
            is_answer = step_index == node.answer_step_index
            renderer.complete(message)
            if not is_answer and snapshot.status == RunStatus.COMPLETE:
                continue
            response = response.model_copy(
                update={
                    "answer": renderer.answer,
                    "reasoning": renderer.reasoning,
                    "citation_info": renderer.citations,
                    "top_documents": renderer.documents or response.top_documents,
                    "pre_answer_processing_time": setting.pre_answer_seconds
                    if renderer.answer_started
                    else response.pre_answer_processing_time,
                    "is_clarification": setting.is_clarification
                    and step.generation_status == ExecutionStatus.COMPLETE
                    and not message.tool_calls,
                }
            )
        pending.extend(node.child_runs)
    return response.model_copy(update={"presentation": presentation})


def user_message_packets(
    messages: Sequence[UserMessage],
    layout: ResponseLayout,
    parent: Placement | None,
) -> list[Packet]:
    """The step inputs that the transcript shows, before the step that read
    them: the user's messages, and a line for each app that the user
    connected from a connect card."""
    packets: list[Packet] = []
    for message in messages:
        if not isinstance(message.metadata, InputMessageMetadata):
            continue
        if message.metadata.source == InputSource.CONNECTION:
            packets.append(
                Packet(
                    placement=layout.next_section(parent),
                    obj=IntegrationConnected(
                        id=message.id or "",
                        # Each notice starts with CONNECTED_NOTICE and the
                        # app's name.
                        name=message.text.partition(CONNECTED_NOTICE.format(name=""))[
                            0
                        ],
                    ),
                )
            )
            continue
        if message.metadata.source != InputSource.HUMAN:
            continue
        if message.id is None:
            raise ValueError("Accepted user message has no identity")
        packets.append(
            Packet(
                placement=layout.next_section(parent),
                obj=UserMessagePacket(
                    id=message.id,
                    message=message.text,
                    mentions=recorded_mentions(message),
                ),
            )
        )
    return packets


class ResponsePresenter:
    """Translate SDK events into chat packets, with child output inside tool tabs."""

    def __init__(
        self,
        emitter: Emitter,
        *,
        tool_ids: Mapping[str, int | None] | None = None,
        mention_names: Mapping[int, str] | None = None,
    ) -> None:
        """`mention_names`: the names of the agents that the turn's question
        names with `@`, by agent ID, for their approval and question cards."""
        self.tool_ids = tool_ids or {}
        self.mention_names = mention_names or {}
        self.emitter = emitter
        self.layout = ResponseLayout()
        self.renderers: dict[str, MessageRenderer] = {}
        self.tools: dict[tuple[str, str, str], ToolRenderer] = {}
        # By run ID, the documents of the run's steps so far.
        self.run_documents: dict[str, RunDocuments] = {}

    def replay(
        self,
        response: ResponseRecord,
        replay: ResponseReplayData,
        settings: dict[str, MessageRendering],
    ) -> None:
        """Send the saved output of a suspended response that this stream
        continues, then `ReplayEnd`; the live events of its calls reuse their
        cards, and its calls that wait stay open."""
        for packet in replay_response(
            response,
            replay.tools,
            settings,
            replay.documents,
            self.layout,
            approvals=replay.approvals,
            questions=replay.questions,
            open_calls=self.tools,
            run_documents=self.run_documents,
        ):
            self.emitter.emit(packet)
        self.emitter.emit(Packet(placement=Placement(turn_index=0), obj=ReplayEnd()))

    def consume(self, event: AgentEvent) -> None:
        output: list[Packet] = []
        parent = self.tools.get(
            (
                event.parent_run_id or "",
                event.parent_message_id or "",
                event.parent_tool_call_id or "",
            )
        )
        if isinstance(event, MessageStartEvent):
            output = user_message_packets(
                event.input_messages, self.layout, parent.placement if parent else None
            )
            if event.parent_run_id is None:
                self.emitter.llm_step_started()
            if parent is not None:
                parent.has_child_output = True
            setting = message_presentation(event.metadata)
            documents = self.run_documents.get(event.run_id, RunDocuments()).add_steps(
                [(setting, message_documents(event.metadata))]
            )
            self.run_documents[event.run_id] = documents
            self.renderers[event.run_id] = MessageRenderer(
                setting,
                documents,
                self.layout,
                parent.placement if parent else None,
            )
        elif isinstance(event, MessageUpdateEvent):
            output = self.renderers[event.run_id].consume(event.generation_event)
        elif isinstance(event, MessageEndEvent):
            renderer = self.renderers[event.run_id]
            output = renderer.complete(event.message)
            calls = [
                call
                for call in event.message.tool_calls
                if not is_hidden_call(call.name, call.id)
            ]
            for call in calls:
                tool_placement = renderer.tool_placement(call.id)
                self.tools[(event.run_id, event.message_id, call.id)] = tool_renderer(
                    call,
                    tool_placement,
                    self.tool_ids.get(call.name),
                )
        elif isinstance(event, (ToolStartEvent, ToolUpdateEvent, ToolEndEvent)):
            tool = self.tools.get((event.run_id, event.message_id, event.tool_call.id))
            if tool is None:
                return
            output = tool.consume(event)
        elif isinstance(
            event, (InputRequiredEvent, InputEndedEvent, ToolResultAmendedEvent)
        ):
            if is_hidden_call(event.tool_call.name, event.tool_call.id):
                return
            key = (event.run_id, event.message_id, event.tool_call.id)
            tool = self.tools.get(key)
            amended = isinstance(event, ToolResultAmendedEvent)
            if tool is None:
                renderer = self.renderers.get(event.run_id)
                tool = self.tools[key] = tool_renderer(
                    event.tool_call,
                    renderer.tool_placement(event.tool_call.id)
                    if renderer is not None
                    else self.layout.next_section(parent.placement if parent else None),
                    self.tool_ids.get(event.tool_call.name),
                    event.display_name if amended else None,
                )
            output = tool.amend(event.result) if amended else tool.consume(event)
        elif isinstance(event, ContextCompactedEvent):
            # The chat shows only the response's own compactions.
            if event.parent_run_id is None:
                output.append(
                    Packet(placement=Placement(turn_index=0), obj=ContextCompaction())
                )
        elif isinstance(event, AgentEndEvent):
            for key in tuple(self.tools):
                if key[0] == event.run_id:
                    output.extend(self.tools.pop(key).complete(None))
            if renderer := self.renderers.pop(event.run_id, None):
                output.extend(renderer.finish())
            if event.parent_run_id is None:
                output.append(
                    Packet(
                        placement=Placement(turn_index=0),
                        obj=overall_stop(event.outcome, event.failure),
                    )
                )
        output = self._named_agents_requests(output, parent)
        for packet in output:
            self.emitter.emit(packet)

    def _named_agents_requests(
        self, output: list[Packet], parent: ToolRenderer | None
    ) -> list[Packet]:
        """A named agent's requests show on its call under its name, as a
        background agent's do."""
        if parent is None:
            return output
        agent_id = scripted_mention_agent_id(
            parent.call.name, parent.call.id, parent.call.arguments
        )
        name = self.mention_names.get(agent_id) if agent_id is not None else None
        return [_asked_by(packet, name) for packet in output] if name else output


def _asked_by(packet: Packet, agent_name: str) -> Packet:
    """`packet` with `agent_name` on an approval request or a question that
    names no agent."""
    obj = packet.obj
    if (
        isinstance(obj, (ToolApprovalRequest, ToolQuestionRequest))
        and not obj.agent_name
    ):
        return packet.model_copy(
            update={"obj": obj.model_copy(update={"agent_name": agent_name})}
        )
    return packet


def overall_stop(status: RunStatus, failure: RunFailure | None) -> OverallStop:
    """How a top-level response ended: the one mapping for live, replay and Stop.
    A suspended response waits for the user's approval decisions or answers."""
    if status == RunStatus.SUSPENDED:
        return OverallStop(stop_reason=AWAITING_USER)
    if status != RunStatus.CANCELLED:
        return OverallStop(stop_reason="finished")
    if failure is not None and failure.kind == RunFailureKind.DEADLINE:
        return OverallStop(stop_reason="timed_out")
    if failure is not None and failure.kind == RunFailureKind.APPROVAL_EXPIRED:
        return OverallStop(stop_reason=APPROVAL_EXPIRED)
    return OverallStop(stop_reason=USER_CANCELLED)


def _program_calls_by_request(response: ResponseRecord) -> dict[str, int]:
    """The index of each code mode program call that asked for approval,
    asked a question or opened connect requests, by its request's ID. A
    program that a wait call continued reports its later calls in the wait
    call's result, while their requests can belong to the call that started
    the program, so every observation of the response counts."""
    asking: dict[str, int] = {}
    for step in response.steps:
        for execution in step.tools.values():
            result = execution.result
            details = result.details if result is not None else None
            if not isinstance(details, CodeModeExecutionResult):
                continue
            closing = details.closing.calls if details.closing is not None else []
            for program_call in (*details.calls, *closing):
                offer = program_call.details
                for request_id in (
                    *([program_call.approval_id] if program_call.approval_id else []),
                    *program_call.question_request_ids,
                    # A saved call can keep the offer only as bounded text;
                    # its cards then show on the program's step.
                    *(
                        ConnectionOffer.model_validate(
                            offer.tool_result
                        ).question_request_ids
                        if isinstance(offer, CustomToolCallSummary)
                        and offer.response_type == CONNECTION_OFFER_RESPONSE_TYPE
                        and isinstance(offer.tool_result, dict)
                        else []
                    ),
                ):
                    asking[request_id] = program_call.index
    return asking


def _request_placement(
    request: SavedToolApproval | SavedToolQuestion,
    tool_placement: Placement,
    asking_calls: Mapping[str, int],
    started_calls: set[int],
) -> tuple[Placement, list[Packet]]:
    """Where a saved approval request or question of a call shows: on the
    program call that asked, as the live stream showed it. A parked program
    has saved no result that names its waiting call, so that call starts here
    once (`started_calls`). A background agent's request shows on the call
    that started the agent."""
    request_id = str(request.id)
    waiting = request.waiting_call if request.agent_name is None else None
    call_index = (
        None
        if request.agent_name is not None
        else asking_calls[request_id]
        if request_id in asking_calls
        else nested_call_index(waiting.id)
        if waiting is not None
        else None
    )
    if call_index is None:
        return tool_placement, []
    placement = tool_placement.model_copy(update={"sub_turn_index": call_index})
    if waiting is None or request_id in asking_calls or call_index in started_calls:
        return placement, []
    started_calls.add(call_index)
    return placement, ToolRenderer(
        ToolCall(id=waiting.id, name=waiting.tool_name, arguments=waiting.arguments),
        placement,
        waiting.tool_id,
        waiting.display_name,
    ).start()


def replay_response(
    response: ResponseRecord,
    records: Mapping[tuple[str, str], ToolReplayData],
    settings: dict[str, MessageRendering],
    documents: Mapping[str, SearchDoc],
    layout: ResponseLayout | None = None,
    parent: Placement | None = None,
    *,
    approvals: Mapping[tuple[str, str], Sequence[SavedToolApproval]] = _NO_APPROVALS,
    questions: Mapping[tuple[str, str], list[SavedToolQuestion]] = _NO_QUESTIONS,
    open_calls: dict[tuple[str, str, str], ToolRenderer] | None = None,
    run_documents: dict[str, RunDocuments] | None = None,
) -> list[Packet]:
    """Render saved accepted steps using detached tool records and source documents.

    `approvals` holds the response's approval requests by run ID and tool call
    ID; each shows in its call's card, with its decision once it has one. A
    background agent's request shows in the card of the call that started the
    agent, with the agent's name. `questions` holds the response's questions
    by run ID and the call that asked, which show the same way. The
    calls of a suspended response that have no result stay open, as its stream
    left them. With `open_calls`, the replay starts a stream that continues the
    response: it collects the renderer of each call it draws, ended or open
    and in child runs too, by run, message and call ID, so that the call's
    live events reuse its card, and sends no stop; `run_documents` then
    collects, by run ID, the documents of each replayed run, which its live
    messages add to. The session response carries the saved message error separately.
    Stop packets close rendering; they do not classify execution success or
    failure.
    """
    layout = layout or ResponseLayout()
    packets: list[Packet] = []
    documents_so_far = RunDocuments()
    asking_calls = _program_calls_by_request(response)
    for step in response.steps:
        packets.extend(user_message_packets(step.input_messages, layout, parent))
        message = step.message
        message_id = _message_identity(message)
        setting = settings.get(message_id) or MessageRendering()
        documents_so_far = documents_so_far.add_steps([(setting, documents)])
        if run_documents is not None:
            run_documents[response.run_id] = documents_so_far
        renderer = MessageRenderer(setting, documents_so_far, layout, parent)
        packets.extend(renderer.complete(message))
        calls = [
            call
            for call in message.tool_calls
            if not is_hidden_call(call.name, call.id)
        ]
        if not calls:
            continue
        for call in calls:
            tool_placement = renderer.tool_placement(call.id)
            record = records.get((message_id, call.id))
            execution = step.tools.get(call.id)
            result = execution.result if execution is not None else None
            details = result.details if result is not None else None
            if (
                result is not None
                and isinstance(details, SearchDocsResponse)
                and record is not None
            ):
                search = details.model_copy(update={"search_docs": record.search_docs})
                result = result.model_copy(update={"details": search})
            elif result is not None and details is not None:
                # Nested results keep documents as citation numbers; the call's
                # saved documents and the response's documents refill them.
                saved_documents = record.search_docs if record is not None else []
                restored = restored_result_details(
                    details,
                    {
                        **documents,
                        **{doc.document_id: doc for doc in saved_documents},
                    },
                )
                result = result.model_copy(update={"details": restored})
            details = result.details if result is not None else None
            if (
                result is not None
                and isinstance(details, CustomToolCallSummary)
                and details.integration_kind is None
                and record is not None
                and record.integration_kind is not None
            ):
                result = result.model_copy(
                    update={
                        "details": details.model_copy(
                            update={"integration_kind": record.integration_kind}
                        )
                    }
                )
            renderer_of_call = tool_renderer(
                executed_call(call, execution),
                tool_placement,
                record.tool_id if record is not None else None,
                execution.display_name if execution is not None else None,
            )
            waits = result is None and response.status == RunStatus.SUSPENDED
            renderer_of_call.ended_without_result = result is None and not waits
            packets.extend(renderer_of_call.start())
            # A parked program has saved no result that names its waiting
            # call: the call shows as the live stream started it.
            started_calls: set[int] = set()
            for approval in approvals.get((response.run_id, call.id), ()):
                approval_id = str(approval.id)
                approval_placement, waiting_start = _request_placement(
                    approval, tool_placement, asking_calls, started_calls
                )
                packets.extend(waiting_start)
                packets.append(
                    Packet(
                        placement=approval_placement,
                        obj=ToolApprovalRequest(
                            approval_id=approval_id,
                            tool_call_id=call.id,
                            tool_name=approval.tool_name,
                            display_name=approval.display_name,
                            arguments=approval.arguments,
                            # A hook's ask is for this call only.
                            # A request whose action is gone takes no grant.
                            can_approve_for_chat=approval.reason is None
                            and (key := approval.builtin_action or approval.action_key)
                            is not None
                            and not always_asks(approval.integration_kind, key),
                            agent_name=approval.agent_name,
                            app_name=approval.app_name,
                            reason=approval.reason,
                        ),
                    )
                )
                if approval.decision is None:
                    continue
                packets.append(
                    Packet(
                        placement=approval_placement,
                        obj=(
                            renderer_of_call.approval_resolved(
                                approval_id,
                                "approved",
                                auto_approved=True,
                                auto_reason=approval.decision_reason,
                            )
                            if approval.decided_via == ApprovalDecidedVia.AUTO_MODEL
                            else renderer_of_call.approval_resolved(
                                approval_id, approval_outcome(ended_answer(approval))
                            )
                        ),
                    )
                )
            for question in questions.get((response.run_id, call.id), []):
                question_placement, waiting_start = _request_placement(
                    question, tool_placement, asking_calls, started_calls
                )
                packets.extend(waiting_start)
                packets.append(
                    Packet(
                        placement=question_placement,
                        obj=ToolQuestionRequest(
                            question_request_id=str(question.id),
                            tool_call_id=call.id,
                            questions=question.questions,
                            agent_name=question.agent_name,
                            elicitation=ElicitationPrompt(
                                server_name=question.elicitation.server_name,
                                message=question.elicitation.message,
                            )
                            if question.elicitation is not None
                            else None,
                        ),
                    )
                )
                if question.outcome is not None:
                    packets.append(
                        Packet(
                            placement=question_placement,
                            obj=question_resolved(
                                str(question.id),
                                question_answer(question.id, question),
                            ),
                        )
                    )
            for child in response.child_runs:
                if (
                    call.name in AGENT_START_TOOL_NAMES
                    or child.parent_message_id != message_id
                    or child.parent_tool_call_id != call.id
                ):
                    continue
                renderer_of_call.has_child_output = True
                child_packets = replay_response(
                    child,
                    records,
                    settings,
                    documents,
                    layout,
                    tool_placement,
                    approvals=approvals,
                    questions=questions,
                    open_calls=open_calls,
                    run_documents=run_documents,
                )
                # A named agent's requests show under its name, as live.
                if (
                    call.name == ASK_MENTIONED_AGENT_TOOL_NAME
                    and child.agent_description
                ):
                    child_packets = [
                        _asked_by(packet, child.agent_description)
                        for packet in child_packets
                    ]
                packets.extend(child_packets)
            if open_calls is not None:
                open_calls[(response.run_id, message_id, call.id)] = renderer_of_call
            if not waits:
                packets.extend(renderer_of_call.complete(result))
    if response.parent_run_id is None and open_calls is None:
        packets.append(
            Packet(
                placement=Placement(turn_index=0),
                obj=overall_stop(response.status, response.failure),
            )
        )
    return packets
