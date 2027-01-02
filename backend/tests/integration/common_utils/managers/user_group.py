import time
from uuid import uuid4

import httpx2

from ee.onyx.server.user_group.models import UserGroup
from onyx.db.enums import ConnectorManageRole
from tests.integration.common_utils.constants import API_SERVER_URL, MAX_DELAY
from tests.integration.common_utils.document_index import DocumentIndexClient
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser, DATestUserGroup


class UserGroupManager:
    @staticmethod
    def create(
        user_performing_action: DATestUser,
        name: str | None = None,
        user_ids: list[str] | None = None,
        cc_pair_ids: list[int] | None = None,
    ) -> DATestUserGroup:
        name = f"{name}-user-group" if name else f"test-user-group-{uuid4()}"

        request = {
            "name": name,
            "user_ids": user_ids or [],
            "cc_pair_ids": cc_pair_ids or [],
        }
        response = client.post(
            f"{API_SERVER_URL}/manage/admin/user-group",
            json=request,
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        test_user_group = DATestUserGroup(
            id=response.json()["id"],
            name=response.json()["name"],
            user_ids=[user["id"] for user in response.json()["users"]],
            cc_pair_ids=[cc_pair["id"] for cc_pair in response.json()["cc_pairs"]],
        )
        return test_user_group

    @staticmethod
    def edit(
        user_group: DATestUserGroup,
        user_performing_action: DATestUser,
    ) -> None:
        response = client.patch(
            f"{API_SERVER_URL}/manage/admin/user-group/{user_group.id}",
            json=user_group.model_dump(),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()

    @staticmethod
    def set_managed_cc_pairs(
        user_group: DATestUserGroup,
        cc_pairs: dict[int, ConnectorManageRole],
        user_performing_action: DATestUser,
    ) -> None:
        response = client.put(
            f"{API_SERVER_URL}/manage/admin/user-group/{user_group.id}/managed-cc-pairs",
            json={
                "cc_pairs": [
                    {"cc_pair_id": cc_pair_id, "role": role.value}
                    for cc_pair_id, role in cc_pairs.items()
                ]
            },
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        user_group.cc_pair_ids = [entry["cc_pair_id"] for entry in response.json()]

    @staticmethod
    def delete(
        user_group: DATestUserGroup,
        user_performing_action: DATestUser,
    ) -> None:
        response = client.delete(
            f"{API_SERVER_URL}/manage/admin/user-group/{user_group.id}",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()

    @staticmethod
    def add_users(
        user_group: DATestUserGroup,
        user_ids: list[str],
        user_performing_action: DATestUser,
    ) -> DATestUserGroup:
        request = {
            "user_ids": user_ids,
        }

        response = client.post(
            f"{API_SERVER_URL}/manage/admin/user-group/{user_group.id}/add-users",
            json=request,
            headers=user_performing_action.headers,
        )
        response.raise_for_status()

        user_group.user_ids = [user["id"] for user in response.json()["users"]]
        user_group.cc_pair_ids = [
            cc_pair["id"] for cc_pair in response.json()["cc_pairs"]
        ]
        user_group.name = response.json()["name"]
        return user_group

    @staticmethod
    def get_permissions(
        user_group: DATestUserGroup,
        user_performing_action: DATestUser,
        include_non_toggleable: bool = False,
    ) -> list[str]:
        return UserGroupManager.get_permissions_by_id(
            user_group.id, user_performing_action, include_non_toggleable
        )

    # *_by_id variants: SCIM tests hold only the group id the SCIM API returns, and
    # default-group tests hold the API model from get_default.

    @staticmethod
    def get_permissions_by_id(
        user_group_id: int | str,
        user_performing_action: DATestUser,
        include_non_toggleable: bool = False,
    ) -> list[str]:
        response = client.get(
            f"{API_SERVER_URL}/manage/admin/user-group/{user_group_id}/permissions",
            params=(
                {"include_non_toggleable": "true"} if include_non_toggleable else None
            ),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return response.json()

    @staticmethod
    def set_permissions_by_id(
        user_group_id: int | str,
        permissions: list[str],
        user_performing_action: DATestUser,
    ) -> httpx2.Response:
        return client.put(
            f"{API_SERVER_URL}/manage/admin/user-group/{user_group_id}/permissions",
            json={"permissions": permissions},
            headers=user_performing_action.headers,
        )

    @staticmethod
    def set_permissions(
        user_group: DATestUserGroup,
        permissions: list[str],
        user_performing_action: DATestUser,
    ) -> httpx2.Response:
        return UserGroupManager.set_permissions_by_id(
            user_group.id, permissions, user_performing_action
        )

    @staticmethod
    def set_manager_by_id(
        user_group_id: int | str,
        user_id: str,
        is_manager: bool,
        user_performing_action: DATestUser,
    ) -> httpx2.Response:
        return client.put(
            f"{API_SERVER_URL}/manage/admin/user-group/{user_group_id}/manager",
            json={"user_id": user_id, "is_manager": is_manager},
            headers=user_performing_action.headers,
        )

    @staticmethod
    def set_manager(
        user_group: DATestUserGroup,
        user: DATestUser,
        is_manager: bool,
        user_performing_action: DATestUser,
    ) -> httpx2.Response:
        """(De)assign a group manager. The target must already be a member."""
        return UserGroupManager.set_manager_by_id(
            user_group.id, user.id, is_manager, user_performing_action
        )

    @staticmethod
    def set_data_access_cc_pairs(
        user_group: DATestUserGroup,
        cc_pair_ids: list[int],
        user_performing_action: DATestUser,
    ) -> httpx2.Response:
        return client.put(
            f"{API_SERVER_URL}/manage/admin/user-group/{user_group.id}/data-access-cc-pairs",
            json={"cc_pair_ids": cc_pair_ids},
            headers=user_performing_action.headers,
        )

    @staticmethod
    def get_manager_ids(
        user_group_id: int | str, user_performing_action: DATestUser
    ) -> set[str]:
        response = client.get(
            f"{API_SERVER_URL}/manage/admin/user-group",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        for group in response.json():
            if str(group["id"]) == str(user_group_id):
                return {str(uid) for uid in group["manager_ids"]}
        raise AssertionError(f"group {user_group_id} not found")

    @staticmethod
    def get_all(
        user_performing_action: DATestUser,
        include_default: bool = False,
        include_users: bool = True,
    ) -> list[UserGroup]:
        params: dict[str, str] = {}
        if include_default:
            params["include_default"] = "true"
        if not include_users:
            params["include_users"] = "false"
        response = client.get(
            f"{API_SERVER_URL}/manage/admin/user-group",
            headers=user_performing_action.headers,
            params=params,
        )
        response.raise_for_status()
        return [UserGroup(**ug) for ug in response.json()]

    @staticmethod
    def get_default(
        user_performing_action: DATestUser,
        name: str,
    ) -> UserGroup:
        """Fetch a seeded default group ("Admin" or "Basic") by name."""
        all_groups = UserGroupManager.get_all(
            user_performing_action=user_performing_action,
            include_default=True,
        )
        match = next((g for g in all_groups if g.name == name and g.is_default), None)
        assert match is not None, (
            f"Default group {name!r} not found. "
            "Ensure the seed_default_groups migration has run."
        )
        return match

    @staticmethod
    def verify(
        user_group: DATestUserGroup,
        user_performing_action: DATestUser,
        verify_deleted: bool = False,
    ) -> None:
        all_user_groups = UserGroupManager.get_all(user_performing_action)
        for fetched_user_group in all_user_groups:
            if user_group.id == fetched_user_group.id:
                if verify_deleted:
                    raise ValueError(
                        f"User group {user_group.id} found but should be deleted"
                    )
                fetched_cc_ids = {cc_pair.id for cc_pair in fetched_user_group.cc_pairs}
                fetched_user_ids = {user.id for user in fetched_user_group.users}
                user_group_cc_ids = set(user_group.cc_pair_ids)
                user_group_user_ids = set(user_group.user_ids)
                if (
                    fetched_cc_ids == user_group_cc_ids
                    and fetched_user_ids == user_group_user_ids
                ):
                    return
        if not verify_deleted:
            raise ValueError(f"User group {user_group.id} not found")

    @staticmethod
    def wait_for_sync(
        user_performing_action: DATestUser,
        user_groups_to_check: list[DATestUserGroup] | None = None,
    ) -> None:
        start = time.time()
        while True:
            user_groups = UserGroupManager.get_all(user_performing_action)
            if user_groups_to_check:
                check_ids = {user_group.id for user_group in user_groups_to_check}
                user_group_ids = {user_group.id for user_group in user_groups}
                if not check_ids.issubset(user_group_ids):
                    raise RuntimeError("User group not found")
                user_groups = [
                    user_group
                    for user_group in user_groups
                    if user_group.id in check_ids
                ]
            if all(ug.is_up_to_date for ug in user_groups):
                print("User groups synced successfully.")
                DocumentIndexClient().refresh()
                return

            if time.time() - start > MAX_DELAY:
                raise TimeoutError(
                    f"User groups were not synced within the {MAX_DELAY} seconds"
                )
            else:
                print("User groups were not synced yet, waiting...")
            time.sleep(1)

    @staticmethod
    def wait_for_deletion_completion(
        user_groups_to_check: list[DATestUserGroup],
        user_performing_action: DATestUser,
    ) -> None:
        start = time.time()
        user_group_ids_to_check = {user_group.id for user_group in user_groups_to_check}
        while True:
            fetched_user_groups = UserGroupManager.get_all(user_performing_action)
            fetched_user_group_ids = {
                user_group.id for user_group in fetched_user_groups
            }
            if not user_group_ids_to_check.intersection(fetched_user_group_ids):
                DocumentIndexClient().refresh()
                return

            if time.time() - start > MAX_DELAY:
                raise TimeoutError(
                    f"User groups deletion was not completed within the {MAX_DELAY} seconds"
                )
            else:
                print("Some user groups are still being deleted, waiting...")
            time.sleep(1)
