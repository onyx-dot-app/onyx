"""Personal index setup for integration tests: integrations, user
connections, templates, user pairs, and the mock connector server's
per-token documents and re-check answers. Every area uses these helpers; no
area writes its own template or connection setup.

The row helpers write the stack's database directly, as
``integration_rows.py`` does, except ``connect_user``, which calls the
member connect route (F4) on the user's connection row."""

from typing import Any
from uuid import UUID

import httpx2

from onyx.connectors.mock_connector.connector import MockConnectorCheckpoint
from onyx.connectors.models import Document
from onyx.connectors.personal_index.models import AccessResult
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IntegrationConnectionStatus, PluginInstallationPolicy
from tests.external_dependency_unit.personal_index import pi_fixtures
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    MOCK_RECHECK_SOURCE as MOCK_RECHECK_SOURCE,
)
from tests.integration.common_utils.constants import (
    API_SERVER_URL,
    MOCK_CONNECTOR_SERVER_HOST,
    MOCK_CONNECTOR_SERVER_PORT,
)
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser


def _mock_server() -> httpx2.Client:
    return httpx2.Client(
        base_url=f"http://{MOCK_CONNECTOR_SERVER_HOST}:{MOCK_CONNECTOR_SERVER_PORT}",
        timeout=10.0,
    )


def user_token(user: DATestUser) -> str:
    """The user's access token in the fixtures' connection; the mock server
    keys documents and answers by it."""
    return pi_fixtures.user_token(user.email)


def create_oauth_integration(admin: DATestUser, scopes: list[str] | None = None) -> int:
    """An integration with auth_method oauth2 and auth_mode individual and a
    manual OAuth client with dummy URLs, available to every user (the member
    connect route needs that). Returns integration_id."""
    with get_session_with_current_tenant() as db_session:
        integration = pi_fixtures.create_oauth_integration(
            db_session, owner_user_id=UUID(admin.id), scopes=scopes
        )
        integration.installation_policy = PluginInstallationPolicy.AVAILABLE
        db_session.commit()
        return integration.id


def create_user_connection(
    integration_id: int,
    user: DATestUser,
    *,
    scopes: list[str] | None = None,
    status: IntegrationConnectionStatus = IntegrationConnectionStatus.CONNECTED,
) -> int:
    """The user's integration_connection with access_token = user_token(user),
    expiring in one day. Returns the connection id."""
    with get_session_with_current_tenant() as db_session:
        connection = pi_fixtures.create_user_connection(
            db_session,
            integration_id,
            UUID(user.id),
            access_token=user_token(user),
            scopes=scopes,
            status=status,
        )
        db_session.commit()
        return connection.id


def create_template(
    admin: DATestUser,  # noqa: ARG001
    integration_id: int,
    *,
    name: str = "pi-template",
    connect_public: bool = True,
    group_ids: list[int] | None = None,
    mock_server_host: str = MOCK_CONNECTOR_SERVER_HOST,
    mock_server_port: int = int(MOCK_CONNECTOR_SERVER_PORT),
) -> int:
    """A mock connector template on the integration. Returns connector_id.
    Before F3: direct rows. ``admin`` is the user F3's route runs as."""
    with get_session_with_current_tenant() as db_session:
        connector = pi_fixtures.create_template(
            db_session,
            integration_id,
            name=name,
            connect_public=connect_public,
            group_ids=group_ids or [],
            mock_server_host=mock_server_host,
            mock_server_port=mock_server_port,
        )
        db_session.commit()
        return connector.id


def connect_user(connector_id: int, user: DATestUser) -> int:
    """Connects the template as the user through the member route, which
    creates the credential and user pair and requests the first index. The
    user's connection must exist (``create_user_connection``), so no sign-in
    starts. Returns the user pair id."""
    response = client.post(
        f"{API_SERVER_URL}/personal-index/templates/{connector_id}/connect",
        json={},
        headers=user.headers,
    )
    response.raise_for_status()
    body = response.json()
    assert body["state"] == "connected", body
    return body["cc_pair_id"]


def set_user_documents(user: DATestUser, docs: list[Document]) -> None:
    """Every index run of the user's pair yields these documents in one
    batch."""
    _post(
        "/personal-index/set-documents",
        {
            "token": user_token(user),
            "connector_yields": [
                {
                    "documents": [doc.model_dump(mode="json") for doc in docs],
                    "checkpoint": MockConnectorCheckpoint(has_more=False).model_dump(
                        mode="json"
                    ),
                    "failures": [],
                }
            ],
        },
    )


def set_recheck(
    user: DATestUser,
    results: dict[str, AccessResult],
    *,
    default: AccessResult = AccessResult.GRANTED,
    delay_s: float = 0.0,
    auth_error: bool = False,
) -> None:
    """The mock server's answers to the user's document re-check. An id not
    in ``results`` gets ``default``. ``auth_error`` answers 401 (a credential
    error), also to the user's index runs. ``delay_s`` delays each answer."""
    _set_access(user, results, "document", default, delay_s, auth_error)


def set_node_recheck(
    user: DATestUser,
    results: dict[str, AccessResult],
    *,
    default: AccessResult = AccessResult.GRANTED,
    delay_s: float = 0.0,
    auth_error: bool = False,
) -> None:
    """The same as ``set_recheck``, for hierarchy node ids."""
    _set_access(user, results, "node", default, delay_s, auth_error)


def recheck_calls(user: DATestUser, kind: str = "document") -> list[list[str]]:
    """The id batches of each re-check call that the mock server received
    with the user's token."""
    with _mock_server() as client:
        response = client.get(
            "/personal-index/calls", params={"token": user_token(user), "kind": kind}
        )
        response.raise_for_status()
        return response.json()


def reset_personal_index_mock() -> None:
    """Clears every per-token document list, answer and call record."""
    _post("/personal-index/reset", None)


def _set_access(
    user: DATestUser,
    results: dict[str, AccessResult],
    kind: str,
    default: AccessResult,
    delay_s: float,
    auth_error: bool,
) -> None:
    _post(
        "/personal-index/set-access",
        {
            "token": user_token(user),
            "results": {item_id: result.value for item_id, result in results.items()},
            "default": default.value,
            "delay_s": delay_s,
            "auth_error": auth_error,
            "kind": kind,
        },
    )


def _post(path: str, body: dict[str, Any] | None) -> None:
    with _mock_server() as client:
        response = client.post(path, json=body)
        response.raise_for_status()
