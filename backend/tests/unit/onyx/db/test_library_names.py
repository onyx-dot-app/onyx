from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.db import library_names
from onyx.db.library_names import (
    free_name,
    next_free_name,
    validate_file_rename,
    validate_item_name,
)
from onyx.db.library_types import ItemKind
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.sandbox.harness_base import (
    MAX_NAME_BYTES,
    MAX_NAME_CHARS,
)


def _next_free(
    monkeypatch: pytest.MonkeyPatch, name: str, taken: set[str], kind: ItemKind
) -> str:
    monkeypatch.setattr(library_names, "taken_names", lambda *_args: set(taken))
    monkeypatch.setattr(library_names, "name_taken", lambda *_args: None)
    return next_free_name(MagicMock(), uuid4(), name, kind=kind)


@pytest.mark.parametrize(
    ("name", "taken", "expected"),
    [
        ("a.pdf", set(), "a.pdf"),
        ("a.pdf", {"a.pdf"}, "a (2).pdf"),
        ("a.pdf", {"a.pdf", "a (2).pdf"}, "a (3).pdf"),
        ("a (2).pdf", {"a.pdf", "a (2).pdf"}, "a (3).pdf"),
        ("notes", {"notes"}, "notes (2)"),
        ("archive.tar.gz", {"archive.tar.gz"}, "archive.tar (2).gz"),
        (".env", {".env"}, ".env (2)"),
        (".env (2)", {".env", ".env (2)"}, ".env (3)"),
    ],
)
def test_next_free_file_name(
    monkeypatch: pytest.MonkeyPatch, name: str, taken: set[str], expected: str
) -> None:
    assert _next_free(monkeypatch, name, taken, ItemKind.FILE) == expected


def test_next_free_folder_name_has_no_extension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _next_free(monkeypatch, "v1.2", {"v1.2"}, ItemKind.FOLDER) == "v1.2 (2)"


def test_free_name_fits_the_limit() -> None:
    name = "x" * (MAX_NAME_CHARS - 4) + ".pdf"
    result = free_name(name, kind=ItemKind.FILE, taken={name.lower()})
    assert len(result) == MAX_NAME_CHARS
    assert result.endswith(" (2).pdf")


@pytest.mark.parametrize(
    "name",
    [
        "a." + "\U0001f600" * 63,
        "ab." + "x" * 197,
        "x" * (MAX_NAME_CHARS - 4) + ".pdf",
        "\u00e9" * 120 + ".pdf",
        "notes (999999999).md",
        "y" * MAX_NAME_CHARS,
    ],
)
def test_free_name_gives_valid_names(name: str) -> None:
    validate_item_name(name)
    taken = {name.lower()}
    for _ in range(3):
        result = free_name(name, kind=ItemKind.FILE, taken=taken)
        assert validate_item_name(result) == result
        assert len(result.encode()) <= MAX_NAME_BYTES
        assert result.lower() not in taken
        taken.add(result.lower())


def test_free_name_puts_the_number_after_a_long_extension() -> None:
    name = "a." + "\U0001f600" * 63
    assert free_name(name, kind=ItemKind.FILE, taken={name.lower()}).endswith(" (2)")


def test_validate_item_name_strips() -> None:
    assert validate_item_name("  report.pdf ") == "report.pdf"


def test_validate_item_name_normalizes_to_nfc() -> None:
    assert validate_item_name("cafe\u0301.txt") == "caf\u00e9.txt"


def test_validate_item_name_keeps_joined_emoji() -> None:
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    assert validate_item_name(f"{family}.png") == f"{family}.png"


@pytest.mark.parametrize(
    "name",
    [
        "a/b.pdf",
        "/",
        "a\x00b",
        "tab\there",
        "line\nbreak",
        "bell\x07",
        "del\x7f",
        "",
        "   ",
        "..",
        "x" * (MAX_NAME_CHARS + 1),
        "\U0001f600" * 64,
        "invoice\u202efdp.exe",
        "zero\u200bwidth",
        "line\u2028sep",
        "para\u2029sep",
        "\ufeffbom",
        "isolate\u2066x\u2069",
    ],
)
def test_validate_item_name_rejects(name: str) -> None:
    with pytest.raises(OnyxError) as raised:
        validate_item_name(name)
    assert raised.value.error_code == OnyxErrorCode.INVALID_INPUT


@pytest.mark.parametrize(
    ("new_name", "current", "expected"),
    [
        ("final.MD", "draft.md", "final.MD"),
        ("notes", "README", "notes"),
    ],
)
def test_validate_file_rename_accepts(
    new_name: str, current: str, expected: str
) -> None:
    assert validate_file_rename(new_name, current) == expected


@pytest.mark.parametrize(
    ("new_name", "current", "message"),
    [
        ("chart.jpg", "chart.png", "must end in '.png'"),
        (".csv", "README", "must have no extension"),
        (".png", "chart.png", "has no name before its extension"),
        ("a/b.png", "chart.png", "'/'"),
    ],
)
def test_validate_file_rename_rejects(
    new_name: str, current: str, message: str
) -> None:
    with pytest.raises(OnyxError) as raised:
        validate_file_rename(new_name, current)
    assert raised.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert message in raised.value.detail
