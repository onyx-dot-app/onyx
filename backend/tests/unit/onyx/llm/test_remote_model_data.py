"""Chats and page loads read model data from GitHub files. They hold database
connections, so they must not wait when GitHub does not answer."""

import socket
import threading
from collections.abc import Generator
from unittest.mock import patch

import httpx
import pytest

from onyx.llm import model_catalog
from onyx.llm.well_known_providers import auto_update_service, llm_provider_options
from onyx.llm.well_known_providers.auto_update_models import LLMRecommendations
from onyx.utils import background_refresh

_WAIT_S = 5


@pytest.fixture
def answer() -> Generator[threading.Event, None, None]:
    event = threading.Event()
    yield event
    event.set()


@pytest.fixture(autouse=True)
def fresh_process() -> Generator[None, None, None]:
    fresh = background_refresh.RemoteCopy[LLMRecommendations](
        name="recommended models",
        fetch=lambda: llm_provider_options.fetch_llm_recommendations_from_github(),
        cache_duration=300,
    )
    with patch.object(llm_provider_options, "_remote_recommendations", fresh):
        yield


def test_recommendations_do_not_wait_for_github(answer: threading.Event) -> None:
    bundled = llm_provider_options._load_bundled_recommendations()
    remote = bundled.model_copy(update={"version": "from-github"})
    started = threading.Event()
    finished_in_request = threading.Event()

    def fetch() -> LLMRecommendations:
        started.set()
        if not answer.wait(_WAIT_S):
            finished_in_request.set()
        return remote

    with patch.object(
        llm_provider_options, "fetch_llm_recommendations_from_github", fetch
    ):
        first = llm_provider_options.get_recommendations()
        assert not finished_in_request.is_set()
        assert first.version == bundled.version

        assert started.wait(_WAIT_S)
        answer.set()
        assert llm_provider_options.get_current_recommendations() is remote
        assert llm_provider_options.get_recommendations() is remote


def test_prices_do_not_wait_for_github(answer: threading.Event) -> None:
    vendored = {
        "wandb": {
            "models": {"m": {"cost": {"input": 1.0, "output": 1.0}}},
            "aliases": {},
        }
    }
    started = threading.Event()
    finished_in_request = threading.Event()

    def fetch(_name: str) -> httpx.Response:
        started.set()
        if not answer.wait(_WAIT_S):
            finished_in_request.set()
        return httpx.Response(
            200, json={"models": {"m": {"cost": {"input": 2.0, "output": 2.0}}}}
        )

    with (
        patch.object(model_catalog, "_catalog", return_value=vendored),
        patch.object(model_catalog, "_fetch_provider_file", fetch),
    ):
        first = model_catalog.find_model_cost("wandb", "m")
        assert not finished_in_request.is_set()
        assert first == {"input": 1.0, "output": 1.0}

        assert started.wait(_WAIT_S)
        answer.set()
        model_catalog.wait_for_remote_refresh(["wandb"])
        assert model_catalog.find_model_cost("wandb", "m") == {
            "input": 2.0,
            "output": 2.0,
        }


def test_fetch_ends_when_github_accepts_and_does_not_answer() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        url = f"http://127.0.0.1:{server.getsockname()[1]}/models.json"
        with (
            patch.object(auto_update_service, "AUTO_LLM_CONFIG_URL", url),
            patch.object(auto_update_service, "ONYX_AIRGAPPED", False),
            patch.object(background_refresh, "FETCH_TIMEOUT_S", 0.05),
        ):
            assert auto_update_service.fetch_llm_recommendations_from_github() is None
