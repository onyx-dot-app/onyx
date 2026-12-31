"""A CPU batch runs one text on each worker, and each worker has one torch thread."""

import threading
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import torch

from model_server import encoders
from model_server.encoders import (
    _embed_batch,
    process_embed_request,
    start_cpu_text_pool,
)
from shared_configs.configs import DEFAULT_DOCUMENT_ENCODER_MODEL
from shared_configs.enums import EmbedTextType
from shared_configs.model_server_models import EmbedRequest

_NUM_THREADS = 3
_NUM_CPUS = 5
_LONG = "x" * 1500


class _FakeModel:
    """Records each encode call and the torch thread count that it runs with."""

    def __init__(self, device: str = "cpu") -> None:
        self.device = SimpleNamespace(type=device)
        self.calls: list[tuple[list[str], int]] = []

    def encode(self, texts: list[str], **_kwargs: Any) -> list[list[float]]:
        self.calls.append((texts, torch.get_num_threads()))
        if "bad" in texts:
            raise ValueError("cannot encode")
        return [[float(len(text))] for text in texts]


@pytest.fixture
def _pool() -> Iterator[None]:
    before = torch.get_num_threads()
    with patch.object(encoders, "_CPU_TEXT_POOL", None):
        start_cpu_text_pool(_NUM_THREADS, _NUM_CPUS)
        yield
        assert encoders._CPU_TEXT_POOL is not None
        encoders._CPU_TEXT_POOL.executor.shutdown()
    torch.set_num_threads(before)


def _embed(
    model: _FakeModel,
    texts: list[str],
    model_name: str = DEFAULT_DOCUMENT_ENCODER_MODEL,
    text_type: EmbedTextType = EmbedTextType.PASSAGE,
) -> Any:
    return _embed_batch(
        model_name,
        texts,
        model,  # ty: ignore[invalid-argument-type]
        True,
        text_type,
    )


@pytest.mark.usefixtures("_pool")
def test_batch_runs_each_text_on_one_thread_and_keeps_the_order() -> None:
    model = _FakeModel()
    texts = ["x" * length for length in (1200, 1900, 1100, 1700, 1700, 40, 2200, 1400)]

    assert _embed(model, texts) == [[float(len(text))] for text in texts]
    assert sorted(call[0][0] for call in model.calls) == sorted(texts)
    assert {(len(call[0]), call[1]) for call in model.calls} == {(1, 1)}


@pytest.mark.usefixtures("_pool")
def test_single_text_uses_all_threads() -> None:
    model = _FakeModel()

    assert _embed(model, [_LONG]) == [[1500.0]]
    assert model.calls == [([_LONG], _NUM_THREADS)]


@pytest.mark.usefixtures("_pool")
@pytest.mark.parametrize(
    ("texts", "device", "model_name"),
    [
        (["short query"] * 8, "cpu", DEFAULT_DOCUMENT_ENCODER_MODEL),
        ([_LONG] * 5, "cpu", DEFAULT_DOCUMENT_ENCODER_MODEL),
        ([_LONG] * 8, "cpu", "custom/embedding-model"),
        ([_LONG] * 8, "cuda", DEFAULT_DOCUMENT_ENCODER_MODEL),
        ([_LONG] * 8, "mps", DEFAULT_DOCUMENT_ENCODER_MODEL),
    ],
    ids=["short texts", "few texts", "model without a check", "cuda", "mps"],
)
def test_other_batches_stay_one_call_on_all_threads(
    texts: list[str], device: str, model_name: str
) -> None:
    model = _FakeModel(device)

    _embed(model, texts, model_name)
    assert model.calls == [(texts, _NUM_THREADS)]


@pytest.mark.usefixtures("_pool")
def test_long_queries_stay_one_call() -> None:
    model = _FakeModel()

    _embed(model, [_LONG] * 8, text_type=EmbedTextType.QUERY)
    assert model.calls == [([_LONG] * 8, _NUM_THREADS)]


@pytest.mark.asyncio
@pytest.mark.usefixtures("_pool")
async def test_passage_request_reaches_the_pool() -> None:
    model = _FakeModel()
    request = EmbedRequest(
        texts=[_LONG] * 8,
        model_name=DEFAULT_DOCUMENT_ENCODER_MODEL,
        max_context_length=512,
        normalize_embeddings=True,
        text_type=EmbedTextType.PASSAGE,
    )
    with patch.object(encoders, "get_embedding_model", return_value=model):
        response = await process_embed_request(request)

    assert response.embeddings == [[1500.0]] * 8
    assert model.calls == [([_LONG], 1)] * 8


@pytest.mark.usefixtures("_pool")
def test_error_in_one_text_fails_the_batch() -> None:
    with pytest.raises(ValueError, match="cannot encode"):
        _embed(_FakeModel(), [*[_LONG] * 6, "bad"])


@pytest.mark.usefixtures("_pool")
def test_batches_share_the_cpus_and_one_batch_uses_the_thread_count() -> None:
    lock = threading.Lock()
    running: Counter[str] = Counter()
    peak: Counter[str] = Counter()
    all_cpus_busy = threading.Event()

    class _CountingModel(_FakeModel):
        def encode(self, texts: list[str], **_kwargs: Any) -> list[list[float]]:
            batch = texts[0][0]
            with lock:
                running[batch] += 1
                peak[batch] = max(peak[batch], running[batch])
                peak["all"] = max(peak["all"], running.total())
                if running.total() == _NUM_CPUS:
                    all_cpus_busy.set()
            assert all_cpus_busy.wait(timeout=10)
            with lock:
                running[batch] -= 1
            return [[1.0]]

    model = _CountingModel()
    with ThreadPoolExecutor(2) as callers:
        list(callers.map(lambda batch: _embed(model, [batch * 1500] * 10), ["a", "b"]))

    assert peak["all"] == _NUM_CPUS
    assert max(peak["a"], peak["b"]) == _NUM_THREADS


@pytest.mark.usefixtures("_pool")
def test_later_threads_get_the_full_thread_count() -> None:
    counts: list[int] = []
    thread = threading.Thread(target=lambda: counts.append(torch.get_num_threads()))
    thread.start()
    thread.join()

    assert counts == [_NUM_THREADS]
    assert torch.get_num_threads() == _NUM_THREADS


def test_server_starts_without_the_pool_when_a_thread_cannot_start() -> None:
    before = torch.get_num_threads()
    start = threading.Thread.start
    started: list[threading.Thread] = []

    def start_two_threads(thread: threading.Thread) -> None:
        if len(started) == 2:
            raise RuntimeError("can't start new thread")
        started.append(thread)
        start(thread)

    with patch.object(encoders, "_CPU_TEXT_POOL", None):
        with patch.object(threading.Thread, "start", start_two_threads):
            start_cpu_text_pool(_NUM_THREADS, _NUM_CPUS)
        model = _FakeModel()
        _embed(model, [_LONG] * 8)

    assert len(started) == 2
    assert not any(thread.is_alive() for thread in started)
    assert model.calls == [([_LONG] * 8, _NUM_THREADS)]
    torch.set_num_threads(before)
