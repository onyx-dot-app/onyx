"""Regression tests verifying Office XML helper scripts reject DTD/entity payloads."""

import zipfile
from pathlib import Path

from onyx.skills.builtin.pptx.scripts.office.helpers.simplify_redlines import (
    _get_authors_from_docx,
    get_tracked_change_authors,
)
from onyx.skills.builtin.pptx.scripts.office.validators.redlining import (
    RedliningValidator,
)

_DTD_DOC_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<!DOCTYPE root [<!ENTITY x "hello">]>'
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:body><w:ins w:author="Alice">&x;</w:ins></w:body>'
    "</w:document>"
)


def _write_docx(path: Path, doc_xml: str) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", doc_xml)
    return path


def test_get_tracked_change_authors_rejects_dtd(tmp_path: Path) -> None:
    doc_xml = tmp_path / "document.xml"
    doc_xml.write_text(_DTD_DOC_XML, encoding="utf-8")

    assert get_tracked_change_authors(doc_xml) == {}


def test_get_authors_from_docx_rejects_dtd(tmp_path: Path) -> None:
    docx_path = _write_docx(tmp_path / "sample.docx", _DTD_DOC_XML)

    assert _get_authors_from_docx(docx_path) == {}


def test_redlining_validator_rejects_dtd(tmp_path: Path) -> None:
    unpacked = tmp_path / "unpacked"
    (unpacked / "word").mkdir(parents=True)
    (unpacked / "word" / "document.xml").write_text(_DTD_DOC_XML, encoding="utf-8")
    original = _write_docx(tmp_path / "original.docx", _DTD_DOC_XML)

    validator = RedliningValidator(unpacked, original, author="Alice")
    assert validator.validate() is False
