"""Replace a quote in a text, as the edit tool does. Pure function, no I/O."""

import re
from collections.abc import Callable, Iterator
from enum import StrEnum
from itertools import islice

SOURCE_LINE_ENDING = re.compile(r"\r\n|\r|\n")
DEFAULT_LINE_ENDING = "\n"


# The most match spans that a TextEditError keeps.
KEPT_MATCH_SPANS = 32


class TextEditErrorCode(StrEnum):
    UNCHANGED = "unchanged"
    FILE_MISSING = "file_missing"
    FILE_EXISTS = "file_exists"
    NOT_FOUND = "not_found"
    MULTIPLE_MATCHES = "multiple_matches"
    TOO_LARGE = "too_large"


class TextEditError(Exception):
    """An edit that cannot be applied. The message is model-facing. For
    MULTIPLE_MATCHES, `match_count` counts the places and `match_spans`
    gives the first KEPT_MATCH_SPANS of them, as spans of the original;
    places can overlap. With more than KEPT_MATCH_SPANS places,
    `match_count` is a lower bound."""

    def __init__(
        self,
        message: str,
        code: TextEditErrorCode,
        *,
        match_count: int = 0,
        match_spans: tuple[tuple[int, int], ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.match_count = match_count
        self.match_spans = match_spans


def _original_index_cursor(original: str) -> Callable[[int], int]:
    """Maps an index of `original` with LF for each CRLF back to `original`,
    for indexes that do not decrease."""
    crlf_indexes = (
        crlf.start() - crlfs_before
        for crlfs_before, crlf in enumerate(re.finditer("\r\n", original))
    )
    next_crlf = next(crlf_indexes, None)
    crlfs_before = 0

    def original_index(index: int) -> int:
        nonlocal next_crlf, crlfs_before
        while next_crlf is not None and next_crlf < index:
            crlfs_before += 1
            next_crlf = next(crlf_indexes, None)
        return index + crlfs_before

    return original_index


def _check_size(size: int, max_bytes: int) -> None:
    if size > max_bytes:
        raise TextEditError(
            f"The edit would make the file {size} bytes, larger than "
            f"{max_bytes} bytes; make a smaller edit",
            TextEditErrorCode.TOO_LARGE,
        )


def edit_text(
    original: str | None, old: str, new: str, replace_all: bool, max_bytes: int
) -> str:
    """The contents of a file after the edit tool replaces `old` with `new`.
    `original` is None for a missing file; an empty `old` creates a file, or
    fills an empty one, with `new`.

    The match is exact text; only line breaks may differ (CRLF, CR or LF).
    Unchanged text keeps its line breaks, and `new` gets the file's first one
    (LF if none), as an apply_patch update does. When `new` is empty and `old`
    is one or more whole lines with no line break at its end, the line break
    after it is removed too.

    Raises `TextEditError` when `old` does not match, matches more than one
    place without `replace_all` (places that overlap count), or the result is
    larger than `max_bytes`.
    """
    if old == new:
        raise TextEditError(
            "No changes to make: old_string and new_string are exactly the same.",
            TextEditErrorCode.UNCHANGED,
        )
    if original is None:
        if old:
            raise TextEditError("File does not exist.", TextEditErrorCode.FILE_MISSING)
        _check_size(len(new.encode()), max_bytes)
        return new
    if not old:
        if original.strip():
            raise TextEditError(
                "Cannot create new file - file already exists.",
                TextEditErrorCode.FILE_EXISTS,
            )
        _check_size(len(new.encode()), max_bytes)
        return new
    # Search a copy with LF for every line break, where a CRLF is one
    # character, and map each match back to `original`. str.find keeps the
    # search linear in the size of the file.
    text = SOURCE_LINE_ENDING.sub("\n", original)
    target = SOURCE_LINE_ENDING.sub("\n", old)
    # Removing whole lines also removes the last one's line break.
    takes_line_break = not new and not target.endswith("\n")

    def matches(overlapping: bool = False) -> Iterator[tuple[int, int]]:
        """The span in `original` of each match, left to right; with
        `overlapping`, also each match that starts inside the one before."""
        # Starts and ends each only grow, but an overlapping start can come
        # before the end of the match before it: one cursor for each.
        original_start = _original_index_cursor(original)
        original_end = _original_index_cursor(original)
        start = text.find(target)
        while start != -1:
            end = start + len(target)
            if (
                takes_line_break
                and text.startswith("\n", end)
                and (start == 0 or text[start - 1] == "\n")
            ):
                end += 1
            yield original_start(start), original_end(end)
            start = text.find(target, start + 1 if overlapping else end)

    first_break = SOURCE_LINE_ENDING.search(original)
    replacement = SOURCE_LINE_ENDING.sub(
        first_break.group() if first_break else DEFAULT_LINE_ENDING, new
    )
    count = 0
    removed_bytes = 0
    for start, end in matches():
        count += 1
        removed_bytes += len(original[start:end].encode())
    if not count:
        raise TextEditError(
            f"String to replace not found in file.\nString: {old}",
            TextEditErrorCode.NOT_FOUND,
        )
    if not replace_all:
        # One edit names one place: places that overlap, such as "aa" twice
        # in "aaa", count too. Bounded, as each overlap search can rescan.
        places = tuple(islice(matches(overlapping=True), KEPT_MATCH_SPANS + 1))
        if count > 1 or len(places) > 1:
            more_places = len(places) > KEPT_MATCH_SPANS
            count = max(count, len(places))
            raise TextEditError(
                f"Found {'at least ' if more_places else ''}{count} matches of "
                "the string to replace, but "
                "replace_all is false. To replace all occurrences, set "
                "replace_all to true. To replace only one occurrence, please "
                "provide more context to uniquely identify the instance.\n"
                f"String: {old}",
                TextEditErrorCode.MULTIPLE_MATCHES,
                match_count=count,
                match_spans=places[:KEPT_MATCH_SPANS],
            )
    _check_size(
        len(original.encode()) - removed_bytes + count * len(replacement.encode()),
        max_bytes,
    )
    pieces: list[str] = []
    kept_from = 0
    for start, end in matches():
        pieces += (original[kept_from:start], replacement)
        kept_from = end
    pieces.append(original[kept_from:])
    return "".join(pieces)
