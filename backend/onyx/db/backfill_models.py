from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, model_validator

from onyx.db.enums import HierarchyNodeType, IndexingStatus

# The most parents (e.g. Slack channels) that one backfill attempt of new
# parents reads. A backfill does not resume a checkpoint, so this is the most
# reading that an attempt loses when it fails or a deploy interrupts it. The
# other parents wait for the attempts after it.
NEW_PARENT_BACKFILL_MAX_PARENTS = 100


def _is_aware(value: datetime) -> bool:
    return value.tzinfo is not None and value.utcoffset() is not None


class BackfillSpec(BaseModel):
    """A one-off run over a fixed window that leaves the pair's incremental
    cursor alone, optionally with a config other than the saved one, or
    limited to some hierarchy parents."""

    window_start: datetime
    window_end: datetime
    connector_config_override: dict[str, Any] | None = None
    # Parents (e.g. Slack channels) that an update run or a prune found new on
    # the pair. The run reads only these, with the saved config.
    parent_raw_node_ids: list[str] | None = None

    @model_validator(mode="after")
    def _validate_window(self) -> "BackfillSpec":
        if not (_is_aware(self.window_start) and _is_aware(self.window_end)):
            raise ValueError("Backfill window bounds must be timezone-aware.")
        if self.window_start >= self.window_end:
            raise ValueError("Backfill window start must be before its end.")
        return self

    @model_validator(mode="after")
    def _validate_scope(self) -> "BackfillSpec":
        if self.parent_raw_node_ids is None:
            return self
        if self.connector_config_override is not None:
            raise ValueError(
                "A backfill of new parents runs the saved config, so it takes "
                "no config override."
            )
        if not self.parent_raw_node_ids:
            raise ValueError("A backfill of new parents needs at least one parent.")
        return self


class PendingBackfill(BaseModel):
    """A backfill that an applied edit or a new parent requested, kept on the
    cc-pair until an attempt of it succeeds or a full re-index covers it."""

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


class NewParentBackfill(BaseModel):
    """Asks ``persist_hierarchy_nodes_for_cc_pair`` to queue a backfill of the
    parents of ``node_type`` that it links to the pair for the first time."""

    node_type: HierarchyNodeType
    # The time from which the pair's update runs read such a parent. A parent
    # that the source created at or after it has no older documents. None
    # backfills every new parent.
    covered_from: datetime | None
