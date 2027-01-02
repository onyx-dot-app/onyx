import datetime
from enum import Enum
from typing import Generic, Optional, TypeVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from onyx.db.enums import AccountType, UsageType, WindowAnchor
from onyx.db.models import User
from onyx.server.tenant_usage_limits import TenantUsageLimitKeys

DataT = TypeVar("DataT")


class StatusResponse(BaseModel, Generic[DataT]):
    success: bool
    message: Optional[str] = None
    data: Optional[DataT] = None


class ApiKey(BaseModel):
    api_key: str


class IdReturn(BaseModel):
    id: int


class MinimalUserSnapshot(BaseModel):
    """How a user shows to other users: the fields of an avatar and a display
    name. A source with no user row gives the id and the email only."""

    id: UUID
    email: str
    personal_name: str | None = None
    preferred_name: str | None = None
    profile_image_file_id: str | None = None

    @classmethod
    def from_user_model(cls, user: User) -> "MinimalUserSnapshot":
        return cls(
            id=user.id,
            email=user.email,
            personal_name=user.personal_name,
            preferred_name=user.preferred_name,
            profile_image_file_id=user.profile_image_file_id,
        )


class UserGroupInfo(BaseModel):
    id: int
    name: str


class FullUserSnapshot(BaseModel):
    id: UUID
    email: str
    account_type: AccountType
    is_admin: bool = False
    is_active: bool
    password_configured: bool
    personal_name: str | None
    preferred_name: str | None = None
    profile_image_file_id: str | None = None
    created_at: datetime.datetime
    updated_at: datetime.datetime
    # Most recent chat activity. None when the user has never chatted. Distinct
    # from `updated_at`, which only moves when the user row itself is written.
    last_active: datetime.datetime | None = None
    groups: list[UserGroupInfo]
    is_scim_synced: bool

    @classmethod
    def from_user_model(
        cls,
        user: User,
        groups: list[UserGroupInfo] | None = None,
        is_scim_synced: bool = False,
        is_admin: bool = False,
        last_active: datetime.datetime | None = None,
    ) -> "FullUserSnapshot":
        return cls(
            id=user.id,
            email=user.email,
            account_type=user.account_type,
            is_admin=is_admin,
            is_active=user.is_active,
            password_configured=user.password_configured,
            personal_name=user.personal_name,
            preferred_name=user.preferred_name,
            profile_image_file_id=user.profile_image_file_id,
            created_at=user.created_at,
            updated_at=user.updated_at,
            last_active=last_active,
            groups=groups or [],
            is_scim_synced=is_scim_synced,
        )


class DisplayPriorityRequest(BaseModel):
    display_priority_map: dict[int, int]


class InvitedUserSnapshot(BaseModel):
    email: str


"""
Tenant usage limit plans (used in ``onyx.server.usage_limits``)
"""


class LimitScope(str, Enum):
    """Whose usage a limit counts."""

    TENANT = "tenant"
    # Each user's own usage. The check needs the user.
    USER = "user"


class LimitMeasure(str, Enum):
    """Where a limit's current usage is read from."""

    # A tenant_usage_counter row. Checked before the call, added after it, so one
    # call can pass the line; callers that need an exact stop pass the amount
    # they are about to use as ``pending_amount``.
    COUNTER = "counter"
    # A count of rows that already exist, such as the images a user's chats
    # generated. Nothing is added after a call: the rows are the usage.
    DERIVED = "derived"


class LimitWindow(BaseModel):
    """How long usage is counted before it starts again from zero."""

    model_config = ConfigDict(frozen=True)

    anchor: WindowAnchor
    # Length of one period. None means one period that never ends.
    length_seconds: int | None = None

    @model_validator(mode="after")
    def _length_is_valid(self) -> "LimitWindow":
        if self.anchor == WindowAnchor.CALENDAR and self.length_seconds is None:
            raise ValueError("A calendar window needs a length")
        if self.length_seconds is not None and self.length_seconds <= 0:
            raise ValueError("A window length must be positive")
        return self


class LimitPolicyName(str, Enum):
    """The plans. Each has one ``LimitPolicy``."""

    CLOUD_TRIAL = "cloud_trial"
    CLOUD_PAID = "cloud_paid"
    PLAYGROUND = "playground"


class Allowance(BaseModel):
    """One limit in one plan: how much, over what period, whose usage, where to
    read it, and which override field can replace the amount."""

    model_config = ConfigDict(frozen=True)

    limit: int
    scope: LimitScope = LimitScope.TENANT
    measure: LimitMeasure = LimitMeasure.COUNTER
    # Required for a COUNTER; it picks the period the count is added up in.
    # Changing a counter's window starts its count again from 0: the new
    # period is a new row, and the usage counted under the old window is not
    # carried over (its rows stay, unread). Changing only ``limit`` keeps the
    # count. To carry usage over, add the old total into the new period's row
    # when the change ships, or read the old window's usage alongside the new.
    window: LimitWindow | None = None
    # Cloud only: the override field that replaces ``limit`` for one tenant.
    override_field: TenantUsageLimitKeys | None = None

    @model_validator(mode="after")
    def _measure_fits_window_and_scope(self) -> "Allowance":
        if self.measure == LimitMeasure.COUNTER:
            if self.window is None:
                raise ValueError("A counter allowance needs a window")
            if self.scope == LimitScope.USER:
                raise ValueError("A counter counts a whole tenant, not one user")
        if self.measure == LimitMeasure.DERIVED and self.window is not None:
            raise ValueError("A derived allowance cannot have a window yet")
        return self


class LimitPolicy(BaseModel):
    """All limits of one plan. A limit not listed here is not limited."""

    model_config = ConfigDict(frozen=True)

    name: LimitPolicyName
    allowances: dict[UsageType, Allowance]


class CapUsage(BaseModel):
    """One playground cap as it applies to the tenant, with what is used."""

    used: int
    limit: int


class PlaygroundCaps(BaseModel):
    """The playground's caps for the admin pages that show them before they
    are hit. Every field is None off the playground."""

    connectors: CapUsage | None = None
    # Pages a web connector's sitemap may list.
    sitemap_pages: int | None = None
    # Megabytes one file uploaded to a File connector may have.
    connector_file_mb: int | None = None
    mcp_servers: CapUsage | None = None
    custom_apis: CapUsage | None = None


class TrialDates(BaseModel):
    """A playground trial's end, and the end of the read-only week after it,
    when the tenant's data is deleted. None when not known."""

    end: datetime.datetime | None = None
    delete_at: datetime.datetime | None = None
