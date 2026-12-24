"""Tests for the FileReaderTool.

Verifies:
- File ID validation (allowlist, UUID format)
- Character range extraction and clamping
- Error handling for missing parameters and non-text files
- is_available() reflects DISABLE_VECTOR_DB
"""

from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.file_store.models import ChatFileType, InMemoryChatFile
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.tools.constants import FILE_READER_MAX_CHARS
from onyx.tools.models import FileReadResult, ToolCallException, ToolContext
from onyx.tools.tool_implementations.file_reader.file_reader_tool import FileReaderTool

TOOL_MODULE = "onyx.tools.tool_implementations.file_reader.file_reader_tool"


def _make_tool(
    user_file_ids: list | None = None,
    chat_file_ids: list | None = None,
) -> FileReaderTool:
    MagicMock()
    return FileReaderTool(
        tool_id=99,
        user_file_ids=user_file_ids or [],
        chat_file_ids=chat_file_ids or [],
    )


def _text_file(content: str, filename: str = "test.txt") -> InMemoryChatFile:
    return InMemoryChatFile(
        file_id="some-file-id",
        content=content.encode("utf-8"),
        file_type=ChatFileType.PLAIN_TEXT,
        filename=filename,
    )


class TestToolMetadata:
    def test_tool_name(self) -> None:
        tool = _make_tool()
        assert tool.name == "read_file"


class TestFileIdValidation:
    def test_rejects_invalid_uuid(self) -> None:
        tool = _make_tool()
        with pytest.raises(ToolCallException, match="Invalid file_id"):
            tool._validate_file_id("not-a-uuid")

    def test_rejects_file_not_in_allowlist(self) -> None:
        tool = _make_tool(user_file_ids=[uuid4()])
        other_id = uuid4()
        with pytest.raises(ToolCallException, match="not in available files"):
            tool._validate_file_id(str(other_id))

    def test_accepts_user_file_id(self) -> None:
        uid = uuid4()
        tool = _make_tool(user_file_ids=[uid])
        assert tool._validate_file_id(str(uid)) == uid

    def test_accepts_chat_file_id(self) -> None:
        cid = uuid4()
        tool = _make_tool(chat_file_ids=[cid])
        assert tool._validate_file_id(str(cid)) == cid


class TestRun:
    @pytest.mark.parametrize("defaults", [{}, {"start_char": None, "num_chars": None}])
    @patch.object(FileReaderTool, "_load_file")
    def test_returns_full_content_by_default(
        self,
        mock_load_user_file: MagicMock,
        defaults: dict[str, JsonValue],
    ) -> None:
        uid = uuid4()
        content = "Hello, world!"
        mock_load_user_file.return_value = _text_file(content)

        tool = _make_tool(user_file_ids=[uid])
        resp = tool.run(
            invocation=ToolInvocation(
                call_id="test",
                arguments={"file_id": str(uid), **defaults},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            context=ToolContext(),
        )
        assert isinstance(resp, ToolResult)
        assert content in resp.text
        assert isinstance(resp.details, FileReadResult)
        assert resp.details.file_id == str(uid)
        assert resp.details.start_char == 0
        assert resp.details.end_char == len(content)
        assert resp.details.preview_start == content

    @pytest.mark.parametrize("start,length,expected", [(4, 6, "efghij"), (0, 0, "a")])
    @patch.object(FileReaderTool, "_load_file")
    def test_respects_start_char_and_num_chars(
        self,
        mock_load_user_file: MagicMock,
        start: int,
        length: int,
        expected: str,
    ) -> None:
        uid = uuid4()
        content = "abcdefghijklmnop"
        mock_load_user_file.return_value = _text_file(content)

        tool = _make_tool(user_file_ids=[uid])
        resp = tool.run(
            invocation=ToolInvocation(
                call_id="test",
                arguments={
                    "file_id": str(uid),
                    "start_char": start,
                    "num_chars": length,
                },
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            context=ToolContext(),
        )
        assert isinstance(resp, ToolResult)
        assert isinstance(resp.details, FileReadResult)
        assert resp.details.start_char == start
        assert resp.details.end_char == start + len(expected)
        assert resp.details.preview_start == expected

    @pytest.mark.parametrize(
        (
            "content",
            "requested_start",
            "expected_start",
            "expected_end",
            "expected_preview",
            "has_more",
        ),
        [
            ("abcde", 100, 5, 5, "", False),
            ("", 15, 0, 0, "", False),
            ("abcde", 5, 5, 5, "", False),
            ("", 0, 0, 0, "", False),
            ("abcde", 4, 4, 5, "e", False),
            ("abcde", 1, 1, 3, "bc", True),
        ],
    )
    @patch.object(FileReaderTool, "_load_file")
    def test_read_range_stays_within_the_file(
        self,
        mock_load_user_file: MagicMock,
        content: str,
        requested_start: int,
        expected_start: int,
        expected_end: int,
        expected_preview: str,
        has_more: bool,
    ) -> None:
        uid = uuid4()
        mock_load_user_file.return_value = _text_file(content)
        tool = _make_tool(user_file_ids=[uid])

        resp = tool.run(
            invocation=ToolInvocation(
                call_id="test",
                arguments={
                    "file_id": str(uid),
                    "start_char": requested_start,
                    "num_chars": 2,
                },
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            context=ToolContext(),
        )

        assert isinstance(resp, ToolResult)
        assert isinstance(resp.details, FileReadResult)
        assert resp.details.start_char == expected_start
        assert resp.details.end_char == expected_end
        assert resp.details.total_chars == len(content)
        assert resp.details.preview_start == expected_preview
        assert resp.details.preview_end == ""
        assert (
            f"Characters {expected_start}-{expected_end} of {len(content)}" in resp.text
        )
        assert (
            f"use start_char={expected_end} to continue reading" in resp.text
        ) == has_more

    @patch.object(FileReaderTool, "_load_file")
    def test_clamps_num_chars_to_max(
        self,
        mock_load_user_file: MagicMock,
    ) -> None:
        uid = uuid4()
        content = "x" * (FILE_READER_MAX_CHARS + 500)
        mock_load_user_file.return_value = _text_file(content)

        tool = _make_tool(user_file_ids=[uid])
        resp = tool.run(
            invocation=ToolInvocation(
                call_id="test",
                arguments={
                    "file_id": str(uid),
                    "num_chars": FILE_READER_MAX_CHARS + 9999,
                },
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            context=ToolContext(),
        )
        assert isinstance(resp, ToolResult)
        assert f"Characters 0-{FILE_READER_MAX_CHARS}" in resp.text

    @patch.object(FileReaderTool, "_load_file")
    def test_includes_continuation_hint(
        self,
        mock_load_user_file: MagicMock,
    ) -> None:
        uid = uuid4()
        content = "x" * 100
        mock_load_user_file.return_value = _text_file(content)

        tool = _make_tool(user_file_ids=[uid])
        resp = tool.run(
            invocation=ToolInvocation(
                call_id="test",
                arguments={"file_id": str(uid), "num_chars": 10},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            context=ToolContext(),
        )
        assert isinstance(resp, ToolResult)
        assert "use start_char=10 to continue reading" in resp.text

    def test_raises_on_missing_file_id(self) -> None:
        tool = _make_tool()
        with pytest.raises(ToolCallException, match="file_id: Field required"):
            tool._run(
                invocation=ToolInvocation(
                    call_id="test",
                    arguments={},
                    cancellation=CancellationSignal(),
                    update=lambda _progress: None,
                ),
                context=ToolContext(),
            )

    @patch.object(FileReaderTool, "_load_file")
    def test_raises_on_non_text_file(
        self,
        mock_load_user_file: MagicMock,
    ) -> None:
        uid = uuid4()
        mock_load_user_file.return_value = InMemoryChatFile(
            file_id="img",
            content=b"\x89PNG",
            file_type=ChatFileType.IMAGE,
            filename="photo.png",
        )

        tool = _make_tool(user_file_ids=[uid])
        with pytest.raises(ToolCallException, match="not a text file"):
            tool._run(
                invocation=ToolInvocation(
                    call_id="test",
                    arguments={"file_id": str(uid)},
                    cancellation=CancellationSignal(),
                    update=lambda _progress: None,
                ),
                context=ToolContext(),
            )


class TestIsAvailable:
    @patch(f"{TOOL_MODULE}.DISABLE_VECTOR_DB", True)
    def test_available_when_vector_db_disabled(self) -> None:
        assert FileReaderTool.is_available(MagicMock()) is True

    @patch(f"{TOOL_MODULE}.DISABLE_VECTOR_DB", False)
    def test_unavailable_when_vector_db_enabled(self) -> None:
        assert FileReaderTool.is_available(MagicMock()) is False
