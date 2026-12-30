"""S29: the Community downgrade, end to end. The personal index is
Enterprise only: the downgrade deletes its pairs and their documents, and
makes every other pair public.

The deployment is gated as a real one gets there: it has no license while a
perm-synced connector needs one. The test changes the deployment state (the
license, the settings that the downgrade switches off), so its teardown
waits for the deletions and then runs the full reset, which seeds the dev
license again. Run it on its own stack, apart from the other modules."""

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import select

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccessType, CCPairRole
from onyx.db.models import ConnectorCredentialPair
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.personal_index_e2e import (
    MockDrive,
    World,
    create_drive_sync_pair,
    document_exists,
    pair_exists,
    pair_files,
    poll,
    search,
)
from tests.integration.common_utils.reset import reset_all

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("RUN_EE_TESTS", "").lower() != "true",
        reason="The personal index is enterprise only",
    ),
    pytest.mark.usefixtures("loopback_oauth"),
    # Changes the deployment state: daily, on its own stack.
    pytest.mark.nightly,
]


_OUTSIDER = "user4@onyx-mock.test"


def _pairs() -> dict[int, tuple[CCPairRole, AccessType]]:
    with get_session_with_current_tenant() as db_session:
        rows = db_session.execute(
            select(
                ConnectorCredentialPair.id,
                ConnectorCredentialPair.role,
                ConnectorCredentialPair.access_type,
            )
        ).all()
    return {pair_id: (role, access_type) for pair_id, role, access_type in rows}


@pytest.fixture(autouse=True)
def restore_deployment() -> Iterator[None]:
    """Autouse, so it is set up before the fixtures that the test asks for
    and torn down after them: their teardowns still need the admin user."""
    yield
    # The downgrade removed the license and switched features off; the
    # reset restores Postgres from its template, seeds the dev license again
    # and flushes Redis.
    reset_all()


def test_community_downgrade(
    world: World,
    drive: MockDrive,
    mock_llm: MockLLMScript,
) -> None:
    """S29."""
    admin = world.admin
    # A standard pair on the Drive of a user who is not in the world, so
    # the users' own files are only in their personal pairs.
    _, standard_pair = create_drive_sync_pair(
        admin, drive, config={"my_drive_emails": _OUTSIDER}
    )
    user_pairs = {reader.pair_id for reader in world.readers()}
    personal_docs = {
        doc_id
        for reader in world.readers()
        for doc_id in pair_files(reader.pair_id).values()
    } - set(pair_files(standard_pair).values())
    assert personal_docs
    alice_file, alice_doc = min(
        (file_id, doc_id)
        for file_id, doc_id in pair_files(world.alice.pair_id).items()
        if doc_id in personal_docs
    )
    alice_name = drive.file_name(alice_file)
    assert alice_doc in search(mock_llm, world.alice.user, alice_name).document_ids

    # No license while a perm-synced connector needs one: access is gated.
    deleted = client.delete(f"{API_SERVER_URL}/license", headers=admin.headers)
    assert deleted.status_code == 200, deleted.text
    downgraded = client.post(
        f"{API_SERVER_URL}/license/downgrade", headers=admin.headers
    )
    assert downgraded.status_code == 200, downgraded.text

    # User pairs never become public on the way to deletion.
    def user_pairs_left() -> set[int]:
        pairs = _pairs()
        for pair_id in user_pairs & set(pairs):
            assert pairs[pair_id][1] != AccessType.PUBLIC, pair_id
        return user_pairs & set(pairs)

    poll(user_pairs_left, lambda left: not left, "The user pairs were not deleted")
    for pair_id in user_pairs:
        assert not pair_exists(pair_id)
    assert not any(role == CCPairRole.USER for role, _ in _pairs().values())
    assert _pairs()[standard_pair][1] == AccessType.PUBLIC
    poll(
        lambda: {doc_id for doc_id in personal_docs if document_exists(doc_id)},
        lambda left: not left,
        "Documents of the personal index were not deleted",
    )

    found = search(mock_llm, world.alice.user, alice_name).document_ids
    assert not found & personal_docs
