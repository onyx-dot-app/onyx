from collections.abc import Callable, Iterator
from io import BytesIO
from typing import IO, Any
from unittest.mock import MagicMock, patch

import pytest
from docx import Document
from magika import Magika
from pptx import Presentation

from onyx.file_processing.extract_file_text import pptx_to_text, read_docx_file


def _read_docx(file: IO[Any]) -> str:
    return read_docx_file(file)[0]


def _docx(text: str) -> BytesIO:
    document = Document()
    document.add_paragraph(text)
    buffer = BytesIO()
    document.save(buffer)
    buffer.seek(0)
    return buffer


def _pptx(text: str) -> BytesIO:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = text
    buffer = BytesIO()
    presentation.save(buffer)
    buffer.seek(0)
    return buffer


@pytest.fixture
def type_guess() -> Iterator[MagicMock]:
    with patch.object(
        Magika, "identify_stream", autospec=True, side_effect=Magika.identify_stream
    ) as guess:
        yield guess


@pytest.mark.parametrize(
    "read, make", [(_read_docx, _docx), (pptx_to_text, _pptx)], ids=["docx", "pptx"]
)
def test_office_file_needs_no_type_guess(
    type_guess: MagicMock,
    read: Callable[[IO[Any]], str],
    make: Callable[[str], BytesIO],
) -> None:
    assert "quarterly plan" in read(make("quarterly plan"))
    type_guess.assert_not_called()


@pytest.mark.parametrize("read", [_read_docx, pptx_to_text], ids=["docx", "pptx"])
def test_file_with_the_wrong_extension_still_gives_its_text(
    type_guess: MagicMock, read: Callable[[IO[Any]], str]
) -> None:
    html = b"<!doctype html><html><body><h1>Saved as a web page</h1></body></html>"
    assert read(BytesIO(html)) == "# Saved as a web page"
    type_guess.assert_called_once()
