from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel

from onyx.chat.research_models import ResearchConfiguration, ResearchMessageMetadata
from onyx.context.search.models import SearchDoc, new_or_changed
from onyx.file_store.models import FileToolMetadata
from onyx.llm.models import Message, ReasoningEffort
from onyx.tools.file_snapshot import SavedContextFiles
from onyx.tools.tool_implementations.search.models import SearchContext


def new_sources(
    sources: Mapping[int, SearchDoc], earlier: Sequence[Message]
) -> dict[int, SearchDoc]:
    """The sources that the run's earlier messages do not carry, or carry an
    older copy of. A research step that no reader reads alone holds only
    these: readers fold the steps of the run."""
    carried: dict[int, SearchDoc] = {}
    for message in earlier:
        if isinstance(message.metadata, ResearchMessageMetadata):
            carried.update(message.metadata.sources)
    return new_or_changed(sources, carried)


class ResearchTask(BaseModel):
    task: str


class DeepResearchFeatureState(BaseModel):
    kind: Literal["deep_research.state.v1"] = "deep_research.state.v1"
    language_section: str
    reasoning_effort: ReasoningEffort
    file_metadata: dict[str, FileToolMetadata] | None
    skip_clarification: bool
    request_context: str | None = None
    context_files: SavedContextFiles | None = None
    elapsed_seconds: float
    citation_mapping: dict[int, SearchDoc]


class ResearchFeatureState(BaseModel):
    kind: Literal["research.state.v1"] = "research.state.v1"
    elapsed_seconds: float = 0.0
    configuration: ResearchConfiguration
    citation_sources: dict[int, SearchDoc]
    citation_mapping: dict[int, str]
    search_context: SearchContext
