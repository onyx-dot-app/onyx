import pytest

from onyx.tools.tool_implementations.web_search.clients.brave_client import BraveClient
from onyx.tools.tool_implementations.web_search.clients.firecrawl_client import (
    FirecrawlSearchClient,
)
from onyx.tools.tool_implementations.web_search.clients.parallel_client import (
    ParallelSearchClient,
)
from onyx.tools.tool_implementations.web_search.clients.tinyfish_client import (
    TinyFishSearchClient,
)
from onyx.tools.tool_implementations.web_search.providers import (
    build_search_provider_from_config,
    provider_requires_api_key,
)
from shared_configs.enums import WebSearchProviderType


def test_provider_requires_api_key() -> None:
    """Test that provider_requires_api_key correctly identifies which providers need API keys."""
    assert provider_requires_api_key(WebSearchProviderType.EXA) is True
    assert provider_requires_api_key(WebSearchProviderType.BRAVE) is True
    assert provider_requires_api_key(WebSearchProviderType.SERPER) is True
    assert provider_requires_api_key(WebSearchProviderType.GOOGLE_PSE) is True
    assert provider_requires_api_key(WebSearchProviderType.FIRECRAWL) is True
    assert provider_requires_api_key(WebSearchProviderType.PARALLEL) is True
    assert provider_requires_api_key(WebSearchProviderType.TINYFISH) is True
    assert provider_requires_api_key(WebSearchProviderType.SEARXNG) is False


def test_build_searxng_provider_without_api_key() -> None:
    """Test that SearXNG provider can be built without an API key."""
    provider = build_search_provider_from_config(
        provider_type=WebSearchProviderType.SEARXNG,
        api_key=None,
        config={"searxng_base_url": "http://localhost:8080"},
    )
    assert provider is not None


def test_build_searxng_provider_requires_base_url() -> None:
    """Test that SearXNG provider requires a base URL."""
    with pytest.raises(ValueError, match="Please provide a URL"):
        build_search_provider_from_config(
            provider_type=WebSearchProviderType.SEARXNG,
            api_key=None,
            config={},
        )


def test_build_exa_provider_requires_api_key() -> None:
    """Test that Exa provider requires an API key."""
    with pytest.raises(ValueError, match="API key is required"):
        build_search_provider_from_config(
            provider_type=WebSearchProviderType.EXA,
            api_key=None,
            config={},
        )


def test_build_brave_provider_requires_api_key() -> None:
    """Test that Brave provider requires an API key."""
    with pytest.raises(ValueError, match="API key is required"):
        build_search_provider_from_config(
            provider_type=WebSearchProviderType.BRAVE,
            api_key=None,
            config={},
        )


def test_build_brave_provider_with_optional_config() -> None:
    provider = build_search_provider_from_config(
        provider_type=WebSearchProviderType.BRAVE,
        api_key="test-api-key",
        config={
            "country": "us",
            "search_lang": "en",
            "ui_lang": "en-US",
            "safesearch": "strict",
            "freshness": "pm",
            "timeout_seconds": "12",
        },
    )
    assert isinstance(provider, BraveClient)
    assert provider._country == "US"  # noqa: SLF001
    assert provider._search_lang == "en"  # noqa: SLF001
    assert provider._ui_lang == "en-US"  # noqa: SLF001
    assert provider._safesearch == "strict"  # noqa: SLF001
    assert provider._freshness == "pm"  # noqa: SLF001
    assert provider._timeout_seconds == 12  # noqa: SLF001


def test_build_brave_provider_rejects_invalid_timeout() -> None:
    with pytest.raises(ValueError, match="timeout_seconds"):
        build_search_provider_from_config(
            provider_type=WebSearchProviderType.BRAVE,
            api_key="test-api-key",
            config={"timeout_seconds": "not-an-int"},
        )


def test_build_firecrawl_provider_requires_api_key() -> None:
    """Test that Firecrawl provider requires an API key."""
    with pytest.raises(ValueError, match="API key is required"):
        build_search_provider_from_config(
            provider_type=WebSearchProviderType.FIRECRAWL,
            api_key=None,
            config={},
        )


def test_build_firecrawl_provider_with_optional_config() -> None:
    provider = build_search_provider_from_config(
        provider_type=WebSearchProviderType.FIRECRAWL,
        api_key="test-api-key",
        config={
            "base_url": "https://firecrawl.internal/v2/search",
            "timeout_seconds": "45",
            "tbs": "qdr:w",
            "location": "Germany",
            "country": "de",
        },
    )
    assert isinstance(provider, FirecrawlSearchClient)
    assert provider._base_url == "https://firecrawl.internal/v2/search"  # noqa: SLF001
    assert provider._timeout_seconds == 45  # noqa: SLF001
    assert provider._tbs == "qdr:w"  # noqa: SLF001
    assert provider._location == "Germany"  # noqa: SLF001
    assert provider._country == "DE"  # noqa: SLF001


def test_build_firecrawl_provider_rejects_invalid_timeout() -> None:
    with pytest.raises(ValueError, match="timeout_seconds"):
        build_search_provider_from_config(
            provider_type=WebSearchProviderType.FIRECRAWL,
            api_key="test-api-key",
            config={"timeout_seconds": "not-an-int"},
        )


def test_build_parallel_provider_requires_api_key() -> None:
    with pytest.raises(ValueError, match="API key is required"):
        build_search_provider_from_config(
            provider_type=WebSearchProviderType.PARALLEL,
            api_key=None,
            config={},
        )


def test_build_parallel_provider_with_optional_config() -> None:
    provider = build_search_provider_from_config(
        provider_type=WebSearchProviderType.PARALLEL,
        api_key="test-api-key",
        config={
            "num_results": "15",
            "timeout_seconds": "45",
            "mode": "basic",
            "location": "DE",
        },
    )
    assert isinstance(provider, ParallelSearchClient)
    assert provider._num_results == 15  # noqa: SLF001
    assert provider._timeout_seconds == 45  # noqa: SLF001
    assert provider._mode == "basic"  # noqa: SLF001
    assert provider._location == "de"  # noqa: SLF001


def test_build_parallel_provider_defaults() -> None:
    provider = build_search_provider_from_config(
        provider_type=WebSearchProviderType.PARALLEL,
        api_key="test-api-key",
        config=None,
    )
    assert isinstance(provider, ParallelSearchClient)
    assert provider._mode == "fast"  # noqa: SLF001
    assert provider._timeout_seconds == 30  # noqa: SLF001


def test_build_parallel_provider_rejects_invalid_timeout() -> None:
    with pytest.raises(ValueError, match="timeout_seconds"):
        build_search_provider_from_config(
            provider_type=WebSearchProviderType.PARALLEL,
            api_key="test-api-key",
            config={"timeout_seconds": "-1"},
        )


def test_build_tinyfish_provider_requires_api_key() -> None:
    with pytest.raises(ValueError, match="API key is required"):
        build_search_provider_from_config(
            provider_type=WebSearchProviderType.TINYFISH,
            api_key=None,
            config={},
        )


def test_build_tinyfish_provider_with_optional_config() -> None:
    provider = build_search_provider_from_config(
        provider_type=WebSearchProviderType.TINYFISH,
        api_key="test-api-key",
        config={
            "num_results": "15",
            "timeout_seconds": "45",
            "location": "de",
            "language": "DE",
        },
    )
    assert isinstance(provider, TinyFishSearchClient)
    assert provider._num_results == 15  # noqa: SLF001
    assert provider._timeout_seconds == 45  # noqa: SLF001
    assert provider._location == "DE"  # noqa: SLF001
    assert provider._language == "de"  # noqa: SLF001


def test_build_tinyfish_provider_rejects_invalid_location() -> None:
    with pytest.raises(ValueError, match="location"):
        build_search_provider_from_config(
            provider_type=WebSearchProviderType.TINYFISH,
            api_key="test-api-key",
            config={"location": "Germany"},
        )


def test_build_serper_provider_requires_api_key() -> None:
    """Test that Serper provider requires an API key."""
    with pytest.raises(ValueError, match="API key is required"):
        build_search_provider_from_config(
            provider_type=WebSearchProviderType.SERPER,
            api_key=None,
            config={},
        )


def test_build_google_pse_provider_requires_api_key() -> None:
    """Test that Google PSE provider requires an API key."""
    with pytest.raises(ValueError, match="API key is required"):
        build_search_provider_from_config(
            provider_type=WebSearchProviderType.GOOGLE_PSE,
            api_key=None,
            config={"search_engine_id": "test-cx"},
        )


def test_build_google_pse_provider_requires_search_engine_id() -> None:
    """Test that Google PSE provider requires a search engine ID."""
    with pytest.raises(ValueError, match="search engine id"):
        build_search_provider_from_config(
            provider_type=WebSearchProviderType.GOOGLE_PSE,
            api_key="test-api-key",
            config={},
        )
