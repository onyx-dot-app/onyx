import os
from datetime import datetime, timezone

import httpx2
import pytest

from onyx.connectors.models import InputType
from onyx.db.enums import ConnectorCredentialPairStatus
from onyx.server.documents.models import DocumentSource
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.connector import ConnectorManager
from tests.integration.common_utils.managers.index_attempt import (
    IndexAttemptManager,
)
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser


def test_connector_creation(reset: None) -> None:  # noqa: ARG001
    # Creating an admin user (first user created is automatically an admin)
    admin_user: DATestUser = UserManager.create(name="admin_user")

    # create connectors
    cc_pair_1 = CCPairManager.create_from_scratch(
        source=DocumentSource.INGESTION_API,
        user_performing_action=admin_user,
    )

    cc_pair_info = CCPairManager.get_single(
        cc_pair_1.id, user_performing_action=admin_user
    )
    assert cc_pair_info
    assert cc_pair_info.creator
    assert str(cc_pair_info.creator) == admin_user.id
    assert cc_pair_info.creator_email == admin_user.email


def test_overlapping_connector_creation(reset: None) -> None:  # noqa: ARG001
    """Tests that connectors indexing the same documents don't interfere with each other.
    A previous bug involved document by cc pair entries not being added for new connectors
    when the docs existed already via another connector and were up to date relative to the source.
    """
    admin_user: DATestUser = UserManager.create(name="admin_user")

    config = {
        "wiki_base": os.environ["CONFLUENCE_TEST_SPACE_URL"],
        "space": "DailyConne",
        "is_cloud": True,
    }

    credential = {
        "confluence_username": os.environ["CONFLUENCE_USER_NAME"],
        "confluence_access_token": os.environ["CONFLUENCE_ACCESS_TOKEN"],
    }

    # store the time before we create the connector so that we know after
    # when the indexing should have started
    now = datetime.now(timezone.utc)

    # create connector
    cc_pair_1 = CCPairManager.create_from_scratch(
        source=DocumentSource.CONFLUENCE,
        connector_specific_config=config,
        credential_json=credential,
        user_performing_action=admin_user,
        input_type=InputType.POLL,
    )

    CCPairManager.wait_for_indexing_completion(
        cc_pair_1, now, timeout=300, user_performing_action=admin_user
    )

    now = datetime.now(timezone.utc)

    cc_pair_2 = CCPairManager.create_from_scratch(
        source=DocumentSource.CONFLUENCE,
        connector_specific_config=config,
        credential_json=credential,
        user_performing_action=admin_user,
        input_type=InputType.POLL,
    )

    CCPairManager.wait_for_indexing_completion(
        cc_pair_2, now, timeout=300, user_performing_action=admin_user
    )

    info_1 = CCPairManager.get_single(cc_pair_1.id, user_performing_action=admin_user)
    assert info_1

    info_2 = CCPairManager.get_single(cc_pair_2.id, user_performing_action=admin_user)
    assert info_2

    assert info_1.num_docs_indexed == info_2.num_docs_indexed


def test_connector_pause_while_indexing(reset: None) -> None:  # noqa: ARG001
    """Tests that we can pause a connector while indexing is in progress and that
    tasks end early or abort as a result.

    TODO: This does not specifically test for soft or hard termination code paths.
    Design specific tests for those use cases.
    """
    admin_user: DATestUser = UserManager.create(name="admin_user")

    config = {
        "wiki_base": os.environ["CONFLUENCE_TEST_SPACE_URL"],
        "is_cloud": True,
    }

    credential = {
        "confluence_username": os.environ["CONFLUENCE_USER_NAME"],
        "confluence_access_token": os.environ["CONFLUENCE_ACCESS_TOKEN"],
    }

    # store the time before we create the connector so that we know after
    # when the indexing should have started
    datetime.now(timezone.utc)

    # create connector
    cc_pair_1 = CCPairManager.create_from_scratch(
        source=DocumentSource.CONFLUENCE,
        connector_specific_config=config,
        credential_json=credential,
        user_performing_action=admin_user,
        input_type=InputType.POLL,
    )

    # NOTE: A bit flaky in our CI due to varying indexing times. Empirically
    # 120s was not always enough to index 16 docs from Confluence so trying to
    # bump down the indexing progress to wait for to 4 docs from 16.
    CCPairManager.wait_for_indexing_in_progress(
        cc_pair_1, timeout=120, num_docs=4, user_performing_action=admin_user
    )

    CCPairManager.pause_cc_pair(cc_pair_1, user_performing_action=admin_user)

    CCPairManager.wait_for_indexing_inactive(
        cc_pair_1, timeout=60, user_performing_action=admin_user
    )
    return


def test_connector_update_rejects_invalid_config(reset: None) -> None:  # noqa: ARG001
    admin_user: DATestUser = UserManager.create(name="admin_user")
    connector = ConnectorManager.create(
        user_performing_action=admin_user,
        source=DocumentSource.MOCK_CONNECTOR,
        input_type=InputType.POLL,
        connector_specific_config={
            "mock_server_host": "localhost",
            "mock_server_port": 9,
        },
        # The update request needs a list; the manager returns None by default.
        groups=[],
    )
    connector.connector_specific_config = {"mock_server_host": "localhost"}

    with pytest.raises(httpx2.HTTPStatusError) as exc_info:
        ConnectorManager.edit(connector, user_performing_action=admin_user)

    assert exc_info.value.response.status_code == 400
    assert "mock_server_port" in exc_info.value.response.text


def test_connector_creation_rejects_invalid_config(reset: None) -> None:  # noqa: ARG001
    admin_user: DATestUser = UserManager.create(name="admin_user")

    with pytest.raises(httpx2.HTTPStatusError) as exc_info:
        ConnectorManager.create(
            user_performing_action=admin_user,
            source=DocumentSource.MOCK_CONNECTOR,
            input_type=InputType.POLL,
            connector_specific_config={"mock_server_host": "localhost"},
        )

    assert exc_info.value.response.status_code == 400
    assert "mock_server_port" in exc_info.value.response.text


def test_mock_credential_connector_created_paused(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    response = client.post(
        f"{API_SERVER_URL}/manage/admin/connector-with-mock-credential",
        params={"paused": True},
        json={
            "name": "paused-file-connector",
            "source": DocumentSource.FILE.value,
            "input_type": InputType.LOAD_STATE.value,
            "connector_specific_config": {"file_locations": []},
            "refresh_freq": None,
            "prune_freq": None,
            "indexing_start": None,
            "access_type": "public",
            "groups": [],
        },
        headers=admin_user.headers,
    )
    response.raise_for_status()
    cc_pair_id: int = response.json()["data"]

    cc_pair_info = CCPairManager.get_single(
        cc_pair_id, user_performing_action=admin_user
    )
    assert cc_pair_info
    assert cc_pair_info.status == ConnectorCredentialPairStatus.PAUSED
    attempts = IndexAttemptManager.get_index_attempt_page(
        cc_pair_id=cc_pair_id, user_performing_action=admin_user
    )
    assert attempts.total_items == 0
