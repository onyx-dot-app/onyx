from typing import Any

import pytest

from onyx.connectors.microsoft_utils.config import configured_ru_per_minute


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (600, 600),
        ("600", 600),
        (None, None),
        (0, None),
        ("0", None),
        ("-5", None),
        ("6.5", None),
        (True, 1),
    ],
)
def test_the_stored_ru_per_minute(stored: Any, expected: int | None) -> None:
    assert configured_ru_per_minute({"ru_per_minute": stored}) == expected
