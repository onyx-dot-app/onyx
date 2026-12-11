from typing import Any

from pydantic import BaseModel

OTHER_REQUEST_ACTION_KEY = "unspecified"


class PresetGrant(BaseModel):
    credentials: dict[str, Any]
    # None when the provider gives no signal.
    granted_scopes: list[str] | None
