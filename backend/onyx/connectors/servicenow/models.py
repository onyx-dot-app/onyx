"""ServiceNow records and credentials, holding only the fields the connector
requests. The Table API returns every value as a string."""

from datetime import date, datetime, timezone
from enum import Enum

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

# The Table API's date and time format with sysparm_display_value=false: UTC.
SERVICENOW_DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"
PUBLISHED_STATE = "published"


def parse_servicenow_datetime(value: str) -> datetime:
    return datetime.strptime(value, SERVICENOW_DATETIME_FORMAT).replace(
        tzinfo=timezone.utc
    )


def format_servicenow_datetime(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime(SERVICENOW_DATETIME_FORMAT)


class ServiceNowAuthMethod(str, Enum):
    BASIC = "basic"
    OAUTH_CLIENT_CREDENTIALS = "oauth_client_credentials"


class ServiceNowCredential(BaseModel):
    """The stored credential: a user name and password, or an OAuth client
    that the instance lets use the client credentials grant."""

    model_config = ConfigDict(extra="ignore")

    authentication_method: ServiceNowAuthMethod = ServiceNowAuthMethod.BASIC
    servicenow_username: str = ""
    servicenow_password: str = ""
    servicenow_client_id: str = ""
    servicenow_client_secret: str = ""

    @model_validator(mode="after")
    def _fields_of_the_method(self) -> "ServiceNowCredential":
        if self.authentication_method is ServiceNowAuthMethod.BASIC:
            if not self.servicenow_username or not self.servicenow_password:
                raise ValueError("Basic authentication needs a user name and password.")
        elif not self.servicenow_client_id or not self.servicenow_client_secret:
            raise ValueError("OAuth client credentials need a client ID and secret.")
        return self


class _ServiceNowRecord(BaseModel):
    # The Table API adds fields that a request does not name only when it
    # asks for none, so unknown keys are ignored rather than rejected.
    model_config = ConfigDict(extra="ignore")


class ServiceNowKnowledgeBase(_ServiceNowRecord):
    sys_id: str
    title: str = ""
    active: bool = True


class ServiceNowCategory(_ServiceNowRecord):
    sys_id: str
    label: str = ""
    kb_knowledge_base: str = ""
    # A category or, for a top-level category, its knowledge base.
    parent_id: str = ""
    active: bool = True


class ServiceNowSlimArticle(_ServiceNowRecord):
    sys_id: str
    kb_knowledge_base: str = ""
    kb_category: str = ""
    valid_to: date | None = None
    sys_created_on: datetime

    @field_validator("valid_to", mode="before")
    @classmethod
    def _empty_date(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("sys_created_on", mode="before")
    @classmethod
    def _parse_datetime(cls, value: object) -> object:
        return parse_servicenow_datetime(value) if isinstance(value, str) else value

    def is_expired(self, today: date) -> bool:
        """The instance hides an article past its Valid to date."""
        return self.valid_to is not None and self.valid_to < today


class ServiceNowArticle(ServiceNowSlimArticle):
    number: str = ""
    short_description: str = ""
    # HTML.
    text: str = ""
    sys_updated_on: datetime

    @field_validator("sys_updated_on", mode="before")
    @classmethod
    def _parse_updated(cls, value: object) -> object:
        return parse_servicenow_datetime(value) if isinstance(value, str) else value
