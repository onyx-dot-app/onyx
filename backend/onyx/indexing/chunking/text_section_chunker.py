from typing import cast

from chonkie import SentenceChunker

from onyx.configs.constants import SECTION_SEPARATOR
from onyx.connectors.models import Section
from onyx.indexing.chunking.section_chunker import (
    AccumulatorState,
    ChunkPayload,
    SectionChunker,
    SectionChunkerOutput,
)
from onyx.natural_language_processing.utils import (
    ENCODE_CHUNK_SIZE,
    BaseTokenizer,
    count_joined_tokens,
    count_tokens,
    count_tokens_up_to,
    split_text_by_tokens,
)
from onyx.utils.text_processing import clean_text, shared_precompare_cleanup
from shared_configs.configs import STRICT_CHUNK_TOKEN_LIMIT


class TextChunker(SectionChunker):
    def __init__(
        self,
        tokenizer: BaseTokenizer,
        chunk_splitter: SentenceChunker,
    ) -> None:
        self.tokenizer = tokenizer
        self.chunk_splitter = chunk_splitter

        self.section_separator_token_count = count_tokens(
            SECTION_SEPARATOR,
            self.tokenizer,
        )

    def chunk_section(
        self,
        section: Section,
        accumulator: AccumulatorState,
        content_token_limit: int,
    ) -> SectionChunkerOutput:
        section_text = clean_text(str(section.text or ""))
        section_link = section.link or ""
        section_token_count = count_tokens_up_to(
            section_text, self.tokenizer, content_token_limit
        )

        if section_token_count > content_token_limit:
            return self._handle_oversized_section(
                section_text=section_text,
                section_link=section_link,
                accumulator=accumulator,
                content_token_limit=content_token_limit,
            )

        current_token_count = accumulator.token_count
        if current_token_count is None:
            current_token_count = count_tokens(accumulator.text, self.tokenizer)
        next_section_tokens = self.section_separator_token_count + section_token_count

        if (
            accumulator.text
            and next_section_tokens + current_token_count <= content_token_limit
        ):
            offset = accumulator.cleaned_length
            if offset is None:
                offset = len(shared_precompare_cleanup(accumulator.text))
            return SectionChunkerOutput(
                payloads=[],
                accumulator=AccumulatorState(
                    text=accumulator.text + SECTION_SEPARATOR + section_text,
                    link_offsets={**accumulator.link_offsets, offset: section_link},
                    token_count=count_joined_tokens(
                        head=accumulator.text,
                        head_tokens=current_token_count,
                        separator=SECTION_SEPARATOR,
                        tail=section_text,
                        tail_tokens=section_token_count,
                        tokenizer=self.tokenizer,
                    ),
                    # The cleanup removes the separator and nothing spans it.
                    cleaned_length=offset
                    + len(shared_precompare_cleanup(section_text)),
                ),
            )

        return SectionChunkerOutput(
            payloads=accumulator.flush_to_list(),
            accumulator=AccumulatorState(
                text=section_text,
                link_offsets={0: section_link},
                # The next section compares count_tokens, which cuts longer text into
                # slices and can give another count.
                token_count=(
                    section_token_count
                    if len(section_text) <= ENCODE_CHUNK_SIZE
                    else None
                ),
            ),
        )

    def _handle_oversized_section(
        self,
        section_text: str,
        section_link: str,
        accumulator: AccumulatorState,
        content_token_limit: int,
    ) -> SectionChunkerOutput:
        payloads = accumulator.flush_to_list()

        split_texts = cast(list[str], self.chunk_splitter.chunk(section_text))
        for i, split_text in enumerate(split_texts):
            if (
                STRICT_CHUNK_TOKEN_LIMIT
                and count_tokens(split_text, self.tokenizer) > content_token_limit
            ):
                smaller_chunks = split_text_by_tokens(
                    split_text, self.tokenizer, content_token_limit
                )
                for j, small_chunk in enumerate(smaller_chunks):
                    payloads.append(
                        ChunkPayload(
                            text=small_chunk,
                            links={0: section_link},
                            is_continuation=(j != 0),
                        )
                    )
            else:
                payloads.append(
                    ChunkPayload(
                        text=split_text,
                        links={0: section_link},
                        is_continuation=(i != 0),
                    )
                )

        return SectionChunkerOutput(
            payloads=payloads,
            accumulator=AccumulatorState(),
        )
