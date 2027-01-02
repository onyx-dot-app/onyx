from typing import Any

from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import RequestException, Timeout

from onyx.configs.app_configs import REQUEST_TIMEOUT_SECONDS
from onyx.connectors.exceptions import SourceApiError
from onyx.connectors.outbound_http import connector_http_session
from onyx.utils.logger import setup_logger

logger = setup_logger()


class OutlineClientRequestFailedError(SourceApiError):
    """A failed request to the Outline API. ``status`` is None when Outline
    gave no answer."""

    def __init__(self, status: int | None, error: str) -> None:
        self.error = error
        super().__init__(
            f"Outline Client request failed with status {status}: {error}",
            status_code=status,
        )


class OutlineApiClient:
    """Client for interacting with the Outline API. Handles authentication and making HTTP requests."""

    def __init__(
        self,
        api_token: str,
        base_url: str,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_token = api_token
        self.session = connector_http_session()

    def post(self, endpoint: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        if data is None:
            data = {}
        url: str = self._build_url(endpoint)
        headers = self._build_headers()

        try:
            response = self.session.post(
                url, headers=headers, json=data, timeout=REQUEST_TIMEOUT_SECONDS
            )
        except Timeout as e:
            raise OutlineClientRequestFailedError(
                None,
                f"Request timed out - server did not respond within {REQUEST_TIMEOUT_SECONDS} seconds",
            ) from e
        except RequestsConnectionError as e:
            raise OutlineClientRequestFailedError(
                None, f"Connection error - unable to reach Outline server: {e}"
            ) from e
        except RequestException as e:
            raise OutlineClientRequestFailedError(
                None, f"Network error occurred: {e}"
            ) from e

        if response.status_code >= 300:
            logger.warning(
                "Outline request failed: status=%s body=%s",
                response.status_code,
                response.text[:1000],
            )
            raise OutlineClientRequestFailedError(response.status_code, response.reason)

        try:
            return response.json()
        except Exception:
            logger.warning(
                "Outline returned invalid JSON: %s", response.text[:1000], exc_info=True
            )
            raise OutlineClientRequestFailedError(
                response.status_code,
                "Response was successful but contained invalid JSON",
            )

    def _build_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _build_url(self, endpoint: str) -> str:
        return self.base_url.rstrip("/") + "/api/" + endpoint.lstrip("/")

    def build_app_url(self, endpoint: str) -> str:
        return self.base_url.rstrip("/") + "/" + endpoint.lstrip("/")
