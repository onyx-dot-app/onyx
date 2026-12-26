from shared_configs.enums import WebContentProviderType
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser


class TestOnyxWebCrawler:
    """
    Integration tests for the Onyx web crawler functionality.

    These tests verify that the built-in crawler can fetch and parse
    content from public websites correctly.
    """

    def test_handles_nonexistent_domain(self, admin_user: DATestUser) -> None:
        """Test that the crawler handles non-existent domains gracefully."""
        response = client.post(
            f"{API_SERVER_URL}/web-search/open-urls",
            json={"urls": ["https://this-domain-definitely-does-not-exist-12345.com/"]},
            headers=admin_user.headers,
        )
        assert response.status_code == 200, response.text
        data = response.json()

        assert data["provider_type"] == WebContentProviderType.ONYX_WEB_CRAWLER.value

        # The API filters out docs with no title/content, so unreachable domains return no results
        assert data["results"] == []

    def test_handles_404_page(self, admin_user: DATestUser) -> None:
        """Test that the crawler surfaces a 404 page's body to the LLM.

        Some "soft 404" pages (like example.com's, which returns HTTP 404 but
        still serves the standard Example Domain HTML body) carry useful
        signal. We deliberately surface the parsed content so the LLM can see
        what the URL actually returned, rather than silently dropping it.
        """
        url = "https://example.com/this-page-does-not-exist-12345"
        response = client.post(
            f"{API_SERVER_URL}/web-search/open-urls",
            json={"urls": [url]},
            headers=admin_user.headers,
        )
        assert response.status_code == 200, response.text
        data = response.json()

        assert data["provider_type"] == WebContentProviderType.ONYX_WEB_CRAWLER.value
        assert len(data["results"]) == 1

        result = data["results"][0]
        assert result["unique_identifier_to_strip_away"] == url
        assert result["content"].strip(), "Expected non-empty content for soft-404 page"

    def test_https_url_with_path(self, admin_user: DATestUser) -> None:
        """Test that the crawler handles HTTPS URLs with paths correctly."""
        response = client.post(
            f"{API_SERVER_URL}/web-search/open-urls",
            json={"urls": ["https://www.iana.org/about"]},
            headers=admin_user.headers,
        )
        assert response.status_code == 200, response.text
        data = response.json()

        assert len(data["results"]) == 1
        result = data["results"][0]
        assert "content" in result
