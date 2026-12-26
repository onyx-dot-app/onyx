from uuid import UUID

from pydantic import BaseModel

from onyx.tools.models import LlmWebSearchResult


class QueryMetadataOutput(BaseModel):
    result: str


class WebSearchOutput(BaseModel):
    results: list[LlmWebSearchResult]
    query: str


class SkillCitation(BaseModel):
    number: int
    title: str
    url: str | None


class RunSkillOutput(BaseModel):
    answer: str
    citations: list[SkillCitation]
    chat_session_id: UUID
    chat_url: str
