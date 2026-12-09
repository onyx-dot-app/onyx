"""list_files pages a chat's files and filters them by name glob and source."""

from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.file_store.models import SessionFile, SessionFileSource
from onyx.llm.cancellation import CancellationSignal
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.list_files.list_files_tool import ListFilesTool

CHAT_SESSION_ID = uuid4()
FILES = [
    SessionFile(
        file_id="a1", filename="Agent Notes.md", source=SessionFileSource.AGENT
    ),
    SessionFile(
        file_id="p2", filename="invoice-02.PDF", source=SessionFileSource.PROJECT
    ),
    SessionFile(
        file_id="p1", filename="invoice-01.pdf", source=SessionFileSource.PROJECT
    ),
    SessionFile(file_id="c1", filename="scan.png", source=SessionFileSource.CHAT),
]


def _list(arguments: dict[str, JsonValue]) -> list[str]:
    result = ListFilesTool(CHAT_SESSION_ID, FILES)._run(
        ToolInvocation(
            call_id="list",
            arguments=arguments,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        ToolContext(),
    )
    return result.content.splitlines()


def test_lists_every_file_by_source_then_name() -> None:
    assert _list({}) == [
        f"Chat session ID: {CHAT_SESSION_ID}",
        "- c1: scan.png (chat)",
        "- p1: invoice-01.pdf (project)",
        "- p2: invoice-02.PDF (project)",
        "- a1: Agent Notes.md (agent)",
    ]


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (
            {"pattern": "*.pdf"},
            ["- p1: invoice-01.pdf (project)", "- p2: invoice-02.PDF (project)"],
        ),
        ({"pattern": "*NOTES*"}, ["- a1: Agent Notes.md (agent)"]),
        ({"source": "chat"}, ["- c1: scan.png (chat)"]),
        ({"pattern": "*.pdf", "source": "agent"}, ["No files match at this offset."]),
    ],
)
def test_filters_by_glob_and_source(
    arguments: dict[str, JsonValue], expected: list[str]
) -> None:
    assert _list(arguments)[1:] == expected


def test_pages_with_offset_and_limit() -> None:
    assert _list({"limit": 2})[1:] == [
        "- c1: scan.png (chat)",
        "- p1: invoice-01.pdf (project)",
        "2 more files match: use offset=2.",
    ]
    assert _list({"limit": 2, "offset": 2})[1:] == [
        "- p2: invoice-02.PDF (project)",
        "- a1: Agent Notes.md (agent)",
    ]
