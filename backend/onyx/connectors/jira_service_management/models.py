from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _JsmModel(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class JsmDate(_JsmModel):
    iso8601: str | None = None
    epoch_millis: int | None = Field(default=None, alias="epochMillis")

    def to_utc_datetime(self) -> datetime | None:
        if self.epoch_millis is not None:
            return datetime.fromtimestamp(self.epoch_millis / 1000, tz=timezone.utc)
        if self.iso8601:
            try:
                parsed = datetime.fromisoformat(self.iso8601)
                if parsed.tzinfo is None:
                    return parsed.replace(tzinfo=timezone.utc)
                return parsed.astimezone(timezone.utc)
            except ValueError:
                return None
        return None


class JsmUser(_JsmModel):
    account_id: str | None = Field(default=None, alias="accountId")
    email_address: str | None = Field(default=None, alias="emailAddress")
    display_name: str | None = Field(default=None, alias="displayName")
    name: str | None = None


class JsmLinks(_JsmModel):
    web: str | None = None
    agent: str | None = None
    self_url: str | None = Field(default=None, alias="self")


class JsmServiceDesk(_JsmModel):
    id: str
    project_id: str | None = Field(default=None, alias="projectId")
    project_key: str = Field(alias="projectKey")
    project_name: str | None = Field(default=None, alias="projectName")
    links: JsmLinks | None = Field(default=None, alias="_links")


class JsmRequestType(_JsmModel):
    id: str
    service_desk_id: str | None = Field(default=None, alias="serviceDeskId")
    name: str
    description: str | None = None
    issue_type_id: str | None = Field(default=None, alias="issueTypeId")


class JsmFieldValue(_JsmModel):
    field_id: str = Field(alias="fieldId")
    label: str | None = None
    value: Any = None
    rendered_value: Any = Field(default=None, alias="renderedValue")


class JsmStatus(_JsmModel):
    status: str | None = None
    status_category: str | None = Field(default=None, alias="statusCategory")
    status_date: JsmDate | None = Field(default=None, alias="statusDate")


class JsmComment(_JsmModel):
    id: str
    body: Any = None
    public: bool = True
    author: JsmUser | None = None
    created: JsmDate | None = None


class JsmProjectIssueRef(_JsmModel):
    """Lightweight issue reference returned by Jira project-wide JQL search."""

    id: str
    key: str
    updated: JsmDate | None = None
    created: JsmDate | None = None
    summary: str | None = None


class JsmCustomerRequest(_JsmModel):
    issue_id: str = Field(alias="issueId")
    issue_key: str = Field(alias="issueKey")
    request_type_id: str | None = Field(default=None, alias="requestTypeId")
    service_desk_id: str = Field(alias="serviceDeskId")
    created_date: JsmDate | None = Field(default=None, alias="createdDate")
    # Populated from the Jira issue's actual `fields.updated` timestamp during
    # project-wide enumeration so field/description edits are captured accurately.
    issue_updated: JsmDate | None = None
    reporter: JsmUser | None = None
    request_field_values: list[JsmFieldValue] = Field(
        default_factory=list, alias="requestFieldValues"
    )
    current_status: JsmStatus | None = Field(default=None, alias="currentStatus")
    links: JsmLinks | None = Field(default=None, alias="_links")


class JsmPage(_JsmModel):
    size: int = 0
    start: int = 0
    limit: int = 50
    is_last_page: bool = Field(default=True, alias="isLastPage")
    values: list[dict[str, Any]] = Field(default_factory=list)
