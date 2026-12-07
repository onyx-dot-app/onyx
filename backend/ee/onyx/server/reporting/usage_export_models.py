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
    llm_model: str | None


class UserSkeleton(BaseModel):
    user_id: str
    is_active: bool


class UsageReportMetadata(BaseModel):
    report_name: str
    requestor: str | None
    time_created: datetime
    period_from: datetime | None
    period_to: datetime | None


class UsageReportJob(BaseModel):
    report_id: UUID
    status: TaskStatus
    time_created: datetime
