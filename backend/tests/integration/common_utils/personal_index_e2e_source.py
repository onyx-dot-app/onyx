"""The mock connector server for the personal index end-to-end tests of the
content pair: a subprocess on a free port, and its controls. Admin
documents go through ``/set-behavior``; each user's token gets its own slim
listing and re-check answers."""

import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

from onyx.configs.constants import DocumentSource
from onyx.connectors.mock_connector.connector import MockConnectorCheckpoint
from onyx.connectors.models import Document, TextSection
from tests.integration.common_utils.personal_index_e2e import poll

_SERVER_DIR = Path(__file__).resolve().parent.parent / "mock_services"


def start_mock_connector_server() -> tuple[subprocess.Popen[bytes], str, int]:
    """Starts the mock connector server on a free loopback port and waits
    until it answers. Returns the process, the host and the port."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "mock_connector_server.main:app",
                "--app-dir",
                str(_SERVER_DIR),
                "--fd",
                str(sock.fileno()),
                "--log-level",
                "warning",
            ],
            pass_fds=[sock.fileno()],
        )

    def healthy() -> bool:
        if process.poll() is not None:
            raise RuntimeError("The mock connector server exited during startup")
        try:
            return httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).is_success
        except httpx.HTTPError:
            return False

    poll(healthy, bool, "The mock connector server did not start", timeout_s=60)
    return process, "127.0.0.1", port


def make_document(doc_id: str, text: str) -> Document:
    return Document(
        id=doc_id,
        sections=[TextSection(text=text, link=f"https://mock.test/{doc_id}")],
        source=DocumentSource.MOCK_CONNECTOR,
        semantic_identifier=doc_id,
        metadata={},
    )


def _yields(documents: list[Document]) -> list[dict[str, Any]]:
    return [
        {
            "documents": [doc.model_dump(mode="json") for doc in documents],
            "checkpoint": MockConnectorCheckpoint(has_more=False).model_dump(
                mode="json"
            ),
            "failures": [],
        }
    ]


class MockSource:
    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self.http = httpx.Client(base_url=f"http://{host}:{port}", timeout=30)

    def _post(self, path: str, body: Any = None) -> Any:
        response = self.http.post(path, json=body)
        response.raise_for_status()
        return response.json() if response.content else None

    def reset(self) -> None:
        self._post("/reset")
        self._post("/personal-index/reset")

    def set_admin_documents(self, documents: list[Document]) -> None:
        """The content pair's next index run reads these."""
        self._post("/set-behavior", _yields(documents))

    def set_listing(
        self,
        token: str,
        ids: list[str],
        *,
        hold: bool = False,
        fail: bool = False,
    ) -> None:
        self._post(
            "/personal-index/set-listing",
            {"token": token, "ids": ids, "hold": hold, "fail": fail},
        )

    def release(self, token: str) -> None:
        self._post("/personal-index/release", {"token": token})

    def set_access(
        self,
        token: str,
        results: dict[str, str],
        *,
        default: str = "GRANTED",
    ) -> None:
        self._post(
            "/personal-index/set-access",
            {"token": token, "results": results, "default": default},
        )

    def check_calls(self, token: str) -> list[list[str]]:
        response = self.http.get(
            "/personal-index/calls", params={"token": token, "kind": "document"}
        )
        response.raise_for_status()
        return response.json()

    def checked_ids(self, token: str) -> list[str]:
        return [doc_id for batch in self.check_calls(token) for doc_id in batch]

    def listing_calls(self, token: str) -> int:
        response = self.http.get(
            "/personal-index/listing-calls", params={"token": token}
        )
        response.raise_for_status()
        return int(response.json())

    def content_fetches(self, token: str = "") -> dict[str, int]:
        response = self.http.get(
            "/personal-index/content-fetches", params={"token": token}
        )
        response.raise_for_status()
        return response.json()
