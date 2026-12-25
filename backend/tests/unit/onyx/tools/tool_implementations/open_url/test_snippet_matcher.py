from __future__ import annotations

import json
import random
import time
import unicodedata  # used to verify NFC expansion test preconditions
from pathlib import Path

import pytest
from pydantic import BaseModel, field_validator
from rapidfuzz import utils, utils_py

from onyx.tools.tool_implementations.open_url.models import WebContent
from onyx.tools.tool_implementations.open_url.snippet_matcher import (
    find_snippet_in_content,
)
from onyx.tools.tool_implementations.web_search.utils import (
    inference_section_from_internet_page_scrape,
)

"""
We want to store tests in the json file in the following format:
{
    "categories": [
        {
            "category":  "...",
            "tests": [
                {
                    "name": "...",
                    "content": "... or ["...", "..."] where each item is a new line",
                    "snippet": "..." or ["...", "..."] where each item is a new line,
                    "expected_result": {
                        "snippet_located": true,
                        "expected_start_idx": 0,
                        "expected_end_idx": 10
                    },
                    "allow_buffer": false (Optional,  default: true)
                },
                ...
            ]
        },
        ...
    ]
}
"""

TEST_DATA_FILE_PATH = Path(__file__).parent / "data" / "test_snippet_finding_data.json"


class TestSchemaResult(BaseModel):
    """
    Expected results from the snippet matcher.
    """

    snippet_located: bool

    # Don't include if snippet_located is False
    expected_start_idx: int = -1
    expected_end_idx: int = -1


class TestSchema(BaseModel):
    """
    A test takes in some content and a snippet.

    Expected result is what we expect the output to be.
    """

    name: str
    content: str
    snippet: str

    expected_result: TestSchemaResult
    allow_buffer: bool = True

    @field_validator("content", "snippet", mode="before")
    @classmethod
    def convert_list_to_string(cls, v: str | list[str]) -> str:
        """
        We want to be able to handle strings or list of strings for content and snippet.
        The client should only see strings though, so we do some parsing here.
        """
        if isinstance(v, list):
            return "\n".join(v)
        return v


class TestCategory(BaseModel):
    """
    A category of tests.
    """

    category: str
    tests: list[TestSchema]


class TestDataFile(BaseModel):
    """
    The root structure of the test data JSON file.
    """

    categories: list[TestCategory]


def load_all_tests() -> list[tuple[str, TestSchema]]:
    """
    Loads all tests from the JSON file and returns them as a list of tuples.

    Each tuple contains (test_id, test_data) where test_id is "{category}_{name}".
    """
    with open(TEST_DATA_FILE_PATH, "r") as file:
        data = json.load(file)

    test_data = TestDataFile.model_validate(data)

    all_tests: list[tuple[str, TestSchema]] = []
    for category in test_data.categories:
        for test in category.tests:
            test_id = f"{category.category}_{test.name}"
            all_tests.append((test_id, test))

    return all_tests


_ALL_TESTS = load_all_tests()


@pytest.mark.parametrize(
    "test_data",
    [test for _, test in _ALL_TESTS],
    ids=[test_id for test_id, _ in _ALL_TESTS],
)
def test_snippet_finding(test_data: TestSchema) -> None:
    """
    Tests the snippet matching functionality.

    Each test case is defined in the JSON file and named {category}_{name}.
    """
    result = find_snippet_in_content(test_data.content, test_data.snippet)

    assert result.snippet_located == test_data.expected_result.snippet_located, (
        f"snippet_located mismatch: expected {test_data.expected_result.snippet_located}, got {result.snippet_located}"
    )

    BUFFER_SIZE = 10 if test_data.allow_buffer else 0

    assert (
        test_data.expected_result.expected_start_idx - BUFFER_SIZE
        <= result.start_idx
        <= test_data.expected_result.expected_start_idx + BUFFER_SIZE
    ), (
        f"start_idx mismatch: expected {test_data.expected_result.expected_start_idx}, got {result.start_idx}"
    )
    assert (
        test_data.expected_result.expected_end_idx - BUFFER_SIZE
        <= result.end_idx
        <= test_data.expected_result.expected_end_idx + BUFFER_SIZE
    ), (
        f"end_idx mismatch: expected {test_data.expected_result.expected_end_idx}, got {result.end_idx}"
    )


NFC_EXPANDING_CHARS = [
    ("\u0958", "Devanagari letter qa"),
    ("\u0959", "Devanagari letter khha"),
    ("\u095a", "Devanagari letter ghha"),
]


@pytest.mark.parametrize(
    "char,description",
    NFC_EXPANDING_CHARS,
)
def test_nfc_expanding_char_snippet_match(char: str, description: str) -> None:
    """Snippet matching should produce valid indices for content
    containing characters that expand under NFC normalization."""
    nfc = unicodedata.normalize("NFC", char)
    if len(nfc) <= 1:
        pytest.skip(f"{description} does not expand under NFC on this platform")

    content = f"before {char} after"
    snippet = f"{char} after"

    result = find_snippet_in_content(content, snippet)

    assert result.snippet_located, f"[{description}] Snippet should be found in content"
    assert 0 <= result.start_idx < len(content), (
        f"[{description}] start_idx {result.start_idx} out of bounds"
    )
    assert 0 <= result.end_idx < len(content), (
        f"[{description}] end_idx {result.end_idx} out of bounds"
    )
    assert result.start_idx <= result.end_idx, (
        f"[{description}] start_idx {result.start_idx} > end_idx {result.end_idx}"
    )

    matched = content[result.start_idx : result.end_idx + 1]
    matched_nfc = unicodedata.normalize("NFC", matched)
    snippet_nfc = unicodedata.normalize("NFC", snippet)
    assert snippet_nfc in matched_nfc or matched_nfc in snippet_nfc, (
        f"[{description}] Matched span '{matched}' does not overlap with expected snippet '{snippet}'"
    )


def test_long_unmatched_snippet_returns_quickly() -> None:
    """A long snippet that is not in the content must not stall the process.

    Fuzzy alignment holds the GIL, and its time grows with the square of the
    snippet length. Unbounded, this 8,000 character snippet took about 5 seconds.
    """
    rng = random.Random(0)

    def text(alphabet: str, word_count: int) -> str:
        words = [
            "".join(rng.choices(alphabet, k=rng.randint(2, 9))) for _ in range(500)
        ]
        return " ".join(rng.choice(words) for _ in range(word_count))

    content = text("abcdefghijklm", 20_000)
    snippet = text("nopqrstuvwxyz", 1_400)[:8_000]

    began = time.perf_counter()
    result = find_snippet_in_content(content, snippet)
    elapsed = time.perf_counter() - began

    assert not result.snippet_located
    assert elapsed < 2.0, f"snippet match took {elapsed:.1f}s"


def test_long_fuzzy_snippet_keeps_its_length() -> None:
    rng = random.Random(0)
    words = [
        "".join(rng.choices("abcdefghij", k=rng.randint(2, 9))) for _ in range(500)
    ]
    content = " ".join(rng.choice(words) for _ in range(30_000))
    start = 50_000
    original = content[start : start + 8_000]
    # A changed character stops the exact match, so the fuzzy match runs.
    snippet = original[:100] + "z" + original[101:]

    result = find_snippet_in_content(content, snippet)

    assert result.snippet_located
    assert abs(result.start_idx - start) <= 10
    assert abs(result.end_idx - (start + len(snippet))) <= 10


_FUZZY_SOURCE = "This is the definitive experiment result and the useful answer"
_FUZZY_SNIPPET = "This is the definitive experimental result and the useful answer"


@pytest.mark.parametrize(
    "prefix",
    [" " * 20_000, "!" * 20_000, "—" * 20_000],
    ids=["spaces", "ascii-punctuation", "unicode-punctuation"],
)
def test_fuzzy_snippet_uses_original_page_coordinates(prefix: str) -> None:
    content = prefix + _FUZZY_SOURCE
    match = find_snippet_in_content(content, _FUZZY_SNIPPET)

    assert match.snippet_located
    assert match.start_idx == len(prefix)
    assert match.end_idx == len(content) - 1
    assert content[match.start_idx : match.end_idx + 1] == _FUZZY_SOURCE


def test_inference_section_contains_fuzzy_snippet_after_large_prefix() -> None:
    content = " " * 20_000 + _FUZZY_SOURCE
    section = inference_section_from_internet_page_scrape(
        WebContent(
            title="Article", link="https://example.com/page", full_content=content
        ),
        _FUZZY_SNIPPET,
    )
    assert _FUZZY_SOURCE in section.combined_content


def test_fuzzy_snippet_end_inclusive_like_exact_match() -> None:
    exact = find_snippet_in_content(_FUZZY_SOURCE, _FUZZY_SOURCE)
    fuzzy = find_snippet_in_content(_FUZZY_SOURCE, _FUZZY_SNIPPET)
    assert exact.snippet_located and fuzzy.snippet_located
    assert exact.start_idx == fuzzy.start_idx == 0
    assert exact.end_idx == fuzzy.end_idx == len(_FUZZY_SOURCE) - 1


def test_fuzzy_snippet_offset_after_supplementary_characters() -> None:
    prefix = "\u200d!" + "𐐀" * 12 + " "
    content = prefix + _FUZZY_SOURCE
    match = find_snippet_in_content(content, _FUZZY_SNIPPET)
    assert match.snippet_located
    assert match.start_idx == len(prefix)
    assert match.end_idx == len(content) - 1


def test_fuzzy_snippet_offset_after_python_lowercase_expansion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The pure Python RapidFuzz fallback expands each capital dotted I.
    monkeypatch.setattr(utils, "default_process", utils_py.default_process)
    prefix = "İ" * 100 + "\n"
    content = prefix + _FUZZY_SOURCE
    assert len(utils.default_process(content)) == len(content) + 100
    match = find_snippet_in_content(content, _FUZZY_SNIPPET)
    assert match.snippet_located
    assert match.start_idx == len(prefix)
    assert match.end_idx == len(content) - 1


def test_fuzzy_snippet_ignores_stripped_trailing_punctuation() -> None:
    content = "!! " + _FUZZY_SOURCE + " !!!"
    match = find_snippet_in_content(content, _FUZZY_SNIPPET)
    assert match.snippet_located
    assert content[match.start_idx : match.end_idx + 1] == _FUZZY_SOURCE
