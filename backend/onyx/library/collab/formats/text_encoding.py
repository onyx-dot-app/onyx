"""The bytes of a UTF-8 text file: byte order mark, line endings and size limits.

- A byte order mark and the line ending style (LF or CRLF) are not part of the text.
- The style of a file is the style of most of its line breaks. LF wins a tie.
- A CR with no LF after it (an old-style line break, or `\\r\\r\\n`) has no safe meaning.
  `decode` reports it, and the format does not merge or edit such a file.
"""

from pydantic import BaseModel, ConfigDict

from onyx.library.collab.formats.base import InvalidContent, UnsupportedContent

MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_TEXT_LINES = 20_000

LF = "\n"
CRLF = "\r\n"
_CARRIAGE_RETURN = "\r"
BYTE_ORDER_MARK = "﻿"
_NUL = "\x00"


class TextFile(BaseModel):
    model_config = ConfigDict(frozen=True)

    # The text with LF for each CRLF, and no byte order mark.
    text: str
    has_byte_order_mark: bool
    # None: the file has no line break.
    line_ending: str | None
    has_lone_carriage_return: bool


def decode(content: bytes) -> TextFile:
    """Raise `InvalidContent` for bytes that are not UTF-8 text."""
    try:
        raw_text = content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise InvalidContent("The content is not UTF-8 text.") from error
    if _NUL in raw_text:
        raise InvalidContent("The content has a NUL character. It is not text.")
    body = raw_text.removeprefix(BYTE_ORDER_MARK)
    crlf_count = body.count(CRLF)
    lf_count = body.count(LF) - crlf_count
    line_ending = None
    if crlf_count or lf_count:
        line_ending = CRLF if crlf_count > lf_count else LF
    return TextFile(
        text=body.replace(CRLF, LF),
        has_byte_order_mark=len(body) != len(raw_text),
        line_ending=line_ending,
        has_lone_carriage_return=body.count(_CARRIAGE_RETURN) > crlf_count,
    )


def decode_supported(content: bytes) -> TextFile:
    """Decode a file to merge or edit. Raise `UnsupportedContent` when that is not safe."""
    file = decode(content)
    if file.has_lone_carriage_return:
        raise UnsupportedContent(
            "The file has mixed or old-style line endings (a CR with no LF after it)."
        )
    check_limits(content, file.text, "file")
    return file


def encode(text: str, has_byte_order_mark: bool, line_ending: str | None) -> bytes:
    """Encode a text that has only LF line breaks."""
    if line_ending == CRLF:
        text = text.replace(LF, CRLF)
    return ((BYTE_ORDER_MARK if has_byte_order_mark else "") + text).encode("utf-8")


def check_limits(content: bytes, text: str, name: str) -> None:
    """Raise `UnsupportedContent` when `content`, which holds `text`, is too large."""
    if len(content) > MAX_TEXT_BYTES:
        raise UnsupportedContent(
            f"The {name} is larger than {MAX_TEXT_BYTES} bytes ({len(content)} bytes)."
        )
    lines = line_count(text)
    if lines > MAX_TEXT_LINES:
        raise UnsupportedContent(
            f"The {name} has more than {MAX_TEXT_LINES} lines ({lines} lines)."
        )


def line_count(text: str) -> int:
    return text.count(LF) + (1 if text and not text.endswith(LF) else 0)


def is_valid_new_text(text: str) -> bool:
    """True when a text from a caller can become a part of a file."""
    if BYTE_ORDER_MARK in text or _NUL in text or _CARRIAGE_RETURN in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True
