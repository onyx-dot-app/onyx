"""Three-way merge core for Library co-editing. Pure functions, no I/O, no file types.

A diff trims the equal ends of a gap, splits the gap at runs of tokens that occur once on
each side, and gives only small gaps to difflib. A larger gap with no such run is one
change, and so is each larger gap after the scan budget is spent. A coarse change can make
a conflict wider. It cannot make a merge wrong.

Complexity: O(n log n) for n input tokens. The anchor search scans a bounded number of
tokens for each input token, and each difflib call has a constant size limit.
"""

from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Hashable, Iterable, Sequence
from difflib import SequenceMatcher
from typing import Literal

from pydantic import BaseModel, ConfigDict


class Resolved[T: Hashable](BaseModel):
    """A stretch with one merged result."""

    model_config = ConfigDict(frozen=True)

    tokens: tuple[T, ...]


class Conflict[T: Hashable](BaseModel):
    """A stretch that the two sides changed differently."""

    model_config = ConfigDict(frozen=True)

    base: tuple[T, ...]
    newest: tuple[T, ...]
    yours: tuple[T, ...]


type Region[T: Hashable] = Resolved[T] | Conflict[T]


class DiffOp(BaseModel):
    """One change: `old[old_start:old_end]` becomes `new[new_start:new_end]`."""

    model_config = ConfigDict(frozen=True)

    tag: Literal["replace", "delete", "insert"]
    old_start: int
    old_end: int
    new_start: int
    new_end: int


class _Gap(BaseModel):
    """A range of `old` and a range of `new` that are not aligned yet."""

    model_config = ConfigDict(frozen=True)

    old_start: int
    old_end: int
    new_start: int
    new_end: int


# difflib aligns a gap only when len(old) * len(new) is at most this value, because its
# time grows with the third power of the gap size on words with spaces between them.
# Measured worst case: 0.54 s for 100,000 tokens that are all in gaps of this size.
_DIFFLIB_MAX_CELLS = 1024
# Lengths of the token runs that anchor a larger gap. The first length that gives an
# anchor is used. Runs of 8 are necessary when the input has few distinct tokens. Single
# tokens find the words that a rewritten stretch keeps.
_ANCHOR_RUN_SIZES = (8, 1)
# The anchor search scans at most about this many tokens for each input token. Later
# gaps above the difflib limit are one "replace" each.
_ANCHOR_SCANS_PER_TOKEN = 20


def diff_sequences[T: Hashable](old: Sequence[T], new: Sequence[T]) -> list[DiffOp]:
    """Return the changes from `old` to `new`, in order. Two changes never touch.

    The result is a valid edit script. It is not always the smallest one.
    """
    old_tokens, new_tokens = tuple(old), tuple(new)
    scans_left = _ANCHOR_SCANS_PER_TOKEN * (len(old_tokens) + len(new_tokens))
    ops: list[DiffOp] = []
    gaps = [
        _Gap(old_start=0, old_end=len(old_tokens), new_start=0, new_end=len(new_tokens))
    ]
    while gaps:
        gap = _trim_equal_ends(old_tokens, new_tokens, gaps.pop())
        old_size = gap.old_end - gap.old_start
        new_size = gap.new_end - gap.new_start
        if old_size * new_size <= _DIFFLIB_MAX_CELLS:
            ops.extend(_difflib_ops(old_tokens, new_tokens, gap))
            continue
        matches: list[tuple[int, int]] = []
        for run_size in _ANCHOR_RUN_SIZES:
            if matches or scans_left <= 0:
                break
            scans_left -= old_size + new_size
            matches = _unique_run_matches(old_tokens, new_tokens, gap, run_size)
        if not matches:
            # No anchor, or no scans left: the gap is one change.
            ops.append(DiffOp(tag="replace", **gap.model_dump()))
            continue
        # Each stretch between two matched tokens is a smaller gap.
        old_at, new_at = gap.old_start, gap.new_start
        for old_match, new_match in [*matches, (gap.old_end, gap.new_end)]:
            if old_match > old_at or new_match > new_at:
                gaps.append(
                    _Gap(
                        old_start=old_at,
                        old_end=old_match,
                        new_start=new_at,
                        new_end=new_match,
                    )
                )
            old_at, new_at = old_match + 1, new_match + 1
    ops.sort(key=lambda op: op.old_start)
    return _leftmost_ops(old_tokens, new_tokens, ops)


def once_in_each[T: Hashable](
    base: Iterable[T], yours: Iterable[T]
) -> Callable[[T], bool]:
    """Say if a token is one time in `base` and one time in `yours`."""
    in_base, in_yours = Counter(base), Counter(yours)
    return lambda token: in_base[token] == 1 and in_yours[token] == 1


class _Stretch(BaseModel):
    """A range of `base` that a side changed, with the range of each side's ops."""

    start: int
    end: int
    newest_ops: tuple[int, int]
    yours_ops: tuple[int, int]


def merge_sequences[T: Hashable](
    base: Sequence[T],
    newest: Sequence[T],
    yours: Sequence[T],
    *,
    join_near_conflicts: bool = False,
    is_sure: Callable[[T], bool] | None = None,
) -> list[Region[T]]:
    """Merge the changes of `newest` and `yours` to `base` (diff3).

    Changes of the two sides that overlap or touch in `base` make one stretch. The stretch
    is a `Conflict` unless the two sides agree on its tokens. `Resolved` and `Conflict`
    regions alternate. Tokens that compare equal are the same token: the result can hold
    the token of a different side.

    An insert or a delete next to repeated tokens has more than one place that gives the
    same side. It takes each of those places (`_reach_ends`), so a change of the other
    side at one of them is in its stretch. If not, the two sides can add the same tokens
    at two places, and the merge holds them twice.

    `join_near_conflicts`: see `_join_near_conflicts`. `is_sure` says which tokens
    are sure, for a caller that merges a part of a larger sequence.
    """
    base_tokens, newest_tokens, yours_tokens = tuple(base), tuple(newest), tuple(yours)
    newest_ops = diff_sequences(base_tokens, newest_tokens)
    yours_ops = diff_sequences(base_tokens, yours_tokens)

    newest_ends = _reach_ends(base_tokens, newest_tokens, newest_ops)
    yours_ends = _reach_ends(base_tokens, yours_tokens, yours_ops)

    stretches: list[_Stretch] = []
    newest_at = 0
    yours_at = 0
    while newest_at < len(newest_ops) or yours_at < len(yours_ops):
        start = min(
            ops[at].old_start
            for ops, at in ((newest_ops, newest_at), (yours_ops, yours_at))
            if at < len(ops)
        )
        end = start
        newest_first, yours_first = newest_at, yours_at
        grew = True
        while grew:
            grew = False
            while (
                newest_at < len(newest_ops) and newest_ops[newest_at].old_start <= end
            ):
                end = max(end, newest_ends[newest_at])
                newest_at += 1
            while yours_at < len(yours_ops) and yours_ops[yours_at].old_start <= end:
                end = max(end, yours_ends[yours_at])
                yours_at += 1
                grew = True
        stretches.append(
            _Stretch(
                start=start,
                end=end,
                newest_ops=(newest_first, newest_at),
                yours_ops=(yours_first, yours_at),
            )
        )

    def spans(
        stretch: _Stretch,
    ) -> tuple[tuple[T, ...], tuple[T, ...], tuple[T, ...]]:
        base_span = base_tokens[stretch.start : stretch.end]
        return (
            base_span,
            _side_span(
                base_span,
                newest_tokens,
                newest_ops[slice(*stretch.newest_ops)],
                stretch.start,
                stretch.end,
            ),
            _side_span(
                base_span,
                yours_tokens,
                yours_ops[slice(*stretch.yours_ops)],
                stretch.start,
                stretch.end,
            ),
        )

    if join_near_conflicts:
        stretches = _join_near_conflicts(
            stretches, base_tokens, yours_tokens, spans, is_sure
        )

    regions: list[Region[T]] = []
    pending: list[T] = []
    base_at = 0
    for stretch in stretches:
        pending.extend(base_tokens[base_at : stretch.start])
        base_at = stretch.end
        base_span, newest_span, yours_span = spans(stretch)
        if newest_span == yours_span or yours_span == base_span:
            pending.extend(newest_span)
        elif newest_span == base_span:
            pending.extend(yours_span)
        else:
            if pending:
                regions.append(Resolved(tokens=tuple(pending)))
                pending = []
            regions.append(
                Conflict(base=base_span, newest=newest_span, yours=yours_span)
            )

    pending.extend(base_tokens[base_at:])
    if pending:
        regions.append(Resolved(tokens=tuple(pending)))
    return regions


def _join_near_conflicts[T: Hashable](
    stretches: list[_Stretch],
    base: tuple[T, ...],
    yours: tuple[T, ...],
    spans: Callable[[_Stretch], tuple[tuple[T, ...], tuple[T, ...], tuple[T, ...]]],
    is_sure: Callable[[T], bool] | None,
) -> list[_Stretch]:
    """Join each change of `yours` alone to a conflict, when no sure token is
    between them. A chain of such changes joins as a whole.

    A sure token is one time in `base` and one time in `yours`, so the diff of
    `yours` cannot match it to a wrong place. Between other tokens (blank lines,
    lines that repeat), the diff can read a changed token as one removed here
    and one added at the next place. Applied alone, the part outside the
    conflict then loses a token of `newest`, or gives the changed token twice.
    """
    is_conflict: list[bool] = []
    yours_alone: list[bool] = []
    for stretch in stretches:
        base_span, newest_span, yours_span = spans(stretch)
        yours_changed = yours_span != base_span
        newest_changed = newest_span != base_span
        is_conflict.append(
            yours_changed and newest_changed and newest_span != yours_span
        )
        yours_alone.append(yours_changed and not newest_changed)
    if not any(is_conflict) or not any(yours_alone):
        return stretches
    sure = is_sure or once_in_each(base, yours)

    def is_near(left: int, right: int) -> bool:
        # `yours` has each token between the two, also where `newest` changed.
        gap = base[stretches[left].end : stretches[right].start]
        return not any(sure(token) for token in gap)

    # Chains: neighbours that change `yours` and are near, where one of the two
    # is a change of `yours` alone. Two conflicts with nothing between stay two.
    chains: list[list[int]] = []
    for index in range(len(stretches)):
        if not (is_conflict[index] or yours_alone[index]):
            continue
        last = chains[-1][-1] if chains else None
        if (
            last is not None
            and (yours_alone[last] or yours_alone[index])
            and is_near(last, index)
        ):
            chains[-1].append(index)
        else:
            chains.append([index])

    joined: list[_Stretch] = []
    at = 0
    for chain in chains:
        if len(chain) == 1 or not any(is_conflict[index] for index in chain):
            continue
        first, last_index = stretches[chain[0]], stretches[chain[-1]]
        joined.extend(stretches[at : chain[0]])
        joined.append(
            _Stretch(
                start=first.start,
                end=last_index.end,
                newest_ops=(first.newest_ops[0], last_index.newest_ops[1]),
                yours_ops=(first.yours_ops[0], last_index.yours_ops[1]),
            )
        )
        at = chain[-1] + 1
    joined.extend(stretches[at:])
    return joined


def _trim_equal_ends[T: Hashable](
    old: tuple[T, ...], new: tuple[T, ...], gap: _Gap
) -> _Gap:
    """Return the gap without the tokens that are equal at its start and at its end."""
    old_start, old_end = gap.old_start, gap.old_end
    new_start, new_end = gap.new_start, gap.new_end
    while (
        old_start < old_end and new_start < new_end and old[old_start] == new[new_start]
    ):
        old_start += 1
        new_start += 1
    while (
        old_start < old_end
        and new_start < new_end
        and old[old_end - 1] == new[new_end - 1]
    ):
        old_end -= 1
        new_end -= 1
    return _Gap(
        old_start=old_start, old_end=old_end, new_start=new_start, new_end=new_end
    )


def _unique_run_matches[T: Hashable](
    old: tuple[T, ...], new: tuple[T, ...], gap: _Gap, run_size: int
) -> list[tuple[int, int]]:
    """Match the tokens of the runs of `run_size` tokens that occur once in each range.

    Each match is (index in `old`, index in `new`) of two equal tokens. Both indexes
    increase along the result.
    """
    # zip stops at the shortest slice, so each run has `run_size` tokens.
    old_runs = list(
        zip(
            *(old[gap.old_start + offset : gap.old_end] for offset in range(run_size)),
            strict=False,
        )
    )
    new_runs = list(
        zip(
            *(new[gap.new_start + offset : gap.new_end] for offset in range(run_size)),
            strict=False,
        )
    )
    old_counts = Counter(old_runs)
    new_counts = Counter(new_runs)
    new_index = {
        run: index
        for index, run in enumerate(new_runs, gap.new_start)
        if new_counts[run] == 1
    }
    pairs = [
        (index, new_index[run])
        for index, run in enumerate(old_runs, gap.old_start)
        if old_counts[run] == 1 and run in new_index
    ]

    matches: list[tuple[int, int]] = []
    old_at, new_at = gap.old_start, gap.new_start
    for old_run, new_run in _longest_ordered_pairs(pairs):
        for offset in range(run_size):
            # Two runs can overlap. Skip a token that an earlier run matched or passed.
            if old_run + offset >= old_at and new_run + offset >= new_at:
                matches.append((old_run + offset, new_run + offset))
                old_at, new_at = old_run + offset + 1, new_run + offset + 1
    return matches


def _longest_ordered_pairs(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Return the longest part of `pairs` where the second index also increases.

    The first index of `pairs` must increase.
    """
    # Longest increasing run of the second indexes (patience sorting).
    tail_values: list[int] = []
    tail_pairs: list[int] = []
    previous: list[int] = []
    for pair_at, (_, second) in enumerate(pairs):
        length = bisect_left(tail_values, second)
        if length == len(tail_values):
            tail_values.append(second)
            tail_pairs.append(pair_at)
        else:
            tail_values[length] = second
            tail_pairs[length] = pair_at
        previous.append(tail_pairs[length - 1] if length else -1)

    ordered: list[tuple[int, int]] = []
    pair_at = tail_pairs[-1] if tail_pairs else -1
    while pair_at != -1:
        ordered.append(pairs[pair_at])
        pair_at = previous[pair_at]
    ordered.reverse()
    return ordered


def _difflib_ops[T: Hashable](
    old: tuple[T, ...], new: tuple[T, ...], gap: _Gap
) -> list[DiffOp]:
    """Return the changes in a gap that has no equal token at its start or its end."""
    old_gap = old[gap.old_start : gap.old_end]
    new_gap = new[gap.new_start : gap.new_end]
    if not old_gap and not new_gap:
        return []
    if not old_gap or not new_gap:
        return [
            DiffOp(
                tag="delete" if old_gap else "insert",
                old_start=gap.old_start,
                old_end=gap.old_end,
                new_start=gap.new_start,
                new_end=gap.new_end,
            )
        ]
    matcher = SequenceMatcher(None, old_gap, new_gap, autojunk=False)
    return [
        DiffOp(
            tag=tag,
            old_start=gap.old_start + old_from,
            old_end=gap.old_start + old_to,
            new_start=gap.new_start + new_from,
            new_end=gap.new_start + new_to,
        )
        for tag, old_from, old_to, new_from, new_to in matcher.get_opcodes()
        if tag != "equal"
    ]


def _leftmost_ops[T: Hashable](
    old: tuple[T, ...], new: tuple[T, ...], ops: list[DiffOp]
) -> list[DiffOp]:
    """Move each insert and each delete to its leftmost equal place.

    An insert or a delete next to repeated tokens has more than one place that gives
    the same `new`. With one rule for the place, two sides that make the same change
    describe it the same way, so a merge applies it once, and a change next to a
    change of the other side touches it. Changes that touch after the move become one.
    `ops` is sorted and its changes do not touch.
    """
    moved: list[DiffOp] = []
    for op in ops:
        old_start, old_end = op.old_start, op.old_end
        new_start, new_end = op.new_start, op.new_end
        while old_start == old_end or new_start == new_end:
            is_insert = old_start == old_end
            floor = moved[-1].old_end if moved else 0
            # The tokens between two changes are equal in `old` and `new`, so the
            # token before the run of an insert or a delete is `old[old_start - 1]`.
            # The run can move left over it when it equals the last token of the run.
            while old_start > floor and old[old_start - 1] == (
                new[new_end - 1] if is_insert else old[old_end - 1]
            ):
                old_start, old_end = old_start - 1, old_end - 1
                new_start, new_end = new_start - 1, new_end - 1
            if not moved or old_start > floor:
                break
            # The change touches the change before it. Join them, then move the
            # joined change if it is still an insert or a delete.
            joined = moved.pop()
            old_start, new_start = joined.old_start, joined.new_start
        tag: Literal["replace", "delete", "insert"] = (
            "insert"
            if old_start == old_end
            else "delete"
            if new_start == new_end
            else "replace"
        )
        moved.append(
            DiffOp(
                tag=tag,
                old_start=old_start,
                old_end=old_end,
                new_start=new_start,
                new_end=new_end,
            )
        )
    return moved


def _reach_ends[T: Hashable](
    old: tuple[T, ...], new: tuple[T, ...], ops: list[DiffOp]
) -> list[int]:
    """For each change, the end in `old` of the places that it can take.

    An insert or a delete is at its leftmost place (`_leftmost_ops`). It can move right
    over each token that equals the first token of its run, up to the next change. A
    replace has one place: the result is `old_end`.
    """
    ends: list[int] = []
    for at, op in enumerate(ops):
        limit = ops[at + 1].old_start if at + 1 < len(ops) else len(old)
        end = op.old_end
        if op.old_start == op.old_end:
            # After a move over k tokens, the run starts with token k of the run
            # and then the tokens that it moved over.
            size = op.new_end - op.new_start
            while end < limit and old[end] == (
                new[op.new_start + end - op.old_end]
                if end - op.old_end < size
                else old[end - size]
            ):
                end += 1
        elif op.new_start == op.new_end:
            size = op.old_end - op.old_start
            while end < limit and old[end] == old[end - size]:
                end += 1
        ends.append(end)
    return ends


def _side_span[T: Hashable](
    base_span: tuple[T, ...],
    side: tuple[T, ...],
    ops: list[DiffOp],
    start: int,
    end: int,
) -> tuple[T, ...]:
    """Return the tokens that one side has for `base[start:end]`.

    `ops` holds each change of the side in that range. The side equals `base` in the rest.
    """
    if not ops:
        return base_span
    side_start = ops[0].new_start - (ops[0].old_start - start)
    side_end = ops[-1].new_end + (end - ops[-1].old_end)
    return side[side_start:side_end]
