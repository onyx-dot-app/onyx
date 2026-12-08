"""Three-way line merge for Library file versions.

An agent edits a copy of a file. When it submits the copy, the file can have
newer versions. `merge3` merges the agent's copy ("yours") into the current
version ("head"), with the version the agent started from as the base.

The merge works on lines. Each line keeps its line ending. A Myers diff aligns
the lines, because `difflib.SequenceMatcher` misaligns repeated lines such as
CSV rows or `},` in JSON.

Merge rules, for the base→head and base→yours edits:

1. Changes to disjoint base ranges both apply.
2. Identical changes apply once.
3. Changes to overlapping base ranges conflict.
4. An insertion strictly inside the base range that the other side changes
   conflicts.
5. An insertion at the edge of the other side's change applies.
6. Two different insertions at the same base point both apply, head first.
7. Changes that touch but do not overlap both apply. Git conflicts here.

A conflict is written with two-way git markers and no base section:
`<<<<<<< {head_label}`, head lines, `=======`, your lines,
`>>>>>>> {yours_label}`.

A missing newline at the end of a file is merged as its own flag, so two
appends to a file without a final newline both land.
"""

from bisect import bisect_left
from difflib import unified_diff as _difflib_unified_diff
from typing import Annotated, Final, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

_BOM: Final = "﻿"
_CRLF: Final = "\r\n"
_LF: Final = "\n"
# Myers work and memory grow with the square of the edit distance. Above this
# distance the differing middle becomes one change.
_MAX_EDIT_DISTANCE: Final = 2000

_HEAD_MARKER: Final = "<<<<<<< "
_SPLIT_MARKER: Final = "======="
_YOURS_MARKER: Final = ">>>>>>> "
# `has_merge_markers` looks for these line starts. Head labels look like
# `library v6`. A bare `=======` is not checked: it is also a Markdown heading.
_DETECTED_MARKER_PREFIXES: Final = (_HEAD_MARKER + "library v", _YOURS_MARKER)
_NO_NEWLINE_NOTE: Final = "\\ No newline at end of file\n"

_HEAD: Final = 0
_YOURS: Final = 1


class ConflictRegion(BaseModel):
    """One conflict in the marker text. Lines are 1-based and include the
    marker lines."""

    model_config = ConfigDict(frozen=True)

    start_line: int
    end_line: int
    # True when both sides replaced or deleted base lines in the region. False
    # when one side only inserted lines inside the other side's change.
    both_rewrote: bool


class MergeClean(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: Literal["clean"] = "clean"
    text: str


class MergeConflict(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: Literal["conflict"] = "conflict"
    text: str
    regions: list[ConflictRegion]


MergeResult = Annotated[MergeClean | MergeConflict, Field(discriminator="kind")]


class _Hunk(NamedTuple):
    """Replace base lines [start, end) with `lines`. start == end inserts."""

    start: int
    end: int
    lines: tuple[str, ...]
    side: int

    @property
    def is_insertion(self) -> bool:
        return self.start == self.end


def merge3(
    base: str,
    head: str,
    yours: str,
    *,
    head_label: str,
    yours_label: str,
) -> MergeResult:
    has_bom = head.startswith(_BOM)
    base = base.removeprefix(_BOM)
    head = head.removeprefix(_BOM)
    yours = yours.removeprefix(_BOM)

    eol = _dominant_line_ending(head, yours, base)
    base_open, head_open, yours_open = (
        _lacks_final_newline(t) for t in (base, head, yours)
    )
    ends_open = yours_open if head_open == base_open else head_open

    tokens, conflicts = _merge_lines(
        _split_lines(base, eol),
        _split_lines(head, eol),
        _split_lines(yours, eol),
        eol=eol,
        head_label=head_label,
        yours_label=yours_label,
    )
    ends_in_conflict = bool(conflicts) and conflicts[-1].end_line == len(tokens)
    if ends_open and tokens and not ends_in_conflict:
        tokens[-1] = tokens[-1].removesuffix(eol)
    text = (_BOM if has_bom else "") + "".join(tokens)
    if not conflicts:
        return MergeClean(text=text)
    return MergeConflict(text=text, regions=conflicts)


def unified_diff(a: str, b: str, a_label: str, b_label: str) -> str:
    out: list[str] = []
    for line in _difflib_unified_diff(
        _keepends(a),
        _keepends(b),
        fromfile=a_label,
        tofile=b_label,
    ):
        out.append(line)
        if not line.endswith(_LF):
            out.append(_LF + _NO_NEWLINE_NOTE)
    return "".join(out)


def has_merge_markers(text: str) -> bool:
    """True when a line starts with `<<<<<<< library v` or `>>>>>>> `, the
    marker lines `merge3` writes."""
    return any(
        line.startswith(_DETECTED_MARKER_PREFIXES)
        for line in text.removeprefix(_BOM).splitlines()
    )


def _dominant_line_ending(*texts: str) -> str:
    for text in texts:
        crlf = text.count(_CRLF)
        lf = text.count(_LF) - crlf
        if crlf or lf:
            return _CRLF if crlf > lf else _LF
    return _LF


def _keepends(text: str) -> list[str]:
    return [line + _LF for line in text.split(_LF)[:-1]] + (
        [text.rsplit(_LF, 1)[-1]] if _lacks_final_newline(text) else []
    )


def _lacks_final_newline(text: str) -> bool:
    return bool(text) and not text.endswith(_LF)


def _split_lines(text: str, eol: str) -> list[str]:
    """Lines with `eol` as each line's ending, the last line included. Only
    `\n` ends a line: `str.splitlines` also splits on characters such as form
    feed, which would change the text when the line gets an ending."""
    lines = text.split(_LF)
    if lines[-1] == "":
        lines.pop()
    return [line.removesuffix("\r") + eol for line in lines]


def _merge_lines(
    base: list[str],
    head: list[str],
    yours: list[str],
    *,
    eol: str,
    head_label: str,
    yours_label: str,
) -> tuple[list[str], list[ConflictRegion]]:
    head_hunks = _diff_hunks(base, head, _HEAD)
    yours_hunks = _diff_hunks(base, yours, _YOURS)
    hunks = head_hunks + yours_hunks

    parent = list(range(len(hunks)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    # Hunks on one side are separated by at least one unchanged line, so their
    # ends rise strictly and only nearby hunks on the other side can clash.
    yours_ends = [h.end for h in yours_hunks]
    for hi, h in enumerate(head_hunks):
        j = bisect_left(yours_ends, h.start)
        while j < len(yours_hunks) and yours_hunks[j].start <= h.end:
            if _hunks_clash(h, yours_hunks[j]):
                parent[find(len(head_hunks) + j)] = find(hi)
            j += 1

    clusters: dict[int, list[_Hunk]] = {}
    for i, hunk in enumerate(hunks):
        clusters.setdefault(find(i), []).append(hunk)
    ordered = sorted(
        clusters.values(),
        key=lambda c: (min(h.start for h in c), max(h.end for h in c), c[0].side),
    )

    tokens: list[str] = []
    # Token indexes of each conflict's first and last marker.
    conflict_spans: list[tuple[int, int, bool]] = []
    pos = 0
    for cluster in ordered:
        start = min(h.start for h in cluster)
        end = max(h.end for h in cluster)
        tokens.extend(base[pos:start])
        pos = end
        head_side = [h for h in cluster if h.side == _HEAD]
        yours_side = [h for h in cluster if h.side == _YOURS]
        head_version = _apply(base, start, end, head_side)
        yours_version = _apply(base, start, end, yours_side)
        if not yours_side or head_version == yours_version:
            tokens.extend(head_version)
            continue
        if not head_side:
            tokens.extend(yours_version)
            continue
        first = len(tokens)
        tokens.append(_HEAD_MARKER + head_label + eol)
        tokens.extend(head_version)
        tokens.append(_SPLIT_MARKER + eol)
        tokens.extend(yours_version)
        tokens.append(_YOURS_MARKER + yours_label + eol)
        both_rewrote = any(not h.is_insertion for h in head_side) and any(
            not h.is_insertion for h in yours_side
        )
        conflict_spans.append((first, len(tokens) - 1, both_rewrote))
    tokens.extend(base[pos:])

    regions = [
        ConflictRegion(start_line=first + 1, end_line=last + 1, both_rewrote=rewrote)
        for first, last, rewrote in conflict_spans
    ]
    return tokens, regions


def _hunks_clash(a: _Hunk, b: _Hunk) -> bool:
    if a.start == b.start and a.end == b.end and a.lines == b.lines:
        # Same cluster, so the identical change applies once.
        return True
    if a.is_insertion and b.is_insertion:
        return False
    if a.is_insertion:
        return b.start < a.start < b.end
    if b.is_insertion:
        return a.start < b.start < a.end
    return a.start < b.end and b.start < a.end


def _apply(base: list[str], start: int, end: int, hunks: list[_Hunk]) -> list[str]:
    out: list[str] = []
    pos = start
    for hunk in sorted(hunks, key=lambda h: h.start):
        out.extend(base[pos : hunk.start])
        out.extend(hunk.lines)
        pos = hunk.end
    out.extend(base[pos:end])
    return out


def _diff_hunks(a: list[str], b: list[str], side: int) -> list[_Hunk]:
    n, m = len(a), len(b)
    prefix = 0
    while prefix < n and prefix < m and a[prefix] == b[prefix]:
        prefix += 1
    suffix = 0
    while (
        suffix < n - prefix
        and suffix < m - prefix
        and a[n - 1 - suffix] == b[m - 1 - suffix]
    ):
        suffix += 1

    ids: dict[str, int] = {}
    a_mid = [ids.setdefault(line, len(ids)) for line in a[prefix : n - suffix]]
    b_mid = [ids.setdefault(line, len(ids)) for line in b[prefix : m - suffix]]
    matches = _myers_matches(a_mid, b_mid) or []

    hunks: list[_Hunk] = []
    prev_i = prev_j = 0
    for i, j in [*matches, (len(a_mid), len(b_mid))]:
        if i > prev_i or j > prev_j:
            hunks.append(
                _Hunk(
                    start=prefix + prev_i,
                    end=prefix + i,
                    lines=tuple(b[prefix + prev_j : prefix + j]),
                    side=side,
                )
            )
        prev_i, prev_j = i + 1, j + 1
    return hunks


def _myers_matches(a: list[int], b: list[int]) -> list[tuple[int, int]] | None:
    """Matched index pairs of a shortest edit script from `a` to `b` (Myers,
    "An O(ND) Difference Algorithm"). None when the edit distance is above
    `_MAX_EDIT_DISTANCE`."""
    n, m = len(a), len(b)
    max_d = min(n + m, _MAX_EDIT_DISTANCE)
    offset = max_d + 1
    v = [0] * (2 * max_d + 3)
    # trace[d][(k + d) // 2] is the furthest x on diagonal k after d edits.
    trace: list[list[int]] = []
    for d in range(max_d + 1):
        for k in range(-d, d + 1, 2):
            if k == -d or (k != d and v[offset + k - 1] < v[offset + k + 1]):
                x = v[offset + k + 1]
            else:
                x = v[offset + k - 1] + 1
            y = x - k
            while x < n and y < m and a[x] == b[y]:
                x += 1
                y += 1
            v[offset + k] = x
            if x >= n and y >= m:
                trace.append(v[offset - d : offset + d + 1 : 2])
                return _myers_backtrack(trace, n, m)
        trace.append(v[offset - d : offset + d + 1 : 2])
    return None


def _myers_backtrack(trace: list[list[int]], n: int, m: int) -> list[tuple[int, int]]:
    matches: list[tuple[int, int]] = []
    x, y = n, m
    for d in range(len(trace) - 1, 0, -1):
        prev = trace[d - 1]
        k = x - y
        down = k == -d or (
            k != d and prev[(k - 1 + d - 1) // 2] < prev[(k + 1 + d - 1) // 2]
        )
        prev_k = k + 1 if down else k - 1
        prev_x = prev[(prev_k + d - 1) // 2]
        prev_y = prev_x - prev_k
        while x > prev_x and y > prev_y:
            x -= 1
            y -= 1
            matches.append((x, y))
        x, y = prev_x, prev_y
    while x > 0 and y > 0:
        x -= 1
        y -= 1
        matches.append((x, y))
    matches.reverse()
    return matches
