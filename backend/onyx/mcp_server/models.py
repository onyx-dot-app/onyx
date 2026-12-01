from pydantic import BaseModel

from onyx.tools.models import LlmWebSearchResult


class SearchHit(BaseModel):
    id: str
    title: str
    url: str


class SearchOutput(BaseModel):
    results: list[SearchHit]


class FetchOutput(BaseModel):
    id: str
    title: str
    text: str
    url: str
    metadata: dict[str, str | list[str]] | None = None


class QueryMetadataOutput(BaseModel):
    result: str


class WebSearchOutput(BaseModel):
    results: list[LlmWebSearchResult]
    query: str
