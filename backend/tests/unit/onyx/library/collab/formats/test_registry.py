import pytest

from onyx.library.collab.formats.base import FileFormat
from onyx.library.collab.formats.markdown import MarkdownFormat
from onyx.library.collab.formats.ooxml import DocxFormat, PptxFormat, XlsxFormat
from onyx.library.collab.formats.opaque import OpaqueFormat
from onyx.library.collab.formats.registry import format_for
from onyx.library.collab.formats.text import TextFormat


@pytest.mark.parametrize(
    ("file_name", "mime_type", "expected"),
    [
        ("notes.md", None, MarkdownFormat),
        ("NOTES.Markdown", "application/octet-stream", MarkdownFormat),
        ("notes", "text/x-markdown; charset=utf-8", MarkdownFormat),
        ("notes.txt", "text/markdown", TextFormat),
        ("notes", "text/plain", TextFormat),
        ("README", "Text/Plain; charset=utf-8", TextFormat),
        # A file that holds records or code is not a text to merge by lines here,
        # also when it is served as plain text.
        ("data.csv", "text/plain", OpaqueFormat),
        ("main.py", "text/plain", OpaqueFormat),
        ("x.json", "text/plain", OpaqueFormat),
        ("app.log", "text/plain", OpaqueFormat),
        ("config.yaml", "text/markdown", OpaqueFormat),
        ("data.csv", "text/csv", OpaqueFormat),
        ("notes", "application/octet-stream", OpaqueFormat),
        ("notes", None, OpaqueFormat),
        ("dir/a.b.MD", None, MarkdownFormat),
        ("dir.v2/notes", "text/plain", TextFormat),
        ("notes.md.bak", "text/markdown", OpaqueFormat),
        (".md", "", OpaqueFormat),
        ("x.xlsx", None, XlsxFormat),
        ("X.XLSM", "application/octet-stream", XlsxFormat),
        ("x.docx", "text/plain", DocxFormat),
        ("x.pptx", None, PptxFormat),
        ("x", "application/vnd.ms-excel.sheet.macroEnabled.12", XlsxFormat),
        (
            "x",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            DocxFormat,
        ),
        # The extension decides: a template or an old binary file has no format.
        ("x.docm", None, OpaqueFormat),
        ("x.dotx", None, OpaqueFormat),
        ("x.xls", "application/vnd.ms-excel", OpaqueFormat),
        ("x.ppt", None, OpaqueFormat),
    ],
)
def test_built_in_formats(
    file_name: str, mime_type: str | None, expected: type[FileFormat]
) -> None:
    assert type(format_for(file_name, mime_type)) is expected
