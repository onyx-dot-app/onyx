import pytest

from onyx.library.collab.formats.base import UnsupportedContent
from onyx.library.collab.formats.text import (
    _lines_key,
    _shown_line_count,
    _unit_label,
)
from onyx.library.collab.formats.text_encoding import (
    CRLF,
    LF,
    MAX_TEXT_BYTES,
    MAX_TEXT_LINES,
    check_limits,
    decode,
    decode_supported,
    encode,
    line_count,
)

_BOM = b"\xef\xbb\xbf"


@pytest.mark.parametrize(
    ("content", "text", "has_byte_order_mark", "line_ending"),
    [
        (b"", "", False, None),
        (b"one line", "one line", False, None),
        (b"a\nb\n", "a\nb\n", False, LF),
        (_BOM + b"a\r\nb\r\n", "a\nb\n", True, CRLF),
        # The style of most line breaks. LF wins a tie.
        (b"a\r\nb\r\nc\n", "a\nb\nc\n", False, CRLF),
        (b"a\r\nb\nc\n", "a\nb\nc\n", False, LF),
        (b"a\r\nb\n", "a\nb\n", False, LF),
        # Only the first U+FEFF is a byte order mark.
        (_BOM + _BOM + b"a", "﻿a", True, None),
    ],
)
def test_decode_and_encode_round_trip_a_file_with_one_style(
    content: bytes, text: str, has_byte_order_mark: bool, line_ending: str | None
) -> None:
    file = decode(content)
    assert (file.text, file.has_byte_order_mark, file.line_ending) == (
        text,
        has_byte_order_mark,
        line_ending,
    )
    assert not file.has_lone_carriage_return
    encoded = encode(file.text, file.has_byte_order_mark, file.line_ending)
    is_mixed = b"\r\n" in content and content.count(b"\n") > content.count(b"\r\n")
    assert is_mixed or encoded == content


@pytest.mark.parametrize(
    ("text", "is_supported"),
    [
        ("x" * MAX_TEXT_BYTES, True),
        ("x" * (MAX_TEXT_BYTES + 1), False),
        # Bytes are counted, not characters.
        ("é" * (MAX_TEXT_BYTES // 2 + 1), False),
        ("x\n" * MAX_TEXT_LINES, True),
        ("x\n" * MAX_TEXT_LINES + "x", False),
    ],
    ids=["max bytes", "bytes", "encoded bytes", "max lines", "lines"],
)
def test_limits(text: str, is_supported: bool) -> None:
    content = text.encode()
    if is_supported:
        check_limits(content, text, "file")
        assert decode_supported(content).text == text
        return
    with pytest.raises(UnsupportedContent, match="The file"):
        check_limits(content, text, "file")


@pytest.mark.parametrize(
    ("text", "lines", "shown_lines"),
    [
        ("", 0, 0),
        ("a", 1, 1),
        ("a\n", 1, 1),
        ("a\nb", 2, 2),
        ("a\n\n\n", 3, 1),
        ("\n\n", 2, 2),
    ],
)
def test_line_counts(text: str, lines: int, shown_lines: int) -> None:
    assert line_count(text) == lines
    assert _shown_line_count(text) == shown_lines


@pytest.mark.parametrize(
    ("context", "shown_lines", "text", "label"),
    [
        (None, 1, "The fox is quick.\n", "Line 7: The fox is quick."),
        (None, 3, "a\nb\nc\n", "Lines 7-9: a b c"),
        (None, 0, "", "Line 7"),
        (
            "Setup",
            2,
            "one two three four five six seven eight nine",
            "Setup: one two three four five six seven eight",
        ),
        ("H" * 300, 1, "w" * 300, "H" * 100 + ": " + "w" * 80),
    ],
)
def test_keys_and_labels(
    context: str | None, shown_lines: int, text: str, label: str
) -> None:
    assert _lines_key(7, shown_lines) == f"lines:7+{shown_lines}"
    assert _unit_label(context, 7, shown_lines, text) == label
