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


def test_read_text_preserves_cr_only_iterator_metadata_boundary() -> None:
    stream = StringIO('#ONYX_METADATA={"title":"example"}\rHello\rworld', newline="")
    assert read_text_file(stream, ignore_onyx_metadata=False) == (
        "Hello\rworld",
        {"title": "example"},
    )


def test_read_text_does_not_extract_metadata_from_later_cr_only_line() -> None:
    text = 'Hello\r#ONYX_METADATA={"title":"example"}\rworld'
    stream = StringIO(text, newline="")
    assert read_text_file(stream, ignore_onyx_metadata=False) == (text, {})


def test_read_text_accepts_valid_codec_with_strict_only_error_handling() -> None:
    assert read_text_file(BytesIO(b"xn--bcher-kva"), encoding="idna") == ("bücher", {})


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32"])
@pytest.mark.parametrize("errors", ["replace", "ignore", "strict"])
def test_read_text_preserves_truncated_trailing_unit_error_handling(
    encoding: str, errors: str
) -> None:
    data = "Hello 😀\nWorld\n".encode(encoding) + b"\x01"
    stream = BytesIO(data)
    if errors == "strict":
        with pytest.raises(UnicodeDecodeError):
            read_text_file(stream, encoding=encoding, errors=errors)
    else:
        assert read_text_file(stream, encoding=encoding, errors=errors) == (
            data.decode(encoding, errors=errors),
            {},
        )
    assert not stream.closed
    assert stream.tell() == len(data)


@pytest.mark.parametrize(
    ("encoding", "data"),
    [("utf-16-le", b"\x0a\xd8A\x00"), ("utf-32-le", b"\x0a\x00\x11\x00A\x00\x00\x00")],
)
@pytest.mark.parametrize("errors", ["replace", "ignore"])
def test_read_text_recovers_decoder_state_after_split_invalid_unit(
    encoding: str, data: bytes, errors: str
) -> None:
    assert read_text_file(BytesIO(data), encoding=encoding, errors=errors) == (
        data.decode(encoding, errors=errors),
        {},
    )


@pytest.mark.parametrize("errors", ["replace", "ignore", "strict"])
def test_read_text_preserves_stateless_idna_line_decoding(errors: str) -> None:
    data = b"hello\nxn--bcher-kva"
    assert read_text_file(BytesIO(data), encoding="idna", errors=errors) == (
        "hello\nbücher",
        {},
    )


def test_read_text_preserves_stateless_utf8_sig_line_boms() -> None:
    data = codecs.BOM_UTF8 + b"Hello\n" + codecs.BOM_UTF8 + b"World"
    assert read_text_file(BytesIO(data), encoding="utf-8-sig") == (
        "Hello\nWorld",
        {},
    )


@pytest.mark.parametrize("errors", ["replace", "ignore", "strict"])
def test_read_text_preserves_stateless_cp1251_error_handling(errors: str) -> None:
    data = b"A\x98\nB"
    if errors == "strict":
        with pytest.raises(UnicodeDecodeError):
            read_text_file(BytesIO(data), encoding="cp1251", errors=errors)
    else:
        assert read_text_file(BytesIO(data), encoding="cp1251", errors=errors) == (
            data.decode("cp1251", errors=errors),
            {},
        )


def test_read_text_preserves_stateless_first_line_metadata() -> None:
    data = '#ONYX_METADATA={"title":"example"}\nДанные\nСтрока'.encode("cp1251")
    assert read_text_file(
        BytesIO(data), encoding="cp1251", ignore_onyx_metadata=False
    ) == ("Данные\nСтрока", {"title": "example"})


@pytest.mark.parametrize(
    "encoding", ["utf_16_le", "utf_16_be", "UTF-32LE", "UTF_32_BE"]
)
def test_read_text_decodes_explicit_wide_codec_aliases(encoding: str) -> None:
    data = '#ONYX_METADATA={"title":"example"}\nHello Ċ 😀\nWorld'.encode(encoding)
    assert read_text_file(
        BytesIO(data), encoding=encoding, ignore_onyx_metadata=False
    ) == ("Hello Ċ 😀\nWorld", {"title": "example"})
