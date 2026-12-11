from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, model_validator

from onyx.db.enums import IndexingStatus


def _is_aware(value: datetime) -> bool:
    return value.tzinfo is not None and value.utcoffset() is not None


class BackfillSpec(BaseModel):
    """A one-off run over a fixed window that leaves the pair's incremental
    cursor alone, optionally with a config other than the saved one."""

    window_start: datetime
    window_end: datetime
    connector_config_override: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _validate_window(self) -> "BackfillSpec":
        if not (_is_aware(self.window_start) and _is_aware(self.window_end)):
            raise ValueError("Backfill window bounds must be timezone-aware.")
        if self.window_start >= self.window_end:
            raise ValueError("Backfill window start must be before its end.")
        return self


class PendingBackfill(BaseModel):
    """A backfill an applied edit requested, kept on the cc-pair until an
    attempt of it succeeds or a full re-index covers it."""

    request_id: UUID
    # DB time of the request. A full re-index created after it covers it.
    requested_at: datetime
    backfill: BackfillSpec
    attempt_id: int | None = None
    failure_count: int = 0
    # DB time before which the beat does not retry it after a failure.
    retry_after: datetime | None = None


class FailedBackfillAttempt(BaseModel):
    # The released request, with its new failure count and retry time.
    pending: PendingBackfill
    status: IndexingStatus | None


class BackfillAttemptResolution(BaseModel):
    attempt_active: bool = False
    succeeded: list[PendingBackfill] = []
    failed: list[FailedBackfillAttempt] = []
    interrupted: list[PendingBackfill] = []
