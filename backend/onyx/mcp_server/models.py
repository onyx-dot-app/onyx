from pydantic import BaseModel

from onyx.tools.models import LlmWebSearchResult


class QueryMetadataOutput(BaseModel):
    result: str


class WebSearchOutput(BaseModel):
    results: list[LlmWebSearchResult]
    query: str
