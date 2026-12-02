"""Chat file conversion preserves the metadata supplied to tools."""

from onyx.tools.models import ChatFile


class TestChatFileConversion:
    """Tests for ChatLoadedFile to ChatFile conversion."""

    def test_convert_loaded_files_to_chat_files(self) -> None:
        """Test conversion of ChatLoadedFile to ChatFile."""
        from onyx.chat.files import convert_loaded_files_to_chat_files
        from onyx.chat.prompt_formatting import ChatLoadedFile
        from onyx.file_store.models import ChatFileType

        # Create sample ChatLoadedFile objects
        loaded_files = [
            ChatLoadedFile(
                file_id="file-1",
                content=b"test content 1",
                file_type=ChatFileType.DOC,
                filename="document.pdf",
                content_text="parsed text",
                token_count=10,
            ),
            ChatLoadedFile(
                file_id="file-2",
                content=b"csv,data\n1,2",
                file_type=ChatFileType.TABULAR,
                filename="data.csv",
                content_text="csv,data\n1,2",
                token_count=5,
            ),
        ]

        # Convert to ChatFile
        chat_files = convert_loaded_files_to_chat_files(loaded_files)

        assert len(chat_files) == 2
        assert chat_files[0].filename == "document.pdf"
        assert chat_files[0].content == b"test content 1"
        assert chat_files[1].filename == "data.csv"
        assert chat_files[1].content == b"csv,data\n1,2"

    def test_convert_files_with_empty_content_passes_through(self) -> None:
        """Empty-content files now pass through with content=b"".

        The previous ``len(loaded_file.content) > 0`` guard was removed when
        chat-file loading went lazy — evaluating len() would force every lazy
        file to materialize and defeat the OOM fix.
        """
        from onyx.chat.files import convert_loaded_files_to_chat_files
        from onyx.chat.prompt_formatting import ChatLoadedFile
        from onyx.file_store.models import ChatFileType

        loaded_files = [
            ChatLoadedFile(
                file_id="file-1",
                content=b"valid content",
                file_type=ChatFileType.DOC,
                filename="valid.pdf",
                content_text="text",
                token_count=10,
            ),
            ChatLoadedFile(
                file_id="file-2",
                content=b"",
                file_type=ChatFileType.DOC,
                filename="invalid.pdf",
                content_text=None,
                token_count=0,
            ),
        ]

        chat_files = convert_loaded_files_to_chat_files(loaded_files)

        # Both files pass through; the empty one carries content=b"".
        assert len(chat_files) == 2
        assert chat_files[0].filename == "valid.pdf"
        assert chat_files[0].content == b"valid content"
        assert chat_files[1].filename == "invalid.pdf"
        assert chat_files[1].content == b""

    def test_convert_files_with_missing_filename_uses_fallback(self) -> None:
        """Test that files without filename use file_id as fallback."""
        from onyx.chat.files import convert_loaded_files_to_chat_files
        from onyx.chat.prompt_formatting import ChatLoadedFile
        from onyx.file_store.models import ChatFileType

        loaded_files = [
            ChatLoadedFile(
                file_id="abc123",
                content=b"content",
                file_type=ChatFileType.DOC,
                filename=None,
                content_text="text",
                token_count=5,
            ),
        ]

        chat_files = convert_loaded_files_to_chat_files(loaded_files)

        assert len(chat_files) == 1
        assert chat_files[0].filename == "file_abc123"

    def test_convert_empty_list_returns_empty(self) -> None:
        """Test that empty input returns empty output."""
        from onyx.chat.files import convert_loaded_files_to_chat_files

        chat_files = convert_loaded_files_to_chat_files([])
        assert chat_files == []


class TestChatFileModel:
    """Tests for the ChatFile model itself."""

    def test_chat_file_creation(self) -> None:
        """Test ChatFile model creation."""
        chat_file = ChatFile(
            filename="test.xlsx",
            content=b"binary content",
        )

        assert chat_file.filename == "test.xlsx"
        assert chat_file.content == b"binary content"

    def test_chat_file_with_unicode_filename(self) -> None:
        """Test ChatFile with unicode filename."""
        chat_file = ChatFile(
            filename="报告.xlsx",
            content=b"content",
        )

        assert chat_file.filename == "报告.xlsx"

    def test_chat_file_with_spaces_in_filename(self) -> None:
        """Test ChatFile with spaces in filename."""
        chat_file = ChatFile(
            filename="my file name.xlsx",
            content=b"content",
        )

        assert chat_file.filename == "my file name.xlsx"
