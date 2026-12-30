"""A publish to a hosted page starts and ends the publish card, whichever
page tool made it and whoever published."""

from uuid import uuid4

import pytest

from onyx.chat.renderer import ToolRenderer
from onyx.llm.models import ToolCall, ToolResultMessage
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    PublishFilesEnd,
    PublishFilesStart,
    SectionEnd,
)
from onyx.tools.tool_implementations.sandbox.models import (
    PublishedFile,
    PublishedFiles,
    PublishedFileView,
    PublishedPageVersion,
    PublishFileArgument,
)
from onyx.tools.tool_implementations.sandbox.page_tools import (
    PublishPageTool,
    PublishPageVersionTool,
)

_PAGE = PublishedPageVersion(
    page_id=uuid4(),
    name="report.html",
    title="Report",
    version_number=2,
    url="http://localhost/artifacts/1",
)
_FILE = PublishedFile(
    file_id="file",
    artifact_id=_PAGE.page_id,
    version=2,
    chat_id=uuid4(),
    name="report.html",
    path="/w/report.html",
    size=12,
    mime_type="text/html",
)


@pytest.mark.parametrize(
    "tool_name", [PublishPageTool.NAME, PublishPageVersionTool.NAME]
)
@pytest.mark.parametrize("files", [[_FILE], []], ids=["owner", "editor"])
def test_a_page_publish_starts_and_ends_the_publish_card(
    tool_name: str, files: list[PublishedFile]
) -> None:
    call = ToolCall(
        id="publish",
        name=tool_name,
        arguments={
            "page_id": str(_PAGE.page_id),
            "file": "report.html",
            "expected_current_version": 1,
        },
    )
    result = ToolResultMessage(
        tool_call_id=call.id,
        tool_name=call.name,
        content="published",
        details=PublishedFiles(files=files, page=_PAGE),
    )
    renderer = ToolRenderer(call, Placement(turn_index=0), tool_id=1)

    packets = renderer.start() + renderer.complete(result)

    assert [packet.obj for packet in packets] == [
        PublishFilesStart(files=[PublishFileArgument(path="report.html")]),
        PublishFilesEnd(
            files=[
                PublishedFileView.model_validate(file.model_dump()) for file in files
            ],
            page=_PAGE,
        ),
        SectionEnd(),
    ]
