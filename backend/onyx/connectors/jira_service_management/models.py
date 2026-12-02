"""Jira Service Management REST API v1 entities."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _JsmEntity(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class JsmInfo(_JsmEntity):
    version: str | None = None
    platform_version: str | None = Field(default=None, alias="platformVersion")
    is_licensed_for_use: bool = Field(default=True, alias="isLicensedForUse")


class JsmLinks(_JsmEntity):
    self_link: str | None = Field(default=None, alias="self")
    web: str | None = None
    agent: str | None = None


class JsmUser(_JsmEntity):
    account_id: str | None = Field(default=None, alias="accountId")
    name: str | None = None
    key: str | None = None
    email_address: str | None = Field(default=None, alias="emailAddress")
    display_name: str | None = Field(default=None, alias="displayName")


class JsmDate(_JsmEntity):
    iso8601: str | None = None
    epoch_millis: int | None = Field(default=None, alias="epochMillis")
    friendly: str | None = None


class JsmStatus(_JsmEntity):
    status: str | None = None
    status_category: str | None = Field(default=None, alias="statusCategory")
    status_date: JsmDate | None = Field(default=None, alias="statusDate")


class JsmRequestType(_JsmEntity):
    id: str | None = None
    name: str | None = None
    description: str | None = None


class JsmFieldValue(_JsmEntity):
    field_id: str = Field(alias="fieldId")
    label: str | None = None
    value: Any = None
    rendered_value: Any = Field(default=None, alias="renderedValue")


class JsmServiceDesk(_JsmEntity):
    id: str
    project_id: str | None = Field(default=None, alias="projectId")
    project_name: str | None = Field(default=None, alias="projectName")
    project_key: str = Field(alias="projectKey")
    links: JsmLinks | None = Field(default=None, alias="_links")


class JsmComment(_JsmEntity):
    id: str
    body: Any = None
    public: bool = True
    author: JsmUser | None = None
    created: JsmDate | None = None


class JsmCustomerRequest(_JsmEntity):
    issue_id: str = Field(alias="issueId")
    issue_key: str = Field(alias="issueKey")
    service_desk_id: str = Field(alias="serviceDeskId")
    request_type_id: str | None = Field(default=None, alias="requestTypeId")
    created_date: JsmDate | None = Field(default=None, alias="createdDate")
    current_status: JsmStatus | None = Field(default=None, alias="currentStatus")
    reporter: JsmUser | None = None
    participants: list[JsmUser] = Field(default_factory=list)
    request_field_values: list[JsmFieldValue] = Field(
        default_factory=list, alias="requestFieldValues"
    )
    request_type: JsmRequestType | None = Field(default=None, alias="requestType")
    links: JsmLinks | None = Field(default=None, alias="_links")

    @field_validator("participants", mode="before")
    @classmethod
    def _unwrap_participants(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return value.get("values") or []
        return value
