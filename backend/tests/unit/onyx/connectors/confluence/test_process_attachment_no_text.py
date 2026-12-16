from unittest.mock import MagicMock

import pytest

from onyx.connectors.confluence.utils import process_attachment
from onyx.file_processing import extract_file_text
from tests.unit.onyx.file_processing.test_pdf_unmapped_glyphs import (
    PRIVATE_USE_TO_UNICODE,
    build_pdf,
)


def test_skips_pdf_attachment_without_usable_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(extract_file_text, "get_unstructured_api_key", lambda: None)
    pdf_bytes = build_pdf([("LUNAR IMPACTOR", PRIVATE_USE_TO_UNICODE)]).getvalue()
    source_operations = MagicMock()
    source_operations.download_attachment.return_value = pdf_bytes
    attachment = {
        "id": "att1",
        "title": "paper.pdf",
        "metadata": {"mediaType": "application/pdf"},
        "extensions": {"fileSize": len(pdf_bytes)},
    }

    result = process_attachment(
        source_operations, attachment, parent_content_id="1", allow_images=False
    )

    assert result.text is None
    assert result.error == "No extractable text"
