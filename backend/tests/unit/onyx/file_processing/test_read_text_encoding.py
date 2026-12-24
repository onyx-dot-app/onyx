import codecs
import sys
from io import BytesIO, StringIO

import pytest

from onyx.file_processing.extract_file_text import (
    extract_file_text_locally,
    extract_result_from_text_file,
    read_text_file,
)


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32", "utf-8", "windows-1251"])
def test_extract_multiline_text_without_corrupting_code_units(encoding: str) -> None:
    text = "Привет мир\r\nСтрока два\n"
    assert (
        extract_file_text_locally(BytesIO(text.encode(encoding)), "sample.txt") == text
    )


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32"])
def test_extract_text_metadata_after_decoding(encoding: str) -> None:
    text = '#ONYX_METADATA={"title":"example"}\nДанные\nСтрока два\n'
    result = extract_result_from_text_file(BytesIO(text.encode(encoding)))
    assert result.metadata == {"title": "example"}
    assert result.text_content == "Данные\nСтрока два\n"


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32"])
def test_read_text_preserves_surrogate_and_non_newline_code_unit(encoding: str) -> None:
    text = "One Ċ 😀\nTwo\n"
    stream = BytesIO(text.encode(encoding))
    assert read_text_file(stream, encoding=encoding) == (text, {})
    assert not stream.closed
    assert stream.tell() == len(stream.getvalue())


@pytest.mark.parametrize(
    ("errors", "expected"), [("replace", "A�\nB"), ("ignore", "A\nB")]
)
def test_read_text_preserves_malformed_utf8_handling(
    errors: str, expected: str
) -> None:
    assert read_text_file(BytesIO(b"A\xff\nB"), errors=errors) == (expected, {})


def test_read_text_preserves_strict_decoding() -> None:
    with pytest.raises(UnicodeDecodeError):
        read_text_file(BytesIO(b"A\xff\nB"), errors="strict")


def test_read_text_preserves_text_stream_metadata_and_newlines() -> None:
    stream = StringIO('#ONYX_METADATA={"title":"example"}\r\nHello\r\nworld\n')
    assert read_text_file(stream, ignore_onyx_metadata=False) == (
        "Hello\r\nworld\n",
        {"title": "example"},
    )
    assert not stream.closed


@pytest.mark.parametrize(
    ("encoding", "bom", "explicit_encoding"),
    [
        ("utf-16", codecs.BOM_UTF16_LE, "utf-16-le"),
        ("utf-16", codecs.BOM_UTF16_BE, "utf-16-be"),
        ("utf-32", codecs.BOM_UTF32_LE, "utf-32-le"),
        ("utf-32", codecs.BOM_UTF32_BE, "utf-32-be"),
    ],
)
def test_read_text_preserves_both_byte_orders(
    encoding: str, bom: bytes, explicit_encoding: str
) -> None:
    text = "Hello Ċ 😀\r\nWorld\n"
    data = bom + text.encode(explicit_encoding)
    assert read_text_file(BytesIO(data), encoding=encoding) == (text, {})


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32"])
def test_read_text_preserves_bomless_native_endian(encoding: str) -> None:
    text = "Hello 😀"
    explicit_encoding = encoding + ("-le" if sys.byteorder == "little" else "-be")
    assert read_text_file(
        BytesIO(text.encode(explicit_encoding)), encoding=encoding
    ) == (text, {})


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32"])
def test_read_text_handles_split_initial_bomless_unit(encoding: str) -> None:
    # U+010A begins with the raw newline byte 0x0A in little-endian encodings.
    text = "ĊHello\nWorld\n"
    explicit_encoding = encoding + ("-le" if sys.byteorder == "little" else "-be")
    assert read_text_file(
        BytesIO(text.encode(explicit_encoding)), encoding=encoding
    ) == (text, {})


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32"])
def test_read_text_preserves_truncated_initial_unit_error_handling(
    encoding: str,
) -> None:
    data = b"\x01"
    assert read_text_file(BytesIO(data), encoding=encoding, errors="replace") == (
        data.decode(encoding, errors="replace"),
        {},
    )
    with pytest.raises(UnicodeDecodeError):
        read_text_file(BytesIO(data), encoding=encoding, errors="strict")
