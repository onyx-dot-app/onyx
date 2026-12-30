"""Module G: the scheduled prune of user pairs, the safety net for access
that nobody's search found lost."""

import os
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from onyx.background.celery.tasks.pruning.tasks import prune_offset
from onyx.db.connector_credential_pair import get_connector_credential_pair_from_id
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import HierarchyNodeType
from onyx.db.models import HierarchyNode, HierarchyNodeByConnectorCredentialPair
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.personal_index_e2e import (
    MockDrive,
    World,
    connect_with_sign_in,
    create_drive_integration,
    create_drive_template,
    pair_files,
    poll,
    prune,
)
from tests.integration.common_utils.test_models import DATestUser

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("RUN_EE_TESTS", "").lower() != "true",
        reason="The personal index is enterprise only",
    ),
    pytest.mark.usefixtures("loopback_oauth"),
]

_ALICE = "user1@onyx-mock.test"
_BOB = "user2@onyx-mock.test"
# The smallest prune_freq that the API accepts, so the scheduled prunes of
# S44 come due during the test.
_PRUNE_FREQ_S = 300
# One check_for_pruning cycle and one prune. Without ALLOW_SIMULTANEOUS_PRUNING
# one prune runs at a time, so a pair can wait for the prunes of the others.
_PRUNE_LATENESS_S = 90


def _claimed_folders(pair_id: int) -> set[str]:
    """The raw ID of each folder node the pair claims."""
    with get_session_with_current_tenant() as db_session:
        pair = get_connector_credential_pair_from_id(db_session, pair_id)
        assert pair is not None
        return set(
            db_session.scalars(
                select(HierarchyNode.raw_node_id)
                .join(
                    HierarchyNodeByConnectorCredentialPair,
                    HierarchyNodeByConnectorCredentialPair.hierarchy_node_id
                    == HierarchyNode.id,
                )
                .where(
                    HierarchyNodeByConnectorCredentialPair.connector_id
                    == pair.connector_id,
                    HierarchyNodeByConnectorCredentialPair.credential_id
                    == pair.credential_id,
                    HierarchyNode.node_type == HierarchyNodeType.FOLDER,
                )
            )
        )


def test_prune_repairs_what_nobody_searched(world: World, drive: MockDrive) -> None:
    """S43."""
    alice, bob = world.alice, world.bob
    alice_files = set(pair_files(alice.pair_id))
    bob_files = pair_files(bob.pair_id)
    shared = sorted(alice_files & set(bob_files))
    own = sorted(alice_files - set(bob_files))
    lost = (shared + own)[:3] if len(shared) < 2 else shared[:1] + own[:2]
    assert len(lost) == 3, f"Alice holds too few files: {alice_files}"
    alice_folders = _claimed_folders(alice.pair_id)
    bob_folders = _claimed_folders(bob.pair_id)
    folders = sorted(alice_folders & bob_folders) or sorted(alice_folders)
    assert folders, "Alice claims no folder"
    folder = folders[0]

    drive.set_access(_ALICE, [*lost, folder], "revoked")
    prune(alice.pair_id, world.template_id, world.admin)

    assert alice_files - set(lost) == set(pair_files(alice.pair_id))
    assert folder not in _claimed_folders(alice.pair_id)
    assert pair_files(bob.pair_id) == bob_files
    assert _claimed_folders(bob.pair_id) == bob_folders


def _first_index_anchor(pair_id: int) -> tuple[datetime, datetime | None]:
    """The credential's creation time (the anchor of a user pair's first
    scheduled prune) and the pair's last prune."""
    with get_session_with_current_tenant() as db_session:
        pair = get_connector_credential_pair_from_id(db_session, pair_id)
        assert pair is not None
        return pair.credential.time_created, pair.last_pruned


@pytest.mark.nightly
def test_prune_offset(admin_user: DATestUser, drive: MockDrive) -> None:
    """S44: user pairs that connect together are pruned at different times,
    each at its offset from the pair-ID hash, inside one prune_freq."""
    integration_id = create_drive_integration(admin_user, drive)
    template_id = create_drive_template(
        admin_user, integration_id, prune_freq=_PRUNE_FREQ_S
    )
    pair_ids = [
        connect_with_sign_in(
            UserManager.create(name=f"pi_e2e_u{n}_{uuid4().hex[:6]}"),
            template_id,
            drive,
            f"user{n}@onyx-mock.test",
        )
        for n in range(1, 5)
    ]

    pruned = poll(
        lambda: {pair_id: _first_index_anchor(pair_id) for pair_id in pair_ids},
        lambda anchors: all(last is not None for _, last in anchors.values()),
        "Not every user pair had its scheduled prune",
        timeout_s=2 * _PRUNE_FREQ_S + len(pair_ids) * _PRUNE_LATENESS_S,
    )
    offsets = {pair_id: prune_offset(pair_id, _PRUNE_FREQ_S) for pair_id in pair_ids}
    assert len(set(offsets.values())) == len(pair_ids)
    for pair_id, (created, last_pruned) in pruned.items():
        assert last_pruned is not None
        due = created + timedelta(seconds=_PRUNE_FREQ_S) + offsets[pair_id]
        latest = due + timedelta(seconds=len(pair_ids) * _PRUNE_LATENESS_S)
        assert due <= last_pruned <= latest, (
            pair_id,
            created,
            offsets[pair_id],
            last_pruned,
        )
