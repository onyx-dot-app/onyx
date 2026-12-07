from __future__ import annotations

import pytest

from onyx.utils.text_processing import parse_bracketed_list


@pytest.mark.parametrize(
    "content, expected",
    [
        ("[zendesk, asana]", ["zendesk", "asana"]),
        ('["zendesk", "asana"]', ["zendesk", "asana"]),
        ("[zendesk]", ["zendesk"]),
        ("[]", []),
        ("Sure, here you go: [zendesk]", ["zendesk"]),
        ("first [a] then [b, c]", ["b", "c"]),
        ("[ zendesk ,  asana ]", ["zendesk", "asana"]),
        ("no list here", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_bracketed_list(content: str | None, expected: list[str] | None) -> None:
    assert parse_bracketed_list(content) == expected
