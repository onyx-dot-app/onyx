from uuid import UUID

from pydantic import BaseModel

from onyx.tools.models import LlmWebSearchResult


class QueryMetadataOutput(BaseModel):
    result: str


class WebSearchOutput(BaseModel):
    results: list[LlmWebSearchResult]
    query: str


class ChatCitation(BaseModel):
    number: int
    title: str
    url: str | None


class ChatFile(BaseModel):
    name: str
    title: str | None
    mime_type: str
    url: str


class ChatTurnOutput(BaseModel):
    answer: str
    # What the answer cannot say: Onyx's agent does not know the actions that
    # this client did not give it.
    approval_note: str | None
    citations: list[ChatCitation]
    files: list[ChatFile]
    chat_session_id: UUID
    chat_url: str
