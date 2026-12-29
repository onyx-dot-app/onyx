"""The formats of the Office files (xlsx, docx, pptx): a package check only.

`validate` reads the file list of the zip and expands one member, the content types
part. No other member is read, so no document XML is parsed. Not valid
(`InvalidContent`): not a zip, a zip over the limits of `zip_limits` (a zip bomb),
a file list over `MAX_DIRECTORY_BYTES`, a file with a password or of an old binary
format, a zip with an encrypted member, a content types part that has a DTD, that is
not a `Types` list or that declares a part two times, and no main part of a type that
the format accepts.

`changes` gives one change for the whole file when the bytes differ. A list of the
cells, paragraphs and slides that changed needs a process with CPU and memory
limits. That is later work.
"""

from typing import ClassVar, override
from xml.parsers import expat

from onyx.file_processing.zip_limits import (
    ZipSizeLimitError,
    assert_zip_within_limits,
    open_zip_within_directory_limit,
    read_zip_member,
)
from onyx.library.collab.formats.base import (
    WHOLE_FILE_KEY,
    CappedChanges,
    ChangeKind,
    FileFormat,
    InvalidContent,
    UnitChange,
    cap_changes,
)

MAX_DIRECTORY_BYTES = 1024 * 1024
MAX_CONTENT_TYPES_BYTES = 1024 * 1024
CHANGED_LABEL = "The file changed"

_CONTENT_TYPES_PART = "[Content_Types].xml"
_CONTENT_TYPES_NAMESPACE = (
    "http://schemas.openxmlformats.org/package/2006/content-types"
)
_ENCRYPTED_MEMBER = 0x1
# A file with a password, and a file of the old binary formats, is an OLE file.
_OLE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")
_SPREADSHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml."
_WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml."
_PRESENTATION = "application/vnd.openxmlformats-officedocument.presentationml."


def _refuse_doctype(*_: object) -> None:
    # With no DTD the part has no entities to expand.
    raise InvalidContent("The file is not an Office file.")


def check_package(content: bytes, main_types: frozenset[str]) -> None:
    """Raise `InvalidContent` if `content` is not a package with a main part of one
    of `main_types`. It expands the content types part only."""
    if content.startswith(_OLE_MAGIC):
        raise InvalidContent(
            "The file has a password, or it is in an old binary Office format."
        )
    by_extension: dict[str, str] = {}
    by_part: dict[str, str] = {}
    depth = 0

    def on_start(name: str, attributes: dict[str, str]) -> None:
        nonlocal depth
        depth += 1
        namespace, _, tag = name.rpartition(" ")
        if depth == 1 and (namespace, tag) != (_CONTENT_TYPES_NAMESPACE, "Types"):
            raise InvalidContent("The file is not an Office file.")
        if depth != 2 or namespace != _CONTENT_TYPES_NAMESPACE:
            return
        if tag == "Default":
            declared, key = by_extension, attributes.get("Extension", "").lower()
        elif tag == "Override":
            declared, key = by_part, attributes.get("PartName", "").lstrip("/").lower()
        else:
            return
        # A reader of the file and this check could use different ones.
        if key in declared:
            raise InvalidContent("The file declares the type of a part two times.")
        declared[key] = attributes.get("ContentType", "")

    def on_end(_name: str) -> None:
        nonlocal depth
        depth -= 1

    try:
        archive = open_zip_within_directory_limit(content, MAX_DIRECTORY_BYTES)
        assert_zip_within_limits(archive)
        if any(info.flag_bits & _ENCRYPTED_MEMBER for info in archive.infolist()):
            raise InvalidContent("The file has a password.")
        content_types = read_zip_member(
            archive,
            archive.getinfo(_CONTENT_TYPES_PART),
            max_bytes=MAX_CONTENT_TYPES_BYTES,
        )
        parser = expat.ParserCreate(namespace_separator=" ")
        parser.StartDoctypeDeclHandler = _refuse_doctype
        parser.StartElementHandler = on_start
        parser.EndElementHandler = on_end
        parser.Parse(content_types, True)
    except InvalidContent:
        raise
    except ZipSizeLimitError as error:
        raise InvalidContent(f"The file is not safe to open: {error}") from error
    except Exception as error:
        raise InvalidContent("The file is not an Office file.") from error

    for info in archive.infolist():
        lower_name = info.filename.lower()
        # The part that declares the types is never the main part.
        if lower_name == _CONTENT_TYPES_PART.lower():
            continue
        declared_type = by_part.get(lower_name) or by_extension.get(
            lower_name.rpartition(".")[2]
        )
        if declared_type in main_types and not info.is_dir():
            return
    raise InvalidContent("The file is not an Office file of this type.")


class OfficeFormat(FileFormat):
    """An Office format. A subclass sets `name` and `main_types`."""

    mergeable = False
    # The content types that the main part of a file of the format can have.
    main_types: ClassVar[frozenset[str]]

    @override
    def validate(self, content: bytes) -> None:
        check_package(content, self.main_types)

    @override
    def changes(self, old: bytes, new: bytes) -> CappedChanges:
        self.validate(old)
        self.validate(new)
        if old == new:
            return cap_changes([])
        whole_file = UnitChange(
            kind=ChangeKind.CHANGED, key=WHOLE_FILE_KEY, label=CHANGED_LABEL
        )
        return cap_changes([whole_file])


class XlsxFormat(OfficeFormat):
    name = "xlsx"
    main_types = frozenset(
        {
            f"{_SPREADSHEET}sheet.main+xml",
            # A workbook with macros (`.xlsm`).
            "application/vnd.ms-excel.sheet.macroEnabled.main+xml",
        }
    )


class DocxFormat(OfficeFormat):
    name = "docx"
    main_types = frozenset({f"{_WORD}document.main+xml"})


class PptxFormat(OfficeFormat):
    name = "pptx"
    main_types = frozenset({f"{_PRESENTATION}presentation.main+xml"})
