"""Records about a person's email that no schedule owns."""

from datetime import datetime

from pydantic import BaseModel


class OptOut(BaseModel):
    """When the person unsubscribed from the optional emails."""

    at: datetime
