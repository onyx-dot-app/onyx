"""One file waits once for a provider that rate-limits it, for each kind of
provider client and through the real batch code. Time is virtual."""

import asyncio
from collections.abc import Generator
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import openai
import pytest
import requests
import voyageai
from cohere.core.api_error import ApiError
from voyageai.error import RateLimitError as VoyageRateLimitError

from onyx.natural_language_processing.embedding_providers import vertex_scheduler
from onyx.natural_language_processing.embedding_providers.vertex_scheduler import (
    VertexRequestScheduler,
)
from onyx.natural_language_processing.embedding_rate_limit import (
    USER_FILE_MAX_PROVIDER_WAIT_SECONDS,
    EmbeddingWaitTimeoutError,
    ProviderWaitLimit,
)
from onyx.natural_language_processing.embedding_request_policy import (
    EmbeddingRequestPolicy,
    EmbeddingRetryBackoff,
)
from onyx.natural_language_processing.search_nlp_models import (
    CloudEmbedding,
    EmbeddingModel,
)
from shared_configs.enums import EmbeddingProvider, EmbedTextType

_NLP = "onyx.natural_language_processing"


class _VirtualLoop(asyncio.SelectorEventLoop):
    """Moves the clock to the next timer in place of a real wait."""

    def __init__(self, clock: "_Clock") -> None:
        super().__init__()
        self._clock = clock
        real_select = self._selector.select  # ty: ignore[unresolved-attribute]

        def select(timeout: float | None = None) -> list[object]:
            if timeout:
                clock.sleep(timeout)
            return real_select(0)

        self._selector.select = select  # ty: ignore[unresolved-attribute]

    def time(self) -> float:
        return self._clock.now


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> Generator[_Clock, None, None]:
    fake = _Clock()
    fake_time = MagicMock(monotonic=fake.monotonic, sleep=fake.sleep)
    with (
        patch(f"{_NLP}.embedding_rate_limit.time", fake_time),
        patch(f"{_NLP}.embedding_request_policy.time", fake_time),
        patch.object(vertex_scheduler, "time", fake_time),
        patch(f"{_NLP}.embedding_rate_limit.MULTI_TENANT", False),
        patch(f"{_NLP}.embedding_rate_limit._MAX_TOTAL_WAIT_SECONDS", 6 * 60 * 60),
        patch(f"{_NLP}.search_nlp_models.load_embedding_rate_limiter") as limiter,
        patch(
            f"{_NLP}.search_nlp_models._get_or_create_event_loop",
            lambda: _VirtualLoop(fake),
        ),
    ):
        limiter.return_value = None
        yield fake


_REQUEST = httpx.Request("POST", "http://provider.test")
_OPENAI_429 = openai.RateLimitError(
    "slow down", response=httpx.Response(429, request=_REQUEST), body=None
)


def _patch_client(provider: EmbeddingProvider | None, calls: MagicMock) -> ExitStack:
    """`calls` counts the requests of the provider's client, and refuses each."""

    async def refuse(*_args: object, **_kwargs: object) -> httpx.Response:
        return calls()

    stack = ExitStack()
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    if provider is None:
        calls.return_value = MagicMock(status_code=429, text="slow down")
        stack.enter_context(patch.object(requests, "post", calls))
    elif provider == EmbeddingProvider.OPENAI:
        calls.side_effect = _OPENAI_429
        client.embeddings.create = refuse
        stack.enter_context(patch.object(openai, "AsyncOpenAI", return_value=client))
    elif provider == EmbeddingProvider.AZURE:
        calls.side_effect = _OPENAI_429
        stack.enter_context(patch("litellm.aembedding", refuse))
    elif provider == EmbeddingProvider.COHERE:
        calls.side_effect = ApiError(status_code=429, body="slow down")
        client.embed = refuse
        stack.enter_context(
            patch(f"{_NLP}.search_nlp_models.CohereAsyncClient", return_value=client)
        )
    elif provider == EmbeddingProvider.VOYAGE:
        calls.side_effect = VoyageRateLimitError("slow down")
        client.embed = refuse
        stack.enter_context(patch.object(voyageai, "AsyncClient", return_value=client))
    else:
        calls.return_value = httpx.Response(429, request=_REQUEST)
        client.post = refuse
        client.aclose = AsyncMock()
        real_init = CloudEmbedding.__init__

        def init(self: CloudEmbedding, *args: object, **kwargs: object) -> None:
            real_init(self, *args, **kwargs)  # ty: ignore[invalid-argument-type]
            self.http_client = client

        stack.enter_context(patch.object(CloudEmbedding, "__init__", init))
    return stack


@pytest.mark.parametrize(
    "provider",
    [
        None,
        EmbeddingProvider.OPENAI,
        EmbeddingProvider.AZURE,
        EmbeddingProvider.COHERE,
        EmbeddingProvider.VOYAGE,
        EmbeddingProvider.LITELLM,
        EmbeddingProvider.BIFROST,
    ],
)
def test_all_requests_of_a_file_share_one_wait(
    clock: _Clock, provider: EmbeddingProvider | None
) -> None:
    calls = MagicMock()
    with patch(f"{_NLP}.search_nlp_models.get_tokenizer"):
        model = EmbeddingModel(
            server_host="unused",
            server_port=0,
            # Bifrost sends each text of this model alone, 8 at once.
            model_name="gemini/gemini-embedding-2",
            normalize=True,
            query_prefix=None,
            passage_prefix=None,
            api_key="fake-key",
            api_url="http://provider.test" if provider else None,
            deployment_name="deployment",
            provider_type=provider,
            max_provider_wait_seconds=USER_FILE_MAX_PROVIDER_WAIT_SECONDS,
        )
    started_at = clock.now

    with _patch_client(provider, calls), pytest.raises(EmbeddingWaitTimeoutError):
        model.encode(texts=["text"] * 500, text_type=EmbedTextType.PASSAGE)

    assert clock.now - started_at == pytest.approx(USER_FILE_MAX_PROVIDER_WAIT_SECONDS)
    # At most 8 requests at once, each of them sent three times.
    assert 1 < calls.call_count <= 24


def _policy(limit: ProviderWaitLimit) -> EmbeddingRequestPolicy:
    return EmbeddingRequestPolicy(
        retry_backoff=EmbeddingRetryBackoff(scale_seconds=0, max_seconds=0),
        retry_tries=1,
        block_on_provider_rate_limit=True,
        provider_wait_limit=limit,
    )


def test_vertex_requests_share_the_wait_with_its_own_resends(clock: _Clock) -> None:
    scheduler = VertexRequestScheduler(max_concurrency=8, initial_concurrency=8)
    policy = _policy(ProviderWaitLimit(USER_FILE_MAX_PROVIDER_WAIT_SECONDS))

    async def refuse() -> None:
        raise _OPENAI_429

    async def send_all() -> list[None | BaseException]:
        sends = [scheduler.send("model", refuse, policy) for _ in range(200)]
        return await asyncio.gather(*sends, return_exceptions=True)

    started_at = clock.now
    loop = _VirtualLoop(clock)
    try:
        results = loop.run_until_complete(send_all())
    finally:
        loop.close()

    assert all(isinstance(r, EmbeddingWaitTimeoutError) for r in results)
    # Its last resend can wait 16 s.
    assert clock.now - started_at < USER_FILE_MAX_PROVIDER_WAIT_SECONDS + 20


def test_a_file_that_makes_progress_goes_on(clock: _Clock) -> None:
    """A large file needs several minutes of a limit for each minute."""
    policy = _policy(ProviderWaitLimit(USER_FILE_MAX_PROVIDER_WAIT_SECONDS))
    window = {"start": clock.now, "sent": 0}

    def request() -> str:
        if clock.now - window["start"] >= 60:
            window.update(start=clock.now, sent=0)
        if window["sent"] >= 10:
            raise _OPENAI_429
        window["sent"] += 1
        return "ok"

    started_at = clock.now
    assert [policy.send(request) for _ in range(100)] == ["ok"] * 100
    assert clock.now - started_at > 3 * USER_FILE_MAX_PROVIDER_WAIT_SECONDS
