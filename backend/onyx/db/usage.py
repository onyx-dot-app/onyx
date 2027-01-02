"""Database interactions for tenant usage tracking (cloud usage limits).

Usage is stored in ``tenant_usage_counter``: one row per usage type per
period. A period has a start, an end (or none, for a period that never ends)
and what it follows (``WindowAnchor``). The check and the add for one limit
must use the same period, or they read and write different rows.
"""

from datetime import datetime, timedelta, timezone
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from sqlalchemy import ColumnElement, Select, String, cast, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from onyx.configs.constants import (
    CHAT_SESSION_ID_FILE_METADATA_KEY,
    GENERATED_IMAGE_DISPLAY_NAME,
    DocumentSource,
    FileOrigin,
    MessageType,
)
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    IntegrationKind,
    ProcessingMode,
    UsageType,
    WindowAnchor,
)
from onyx.db.models import (
    TENANT_USAGE_COUNTER_PERIOD_END_KEY,
    ChatMessage,
    ChatSession,
    Connector,
    ConnectorCredentialPair,
    FileRecord,
    Integration,
    TenantUsageCounter,
)
from onyx.file_store.constants import CONTENT_SHA256_METADATA_KEY
from onyx.integrations.connections import mcp_catalog_entries
from onyx.utils.datetime import get_window_start
from onyx.utils.logger import setup_logger
from shared_configs.configs import USAGE_LIMIT_WINDOW_SECONDS

logger = setup_logger()


class UsagePeriod(BaseModel):
    """One period that usage is added up in."""

    model_config = ConfigDict(frozen=True)

    anchor: WindowAnchor
    start: datetime
    # None means the period never ends.
    end: datetime | None = None

    @field_validator("start", "end")
    @classmethod
    def _in_utc(cls, value: datetime | None) -> datetime | None:
        """Times are kept in UTC, so comparing them compares real instants,
        also across a daylight saving change."""
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError("A usage period needs timezone-aware times")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def _ends_after_start(self) -> "UsagePeriod":
        if self.end is not None and self.end <= self.start:
            raise ValueError("A usage period must end after it starts")
        return self


class UsageLimitExceededError(Exception):
    """Raised when usage plus the pending amount is over the limit. ``period``
    is the period the usage was read in; its end is when the limit resets.
    None for a limit with no period, such as a per-user count for the whole
    trial."""

    def __init__(
        self,
        usage_type: UsageType,
        current: float,
        limit: float,
        period: UsagePeriod | None = None,
    ):
        self.usage_type = usage_type
        self.current = current
        self.limit = limit
        self.period = period
        super().__init__(
            f"Usage limit exceeded for {usage_type.value}: current usage {current}, limit {limit}"
        )


def current_calendar_period(now: datetime | None = None) -> UsagePeriod:
    """The calendar period that contains ``now``. With the default
    USAGE_LIMIT_WINDOW_SECONDS, the week from Monday 00:00 UTC."""
    start = get_window_start(
        now or datetime.now(timezone.utc), USAGE_LIMIT_WINDOW_SECONDS
    )
    return UsagePeriod(
        anchor=WindowAnchor.CALENDAR,
        start=start,
        end=start + timedelta(seconds=USAGE_LIMIT_WINDOW_SECONDS),
    )


def _in_period(period: UsagePeriod) -> list[ColumnElement[bool]]:
    end_matches = (
        TenantUsageCounter.window_end.is_(None)
        if period.end is None
        else TenantUsageCounter.window_end == period.end
    )
    return [
        TenantUsageCounter.window_anchor == period.anchor,
        TenantUsageCounter.window_start == period.start,
        end_matches,
    ]


def get_usage(db_session: Session, usage_type: UsageType, period: UsagePeriod) -> float:
    """How much of ``usage_type`` the tenant used in ``period``. 0 if nothing
    was added yet."""
    amount = db_session.scalar(
        select(TenantUsageCounter.amount).where(
            TenantUsageCounter.usage_type == usage_type, *_in_period(period)
        )
    )
    return amount or 0.0


def increment_usage(
    db_session: Session,
    usage_type: UsageType,
    amount: float | int,
    period: UsagePeriod | None = None,
) -> None:
    """
    Add ``amount`` to the tenant's usage of ``usage_type`` in ``period`` (the
    current calendar period if not given).

    One statement: it creates the row or adds to it, so concurrent adds are
    never lost. The caller commits.
    """
    if period is None:
        period = current_calendar_period()

    stmt = pg_insert(TenantUsageCounter).values(
        usage_type=usage_type,
        window_anchor=period.anchor,
        window_start=period.start,
        window_end=period.end,
        amount=amount,
    )
    # If this usage type already has a row for this period, add to its amount
    # instead of inserting a second row. The four elements must match the
    # unique index on the table.
    stmt = stmt.on_conflict_do_update(
        index_elements=[
            TenantUsageCounter.usage_type,
            TenantUsageCounter.window_anchor,
            TenantUsageCounter.window_start,
            TENANT_USAGE_COUNTER_PERIOD_END_KEY,
        ],
        set_={
            "amount": TenantUsageCounter.amount + stmt.excluded.amount,
            "updated_at": func.now(),
        },
    )
    db_session.execute(stmt)


def delete_usage(
    db_session: Session, usage_type: UsageType, period: UsagePeriod
) -> None:
    """Remove the tenant's row for ``usage_type`` in ``period``. The caller
    commits."""
    db_session.execute(
        delete(TenantUsageCounter).where(
            TenantUsageCounter.usage_type == usage_type, *_in_period(period)
        )
    )


def check_usage_limit(
    db_session: Session,
    usage_type: UsageType,
    limit: float | int,
    pending_amount: float | int = 0,
    period: UsagePeriod | None = None,
) -> None:
    """
    Raise ``UsageLimitExceededError`` if the usage in ``period`` (the current
    calendar period if not given) plus ``pending_amount`` is over ``limit``.
    """
    if period is None:
        period = current_calendar_period()

    current_value = get_usage(db_session, usage_type, period)
    if current_value + pending_amount > limit:
        raise UsageLimitExceededError(
            usage_type=usage_type,
            current=current_value + pending_amount,
            limit=float(limit),
            period=period,
        )


def _messages_sent() -> Select[tuple[int]]:
    """Counts every USER row, from the chat UI, a personal token, a bot or a
    scheduled task. Editing a question adds a row; regenerating an answer does
    not. The chats a turn spawns for its agents (``spawned_by_message_id``)
    hold the agents' tasks, not the user's messages, so they are left out. A
    deleted chat still counts while chats are only marked deleted."""
    return (
        select(func.count(ChatMessage.id))
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .where(
            ChatSession.spawned_by_message_id.is_(None),
            ChatMessage.message_type == MessageType.USER,
        )
    )


def count_user_messages(db_session: Session, user_id: UUID) -> int:
    """How many messages this user has sent, across all of the user's own
    chats."""
    query = _messages_sent().where(ChatSession.user_id == user_id)
    return int(db_session.scalar(query) or 0)


def count_workspace_messages(db_session: Session) -> int:
    """How many messages everyone in the workspace has sent."""
    return int(db_session.scalar(_messages_sent()) or 0)


def count_deep_research_runs(db_session: Session, user_id: UUID) -> int:
    """How many deep research runs this user has started, across all of the
    user's own chats: the answers reserved for deep research turns, with the
    clarifying questions left out. A regeneration reserves its own answer, so
    it is a run of its own. Agent chats are left out as for messages."""
    total = db_session.scalar(
        select(func.count(ChatMessage.id))
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .where(
            ChatSession.user_id == user_id,
            ChatSession.spawned_by_message_id.is_(None),
            ChatMessage.message_type == MessageType.ASSISTANT,
            ChatMessage.is_deep_research.is_(True),
            ChatMessage.is_clarification.is_not(True),
        )
    )
    return int(total or 0)


def counts_as_connector(
    source: DocumentSource, processing_mode: ProcessingMode
) -> bool:
    """Whether a connector pair of this kind is one the tenant's admins set
    up. The ingestion API's pairs (the built-in pair among them) and Craft's
    per-user file pairs (raw binary, not indexed) are not."""
    return (
        source != DocumentSource.INGESTION_API
        and processing_mode == ProcessingMode.REGULAR
    )


def count_connectors(db_session: Session) -> int:
    """How many connectors the tenant's admins have set up: the pairs that
    count (``counts_as_connector``), minus pairs being deleted."""
    total = db_session.scalar(
        select(func.count(ConnectorCredentialPair.id))
        .join(Connector, Connector.id == ConnectorCredentialPair.connector_id)
        .where(
            Connector.source != DocumentSource.INGESTION_API,
            ConnectorCredentialPair.processing_mode == ProcessingMode.REGULAR,
            ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING,
        )
    )
    return int(total or 0)


def count_stored_upload_bytes(db_session: Session) -> int:
    """Bytes of the uploaded files the tenant stores: user files (chat and
    project files) and File connector uploads, which
    ``upload_files`` marks with their sha256. Files that connectors save
    while indexing, generated files and caches are left out. A file with no
    known size counts as 0. Deleting a file, or the connector that holds it,
    lowers the total; removing a file from a connector's list does not."""
    total = db_session.scalar(
        select(
            func.coalesce(func.sum(func.greatest(FileRecord.file_size, 0)), 0)
        ).where(
            or_(
                FileRecord.file_origin == FileOrigin.USER_FILE,
                FileRecord.file_origin.in_(
                    [FileOrigin.CONNECTOR, FileOrigin.CONNECTOR_FILE_UPLOAD]
                )
                & FileRecord.file_metadata.has_key(CONTENT_SHA256_METADATA_KEY),
            )
        )
    )
    return int(total or 0)


def count_mcp_servers(db_session: Session) -> int:
    """How many MCP servers the tenant has added: its MCP integrations whose
    server URLs are no catalog entry. Integrations from the catalog do not
    count."""
    integration_ids = list(
        db_session.scalars(
            select(Integration.id).where(Integration.kind == IntegrationKind.MCP)
        )
    )
    return sum(
        1
        for entry in mcp_catalog_entries(integration_ids, db_session).values()
        if entry is None
    )


def count_custom_apis(db_session: Session) -> int:
    """How many custom APIs the tenant has added: OpenAPI integrations (REST
    without a spec too) and GraphQL integrations."""
    total = db_session.scalar(
        select(func.count(Integration.id)).where(
            Integration.kind == IntegrationKind.API,
            or_(Integration.tool_id.is_not(None), Integration.api_app_id.is_not(None)),
        )
    )
    return int(total or 0)


def lock_tenant_integrations(db_session: Session, tenant_id: str) -> None:
    """Holds the tenant's integration lock until ``db_session`` commits or
    rolls back, so two admins adding the last allowed integration at once
    count one after the other."""
    db_session.execute(
        select(
            func.pg_advisory_xact_lock(func.hashtext(f"integration_cap:{tenant_id}"))
        )
    )


def count_generated_images(db_session: Session, user_id: UUID) -> int:
    """How many images the chat image tool generated for this user, across all
    of the user's chat sessions. The tool saves one file per image, only after
    the image is generated, so a failed or cancelled call counts as none. The
    file is saved during the call, so a later call already sees it; calls
    running at the same time do not see each other, which the image limit
    accepts (`ImageGenerationTool._check_image_limit`). A deleted
    chat still counts while chats are only marked deleted, the default
    (HARD_DELETE_CHATS off); the playground ignores a request for a hard
    delete for this reason (`chat_backend._hard_delete_for_request`)."""
    users_sessions = select(cast(ChatSession.id, String)).where(
        ChatSession.user_id == user_id
    )
    total = db_session.scalar(
        select(func.count(FileRecord.file_id)).where(
            FileRecord.file_origin == FileOrigin.CHAT_IMAGE_GEN,
            FileRecord.display_name == GENERATED_IMAGE_DISPLAY_NAME,
            FileRecord.file_metadata[CHAT_SESSION_ID_FILE_METADATA_KEY].astext.in_(
                users_sessions
            ),
        )
    )
    return int(total or 0)
