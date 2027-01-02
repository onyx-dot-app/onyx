from pydantic import BaseModel, Field

from onyx.access.models import ExternalAccess
from onyx.connectors.models import ConnectorCheckpoint


class BoxFolderFrontierEntry(BaseModel):
    folder_id: str
    display_name: str
    parent_folder_id: str | None = None
    path: str
    access: ExternalAccess | None = None


class BoxConnectorCheckpoint(ConnectorCheckpoint):
    todo: list[BoxFolderFrontierEntry] | None = None
    current: BoxFolderFrontierEntry | None = None
    current_marker: str | None = None
    # Folder IDs already processed, so overlapping/duplicate entry roots (e.g.
    # a folder and one of its ancestors both configured) don't double-index.
    seen_folder_ids: set[str] = Field(default_factory=set)
