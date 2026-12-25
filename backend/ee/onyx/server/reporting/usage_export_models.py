from datetime import datetime
from enum import Enum
from uuid import UUID

from pydantic import BaseModel

from onyx.db.enums import TaskStatus

USAGE_REPORT_MEDIA_TYPE = "application/zip"


class FlowType(str, Enum):
    CHAT = "chat"
    SLACK = "slack"


class ChatMessageSkeleton(BaseModel):
    message_id: int
    chat_session_id: UUID
    user_id: str | None
    flow_type: FlowType
    time_sent: datetime
    assistant_name: str | None
    user_email: str | None
    number_of_tokens: int
    # Display name of the LLM that generated the assistant reply this row
    # represents. Multi-model branches produce one row per assistant child of
    # the same user message. None when there is no assistant reply yet
    # (orphan / errored / still streaming) or the model was never recorded.
    llm_model: str | None


class UserSkeleton(BaseModel):
    user_id: str
    is_active: bool


# The longest name that an admin can give a report.
USAGE_REPORT_NAME_MAX_LENGTH = 100


class UsageReportMetadata(BaseModel):
    report_name: str
    # The name that an admin gave the report. None shows the period.
    display_name: str | None
    requestor: str | None
    time_created: datetime
    period_from: datetime | None  # None = All time
    period_to: datetime | None


class UsageReportRequest(BaseModel):
    """What an admin asked for. The job row stores it until the report is ready."""

    requestor_user_id: UUID | None
    # None for both is all time.
    period_from: datetime | None
    period_to: datetime | None


class UsageReportJobRequest(BaseModel):
    """`UsageReportRequest` for a page: the requestor as an email."""

    requestor: str | None
    period_from: datetime | None
    period_to: datetime | None


class UsageReportJob(BaseModel):
    report_id: UUID
    status: TaskStatus
    time_created: datetime
    # None for a job that an earlier release registered.
    request: UsageReportJobRequest | None
