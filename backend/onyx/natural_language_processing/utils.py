import os
import re
import threading
from abc import ABC, abstractmethod

from tokenizers import Encoding, Tokenizer

from onyx.configs.model_configs import DEFAULT_TOKENIZER_MODEL
from onyx.utils.logger import setup_logger
from shared_configs.embedding_models import get_local_model_spec
from shared_configs.enums import EmbeddingProvider

TRIM_SEP_PAT = "\n... {n} tokens removed...\n"

# Tokenizers that split text on words and lines before they look up tokens. Not all
# do: p50k_base merges line breaks with the text after them. Do not add a name here
# before test_token_count_shortcuts.py passes for it.
_ADDITIVE_ENCODINGS = frozenset({"cl100k_base", "o200k_base"})
ADDITIVE_HF_TOKENIZERS = frozenset(
    {
        "ibm-granite/granite-embedding-97m-multilingual-r2",
        "voyageai/voyage-4-nano",
        "nvidia/Nemotron-3-Embed-1B-BF16",
        "nomic-ai/nomic-embed-text-v1",
        "intfloat/e5-base-v2",
        "intfloat/e5-small-v2",
        "thenlper/gte-small",
    }
)

# Matches up to the last cut: before a space that follows a word, or after a line
# break that a word follows. "/" is not a word here: o200k has tokens like ".\n/".
_LAST_TOKEN_CUT_RE = re.compile(r".*(?:\S(?= )|\n(?=[^\s/]))", re.DOTALL)
_CUT_AFTER_LINE_BREAK_RE = re.compile(r"[^\s/]")
_SURROGATE_RE = re.compile("[\ud800-\udfff]")

logger = setup_logger()
os.environ["TOKENIZERS_PARALLELISM"] = "false"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"


class BaseTokenizer(ABC):
    # True only when a cut at _LAST_TOKEN_CUT_RE never moves a token boundary, so
    # that the counts of the two parts add up to the count of the whole. In general
    # they do not. test_token_count_shortcuts.py checks each supported one.
    counts_add_up_at_cuts: bool = False

    @abstractmethod
    def encode(self, string: str) -> list[int]:
        pass

    @abstractmethod
    def tokenize(self, string: str) -> list[str]:
        pass

    @abstractmethod
    def decode(self, tokens: list[int]) -> str:
        pass


class TiktokenTokenizer(BaseTokenizer):
    _instances: dict[str, "TiktokenTokenizer"] = {}

    def __new__(cls, model_name: str) -> "TiktokenTokenizer":
        if model_name not in cls._instances:
            cls._instances[model_name] = super(TiktokenTokenizer, cls).__new__(cls)
        return cls._instances[model_name]

    def __init__(self, model_name: str):
        if not hasattr(self, "encoder"):
            import tiktoken

            self.encoder = tiktoken.encoding_for_model(model_name)
            self.counts_add_up_at_cuts = self.encoder.name in _ADDITIVE_ENCODINGS

    def encode(self, string: str) -> list[int]:
        return self.encoder.encode_ordinary(string)

    def tokenize(self, string: str) -> list[str]:
        encoded = self.encode(string)
        decoded = [self.encoder.decode([token]) for token in encoded]

        if len(decoded) != len(encoded):
            logger.warning(
                "OpenAI tokenized length %s does not match encoded length %s for string: %s",
                len(decoded),
                len(encoded),
                string,
            )

        return decoded

    def decode(self, tokens: list[int]) -> str:
        return self.encoder.decode(tokens)


class HuggingFaceTokenizer(BaseTokenizer):
    def __init__(self, model_name: str):
        # Registry models load at their pinned revision, the same one the model
        # server and the image bake use. Any other name keeps the plain call.
        local_model_spec = get_local_model_spec(model_name)
        revision = local_model_spec.hf_revision if local_model_spec else None
        self.encoder: Tokenizer = (
            Tokenizer.from_pretrained(model_name)
            if revision is None
            else Tokenizer.from_pretrained(model_name, revision=revision)
        )
        # Some tokenizer.json files enable truncation or fixed-length padding
        # (thenlper/gte-small: both at 128). Callers count and split tokens,
        # so encodes must cover the whole text and nothing more. The model
        # server truncates embedding input with its own tokenizer.
        self.encoder.no_truncation()
        self.encoder.no_padding()
        self.counts_add_up_at_cuts = model_name in ADDITIVE_HF_TOKENIZERS

    def _safer_encode(self, string: str) -> Encoding:
        """
        Encode a string using the HuggingFaceTokenizer, but if it fails,
        encode the string as ASCII and decode it back to a string. This helps
        in cases where the string has weird characters like U+DEB4.
        """
        try:
            return self.encoder.encode(string, add_special_tokens=False)
        except Exception:
            return self.encoder.encode(
                string.encode("ascii", "ignore").decode(), add_special_tokens=False
            )

    def encode(self, string: str) -> list[int]:
        return self._safer_encode(string).ids

    def tokenize(self, string: str) -> list[str]:
        return self._safer_encode(string).tokens

    def decode(self, tokens: list[int]) -> str:
        return self.encoder.decode(tokens)


_TOKENIZER_CACHE: dict[tuple[EmbeddingProvider | None, str | None], BaseTokenizer] = {}
# One load at a time. A load takes about 250 MB, and the threads of a cold
# worker all miss the cache at the same moment.
_TOKENIZER_LOAD_LOCK = threading.RLock()


def _check_tokenizer_cache(
    model_provider: EmbeddingProvider | None, model_name: str | None
) -> BaseTokenizer:
    id_tuple = (model_provider, model_name)

    cached = _TOKENIZER_CACHE.get(id_tuple)
    if cached is not None:
        return cached

    with _TOKENIZER_LOAD_LOCK:
        cached = _TOKENIZER_CACHE.get(id_tuple)
        if cached is not None:
            return cached

        tokenizer = None

        if model_name:
            tokenizer = _try_initialize_tokenizer(model_name, model_provider)

        if not tokenizer:
            logger.info(
                "Falling back to default embedding model tokenizer: %s",
                DEFAULT_TOKENIZER_MODEL,
            )
            tokenizer = _get_default_tokenizer()

        _TOKENIZER_CACHE[id_tuple] = tokenizer
        return tokenizer


def _try_initialize_tokenizer(
    model_name: str, model_provider: EmbeddingProvider | None
) -> BaseTokenizer | None:
    tokenizer: BaseTokenizer | None = None

    if model_provider is not None:
        # Try using TiktokenTokenizer first if model_provider exists. Bifrost
        # IDs like "openai/text-embedding-3-small" also try the bare model name.
        candidates: list[str] = [model_name]
        if model_provider == EmbeddingProvider.BIFROST:
            candidates.append(model_name.split("/")[-1])
        for candidate in dict.fromkeys(candidates):
            try:
                tokenizer = TiktokenTokenizer(candidate)
                logger.info("Initialized TiktokenTokenizer for: %s", candidate)
                return tokenizer
            except Exception as tiktoken_error:
                logger.debug(
                    "TiktokenTokenizer not available for model %s: %s",
                    candidate,
                    tiktoken_error,
                )
    else:
        try:
            tokenizer = HuggingFaceTokenizer(model_name)
            logger.info("Initialized HuggingFaceTokenizer for: %s", model_name)
            return tokenizer
        except Exception as hf_error:
            logger.warning(
                "Failed to initialize HuggingFaceTokenizer for %s: %s",
                model_name,
                hf_error,
            )

    return None


_DEFAULT_TOKENIZER: BaseTokenizer | None = None


def _get_default_tokenizer() -> BaseTokenizer:
    """Lazy-load the default tokenizer to avoid loading it at module import time."""
    global _DEFAULT_TOKENIZER
    if _DEFAULT_TOKENIZER is None:
        with _TOKENIZER_LOAD_LOCK:
            if _DEFAULT_TOKENIZER is None:
                _DEFAULT_TOKENIZER = HuggingFaceTokenizer(DEFAULT_TOKENIZER_MODEL)
    return _DEFAULT_TOKENIZER


def get_tokenizer(
    model_name: str | None, provider_type: EmbeddingProvider | str | None
) -> BaseTokenizer:
    if isinstance(provider_type, str):
        try:
            provider_type = EmbeddingProvider(provider_type)
        except ValueError:
            logger.debug(
                "Invalid provider_type '%s'. Falling back to default tokenizer.",
                provider_type,
            )
            return _get_default_tokenizer()
    return _check_tokenizer_cache(provider_type, model_name)


ENCODE_CHUNK_SIZE = 500_000


def count_tokens(
    text: str,
    tokenizer: BaseTokenizer,
    token_limit: int | None = None,
) -> int:
    """Count tokens, chunking the input to avoid tiktoken stack overflow.

    If token_limit is provided and the text is large enough to require
    multiple chunks (> 500k chars), stops early once the count exceeds it.
    When early-exiting, the returned value exceeds token_limit but may be
    less than the true full token count.
    """
    if len(text) <= ENCODE_CHUNK_SIZE:
        return len(tokenizer.encode(text))
    total = 0
    for start in range(0, len(text), ENCODE_CHUNK_SIZE):
        total += len(tokenizer.encode(text[start : start + ENCODE_CHUNK_SIZE]))
        if token_limit is not None and total > token_limit:
            return total  # Already over — skip remaining chunks
    return total


def _counts_add_up(text: str, tokenizer: BaseTokenizer) -> bool:
    # One surrogate makes HuggingFaceTokenizer drop the non-ASCII characters of the
    # whole string, so a part can have more tokens than the whole.
    return tokenizer.counts_add_up_at_cuts and (
        text.isascii() or _SURROGATE_RE.search(text) is None
    )


def _count_part(text: str, tokenizer: BaseTokenizer, token_limit: int) -> int:
    # tiktoken overflows its stack on a long run, so slice. An OpenAI token has at
    # most 128 bytes: a full slice alone has more than 3,900 tokens, far above a
    # chunk limit. HuggingFace has no such floor (WordPiece makes one token of a
    # long word) and no overflow, so a slice could change the result there.
    if isinstance(tokenizer, TiktokenTokenizer):
        return count_tokens(text, tokenizer, token_limit)
    return len(tokenizer.encode(text))


_COUNT_WINDOW_CHARS = 4096


def count_tokens_up_to(text: str, tokenizer: BaseTokenizer, token_limit: int) -> int:
    """The exact token count of ``text`` if it is at most ``token_limit``, else some
    number above ``token_limit``. Reads only the start of a text that is too long.
    ``token_limit`` is a chunk limit: at most a few thousand tokens."""
    if len(text) <= _COUNT_WINDOW_CHARS or not _counts_add_up(text, tokenizer):
        return _count_part(text, tokenizer, token_limit)

    total = 0
    start = 0
    window = _COUNT_WINDOW_CHARS
    while len(text) - start > window:
        cut = _LAST_TOKEN_CUT_RE.match(text, start, start + window)
        if cut is None:
            window *= 4
            continue
        total += _count_part(cut.group(), tokenizer, token_limit - total)
        if total > token_limit:
            return total
        start = cut.end()
    return total + _count_part(text[start:], tokenizer, token_limit - total)


def count_joined_tokens(
    head: str,
    head_tokens: int,
    separator: str,
    tail: str,
    tail_tokens: int,
    tokenizer: BaseTokenizer,
) -> int:
    """``count_tokens(head + separator + tail)`` from the counts of the two parts.
    ``separator`` must end with a line break."""
    joined = head + separator + tail
    if (
        len(joined) > ENCODE_CHUNK_SIZE
        or not _CUT_AFTER_LINE_BREAK_RE.match(tail)
        or not _counts_add_up(joined, tokenizer)
    ):
        return count_tokens(joined, tokenizer)

    # Only the last word of the head can merge with the separator.
    cut = _LAST_TOKEN_CUT_RE.match(head)
    last_word = head[cut.end() :] if cut else head
    last_word_tokens = len(tokenizer.encode(last_word)) if cut else head_tokens
    return (
        head_tokens
        - last_word_tokens
        + len(tokenizer.encode(last_word + separator))
        + tail_tokens
    )


def split_text_by_tokens(
    text: str,
    tokenizer: BaseTokenizer,
    max_tokens: int,
) -> list[str]:
    """Split ``text`` into pieces of ≤ ``max_tokens`` tokens each, via
    encode/decode at token-id boundaries.

    Note: the returned pieces are not strictly guaranteed to re-tokenize to
    ≤ max_tokens. BPE merges at window boundaries may drift by a few tokens,
    and cuts landing mid-multi-byte-UTF-8-character produce replacement
    characters on decode. Good enough for "best-effort" splitting of
    oversized content, not for hard limit enforcement.
    """
    if not text:
        return []

    token_ids: list[int] = []
    for start in range(0, len(text), ENCODE_CHUNK_SIZE):
        token_ids.extend(tokenizer.encode(text[start : start + ENCODE_CHUNK_SIZE]))

    return [
        tokenizer.decode(token_ids[start : start + max_tokens])
        for start in range(0, len(token_ids), max_tokens)
    ]


def tokenizer_trim_content(
    content: str, desired_length: int, tokenizer: BaseTokenizer
) -> str:
    tokens = tokenizer.encode(content)
    if len(tokens) <= desired_length:
        return content

    return tokenizer.decode(tokens[:desired_length])


def tokenizer_trim_middle(
    tokens: list[int], desired_length: int, tokenizer: BaseTokenizer
) -> str:
    if len(tokens) <= desired_length:
        return tokenizer.decode(tokens)
    sep_str = TRIM_SEP_PAT.format(n=len(tokens) - desired_length)
    sep_tokens = tokenizer.encode(sep_str)
    slice_size = (desired_length - len(sep_tokens)) // 2
    if slice_size <= 0:
        raise ValueError("Slice size is not positive, desired length is too short")
    return (
        tokenizer.decode(tokens[:slice_size])
        + sep_str
        + tokenizer.decode(tokens[-slice_size:])
    )
