"""The first-line ONYX_METADATA block of a text file."""

import io

import pytest

from onyx.file_processing.extract_file_text import (
    _extract_onyx_metadata,
    read_text_file,
)


@pytest.mark.parametrize(
    "line, expected",
    [
        ('#ONYX_METADATA={"title": "Roadmap"}', {"title": "Roadmap"}),
        ('<!-- ONYX_METADATA={"title": "Roadmap"} -->', {"title": "Roadmap"}),
        ('<!--ONYX_METADATA={"title": "Roadmap"}-->', {"title": "Roadmap"}),
        # A "}" inside a value must not end the object.
        ('#ONYX_METADATA={"title": "Plan {2025}"}', {"title": "Plan {2025}"}),
        (
            '<!-- ONYX_METADATA={"title": "Plan {2025}"} -->',
            {"title": "Plan {2025}"},
        ),
        (
            '#ONYX_METADATA={"link": "https://x.io/{id}"}\n',
            {"link": "https://x.io/{id}"},
        ),
        ('#ONYX_METADATA={"a": {"b": 1}}', {"a": {"b": 1}}),
        # A comment-like value must not hide the hashtag form.
        (
            '#ONYX_METADATA={"title":"<!-- ONYX_METADATA={"}',
            {"title": "<!-- ONYX_METADATA={"},
        ),
        ("#ONYX_METADATA={}", {}),
    ],
)
def test_extracts_metadata(line: str, expected: dict) -> None:
    assert _extract_onyx_metadata(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "# just a heading",
        '#ONYX_METADATA={"title": "unterminated"',
        "#ONYX_METADATA=[1, 2]",
        '<!-- ONYX_METADATA={"title": "x"}',
    ],
)
def test_ignores_what_is_not_metadata(line: str) -> None:
    assert _extract_onyx_metadata(line) is None


def test_metadata_line_is_dropped_from_the_text() -> None:
    file = io.BytesIO(b'#ONYX_METADATA={"title": "Plan {2025}"}\nbody text\n')

    text, metadata = read_text_file(file, ignore_onyx_metadata=False)

    assert metadata == {"title": "Plan {2025}"}
    assert text == "body text\n"
