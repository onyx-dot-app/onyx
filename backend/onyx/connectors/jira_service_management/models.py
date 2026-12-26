"""Jira Service Management REST entities used by the connector."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _JsmEntity(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class JsmDate(_JsmEntity):
    epoch_millis: int | None = Field(default=None, alias="epochMillis")
    iso8601: str | None = None


class JsmUser(_JsmEntity):
    display_name: str | None = Field(default=None, alias="displayName")
    email_address: str | None = Field(default=None, alias="emailAddress")
    account_id: str | None = Field(default=None, alias="accountId")
    name: str | None = None


class JsmServiceDesk(_JsmEntity):
    id: str
    project_id: str | None = Field(default=None, alias="projectId")
    project_name: str | None = Field(default=None, alias="projectName")
    project_key: str | None = Field(default=None, alias="projectKey")


class JsmRequestFieldValue(_JsmEntity):
    field_id: str = Field(alias="fieldId")
    label: str | None = None
    value: Any = None
    rendered_value: Any = Field(default=None, alias="renderedValue")


class JsmStatus(_JsmEntity):
    status: str
    status_category: str | None = Field(default=None, alias="statusCategory")
    status_date: JsmDate | None = Field(default=None, alias="statusDate")


class JsmRequest(_JsmEntity):
    issue_id: str = Field(alias="issueId")
    issue_key: str = Field(alias="issueKey")
    summary: str | None = None
    request_type_id: str | None = Field(default=None, alias="requestTypeId")
    service_desk_id: str | None = Field(default=None, alias="serviceDeskId")
    created_date: JsmDate | None = Field(default=None, alias="createdDate")
    reporter: JsmUser | None = None
    request_field_values: list[JsmRequestFieldValue] = Field(
        default_factory=list, alias="requestFieldValues"
    )
    current_status: JsmStatus | None = Field(default=None, alias="currentStatus")


class JsmComment(_JsmEntity):
    id: str
    body: Any = None
    public: bool = True
    author: JsmUser | None = None
    created: JsmDate | None = None


class JsmPage(_JsmEntity):
    size: int = 0
    start: int = 0
    limit: int = 0
    is_last_page: bool = Field(default=True, alias="isLastPage")
    values: list[dict[str, Any]] = Field(default_factory=list)
