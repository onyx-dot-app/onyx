from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from onyx.connectors.cross_connector_utils.miscellaneous_utils import time_str_to_utc
from onyx.connectors.models import BasicExpertInfo, ConnectorCheckpoint


class JsmDateValue(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    epoch_millis: int | None = Field(default=None, alias="epochMillis")
    iso8601: str | None = None
    jira: str | None = None
    friendly: str | None = None

    def to_utc(self) -> datetime | None:
        if self.epoch_millis is not None:
            return datetime.fromtimestamp(self.epoch_millis / 1000.0, tz=timezone.utc)
        raw = self.iso8601 or self.jira
        if not raw:
            return None
        try:
            return time_str_to_utc(raw)
        except ValueError:
            return None


class JsmUser(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    account_id: str | None = Field(default=None, alias="accountId")
    name: str | None = None
    display_name: str | None = Field(default=None, alias="displayName")
    email_address: str | None = Field(default=None, alias="emailAddress")

    def to_expert_info(self) -> BasicExpertInfo | None:
        display_name = self.display_name or self.name
        if not display_name and not self.email_address:
            return None
        return BasicExpertInfo(
            display_name=display_name,
            email=self.email_address or None,
        )


class JsmServiceDesk(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    project_id: str = Field(alias="projectId")
    project_name: str = Field(alias="projectName")
    project_key: str = Field(alias="projectKey")
    portal_url: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_payload(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        for key in ("id", "projectId", "project_id"):
            if key in normalized and normalized[key] is not None:
                normalized[key] = str(normalized[key])
        if "portal_url" not in normalized:
            links = normalized.get("_links")
            if isinstance(links, dict):
                portal = links.get("portal") or links.get("web")
                if isinstance(portal, str) and portal:
                    normalized["portal_url"] = portal
        return normalized


class JsmRequestType(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    description: str | None = None
    service_desk_id: str | None = Field(default=None, alias="serviceDeskId")

    @model_validator(mode="before")
    @classmethod
    def _coerce_ids(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        for key in ("id", "serviceDeskId", "service_desk_id"):
            if key in normalized and normalized[key] is not None:
                normalized[key] = str(normalized[key])
        return normalized


class JsmRequestFieldValue(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    field_id: str = Field(alias="fieldId")
    label: str = ""
    value: Any = None
    rendered_value: Any = Field(default=None, alias="renderedValue")


class JsmRequestStatus(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    status: str
    status_category: str | None = Field(default=None, alias="statusCategory")
    status_date: JsmDateValue | None = Field(default=None, alias="statusDate")


class JsmRequestLinks(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    web: str | None = None
    agent: str | None = None
    self_url: str | None = Field(default=None, alias="self")


class JsmCustomerRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    issue_id: str = Field(alias="issueId")
    issue_key: str = Field(alias="issueKey")
    service_desk_id: str = Field(alias="serviceDeskId")
    request_type_id: str | None = Field(default=None, alias="requestTypeId")
    request_type: JsmRequestType | None = Field(default=None, alias="requestType")
    created_date: JsmDateValue | None = Field(default=None, alias="createdDate")
    reporter: JsmUser | None = None
    request_field_values: list[JsmRequestFieldValue] = Field(
        default_factory=list, alias="requestFieldValues"
    )
    current_status: JsmRequestStatus | None = Field(default=None, alias="currentStatus")
    links: JsmRequestLinks = Field(default_factory=JsmRequestLinks, alias="_links")
    participants: list[JsmUser] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_request(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        for key in (
            "issueId",
            "issue_id",
            "serviceDeskId",
            "service_desk_id",
            "requestTypeId",
            "request_type_id",
        ):
            if key in normalized and normalized[key] is not None:
                normalized[key] = str(normalized[key])
        raw_participants = normalized.get("participants")
        if isinstance(raw_participants, dict) and isinstance(
            raw_participants.get("values"), list
        ):
            normalized["participants"] = raw_participants["values"]
        elif raw_participants is None:
            participant = normalized.get("participant")
            if isinstance(participant, dict) and isinstance(
                participant.get("values"), list
            ):
                normalized["participants"] = participant["values"]
            elif isinstance(participant, list):
                normalized["participants"] = participant
            elif "participants" in normalized:
                normalized["participants"] = []
        return normalized


class JsmComment(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    body: Any = ""
    public: bool = True
    author: JsmUser | None = None
    created: JsmDateValue | None = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_id(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        if "id" in normalized and normalized["id"] is not None:
            normalized["id"] = str(normalized["id"])
        return normalized


class JsmSlaCycle(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    breached: bool = False
    paused: bool = False
    within_calendar_hours: bool | None = Field(
        default=None, alias="withinCalendarHours"
    )
    goal_duration_friendly: str | None = None
    elapsed_time_friendly: str | None = None
    remaining_time_friendly: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _extract_durations(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        mapping = (
            ("goalDuration", "goal_duration_friendly"),
            ("elapsedTime", "elapsed_time_friendly"),
            ("remainingTime", "remaining_time_friendly"),
        )
        for source_key, target_key in mapping:
            if target_key not in normalized:
                raw_duration = normalized.get(source_key)
                if isinstance(raw_duration, dict):
                    friendly = raw_duration.get("friendly")
                    if isinstance(friendly, str) and friendly:
                        normalized[target_key] = friendly
        return normalized


class JsmSlaMetric(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    ongoing_cycle: JsmSlaCycle | None = Field(default=None, alias="ongoingCycle")
    completed_cycles: list[JsmSlaCycle] = Field(
        default_factory=list, alias="completedCycles"
    )

    @model_validator(mode="before")
    @classmethod
    def _coerce_id(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        if "id" in normalized and normalized["id"] is not None:
            normalized["id"] = str(normalized["id"])
        return normalized


class JsmServiceDeskPage(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    values: list[JsmServiceDesk] = Field(default_factory=list)
    start: int = 0
    limit: int = 50
    is_last_page: bool = Field(default=True, alias="isLastPage")


class JsmProjectIssue(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    key: str
    created: datetime | None = None
    updated: datetime | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_issue(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        if "id" in normalized and normalized["id"] is not None:
            normalized["id"] = str(normalized["id"])
        fields = normalized.get("fields")
        if isinstance(fields, dict):
            for field_name in ("created", "updated"):
                if field_name not in normalized and field_name in fields:
                    raw_value = fields[field_name]
                    if isinstance(raw_value, str) and raw_value.strip():
                        try:
                            normalized[field_name] = time_str_to_utc(raw_value)
                        except ValueError:
                            normalized[field_name] = None
                    elif isinstance(raw_value, datetime):
                        normalized[field_name] = raw_value
        return normalized


class JsmProjectIssuePage(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    issues: list[JsmProjectIssue] = Field(default_factory=list)
    next_page_token: str | None = Field(default=None, alias="nextPageToken")
    is_last: bool | None = Field(default=None, alias="isLast")
    start_at: int = Field(default=0, alias="startAt")
    max_results: int = Field(default=50, alias="maxResults")
    total: int | None = None


class JsmCommentPage(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    values: list[JsmComment] = Field(default_factory=list)
    start: int = 0
    limit: int = 50
    is_last_page: bool = Field(default=True, alias="isLastPage")


class JsmSlaPage(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    values: list[JsmSlaMetric] = Field(default_factory=list)
    start: int = 0
    limit: int = 50
    is_last_page: bool = Field(default=True, alias="isLastPage")


class JsmCheckpoint(ConnectorCheckpoint):
    service_desk_id: str | None = None
    service_desk_name: str | None = None
    service_desk_project_key: str | None = None
    start_at: int = 0
    next_page_token: str | None = None
    last_seen_issue_key: str | None = None
    last_seen_issue_id: str | None = None
    last_seen_issue_created: datetime | None = None
    seen_issue_keys: list[str] = Field(default_factory=list)
    yielded_hierarchy_node: bool = False
