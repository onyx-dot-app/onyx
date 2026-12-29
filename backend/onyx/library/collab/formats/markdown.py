import re
from collections.abc import Callable, Sequence
from typing import ClassVar, override

from onyx.library.collab.formats.text import TextFormat
from onyx.library.collab.formats.text_units import UnitSplitter, split_lines

# The first line of a fenced code block: three or more ` or ~ after at most three
# spaces, then the info string. The info string of a ` fence has no `.
_FENCE_START = re.compile(r" {0,3}(?:(`{3,})[^`\n]*|(~{3,})[^\n]*)\n?$")
# An ATX heading: 1 to 6 `#`, then a space or the end of the line.
_HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]+|$)")
_FRONT_MATTER_START = "---"
_FRONT_MATTER_ENDS = ("---", "...")
_COMMENT_START = "<!--"
_COMMENT_END = "-->"


class MarkdownBlockSplitter(UnitSplitter):
    """The unit is the block. It is not a Markdown parser.

    A block is one of these, with the empty lines after it:
    - the front matter: a first line `---` up to the next line `---` or `...`;
    - a fenced code block, at most three spaces deep, up to its closing fence. A fence
      with no closing fence runs to the end of the text;
    - an HTML comment that starts a line, up to the line with `-->`;
    - an ATX heading line;
    - the lines up to an empty line.
    A heading that is underlined with `===` or `---` is a paragraph. A fence deeper
    than three spaces (in a nested list, a quote) is not seen: its lines are
    paragraphs, and a `#` line in it is not a heading when it is indented.
    """

    @override
    def split(self, text: str) -> list[str]:
        lines = split_lines(text)
        blocks: list[str] = []
        block_lines: list[str] = []
        # Set inside a block that ends at a marked line: True for that line.
        closes_block: Callable[[str], bool] | None = None
        # True when the next line with text starts a block.
        block_is_complete = False
        if _has_front_matter(lines):
            block_lines.append(lines.pop(0))
            closes_block = _is_front_matter_end
        for line in lines:
            if closes_block is not None:
                block_lines.append(line)
                if closes_block(line):
                    closes_block = None
                    block_is_complete = True
                continue
            if not line.strip():
                block_lines.append(line)
                block_is_complete = True
                continue
            fence = _FENCE_START.match(line)
            is_comment = line.lstrip(" ").startswith(_COMMENT_START)
            is_heading = _HEADING.match(line) is not None
            starts_block = (
                block_is_complete or is_heading or is_comment or fence is not None
            )
            if block_lines and starts_block:
                blocks.append("".join(block_lines))
                block_lines = []
            block_lines.append(line)
            block_is_complete = is_heading
            if fence is not None:
                closes_block = _fence_end_check(fence.group(1) or fence.group(2))
            elif is_comment and _COMMENT_END not in line:
                closes_block = _is_comment_end
            elif is_comment:
                block_is_complete = True
        if block_lines:
            blocks.append("".join(block_lines))
        return blocks

    @override
    def contexts(self, units: Sequence[str]) -> list[str | None]:
        """The text of the nearest heading above each block."""
        contexts: list[str | None] = []
        heading: str | None = None
        for unit in units:
            contexts.append(heading)
            # A `#` line in front matter, code or a comment does not start a unit.
            start = _HEADING.match(unit)
            if start is not None:
                heading = _without_closing_marks(unit[start.end() :]) or heading
        return contexts

    @override
    def is_enclosed(self, unit: str) -> bool:
        first_line = split_lines(unit)[0]
        return _FENCE_START.match(first_line) is not None or first_line.lstrip(
            " "
        ).startswith(_COMMENT_START)


class MarkdownFormat(TextFormat):
    """Markdown. The unit is the block, and a label names the heading above it.

    A conflict of blocks merges again by lines (see `TextFormat`), so a conflict is a
    range of lines of the blocks.
    """

    name: ClassVar[str] = "markdown"
    splitter: ClassVar[UnitSplitter] = MarkdownBlockSplitter()


def _has_front_matter(lines: Sequence[str]) -> bool:
    return (
        bool(lines)
        and lines[0].rstrip() == _FRONT_MATTER_START
        and any(_is_front_matter_end(line) for line in lines[1:])
    )


def _without_closing_marks(heading: str) -> str:
    """The text of an ATX heading. A closing run of `#` has a space before it."""
    heading = heading.strip()
    text = heading.rstrip("#")
    if text and not text[-1].isspace():
        return heading
    return text.rstrip()


def _is_front_matter_end(line: str) -> bool:
    return line.rstrip() in _FRONT_MATTER_ENDS


def _is_comment_end(line: str) -> bool:
    return _COMMENT_END in line


def _fence_end_check(fence_start: str) -> Callable[[str], bool]:
    """A closing fence has the character of the first one and is not shorter."""
    fence_end = re.compile(
        rf" {{0,3}}{re.escape(fence_start[0])}{{{len(fence_start)},}}[ \t]*\n?$"
    )
    return lambda line: fence_end.match(line) is not None
