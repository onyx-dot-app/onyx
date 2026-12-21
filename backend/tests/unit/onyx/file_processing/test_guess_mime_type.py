from unittest.mock import patch

import pytest

from onyx.file_processing.file_types import (
    PRESENTATION_MIME_TYPE,
    SPREADSHEET_MACRO_MIME_TYPE,
    SPREADSHEET_MIME_TYPE,
    WORD_PROCESSING_MIME_TYPE,
    get_bare_mime_type,
    guess_mime_type,
)


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("report.xlsx", SPREADSHEET_MIME_TYPE),
        ("REPORT.XLSX", SPREADSHEET_MIME_TYPE),
        ("workbook.xlsm", SPREADSHEET_MACRO_MIME_TYPE),
        ("memo.docx", WORD_PROCESSING_MIME_TYPE),
        ("deck.pptx", PRESENTATION_MIME_TYPE),
    ],
)
def test_office_files_resolve_without_system_mime_types(
    filename: str, expected: str
) -> None:
    # Simulate an image without /etc/mime.types.
    with patch("mimetypes.guess_type", return_value=(None, None)):
        assert guess_mime_type(filename) == expected


def test_other_files_fall_back_to_mimetypes() -> None:
    assert guess_mime_type("chart.png") == "image/png"
    assert guess_mime_type("blob.unknownext") is None


@pytest.mark.parametrize(
    ("mime_type", "expected"),
    [
        ("text/plain", "text/plain"),
        ("Text/Plain; charset=utf-8", "text/plain"),
        ("image/png;base64", "image/png"),
        ("  IMAGE/PNG  ", "image/png"),
        ("", ""),
    ],
)
def test_get_bare_mime_type(mime_type: str, expected: str) -> None:
    assert get_bare_mime_type(mime_type) == expected
