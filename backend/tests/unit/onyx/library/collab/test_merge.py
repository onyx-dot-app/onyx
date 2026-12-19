"""The three-way merge core (`onyx.library.collab.merge`)."""

import itertools
import random
import time
from collections import Counter
from collections.abc import Hashable
from itertools import pairwise

import pytest
from pydantic import ValidationError

from onyx.library.collab import merge as merge_module
from onyx.library.collab.merge import (
    Conflict,
    DiffOp,
    Region,
    Resolved,
    diff_sequences,
    merge_sequences,
)


def has_conflict[T: Hashable](regions: list[Region[T]]) -> bool:
    return any(isinstance(region, Conflict) for region in regions)


def resolved_tokens[T: Hashable](regions: list[Region[T]]) -> list[T]:
    tokens: list[T] = []
    for region in regions:
        if isinstance(region, Conflict):
            raise AssertionError("The merge has a conflict.")
        tokens.extend(region.tokens)
    return tokens


# A time limit that the code before the anchor budget and the small difflib limit
# missed by a factor of 5 or more.
_MAX_SECONDS = 5.0


@pytest.fixture(params=["difflib", "anchors"])
def _alignment_path(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if request.param == "anchors":
        monkeypatch.setattr(merge_module, "_DIFFLIB_MAX_CELLS", 0)


# A small input goes to difflib directly. This mark also runs a test with the anchor step.
both_alignment_paths = pytest.mark.usefixtures("_alignment_path")


def _t(text: str) -> list[str]:
    return text.split()


def _merge(base: str, newest: str, yours: str) -> list[Region[str]]:
    return merge_sequences(_t(base), _t(newest), _t(yours))


def _conflict(base: str, newest: str, yours: str) -> Conflict[str]:
    return Conflict(
        base=tuple(_t(base)), newest=tuple(_t(newest)), yours=tuple(_t(yours))
    )


def _resolved(text: str) -> Resolved[str]:
    return Resolved(tokens=tuple(_t(text)))


def _apply[T](old: list[T], new: list[T], ops: list[DiffOp]) -> list[T]:
    result: list[T] = []
    at = 0
    for op in ops:
        result.extend(old[at : op.old_start])
        result.extend(new[op.new_start : op.new_end])
        at = op.old_end
    result.extend(old[at:])
    return result


# --- merge_sequences: rules ---


@both_alignment_paths
@pytest.mark.parametrize(
    ("base", "newest", "yours", "expected"),
    [
        pytest.param("", "", "", "", id="all-empty"),
        pytest.param("a b c", "a b c", "a b c", "a b c", id="all-equal"),
        pytest.param("a b c", "a b c", "a X c", "a X c", id="newest-is-base"),
        pytest.param("a b c", "a X c", "a b c", "a X c", id="yours-is-base"),
        pytest.param("a b c", "a X c", "a X c", "a X c", id="same-change"),
        pytest.param("a b c", "a c", "a c", "a c", id="same-deletion"),
        pytest.param("a b", "a X b", "a X b", "a X b", id="same-insertion-once"),
        pytest.param("a b c d e", "X b c d e", "a b c d Y", "X b c d Y", id="ends"),
        pytest.param("b c d", "A b c d", "b c d E", "A b c d E", id="insert-ends"),
        pytest.param("a b c d", "b c d", "a b c", "b c", id="delete-ends"),
        pytest.param("a b c d e", "a c d e", "a b c d X e", "a c d X e", id="mixed"),
        pytest.param("a b c", "", "", "", id="both-delete-all"),
        pytest.param("", "a b", "a b", "a b", id="both-add-all"),
        pytest.param("", "a b", "", "a b", id="newest-adds-to-empty"),
        pytest.param("a b c", "a b c", "", "", id="yours-deletes-all"),
        # The alignment of the repeated tokens is ambiguous.
        pytest.param(
            "x x x m x x x",
            "x x x m x x",
            "N x x x m x x x",
            "N x x x m x x",
            id="repeats-far",
        ),
    ],
)
def test_changes_that_do_not_touch_merge(
    base: str, newest: str, yours: str, expected: str
) -> None:
    regions = _merge(base, newest, yours)
    # Resolved regions are joined, and an empty result has no region.
    assert regions == ([_resolved(expected)] if expected else [])
    assert not has_conflict(regions)
    assert resolved_tokens(regions) == _t(expected)


@both_alignment_paths
@pytest.mark.parametrize(
    ("base", "newest", "yours", "expected"),
    [
        pytest.param(
            "a b c",
            "a X c",
            "a Y c",
            [_resolved("a"), _conflict("b", "X", "Y"), _resolved("c")],
            id="one-stretch",
        ),
        pytest.param(
            "a b",
            "a X b",
            "a Y b",
            [_resolved("a"), _conflict("", "X", "Y"), _resolved("b")],
            id="insertions-at-one-position",
        ),
        pytest.param(
            "a b c d",
            "a X c d",
            "a b Y d",
            [_resolved("a"), _conflict("b c", "X c", "b Y"), _resolved("d")],
            id="changes-touch",
        ),
        pytest.param(
            "a b c",
            "a c",
            "a b X c",
            [_resolved("a"), _conflict("b", "", "b X"), _resolved("c")],
            id="insertion-next-to-deletion",
        ),
        pytest.param(
            "a b c d e",
            "a e",
            "a b X d e",
            [_resolved("a"), _conflict("b c d", "", "b X d"), _resolved("e")],
            id="deletion-spans-edit",
        ),
        pytest.param(
            "a b c", "", "a X c", [_conflict("a b c", "", "a X c")], id="delete-all"
        ),
        pytest.param("", "a", "b", [_conflict("", "a", "b")], id="empty-base"),
        # A delete in a run of equal tokens can be at each place of the run, so
        # an insert of the other side in that run is in its stretch.
        pytest.param(
            "a a a b",
            "a X a a b",
            "a a b",
            [_conflict("a a a", "a X a a", "a a"), _resolved("b")],
            id="repeats-near",
        ),
        # The reviewed case: `yours` adds `m` between repeated separators, next to
        # the change of `newest`, which also adds `m`. One `m`, or a conflict.
        pytest.param(
            "a _ old _ z",
            "a _ new _ m _ z",
            "a _ old _ m _ z",
            [
                _resolved("a _"),
                _conflict("old _", "new _ m _", "old _ m _"),
                _resolved("z"),
            ],
            id="insert-next-to-a-change-between-repeats",
        ),
        # yours touches the two changes of newest, so the three changes are one stretch.
        pytest.param(
            "a b c d e",
            "a X c Y e",
            "a b Z d e",
            [_resolved("a"), _conflict("b c d", "X c Y", "b Z d"), _resolved("e")],
            id="chain",
        ),
        pytest.param(
            "a b c d e f g",
            "A b c X e f G",
            "a b c Y e Z g",
            [
                _resolved("A b c"),
                _conflict("d", "X", "Y"),
                _resolved("e"),
                _conflict("f g", "f G", "Z g"),
            ],
            id="alternate",
        ),
        pytest.param(
            "a b c",
            "X b Y",
            "P b Q",
            [_conflict("a", "X", "P"), _resolved("b"), _conflict("c", "Y", "Q")],
            id="start-and-end",
        ),
    ],
)
def test_changes_that_touch_conflict(
    base: str, newest: str, yours: str, expected: list[Region[str]]
) -> None:
    regions = _merge(base, newest, yours)
    assert regions == expected
    assert has_conflict(regions)


def test_other_token_types() -> None:
    numbers = merge_sequences(range(1, 4), range(1, 5), range(4))
    assert resolved_tokens(numbers) == [0, 1, 2, 3, 4]
    assert "".join(resolved_tokens(merge_sequences("abcde", "Xbcde", "abcdY"))) == (
        "XbcdY"
    )


def test_regions_are_frozen() -> None:
    region = _resolved("a")
    with pytest.raises(ValidationError):
        region.tokens = ("b",)  # ty: ignore[invalid-assignment]


# --- merge_sequences: properties ---

_FRESH_TOKEN_START = 1_000_000


def _disjoint_edits(
    rng: random.Random, size: int
) -> tuple[list[int], list[int], list[int], list[int]]:
    """Return base, newest, yours and the list with the edits of the two sides.

    All tokens are different. One or more base tokens stay between two edits.
    """
    base = list(range(size))
    newest: list[int] = []
    yours: list[int] = []
    expected: list[int] = []
    fresh = _FRESH_TOKEN_START
    at = 0
    while at <= size:
        if rng.random() < 0.4:
            removed = min(rng.randint(0, 3), size - at)
            added = rng.randint(0 if removed else 1, 3)
            new_tokens = list(range(fresh, fresh + added))
            fresh += added
            old_tokens = base[at : at + removed]
            newest_edits = rng.random() < 0.5
            newest.extend(new_tokens if newest_edits else old_tokens)
            yours.extend(old_tokens if newest_edits else new_tokens)
            expected.extend(new_tokens)
            at += removed
        if at >= size:
            break
        kept = base[at : at + rng.randint(1, 4)]
        for tokens in (newest, yours, expected):
            tokens.extend(kept)
        at += len(kept)
    return base, newest, yours, expected


@both_alignment_paths
def test_property_disjoint_edits_merge_with_no_conflict() -> None:
    rng = random.Random(20261211)
    for _ in range(300):
        base, newest, yours, expected = _disjoint_edits(rng, rng.randint(0, 60))
        regions = merge_sequences(base, newest, yours)
        assert not has_conflict(regions), (base, newest, yours)
        assert resolved_tokens(regions) == expected, (base, newest, yours)


def _random_tokens(rng: random.Random, alphabet: str) -> list[str]:
    return [rng.choice(alphabet) for _ in range(rng.randint(0, 25))]


def _random_edit(rng: random.Random, tokens: list[str], alphabet: str) -> list[str]:
    result = list(tokens)
    for _ in range(rng.randint(0, 4)):
        start = rng.randint(0, len(result))
        end = min(len(result), start + rng.randint(0, 3))
        result[start:end] = [rng.choice(alphabet) for _ in range(rng.randint(0, 3))]
    return result


@both_alignment_paths
@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        pytest.param("a _ b _ c", "a _ b _ m _ c", (3, 3, 3, 5), id="insert"),
        pytest.param("a _ b _ m _ c", "a _ b _ c", (3, 5, 3, 3), id="delete"),
        pytest.param("x x x", "x x x x x", (0, 0, 0, 2), id="insert-in-a-run"),
        pytest.param("x x x x x", "x x x", (0, 2, 0, 0), id="delete-in-a-run"),
    ],
)
def test_an_insert_or_a_delete_is_at_its_leftmost_place(
    old: str, new: str, expected: tuple[int, int, int, int]
) -> None:
    [op] = diff_sequences(_t(old), _t(new))
    assert (op.old_start, op.old_end, op.new_start, op.new_end) == expected
    assert _apply(_t(old), _t(new), [op]) == _t(new)


def test_an_insert_that_moves_left_to_the_change_before_it_joins_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(merge_module, "_DIFFLIB_MAX_CELLS", 0)
    # With no difflib, the anchors b and c give a replace of `a` and an insert
    # of `_ m` before c. The insert moves left over the `_` and touches the replace.
    old, new = _t("a _ b _ c"), _t("X _ b _ m _ c")
    ops = diff_sequences(old, new)
    assert _apply(old, new, ops) == new
    for before, after in itertools.pairwise(ops):
        assert before.old_end < after.old_start


@both_alignment_paths
def test_property_the_same_insertion_on_both_sides_is_in_the_merge_once() -> None:
    rng = random.Random(20261212)
    for _ in range(400):
        # Many repeated neighbours: `_` stands for an empty line between blocks.
        base = [rng.choice(["_", "_", "a", "b"]) for _ in range(rng.randrange(0, 30))]
        at = rng.randrange(0, len(base) + 1)
        run = [rng.choice(["_", "m", "a"]) for _ in range(rng.randrange(1, 4))]
        both = [*base[:at], *run, *base[at:]]
        assert merge_sequences(base, both, both) == (
            [Resolved(tokens=tuple(both))] if both else []
        )
        # One side has the insertion, and the other side has it and an edit far away.
        far = [*both, "far"] if at <= len(base) // 2 else ["far", *both]
        regions = merge_sequences(base, both, far)
        if not has_conflict(regions):
            assert resolved_tokens(regions) == far


@pytest.mark.parametrize("alphabet", ["ab", "abcdefghijklmnopqrstuvwxyz"])
def test_property_identities_and_valid_diffs(alphabet: str) -> None:
    rng = random.Random(7)
    for _ in range(500):
        base = _random_tokens(rng, alphabet)
        changed = _random_edit(rng, base, alphabet)
        assert resolved_tokens(merge_sequences(base, changed, base)) == changed
        assert resolved_tokens(merge_sequences(base, base, changed)) == changed
        assert resolved_tokens(merge_sequences(base, changed, changed)) == changed

        ops = diff_sequences(base, changed)
        assert _apply(base, changed, ops) == changed
        for op in ops:
            assert base[op.old_start : op.old_end] != changed[op.new_start : op.new_end]
            assert (op.old_start == op.old_end) == (op.tag == "insert")
            assert (op.new_start == op.new_end) == (op.tag == "delete")
        for before, after in pairwise(ops):
            assert before.old_end < after.old_start
            assert before.new_end < after.new_start


def _marker_edit(rng: random.Random, tokens: list[str], marker: str) -> list[str]:
    """Replace random stretches with tokens that occur nowhere else."""
    result = list(tokens)
    for edit in range(rng.randint(0, 4)):
        start = rng.randint(0, len(result))
        end = min(len(result), start + rng.randint(0, 3))
        result[start:end] = [f"{marker}{edit}.{n}" for n in range(rng.randint(1, 2))]
    return result


def _markers(tokens: list[str], marker: str) -> list[str]:
    return [token for token in tokens if token.startswith(marker)]


@both_alignment_paths
@pytest.mark.parametrize("alphabet", ["ab", "abcdef"])
def test_property_no_token_is_lost_or_brought_back(alphabet: str) -> None:
    """Repeated base tokens make the alignment ambiguous. Each result must still keep
    each token that a side added, and must not bring back a token that a side deleted.
    """
    rng = random.Random(11)
    merges = 0
    for _ in range(3000):
        base = _random_tokens(rng, alphabet)
        newest = _marker_edit(rng, base, "N")
        yours = _marker_edit(rng, base, "Y")
        regions = merge_sequences(base, newest, yours)
        case = (base, newest, yours)

        for before, after in pairwise(regions):
            assert isinstance(before, Conflict) != isinstance(after, Conflict), case

        # The regions with the variant of one side for each conflict.
        as_newest: list[str] = []
        as_yours: list[str] = []
        mirrored: list[Region[str]] = []
        for region in regions:
            # ty keeps the token type only in the branch that excludes a class.
            if not isinstance(region, Conflict):
                as_newest.extend(region.tokens)
                as_yours.extend(region.tokens)
                mirrored.append(region)
            if not isinstance(region, Resolved):
                as_newest.extend(region.newest)
                as_yours.extend(region.yours)
                mirrored.append(
                    Conflict(base=region.base, newest=region.yours, yours=region.newest)
                )

        # Each inserted token stays, one time and in order.
        assert _markers(as_newest, "N") == _markers(newest, "N"), case
        assert _markers(as_yours, "Y") == _markers(yours, "Y"), case
        # The order of the two sides does not change the result.
        assert merge_sequences(base, yours, newest) == mirrored, case

        if not has_conflict(regions):
            merges += 1
            merged = Counter(resolved_tokens(regions))
            # The sides only delete base tokens, so the merge must not have more of a
            # base token than a side has.
            for token in alphabet:
                assert merged[token] <= min(newest.count(token), yours.count(token)), (
                    case
                )
    assert merges > 100


# --- diff_sequences ---


@both_alignment_paths
def test_diff_tags_and_ranges() -> None:
    assert diff_sequences(_t("a b c"), _t("a b c")) == []
    assert diff_sequences([], []) == []
    assert diff_sequences(_t("a b c d e f g"), _t("a X c e f Y g")) == [
        DiffOp(tag="replace", old_start=1, old_end=2, new_start=1, new_end=2),
        DiffOp(tag="delete", old_start=3, old_end=4, new_start=3, new_end=3),
        DiffOp(tag="insert", old_start=6, old_end=6, new_start=5, new_end=6),
    ]
    assert diff_sequences([], _t("a b")) == [
        DiffOp(tag="insert", old_start=0, old_end=0, new_start=0, new_end=2)
    ]
    assert diff_sequences(_t("a b"), []) == [
        DiffOp(tag="delete", old_start=0, old_end=2, new_start=0, new_end=0)
    ]


def test_block_move_is_one_delete_and_one_insert() -> None:
    old = list(range(1000))
    new = [*old[:200], *old[300:700], *old[200:300], *old[700:]]
    assert diff_sequences(old, new) == [
        DiffOp(tag="delete", old_start=200, old_end=300, new_start=200, new_end=200),
        DiffOp(tag="insert", old_start=700, old_end=700, new_start=600, new_end=700),
    ]


def test_unique_runs_that_overlap_give_a_valid_diff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(merge_module, "_DIFFLIB_MAX_CELLS", 0)
    # The run 0..7 and the run 1..8 of `old` match at different offsets in `new`.
    old = [-1, *range(10), -2]
    new = [-3, *range(8), 99, *range(1, 10), -4]
    assert diff_sequences(old, new) == [
        DiffOp(tag="replace", old_start=0, old_end=1, new_start=0, new_end=1),
        # The insert is at its leftmost place: `1..7 99` after 0, not `99 1..7` after 7.
        DiffOp(tag="insert", old_start=2, old_end=2, new_start=2, new_end=10),
        DiffOp(tag="replace", old_start=11, old_end=12, new_start=19, new_end=20),
    ]
    assert _apply(old, new, diff_sequences(old, new)) == new


def test_large_gap_with_no_anchor_is_one_replace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(merge_module, "_DIFFLIB_MAX_CELLS", 0)
    old, new = _t("k a a b b z"), _t("k b b a a a z")
    assert diff_sequences(old, new) == [
        DiffOp(tag="replace", old_start=1, old_end=5, new_start=1, new_end=6)
    ]
    assert resolved_tokens(merge_sequences(old, new, old)) == new
    assert resolved_tokens(merge_sequences(old, old, new)) == new


def test_large_gap_after_the_scan_budget_is_one_replace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(merge_module, "_DIFFLIB_MAX_CELLS", 0)
    old, new = _t("k a b c d z"), _t("k X b c Y z")
    assert len(diff_sequences(old, new)) == 2
    monkeypatch.setattr(merge_module, "_ANCHOR_SCANS_PER_TOKEN", 0)
    assert diff_sequences(old, new) == [
        DiffOp(tag="replace", old_start=1, old_end=5, new_start=1, new_end=5)
    ]


# --- large inputs ---


def test_large_input_with_few_distinct_tokens_merges() -> None:
    rng = random.Random(3)
    vocabulary = [f"w{n}" for n in range(50)]
    base = rng.choices(vocabulary, k=100_000)
    # Each list gets its edits from the end to the start, so the indexes are of `base`.
    newest = [*base]
    newest[60_000:60_050] = []
    newest[10:12] = ["w1", "w2", "w3"]
    yours = [*base]
    yours[30_000:30_001] = ["w7", "w7"]
    expected = [*base]
    expected[60_000:60_050] = []
    expected[30_000:30_001] = ["w7", "w7"]
    expected[10:12] = ["w1", "w2", "w3"]
    assert resolved_tokens(merge_sequences(base, newest, yours)) == expected


def test_rewrite_of_prose_with_space_tokens_is_fast() -> None:
    old = ["H"] + [token for n in range(1000) for token in (f"en{n}", " ")]
    new = ["H"] + [token for n in range(1000) for token in (f"fr{n}", " ")]
    start = time.perf_counter()
    ops = diff_sequences(old, new)
    assert time.perf_counter() - start < _MAX_SECONDS
    assert _apply(old, new, ops) == new
    assert resolved_tokens(merge_sequences(old, old, new)) == new
    assert has_conflict(merge_sequences(old, old[:-2], new))


def test_input_where_each_split_makes_one_token_unique_is_fast() -> None:
    old: list[str] = []
    new: list[str] = []
    for n in range(1, 8000):
        old += ["y", f"s{n + 1}", "y", f"s{n}"]
        new += ["z", f"s{n + 1}", "z", f"s{n}"]
    start = time.perf_counter()
    ops = diff_sequences(old, new)
    assert time.perf_counter() - start < _MAX_SECONDS
    assert _apply(old, new, ops) == new
