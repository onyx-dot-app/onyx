"""The file format plug-in interface for co-editing.

The submit function, the tools and the feed call only `FileFormat`. Only a format
module knows what is inside a file.
"""

import re
from abc import ABC
from collections.abc import Sequence
from enum import Enum
from typing import Annotated, ClassVar, Literal, final

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

CHANGE_TEXT_MAX_CHARS = 2000
# Larger than the change cap: a writer needs the full variants to resolve a conflict.
CONFLICT_TEXT_MAX_CHARS = 20_000
UNIT_KEY_MAX_CHARS = 200
UNIT_LABEL_MAX_CHARS = 500
MAX_UNIT_CHANGES = 200
# Budget for the `before` and `after` texts of one change list.
MAX_CHANGES_TOTAL_CHARS = 200_000
MAX_UNIT_CONFLICTS = 50
# Budget for the `yours` texts, labels and keys of one conflict list. A tool
# result holds them all (ARTIFACT_RESULT_MAX_CHARS, sandbox/models.py).
MAX_CONFLICTS_TOTAL_CHARS = 35_000
# Key of the one conflict that a format reports when it cannot name the units.
WHOLE_FILE_KEY = "file"

_CLIP_MARKER = "…"
# Characters that hide text or change the order in which it shows, so a label or a
# key can look like a different one: C0 and C1 controls, bidi embeddings, overrides
# and isolates, zero-width space, word joiner, tags, interlinear annotations.
# U+200C and U+200D stay: Persian, the Indic scripts and emoji are spelled with them.
_HIDDEN_CHARACTERS = re.compile(
    "[\x00-\x1f\x7f-\x9f\u061c\u180e\u200b\u202a-\u202e\u2060\u2066-\u2069"
    "\ufeff\ufff9-\ufffb\U000e0000-\U000e007f]"
)
_LINE_SPACES = re.compile("[\t\n\v\f\r\x85\u2028\u2029]")


def _clip_text(text: str | None, max_chars: int) -> str | None:
    if text is None or len(text) <= max_chars:
        return text
    return text[: max_chars - len(_CLIP_MARKER)] + _CLIP_MARKER


def _is_clipped(text: str | None, max_chars: int) -> bool:
    """True for a text that `_clip_text` cut. A text of `max_chars` characters that
    ends with the marker counts too: the full text is not sure."""
    return text is not None and len(text) == max_chars and text.endswith(_CLIP_MARKER)


def _clip_change_text(text: str | None) -> str | None:
    return _clip_text(text, CHANGE_TEXT_MAX_CHARS)


def _clip_conflict_text(text: str | None) -> str | None:
    return _clip_text(text, CONFLICT_TEXT_MAX_CHARS)


def _clean_label(label: object) -> object:
    """A label is one line of visible text, for each format."""
    if not isinstance(label, str):
        return label
    return _HIDDEN_CHARACTERS.sub("", _LINE_SPACES.sub(" ", label))


def _check_key(key: str) -> str:
    # A key is an address, so a character cannot be removed from it.
    if _HIDDEN_CHARACTERS.search(key) or _LINE_SPACES.search(key):
        raise ValueError("a key has a hidden character")
    return key


# The models clip a long text, so a format does not have to.
ChangeText = Annotated[str | None, AfterValidator(_clip_change_text)]
ConflictText = Annotated[str | None, AfterValidator(_clip_conflict_text)]
UnitKey = Annotated[
    str, Field(max_length=UNIT_KEY_MAX_CHARS), AfterValidator(_check_key)
]
UnitLabel = (
    Annotated[
        str, BeforeValidator(_clean_label), Field(max_length=UNIT_LABEL_MAX_CHARS)
    ]
    | None
)


class ChangeKind(str, Enum):
    ADDED = "added"
    REMOVED = "removed"
    CHANGED = "changed"


class UnitChange(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: ChangeKind
    # Format-specific address that a viewer can map to a place, for example
    # "block:12", "Sheet1!B7" or "slide:3". It addresses the unit in `new`;
    # for REMOVED, the unit in `old`.
    key: UnitKey
    # For REMOVED, when the format can give it: the place in `new` where the
    # unit was, in the key form of the format.
    anchor: UnitKey | None = None
    # Short text for a person, for example "Sheet1, cell B7".
    label: UnitLabel = None
    before: ChangeText = None
    after: ChangeText = None


class CappedChanges(BaseModel):
    model_config = ConfigDict(frozen=True)

    changes: tuple[UnitChange, ...] = Field(max_length=MAX_UNIT_CHANGES)
    # Number of changes before the cap.
    total: int


def cap_changes(changes: Sequence[UnitChange]) -> CappedChanges:
    """Keep the first changes and record the full count.

    Stops at `MAX_UNIT_CHANGES` items or `MAX_CHANGES_TOTAL_CHARS` of text.
    """
    kept: list[UnitChange] = []
    chars_left = MAX_CHANGES_TOTAL_CHARS
    for change in changes[:MAX_UNIT_CHANGES]:
        chars_left -= len(change.before or "") + len(change.after or "")
        if chars_left < 0:
            break
        kept.append(change)
    return CappedChanges(changes=tuple(kept), total=len(changes))


class UnitConflict(BaseModel):
    model_config = ConfigDict(frozen=True)

    # Addresses the unit in `FormatConflicted.rebased`, where it holds the variant
    # of `newest`, or in `yours` when `rebased` is None.
    key: UnitKey
    label: UnitLabel = None
    # The three variants of the unit. None: the unit is absent on that side,
    # or the format cannot show it as text.
    base: ConflictText = None
    newest: ConflictText = None
    yours: ConflictText = None


class FormatMerged(BaseModel):
    """Internal result: it holds bytes and is not serialized."""

    model_config = ConfigDict(frozen=True)

    content: bytes


class FormatConflicted(BaseModel):
    """Internal result: it can hold bytes and is not serialized."""

    model_config = ConfigDict(frozen=True)

    conflicts: tuple[UnitConflict, ...] = Field(
        min_length=1, max_length=MAX_UNIT_CONFLICTS
    )
    # Number of conflicts before the cap.
    total: int
    # `newest` with each change of `yours` that does not conflict. Each conflict
    # unit holds the variant of `newest`. The writer gets it as its new copy, with
    # `newest` as the base: submitted as it is, it removes no text of a different
    # writer. None: the format cannot build such a copy.
    rebased: bytes | None = None
    # Why the format refused to merge, when it did not compare units.
    reason: str | None = None

    @property
    def incomplete(self) -> bool:
        """True when `conflicts` does not give each conflict in full: the cap left
        some out, a variant text was clipped, or the list is over
        `MAX_CONFLICTS_TOTAL_CHARS`, so a result cannot show it whole. A writer
        cannot make each of its changes again from such a list."""
        shown = sum(
            len(conflict.yours or "") + len(conflict.label or conflict.key)
            for conflict in self.conflicts
        )
        if shown > MAX_CONFLICTS_TOTAL_CHARS:
            return True
        return self.total > len(self.conflicts) or any(
            _is_clipped(text, CONFLICT_TEXT_MAX_CHARS)
            for conflict in self.conflicts
            for text in (conflict.base, conflict.newest, conflict.yours)
        )


def cap_conflicts(
    conflicts: Sequence[UnitConflict],
    *,
    rebased: bytes | None = None,
    reason: str | None = None,
) -> FormatConflicted:
    """Keep the first `MAX_UNIT_CONFLICTS` conflicts and record the full count."""
    return FormatConflicted(
        conflicts=tuple(conflicts[:MAX_UNIT_CONFLICTS]),
        total=len(conflicts),
        rebased=rebased,
        reason=reason,
    )


MergeResult = FormatMerged | FormatConflicted


class QuoteEdit(BaseModel):
    """Replace the one occurrence of `old` with `new`."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["quote"] = "quote"
    old: str
    new: str


class AppendEdit(BaseModel):
    """Add `text` at the end, on a new line."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["append"] = "append"
    text: str


SmallEdit = Annotated[QuoteEdit | AppendEdit, Field(discriminator="kind")]


class _ContentError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class InvalidContent(_ContentError):
    """The bytes are not a valid file of this format."""


class UnsupportedContent(_ContentError):
    """The file is valid, but it has parts that the format cannot keep safely.

    The format does not merge or edit such a file.
    """


class EditRejection(str, Enum):
    # The content has no place that the edit addresses.
    NOT_FOUND = "not_found"
    # The edit addresses more than one place.
    AMBIGUOUS = "ambiguous"
    # The format, or this file, does not take this kind of edit.
    UNSUPPORTED = "unsupported"
    # The edit itself is malformed, for example an empty quote. It does not
    # mean `InvalidContent`.
    INVALID = "invalid"


class EditRejected(Exception):
    """A small edit cannot be applied. No edit of the call was applied."""

    def __init__(
        self,
        code: EditRejection,
        message: str,
        matches: Sequence[str] = (),
        edit_index: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        # For AMBIGUOUS: a short context string for each place that matches.
        self.matches: list[str] = list(matches)
        # Position in the list of edits of the edit that failed.
        self.edit_index = edit_index


class FileFormat(ABC):
    """One file type. All methods are pure: bytes in, bytes or models out, no I/O.
    A subclass sets `name` and `mergeable`. The defaults cannot merge, edit or list
    changes."""

    # Identifies the format and its key scheme. The change log stores it and
    # the web highlight is keyed on it.
    name: ClassVar[str]
    # True when the format can merge two sides that both changed.
    mergeable: ClassVar[bool]

    @final
    def merge(self, base: bytes, newest: bytes, yours: bytes) -> MergeResult:
        """Three-way merge of `yours` over `newest`. Both come from `base`.

        A format overrides `_merge_changed`. The cases decided here compare bytes
        only, so the caller calls `validate` first. A file with parts that the
        format cannot keep (`UnsupportedContent`) gives one conflict with key
        `WHOLE_FILE_KEY` and the reason.

        Raises `InvalidContent` for an input that the format cannot read. After
        `validate(yours)` passed, a stored version is bad.
        """
        if yours in (newest, base):
            return FormatMerged(content=newest)
        if newest == base:
            return FormatMerged(content=yours)
        try:
            return self._merge_changed(base, newest, yours)
        except UnsupportedContent as unsupported:
            return cap_conflicts(
                [UnitConflict(key=WHOLE_FILE_KEY)], reason=unsupported.reason
            )

    def _merge_changed(
        self,
        base: bytes,  # noqa: ARG002
        newest: bytes,  # noqa: ARG002
        yours: bytes,  # noqa: ARG002
    ) -> MergeResult:
        """Merge three different contents. Build a conflict with `cap_conflicts`.

        May raise `InvalidContent` or `UnsupportedContent`. The default cannot
        merge: one conflict with key `WHOLE_FILE_KEY`.
        """
        return cap_conflicts([UnitConflict(key=WHOLE_FILE_KEY)])

    def validate(self, content: bytes) -> None:  # noqa: B027
        """Raise `InvalidContent` for bytes that are not a file of this format.
        The default accepts each content."""

    def apply_edits(
        self,
        content: bytes,  # noqa: ARG002
        edits: Sequence[SmallEdit],  # noqa: ARG002
    ) -> bytes:
        """Apply the edits in order, all or nothing: raise `EditRejected` if one
        fails. Also raises `InvalidContent` or `UnsupportedContent`.
        The default rejects each call (`EditRejection.UNSUPPORTED`)."""
        raise EditRejected(
            EditRejection.UNSUPPORTED,
            f"The {self.name} format does not support small edits.",
        )

    def changes(
        self,
        old: bytes,  # noqa: ARG002
        new: bytes,  # noqa: ARG002
    ) -> CappedChanges:
        """What differs between two versions, in document order, through
        `cap_changes`. Raises only `InvalidContent`, also for a file that the
        format refuses to merge. The default gives no changes: the format cannot
        tell what differs, which does not mean that the bytes are equal."""
        return cap_changes([])
