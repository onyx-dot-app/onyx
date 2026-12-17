"""A PDF font whose Unicode map gives private use code points has no usable
text. Extraction drops the text of those pages and keeps the other pages."""

from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    StreamObject,
)

from onyx.file_processing.extract_file_text import read_pdf_file

# Maps the codes of A to Z to U+F001 to U+F01A.
PRIVATE_USE_TO_UNICODE = b"""/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CMapName /PrivateUse def
/CMapType 2 def
1 begincodespacerange <00> <FF> endcodespacerange
1 beginbfrange <41> <5A> <F001> endbfrange
endcmap
CMapName currentdict /CMap defineresource pop
end end"""


def _page_content(writer: PdfWriter, text: str) -> StreamObject:
    content = StreamObject()
    content._data = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    return writer._add_object(content)  # ty: ignore[invalid-return-type]


def _font(writer: PdfWriter, to_unicode: bytes | None) -> DictionaryObject:
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    if to_unicode is not None:
        cmap = StreamObject()
        cmap._data = to_unicode
        font[NameObject("/ToUnicode")] = writer._add_object(cmap)
    return font


def build_pdf(pages: list[tuple[str, bytes | None]]) -> BytesIO:
    """One page for each (text, ToUnicode CMap) pair."""
    writer = PdfWriter()
    for text, to_unicode in pages:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject(
                    {NameObject("/F1"): _font(writer, to_unicode)}
                )
            }
        )
        page[NameObject("/Contents")] = _page_content(writer, text)
        page[NameObject("/MediaBox")] = ArrayObject(
            [NumberObject(0), NumberObject(0), NumberObject(612), NumberObject(792)]
        )
    out = BytesIO()
    writer.write(out)
    out.seek(0)
    return out


def test_drops_text_of_pages_with_unmapped_glyphs() -> None:
    pdf = build_pdf(
        [
            ("READABLE PAGE TEXT", None),
            ("TRAJECTORY DESIGN OF THE LUNAR IMPACTOR", PRIVATE_USE_TO_UNICODE),
        ]
    )

    text, _, _ = read_pdf_file(pdf, isolate_pdfium=False)

    assert "READABLE PAGE TEXT" in text
    assert not any(0xE000 <= ord(char) <= 0xF8FF for char in text)
