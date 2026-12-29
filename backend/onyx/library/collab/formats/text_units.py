"""How a text format splits a text into its merge units."""

import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import override

# A line with its line break, or the last line that has none.
_LINE = re.compile(r"[^\n]*\n|[^\n]+")


def split_lines(text: str) -> list[str]:
    """Split a text into lines. Each line keeps its line break."""
    return _LINE.findall(text)


class UnitSplitter(ABC):
    """The one part of a text format that knows the structure of the text."""

    @abstractmethod
    def split(self, text: str) -> list[str]:
        """Split a text into its units. The units joined give the text.

        A unit is not empty, and it ends at the end of a line.
        """

    @abstractmethod
    def contexts(self, units: Sequence[str]) -> list[str | None]:
        """For each unit, the name of its part of the text for a label, if any."""

    def is_enclosed(self, unit: str) -> bool:  # noqa: ARG002
        """Say if the unit runs from an opening mark to a closing mark, as a code
        block does. A line of it means something different outside the unit."""
        return False


class LineSplitter(UnitSplitter):
    """The unit is the line."""

    @override
    def split(self, text: str) -> list[str]:
        return split_lines(text)

    @override
    def contexts(self, units: Sequence[str]) -> list[str | None]:
        return [None] * len(units)
