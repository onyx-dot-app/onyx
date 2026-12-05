"""The shapes that saved deep research responses hold. History replay and
checkpoint decoding read them. No agent writes them."""

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from onyx.context.search.models import SearchDoc
from onyx.llm.models import ReasoningEffort


class ResearchConfiguration(BaseModel):
    """The saved settings of a research child agent."""

    language_section: str
    reasoning_effort: ReasoningEffort


class ResearchAgentCallResult(BaseModel):
    type: Literal["research_result"] = "research_result"
    intermediate_report: str
    citation_mapping: dict[int, SearchDoc]


class ResearchPhase(str, Enum):
    CLARIFICATION = "clarification"
    PLANNING = "planning"
    RESEARCH = "research"
    REPORT = "report"


class ResearchMessageMetadata(BaseModel):
    """Research phase and source references attached to a generated message."""

    phase: ResearchPhase
    is_intermediate: bool = False
    sources: dict[int, SearchDoc] = Field(default_factory=dict)
    elapsed_seconds: float = 0
