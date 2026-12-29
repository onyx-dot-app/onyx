"""Behaviour that the text formats share. `test_markdown.py` has the block units."""

import random
import re
import time

import pytest

from onyx.library.collab.formats.base import (
    CHANGE_TEXT_MAX_CHARS,
    MAX_UNIT_CHANGES,
    WHOLE_FILE_KEY,
    AppendEdit,
    ChangeKind,
    EditRejected,
    EditRejection,
    FormatConflicted,
    FormatMerged,
    InvalidContent,
    MergeResult,
    QuoteEdit,
    SmallEdit,
    UnsupportedContent,
)
from onyx.library.collab.formats.markdown import MarkdownFormat
from onyx.library.collab.formats.text import (
    LINE_COUNT_REASON,
    MAX_LISTED_MATCHES,
    WHOLE_FILE_CHANGE_LABEL,
    TextFormat,
)
from onyx.library.collab.formats.text_encoding import MAX_TEXT_BYTES, MAX_TEXT_LINES

_BOM = b"\xef\xbb\xbf"
_CONFLICT_MARKERS = (b"<<<<<<<", b"=======", b">>>>>>>")
_KEY = re.compile(r"lines:(\d+)\+(\d+)")
_LINE = re.compile(r"[^\n]*\n|[^\n]+")
_BASE = (
    b"Title line\n"
    b"\n"
    b"The fox is quick. The dog is lazy.\n"
    b"\n"
    b"Middle part.\n"
    b"\n"
    b"The end of the text.\n"
)

both_formats = pytest.mark.parametrize(
    "file_format", [TextFormat(), MarkdownFormat()], ids=["text", "markdown"]
)


def _merged(result: MergeResult) -> bytes:
    assert isinstance(result, FormatMerged)
    assert not any(marker in result.content for marker in _CONFLICT_MARKERS)
    return result.content


def _conflicted(result: MergeResult) -> FormatConflicted:
    """Check that each key addresses the lines of `newest` in the rebased copy."""
    assert isinstance(result, FormatConflicted)
    assert result.rebased is not None
    rebased_lines = _LINE.findall(result.rebased.decode().replace("\r\n", "\n"))
    for conflict in result.conflicts:
        key = _KEY.fullmatch(conflict.key)
        assert key is not None
        first_line, line_count = int(key.group(1)), int(key.group(2))
        addressed = "".join(rebased_lines[first_line - 1 :][:line_count])
        newest = conflict.newest or ""
        if newest.endswith("…"):
            # The model clipped a long text.
            assert addressed.startswith(newest.removesuffix("…"))
        else:
            assert addressed.rstrip("\n") == newest.rstrip("\n")
        assert len({conflict.base, conflict.newest, conflict.yours}) == 3
    return result


@both_formats
def test_edits_of_different_lines_merge(file_format: TextFormat) -> None:
    newest = _BASE.replace(b"Title line", b"New title").replace(b"Middle", b"Central")
    yours = _BASE.replace(b"The end", b"The very end").replace(b"fox", b"cat")
    expected = newest.replace(b"The end", b"The very end").replace(b"fox", b"cat")
    assert _merged(file_format.merge(_BASE, newest, yours)) == expected
    # The same change on both sides is one change.
    assert _merged(file_format.merge(_BASE, yours, yours)) == yours
    assert _merged(file_format.merge(_BASE, expected, yours)) == expected


# Each case merged to a wrong text, or is one step from a case that did. A text format
# must give a conflict: (base, newest, yours).
_MUST_CONFLICT = {
    "one line, two sentences": (
        "The fox is quick. The dog is lazy.\n",
        "The cat is quick. The dog is lazy.\n",
        "The fox is quick. The dog is asleep.\n",
    ),
    "a new row moves the rows, the other side edits them": (
        "Alice owns the API. Status is green.\nBob owns the API. Status is green.\n",
        "Carol owns the API. Status is green.\nAlice owns the API. Status is green.\n",
        "Alice owns the API. Status is amber.\nBob owns the API. Status is black.\n",
    ),
    "swap of two rows and an edit of one": (
        "- Alice owns the API. Status: green.\n- Bob owns the API. Status: green.\n"
        "- Dan owns the UI. Status: green.\n",
        "- Bob owns the API. Status: green.\n- Alice owns the API. Status: green.\n"
        "- Dan owns the UI. Status: green.\n",
        "- Alice owns the API. Status: RED.\n- Bob owns the API. Status: green.\n"
        "- Dan owns the UI. Status: green.\n",
    ),
    "rows that are equal in count by accident (the chimera)": (
        "Alice owns the API. Status is green.\nBob owns the UI. Status is red.\n",
        "Carol owns the DB. Status is green.\nAlice owns the API. Status is green.\n",
        "Alice owns the API. Status is amber.\nBob owns the UI. Status is black.\n",
    ),
    "insert and delete against two edits": (
        "Alice owns the API. Status is green.\nBob owns the UI today. Status is red.\n",
        "Carol owns the API. Status is green.\nAlice owns the API today. Status is green.\n",
        "Alice owns the API. Status is amber.\nBob owns the UI. Status is black.\n",
    ),
    "both sides add a line at one place": ("x\n", "a\nN1\n", "x\nY1\n"),
    "both sides add a section at one place": (
        "Intro text.\n",
        "Intro text!\n## Risks\n- Rate limits\n",
        "Intro text.\n## Risks\n- Token expiry\n",
    ),
    "both sides add an owner at one place": (
        "# Plan\n\nWe ship in Q3.\n",
        "# Plan\n\nWe ship in Q4.\nOwner: Ana.\n",
        "# Plan\n\nWe ship in Q3.\nOwner: Ben.\n",
    ),
    "both sides add a setting at one place": (
        "retries = 3\n",
        "retries = 5\ntimeout = 30\n",
        "retries = 3\ntimeout = 60\n",
    ),
    "a fence with no end, replaced on both sides": (
        "See the table below for it.\n```\nstep one\nstep two\n# Heading\n",
        "See the list below for it.\nNote A\nstep one\nstep two\n# Heading\n",
        "See the table below for it.\nNote B\nstep one\nstep two\n# Heading\n",
    ),
    "a change of both sides removes the sentence boundary": (
        "A is on. B is off.\n",
        "C is on and B is off.\n",
        "A is on and B is up.\n",
    ),
    "soft-wrapped negation": (
        "The migration is reversible and the server must\nrestart after the update.\n",
        "The migration is reversible and the server must not\nrestart after the update.\n",
        "The migration is reversible and the server must\nshut down after the update.\n",
    ),
    "soft-wrapped negation of a recommendation": (
        "We recommend that customers do\nenable the legacy sync option.\n",
        "We recommend that customers do not\nenable the legacy sync option.\n",
        "We recommend that customers do\ndisable the legacy sync option.\n",
    ),
    "abbreviation": (
        "The limit is approx. 5 GB per user.\n",
        "The minimum is approx. 5 GB per user.\n",
        "The limit is approx. 50 GB per user.\n",
    ),
    "decimal number": (
        "Revenue grew to 3.5 million in Q3.\n",
        "Revenue fell to 3.5 million in Q3.\n",
        "Revenue grew to 4.5 million in Q3.\n",
    ),
    "title of a person": (
        "Dr. Smith approved the plan.\n",
        "Dr. Jones approved the plan.\n",
        "Dr. Smith rejected the plan.\n",
    ),
    "numbered item": (
        "1. Do not delete the old files.\n",
        "2. Do not delete the old files.\n",
        "1. Do delete the old files.\n",
    ),
    "link text and link target": (
        "See [the guide](https://a.example/guide) now.\n",
        "See [the manual](https://a.example/guide) now.\n",
        "See [the guide](https://b.example/manual) now.\n",
    ),
    "adjacent settings": ("x = 1\ny = 2\n", "x = 10\ny = 2\n", "x = 1\ny = 20\n"),
    "adjacent lines of code": (
        "for i in range(10):\n    total += i\n",
        "for i in range(1, 10):\n    total += i\n",
        "for i in range(10):\n    total *= i\n",
    ),
    "front matter": (
        "---\ntitle: Plan\ndraft: true\n---\n\nBody.\n",
        "---\ntitle: Plan B\ndraft: true\n---\n\nBody.\n",
        "---\ntitle: Plan\ndraft: false\n---\n\nBody.\n",
    ),
    "table rows swapped and a cell edited": (
        "| Name | State |\n|---|---|\n| Alice | open |\n| Bob | open |\n",
        "| Name | State |\n|---|---|\n| Bob | open |\n| Alice | open |\n",
        "| Name | State |\n|---|---|\n| Alice | closed |\n| Bob | open |\n",
    ),
    "fenced Python, adjacent lines": (
        "```py\ndef f(a):\n    x = load(a)\n    return x\n```\n",
        "```py\ndef f(a, b):\n    x = load(a)\n    return x\n```\n",
        "```py\ndef f(a):\n    x = load(b)\n    return x\n```\n",
    ),
    "fenced shell, adjacent lines": (
        "```sh\ncp -r src dst\nrm -rf src\n```\n",
        "```sh\ncp -r src backup\nrm -rf src\n```\n",
        "```sh\ncp -r src dst\nrm -rf dst\n```\n",
    ),
    "configuration line with a comment": (
        "max_connections = 100  # Do not raise. See OPS-12\n",
        "max_connections = 300  # Do not raise. See OPS-12\n",
        "max_connections = 100  # Do not raise. See OPS-99\n",
    ),
    "one side deletes the line that the other side changes": (
        "keep\nThe fox is quick.\nkeep too\n",
        "keep\nkeep too\n",
        "keep\nThe cat is quick.\nkeep too\n",
    ),
}


@both_formats
@pytest.mark.parametrize("case", _MUST_CONFLICT.values(), ids=_MUST_CONFLICT.keys())
def test_changes_of_one_line_or_of_adjacent_lines_conflict(
    file_format: TextFormat, case: tuple[str, str, str]
) -> None:
    base, newest, yours = (text.encode() for text in case)
    result = _conflicted(file_format.merge(base, newest, yours))
    assert result.reason is None
    # The rebased copy has each change of `newest`: it merges over `newest` with
    # no conflict, from the old base and from `newest` as the new base.
    assert result.rebased is not None
    assert _merged(file_format.merge(base, newest, result.rebased)) == result.rebased
    assert _merged(file_format.merge(newest, newest, result.rebased)) == result.rebased
    assert isinstance(file_format.merge(base, yours, newest), FormatConflicted)


@both_formats
def test_conflict_names_the_lines_and_rebased_converges(
    file_format: TextFormat,
) -> None:
    newest = _BASE.replace(b"fox", b"cat").replace(b"Middle", b"Central")
    yours = _BASE.replace(b"fox", b"wolf").replace(b"The end", b"The very end")
    result = _conflicted(file_format.merge(_BASE, newest, yours))

    [conflict] = result.conflicts
    assert result.total == 1
    assert conflict.key == "lines:3+1"
    assert conflict.label == "Line 3: The cat is quick. The dog is lazy."
    assert conflict.base == "The fox is quick. The dog is lazy.\n"
    assert conflict.newest == "The cat is quick. The dog is lazy.\n"
    assert conflict.yours == "The wolf is quick. The dog is lazy.\n"
    # Each change of both sides that does not conflict, and `newest` in the conflict.
    assert result.rebased == newest.replace(b"The end", b"The very end")
    # A writer that submits the rebased copy as it is removes no text of `newest`.
    assert _merged(file_format.merge(newest, newest, result.rebased)) == result.rebased

    # The writer makes its change again on the rebased copy. `newest` is the new base.
    resolved = result.rebased.replace(b"cat", b"cat and the wolf")
    assert _merged(file_format.merge(newest, newest, resolved)) == resolved
    later_newest = newest.replace(b"Title line", b"New title")
    assert _merged(
        file_format.merge(newest, later_newest, resolved)
    ) == resolved.replace(b"Title line", b"New title")


def test_conflict_where_newest_deleted_the_line_addresses_a_place() -> None:
    base = b"one\ntwo\nthree\n"
    result = _conflicted(TextFormat().merge(base, b"one\nthree\n", b"one\n2\nthree\n"))
    [conflict] = result.conflicts
    assert (conflict.key, conflict.label) == ("lines:2+0", "Line 2: 2")
    assert (conflict.base, conflict.newest, conflict.yours) == ("two\n", None, "2\n")
    assert result.rebased == b"one\nthree\n"

    # `yours` deleted the line: the rebased copy has the line of `newest`.
    mirror = _conflicted(TextFormat().merge(base, b"one\n2\nthree\n", b"one\nthree\n"))
    [conflict] = mirror.conflicts
    assert (conflict.key, conflict.label) == ("lines:2+1", "Line 2: 2")
    assert (conflict.base, conflict.newest, conflict.yours) == ("two\n", "2\n", None)
    assert mirror.rebased == b"one\n2\nthree\n"


@both_formats
@pytest.mark.parametrize(
    ("base", "newest", "yours", "expected"),
    [
        # `yours` differs from base only in its encoding: no change.
        (b"a\nb\n", b"A\nb\n", _BOM + b"a\r\nb\r\n", b"A\nb\n"),
        # The byte order mark and the style of `newest`, also for a change of `yours`.
        (b"a\n\nb\n", _BOM + b"A\r\n\r\nb\r\n", b"a\n\nB\n", _BOM + b"A\r\n\r\nB\r\n"),
        (_BOM + b"a\r\n\r\nb\r\n", b"A\n\nb\n", _BOM + b"a\r\n\r\nB\r\n", b"A\n\nB\n"),
        # The style of most line breaks of `newest`. LF wins a tie.
        (b"a\n\nb\nc\n", b"A\r\n\r\nb\r\nc\n", b"a\n\nb\nC\n", b"A\r\n\r\nb\r\nC\r\n"),
        (b"a\n\nb\nc\n", b"A\r\n\r\nb\nc\n", b"a\n\nb\nC\n", b"A\n\nb\nC\n"),
        # `newest` has no line break: the style of `yours`.
        (b"a\r\n\r\nb", b"", b"a\r\n\r\nb\r\nc\r\n", None),
    ],
)
def test_encoding_of_a_merge(
    file_format: TextFormat,
    base: bytes,
    newest: bytes,
    yours: bytes,
    expected: bytes | None,
) -> None:
    result = file_format.merge(base, newest, yours)
    if expected is None:
        assert _conflicted(result).rebased == newest
    else:
        assert _merged(result) == expected
    assert file_format.changes(b"a\nb\n", _BOM + b"a\r\nb\r\n").total == 0


@both_formats
@pytest.mark.parametrize("content", [b"a\rb\nc\n", b"a\r\r\nb\r\n", b"a\r", b"\ra\r\n"])
def test_content_with_a_lone_carriage_return_does_not_merge(
    file_format: TextFormat, content: bytes
) -> None:
    file_format.validate(content)
    result = file_format.merge(b"x\n", content, b"y\n")
    assert isinstance(result, FormatConflicted)
    assert [conflict.key for conflict in result.conflicts] == [WHOLE_FILE_KEY]
    assert result.reason is not None and "line endings" in result.reason
    with pytest.raises(UnsupportedContent):
        file_format.apply_edits(content, [QuoteEdit(old="a", new="b")])
    # One side did not change: the result is the other side, byte for byte.
    assert _merged(file_format.merge(b"x\n", content, b"x\n")) == content
    assert file_format.changes(b"x\n", content).total == 1


@both_formats
@pytest.mark.parametrize("content", [b"caf\xe9\n", b"\xff\xfeh\x00i\x00", b"a\x00b\n"])
def test_content_that_is_not_text_is_invalid(
    file_format: TextFormat, content: bytes
) -> None:
    with pytest.raises(InvalidContent):
        file_format.validate(content)
    with pytest.raises(InvalidContent):
        file_format.merge(b"base\n", content, b"yours\n")
    with pytest.raises(InvalidContent):
        file_format.changes(b"old\n", content)
    with pytest.raises(InvalidContent):
        file_format.apply_edits(content, [QuoteEdit(old="a", new="b")])


@both_formats
@pytest.mark.parametrize(
    "too_large",
    [b"x" * (MAX_TEXT_BYTES + 1), b"x\n" * (MAX_TEXT_LINES + 1)],
    ids=["bytes", "lines"],
)
def test_content_over_a_limit_is_valid_but_does_not_merge(
    file_format: TextFormat, too_large: bytes
) -> None:
    file_format.validate(too_large)
    result = file_format.merge(b"base\n", too_large, b"yours\n")
    assert isinstance(result, FormatConflicted)
    assert [conflict.key for conflict in result.conflicts] == [WHOLE_FILE_KEY]
    assert result.reason is not None and result.rebased is None
    with pytest.raises(UnsupportedContent):
        file_format.apply_edits(too_large, [QuoteEdit(old="x", new="y")])
    assert file_format.changes(b"x\n", too_large).total == 1


@both_formats
@pytest.mark.parametrize("added_lines", [5, 6], ids=["at the limit", "over the limit"])
def test_merge_result_over_a_limit_is_a_conflict(
    file_format: TextFormat, added_lines: int
) -> None:
    base = b"x\n\n" * ((MAX_TEXT_LINES - 10) // 2)
    newest = b"first\n" * 5 + base
    yours = base + b"last\n" * added_lines
    result = file_format.merge(base, newest, yours)
    if added_lines == 5:
        assert _merged(result) == newest + b"last\n" * 5
        return
    assert isinstance(result, FormatConflicted)
    assert [conflict.key for conflict in result.conflicts] == [WHOLE_FILE_KEY]
    assert result.reason is not None and "merged file" in result.reason


@both_formats
@pytest.mark.parametrize(
    "large",
    [b"x" * (MAX_TEXT_BYTES + 1), b"x\n" * (MAX_TEXT_LINES + 1)],
    ids=["bytes", "lines"],
)
def test_changes_of_a_file_over_the_limits_are_one_whole_file_change(
    file_format: TextFormat, large: bytes
) -> None:
    for old, new in ((b"small\n", large), (large, b"small\n"), (large, large + b"y")):
        result = file_format.changes(old, new)
        assert result.total == 1
        [change] = result.changes
        assert (change.kind, change.key) == (ChangeKind.CHANGED, WHOLE_FILE_KEY)
        assert change.label == WHOLE_FILE_CHANGE_LABEL
        assert (change.before, change.after) == (None, None)
    assert file_format.changes(large, large).total == 0


@both_formats
def test_the_same_insert_next_to_a_change_of_the_other_side_is_not_doubled(
    file_format: TextFormat,
) -> None:
    # The reviewed case: `m` once, in a conflict that holds the lines of `newest`.
    base = b"a\n\nold\n\nz\n"
    newest = b"a\n\nnew\n\nm\n\nz\n"
    yours = b"a\n\nold\n\nm\n\nz\n"
    result = _conflicted(file_format.merge(base, newest, yours))
    assert result.rebased == newest
    # Both sides add the same paragraph between the same paragraphs.
    assert _merged(file_format.merge(b"a\n\nz\n", yours, yours)) == yours
    more = yours.replace(b"a\n", b"A\n")
    assert _merged(file_format.merge(b"a\n\nold\n\nz\n", yours, more)) == more


def test_changes_are_in_document_order_with_kind_key_and_label() -> None:
    old = b"one\ntwo\nthree\nfour\nfive\nsix\n"
    new = b"zero\none\n2\n3\nfour\nsix\n"
    changes = TextFormat().changes(old, new)
    assert changes.total == 3
    assert [change.model_dump(mode="json") for change in changes.changes] == [
        {
            "kind": "added",
            "key": "lines:1+1",
            "anchor": None,
            "label": "Line 1: zero",
            "before": None,
            "after": "zero\n",
        },
        {
            "kind": "changed",
            "key": "lines:3+2",
            "anchor": None,
            "label": "Lines 3-4: 2 3",
            "before": "two\nthree\n",
            "after": "2\n3\n",
        },
        # A removed line has its lines in the old content, and its place in the new one.
        {
            "kind": "removed",
            "key": "lines:5+1",
            "anchor": "lines:6+0",
            "label": "Line 5: five",
            "before": "five\n",
            "after": None,
        },
    ]


def test_changes_are_capped_and_long_text_is_clipped() -> None:
    old = "".join(f"line {index}\nkeep {index}\n" for index in range(300)).encode()
    new = old.replace(b"line 0\n", b"line 0 " + b"x" * 5000 + b"\n").replace(
        b"line", b"LINE"
    )
    changes = TextFormat().changes(old, new)
    assert changes.total > MAX_UNIT_CHANGES == len(changes.changes)
    assert changes.changes[0].kind == ChangeKind.CHANGED
    after = changes.changes[0].after
    assert after is not None and len(after) == CHANGE_TEXT_MAX_CHARS


@both_formats
@pytest.mark.parametrize(
    ("content", "edits", "expected"),
    [
        # In order: the second quote is in the text that the first edit made.
        (
            _BASE,
            [QuoteEdit(old="fox", new="cat"), QuoteEdit(old="The cat", new="A cat")],
            _BASE.replace(b"The fox", b"A cat"),
        ),
        # The byte order mark and the line endings of the file stay. A line break of
        # a quote or of a new text can be LF or CRLF.
        (
            _BOM + b"a\r\nb\r\nc\r\n",
            [QuoteEdit(old="a\nb", new="A\r\nx\nB")],
            _BOM + b"A\r\nx\r\nB\r\nc\r\n",
        ),
        # An empty new text for a whole line removes the line break too.
        (b"a\nb\nc\n", [QuoteEdit(old="b", new="")], b"a\nc\n"),
        (b"a b\nc\n", [QuoteEdit(old="b", new="")], b"a \nc\n"),
        # No edits: the same bytes, also for a file with two styles.
        (b"a\r\nb\nc\n", [], b"a\r\nb\nc\n"),
        # An append starts on a new line, in the file's line ending style.
        (b"a\nb", [AppendEdit(text="c\n")], b"a\nb\nc\n"),
        (b"a\r\n", [AppendEdit(text="\nb\r\nc")], b"a\r\n\r\nb\r\nc"),
        (b"", [AppendEdit(text="a")], b"a"),
        # In order with quote edits.
        (
            b"a\n",
            [AppendEdit(text="b\n"), QuoteEdit(old="b", new="B")],
            b"a\nB\n",
        ),
    ],
)
def test_apply_edits(
    file_format: TextFormat, content: bytes, edits: list[SmallEdit], expected: bytes
) -> None:
    assert file_format.apply_edits(content, edits) == expected


@both_formats
@pytest.mark.parametrize(
    ("second_edit", "code", "message", "matches"),
    [
        (
            QuoteEdit(old="wolf", new="cat"),
            EditRejection.NOT_FOUND,
            "not in the file",
            [],
        ),
        # The first edit removed the text of this quote.
        (QuoteEdit(old="Title line", new="x"), EditRejection.NOT_FOUND, "not in", []),
        (
            QuoteEdit(old="The", new="A"),
            EditRejection.AMBIGUOUS,
            "3 times",
            [
                "line 3: The fox is quick. The dog is lazy.",
                "line 3: The fox is quick. The dog is lazy.",
                "line 7: The end of the text.",
            ],
        ),
        # Two places that overlap are two places.
        (
            QuoteEdit(old="\n\n", new="\n"),
            EditRejection.AMBIGUOUS,
            "3 times",
            [
                "line 1: New title",
                "line 3: The fox is quick. The dog is lazy.",
                "line 5: Middle part.",
            ],
        ),
        (QuoteEdit(old="", new="x"), EditRejection.INVALID, "quote is empty", []),
        (AppendEdit(text=" \n"), EditRejection.INVALID, "text to add is empty", []),
        (AppendEdit(text="a\x00b"), EditRejection.INVALID, "NUL", []),
        (
            QuoteEdit(old="fox", new="fox"),
            EditRejection.INVALID,
            "same as the quote",
            [],
        ),
        (QuoteEdit(old="fox", new="a\x00b"), EditRejection.INVALID, "NUL", []),
        (QuoteEdit(old="fox", new="a\rb"), EditRejection.INVALID, "CR with no LF", []),
        (QuoteEdit(old="x\ry", new="b"), EditRejection.INVALID, "CR with no LF", []),
        (
            QuoteEdit(old="fox", new="x\n" * MAX_TEXT_LINES),
            EditRejection.UNSUPPORTED,
            "edited file has more than",
            [],
        ),
    ],
)
def test_apply_edits_rejects_the_call_when_one_edit_fails(
    file_format: TextFormat,
    second_edit: SmallEdit,
    code: EditRejection,
    message: str,
    matches: list[str],
) -> None:
    with pytest.raises(EditRejected) as rejected:
        file_format.apply_edits(
            _BASE, [QuoteEdit(old="Title line", new="New title"), second_edit]
        )
    assert rejected.value.code == code
    assert message in rejected.value.message
    assert rejected.value.matches == matches
    assert rejected.value.edit_index == 1


def test_a_quote_can_have_a_byte_order_mark_that_the_file_has() -> None:
    content = "a\ufeffb\n".encode()
    edited = TextFormat().apply_edits(content, [QuoteEdit(old="a\ufeffb", new="ab")])
    assert edited == b"ab\n"
    with pytest.raises(EditRejected) as rejected:
        TextFormat().apply_edits(content, [QuoteEdit(old="b", new="\ufeffc")])
    assert rejected.value.code == EditRejection.INVALID


def test_apply_edits_counts_each_place_of_an_overlap_and_limits_the_list() -> None:
    with pytest.raises(EditRejected) as overlap:
        TextFormat().apply_edits(b"aaa\n", [QuoteEdit(old="aa", new="b")])
    assert overlap.value.code == EditRejection.AMBIGUOUS
    assert overlap.value.matches == ["line 1: aaa", "line 1: aaa"]

    content = b"word\n" * (MAX_LISTED_MATCHES + 5)
    with pytest.raises(EditRejected) as many:
        TextFormat().apply_edits(content, [QuoteEdit(old="word", new="x")])
    assert f"more than {MAX_LISTED_MATCHES} times" in many.value.message
    assert len(many.value.matches) == MAX_LISTED_MATCHES
    assert many.value.matches[1] == "line 2: word"


def _identity_lines(randomizer: random.Random, tag: str, count: int) -> dict[str, str]:
    """Lines with a unique id as the first word. The rest is equal on many lines."""
    bodies = ["owns the API. Status is green.", "is open. Review it.", "= 1"]
    return {f"{tag}{number}": randomizer.choice(bodies) for number in range(count)}


def _edit_insert_delete(
    randomizer: random.Random, lines: dict[str, str], tag: str
) -> dict[str, str]:
    """Change a copy of `lines` (id to body, in order). No line moves."""
    ids = list(lines)
    bodies = dict(lines)
    for step in range(randomizer.randint(1, 3)):
        operation = randomizer.choice(["edit", "edit", "insert", "delete"])
        if operation == "insert":
            new_id = f"{tag}{step}"
            ids.insert(randomizer.randint(0, len(ids)), new_id)
            bodies[new_id] = _identity_lines(randomizer, tag, 1)[f"{tag}0"]
        elif ids and operation == "delete":
            del bodies[ids.pop(randomizer.randrange(len(ids)))]
        elif ids:
            line_id = randomizer.choice(ids)
            words = bodies[line_id].split(" ")
            words[randomizer.randrange(len(words))] = f"{tag}-edit-{step}"
            bodies[line_id] = " ".join(words)
    return {line_id: bodies[line_id] for line_id in ids}


@both_formats
def test_property_a_clean_merge_keeps_each_line_with_its_change(
    file_format: TextFormat,
) -> None:
    randomizer = random.Random(20261211)
    clean_merges = 0
    for _ in range(1500):
        separator = randomizer.choice(["\n", "\n", "\n\n"])
        base = _identity_lines(randomizer, "B", randomizer.randint(2, 9))
        newest = _edit_insert_delete(randomizer, base, "N")
        yours = _edit_insert_delete(randomizer, base, "Y")

        def content(lines: dict[str, str], separator: str = separator) -> bytes:
            return "".join(
                f"{line_id} {body}{separator}" for line_id, body in lines.items()
            ).encode()

        result = file_format.merge(content(base), content(newest), content(yours))
        if not isinstance(result, FormatMerged):
            if result.reason is None:
                _conflicted(result)
            continue
        clean_merges += 1
        merged_lines = [
            (line_id, body)
            for line_id, _, body in (
                line.partition(" ")
                for line in result.content.decode().split("\n")
                if line
            )
        ]
        merged = dict(merged_lines)
        # Each id is there one time, so no line has a copy.
        assert len(merged) == len(merged_lines)
        expected: dict[str, str] = {}
        for line_id in {**base, **newest, **yours}:
            in_newest, in_yours = newest.get(line_id), yours.get(line_id)
            # A clean merge has no line that the two sides changed differently.
            assert base.get(line_id) in (in_newest, in_yours) or in_newest == in_yours
            body = in_yours if in_newest == base.get(line_id) else in_newest
            if body is not None:
                expected[line_id] = body
        # Each line has the change of its own id, and no line is lost or comes back.
        assert merged == expected
        # The lines of base that stay are in the order of base.
        assert [line_id for line_id in merged if line_id in base] == [
            line_id for line_id in base if line_id in merged
        ]
    assert clean_merges > 300


def _one_word_changed_on_each_line(
    lines: list[list[str]], word_at: int, word: str
) -> bytes:
    return "".join(
        " ".join([*words[:word_at], word, *words[word_at + 1 :]]) + "\n"
        for words in lines
    ).encode()


@both_formats
@pytest.mark.parametrize("shape", ["each line changed on both sides", "one long line"])
def test_slow_shapes_end_in_time(file_format: TextFormat, shape: str) -> None:
    randomizer = random.Random(2)
    if shape == "one long line":
        words = [f"w{randomizer.randrange(3000)}" for _ in range(330_000)]
        lines = [words]
    else:
        lines = [
            [randomizer.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(52)]
            for _ in range(19_900)
        ]
    base = "".join(" ".join(words) + "\n" for words in lines).encode()
    assert 1_800_000 < len(base) <= MAX_TEXT_BYTES
    newest = _one_word_changed_on_each_line(lines, 3, "N")
    yours = _one_word_changed_on_each_line(lines, 40, "Y")

    started = time.monotonic()
    result = file_format.merge(base, newest, yours)
    elapsed = time.monotonic() - started

    assert _conflicted(result).rebased == newest
    assert elapsed < 3


# (base, newest, yours, the writer's text in the conflict). In each, the diff
# reads a changed line of `yours` as a line removed at one place and a line
# added at the next, with only blank lines between the two places. One of the
# two places conflicts with `newest`. The other one alone gives a wrong copy.
_NEAR_A_CONFLICT = {
    # Alone: `alpha changed` in the place of `beta`, with `alpha` of `newest`.
    "a changed line twice (simulation seed 441)": (
        "alpha\n\nbeta\n\ngamma\n",
        "alpha\nnewest\n\nbeta\n\ngamma\n",
        "first\n\nalpha changed\n\nmine\n\ngamma\n",
        "first\n\nalpha changed\n\nmine\n",
    ),
    # Alone: `three changed` in the place of `two`, with `three` of `newest`.
    "a changed line twice at the end": (
        "one\n\ntwo\n\nthree\n",
        "one\n\ntwo\n\nthree\n\n",
        "one\n\nthree changed\n\n",
        "three changed\n\n",
    ),
    # Alone: `two` twice.
    "a line twice": (
        "zero\n\none\n\ntwo\n",
        "zero\n\none\n\ntwo\n\nfour\n",
        "zero\n\ntwo\n\nthree\n",
        "two\n\nthree\n",
    ),
    # Alone: no `30`, which nobody removed.
    "a line lost": (
        "29\n\n30\n\n31\n\n32\n",
        "29 changed\n\n30\n\n31\n\n32\n",
        "30\n\n\n31\n\n32\n",
        "30\n\n",
    ),
}


@both_formats
@pytest.mark.parametrize("case", _NEAR_A_CONFLICT.values(), ids=_NEAR_A_CONFLICT.keys())
def test_a_change_with_no_sure_line_before_a_conflict_joins_the_conflict(
    file_format: TextFormat, case: tuple[str, str, str, str]
) -> None:
    base, newest, yours = (text.encode() for text in case[:3])

    result = file_format.merge(base, newest, yours)

    assert isinstance(result, FormatConflicted)
    assert result.reason is None
    # The copy has no part of the change, and the conflict has all of it.
    assert result.rebased == newest
    [conflict] = result.conflicts
    assert conflict.yours == case[3]


@pytest.mark.parametrize(
    "case",
    [
        # The blank line between the two changes is one time in `yours` and
        # two times in `base`.
        ("\n\nbeta\n", "\n\n", "mine\n\n"),
        # It is one time in `base` and two times in `yours`.
        ("gamma\n\nbeta\n", "\nbeta\n", "\ngamma\n\n"),
    ],
    ids=["one time in yours only", "one time in base only"],
)
def test_a_line_is_sure_only_when_base_and_yours_have_it_one_time(
    case: tuple[str, str, str],
) -> None:
    base, newest, yours = (text.encode() for text in case)
    result = TextFormat().merge(base, newest, yours)
    assert isinstance(result, FormatConflicted)
    assert result.rebased == newest


def test_two_conflicts_with_no_other_change_between_stay_two() -> None:
    base = b"alpha\n\nbeta\n\nsure\n\nomega\n"
    result = TextFormat().merge(
        base,
        base.replace(b"alpha", b"alpha of newest").replace(b"beta", b"beta of newest"),
        # The change of `omega` is far: it joins nothing.
        b"mine 1\n\nmine 2\n\nsure\n\nmine 3\n",
    )
    assert isinstance(result, FormatConflicted)
    assert [conflict.key for conflict in result.conflicts] == ["lines:1+1", "lines:3+1"]
    assert result.rebased == b"alpha of newest\n\nbeta of newest\n\nsure\n\nmine 3\n"


def test_changes_near_each_other_and_far_from_a_conflict_merge() -> None:
    base = b"alpha\n\n\n\ngamma\n\nsure\n\nomega\n"
    result = TextFormat().merge(
        base,
        # A new line between the blank lines, and a change of `omega`.
        b"alpha\n\nbeta of newest\n\n\ngamma\n\nsure\n\nomega of newest\n",
        base.replace(b"alpha", b"mine 1")
        .replace(b"gamma", b"mine 2")
        .replace(b"omega", b"mine 3"),
    )
    # One conflict, at `omega`. The three changes before `sure` have only
    # blank lines between them, and they are in the copy.
    assert isinstance(result, FormatConflicted)
    assert [conflict.key for conflict in result.conflicts] == ["lines:10+1"]
    assert result.rebased == (
        b"mine 1\n\nbeta of newest\n\n\nmine 2\n\nsure\n\nomega of newest\n"
    )


def test_a_change_after_a_sure_line_does_not_join_a_conflict() -> None:
    base = b"alpha\n\nbeta\n\ngamma\n\ndelta\n"
    newest = base.replace(b"alpha", b"alpha of newest")
    yours = base.replace(b"alpha", b"alpha of yours").replace(b"gamma", b"mine")

    result = TextFormat().merge(base, newest, yours)

    # `beta` is one time in each file: the diff cannot match it to a wrong place.
    assert isinstance(result, FormatConflicted)
    assert result.rebased == newest.replace(b"gamma", b"mine")
    [conflict] = result.conflicts
    assert conflict.yours == "alpha of yours\n"


# The limit of the text merge: a line that one writer changed and the other
# writer deleted or changed, next to a deleted or repeated line, can be kept,
# lost or doubled. The diff can read such an edit in two ways, and the two
# texts of the line are not equal, so no count sees it. These tests hold
# the result of today, so that a change of the diff shows here.
def test_limit_a_delete_of_yours_is_lost_when_newest_changed_the_line() -> None:
    # `newest` deleted `alpha` and changed `beta`; `yours` deleted `beta`. The
    # diff reads `newest` as `alpha` changed and `beta` deleted, so the two
    # sides agree on the delete.
    result = TextFormat().merge(
        b"alpha\n\nbeta\n\ngamma\n",
        b"beta changed\n\n\ngamma\n",
        b"alpha\n\n\ngamma\n",
    )
    assert isinstance(result, FormatMerged)
    assert result.content == b"beta changed\n\n\ngamma\n"


def test_limit_a_line_that_newest_deleted_is_kept_when_yours_changed_it() -> None:
    # `newest` deleted `three`; `yours` changed it, added `- item` before it
    # and deleted `four`. The diff reads `yours` as `three` deleted and a new
    # line added after `- item` (simulation seed 318).
    result = TextFormat().merge(
        b"two\nthree\n- item\nfour\n",
        b"two\n- item\nfour\n",
        b"two\n- item\nthree changed\n- item\n",
    )
    assert isinstance(result, FormatMerged)
    assert result.content == b"two\n- item\nthree changed\n- item\n"


_COUNTS_NOT_TRUSTED = {
    # `yours` swaps the two branches, and the conflict holds one of them only.
    "a swap that a conflict cuts": (
        "```py\nif ready:\n    start()\nelse:\n    wait()\n```\n",
        "```py\nif not ready:\n    start()\nelse:\n    wait()\n```\n",
        "```py\nif ready:\n    wait()\nelse:\n    start()\n```\n",
    ),
    # The next four have no cut move. `newest` removes a line and `yours`
    # moves it: the merge alone would bring it back.
    "a merge with a line that newest removed": (
        "beta\ngamma\ngamma\n",
        "beta\n",
        "gamma\nbeta\n",
    ),
    # `newest` moves `gamma` and `yours` adds a second one: the merge alone
    # would have one.
    "a merge that lacks a line of yours": (
        "beta\nalpha\ngamma\n",
        "gamma\nalpha\n",
        "gamma\nalpha\ngamma\n",
    ),
    # `newest` removes one `gamma` and `yours` adds one: two is the one count.
    "a merge with one side that removes a line and one that adds it": (
        "alpha\ngamma\ngamma\n",
        "gamma\nalpha\n",
        "gamma\nalpha\ngamma\ngamma\n",
    ),
    "a conflict copy with a line that newest removed": (
        "alpha\nbeta\ndelta\n",
        "delta\nbeta\n",
        "beta\n",
    ),
    "a conflict copy that lacks a line of newest": (
        "alpha\ndelta\nbeta\n",
        "delta\nalpha\n",
        "delta\nalpha\ndelta\n",
    ),
}


@both_formats
@pytest.mark.parametrize(
    "case", _COUNTS_NOT_TRUSTED.values(), ids=_COUNTS_NOT_TRUSTED.keys()
)
def test_a_merge_with_line_counts_that_the_changes_do_not_give_is_refused(
    file_format: TextFormat, case: tuple[str, str, str]
) -> None:
    base, newest, yours = (text.encode() for text in case)

    result = file_format.merge(base, newest, yours)

    assert isinstance(result, FormatConflicted)
    assert result.reason == LINE_COUNT_REASON
    assert result.rebased is None
    assert [conflict.key for conflict in result.conflicts] == [WHOLE_FILE_KEY]


def test_the_same_new_line_at_two_places_is_not_a_repeated_line() -> None:
    base = b"a\nb\nc\nd\ne\n"
    result = TextFormat().merge(base, b"a\n---\nb\nc\nd\ne\n", b"a\nb\nc\nd\n---\ne\n")
    assert isinstance(result, FormatMerged)
    assert result.content == b"a\n---\nb\nc\nd\n---\ne\n"
