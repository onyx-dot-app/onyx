"""Document-level metadata used during indexing.

Used by the indexing pipeline / Postgres upsert layer; not part of the search
backend interface (`onyx.document_index.interfaces`).
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from onyx.access.models import ExternalAccess


class DocumentMetadata(BaseModel):
    """
    Document information that needs to be inserted into Postgres on first time
    encountering this document during indexing across any of the connectors.
    """

    model_config = ConfigDict(strict=True)

    connector_id: int
    credential_id: int
    document_id: str
    semantic_identifier: str
    first_link: str
    doc_updated_at: datetime | None = None
    # Emails, not necessarily attached to users. Users may not be in Onyx.
    primary_owners: list[str] | None = None
    secondary_owners: list[str] | None = None
    from_ingestion_api: bool = False

    external_access: ExternalAccess | None = None
    doc_metadata: dict[str, Any] | None = None

    parent_hierarchy_node_id: int | None = None

    file_id: str | None = None

    source_mime_type: str | None = None
    source_size_bytes: int | None = None
