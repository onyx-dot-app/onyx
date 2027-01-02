"""Personal index template admin routes (F3) on a running stack.

The integration and the users' pairs are written to the stack's database
directly, as tests/integration/common_utils/integration_rows.py does: the
connect route (F4) and the shared fixtures (F2) come later in the stack.
"""

import os
from collections.abc import Generator
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from ee.onyx.personal_index.templates import create_template_user_pair__no_commit
from onyx.configs.constants import DocumentSource
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationKind,
)
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    DocumentSet,
    DocumentSet__ConnectorCredentialPair,
    IndexAttempt,
    Integration,
    IntegrationConnection,
    User,
)
from tests.integration.common_utils.constants import (
    API_SERVER_URL,
    MOCK_CONNECTOR_SERVER_HOST,
    MOCK_CONNECTOR_SERVER_PORT,
)
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.document_set import DocumentSetManager
from tests.integration.common_utils.test_models import DATestUser

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true",
    reason="The personal index routes are Enterprise only (tier gate)",
)

_ADMIN_PREFIX = f"{API_SERVER_URL}/manage/admin/personal-index"
_TIMEOUT_S = 30


@pytest.fixture(autouse=True)
def _reset_first(reset: None) -> None:  # noqa: ARG001
    """Reset before the user fixtures run, so the reset never deletes the
    users that a test asked for."""


@pytest.fixture
def integration_id() -> Generator[int, None, None]:
    with get_session_with_current_tenant() as db_session:
        integration = Integration(
            kind=IntegrationKind.MCP,
            name=f"pi-tc-{uuid4().hex[:8]}",
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.OAUTH2,
        )
        db_session.add(integration)
        db_session.commit()
        created_id = integration.id
    yield created_id
    _delete_rows(created_id)


def _delete_rows(integration_id: int) -> None:
    """Deletes what the tests made on the integration: the templates, their
    pairs, credentials and document sets, the connections, the integration."""
    with get_session_with_current_tenant() as db_session:
        connector_ids = select(Connector.id).where(
            Connector.integration_id == integration_id
        )
        pair_ids = select(ConnectorCredentialPair.id).where(
            ConnectorCredentialPair.connector_id.in_(connector_ids)
        )
        connection_ids = select(IntegrationConnection.id).where(
            IntegrationConnection.integration_id == integration_id
        )
        document_set_ids = list(
            db_session.scalars(
                select(DocumentSet__ConnectorCredentialPair.document_set_id).where(
                    DocumentSet__ConnectorCredentialPair.connector_credential_pair_id.in_(
                        pair_ids
                    )
                )
            )
        )
        db_session.execute(
            delete(DocumentSet__ConnectorCredentialPair).where(
                DocumentSet__ConnectorCredentialPair.document_set_id.in_(
                    document_set_ids
                )
            )
        )
        db_session.execute(
            delete(DocumentSet).where(DocumentSet.id.in_(document_set_ids))
        )
        # The indexing workers can start an attempt on a new pair.
        db_session.execute(
            delete(IndexAttempt).where(
                IndexAttempt.connector_credential_pair_id.in_(pair_ids)
            )
        )
        db_session.execute(
            delete(ConnectorCredentialPair).where(
                ConnectorCredentialPair.connector_id.in_(connector_ids)
            )
        )
        db_session.execute(
            delete(Credential).where(
                Credential.integration_connection_id.in_(connection_ids)
            )
        )
        db_session.execute(delete(Connector).where(Connector.id.in_(connector_ids)))
        db_session.execute(
            delete(IntegrationConnection).where(
                IntegrationConnection.id.in_(connection_ids)
            )
        )
        db_session.execute(delete(Integration).where(Integration.id == integration_id))
        db_session.commit()


def _create_body(integration_id: int, **overrides: Any) -> dict[str, Any]:
    return {
        "name": f"pi-tc-{uuid4().hex[:8]}",
        "source": DocumentSource.MOCK_CONNECTOR.value,
        "input_type": "poll",
        "connector_specific_config": {
            "mock_server_host": MOCK_CONNECTOR_SERVER_HOST,
            "mock_server_port": MOCK_CONNECTOR_SERVER_PORT,
        },
        "integration_id": integration_id,
        "connect_public": True,
    } | overrides


def _create_template(user: DATestUser, integration_id: int) -> dict[str, Any]:
    response = client.post(
        f"{_ADMIN_PREFIX}/templates",
        json=_create_body(integration_id),
        headers=user.headers,
        timeout=_TIMEOUT_S,
    )
    response.raise_for_status()
    return response.json()


def _connect_directly(connector_id: int, user: DATestUser) -> int:
    """The user's pair, as the connect route (F4) will create it."""
    with get_session_with_current_tenant() as db_session:
        connector = db_session.get(Connector, connector_id)
        db_user = db_session.get(User, user.id)
        assert connector is not None and db_user is not None
        connection = IntegrationConnection(
            integration_id=connector.integration_id,
            user_id=db_user.id,
            secret={"access_token": f"pi-token-{user.email}"},
            status=IntegrationConnectionStatus.CONNECTED,
        )
        db_session.add(connection)
        db_session.flush()
        credential = Credential(
            source=connector.source,
            credential_json=None,
            user_id=db_user.id,
            admin_public=False,
            integration_connection_id=connection.id,
        )
        db_session.add(credential)
        db_session.flush()
        cc_pair = create_template_user_pair__no_commit(
            db_session, connector, db_user, credential
        )
        db_session.commit()
        return cc_pair.id


def test_template_lifecycle(admin_user: DATestUser, integration_id: int) -> None:
    detail = _create_template(admin_user, integration_id)
    connector_id = detail["connector_id"]
    assert detail["connected_count"] == 0
    assert detail["connect_enabled"] is True
    assert detail["prune_freq"] == 30 * 24 * 3600
    assert detail["children"] == []

    listed = client.get(
        f"{_ADMIN_PREFIX}/templates", headers=admin_user.headers, timeout=_TIMEOUT_S
    )
    listed.raise_for_status()
    assert connector_id in [summary["connector_id"] for summary in listed.json()]

    patched = client.patch(
        f"{_ADMIN_PREFIX}/templates/{connector_id}/connect-settings",
        json={"connect_enabled": False},
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    patched.raise_for_status()
    assert patched.json()["connect_enabled"] is False
    assert patched.json()["connect_public"] is True

    deleted = client.delete(
        f"{_ADMIN_PREFIX}/templates/{connector_id}",
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    assert deleted.status_code == 204
    gone = client.get(
        f"{_ADMIN_PREFIX}/templates/{connector_id}",
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    assert gone.status_code == 404


def test_template_with_users(
    admin_user: DATestUser, basic_user: DATestUser, integration_id: int
) -> None:
    connector_id = _create_template(admin_user, integration_id)["connector_id"]
    cc_pair_id = _connect_directly(connector_id, basic_user)

    detail = client.get(
        f"{_ADMIN_PREFIX}/templates/{connector_id}",
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    ).json()
    assert detail["connected_count"] == 1
    assert [child["cc_pair_id"] for child in detail["children"]] == [cc_pair_id]
    assert detail["children"][0]["user_email"] == basic_user.email

    # The status page shows the template's users under the template only.
    status = client.post(
        f"{API_SERVER_URL}/manage/admin/connector/indexing-status",
        json={"get_all_connectors": True},
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    status.raise_for_status()
    listed_pair_ids = {
        row["cc_pair_id"]
        for source in status.json()
        for row in source["indexing_statuses"]
        if "cc_pair_id" in row
    }
    assert cc_pair_id not in listed_pair_ids

    # A document set links the template and gets the user's pair.
    created = client.post(
        f"{API_SERVER_URL}/manage/admin/document-set",
        json={
            "name": f"pi-tc-{uuid4().hex[:8]}",
            "description": "",
            "cc_pair_ids": [],
            "template_connector_ids": [connector_id],
            "is_public": True,
        },
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    created.raise_for_status()
    document_set_id = created.json()
    document_set = client.get(
        f"{API_SERVER_URL}/manage/admin/document-set/{document_set_id}",
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    document_set.raise_for_status()
    assert [summary["id"] for summary in document_set.json()["cc_pair_summaries"]] == [
        cc_pair_id
    ]

    # A client that does not send template_connector_ids keeps the link.
    DocumentSetManager.wait_for_sync(admin_user)
    client.patch(
        f"{API_SERVER_URL}/manage/admin/document-set",
        json={
            "id": document_set_id,
            "name": document_set.json()["name"],
            "description": "edited",
            "cc_pair_ids": [cc_pair_id],
            "is_public": True,
            "users": [],
            "groups": [],
        },
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    ).raise_for_status()
    kept = client.get(
        f"{API_SERVER_URL}/manage/admin/document-set/{document_set_id}",
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    ).json()
    assert [summary["id"] for summary in kept["cc_pair_summaries"]] == [cc_pair_id]

    # The integration cannot go while a template uses it.
    refused = client.delete(
        f"{API_SERVER_URL}/admin/integrations/{integration_id}",
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    assert refused.status_code == 409

    # Template delete sets every user pair to DELETING and keeps the row
    # until the deletion task removes the last pair.
    deleted = client.delete(
        f"{_ADMIN_PREFIX}/templates/{connector_id}",
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    assert deleted.status_code == 204
    after = client.get(
        f"{_ADMIN_PREFIX}/templates/{connector_id}",
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    if after.status_code == 200:
        assert after.json()["deleting_at"] is not None
        assert after.json()["connect_enabled"] is False
        assert {child["status"] for child in after.json()["children"]} <= {"DELETING"}
    else:
        assert after.status_code == 404


def test_credential_cannot_be_added_to_a_template(
    admin_user: DATestUser, integration_id: int
) -> None:
    connector_id = _create_template(admin_user, integration_id)["connector_id"]
    credential = client.post(
        f"{API_SERVER_URL}/manage/credential",
        json={
            "credential_json": {},
            "admin_public": True,
            "source": DocumentSource.MOCK_CONNECTOR.value,
        },
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    credential.raise_for_status()

    refused = client.put(
        f"{API_SERVER_URL}/manage/connector/{connector_id}"
        f"/credential/{credential.json()['id']}",
        json={"name": "no", "access_type": "public"},
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    assert refused.status_code == 400
    assert "personal index template" in refused.text

    swap = client.put(
        f"{API_SERVER_URL}/manage/admin/credential/swap",
        json={
            "new_credential_id": credential.json()["id"],
            "connector_id": connector_id,
            "access_type": "personal",
        },
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    assert swap.status_code == 400
    assert "personal index template" in swap.text
    client.delete(
        f"{API_SERVER_URL}/manage/credential/{credential.json()['id']}",
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    ).raise_for_status()


def test_template_edit_plan_and_apply(
    admin_user: DATestUser, basic_user: DATestUser, integration_id: int
) -> None:
    detail = _create_template(admin_user, integration_id)
    connector_id = detail["connector_id"]
    cc_pair_id = _connect_directly(connector_id, basic_user)
    new_name = f"pi-tc-renamed-{uuid4().hex[:8]}"

    plan = client.post(
        f"{_ADMIN_PREFIX}/templates/{connector_id}/edit/plan",
        json={
            "connector_specific_config": detail["connector_specific_config"],
            "name": new_name,
            "refresh_freq": 3600,
            "prune_freq": detail["prune_freq"],
        },
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    plan.raise_for_status()
    assert set(plan.json()["plan"]["changed_settings"]) >= {"name", "refresh_freq"}

    applied = client.post(
        f"{_ADMIN_PREFIX}/templates/{connector_id}/edit/apply",
        json={"plan_id": plan.json()["plan_id"]},
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    applied.raise_for_status()
    assert applied.json()["cc_pair_ids"] == [cc_pair_id]

    edited = client.get(
        f"{_ADMIN_PREFIX}/templates/{connector_id}",
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    ).json()
    assert edited["name"] == new_name
    assert edited["refresh_freq"] == 3600

    # A pair edit of a user pair is refused: the template is the unit.
    pair_plan = client.post(
        f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair_id}/edit/plan",
        json={
            "connector_specific_config": detail["connector_specific_config"],
            "access_type": "personal",
            "credential_id": 0,
            "name": "no",
        },
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    assert pair_plan.status_code == 400


def test_basic_user_cannot_manage_templates(
    admin_user: DATestUser, basic_user: DATestUser, integration_id: int
) -> None:
    refused = client.post(
        f"{_ADMIN_PREFIX}/templates",
        json=_create_body(integration_id),
        headers=basic_user.headers,
        timeout=_TIMEOUT_S,
    )
    assert refused.status_code == 403
    listed = client.get(
        f"{_ADMIN_PREFIX}/templates", headers=basic_user.headers, timeout=_TIMEOUT_S
    )
    assert listed.status_code == 403
    assert admin_user.is_admin
