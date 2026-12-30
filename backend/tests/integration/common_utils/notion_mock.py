"""The Notion personal index in integration tests (plan notion.md section
9): the mock Notion server in this process, a Notion index-only integration
with the Onyx preset, real sign-ins through the mock's OAuth, a Notion
template with an admin content credential, and a chat search.

The API runs in the test process, and the Celery workers start after
collection. A test module calls ``route_workers_to_mock`` at import, so the
workers send their Notion calls to the mock too."""

import os
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import pytest
import uvicorn
from pydantic import BaseModel, ConfigDict
from scripts.benchmark_google_drive_connector import free_port
from sqlalchemy import select
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_result,
    stop_after_delay,
    wait_fixed,
)

from onyx.configs.constants import DocumentSource
from onyx.db.connector_credential_pair import get_connector_credential_pair_from_id
from onyx.db.document import get_documents_for_cc_pair
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IndexingStatus
from onyx.db.models import Document, IndexAttempt
from onyx.db.personal_index import get_content_pair
from onyx.db.search_settings import get_current_search_settings
from onyx.document_index.opensearch.client import OpenSearchIndexClient
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.credential import CredentialManager
from tests.integration.common_utils.managers.mock_llm import (
    MockLLMScript,
    tool_call_reply,
)
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)
from tests.integration.mock_services.mock_notion_server.mock_notion.app import app
from tests.integration.mock_services.mock_notion_server.mock_notion.patch_onyx import (
    point_onyx_at_mock,
    route_new_processes_to_mock,
)

WAIT_S = 180
MOCK_CLIENT_ID = "mock-notion-client"
MOCK_CLIENT_SECRET = "mock-notion-secret"
# The content credential's token: the mock's internal integration.
ADMIN_TOKEN = "secret_pi_notion_admin"

# Chosen at import, so the workers that start after collection get the URL.
MOCK_NOTION_URL = f"http://127.0.0.1:{free_port()}"


def ee_tests_on() -> bool:
    return os.environ.get("RUN_EE_TESTS", "").lower() == "true"


def route_workers_to_mock() -> None:
    """Only when the module runs: a skipped module must not send the
    workers' Notion calls to a port with no server."""
    if ee_tests_on():
        route_new_processes_to_mock(MOCK_NOTION_URL)


@contextmanager
def running_mock_notion() -> Iterator[str]:
    """Serves the mock at ``MOCK_NOTION_URL`` in a thread, and points this
    process's Notion connector at it."""
    port = int(MOCK_NOTION_URL.rsplit(":", 1)[1])
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        poll(
            lambda: _healthy(MOCK_NOTION_URL),
            bool,
            "The mock Notion server did not start",
            timeout_s=30,
        )
        with point_onyx_at_mock(MOCK_NOTION_URL):
            yield MOCK_NOTION_URL
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def _healthy(url: str) -> bool:
    try:
        return httpx.get(f"{url}/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def poll[T](
    read: Callable[[], T],
    done: Callable[[T], bool],
    message: str,
    *,
    timeout_s: float = WAIT_S,
) -> T:
    def fail(_: RetryCallState) -> T:
        pytest.fail(message)

    retrying = Retrying(
        retry=retry_if_result(lambda value: not done(value)),
        stop=stop_after_delay(timeout_s),
        wait=wait_fixed(1),
        retry_error_callback=fail,
    )
    return retrying(read)


def normalize_id(notion_id: str) -> str:
    """Notion takes ids with or without dashes."""
    return notion_id.replace("-", "").lower()


class MockNotion:
    """The mock's control routes (its README)."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.http = httpx.Client(base_url=url, timeout=30)

    def _post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        response = self.http.post(path, json=body or {})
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

    def next_grant(self, member_id: str, page_ids: list[str]) -> None:
        self._post(
            "/_mock/oauth/next-grant", {"member_id": member_id, "page_ids": page_ids}
        )

    def admin_connection(self, shared_ids: list[str]) -> None:
        """The internal integration that the content credential holds."""
        self._post(
            "/_mock/connections",
            {
                "kind": "internal",
                "member_id": None,
                "shared_ids": shared_ids,
                "access_token": ADMIN_TOKEN,
            },
        )

    def member_token(self, member_id: str) -> str:
        """The current access token of the member's public connection."""
        response = self.http.get("/_mock/state")
        response.raise_for_status()
        for connection in response.json()["connections"]:
            if connection["kind"] == "public" and connection["member_id"] == member_id:
                return connection["access_token"]
        raise AssertionError(f"{member_id} has no connection")

    def shares(
        self, token: str, *, add: Sequence[str] = (), remove: Sequence[str] = ()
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

    def revoke(self, token: str) -> None:
        self._post(f"/_mock/tokens/{token}/revoke")

    def faults(self, *rules: dict[str, Any]) -> None:
        self._post("/_mock/faults", {"rules": list(rules)})

    def clear_faults(self) -> None:
        self.http.delete("/_mock/faults").raise_for_status()

    def stats(self, member_id: str) -> dict[str, Any]:
        """The calls of the member's connection: ``total``, ``rate_limited``,
        ``by_route``, ``calls``."""
        response = self.http.get("/_mock/stats", params={"member_id": member_id})
        response.raise_for_status()
        connections = response.json()["connections"]
        return connections[0] if connections else {"total": 0, "by_route": {}}

    def admin_stats(self) -> dict[str, Any]:
        response = self.http.get("/_mock/stats", params={"token": ADMIN_TOKEN})
        response.raise_for_status()
        connections = response.json()["connections"]
        return connections[0] if connections else {"total": 0, "by_route": {}}

    def reset_stats(self) -> None:
        self._post("/_mock/stats/reset")


@contextmanager
def ssrf_protection_disabled(admin: DATestUser) -> Iterator[None]:
    """The mock is http on loopback: a manual OAuth client may use it only
    while SSRF protection is Disabled. Gives back the admin's level."""
    url = f"{API_SERVER_URL}/admin/security"
    before = client.get(url, headers=admin.headers)
    before.raise_for_status()
    client.put(
        url, json={"ssrf_protection_level": "disabled"}, headers=admin.headers
    ).raise_for_status()
    try:
        yield
    finally:
        client.put(
            url,
            json={"ssrf_protection_level": before.json()["ssrf_protection_level"]},
            headers=admin.headers,
        ).raise_for_status()


def create_notion_integration(admin: DATestUser, mock_url: str) -> int:
    """A Notion index-only integration from the Onyx preset, with the mock's
    URLs entered over the preset's. Each user can connect it."""
    response = client.post(
        f"{API_SERVER_URL}/admin/integrations",
        json={
            "name": f"Notion index {uuid4().hex[:6]}",
            "auth_mode": "individual",
            "auth_method": "oauth2",
            "state": "available",
            "config": {"shape": "index_only", "source": "notion"},
            "oauth_client": {
                "provider_mode": "manual",
                "authorization_url": f"{mock_url}/v1/oauth/authorize",
                "token_url": f"{mock_url}/v1/oauth/token",
                "client_id": MOCK_CLIENT_ID,
                "client_secret": MOCK_CLIENT_SECRET,
            },
        },
        headers=admin.headers,
    )
    response.raise_for_status()
    body = response.json()
    assert body["config"] == {"shape": "index_only", "source": None}, body
    return body["id"]


class NotionTemplate(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    admin: DATestUser
    integration_id: int
    template_id: int
    content_pair_id: int


def create_notion_template(
    admin: DATestUser, integration_id: int, *, relist_freq: int | None = None
) -> NotionTemplate:
    """A Notion template whose content pair reads with the mock's internal
    integration (``MockNotion.admin_connection`` first), and waits for the
    content pair's first index."""
    credential = CredentialManager.create(
        user_performing_action=admin,
        credential_json={"notion_integration_token": ADMIN_TOKEN},
        source=DocumentSource.NOTION,
        name=f"pi-notion-admin-{uuid4().hex[:6]}",
    )
    response = client.post(
        f"{API_SERVER_URL}/manage/admin/personal-index/templates",
        json={
            "name": f"pi-notion-{uuid4().hex[:8]}",
            "source": "notion",
            "input_type": "poll",
            "connector_specific_config": {},
            "integration_id": integration_id,
            "connect_public": True,
            "content_credential_id": credential.id,
            "relist_freq": relist_freq,
        },
        headers=admin.headers,
    )
    response.raise_for_status()
    template_id = response.json()["connector_id"]
    with get_session_with_current_tenant() as db_session:
        content_pair = get_content_pair(db_session, template_id)
        assert content_pair is not None
        content_pair_id = content_pair.id
    wait_for_successful_attempts(content_pair_id, 1)
    return NotionTemplate(
        admin=admin,
        integration_id=integration_id,
        template_id=template_id,
        content_pair_id=content_pair_id,
    )


def successful_attempts(pair_id: int) -> int:
    with get_session_with_current_tenant() as db_session:
        return len(
            db_session.scalars(
                select(IndexAttempt.id).where(
                    IndexAttempt.connector_credential_pair_id == pair_id,
                    IndexAttempt.status == IndexingStatus.SUCCESS,
                )
            ).all()
        )


def wait_for_successful_attempts(pair_id: int, count: int) -> None:
    poll(
        lambda: successful_attempts(pair_id),
        lambda done: done >= count,
        f"Pair {pair_id} did not finish {count} successful attempts",
    )
    wait_for_metadata_sync(pair_id)


def wait_for_metadata_sync(pair_id: int) -> None:
    """A page that another pair indexed first gets this pair's row with no
    new chunks; the metadata sync then writes the user's access to them."""

    def unsynced() -> list[str]:
        with get_session_with_current_tenant() as db_session:
            return [
                document.id
                for document in get_documents_for_cc_pair(db_session, pair_id)
                if document.last_modified is not None
                and (
                    document.last_synced is None
                    or document.last_synced < document.last_modified
                )
            ]

    poll(
        unsynced,
        lambda ids: not ids,
        f"The metadata sync did not write the access of pair {pair_id}",
    )
    refresh_search_index()


def refresh_search_index() -> None:
    """The index writes and the metadata sync's bulk update do not refresh
    the OpenSearch index: make them searchable before a test searches."""
    with get_session_with_current_tenant() as db_session:
        index_name = get_current_search_settings(db_session).index_name
    OpenSearchIndexClient(index_name=index_name).refresh_index()


def _connect(template_id: int, user: DATestUser) -> dict[str, Any]:
    response = client.post(
        f"{API_SERVER_URL}/personal-index/templates/{template_id}/connect",
        json={},
        headers=user.headers,
    )
    response.raise_for_status()
    return response.json()


def finish_sign_in(
    mock: MockNotion,
    user: DATestUser,
    authorization_url: str,
    member_id: str,
    page_ids: list[str],
) -> None:
    """The page picker shares ``page_ids``; the browser follows the mock's
    redirect to the Onyx callback page, which posts the code."""
    assert authorization_url.startswith(mock.url), authorization_url
    mock.next_grant(member_id, page_ids)
    redirect = httpx.get(authorization_url, follow_redirects=False, timeout=30)
    assert redirect.status_code == 302, redirect.text
    query = parse_qs(urlparse(redirect.headers["location"]).query)
    response = client.post(
        f"{API_SERVER_URL}/integrations/oauth/callback",
        json={"code": query["code"][0], "state": query["state"][0]},
        headers=user.headers,
    )
    response.raise_for_status()


def sign_in_and_connect(
    mock: MockNotion,
    template: NotionTemplate,
    user: DATestUser,
    member_id: str,
    page_ids: list[str],
) -> int:
    """Connect starts a sign-in; the sign-in connects the template. Returns
    the user pair id."""
    started = _connect(template.template_id, user)
    assert started["state"] == "sign_in_required", started
    finish_sign_in(mock, user, started["authorization_url"], member_id, page_ids)
    connected = _connect(template.template_id, user)
    assert connected["state"] == "connected", connected
    return connected["cc_pair_id"]


def start_reconnect(template_id: int, user: DATestUser) -> str:
    """Connect on a template that needs a reconnect starts a new sign-in.
    Returns its authorization URL."""
    started = _connect(template_id, user)
    assert started["state"] == "sign_in_required", started
    return started["authorization_url"]


def member_template_state(template_id: int, user: DATestUser) -> str:
    response = client.get(
        f"{API_SERVER_URL}/personal-index/templates", headers=user.headers
    )
    response.raise_for_status()
    for template in response.json():
        if template["connector_id"] == template_id:
            return template["state"]
    raise AssertionError(f"Template {template_id} is not listed for the user")


def pair_page_ids(pair_id: int) -> set[str]:
    """The normalized Notion page id of each document that the pair holds."""
    with get_session_with_current_tenant() as db_session:
        return {
            normalize_id(document.id)
            for document in get_documents_for_cc_pair(db_session, pair_id)
        }


def document_exists(document_id: str) -> bool:
    with get_session_with_current_tenant() as db_session:
        return db_session.get(Document, document_id) is not None


def pair_exists(pair_id: int) -> bool:
    with get_session_with_current_tenant() as db_session:
        return get_connector_credential_pair_from_id(db_session, pair_id) is not None


class SearchResult(BaseModel):
    page_ids: set[str]
    notices: list[dict[str, Any]]

    def reasons(self) -> list[str]:
        return [notice["reason"] for notice in self.notices]


def search(mock_llm: MockLLMScript, user: DATestUser, query: str) -> SearchResult:
    """One chat turn in a new chat session in which the model searches for
    ``query``. Returns the normalized Notion page ids of the search step and
    its personal index notices."""
    tag = f"pi-notion-{uuid4().hex[:12]}"
    call = ToolCall(
        id=f"call_{tag.replace('-', '_')}",
        name="internal_search",
        arguments={"queries": [query]},
    )
    mock_llm.conversation(
        tag,
        tool_call_reply(call, tool_choice="auto"),
        Reply(text="Done.", conditions=RequestConditions(has_results_for=[call.id])),
        conditions=RequestConditions(prompt_contains=[tag]),
    )
    chat_session = ChatSessionManager.create(user_performing_action=user)
    response = ChatSessionManager.send_message(
        chat_session_id=chat_session.id,
        message=f"{tag}: find {query}",
        user_performing_action=user,
    )
    assert response.error is None, response.error
    objects = [packet["obj"] for packet in response.packets]
    page_ids = {
        normalize_id(document["document_id"])
        for obj in objects
        if obj.get("type") == "search_tool_documents_delta"
        for document in obj["documents"]
        if document["source_type"] == DocumentSource.NOTION.value
    }
    filter_deltas = [
        obj for obj in objects if obj.get("type") == "search_tool_filter_delta"
    ]
    notices = filter_deltas[-1].get("recheck_notices", []) if filter_deltas else []
    return SearchResult(page_ids=page_ids, notices=notices)
