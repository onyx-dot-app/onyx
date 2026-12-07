from typing import Any

from pydantic import BaseModel, ConfigDict

from onyx.connectors.planning_rule import PlanningData
from onyx.file_store.models import StoredFileFacts


class FilePlanningData(PlanningData):
    files: dict[str, StoredFileFacts]
    old_metadata: dict[str, Any]
    new_metadata: dict[str, Any]


class FileDocument(BaseModel):
    """The document one stored file gives under one config."""

    model_config = ConfigDict(frozen=True)

    file_id: str
    document_id: str
    facts: StoredFileFacts
    metadata_entry: dict[str, Any]
