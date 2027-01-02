import httpx2
import pytest

from tests.integration.common_utils.constants import (
    MOCK_CONNECTOR_SERVER_HOST,
    MOCK_CONNECTOR_SERVER_PORT,
)


@pytest.fixture
def mock_server_client() -> httpx2.Client:
    print(
        f"Initializing mock server client with host: {MOCK_CONNECTOR_SERVER_HOST} and port: {MOCK_CONNECTOR_SERVER_PORT}"
    )
    return httpx2.Client(
        base_url=f"http://{MOCK_CONNECTOR_SERVER_HOST}:{MOCK_CONNECTOR_SERVER_PORT}",
        timeout=5.0,
    )
