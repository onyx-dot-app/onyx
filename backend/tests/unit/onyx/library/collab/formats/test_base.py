from typing import override

import pytest
from pydantic import TypeAdapter, ValidationError

from onyx.library.collab.formats.base import (
    CHANGE_TEXT_MAX_CHARS,
    CONFLICT_TEXT_MAX_CHARS,
    MAX_CHANGES_TOTAL_CHARS,
    MAX_UNIT_CHANGES,
    MAX_UNIT_CONFLICTS,
    UNIT_KEY_MAX_CHARS,
    UNIT_LABEL_MAX_CHARS,
    WHOLE_FILE_KEY,
    CappedChanges,
    ChangeKind,
    EditRejected,
    EditRejection,
    FileFormat,
    FormatConflicted,
    FormatMerged,
    InvalidContent,
    MergeResult,
    QuoteEdit,
    SmallEdit,
    UnitChange,
    UnitConflict,
    UnsupportedContent,
    cap_changes,
    cap_conflicts,
)
from onyx.library.collab.formats.opaque import OpaqueFormat


def _change(index: int, text: str = "text") -> UnitChange:
    return UnitChange(kind=ChangeKind.REMOVED, key=f"block:{index}", before=text)


def _conflict(index: int) -> UnitConflict:
    return UnitConflict(key=f"block:{index}", base="a", newest="b", yours="c")


def test_unit_change_keeps_a_text_at_the_limit() -> None:
    at_limit = "a" * CHANGE_TEXT_MAX_CHARS
    change = UnitChange(kind=ChangeKind.CHANGED, key="block:1", before=at_limit)
    assert change.before == at_limit
    assert change.after is None


def test_unit_change_clips_its_texts() -> None:
    long_text = "b" * (CHANGE_TEXT_MAX_CHARS + 1)
    change = UnitChange(
        kind=ChangeKind.CHANGED, key="block:1", before=long_text, after=long_text
    )
    assert change.before is not None
    assert len(change.before) == CHANGE_TEXT_MAX_CHARS
    assert change.before.startswith("b" * (CHANGE_TEXT_MAX_CHARS - 1))
    assert change.before != "b" * CHANGE_TEXT_MAX_CHARS
    assert change.after == change.before


def test_unit_conflict_clips_its_texts_at_the_larger_cap() -> None:
    assert CONFLICT_TEXT_MAX_CHARS > CHANGE_TEXT_MAX_CHARS
    at_limit = "c" * CONFLICT_TEXT_MAX_CHARS
    assert UnitConflict(key="block:1", yours=at_limit).yours == at_limit

    long_text = "b" * (CONFLICT_TEXT_MAX_CHARS * 2)
    conflict = UnitConflict(
        key="block:1", base=long_text, newest=long_text, yours=long_text
    )
    texts = [conflict.base, conflict.newest, conflict.yours]
    assert [len(text or "") for text in texts] == [CONFLICT_TEXT_MAX_CHARS] * 3


def test_unit_models_limit_the_key_and_the_label() -> None:
    key_at_limit = "k" * UNIT_KEY_MAX_CHARS
    label_at_limit = "l" * UNIT_LABEL_MAX_CHARS
    UnitChange(kind=ChangeKind.ADDED, key=key_at_limit, label=label_at_limit)
    UnitConflict(key=key_at_limit, label=label_at_limit)

    with pytest.raises(ValidationError):
        UnitChange(kind=ChangeKind.ADDED, key=key_at_limit + "k")
    with pytest.raises(ValidationError):
        UnitChange(kind=ChangeKind.ADDED, key="block:1", label=label_at_limit + "l")
    with pytest.raises(ValidationError):
        UnitConflict(key=key_at_limit + "k")
    with pytest.raises(ValidationError):
        UnitConflict(key="block:1", label=label_at_limit + "l")


def test_cap_changes_under_the_limit() -> None:
    changes = [UnitChange(kind=ChangeKind.ADDED, key="block:0", after="text")]
    capped = cap_changes(changes)
    assert capped.changes == tuple(changes)
    assert capped.total == 1


def test_cap_changes_keeps_the_first_items_and_the_full_count() -> None:
    changes = [_change(index) for index in range(MAX_UNIT_CHANGES + 5)]
    capped = cap_changes(changes)
    assert capped.changes == tuple(changes[:MAX_UNIT_CHANGES])
    assert capped.total == MAX_UNIT_CHANGES + 5


def test_cap_changes_stops_when_the_text_budget_is_spent() -> None:
    full_text = "t" * CHANGE_TEXT_MAX_CHARS
    fits = MAX_CHANGES_TOTAL_CHARS // CHANGE_TEXT_MAX_CHARS
    assert fits < MAX_UNIT_CHANGES
    changes = [_change(index, full_text) for index in range(fits + 3)]

    capped = cap_changes(changes)

    assert capped.changes == tuple(changes[:fits])
    assert capped.total == fits + 3
    assert cap_changes(changes[:fits]).changes == tuple(changes[:fits])


def test_cap_conflicts_keeps_the_first_items_and_the_full_count() -> None:
    conflicts = [_conflict(index) for index in range(MAX_UNIT_CONFLICTS + 4)]
    capped = cap_conflicts(conflicts, rebased=b"rebased", reason="why")
    assert capped.conflicts == tuple(conflicts[:MAX_UNIT_CONFLICTS])
    assert capped.total == MAX_UNIT_CONFLICTS + 4
    assert capped.rebased == b"rebased"
    assert capped.reason == "why"


def test_conflicted_is_incomplete_when_the_cap_or_the_clip_left_text_out() -> None:
    assert not cap_conflicts([_conflict(0)]).incomplete
    over_the_cap = [_conflict(index) for index in range(MAX_UNIT_CONFLICTS + 1)]
    assert cap_conflicts(over_the_cap).incomplete
    full = "x" * CONFLICT_TEXT_MAX_CHARS
    assert not cap_conflicts([UnitConflict(key="lines:1+1", yours=full)]).incomplete
    for side in ("base", "newest", "yours"):
        clipped = UnitConflict.model_validate({"key": "lines:1+1", side: full + "x"})
        assert cap_conflicts([clipped]).incomplete


def test_models_are_deeply_immutable() -> None:
    change = _change(0)
    with pytest.raises(ValidationError):
        change.key = "block:1"  # ty: ignore[invalid-assignment]
    assert isinstance(cap_changes([change]).changes, tuple)
    assert isinstance(cap_conflicts([_conflict(0)]).conflicts, tuple)
    # A list from a caller is copied to a tuple.
    assert isinstance(
        CappedChanges.model_validate({"changes": [change], "total": 1}).changes, tuple
    )


def test_small_edit_parses_a_quote_edit_from_a_dict() -> None:
    adapter: TypeAdapter[SmallEdit] = TypeAdapter(SmallEdit)
    edit = adapter.validate_python({"kind": "quote", "old": "teh", "new": "the"})
    assert edit == QuoteEdit(old="teh", new="the")
    assert edit.kind == "quote"


@pytest.mark.parametrize(
    "payload",
    [
        {"kind": "cell", "old": "a", "new": "b"},
        {"kind": "quote", "cell": "A1", "value": 1},
        {"kind": "quote", "old": "a"},
    ],
)
def test_small_edit_rejects_a_bad_payload(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(SmallEdit).validate_python(payload)


def test_edit_rejected_defaults() -> None:
    error = EditRejected(EditRejection.NOT_FOUND, "No such text.")
    assert str(error) == "No such text."
    assert error.matches == []
    assert error.edit_index is None


def test_default_merge_gives_one_whole_file_conflict() -> None:
    result = OpaqueFormat().merge(b"base", b"newest", b"yours")
    assert result == FormatConflicted(
        conflicts=(
            UnitConflict(key="file", label=None, base=None, newest=None, yours=None),
        ),
        total=1,
        rebased=None,
        reason=None,
    )
    # The web depends on this value.
    assert WHOLE_FILE_KEY == "file"


def test_default_apply_edits_is_rejected_as_unsupported() -> None:
    with pytest.raises(EditRejected) as rejected:
        OpaqueFormat().apply_edits(b"content", [QuoteEdit(old="a", new="b")])
    assert rejected.value.code is EditRejection.UNSUPPORTED
    assert rejected.value.message
    assert rejected.value.matches == []


def test_default_changes_is_empty() -> None:
    capped = OpaqueFormat().changes(b"old", b"new")
    assert capped.changes == ()
    assert capped.total == 0


def test_default_validate_accepts_each_content() -> None:
    OpaqueFormat().validate(b"")
    OpaqueFormat().validate(b"\x00\xff")


def test_opaque_format_attributes() -> None:
    assert OpaqueFormat.name == "opaque"
    assert OpaqueFormat.mergeable is False


class _RecordingFormat(FileFormat):
    """Counts the calls of the hook and returns or raises what the test sets."""

    name = "recording"
    mergeable = True

    def __init__(self, outcome: MergeResult | Exception) -> None:
        self._outcome = outcome
        self.hook_calls = 0

    @override
    def _merge_changed(self, base: bytes, newest: bytes, yours: bytes) -> MergeResult:
        self.hook_calls += 1
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome


@pytest.mark.parametrize(
    ("base", "newest", "yours", "expected"),
    [
        # Both sides made the same change.
        (b"base", b"same", b"same", b"same"),
        # The writer changed nothing: keep the newest.
        (b"base", b"newest", b"base", b"newest"),
        # No other writer saved: keep the writer's content.
        (b"base", b"base", b"yours", b"yours"),
        (b"base", b"base", b"base", b"base"),
    ],
)
def test_merge_decides_trivial_cases_without_the_format(
    base: bytes, newest: bytes, yours: bytes, expected: bytes
) -> None:
    file_format = _RecordingFormat(InvalidContent("the hook must not run"))
    assert file_format.merge(base, newest, yours) == FormatMerged(content=expected)
    assert file_format.hook_calls == 0


def test_merge_decides_trivial_cases_for_a_format_that_cannot_merge() -> None:
    assert OpaqueFormat().merge(b"base", b"base", b"yours") == FormatMerged(
        content=b"yours"
    )


def test_merge_returns_the_result_of_the_hook() -> None:
    merged = FormatMerged(content=b"merged")
    file_format = _RecordingFormat(merged)
    assert file_format.merge(b"base", b"newest", b"yours") is merged
    assert file_format.hook_calls == 1


def test_merge_keeps_rebased_content_of_the_hook() -> None:
    conflicted = cap_conflicts([_conflict(2)], rebased=b"rebased")
    result = _RecordingFormat(conflicted).merge(b"base", b"newest", b"yours")
    assert isinstance(result, FormatConflicted)
    assert result.rebased == b"rebased"
    assert result.reason is None


def test_merge_turns_unsupported_content_into_a_whole_file_conflict() -> None:
    file_format = _RecordingFormat(UnsupportedContent("The workbook has a chart."))
    result = file_format.merge(b"base", b"newest", b"yours")
    assert result == FormatConflicted(
        conflicts=(UnitConflict(key=WHOLE_FILE_KEY),),
        total=1,
        rebased=None,
        reason="The workbook has a chart.",
    )


def test_merge_lets_invalid_content_propagate() -> None:
    file_format = _RecordingFormat(InvalidContent("Not a zip file."))
    with pytest.raises(InvalidContent) as invalid:
        file_format.merge(b"base", b"newest", b"yours")
    assert invalid.value.reason == "Not a zip file."


@pytest.mark.parametrize(
    ("label", "cleaned"),
    [
        ("Plan!B7", "Plan!B7"),
        # Zero-width non-joiner and joiner are spelling: Persian, Hindi, emoji.
        ("می‌خواهم", "می‌خواهم"),
        ("क्‍ष", "क्‍ष"),
        ("👨‍👩‍👧‍👦 naïve café 日本語", "👨‍👩‍👧‍👦 naïve café 日本語"),
        ("two\nlines\tand\ra tab", "two lines and a tab"),
        ("first second third", "first second third"),
        ("bell\x07 and escape\x1b[31m and C1\x9b", "bell and escape[31m and C1"),
        # An override or an isolate changes the order in which a text shows.
        ("invoice‮gnp.exe‬ ⁦x⁩؜", "invoicegnp.exe x"),
        ("zero​width⁠﻿᠎", "zerowidth"),
        ("tag\U000e0041\U000e007f note￹a￺b￻", "tag noteab"),
    ],
)
def test_label_is_one_line_of_visible_text(label: str, cleaned: str) -> None:
    change = UnitChange(kind=ChangeKind.CHANGED, key="k", label=label)
    assert change.label == cleaned
    assert UnitConflict(key="k", label=label).label == cleaned
    # The length limit is for the cleaned label.
    padded = label + "​" * UNIT_LABEL_MAX_CHARS
    assert UnitChange(kind=ChangeKind.CHANGED, key="k", label=padded).label == cleaned


def test_key_keeps_a_joiner_and_refuses_a_hidden_character() -> None:
    for key in ("sheet:می‌خواهم", "sheet:क्‍ष", "sheet:👨‍👩‍👧"):
        assert UnitChange(kind=ChangeKind.CHANGED, key=key).key == key
    # A key is an address: to remove a character can make it a different address.
    for key in ("a\nb", "a\x00b", "a‮b", "a​b", "﻿a", "a b"):
        with pytest.raises(ValidationError):
            UnitChange(kind=ChangeKind.CHANGED, key=key)
        with pytest.raises(ValidationError):
            UnitChange(kind=ChangeKind.REMOVED, key="k", anchor=key)
        with pytest.raises(ValidationError):
            UnitConflict(key=key)
