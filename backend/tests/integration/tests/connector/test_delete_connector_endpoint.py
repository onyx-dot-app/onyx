"""`DELETE /manage/admin/connector/{id}` removes only a connector without pairs.
The deletion attempt flow owns a connector that has pairs, because it also
removes the indexed documents."""

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.connector import ConnectorManager
from tests.integration.common_utils.managers.index_attempt import IndexAttemptManager
from tests.integration.common_utils.test_models import DATestUser


def test_connector_with_pair_and_index_attempt_is_kept(
    admin_user: DATestUser,
) -> None:
    cc_pair = CCPairManager.create_from_scratch(user_performing_action=admin_user)
    [attempt] = IndexAttemptManager.create_test_index_attempts(
        num_attempts=1, cc_pair_id=cc_pair.id
    )

    response = client.delete(
        f"{API_SERVER_URL}/manage/admin/connector/{cc_pair.connector_id}",
        headers=admin_user.headers,
    )

    assert response.status_code == 409, response.text
    assert "deletion-attempt" in response.json()["detail"]
    assert CCPairManager.get_single(cc_pair.id, admin_user) is not None
    assert (
        IndexAttemptManager.get_index_attempt_by_id(
            attempt.id, cc_pair.id, admin_user
        ).id
        == attempt.id
    )

    CCPairManager.delete(cc_pair, user_performing_action=admin_user)
    CCPairManager.wait_for_deletion_completion(
        cc_pair_id=cc_pair.id, user_performing_action=admin_user
    )


def test_connector_without_pairs_is_deleted(admin_user: DATestUser) -> None:
    connector = ConnectorManager.create(user_performing_action=admin_user)

    ConnectorManager.delete(connector, user_performing_action=admin_user)

    assert connector.id not in {
        c.id for c in ConnectorManager.get_all(user_performing_action=admin_user)
    }
