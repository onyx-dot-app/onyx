"""``GET /manage/admin/user-group/summary`` lists the groups of the full list,
with counts in place of the nested members and resources."""

import os
from typing import Any
from uuid import uuid4

import pytest

from onyx.db.enums import AccessType
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.document_set import DocumentSetManager
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.test_models import DATestUser

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true",
    reason="User group tests are enterprise only",
)

_URL = f"{API_SERVER_URL}/manage/admin/user-group"


def _get(url: str, user: DATestUser, include_default: bool) -> list[dict[str, Any]]:
    response = client.get(
        url, headers=user.headers, params={"include_default": include_default}
    )
    response.raise_for_status()
    return response.json()


def _summary_of(group: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": group["id"],
        "name": group["name"],
        "member_count": len(group["users"]),
        "active_member_count": sum(user["is_active"] for user in group["users"]),
        "cc_pair_count": len(group["cc_pairs"]),
        "document_set_count": len(group["document_sets"]),
        "agent_count": len(group["personas"]),
        "is_up_to_date": group["is_up_to_date"],
        "is_default": group["is_default"],
        "permissions": group["permissions"],
    }


@pytest.mark.parametrize("include_default", [False, True])
def test_summaries_match_the_full_list(
    admin_user: DATestUser, include_default: bool
) -> None:
    manager = UserManager.create()
    inactive_member = UserManager.create()
    managed = UserGroupManager.create(
        name=f"summary-managed-{uuid4()}",
        user_ids=[manager.id, inactive_member.id],
        user_performing_action=admin_user,
    )
    other = UserGroupManager.create(
        name=f"summary-other-{uuid4()}", user_performing_action=admin_user
    )
    UserManager.set_status(
        inactive_member, target_status=False, user_performing_action=admin_user
    )
    UserGroupManager.set_manager(
        managed, manager, is_manager=True, user_performing_action=admin_user
    ).raise_for_status()
    cc_pair = CCPairManager.create_from_scratch(
        user_performing_action=admin_user,
        access_type=AccessType.PRIVATE,
        groups=[managed.id],
    )
    DocumentSetManager.create(
        user_performing_action=admin_user,
        cc_pair_ids=[cc_pair.id],
        is_public=False,
        groups=[managed.id],
    )
    agents = [
        PersonaManager.create(
            user_performing_action=admin_user, is_public=False, groups=[managed.id]
        )
        for _ in range(3)
    ]
    PersonaManager.delete(agents[0], user_performing_action=admin_user)
    # A sync that finishes between the two reads would change is_up_to_date.
    UserGroupManager.wait_for_sync(user_performing_action=admin_user)

    def summaries(user: DATestUser) -> dict[int, dict[str, Any]]:
        listed = _get(f"{_URL}/summary", user, include_default)
        full = _get(_URL, user, include_default)
        assert listed == [_summary_of(group) for group in full]
        return {group["id"]: group for group in listed}

    as_admin = summaries(admin_user)
    assert {managed.id, other.id} <= as_admin.keys()
    assert any(group["is_default"] for group in as_admin.values()) == include_default
    counted = as_admin[managed.id]
    assert (counted["member_count"], counted["active_member_count"]) == (2, 1)
    assert (
        counted["cc_pair_count"],
        counted["document_set_count"],
        counted["agent_count"],
    ) == (1, 1, 2)

    # A group manager sees only the groups they manage.
    assert summaries(manager).keys() == {managed.id}


def test_a_basic_user_cannot_list_summaries(admin_user: DATestUser) -> None:  # noqa: ARG001
    basic_user = UserManager.create()

    response = client.get(f"{_URL}/summary", headers=basic_user.headers)

    assert response.status_code == 403
