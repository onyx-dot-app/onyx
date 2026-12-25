"""Request and result models of the personal index re-check."""

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict


class AccessResult(str, Enum):
    GRANTED = "GRANTED"
    # The source says no, or the item is gone.
    REVOKED = "REVOKED"
    # Timeout, rate limit, server error, or not in the answer.
    UNKNOWN = "UNKNOWN"


class DocumentAccessCheck(BaseModel):
    """One document to check. A field that a connector needs comes with that
    connector's re-check; it is optional, so other connectors keep working."""

    model_config = ConfigDict(frozen=True)

    document_id: str


class IntegrationAccessToken(BaseModel):
    access_token: str
    expires_at: datetime | None
