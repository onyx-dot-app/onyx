"""What changed between two versions of a skill, from what the database
stores (the SKILL.md text and each file's SHA-256), so no bundle is read."""

from collections.abc import Iterable
from itertools import groupby
from typing import Final, Literal

from pydantic import BaseModel
from rapidfuzz.distance import Indel

from onyx.skills.bundle import SKILL_MD_NAME, is_ignored_bundle_path
from onyx.skills.models import PluginFileEntry

# Unchanged lines shown around each change, as in `diff -U3`.
DIFF_CONTEXT_LINES: Final[int] = 3
# Above this many line pairs the LCS takes over ~15 ms; the diff then shows
# every old line removed and every new line added.
_MAX_LINE_PAIRS: Final[int] = 400_000_000


class DiffLine(BaseModel):
    # "skip" stands for unchanged lines left out; `number` is the next line.
    kind: Literal["context", "added", "removed", "skip"]
    text: str
    # The line in the new text, or in the old text for a removed line.
    number: int


class FileChange(BaseModel):
    path: str
    status: Literal["added", "removed", "modified"]
    # The newer size, or the older one for a removed file.
    size: int


def diff_text(old_text: str, new_text: str) -> list[DiffLine]:
    """A line diff with `DIFF_CONTEXT_LINES` of context; empty when equal.

    rapidfuzz computes the LCS in C++ with a bit-parallel algorithm: about
    0.05 ms for a typical SKILL.md, with no quadratic worst case on repeated
    lines as in difflib."""
    # Split on line breaks only: str.splitlines() also splits on U+2028 and
    # other separators, which would hide a change to one of them.
    old, new = (
        text.replace("\r\n", "\n").removesuffix("\n").split("\n")
        for text in (old_text, new_text)
    )
    if old == new:
        return []
    ops = (
        [("replace", 0, len(old), 0, len(new))]
        if len(old) * len(new) > _MAX_LINE_PAIRS
        else [
            (op.tag, op.src_start, op.src_end, op.dest_start, op.dest_end)
            for op in Indel.opcodes(old, new)
        ]
    )
    raw: list[DiffLine] = []
    for tag, old_start, old_end, new_start, new_end in ops:
        if tag == "equal":
            raw += [
                DiffLine(kind="context", text=new[i], number=i + 1)
                for i in range(new_start, new_end)
            ]
        else:
            raw += [
                DiffLine(kind="removed", text=old[i], number=i + 1)
                for i in range(old_start, old_end)
            ]
            raw += [
                DiffLine(kind="added", text=new[i], number=i + 1)
                for i in range(new_start, new_end)
            ]
    # Indel gives a replacement as a delete and an insert in either order;
    # each changed run shows its removed lines first (a stable sort).
    lines = [
        line
        for _, run in groupby(raw, key=lambda line: line.kind == "context")
        for line in sorted(run, key=lambda line: line.kind == "added")
    ]
    near = {
        j
        for i, line in enumerate(lines)
        if line.kind != "context"
        for j in range(i - DIFF_CONTEXT_LINES, i + DIFF_CONTEXT_LINES + 1)
    }
    result: list[DiffLine] = []
    for i in (i for i in range(len(lines)) if i in near):
        if i > 0 and i - 1 not in near:
            result.append(DiffLine(kind="skip", text="", number=lines[i].number))
        result.append(lines[i])
    return result


def diff_file_manifests(
    old: Iterable[PluginFileEntry], new: Iterable[PluginFileEntry]
) -> list[FileChange]:
    """The supporting files added, removed or modified, by path. SKILL.md is
    left out: `diff_text` shows its changes."""

    def by_path(entries: Iterable[PluginFileEntry]) -> dict[str, PluginFileEntry]:
        return {
            entry.path: entry
            for entry in entries
            if entry.path != SKILL_MD_NAME and not is_ignored_bundle_path(entry.path)
        }

    before, after = by_path(old), by_path(new)
    changes = [
        FileChange(path=path, status="removed", size=entry.size)
        for path, entry in before.items()
        if path not in after
    ]
    for path, entry in after.items():
        if path not in before:
            changes.append(FileChange(path=path, status="added", size=entry.size))
        elif before[path].sha256 != entry.sha256:
            changes.append(FileChange(path=path, status="modified", size=entry.size))
    return sorted(changes, key=lambda change: change.path)
