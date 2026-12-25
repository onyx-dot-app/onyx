"""The internal search card gets the personal index check notices of the
result, also when the re-check left out every document."""

from onyx.chat.renderer import ToolRenderer
from onyx.configs.constants import DocumentSource
from onyx.context.search.models import (
    RecheckNotice,
    RecheckNoticeReason,
    SearchDocsResponse,
)
from onyx.llm.models import ToolCall, ToolResult
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import SearchToolFilterDelta
from onyx.tools.constants import INTERNAL_SEARCH_TOOL_NAME

_NOTICE = RecheckNotice(
    source=DocumentSource.GOOGLE_DRIVE,
    connector_id=3,
    connector_name="Google Drive",
    integration_id=7,
    reason=RecheckNoticeReason.CREDENTIAL_ERROR,
    document_count=2,
)


def test_notices_reach_the_search_card_with_no_documents() -> None:
    call = ToolCall(id="s", name=INTERNAL_SEARCH_TOOL_NAME, arguments={"queries": []})

    packets = ToolRenderer(call, Placement(turn_index=0)).complete(
        ToolResult(
            content="{}",
            details=SearchDocsResponse(
                search_docs=[], citation_mapping={}, recheck_notices=[_NOTICE]
            ),
        )
    )

    filters = [
        packet.obj
        for packet in packets
        if isinstance(packet.obj, SearchToolFilterDelta)
    ]
    assert [delta.recheck_notices for delta in filters] == [[_NOTICE]]
