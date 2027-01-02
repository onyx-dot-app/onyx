from typing import Any

from onyx.configs.app_configs import REQUEST_TIMEOUT_SECONDS
from onyx.connectors.exceptions import SourceApiError
from onyx.connectors.outbound_http import connector_http_session
from onyx.utils.logger import setup_logger

logger = setup_logger()


class BookStackClientRequestFailedError(SourceApiError):
    def __init__(self, status: int, error: str) -> None:
        self.error = error
        super().__init__(
            "BookStack Client request failed with status {status}: {error}".format(
                status=status, error=error
            ),
            status_code=status,
        )


class BookStackApiClient:
    def __init__(
        self,
        base_url: str,
        token_id: str,
        token_secret: str,
    ) -> None:
        self.base_url = base_url
        self.token_id = token_id
        self.token_secret = token_secret
        self.session = connector_http_session()

    def get(self, endpoint: str, params: dict[str, str]) -> dict[str, Any]:
        url: str = self._build_url(endpoint)
        headers = self._build_headers()
        response = self.session.get(
            url, headers=headers, params=params, timeout=REQUEST_TIMEOUT_SECONDS
        )

        try:
            json = response.json()
        except Exception:
            json = {}

        if response.status_code >= 300:
            logger.warning(
                "BookStack request failed: status=%s body=%s",
                response.status_code,
                json.get("error", {}).get("message", ""),
            )
            raise BookStackClientRequestFailedError(
                response.status_code, response.reason
            )

        return json

    def _build_headers(self) -> dict[str, str]:
        auth = "Token " + self.token_id + ":" + self.token_secret
        return {
            "Authorization": auth,
            "Accept": "application/json",
        }

    def _build_url(self, endpoint: str) -> str:
        return self.base_url.rstrip("/") + "/api/" + endpoint.lstrip("/")

    def build_app_url(self, endpoint: str) -> str:
        return self.base_url.rstrip("/") + "/" + endpoint.lstrip("/")
