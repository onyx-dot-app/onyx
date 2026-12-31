"""The personal index mock source: each user pair of a template indexes the
documents that the mock connector server keeps for the user's token, and the
re-check endpoints answer per token. In the indexing suite, because CI starts
the mock connector server only for it."""

import os
import uuid

import pytest

from onyx.connectors.mock_connector.connector import MockConnector
from onyx.connectors.personal_index.models import AccessResult, DocumentAccessCheck
from onyx.db.constants import CONNECTOR_VALIDATION_ERROR_MESSAGE_PREFIX
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IndexingStatus
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    StaticTokenSource,
)
from tests.integration.common_utils.constants import (
    MOCK_CONNECTOR_SERVER_HOST,
    MOCK_CONNECTOR_SERVER_PORT,
)
from tests.integration.common_utils.document_index import DocumentIndexClient
from tests.integration.common_utils.managers.document import DocumentManager
from tests.integration.common_utils.managers.index_attempt import IndexAttemptManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.personal_index import (
    connect_user,
    create_oauth_integration,
    create_template,
    create_user_connection,
    recheck_calls,
    reset_personal_index_mock,
    set_node_recheck,
    set_recheck,
    set_user_documents,
    user_token,
)
from tests.integration.common_utils.test_document_utils import create_test_document
from tests.integration.common_utils.test_models import DATestUser


@pytest.fixture
def mock_source() -> None:
    reset_personal_index_mock()


def _index_once(pair_id: int, admin: DATestUser) -> None:
    attempt = IndexAttemptManager.wait_for_index_attempt_start(
        cc_pair_id=pair_id, user_performing_action=admin
    )
    IndexAttemptManager.wait_for_index_attempt_completion(
        index_attempt_id=attempt.id, cc_pair_id=pair_id, user_performing_action=admin
    )
    finished = IndexAttemptManager.get_index_attempt_by_id(
        index_attempt_id=attempt.id, cc_pair_id=pair_id, user_performing_action=admin
    )
    assert finished.status == IndexingStatus.SUCCESS


def _pair_document_ids(
    pair_id: int, document_index_client: DocumentIndexClient
) -> set[str]:
    with get_session_with_current_tenant() as db_session:
        return {
            document.id
            for document in DocumentManager.fetch_documents_for_cc_pair(
                cc_pair_id=pair_id,
                db_session=db_session,
                document_index_client=document_index_client,
            )
        }


@pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true",
    reason="The personal index routes are Enterprise only (tier gate)",
)
def test_user_pairs_index_with_their_own_tokens(
    new_admin_user: DATestUser,
    mock_source: None,  # noqa: ARG001
    document_index_client: DocumentIndexClient,
) -> None:
    alice = UserManager.create(name=f"pi_rc_alice_{uuid.uuid4().hex[:6]}")
    bob = UserManager.create(name=f"pi_rc_bob_{uuid.uuid4().hex[:6]}")
    shared = create_test_document(doc_id=f"pi-shared-{uuid.uuid4()}")
    alice_doc = create_test_document(doc_id=f"pi-alice-{uuid.uuid4()}")
    bob_doc = create_test_document(doc_id=f"pi-bob-{uuid.uuid4()}")
    set_user_documents(alice, [alice_doc, shared])
    set_user_documents(bob, [bob_doc, shared])

    integration_id = create_oauth_integration(new_admin_user)
    create_user_connection(integration_id, alice)
    create_user_connection(integration_id, bob)
    template_id = create_template(new_admin_user, integration_id)
    alice_pair = connect_user(template_id, alice)
    bob_pair = connect_user(template_id, bob)

    _index_once(alice_pair, new_admin_user)
    _index_once(bob_pair, new_admin_user)

    assert _pair_document_ids(alice_pair, document_index_client) == {
        alice_doc.id,
        shared.id,
    }
    assert _pair_document_ids(bob_pair, document_index_client) == {
        bob_doc.id,
        shared.id,
    }


def test_recheck_endpoints_answer_per_token(
    admin_user: DATestUser,
    mock_source: None,  # noqa: ARG001
) -> None:
    set_recheck(
        admin_user,
        {"d-2": AccessResult.REVOKED, "d-3": AccessResult.UNKNOWN},
    )
    set_node_recheck(admin_user, {"C1": AccessResult.REVOKED})
    connector = MockConnector(
        mock_server_host=MOCK_CONNECTOR_SERVER_HOST,
        mock_server_port=int(MOCK_CONNECTOR_SERVER_PORT),
    )
    connector.set_integration_token_source(StaticTokenSource(1, user_token(admin_user)))

    documents = connector.check_document_access(
        [DocumentAccessCheck(document_id=doc_id) for doc_id in ["d-1", "d-2", "d-3"]]
    )
    nodes = connector.check_hierarchy_node_access(["C1", "C2"])

    assert documents == {
        "d-1": AccessResult.GRANTED,
        "d-2": AccessResult.REVOKED,
        "d-3": AccessResult.UNKNOWN,
    }
    assert nodes == {"C1": AccessResult.REVOKED, "C2": AccessResult.GRANTED}
    assert recheck_calls(admin_user) == [["d-1", "d-2", "d-3"]]
    assert recheck_calls(admin_user, kind="node") == [["C1", "C2"]]


@pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true",
    reason="The personal index routes are Enterprise only (tier gate)",
)
def test_refused_token_cancels_the_index_attempt(
    new_admin_user: DATestUser,
    mock_source: None,  # noqa: ARG001
) -> None:
    alice = UserManager.create(name=f"pi_rc_alice_{uuid.uuid4().hex[:6]}")
    set_user_documents(alice, [create_test_document()])
    set_recheck(alice, {}, auth_error=True)
    integration_id = create_oauth_integration(new_admin_user)
    create_user_connection(integration_id, alice)
    pair_id = connect_user(create_template(new_admin_user, integration_id), alice)

    attempt = IndexAttemptManager.wait_for_index_attempt_start(
        cc_pair_id=pair_id, user_performing_action=new_admin_user
    )
    IndexAttemptManager.wait_for_index_attempt_completion(
        index_attempt_id=attempt.id,
        cc_pair_id=pair_id,
        user_performing_action=new_admin_user,
    )
    finished = IndexAttemptManager.get_index_attempt_by_id(
        index_attempt_id=attempt.id,
        cc_pair_id=pair_id,
        user_performing_action=new_admin_user,
    )
    # A credential error is a connector validation error: docfetching cancels
    # the attempt (and the pair turns INVALID after repeated ones).
    assert finished.status == IndexingStatus.CANCELED
    assert finished.error_msg is not None
    assert finished.error_msg.startswith(CONNECTOR_VALIDATION_ERROR_MESSAGE_PREFIX)
