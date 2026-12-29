"""Helpers for Notion tests that run against the mock Notion server
(personal index): a server on a local port, a control client and a token
source that reads no database."""

import socket
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import httpx
import uvicorn

from onyx.connectors.personal_index.models import IntegrationAccessToken
from onyx.connectors.personal_index.token_source import IntegrationTokenSource
from tests.integration.mock_services.mock_notion_server.mock_notion.app import app
from tests.integration.mock_services.mock_notion_server.mock_notion.patch_onyx import (
    point_onyx_at_mock,
)


@contextmanager
def running_mock_notion() -> Iterator[str]:
    """Serves the mock on a free local port and points Onyx's Notion gateway
    at it. The socket listens before the server starts, so a client can
    connect at once: the kernel queues the connection until the server
    accepts it."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    try:
        with point_onyx_at_mock(url):
            yield url
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


class MockNotion:
    """The mock's control routes (see the mock's README)."""

    def __init__(self, url: str) -> None:
        self.url = url
        self._client = httpx.Client(base_url=url, timeout=30)

    def _post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        response = self._client.post(path, json=body or {})
        response.raise_for_status()
        return response.json()

    def reset(self) -> None:
        self._post("/_mock/reset")

    def load(self, corpus: dict[str, Any]) -> dict[str, Any]:
        return self._post("/_mock/corpus", {"corpus": corpus})

    def generate(self, **spec: Any) -> dict[str, Any]:
        return self._post("/_mock/corpus", {"generate": spec})

    def settings(self, **values: Any) -> dict[str, Any]:
        return self._post("/_mock/settings", values)

    def connect(
        self,
        member_id: str | None,
        shared_ids: list[str],
        *,
        kind: str = "public",
        access_token: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        return self._post(
            "/_mock/connections",
            {
                "kind": kind,
                "member_id": member_id,
                "shared_ids": shared_ids,
                "access_token": access_token,
                "force": force,
            },
        )

    def shares(
        self,
        token: str,
        *,
        add: Sequence[str] = (),
        remove: Sequence[str] = (),
    ) -> None:
        self._post(
            f"/_mock/connections/{token}/shares",
            {"add": list(add), "remove": list(remove)},
        )

    def member_access(
        self, member_id: str, object_ids: list[str], level: str | None
    ) -> None:
        self._post(
            f"/_mock/members/{member_id}/access",
            {"object_ids": object_ids, "level": level},
        )

    def edit(self, object_id: str, **changes: Any) -> dict[str, Any]:
        return self._post(f"/_mock/objects/{object_id}", changes)

    def revoke(self, token: str) -> None:
        self._post(f"/_mock/tokens/{token}/revoke")

    def faults(self, *rules: dict[str, Any]) -> None:
        self._post("/_mock/faults", {"rules": list(rules)})

    def clear_faults(self) -> None:
        self._client.delete("/_mock/faults").raise_for_status()

    def refresh(self, refresh_token: str) -> dict[str, Any]:
        response = self._client.post(
            "/v1/oauth/token",
            json={"grant_type": "refresh_token", "refresh_token": refresh_token},
            auth=("mock-notion-client", "mock-notion-secret"),
        )
        response.raise_for_status()
        return response.json()

    def stats(self, token: str) -> dict[str, Any]:
        response = self._client.get("/_mock/stats", params={"token": token})
        response.raise_for_status()
        connections = response.json()["connections"]
        return connections[0] if connections else {"total": 0, "by_route": {}}

    def reset_stats(self) -> None:
        self._post("/_mock/stats/reset")


class FakeTokenSource(IntegrationTokenSource):
    """A personal index token source that reads no database. Tests change
    ``access_token`` to act as a refresh by another worker; ``reads`` counts
    the reads."""

    def __init__(
        self,
        access_token: str,
        *,
        integration_id: int = 1,
        expires_at: datetime | None = None,
    ) -> None:
        self.access_token = access_token
        self.expires_at = expires_at
        self._integration_id = integration_id
        self.reads = 0

    @property
    def integration_id(self) -> int:
        return self._integration_id

    def get_access_token(self) -> IntegrationAccessToken:
        self.reads += 1
        return IntegrationAccessToken(
            access_token=self.access_token, expires_at=self.expires_at
        )
