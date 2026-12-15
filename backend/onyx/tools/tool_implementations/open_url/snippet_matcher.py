import unicodedata

from pydantic import BaseModel
from rapidfuzz import fuzz, utils

from onyx.utils.text_processing import is_zero_width_char, normalize_char


class SnippetMatchResult(BaseModel):
    snippet_located: bool

    start_idx: int = -1
    end_idx: int = -1


NegativeSnippetMatchResult = SnippetMatchResult(snippet_located=False)

MAX_FUZZY_SNIPPET_CHARS = 256


def find_snippet_in_content(content: str, snippet: str) -> SnippetMatchResult:
    """
    Finds where the snippet is located in the content.

    Strategy:
    1. Normalize the snippet & attempt to find it in the content
    2. Perform a token based fuzzy search for the snippet in the content

    Notes:
     - If there are multiple matches of snippet, we choose the first normalised occurrence
    """
    if not snippet or not content:
        return NegativeSnippetMatchResult

    result = _normalize_and_match(content, snippet)
    if result.snippet_located:
        return result

    result = _token_based_match(content, snippet)
    if result.snippet_located:
        return result

    return NegativeSnippetMatchResult


def _normalize_and_match(content: str, snippet: str) -> SnippetMatchResult:
    """
    Normalizes the snippet & content, then performs a direct string match.
    """
    normalized_content, content_map = _normalize_text_with_mapping(content)
    normalized_snippet, url_snippet_map = _normalize_text_with_mapping(snippet)

    if not normalized_content or not normalized_snippet:
        return NegativeSnippetMatchResult

    pos = normalized_content.find(normalized_snippet)
    if pos != -1:
        original_start = content_map[pos]

        if url_snippet_map:
            first_snippet_orig_pos = url_snippet_map[0]
            if first_snippet_orig_pos > 0:
                original_start = max(original_start - first_snippet_orig_pos, 0)

        match_end_norm = pos + len(normalized_snippet)
        if match_end_norm >= len(content_map):
            original_end = len(content) - 1
        else:
            # Match is in the middle - end at character before next normalized char
            original_end = content_map[match_end_norm] - 1

        if url_snippet_map:
            last_snippet_orig_pos = url_snippet_map[-1]
            trailing_stripped = len(snippet) - last_snippet_orig_pos - 1
            if trailing_stripped > 0:
                original_end = min(original_end + trailing_stripped, len(content) - 1)

        return SnippetMatchResult(
            snippet_located=True,
            start_idx=original_start,
            end_idx=original_end,
        )

    return NegativeSnippetMatchResult


def _normalize_text_with_mapping(text: str) -> tuple[str, list[int]]:
    """
    Text normalization that maintains position mapping.

    Returns:
        tuple: (normalized_text, position_map)
        - position_map[i] gives the original position for normalized position i
    """
    if not text:
        return "", []

    original_text = text

    nfc_text = unicodedata.normalize("NFC", text)

    # Map NFD positions → original positions.
    # NFD only decomposes, so each original char produces 1+ NFD chars.
    nfd_to_orig: list[int] = []
    for orig_idx, orig_char in enumerate(original_text):
        nfd_of_char = unicodedata.normalize("NFD", orig_char)
        nfd_to_orig.extend([orig_idx] * len(nfd_of_char))

    nfc_to_orig: list[int] = []
    nfd_idx = 0
    for nfc_char in nfc_text:
        if nfd_idx < len(nfd_to_orig):
            nfc_to_orig.append(nfd_to_orig[nfd_idx])
        else:
            nfc_to_orig.append(len(original_text) - 1)
        nfd_of_nfc = unicodedata.normalize("NFD", nfc_char)
        nfd_idx += len(nfd_of_nfc)

    text = nfc_text

    html_entities = {
        "&nbsp;": " ",
        "&#160;": " ",
        "&amp;": "&",
        "&lt;": "<",
        "&gt;": ">",
        "&quot;": '"',
        "&apos;": "'",
        "&#39;": "'",
        "&#x27;": "'",
        "&ndash;": "-",
        "&mdash;": "-",
        "&hellip;": "...",
        "&#xB0;": "°",
        "&#xBA;": "°",
        "&zwj;": "",
    }

    # Sort entities by length (longest first) for greedy matching
    sorted_entities = sorted(html_entities.keys(), key=len, reverse=True)

    result_chars = []
    result_map = []
    i = 0
    last_was_space = True  # Track to avoid leading spaces

    while i < len(text):
        orig_pos = nfc_to_orig[i] if i < len(nfc_to_orig) else len(original_text) - 1
        char = text[i]
        output = None
        step = 1

        # Check for HTML entities first (greedy match)
        for entity in sorted_entities:
            if text[i : i + len(entity)] == entity:
                output = html_entities[entity]
                step = len(entity)
                break

        if output is None:
            if is_zero_width_char(char):
                i += 1
                continue

            output = normalize_char(char)

        if output:
            for out_char in output:
                normalized = normalize_char(out_char)

                if normalized == " ":
                    if not last_was_space:
                        result_chars.append(" ")
                        result_map.append(orig_pos)
                        last_was_space = True
                else:
                    result_chars.append(normalized)
                    result_map.append(orig_pos)
                    last_was_space = False

        i += step

    if result_chars and result_chars[-1] == " ":
        result_chars.pop()
        result_map.pop()

    return "".join(result_chars), result_map


def _token_based_match(
    content: str,
    snippet: str,
    min_threshold: float = 0.8,
) -> SnippetMatchResult:
    """
    Performs a token based fuzzy search for the snippet in the content.

    A snippet longer than MAX_FUZZY_SNIPPET_CHARS aligns by its leading
    characters, and the match keeps the full snippet length.

    min_threshold exists in the range [0, 1]
    """
    if not content or not snippet:
        return NegativeSnippetMatchResult

    res = fuzz.partial_ratio_alignment(
        content,
        snippet[:MAX_FUZZY_SNIPPET_CHARS],
        processor=utils.default_process,
    )

    if not res or res.score < min_threshold * 100:
        return NegativeSnippetMatchResult

    end_idx = res.src_end
    if len(snippet) > MAX_FUZZY_SNIPPET_CHARS:
        end_idx = max(end_idx, min(res.src_start + len(snippet), len(content)))
    return SnippetMatchResult(
        snippet_located=True, start_idx=res.src_start, end_idx=end_idx
    )
