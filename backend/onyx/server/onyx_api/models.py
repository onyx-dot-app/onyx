from pydantic import BaseModel, Field

from onyx.connectors.models import DocumentBase


class IngestionDocument(BaseModel):
    document: DocumentBase
    cc_pair_id: int | None = Field(
        default=None,
        description=(
            "The connector-credential pair that the document belongs to. "
            "Deprecated: if you omit this field, the document goes to the default "
            "pair, which is public to every user. A later release will require "
            "this field."
        ),
    )


class IngestionResult(BaseModel):
    document_id: str
    already_existed: bool
    warnings: list[str] = Field(
        default_factory=list,
        description=(
            "Problems with a request that Onyx accepted. Empty when there are none."
        ),
    )


class DocMinimalInfo(BaseModel):
    document_id: str
    semantic_id: str
    link: str | None = None
