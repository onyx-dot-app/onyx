"""The text formats: merge, change list and small edits of a UTF-8 text file."""

import sys
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from itertools import accumulate
from typing import ClassVar, TypeIs, override

from pydantic import BaseModel, ConfigDict

from onyx.library.collab.formats.base import (
    WHOLE_FILE_KEY,
    AppendEdit,
    CappedChanges,
    ChangeKind,
    EditRejected,
    EditRejection,
    FileFormat,
    FormatMerged,
    MergeResult,
    QuoteEdit,
    SmallEdit,
    UnitChange,
    UnitConflict,
    UnsupportedContent,
    cap_changes,
    cap_conflicts,
)
from onyx.library.collab.formats.text_encoding import (
    BYTE_ORDER_MARK,
    CRLF,
    LF,
    TextFile,
    check_limits,
    decode,
    decode_supported,
    encode,
    is_valid_new_text,
    line_count,
)
from onyx.library.collab.formats.text_units import (
    LineSplitter,
    UnitSplitter,
    split_lines,
)
from onyx.library.collab.merge import (
    Conflict,
    Region,
    diff_sequences,
    merge_sequences,
    once_in_each,
)
from onyx.utils.text_edit import TextEditError, TextEditErrorCode, edit_text

# Most places that an AMBIGUOUS rejection shows.
MAX_LISTED_MATCHES = 10
MATCH_CONTEXT_MAX_CHARS = 200
# Label of the one change of a file that is too large to compare.
WHOLE_FILE_CHANGE_LABEL = "The file is too large to list its changes."
LINE_COUNT_REASON = (
    "The changes are too near to the changes of the newest version to merge them."
)
LABEL_MAX_WORDS = 8
LABEL_TEXT_MAX_CHARS = 80
LABEL_CONTEXT_MAX_CHARS = 100


class _Variants(BaseModel):
    """The text of one conflict on each side."""

    model_config = ConfigDict(frozen=True)

    base: str
    newest: str
    yours: str


class _Document(BaseModel):
    """A text as units, with what a key and a label need."""

    model_config = ConfigDict(frozen=True)

    units: tuple[str, ...]
    contexts: tuple[str | None, ...]
    # Line number of the start of each unit, and of the end of the text.
    first_lines: tuple[int, ...]

    def context_at_line(self, line: int) -> str | None:
        """The context of the unit at `line`; the last unit for the end of the text."""
        unit_at = min(bisect_right(self.first_lines, line), len(self.units)) - 1
        return self.contexts[unit_at] if unit_at >= 0 else None


class TextFormat(FileFormat):
    """Plain text. The unit is the line. A different text format is a subclass that
    sets `name` and `splitter`.

    Key: `lines:<first line>+<line count>`, with the lines counted from 1 in the
    content that the key addresses.

    Merge: diff3 by unit. A conflict of units that hold more than one line merges
    again by lines. A conflict is a range of lines that both sides changed, and
    `FormatConflicted.rebased` has the lines of `newest` there. Nothing merges inside
    a line: a line can be one record (a row, a line of a log), and an edit that lands
    on a different record is a wrong merge that nobody sees.

    A change of `yours` alone near a conflict joins it (`_join_near_conflicts`). The
    merge refuses when line counts do not add up (`_check_line_counts`). A `yours`
    that differs from `base` only in its byte order mark or line endings has no
    change.
    """

    name: ClassVar[str] = "text"
    mergeable: ClassVar[bool] = True
    splitter: ClassVar[UnitSplitter] = LineSplitter()

    @override
    def validate(self, content: bytes) -> None:
        decode(content)

    @override
    def _merge_changed(self, base: bytes, newest: bytes, yours: bytes) -> MergeResult:
        base_file = decode_supported(base)
        newest_file = decode_supported(newest)
        yours_file = decode_supported(yours)
        pieces, conflicts_at = self._merge_pieces(
            base_file.text, newest_file.text, yours_file.text
        )
        merged_text = "".join(pieces)
        _check_line_counts(
            base_file.text,
            newest_file.text,
            yours_file.text,
            merged_text,
            conflicts_at.values(),
        )
        content = encode(
            merged_text,
            newest_file.has_byte_order_mark,
            newest_file.line_ending or yours_file.line_ending,
        )
        # A merge must not give a file that the next merge refuses.
        check_limits(content, merged_text, "merged file")
        if not conflicts_at:
            return FormatMerged(content=content)
        return cap_conflicts(
            self._unit_conflicts(merged_text, pieces, conflicts_at), rebased=content
        )

    def _merge_pieces(
        self, base: str, newest: str, yours: str
    ) -> tuple[list[str], dict[int, _Variants]]:
        """The merged text in pieces, and the conflicts by the index of their piece.
        A conflict piece holds the text of `newest`."""
        pieces: list[str] = []
        conflicts_at: dict[int, _Variants] = {}
        # A line is sure when the whole file has it one time, not only the conflict.
        is_sure_line = once_in_each(split_lines(base), split_lines(yours))
        for region in merge_sequences(
            self.splitter.split(base),
            self.splitter.split(newest),
            self.splitter.split(yours),
            join_near_conflicts=True,
        ):
            if not _is_conflict(region):
                pieces.append("".join(region.tokens))
                continue
            for outcome in self._merge_unit_conflict_by_lines(
                region.base, region.newest, region.yours, is_sure_line
            ):
                if isinstance(outcome, _Variants):
                    conflicts_at[len(pieces)] = outcome
                    pieces.append(outcome.newest)
                else:
                    pieces.append(outcome)
        return pieces, conflicts_at

    def _unit_conflicts(
        self,
        merged_text: str,
        pieces: Sequence[str],
        conflicts_at: dict[int, _Variants],
    ) -> list[UnitConflict]:
        rebased = self._document(merged_text)
        piece_first_lines = list(
            accumulate((piece.count(LF) for piece in pieces), initial=1)
        )
        conflicts: list[UnitConflict] = []
        for piece_at, variants in conflicts_at.items():
            first_line = piece_first_lines[piece_at]
            key, label = _key_and_label(
                rebased.context_at_line(first_line),
                first_line,
                shown=variants.newest,
                label_text=variants.newest or variants.yours or variants.base,
            )
            conflicts.append(
                UnitConflict(
                    key=key,
                    label=label,
                    base=variants.base or None,
                    newest=variants.newest or None,
                    yours=variants.yours or None,
                )
            )
        return conflicts

    def _merge_unit_conflict_by_lines(
        self,
        base_units: Sequence[str],
        newest_units: Sequence[str],
        yours_units: Sequence[str],
        is_sure_line: Callable[[str], bool],
    ) -> list[str | _Variants]:
        """Merge a conflict of units by lines. Give merged texts and the conflicts."""
        base_lines = split_lines("".join(base_units))
        newest_lines = split_lines("".join(newest_units))
        yours_lines = split_lines("".join(yours_units))
        if (
            len(base_lines) == len(base_units)
            and len(newest_lines) == len(newest_units)
            and len(yours_lines) == len(yours_units)
        ):
            # Each unit is one line, so a merge by lines gives the same conflict.
            return [_variants(base_lines, newest_lines, yours_lines)]
        outcomes = [
            _variants(region.base, region.newest, region.yours)
            if _is_conflict(region)
            else "".join(region.tokens)
            for region in merge_sequences(
                base_lines,
                newest_lines,
                yours_lines,
                join_near_conflicts=True,
                is_sure=is_sure_line,
            )
        ]
        # A writer starts again from the newest text at each conflict that stays.
        merged_units = self.splitter.split(
            "".join(
                text.newest if isinstance(text, _Variants) else text
                for text in outcomes
            )
        )
        is_complete = not any(isinstance(text, _Variants) for text in outcomes)
        if (
            is_complete
            and not _is_unit_count_of_changes(
                len(base_units), len(newest_units), len(yours_units), len(merged_units)
            )
        ) or not self._keeps_enclosed_lines(
            base_units, newest_units, yours_units, merged_units
        ):
            # A line of one side ends or starts a unit of the other side, such as
            # a new fence of one side that closes the code block of the other.
            return [_variants(base_lines, newest_lines, yours_lines)]
        return outcomes

    def _keeps_enclosed_lines(self, *versions: Sequence[str]) -> bool:
        """Say if each line that `base`, `newest`, `yours` and `merged` have one time
        is in an enclosed unit of `merged` when the changes of the sides put it there."""
        base, newest, yours, merged = (
            _enclosed_by_line(units, self.splitter) for units in versions
        )
        return all(
            merged[line] == (newest[line] if yours[line] == base[line] else yours[line])
            for line in base.keys() & newest.keys() & yours.keys() & merged.keys()
        )

    @override
    def apply_edits(self, content: bytes, edits: Sequence[SmallEdit]) -> bytes:
        """Each quote must be in the text one time. Places that overlap count. An
        append adds its text at the end, on a new line.

        A line break of a quote or of a new text can be CRLF or LF. The new text gets
        the line ending style of the file. When the new text is empty and the quote is
        one or more whole lines with no line break at its end, the line break after the
        quote is removed too. With no edits, the result is `content`.
        """
        file = decode_supported(content)
        text = file.text
        for edit_index, edit in enumerate(edits):
            if isinstance(edit, AppendEdit):
                text = _append(text, edit.text.replace(CRLF, LF), edit_index)
            else:
                text = _replace_quote(text, edit, edit_index)
            _check_edited_size(file, text, edit_index)
        if text == file.text:
            return content
        return encode(text, file.has_byte_order_mark, file.line_ending)

    @override
    def changes(self, old: bytes, new: bytes) -> CappedChanges:
        """One change for each run of units that differ.

        A REMOVED change has the key of its lines in `old`. Its `anchor` is the place
        in `new` where the lines were: a key with a count of 0.

        When `old` or `new` is over the size limits of the format, the result is one
        CHANGED change with the key `WHOLE_FILE_KEY` and no text: the units are not
        compared.
        """
        old_file, new_file = decode(old), decode(new)
        if old_file.text == new_file.text:
            return cap_changes([])
        try:
            check_limits(old, old_file.text, "file")
            check_limits(new, new_file.text, "file")
        except UnsupportedContent:
            return cap_changes(
                [
                    UnitChange(
                        kind=ChangeKind.CHANGED,
                        key=WHOLE_FILE_KEY,
                        label=WHOLE_FILE_CHANGE_LABEL,
                    )
                ]
            )
        old_document = self._document(old_file.text)
        new_document = self._document(new_file.text)
        changes: list[UnitChange] = []
        for op in diff_sequences(old_document.units, new_document.units):
            before = "".join(old_document.units[op.old_start : op.old_end])
            after = "".join(new_document.units[op.new_start : op.new_end])
            document, unit_at, shown = new_document, op.new_start, after
            kind = ChangeKind.ADDED if op.tag == "insert" else ChangeKind.CHANGED
            anchor = None
            if op.tag == "delete":
                kind = ChangeKind.REMOVED
                document, unit_at, shown = old_document, op.old_start, before
                anchor = _lines_key(new_document.first_lines[op.new_start], 0)
            key, label = _key_and_label(
                document.contexts[unit_at],
                document.first_lines[unit_at],
                shown=shown,
                label_text=shown,
            )
            changes.append(
                UnitChange(
                    kind=kind,
                    key=key,
                    anchor=anchor,
                    label=label,
                    before=before or None,
                    after=after or None,
                )
            )
        return cap_changes(changes)

    def _document(self, text: str) -> _Document:
        units = self.splitter.split(text)
        return _Document(
            units=tuple(units),
            contexts=tuple(self.splitter.contexts(units)),
            first_lines=tuple(
                accumulate((unit.count(LF) for unit in units), initial=1)
            ),
        )


def _line_counts(texts: Iterable[str]) -> Counter[str]:
    """How many times each line that is not blank is in the texts. A line
    counts without its line break, so the last line of a file with no line
    break is equal to the same line in the middle."""
    return Counter(
        line.rstrip(LF) for text in texts for line in split_lines(text) if line.strip()
    )


def _check_line_counts(
    base: str, newest: str, yours: str, merged: str, conflicts: Iterable[_Variants]
) -> None:
    """Raise UnsupportedContent when the count of a non-blank line in `merged` is not
    what the changes of the two sides give. A diff can read a moved line or an
    edit next to an equal line as different changes than the writer made, and
    then a merge loses a line, brings one back, or has one twice.

    The limit: a line that one writer changed and the other writer deleted or
    changed, next to a deleted or repeated line, can be kept, lost or doubled.
    The two texts of the line are not equal, so no count sees it. The same holds
    for a line that was moved and changed. Identical non-blank lines are never
    lost or doubled.

    `merged` is `newest` with the changes of `yours` outside `conflicts`. For
    each line, with the counts b, n and y in `base`, `newest` and `yours`:
    `merged` has it b + (n - b) + (y - b) times. When both sides add it, or
    both remove it, a part of that can be one common change, down to the
    larger of the two. A line that `yours` adds in a conflict and removes
    outside one, or the reverse, is a move that the conflict cuts in two.
    """
    conflicts = list(conflicts)
    in_base, in_newest, in_yours, in_merged = (
        _line_counts([text]) for text in (base, newest, yours, merged)
    )
    base_in_conflicts = _line_counts(variants.base for variants in conflicts)
    yours_in_conflicts = _line_counts(variants.yours for variants in conflicts)
    for line in in_base.keys() | in_newest.keys() | in_yours.keys() | in_merged.keys():
        in_conflicts = yours_in_conflicts[line] - base_in_conflicts[line]
        of_yours = in_yours[line] - in_base[line] - in_conflicts
        of_newest = in_newest[line] - in_base[line]
        if in_conflicts * of_yours < 0:
            raise UnsupportedContent(LINE_COUNT_REASON)
        both = in_base[line] + of_newest + of_yours
        if of_newest * of_yours > 0:
            common = in_base[line] + max(of_newest, of_yours, key=abs)
            allowed = range(min(common, both), max(common, both) + 1)
        else:
            allowed = range(both, both + 1)
        if in_merged[line] not in allowed:
            raise UnsupportedContent(LINE_COUNT_REASON)


def _is_unit_count_of_changes(base: int, newest: int, yours: int, merged: int) -> bool:
    """`merged` is a count that the changes of the two sides can give: each side's
    alone (both made the same change), both together, or a count between them."""
    counts = (newest, yours, newest + yours - base)
    return min(counts) <= merged <= max(counts)


def _enclosed_by_line(units: Sequence[str], splitter: UnitSplitter) -> dict[str, bool]:
    """For each line that the units have one time, if its unit is enclosed."""
    counts = Counter(line for unit in units for line in split_lines(unit))
    enclosed: dict[str, bool] = {}
    for unit in units:
        is_enclosed = splitter.is_enclosed(unit)
        for line in split_lines(unit):
            if counts[line] == 1:
                enclosed[line] = is_enclosed
    return enclosed


def _is_conflict(region: Region[str]) -> TypeIs[Conflict[str]]:
    """`isinstance` alone does not keep the token type for the type checker."""
    return isinstance(region, Conflict)


def _variants(
    base_lines: Sequence[str], newest_lines: Sequence[str], yours_lines: Sequence[str]
) -> _Variants:
    return _Variants(
        base="".join(base_lines),
        newest="".join(newest_lines),
        yours="".join(yours_lines),
    )


def _append(text: str, added: str, edit_index: int) -> str:
    """`text` with `added` at its end, on a new line."""
    if not added.strip():
        raise EditRejected(
            EditRejection.INVALID,
            "The text to add is empty, so there is no change.",
            edit_index=edit_index,
        )
    if not is_valid_new_text(added):
        raise EditRejected(
            EditRejection.INVALID,
            "The text to add has a character that a text file cannot have "
            "here: NUL, a byte order mark, or a CR with no LF after it.",
            edit_index=edit_index,
        )
    separator = "" if not text or text.endswith(LF) else LF
    return text + separator + added


def _replace_quote(text: str, edit: QuoteEdit, edit_index: int) -> str:
    old, new = edit.old.replace(CRLF, LF), edit.new.replace(CRLF, LF)
    problem = _edit_problem(old, new)
    if problem is not None:
        raise EditRejected(EditRejection.INVALID, problem, edit_index=edit_index)
    try:
        # `_check_edited_size` is the one size check: it counts the bytes of
        # the file with its line endings and byte order mark.
        return edit_text(text, old, new, replace_all=False, max_bytes=sys.maxsize)
    except TextEditError as error:
        raise _rejection(text, edit, edit_index, error) from error


def _rejection(
    text: str, edit: QuoteEdit, edit_index: int, error: TextEditError
) -> EditRejected:
    if error.code == TextEditErrorCode.UNCHANGED:
        return EditRejected(
            EditRejection.INVALID,
            "The new text is the same as the quote, so there is no change.",
            edit_index=edit_index,
        )
    if error.code == TextEditErrorCode.NOT_FOUND:
        return EditRejected(
            EditRejection.NOT_FOUND,
            f"The quote is not in the file.\nQuote: {edit.old}",
            edit_index=edit_index,
        )
    if error.code == TextEditErrorCode.MULTIPLE_MATCHES:
        count = (
            f"more than {MAX_LISTED_MATCHES}"
            if error.match_count > MAX_LISTED_MATCHES
            else str(error.match_count)
        )
        return EditRejected(
            EditRejection.AMBIGUOUS,
            f"The quote is in the file {count} times. Give a longer quote "
            f"that is in the file one time.\nQuote: {edit.old}",
            matches=[
                _match_context(text, start)
                for start, _ in error.match_spans[:MAX_LISTED_MATCHES]
            ],
            edit_index=edit_index,
        )
    return EditRejected(EditRejection.UNSUPPORTED, str(error), edit_index=edit_index)


def _check_edited_size(file: TextFile, text: str, edit_index: int) -> None:
    """Reject an edit that makes `file`, which holds `text` now, too large."""
    content = encode(text, file.has_byte_order_mark, file.line_ending)
    try:
        check_limits(content, text, "edited file")
    except UnsupportedContent as error:
        raise EditRejected(
            EditRejection.UNSUPPORTED, error.reason, edit_index=edit_index
        ) from error


def _edit_problem(old: str, new: str) -> str | None:
    """Why a small edit is malformed, if it is."""
    if not old:
        return "The quote is empty. Give the text to replace."
    # The file can have an embedded U+FEFF, so a quote can too.
    if not is_valid_new_text(old.replace(BYTE_ORDER_MARK, "")) or not is_valid_new_text(
        new
    ):
        return (
            "The quote or the new text has a character that a text file cannot "
            "have here: NUL, a byte order mark, or a CR with no LF after it."
        )
    return None


def _match_context(text: str, match_start: int) -> str:
    """The line where a match starts, with its number."""
    line_start = text.rfind(LF, 0, match_start) + 1
    line_end = text.find(LF, match_start)
    line = text[line_start : len(text) if line_end == -1 else line_end]
    line_number = text.count(LF, 0, match_start) + 1
    return f"line {line_number}: {line.strip()}"[:MATCH_CONTEXT_MAX_CHARS]


def _lines_key(first_line: int, shown_lines: int) -> str:
    """A count of 0 is the place before `first_line`."""
    return f"lines:{first_line}+{shown_lines}"


def _shown_line_count(text: str) -> int:
    """The lines of a range of units, without the empty lines at its end."""
    return line_count(text.rstrip(LF)) or line_count(text)


def _unit_label(
    context: str | None, first_line: int, shown_lines: int, text: str
) -> str:
    """The context (or the lines when there is none), then the first words."""
    if context is not None:
        place = context[:LABEL_CONTEXT_MAX_CHARS]
    elif shown_lines <= 1:
        place = f"Line {first_line}"
    else:
        place = f"Lines {first_line}-{first_line + shown_lines - 1}"
    # Bounded: the text can be very long.
    words = text[: 4 * LABEL_TEXT_MAX_CHARS].split()[:LABEL_MAX_WORDS]
    first_words = " ".join(words)[:LABEL_TEXT_MAX_CHARS]
    return f"{place}: {first_words}" if first_words else place


def _key_and_label(
    context: str | None, first_line: int, *, shown: str, label_text: str
) -> tuple[str, str]:
    shown_lines = _shown_line_count(shown)
    return (
        _lines_key(first_line, shown_lines),
        _unit_label(context, first_line, shown_lines, label_text),
    )
