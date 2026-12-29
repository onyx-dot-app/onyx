from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from onyx.connectors.models import ConnectorCheckpoint

# The source API limiter's name for Notion's request budget. Notion counts
# requests: every call costs 1.
NOTION_LIMITER_API = "notion"


class NotionSearchObjectType(str, Enum):
    """The object type a search returns (the ``filter.value`` of ``search``)."""

    PAGE = "page"
    # Search returns data sources, not databases, since API version 2025-09-03.
    DATA_SOURCE = "data_source"


class NotionSearchResponse(BaseModel):
    """One page of results from the Notion search API."""

    results: list[dict[str, Any]]
    next_cursor: str | None
    has_more: bool = False


class NotionListingPhase(str, Enum):
    """The step of a slim listing (personal index user pair)."""

    WORKSPACE = "workspace"
    DATA_SOURCES = "data_sources"
    PAGES = "pages"
    DONE = "done"


class NotionListingCheckpoint(ConnectorCheckpoint):
    """Where a slim listing stopped. One call reads one search page, so the
    checkpoint covers exactly what the call yielded."""

    phase: NotionListingPhase = NotionListingPhase.WORKSPACE
    # The next_cursor of the last search page of the phase.
    cursor: str | None = None
    workspace_id: str | None = None
    # A page in a database has a data source parent; its node is the
    # database's.
    data_source_to_database: dict[str, str] = Field(default_factory=dict)
