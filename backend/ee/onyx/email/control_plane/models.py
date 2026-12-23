"""The emails the control plane asks the data plane to send, told apart by
``key``. A key belongs here only when the email's facts live in the control
plane, such as Stripe data, PDL results or a signed license; an email whose
facts the data plane has is sent by the data plane on its own."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from ee.onyx.utils.license_expiry import ExpiryWarningStage
from onyx.db.engine.tenant_utils import is_workspace_id
from onyx.email.models import EmailOutcome

# A signed license is about 2 KB.
_MAX_LICENSE_DATA_CHARS = 16 * 1024


class ControlPlaneEmail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recipient: EmailStr


class FounderFeedbackRequest(ControlPlaneEmail):
    """The founder's request for a short call, to the person who created a
    workspace."""

    key: Literal["founder_feedback"]
    tenant_id: str

    @field_validator("tenant_id")
    @classmethod
    def _is_workspace(cls, tenant_id: str) -> str:
        if not is_workspace_id(tenant_id):
            raise ValueError("tenant_id does not name a workspace")
        return tenant_id


class LicenseExpiryRequest(ControlPlaneEmail):
    """A license expiry warning to the person who registered a self-hosted
    license. It names no workspace."""

    key: Literal["license_expiry"]
    stage: Literal[
        ExpiryWarningStage.T_30D,
        ExpiryWarningStage.T_14D,
        ExpiryWarningStage.T_1D,
        ExpiryWarningStage.GRACE,
    ]
    expires_at: datetime


class LicenseDeliveryRequest(ControlPlaneEmail):
    """A new Enterprise license, attached, to the person the control plane
    chose, with a copy to ``cc``. It names no workspace."""

    # The license is a credential, so no validation error repeats it.
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    key: Literal["license_delivery"]
    cc: EmailStr | None = None
    license_data: Annotated[
        str, Field(min_length=1, max_length=_MAX_LICENSE_DATA_CHARS)
    ]


EmailRequest = Annotated[
    FounderFeedbackRequest | LicenseExpiryRequest | LicenseDeliveryRequest,
    Field(discriminator="key"),
]


class ControlPlaneEmailResponse(BaseModel):
    outcome: EmailOutcome
