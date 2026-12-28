from datetime import datetime

from pydantic import BaseModel

from onyx.utils.audit import AuditEventCategory


class AuditClassStatus(BaseModel):
    event_class: str
    events_last_24h: int
    last_event_at: datetime | None


class AuditStreamStatus(BaseModel):
    """What Onyx wrote to the audit stream. Onyx cannot see the log shipper or
    the SIEM, so this does not show that events arrived there."""

    enabled: bool
    log_format: str
    categories: list[AuditEventCategory]
    include_query_text: bool
    classes: list[AuditClassStatus]
