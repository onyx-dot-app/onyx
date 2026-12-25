from collections.abc import Sequence

from chonkie import SentenceChunker
from chonkie.types.base import Chunk


class LinearSentenceChunker(SentenceChunker):
    """SentenceChunker with the same output in linear time.

    For each chunk, chonkie reads the token counts of all the sentences that
    remain, which is quadratic in the text size (1.0.10, and still in 1.7.0).
    """

    def chunk(self, text: str) -> Sequence[Chunk] | Sequence[str]:
        if (
            self.return_type != "texts"
            or self.chunk_overlap > 0
            or self.min_sentences_per_chunk > 1
        ):
            return super().chunk(text)
        if not text.strip():
            return []

        sentences = self._split_text(text)
        token_counts = self.tokenizer.count_tokens_batch(sentences)

        chunks: list[str] = []
        start = 0
        while start < len(sentences):
            # A chunk stays below chunk_size, or is one sentence.
            chunk_tokens = token_counts[start]
            end = start + 1
            while (
                end < len(sentences)
                and chunk_tokens + token_counts[end] < self.chunk_size
            ):
                chunk_tokens += token_counts[end]
                end += 1
            chunks.append("".join(sentences[start:end]))
            start = end
        return chunks
