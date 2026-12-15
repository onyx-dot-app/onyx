from typing import Final

from pydantic import BaseModel, Field

from onyx.file_store.models import SessionFileSource

LIST_FILES_DEFAULT_LIMIT: Final = 100
LIST_FILES_MAX_LIMIT: Final = 200


class ListFilesArguments(BaseModel):
    pattern: str | None = Field(
        default=None,
        description=(
            "A glob on file names, not case-sensitive, such as *.pdf or "
            "*invoice*. Omit it to list every file."
        ),
    )
    source: SessionFileSource | None = Field(
        default=None,
        description="Only files attached in the chat, the project's, or the agent's.",
    )
    offset: int = Field(default=0, ge=0, description="Matching files to skip.")
    limit: int = Field(
        default=LIST_FILES_DEFAULT_LIMIT,
        ge=1,
        le=LIST_FILES_MAX_LIMIT,
        description="Most files to return.",
    )
