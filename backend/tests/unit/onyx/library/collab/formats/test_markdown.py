"""The block units and the heading labels of Markdown. `test_text.py` has the rest."""

import pytest

from onyx.library.collab.formats.base import ChangeKind, FormatConflicted, FormatMerged
from onyx.library.collab.formats.markdown import MarkdownBlockSplitter, MarkdownFormat

_DOCUMENT = (
    b"Intro text.\n"
    b"\n"
    b"# Setup #\n"
    b"Install the tool. Then start the tool\n"
    b"with the start command.\n"
    b"\n"
    b"```python\n"
    b"# not a heading\n"
    b"\n"
    b"run()\n"
    b"```\n"
    b"## Use\n"
    b"\n"
    b"- first item\n"
    b"- second item\n"
    b"- third item\n"
)


@pytest.mark.parametrize(
    ("text", "blocks", "contexts"),
    [
        (
            "intro\n# H\ntext\n## H2\n\ntext2\n\n\nlast\n",
            ["intro\n", "# H\n", "text\n", "## H2\n\n", "text2\n\n\n", "last\n"],
            [None, None, "H", "H", "H2", "H2"],
        ),
        ("\n\npara\n", ["\n\n", "para\n"], [None, None]),
        ("\n\n\n", ["\n\n\n"], [None]),
        # A closing run of `#` has a space before it.
        (
            "# C#\na\n# Setup ##\nb\n# #\nc\n",
            ["# C#\n", "a\n", "# Setup ##\n", "b\n", "# #\n", "c\n"],
            [None, "C#", "C#", "Setup", "Setup", "Setup"],
        ),
        # Not headings: no space, seven `#`, an underline.
        (
            "#hashtag\n####### seven\n\nTitle\n=====\n\npara\n",
            ["#hashtag\n####### seven\n\n", "Title\n=====\n\n", "para\n"],
            [None, None, None],
        ),
        # A fence holds empty lines and `#` lines, and ends at a fence that is not
        # shorter, of the same character, with no info string.
        (
            "p\n```py\n# no\n\n``` py\n~~~\n````\nafter\n",
            ["p\n", "```py\n# no\n\n``` py\n~~~\n````\n", "after\n"],
            [None, None, None],
        ),
        (
            "~~~\n```\n# no\n~~~\n# H\n",
            ["~~~\n```\n# no\n~~~\n", "# H\n"],
            [None, None],
        ),
        ("````\ncode\n```\n# no\n", ["````\ncode\n```\n# no\n"], [None]),
        # A fence with no end runs to the end of the text.
        (
            "intro\n```\ncode\n\n# no\n\npara\n",
            ["intro\n", "```\ncode\n\n# no\n\npara\n"],
            [None, None],
        ),
        # A fence in a list item, at most three spaces deep.
        (
            "- item\n  ```\n  code\n\n  # no\n  ```\n- item2\n",
            ["- item\n", "  ```\n  code\n\n  # no\n  ```\n", "- item2\n"],
            [None, None, None],
        ),
        # Not fences: a ` in the info string, four spaces, a tab.
        (
            "```not a fence``` text\n\n# H\n\n    ```\n\n\t```\n",
            ["```not a fence``` text\n\n", "# H\n\n", "    ```\n\n", "\t```\n"],
            [None, None, "H", "H"],
        ),
        # Front matter is only at the start, and needs its end line.
        (
            "---\ntitle: x\n# comment\n\ntags: [a]\n---\n\nBody\n\n---\n# H\n",
            [
                "---\ntitle: x\n# comment\n\ntags: [a]\n---\n\n",
                "Body\n\n",
                "---\n",
                "# H\n",
            ],
            [None, None, None, None],
        ),
        ("---\n# H\n\npara\n", ["---\n", "# H\n\n", "para\n"], [None, None, "H"]),
        (
            "<!--\n# no\n\n```\n-->\ntext\n<!-- one line -->\n# H\n",
            ["<!--\n# no\n\n```\n-->\n", "text\n", "<!-- one line -->\n", "# H\n"],
            [None, None, None, None],
        ),
        (
            "| a | b |\n|---|---|\n| 1 | 2 |\n",
            ["| a | b |\n|---|---|\n| 1 | 2 |\n"],
            [None],
        ),
        ("no line break at the end", ["no line break at the end"], [None]),
        ("", [], []),
    ],
)
def test_blocks_and_heading_contexts(
    text: str, blocks: list[str], contexts: list[str | None]
) -> None:
    splitter = MarkdownBlockSplitter()
    assert splitter.split(text) == blocks
    assert splitter.contexts(blocks) == contexts


def test_edits_of_different_lines_of_one_block_merge() -> None:
    # One list, and two blocks with no empty line between them.
    newest = _DOCUMENT.replace(b"first", b"1st").replace(b"# Setup #", b"# Set up")
    yours = _DOCUMENT.replace(b"third", b"3rd").replace(
        b"start command", b"run command"
    )
    result = MarkdownFormat().merge(_DOCUMENT, newest, yours)
    assert isinstance(result, FormatMerged)
    assert result.content == newest.replace(b"third", b"3rd").replace(
        b"start command", b"run command"
    )


def test_a_line_that_would_end_the_new_fence_of_the_other_side_is_a_conflict() -> None:
    result = MarkdownFormat().merge(
        b"```\na\nb\nc\n```\n",
        b"~~~\na\nb\nc\n~~~\n",
        b"```\na\nb\n~~~\nc\n```\n",
    )
    assert isinstance(result, FormatConflicted)
    assert result.rebased == b"~~~\na\nb\nc\n~~~\n"


def test_new_fences_that_cross_are_a_conflict() -> None:
    lines = [f"{letter}\n" for letter in "abcdefghijkl"]

    def fenced(start: int, end: int) -> bytes:
        return "".join(
            [*lines[:start], "```\n", *lines[start:end], "```\n", *lines[end:]]
        ).encode()

    base = "".join(lines).encode()
    crossed = MarkdownFormat().merge(base, fenced(1, 7), fenced(4, 10))
    assert isinstance(crossed, FormatConflicted)
    assert crossed.rebased == fenced(1, 7)
    # Fences that do not cross merge.
    apart = MarkdownFormat().merge(base, fenced(1, 4), fenced(7, 10))
    assert isinstance(apart, FormatMerged)


def test_a_conflict_beside_crossed_fences_keeps_the_newest_text() -> None:
    lines = [f"{letter}\n" for letter in "abcdefghijkl"]

    def fenced(start: int, end: int, last: str) -> bytes:
        text = [*lines[:start], "```\n", *lines[start:end], "```\n", *lines[end:-1]]
        return "".join([*text, last]).encode()

    newest = fenced(1, 7, "l of the newest\n")
    result = MarkdownFormat().merge(
        "".join(lines).encode(), newest, fenced(4, 10, "l of yours\n")
    )
    assert isinstance(result, FormatConflicted)
    assert result.rebased == newest


def test_edits_of_the_fence_and_of_a_line_in_it_merge() -> None:
    result = MarkdownFormat().merge(
        b"```\na\nb\nc\n```\n",
        b"~~~\na\nb\nc\n~~~\n",
        b"```\na\nb2\nc\n```\n",
    )
    assert isinstance(result, FormatMerged)
    assert result.content == b"~~~\na\nb2\nc\n~~~\n"


def test_conflict_is_the_lines_and_names_the_heading() -> None:
    newest = _DOCUMENT.replace(b"Then start", b"Then run").replace(b"Intro", b"Opening")
    yours = _DOCUMENT.replace(b"Install", b"Download").replace(b"third", b"3rd")
    result = MarkdownFormat().merge(_DOCUMENT, newest, yours)
    assert isinstance(result, FormatConflicted)
    [conflict] = result.conflicts
    assert conflict.key == "lines:4+1"
    assert conflict.label == "Setup: Install the tool. Then run the tool"
    assert conflict.base == "Install the tool. Then start the tool\n"
    assert conflict.newest == "Install the tool. Then run the tool\n"
    assert conflict.yours == "Download the tool. Then start the tool\n"
    assert result.rebased == newest.replace(b"third", b"3rd")


def test_changes_name_the_heading_above_the_block() -> None:
    new = b"Preface.\n\n" + _DOCUMENT.replace(
        b"```python\n# not a heading\n\nrun()\n```\n", b""
    ).replace(b"first", b"1st")
    changes = MarkdownFormat().changes(_DOCUMENT, new)
    assert [
        (change.kind, change.key, change.anchor, change.label)
        for change in changes.changes
    ] == [
        (ChangeKind.ADDED, "lines:1+1", None, "Line 1: Preface."),
        # A removed block has the lines and the heading of the old content, and the
        # place in the new content.
        (
            ChangeKind.REMOVED,
            "lines:7+5",
            "lines:9+0",
            "Setup: ```python # not a heading run() ```",
        ),
        (
            ChangeKind.CHANGED,
            "lines:11+3",
            None,
            "Use: - 1st item - second item - third",
        ),
    ]


def test_label_of_a_change_is_one_line_of_visible_text() -> None:
    old = "# Set​up ‮gnp\n\nold\ttext\n".encode()
    new = "# Set​up ‮gnp\n\nnew\ttext more\n".encode()
    (change,) = MarkdownFormat().changes(old, new).changes
    assert change.label == "Setup gnp: new text more"
    # The texts of the change are the content: nothing is removed from them.
    assert change.after == "new\ttext more\n"
