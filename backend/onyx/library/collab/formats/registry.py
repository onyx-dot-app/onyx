from onyx.file_processing.file_types import (
    PLAIN_TEXT_MIME_TYPE,
    PRESENTATION_MIME_TYPE,
    SPREADSHEET_MACRO_MIME_TYPE,
    SPREADSHEET_MIME_TYPE,
    WORD_PROCESSING_MIME_TYPE,
    get_bare_mime_type,
    get_file_ext,
)
from onyx.library.collab.formats.base import FileFormat
from onyx.library.collab.formats.markdown import MarkdownFormat
from onyx.library.collab.formats.ooxml import DocxFormat, PptxFormat, XlsxFormat
from onyx.library.collab.formats.opaque import OpaqueFormat
from onyx.library.collab.formats.text import TextFormat

_MARKDOWN = MarkdownFormat()
_TEXT = TextFormat()
_XLSX = XlsxFormat()
_DOCX = DocxFormat()
_PPTX = PptxFormat()
_OPAQUE = OpaqueFormat()

# Keys are lowercase: an extension with its dot, a MIME type with no parameters.
_FORMATS_BY_EXTENSION: dict[str, FileFormat] = {
    ".md": _MARKDOWN,
    ".markdown": _MARKDOWN,
    ".txt": _TEXT,
    ".xlsx": _XLSX,
    ".xlsm": _XLSX,
    ".docx": _DOCX,
    ".pptx": _PPTX,
}
_FORMATS_BY_MIME_TYPE: dict[str, FileFormat] = {
    "text/markdown": _MARKDOWN,
    "text/x-markdown": _MARKDOWN,
    PLAIN_TEXT_MIME_TYPE: _TEXT,
    SPREADSHEET_MIME_TYPE: _XLSX,
    SPREADSHEET_MACRO_MIME_TYPE: _XLSX,
    WORD_PROCESSING_MIME_TYPE: _DOCX,
    PRESENTATION_MIME_TYPE: _PPTX,
}


def format_for(file_name: str, mime_type: str | None) -> FileFormat:
    """Return the format of a file. An unknown type gives the opaque format.

    The extension decides. The MIME type decides only for a name with no
    extension: a file with an extension that has no format (`data.csv`,
    `main.py`) is opaque, also when its MIME type is `text/plain`.
    """
    extension = get_file_ext(file_name)
    if extension:
        return _FORMATS_BY_EXTENSION.get(extension, _OPAQUE)
    if mime_type is not None:
        return _FORMATS_BY_MIME_TYPE.get(get_bare_mime_type(mime_type), _OPAQUE)
    return _OPAQUE
