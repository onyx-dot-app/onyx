"""The package check and the whole-file change of the Office formats."""

import random
import time
import zipfile
from collections.abc import Callable
from io import BytesIO

import docx
import openpyxl
import pptx
import pytest

from onyx.library.collab.formats import ooxml
from onyx.library.collab.formats.base import (
    WHOLE_FILE_KEY,
    ChangeKind,
    EditRejected,
    EditRejection,
    FileFormat,
    FormatConflicted,
    FormatMerged,
    InvalidContent,
    QuoteEdit,
    UnitChange,
)
from onyx.library.collab.formats.ooxml import DocxFormat, PptxFormat, XlsxFormat
from onyx.library.collab.formats.opaque import OpaqueFormat

_CONTENT_TYPES = "[Content_Types].xml"
_OFFICE = "application/vnd.openxmlformats-officedocument."
_XLSX_TYPE = f"{_OFFICE}spreadsheetml.sheet.main+xml"
_XLSM_TYPE = "application/vnd.ms-excel.sheet.macroEnabled.main+xml"
_DOCX_TYPE = f"{_OFFICE}wordprocessingml.document.main+xml"
_PPTX_TYPE = f"{_OFFICE}presentationml.presentation.main+xml"
_DOCTYPE = '<!DOCTYPE Types [<!ENTITY e "boom">]>'
# Valid XML after the root element. It does not compress much, so it is no zip bomb.
_LARGE_COMMENT = (
    b"<!--"
    + random.Random(0).randbytes(ooxml.MAX_CONTENT_TYPES_BYTES // 2).hex().encode()
    + b"-->"
)
# Generous: the check is linear in the size of the file.
_LARGEST_PACKAGE_MAX_SECONDS = 20.0
_FUZZ_SEED = 20261211
_FUZZ_ROUNDS = 1000


def _types_xml(
    main_part: str, main_type: str, extra: str = "", doctype: str = ""
) -> bytes:
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>{doctype}'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-'
        'package.relationships+xml"/><Default Extension="xml" ContentType='
        f'"application/xml"/><Override PartName="/{main_part}" ContentType='
        f'"{main_type}"/>{extra}</Types>'
    ).encode()


def _zip(members: dict[str, bytes]) -> bytes:
    output = BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return output.getvalue()


def _package(
    main_part: str,
    main_type: str,
    text: str = "text",
    *,
    types_xml: bytes | None = None,
    extra: dict[str, bytes] | None = None,
) -> bytes:
    """A package by hand. The check does not read the main part, so it is not a
    real document."""
    return _zip(
        {
            _CONTENT_TYPES: types_xml or _types_xml(main_part, main_type),
            "_rels/.rels": b"<Relationships/>",
            main_part: f"<document>{text}</document>".encode(),
            **(extra or {}),
        }
    )


def _by_openpyxl(text: str) -> bytes:
    workbook = openpyxl.Workbook()
    workbook.active["A1"] = text  # ty: ignore[invalid-assignment]
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _by_python_docx(text: str) -> bytes:
    document = docx.Document()
    document.add_paragraph(text)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def _by_python_pptx(text: str) -> bytes:
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[0])
    slide.shapes.title.text = text
    output = BytesIO()
    presentation.save(output)
    return output.getvalue()


class _Case:
    def __init__(
        self,
        file_format: FileFormat,
        main_part: str,
        main_type: str,
        by_library: Callable[[str], bytes],
    ) -> None:
        self.file_format = file_format
        self.main_part = main_part
        self.main_type = main_type
        self.by_library = by_library

    def build(self, text: str = "text", **kwargs: object) -> bytes:
        return _package(self.main_part, self.main_type, text, **kwargs)  # ty: ignore[invalid-argument-type]


_XLSX = _Case(XlsxFormat(), "xl/workbook.xml", _XLSX_TYPE, _by_openpyxl)
_DOCX = _Case(DocxFormat(), "word/document.xml", _DOCX_TYPE, _by_python_docx)
_PPTX = _Case(PptxFormat(), "ppt/presentation.xml", _PPTX_TYPE, _by_python_pptx)
_CASES = [_XLSX, _DOCX, _PPTX]
_all_formats = pytest.mark.parametrize(
    "case", _CASES, ids=[case.file_format.name for case in _CASES]
)
_WHOLE_FILE = [
    UnitChange(kind=ChangeKind.CHANGED, key=WHOLE_FILE_KEY, label=ooxml.CHANGED_LABEL)
]


def _other(case: _Case) -> _Case:
    return _DOCX if case is not _DOCX else _PPTX


@_all_formats
def test_a_valid_package_passes_and_a_change_is_the_whole_file(case: _Case) -> None:
    file_format = case.file_format
    for build in (case.build, case.by_library):
        old, new = build("old"), build("new")
        file_format.validate(old)
        assert file_format.changes(old, old).total == 0
        result = file_format.changes(old, new)
        assert list(result.changes) == _WHOLE_FILE
        assert result.total == 1


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(
            _package("xl/workbook.xml", _XLSM_TYPE), id="workbook-with-macros"
        ),
        # A relationship to a part that is not in the file. Word opens such a file.
        pytest.param(
            _DOCX.build(
                extra={
                    "word/_rels/document.xml.rels": b"<Relationships><Relationship "
                    b'Id="rId9" Type="image" Target="NULL"/></Relationships>'
                }
            ),
            id="dangling-relationship",
        ),
        # Strict OOXML has different XML namespaces and the same content types.
        pytest.param(
            _zip(
                {
                    _CONTENT_TYPES: _types_xml("word/document.xml", _DOCX_TYPE),
                    "word/document.xml": b'<w:document xmlns:w="http://purl.oclc.org/'
                    b'ooxml/wordprocessingml/main"/>',
                }
            ),
            id="strict-ooxml",
        ),
        pytest.param(
            _package("WORD/DOCUMENT.XML", _DOCX_TYPE).replace(b"WORD", b"Word"),
            id="part-name-in-a-different-case",
        ),
        # The main part is not read, so it does not have to be XML.
        pytest.param(_DOCX.build("<not-closed" + "&e;" * 1000), id="main-part-not-xml"),
        pytest.param(b"junk prefix " * 10 + _DOCX.build(), id="bytes-before-the-zip"),
    ],
)
def test_a_package_that_an_office_program_opens_is_valid(content: bytes) -> None:
    file_format = (
        XlsxFormat() if _XLSM_TYPE.encode() in _types_of(content) else DocxFormat()
    )
    file_format.validate(content)
    assert list(file_format.changes(content, content + b"\0").changes) == _WHOLE_FILE


def _types_of(content: bytes) -> bytes:
    with zipfile.ZipFile(BytesIO(content)) as archive:
        return archive.read(_CONTENT_TYPES)


_DUPLICATE_OVERRIDE = (
    '<Override PartName="/{part}" ContentType="application/octet-stream"/>'
)


_TYPES_NAMESPACE = "http://schemas.openxmlformats.org/package/2006/content-types"


def _with_encrypted_members(content: bytes) -> bytes:
    """`content` with the encryption flag on each member but the content types."""
    output = BytesIO()
    with (
        zipfile.ZipFile(BytesIO(content)) as source,
        zipfile.ZipFile(output, "w") as archive,
    ):
        for info in source.infolist():
            archive.writestr(info.filename, source.read(info))
        for info in archive.infolist():
            if info.filename != _CONTENT_TYPES:
                info.flag_bits |= 0x1
    return output.getvalue()


@_all_formats
@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        pytest.param(lambda _: b"", "not an Office file", id="empty"),
        pytest.param(lambda _: b"plain text", "not an Office file", id="not-a-zip"),
        pytest.param(
            lambda case: case.build()[: len(case.build()) // 2],
            "not an Office file",
            id="cut",
        ),
        # A file with a password, and a `.doc`, `.xls` or `.ppt` file.
        pytest.param(
            lambda _: bytes.fromhex("D0CF11E0A1B11AE1") + bytes(512),
            "password",
            id="ole",
        ),
        pytest.param(
            lambda case: _zip(
                {
                    _CONTENT_TYPES: _types_xml("other.xml", case.main_type).replace(
                        b'"application/xml"', f'"{case.main_type}"'.encode()
                    )
                }
            ),
            "of this type",
            id="no-part-but-the-content-types",
        ),
        pytest.param(
            lambda case: _with_encrypted_members(case.build()),
            "password",
            id="encrypted-member",
        ),
        pytest.param(
            lambda case: case.build(
                types_xml=_types_xml(case.main_part, case.main_type)
                .replace(b"<Types ", b"<Other ")
                .replace(b"</Types>", b"</Other>")
            ),
            "not an Office file",
            id="content-types-with-a-different-root",
        ),
        pytest.param(
            lambda case: case.build(
                types_xml=_types_xml(case.main_part, case.main_type)
                .replace(b"<Override", b"<Other><Override")
                .replace(b"</Types>", b"</Other></Types>")
            ),
            "of this type",
            id="nested-declaration",
        ),
        pytest.param(
            lambda case: case.build(
                types_xml=_types_xml(case.main_part, case.main_type).replace(
                    _TYPES_NAMESPACE.encode(), b"http://example.com/types"
                )
            ),
            "not an Office file",
            id="content-types-of-a-different-namespace",
        ),
        pytest.param(
            lambda _: _zip({"a.txt": b"a"}),
            "not an Office file",
            id="no-content-types",
        ),
        pytest.param(
            lambda case: case.build(types_xml=b"<Types><not-closed"),
            "not an Office file",
            id="content-types-not-xml",
        ),
        pytest.param(
            lambda case: case.build(
                types_xml=_types_xml(case.main_part, case.main_type, doctype=_DOCTYPE)
            ),
            "not an Office file",
            id="content-types-with-a-dtd",
        ),
        pytest.param(
            lambda case: case.build(
                types_xml=_types_xml(
                    case.main_part, case.main_type, doctype="<!DOCTYPE Types>"
                )
            ),
            "not an Office file",
            id="content-types-with-an-empty-doctype",
        ),
        pytest.param(
            lambda case: case.build(
                types_xml=_types_xml(
                    case.main_part,
                    case.main_type,
                    _DUPLICATE_OVERRIDE.format(part=case.main_part.upper()),
                )
            ),
            "two times",
            id="part-declared-two-times",
        ),
        pytest.param(
            lambda case: case.build(
                types_xml=_types_xml(
                    case.main_part,
                    case.main_type,
                    '<Default Extension="XML" ContentType="image/png"/>',
                )
            ),
            "two times",
            id="extension-declared-two-times",
        ),
        pytest.param(
            lambda case: _zip(
                {_CONTENT_TYPES: _types_xml(case.main_part, case.main_type)}
            ),
            "of this type",
            id="no-main-part",
        ),
        pytest.param(
            lambda case: _other(case).build(), "of this type", id="other-office-type"
        ),
        pytest.param(
            lambda case: _other(case).by_library("x"),
            "of this type",
            id="other-office-type-by-a-library",
        ),
        # A document with macros and a template have no registered extension.
        pytest.param(
            lambda case: case.build(
                types_xml=_types_xml(
                    case.main_part,
                    "application/vnd.ms-word.document.macroEnabled.main+xml",
                )
            ),
            "of this type",
            id="docm-main-type",
        ),
        pytest.param(
            lambda case: case.build(
                types_xml=_types_xml(
                    case.main_part,
                    case.main_type.replace("document.", "template.")
                    .replace("presentation.main", "template.main")
                    .replace("sheet.main", "template.main"),
                )
            ),
            "of this type",
            id="template-main-type",
        ),
        # A member that unpacks to 1000 times its size.
        pytest.param(
            lambda case: case.build(extra={"bomb.xml": bytes(64 * 1024 * 1024)}),
            "not safe to open",
            id="zip-bomb",
        ),
        pytest.param(
            lambda case: case.build(
                types_xml=_types_xml(case.main_part, case.main_type) + _LARGE_COMMENT
            ),
            "not safe to open",
            id="content-types-over-the-limit",
        ),
        pytest.param(
            lambda case: case.build(
                extra={f"{index}".rjust(60_000, "x"): b"" for index in range(20)}
            ),
            "not safe to open",
            id="file-list-over-the-limit",
        ),
    ],
)
def test_a_package_that_is_not_valid_is_refused(
    case: _Case, damage: Callable[[_Case], bytes], reason: str
) -> None:
    good, bad = case.build(), damage(case)
    with pytest.raises(InvalidContent, match=reason):
        case.file_format.validate(bad)
    for old, new in ((bad, good), (good, bad), (bad, bad)):
        with pytest.raises(InvalidContent, match=reason):
            case.file_format.changes(old, new)


@_all_formats
def test_only_the_content_types_part_is_expanded(
    case: _Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    open_member = zipfile.ZipFile.open

    def spy(
        archive: zipfile.ZipFile, name: str | zipfile.ZipInfo, *args: object
    ) -> object:
        opened.append(name if isinstance(name, str) else name.filename)
        return open_member(archive, name, *args)  # ty: ignore[invalid-argument-type]

    old, new = case.by_library("old"), case.by_library("new")
    monkeypatch.setattr(zipfile.ZipFile, "open", spy)
    case.file_format.changes(old, new)
    assert opened == [_CONTENT_TYPES, _CONTENT_TYPES]


@_all_formats
def test_a_mutated_package_raises_only_invalid_content(case: _Case) -> None:
    random_source = random.Random(_FUZZ_SEED)
    seeds = [case.build(), case.by_library("text")]
    file_format = case.file_format
    valid = 0
    for _ in range(_FUZZ_ROUNDS):
        mutated = bytearray(random_source.choice(seeds))
        for _ in range(random_source.randint(1, 4)):
            position = random_source.randrange(len(mutated))
            action = random_source.randrange(4)
            if action == 0:
                mutated[position] = random_source.randrange(256)
            elif action == 1:
                del mutated[position : position + random_source.randint(1, 64)]
            elif action == 2:
                mutated[position:position] = random_source.randbytes(8)
            else:
                source = random_source.randrange(len(mutated))
                mutated[position:position] = mutated[source : source + 64]
        content = bytes(mutated)
        try:
            file_format.validate(content)
            valid += 1
            assert file_format.changes(seeds[0], content).total == 1
        except InvalidContent:
            with pytest.raises(InvalidContent):
                file_format.changes(seeds[0], content)
    # Both results occur, so the loop tests both.
    assert 0 < valid < _FUZZ_ROUNDS


@_all_formats
def test_merge_is_the_merge_of_a_format_that_does_not_merge(case: _Case) -> None:
    base, newest, yours = (case.build(text) for text in ("base", "newest", "yours"))
    file_format = case.file_format
    assert file_format.mergeable is False
    # Only one side changed, or both sides are equal: no merge is necessary.
    assert file_format.merge(base, base, yours) == FormatMerged(content=yours)
    assert file_format.merge(base, newest, base) == FormatMerged(content=newest)
    assert file_format.merge(base, newest, newest) == FormatMerged(content=newest)
    # Both sides changed: one conflict for the whole file, as for an opaque file.
    conflicted = file_format.merge(base, newest, yours)
    assert isinstance(conflicted, FormatConflicted)
    assert [conflict.key for conflict in conflicted.conflicts] == [WHOLE_FILE_KEY]
    assert conflicted == OpaqueFormat().merge(base, newest, yours)
    with pytest.raises(EditRejected) as rejected:
        file_format.apply_edits(base, [QuoteEdit(old="base", new="edited")])
    assert rejected.value.code is EditRejection.UNSUPPORTED


def test_the_largest_package_is_checked_in_seconds() -> None:
    """Many members, and a file list near `MAX_DIRECTORY_BYTES`."""
    output = BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr(_CONTENT_TYPES, _types_xml("word/document.xml", _DOCX_TYPE))
        for index in range(12_000):
            archive.writestr(f"word/media/image{index}.bin", b"")
        archive.writestr("word/document.xml", b"<document/>")
        archive.writestr("word/media/video.bin", bytes(32 * 1024 * 1024))
    content = output.getvalue()
    started = time.monotonic()
    DocxFormat().validate(content)
    assert DocxFormat().changes(content, content + b"\0").total == 1
    assert time.monotonic() - started < _LARGEST_PACKAGE_MAX_SECONDS
