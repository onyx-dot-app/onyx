"""Personal index end-to-end helpers: the mock Google Drive server's
controls, a Drive integration that signs in through Onyx's real OAuth routes
against the mock, Drive templates, and the waits and searches that the
end-to-end tests share.

A test plays the browser: it reads the authorization URL that Onyx returns,
sends the same query to the mock's authorization endpoint with the user's
consent, and posts the code and state that come back to Onyx's callback."""

import json
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, urlparse
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update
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
from onyx.db.enums import AccessType, IndexingStatus
from onyx.db.models import (
    ConnectorCredentialPair,
    Document,
    IndexAttempt,
    IntegrationConnection,
    IntegrationOAuthClient,
)
from onyx.db.search_settings import get_current_search_settings
from onyx.document_index.opensearch.client import OpenSearchIndexClient
from onyx.redis.redis_pool import get_redis_client
from shared_configs.contextvars import get_current_tenant_id
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.credential import CredentialManager
from tests.integration.common_utils.managers.index_attempt import IndexAttemptManager
from tests.integration.common_utils.managers.mock_llm import (
    MockLLMScript,
    tool_call_reply,
)
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestCCPair, DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)

SCOPE_PREFIX = "https://www.googleapis.com/auth/"
DRIVE = SCOPE_PREFIX + "drive"
DRIVE_READONLY = SCOPE_PREFIX + "drive.readonly"
FOLDER_MIME = "application/vnd.google-apps.folder"
# The mock's one web client (mock_gdrive/settings.py OAuthSettings).
MOCK_CLIENT_ID = "mock-drive-client.apps.googleusercontent.com"
MOCK_CLIENT_SECRET = "mock-drive-client-secret"
# The integration keeps Google's own authorization URL, as in production, so
# Onyx treats it as Google's. Only the browser goes there; the test sends the
# same query to the mock.
GOOGLE_AUTHORIZATION_URL = "https://accounts.google.com/o/oauth2/v2/auth"
WAIT_S = 180

# Small, with shares between the users. Text files and Google Docs need no
# extraction service.
DEFAULT_CORPUS: dict[str, Any] = {
    "seed": 1,
    "num_users": 5,
    "num_groups": 0,
    "num_shared_drives": 0,
    "files_per_user": 4,
    "folders_per_container": 2,
    "share_fraction": 0.6,
    "shortcut_fraction": 0,
    "mime_weights": {"text/plain": 1.0, "application/vnd.google-apps.document": 1.0},
}


def poll[T](
    read: Callable[[], T],
    done: Callable[[T], bool],
    message: str,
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


class MockDrive:
    """The control endpoints of the mock Drive server."""

    def __init__(self, url: str, http: httpx.Client) -> None:
        self.url = url
        self.http = http

    def _post(self, path: str, body: dict[str, Any] | None = None) -> Any:
        response = self.http.post(path, json=body)
        response.raise_for_status()
        return response.json()

    def regenerate(self, corpus: dict[str, Any]) -> None:
        self._post("/_mock/corpus", corpus)

    def reset_state(self) -> None:
        self._post("/_mock/reset-state")

    def configure(self, patch: dict[str, Any]) -> None:
        self.http.patch("/_mock/config", json=patch).raise_for_status()

    def visible_files(self, email: str) -> set[str]:
        response = self.http.get(f"/_mock/corpus/users/{email}/content-ids")
        response.raise_for_status()
        return set(response.json()["file_ids"])

    def file(self, file_id: str) -> dict[str, Any] | None:
        response = self.http.get(f"/_mock/corpus/files/{file_id}")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()["file"]

    def file_name(self, file_id: str) -> str:
        file = self.file(file_id)
        assert file is not None, file_id
        return str(file["name"]).removesuffix(".txt")

    def content_reads(self, file_id: str) -> int:
        response = self.http.get(f"/_mock/stats/files/{file_id}")
        response.raise_for_status()
        return int(response.json()["content_reads"])

    def set_access(
        self, email: str, file_ids: list[str], access: str, **extra: int
    ) -> None:
        self._post(
            "/_mock/access",
            {"email": email, "file_ids": file_ids, "access": access, **extra},
        )

    def calls(
        self, email: str | None = None, op: str | None = None
    ) -> list[dict[str, Any]]:
        params = {k: v for k, v in (("email", email), ("op", op)) if v is not None}
        response = self.http.get("/_mock/calls", params=params)
        response.raise_for_status()
        return response.json()["calls"]

    def oauth_stats(self) -> dict[str, Any]:
        response = self.http.get("/_mock/oauth/stats")
        response.raise_for_status()
        return response.json()

    def account_stats(self, email: str) -> dict[str, int]:
        return self.oauth_stats()["accounts"].get(email, {})

    def revoke(self, email: str) -> None:
        self._post("/_mock/oauth/revoke", {"email": email})

    def expire(self, email: str) -> None:
        self._post("/_mock/oauth/expire", {"email": email})

    def token_faults(self, count: int, status: int = 503) -> None:
        self._post("/_mock/oauth/token-faults", {"count": count, "status": status})

    def authorize(
        self,
        authorization_url: str,
        *,
        email: str | None = None,
        grant: list[str] | None = None,
        deny: str | None = None,
    ) -> dict[str, str]:
        """The browser at the consent screen: sends the query of Onyx's
        authorization URL to the mock with the user's choice, and returns the
        query of the redirect back to Onyx."""
        query = dict(parse_qsl(urlparse(authorization_url).query))
        if email is not None:
            query["mock_email"] = email
        if grant is not None:
            query["mock_grant"] = " ".join(grant)
        if deny is not None:
            query["mock_deny"] = deny
        response = self.http.get(
            "/o/oauth2/v2/auth", params=query, follow_redirects=False
        )
        assert response.status_code == 302, response.text
        return dict(parse_qsl(urlparse(response.headers["location"]).query))


@contextmanager
def loopback_oauth_allowed(admin: DATestUser) -> Iterator[None]:
    """Onyx calls the token URL and the MCP server of an integration only
    outside private networks. The mock runs on loopback, so the block turns
    SSRF protection off, and puts back the environment default after."""
    _put_security(admin, {"ssrf_protection_level": "disabled"})
    try:
        yield
    finally:
        _put_security(admin, {"ssrf_protection_level": None})


def _put_security(admin: DATestUser, body: dict[str, Any]) -> None:
    response = client.put(
        f"{API_SERVER_URL}/admin/security", json=body, headers=admin.headers
    )
    assert response.status_code == 200, response.text


def create_drive_integration(
    admin: DATestUser,
    drive: MockDrive,
    *,
    scopes: list[str] | None = None,
    name: str | None = None,
) -> int:
    """An individual OAuth integration with the mock's web client, as an
    admin adds Google Drive's MCP server with their own Google client.
    Available to every user. Returns the integration ID."""
    response = client.post(
        f"{API_SERVER_URL}/admin/integrations",
        json={
            "name": name or f"pi-e2e-drive-{uuid4().hex[:8]}",
            "state": "available",
            "auth_mode": "individual",
            "auth_method": "oauth2",
            "oauth_client": {
                "provider_mode": "manual",
                "authorization_url": GOOGLE_AUTHORIZATION_URL,
                # Onyx saves only an https token URL. The row gets the mock's
                # http URL below; the sign-in's MCP client accepts loopback
                # http while SSRF protection is off.
                "token_url": "https://oauth2.googleapis.com/token",
                "scopes": scopes if scopes is not None else [DRIVE_READONLY],
                "additional_params": {"access_type": "offline", "prompt": "consent"},
                "pkce": True,
                "client_id": MOCK_CLIENT_ID,
                "client_secret": MOCK_CLIENT_SECRET,
            },
            "config": {"shape": "mcp_server", "server_url": f"{drive.url}/mcp"},
        },
        headers=admin.headers,
    )
    assert response.status_code == 200, response.text
    integration_id = int(response.json()["id"])
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(IntegrationOAuthClient)
            .where(IntegrationOAuthClient.integration_id == integration_id)
            .values(token_url=f"{drive.url}/token")
        )
        db_session.commit()
    return integration_id


def create_drive_template(
    admin: DATestUser,
    integration_id: int,
    *,
    name: str | None = None,
    connect_public: bool = True,
    group_ids: list[int] | None = None,
    config: dict[str, Any] | None = None,
    prune_freq: int | None = None,
) -> int:
    """A Google Drive template on the integration. Returns the connector
    ID."""
    body: dict[str, Any] = {
        "name": name or f"pi-e2e-drive-{uuid4().hex[:8]}",
        "source": "google_drive",
        "input_type": "poll",
        "connector_specific_config": config
        or {
            "include_my_drives": True,
            "include_files_shared_with_me": True,
            "include_shared_drives": False,
        },
        "integration_id": integration_id,
        "connect_public": connect_public,
    }
    if group_ids is not None:
        body["connect_group_ids"] = group_ids
    if prune_freq is not None:
        body["prune_freq"] = prune_freq
    response = client.post(
        f"{API_SERVER_URL}/manage/admin/personal-index/templates",
        json=body,
        headers=admin.headers,
    )
    assert response.status_code == 200, response.text
    return int(response.json()["connector_id"])


_SYNC_CONFIG = {
    "include_my_drives": True,
    "include_files_shared_with_me": False,
    "include_shared_drives": False,
}


def create_drive_sync_pair(
    admin: DATestUser,
    drive: MockDrive,
    integration_id: int | None = None,
    *,
    search_time_check: bool = False,
    config: dict[str, Any] | None = None,
) -> tuple[int, int]:
    """A SYNC Drive connector on the mock's service account. Returns the
    connector ID and the pair ID."""
    key = drive.http.get("/_mock/service-account-key").json()
    summary = drive.http.get("/_mock/corpus/summary").json()
    name = f"pi-e2e-sync-{uuid4().hex[:8]}"
    credential = CredentialManager.create(
        admin,
        credential_json={
            "google_service_account_key": json.dumps(key),
            "google_primary_admin": summary["admin_email"],
            "authentication_method": "uploaded",
        },
        source=DocumentSource.GOOGLE_DRIVE,
        name=name,
    )
    body: dict[str, Any] = {
        "name": name,
        "source": DocumentSource.GOOGLE_DRIVE.value,
        "input_type": "poll",
        "connector_specific_config": config or _SYNC_CONFIG,
        "access_type": AccessType.SYNC.value,
        "groups": [],
        "search_time_check": search_time_check,
    }
    if search_time_check:
        assert integration_id is not None
        body["integration_id"] = integration_id
    response = client.post(
        f"{API_SERVER_URL}/manage/admin/connector", json=body, headers=admin.headers
    )
    assert response.status_code == 200, response.text
    connector_id = int(response.json()["id"])
    response = client.put(
        f"{API_SERVER_URL}/manage/connector/{connector_id}/credential/{credential.id}",
        json={
            "name": name,
            "access_type": AccessType.SYNC.value,
            "manage_access": [],
            "data_access": None,
        },
        headers=admin.headers,
    )
    assert response.status_code == 200, response.text
    pair_id = int(response.json()["data"])
    wait_for_index(pair_id, admin)
    wait_for_metadata_sync(pair_id)
    return connector_id, pair_id


class ConnectAttempt(BaseModel):
    state: str
    cc_pair_id: int | None = None
    authorization_url: str | None = None


def start_connect(user: DATestUser, template_id: int) -> ConnectAttempt:
    response = client.post(
        f"{API_SERVER_URL}/personal-index/templates/{template_id}/connect",
        json={},
        headers=user.headers,
    )
    assert response.status_code == 200, response.text
    return ConnectAttempt.model_validate(response.json())


def oauth_callback(user: DATestUser, redirect_query: dict[str, str]) -> httpx.Response:
    """Posts the redirect's query to Onyx's callback, as the web page does."""
    return client.post(
        f"{API_SERVER_URL}/integrations/oauth/callback",
        json={
            key: redirect_query[key]
            for key in ("state", "code", "iss", "error", "error_description")
            if key in redirect_query
        },
        headers=user.headers,
    )


def sign_in(
    user: DATestUser,
    drive: MockDrive,
    authorization_url: str,
    email: str,
    *,
    grant: list[str] | None = None,
) -> httpx.Response:
    redirect = drive.authorize(authorization_url, email=email, grant=grant)
    return oauth_callback(user, redirect)


def plugin_sign_in(
    user: DATestUser,
    integration_id: int,
    drive: MockDrive,
    email: str,
    *,
    grant: list[str] | None = None,
) -> httpx.Response:
    """Signs in to the integration as the plugin does (no template)."""
    response = client.post(
        f"{API_SERVER_URL}/integrations/{integration_id}/oauth/start",
        json={},
        headers=user.headers,
    )
    assert response.status_code == 200, response.text
    return sign_in(
        user, drive, response.json()["authorization_url"], email, grant=grant
    )


class ConnectionRow(BaseModel):
    id: int
    status: str
    granted_scopes: list[str] | None


def connection_row(integration_id: int, user: DATestUser) -> ConnectionRow | None:
    with get_session_with_current_tenant() as db_session:
        connection = db_session.scalars(
            select(IntegrationConnection).where(
                IntegrationConnection.integration_id == integration_id,
                IntegrationConnection.user_id == UUID(user.id),
            )
        ).one_or_none()
        if connection is None:
            return None
        return ConnectionRow(
            id=connection.id,
            status=connection.status.value,
            granted_scopes=connection.granted_scopes,
        )


def pair_credential_id(pair_id: int) -> int:
    with get_session_with_current_tenant() as db_session:
        pair = get_connector_credential_pair_from_id(db_session, pair_id)
        assert pair is not None
        return pair.credential_id


def user_pair_ids(template_id: int) -> list[int]:
    with get_session_with_current_tenant() as db_session:
        return list(
            db_session.scalars(
                select(ConnectorCredentialPair.id).where(
                    ConnectorCredentialPair.connector_id == template_id
                )
            )
        )


def member_templates(user: DATestUser) -> dict[int, dict[str, Any]]:
    response = client.get(
        f"{API_SERVER_URL}/personal-index/templates", headers=user.headers
    )
    response.raise_for_status()
    return {template["connector_id"]: template for template in response.json()}


def member_template(user: DATestUser, template_id: int) -> dict[str, Any]:
    template = member_templates(user).get(template_id)
    assert template is not None, f"Template {template_id} is not offered"
    return template


def connect_with_sign_in(
    user: DATestUser,
    template_id: int,
    drive: MockDrive,
    email: str,
    *,
    grant: list[str] | None = None,
) -> int:
    """Connect, sign in at the mock as ``email``, and return the user pair ID
    that the callback created."""
    attempt = start_connect(user, template_id)
    if attempt.state == "sign_in_required":
        assert attempt.authorization_url is not None
        response = sign_in(user, drive, attempt.authorization_url, email, grant=grant)
        assert response.status_code == 200, response.text
        pair_id = member_template(user, template_id)["cc_pair_id"]
    else:
        pair_id = attempt.cc_pair_id
    assert pair_id is not None, attempt
    return int(pair_id)


def wait_for_index(pair_id: int, admin: DATestUser) -> None:
    """Waits for the next index attempt of the pair and checks it
    succeeded."""
    attempt = IndexAttemptManager.wait_for_index_attempt_start(
        cc_pair_id=pair_id, user_performing_action=admin
    )
    IndexAttemptManager.wait_for_index_attempt_completion(
        index_attempt_id=attempt.id, cc_pair_id=pair_id, user_performing_action=admin
    )
    finished = IndexAttemptManager.get_index_attempt_by_id(
        index_attempt_id=attempt.id, cc_pair_id=pair_id, user_performing_action=admin
    )
    assert finished.status == IndexingStatus.SUCCESS, finished.error_msg


def attempt_ids(pair_id: int) -> list[int]:
    with get_session_with_current_tenant() as db_session:
        return list(
            db_session.scalars(
                select(IndexAttempt.id).where(
                    IndexAttempt.connector_credential_pair_id == pair_id
                )
            )
        )


def run_index(
    pair_id: int,
    template_id: int,
    admin: DATestUser,
    *,
    from_beginning: bool = False,
) -> int:
    """Requests one index attempt of the pair; returns its attempt ID after
    it ends."""
    pair = _pair(pair_id, template_id, AccessType.PERSONAL)
    earlier = attempt_ids(pair_id)
    assert CCPairManager.run_once(pair, from_beginning, admin) == 1
    attempt = IndexAttemptManager.wait_for_index_attempt_start(
        cc_pair_id=pair_id,
        user_performing_action=admin,
        index_attempts_to_ignore=earlier,
    )
    IndexAttemptManager.wait_for_index_attempt_completion(
        index_attempt_id=attempt.id, cc_pair_id=pair_id, user_performing_action=admin
    )
    return attempt.id


def _pair(pair_id: int, connector_id: int, access_type: AccessType) -> DATestCCPair:
    return DATestCCPair(
        id=pair_id,
        name="",
        connector_id=connector_id,
        credential_id=pair_credential_id(pair_id),
        access_type=access_type,
        groups=[],
    )


def prune(
    pair_id: int,
    connector_id: int,
    admin: DATestUser,
    access_type: AccessType = AccessType.PERSONAL,
) -> None:
    """Requests one prune of the pair and waits until it ends."""
    pair = _pair(pair_id, connector_id, access_type)
    after = datetime.now(timezone.utc)
    CCPairManager.prune(pair, admin)
    CCPairManager.wait_for_prune(pair, after, admin)


def clear_recheck_cache(include_exclusions: bool = False) -> int:
    """Deletes the cached re-check answers (and the exclusion sets), so the
    next search asks the source again. Returns how many keys it deleted."""
    redis = get_redis_client(tenant_id=get_current_tenant_id())
    keys = list(redis.scan_iter(match="personal_index:recheck:*"))
    if include_exclusions:
        keys += list(redis.scan_iter(match="personal_index:excluded:*"))
    if keys:
        redis.delete(*keys)
    return len(keys)


def wait_for_metadata_sync(pair_id: int) -> None:
    """A file that another pair indexed first gets this pair's row with no
    new chunks; the metadata sync then writes the user's access to it. Then
    the index is refreshed, so a search sees the new access."""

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
    with get_session_with_current_tenant() as db_session:
        index_name = get_current_search_settings(db_session).index_name
    OpenSearchIndexClient(index_name=index_name).refresh_index()


_FILE_ID_PATTERN = re.compile(r"/d/([A-Za-z0-9_-]+)")


def file_id(document_id: str) -> str:
    match = _FILE_ID_PATTERN.search(document_id)
    assert match is not None, document_id
    return match.group(1)


def pair_document_ids(pair_id: int) -> set[str]:
    with get_session_with_current_tenant() as db_session:
        return {
            document.id for document in get_documents_for_cc_pair(db_session, pair_id)
        }


def pair_files(pair_id: int) -> dict[str, str]:
    """The Drive file ID of each document the pair holds, to its document
    ID."""
    return {
        file_id(document_id): document_id for document_id in pair_document_ids(pair_id)
    }


def document_exists(document_id: str) -> bool:
    with get_session_with_current_tenant() as db_session:
        return db_session.get(Document, document_id) is not None


def pair_exists(pair_id: int) -> bool:
    with get_session_with_current_tenant() as db_session:
        return get_connector_credential_pair_from_id(db_session, pair_id) is not None


class SearchResult(BaseModel):
    document_ids: set[str]
    notices: list[dict[str, Any]]

    def reasons(self) -> list[str]:
        return [notice["reason"] for notice in self.notices]


def search(
    mock_llm: MockLLMScript,
    user: DATestUser,
    query: str,
    source: DocumentSource = DocumentSource.GOOGLE_DRIVE,
) -> SearchResult:
    """One chat turn in a new chat session in which the model searches for
    ``query``. Returns the documents of ``source`` that the search step
    found, and its personal index notices."""
    tag = f"pi-e2e-{uuid4().hex[:12]}"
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
    # The integration reset keeps OpenSearch, so chunks of earlier tests can
    # match the query. Only documents of ``source`` belong to the test.
    document_ids = {
        document["document_id"]
        for obj in objects
        if obj.get("type") == "search_tool_documents_delta"
        for document in obj["documents"]
        if document["source_type"] == source.value
    }
    filter_deltas = [
        obj for obj in objects if obj.get("type") == "search_tool_filter_delta"
    ]
    # Each filter packet holds every notice so far.
    notices = filter_deltas[-1].get("recheck_notices", []) if filter_deltas else []
    return SearchResult(document_ids=document_ids, notices=notices)


ALICE_DRIVE = "user1@onyx-mock.test"
BOB_DRIVE = "user2@onyx-mock.test"
CAROL_DRIVE = "user3@onyx-mock.test"


class Reader(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    user: DATestUser
    email: str
    pair_id: int


class World(BaseModel):
    """One Drive integration and template, and alice, bob and carol, each
    signed in as a Drive user, connected and indexed."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    admin: DATestUser
    integration_id: int
    template_id: int
    alice: Reader
    bob: Reader
    carol: Reader

    def readers(self) -> list[Reader]:
        return [self.alice, self.bob, self.carol]


def build_world(admin: DATestUser, drive: MockDrive) -> World:
    integration_id = create_drive_integration(admin, drive)
    template_id = create_drive_template(admin, integration_id)
    readers: dict[str, Reader] = {}
    for name, email in (
        ("alice", ALICE_DRIVE),
        ("bob", BOB_DRIVE),
        ("carol", CAROL_DRIVE),
    ):
        user = UserManager.create(name=f"pi_e2e_{name}_{uuid4().hex[:6]}")
        pair_id = connect_with_sign_in(user, template_id, drive, email)
        wait_for_index(pair_id, admin)
        readers[name] = Reader(user=user, email=email, pair_id=pair_id)
    for reader in readers.values():
        wait_for_metadata_sync(reader.pair_id)
    drive.http.post("/_mock/calls/reset").raise_for_status()
    return World(
        admin=admin,
        integration_id=integration_id,
        template_id=template_id,
        **readers,
    )
