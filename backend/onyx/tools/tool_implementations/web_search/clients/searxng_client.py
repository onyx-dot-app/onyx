import requests

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.security.models import configured_server_ssrf_params
from onyx.tools.tool_implementations.web_search.models import (
    WebSearchProvider,
    WebSearchResult,
)
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder
from onyx.utils.url import SSRFException, mount_ssrf_guard

logger = setup_logger()

_SEARXNG_TIMEOUT_SECONDS = (5, 30)


class SearXNGClient(WebSearchProvider):
    def __init__(
        self,
        searxng_base_url: str,
        num_results: int = 10,
    ) -> None:
        logger.debug("Initializing SearXNGClient with base URL: %s", searxng_base_url)
        self._searxng_base_url = searxng_base_url
        self._num_results = num_results
        self._session = mount_ssrf_guard(
            requests.Session(), configured_server_ssrf_params(allow_loopback=True)
        )

    @retry_builder(tries=3, delay=1, backoff=2)
    def search(self, query: str) -> list[WebSearchResult]:
        payload = {
            "q": query,
            "format": "json",
        }
        logger.debug(
            "Searching with payload: %s to %s/search", payload, self._searxng_base_url
        )
        response = self._session.post(
            f"{self._searxng_base_url}/search",
            data=payload,
            timeout=_SEARXNG_TIMEOUT_SECONDS,
        )
        response.raise_for_status()

        results = response.json()
        result_list = results.get("results", [])
        # SearXNG doesn't support limiting results via API parameters,
        # so we limit client-side after receiving the response
        limited_results = result_list[: self._num_results]
        return [
            WebSearchResult(
                title=result["title"],
                link=result["url"],
                snippet=result["content"],
            )
            for result in limited_results
        ]

    def test_connection(self) -> dict[str, str]:
        try:
            logger.debug("Testing connection to %s/config", self._searxng_base_url)
            response = self._session.get(
                f"{self._searxng_base_url}/config",
                timeout=_SEARXNG_TIMEOUT_SECONDS,
            )
            logger.debug("Response: %s, text: %s", response.status_code, response.text)
            response.raise_for_status()
        except requests.HTTPError as e:
            status_code = e.response.status_code
            logger.debug(
                "HTTPError: status_code=%s, e.response=%s, error=%s",
                status_code,
                e.response.status_code if e.response else None,
                e,
            )
            if status_code == 429:
                raise OnyxError(
                    OnyxErrorCode.BAD_REQUEST,
                    "This SearXNG instance does not allow API requests. "
                    "Use a private instance and configure it to allow bots.",
                ) from e
            elif status_code == 404:
                raise OnyxError(
                    OnyxErrorCode.BAD_REQUEST,
                    "This SearXNG instance was not found. Please check the URL and try again.",
                ) from e
            else:
                raise OnyxError(
                    OnyxErrorCode.BAD_REQUEST,
                    f"SearXNG connection failed (status {status_code}): {str(e)}",
                ) from e
        except SSRFException as e:
            raise OnyxError(
                OnyxErrorCode.BAD_REQUEST, f"Invalid SearXNG URL: {e}"
            ) from e

        # Not a sure way to check if this is a SearXNG instance as opposed to some other website that
        # happens to have a /config endpoint containing a "brand" key with a "GIT_URL" key with value
        # "https://github.com/searxng/searxng". I don't think that would happen by coincidence, so I
        # think this is a good enough check for now. I'm open for suggestions on improvements.
        config = response.json()
        if (
            config.get("brand", {}).get("GIT_URL")
            != "https://github.com/searxng/searxng"
        ):
            raise OnyxError(
                OnyxErrorCode.BAD_REQUEST,
                "This does not appear to be a SearXNG instance. Please check the URL and try again.",
            )

        # Test that JSON mode is enabled by performing a simple search
        self._test_json_mode()

        logger.info("Web search provider test succeeded for SearXNG.")
        return {"status": "ok"}

    def _test_json_mode(self) -> None:
        """Test that JSON format is enabled in SearXNG settings.

        SearXNG requires JSON format to be explicitly enabled in settings.yml.
        If it's not enabled, the search endpoint returns a 403.
        """
        try:
            payload = {
                "q": "test",
                "format": "json",
            }
            response = self._session.post(
                f"{self._searxng_base_url}/search",
                data=payload,
                timeout=5,
            )
            response.raise_for_status()
        except requests.HTTPError as e:
            status_code = e.response.status_code if e.response is not None else None
            if status_code == 403:
                raise OnyxError(
                    OnyxErrorCode.BAD_REQUEST,
                    "Got a 403 response when trying to reach SearXNG. This likely means that "
                    "JSON format is not enabled on this SearXNG instance. "
                    "Please enable JSON format in your SearXNG settings.yml file by adding "
                    "'json' to the 'search.formats' list.",
                ) from e
            raise OnyxError(
                OnyxErrorCode.BAD_REQUEST,
                f"Failed to test search on SearXNG instance (status {status_code}): {str(e)}",
            ) from e
