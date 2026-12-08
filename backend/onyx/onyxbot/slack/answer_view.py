from enum import Enum

from pydantic import BaseModel

from onyx.chat.models import AnswerStreamPart
from onyx.server.query_and_chat.models import MessageResponseIDInfo
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    AWAITING_USER,
    USER_CANCELLED,
    AgentResponseDelta,
    ApplyPatchStart,
    BaseObj,
    CodeModeStart,
    CustomToolStart,
    DeepResearchPlanStart,
    ExecCommandStart,
    FileReaderStart,
    ImageGenerationFinal,
    ImageGenerationToolStart,
    MemoryToolStart,
    OpenUrlStart,
    OverallStop,
    Packet,
    PacketException,
    PostgresToolStart,
    PublishFilesEnd,
    PublishFilesStart,
    PythonToolStart,
    ResearchAgentStart,
    SearchToolFilterDelta,
    SearchToolStart,
    SectionEnd,
    StreamingError,
    ToolApprovalRequest,
    ToolApprovalResolved,
    WriteStdinStart,
)

THINKING = "is thinking…"

_STEP_TITLES: dict[type[BaseObj], str] = {
    OpenUrlStart: "Reading pages",
    PythonToolStart: "Running code",
    CodeModeStart: "Running code",
    ImageGenerationToolStart: "Generating an image",
    FileReaderStart: "Reading files",
    MemoryToolStart: "Updating memory",
    PostgresToolStart: "Querying data",
    ResearchAgentStart: "Researching",
    DeepResearchPlanStart: "Planning research",
    ExecCommandStart: "Running a command",
    WriteStdinStart: "Running a command",
    ApplyPatchStart: "Editing files",
    PublishFilesStart: "Publishing files",
}


class TurnOutcome(str, Enum):
    FINISHED = "finished"
    AWAITING_APPROVAL = "awaiting_approval"
    STOPPED = "stopped"
    FAILED = "failed"


class SlackAnswerView(BaseModel):
    text: str = ""
    # The running tool steps, by placement, with their titles.
    open_steps: dict[str, str] = {}
    pending_approvals: list[ToolApprovalRequest] = []
    generated_file_ids: list[str] = []
    message_id: int | None = None
    stop_reason: str | None = None
    error: StreamingError | None = None
    internal_search_steps: set[str] = set()
    internal_search_returned: bool = False

    @property
    def outcome(self) -> TurnOutcome:
        if self.stop_reason == USER_CANCELLED:
            return TurnOutcome.STOPPED
        if self.error is not None or self.message_id is None:
            return TurnOutcome.FAILED
        if self.stop_reason == AWAITING_USER:
            return TurnOutcome.AWAITING_APPROVAL
        if self.stop_reason == "finished":
            return TurnOutcome.FINISHED
        return TurnOutcome.FAILED

    @property
    def status(self) -> str:
        """The thread status: the latest running step, or thinking."""
        if not self.open_steps:
            return THINKING
        title = list(self.open_steps.values())[-1]
        return f"is {title[:1].lower()}{title[1:]}…"


def _step_key(placement: Placement) -> str:
    return f"{placement.turn_index}.{placement.tab_index}.{placement.sub_turn_index}"


def _step_title(obj: BaseObj) -> str | None:
    if isinstance(obj, SearchToolStart):
        return "Searching the web" if obj.is_internet_search else "Searching"
    if isinstance(obj, CustomToolStart):
        return f"Using {obj.display_name}"
    return _STEP_TITLES.get(type(obj))


def apply_part(view: SlackAnswerView, part: AnswerStreamPart) -> bool:
    """Fold one stream part into the view. True when the status changed."""
    if isinstance(part, MessageResponseIDInfo):
        view.message_id = part.reserved_assistant_message_id
    elif isinstance(part, StreamingError):
        view.error = part
    if not isinstance(part, Packet):
        return False

    obj = part.obj
    key = _step_key(part.placement)
    if isinstance(obj, AgentResponseDelta):
        if part.placement.sub_turn_index is None:
            view.text += obj.content or ""
    elif (title := _step_title(obj)) is not None:
        if isinstance(obj, SearchToolStart) and not obj.is_internet_search:
            view.internal_search_steps.add(key)
        view.open_steps[key] = title
        return True
    elif isinstance(obj, (SectionEnd, PacketException)):
        return view.open_steps.pop(key, None) is not None
    elif isinstance(obj, SearchToolFilterDelta):
        view.internal_search_returned |= key in view.internal_search_steps
    elif isinstance(obj, ImageGenerationFinal):
        view.generated_file_ids.extend(image.file_id for image in obj.images)
    elif isinstance(obj, PublishFilesEnd):
        view.generated_file_ids.extend(file.file_id for file in obj.files)
    elif isinstance(obj, ToolApprovalRequest):
        view.pending_approvals.append(obj)
    elif isinstance(obj, ToolApprovalResolved):
        view.pending_approvals = [
            request
            for request in view.pending_approvals
            if request.approval_id != obj.approval_id
        ]
    elif isinstance(obj, OverallStop):
        view.stop_reason = obj.stop_reason
    return False
