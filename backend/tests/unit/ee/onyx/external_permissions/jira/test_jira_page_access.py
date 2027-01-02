import logging
from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest
from pytest import LogCaptureFixture

from ee.onyx.external_permissions.jira.page_access import (
    get_issue_permissions,
    get_project_permissions,
)
from onyx.access.models import ExternalAccess
from onyx.connectors.jira.source_operations import JiraApiError, JiraSourceOperations

PROJECT_KEY = "PROJ"


def _permission(holder: dict[str, Any]) -> dict[str, Any]:
    return {"id": 1, "permission": "BROWSE_PROJECTS", "holder": holder}


def _project_permissions(*permissions: dict[str, Any]) -> dict[str, Any]:
    return {"permissions": list(permissions)}


def _gateway(*, is_cloud: bool) -> MagicMock:
    gateway = create_autospec(JiraSourceOperations, instance=True)
    gateway._is_cloud.return_value = is_cloud
    return gateway


def _project_access(gateway: MagicMock) -> ExternalAccess:
    result = get_project_permissions(gateway, PROJECT_KEY)
    assert result is not None
    return result.project_access


def test_cloud_direct_user_holder_still_uses_account_id_shape() -> None:
    gateway = _gateway(is_cloud=True)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission(
            {
                "type": "user",
                "value": "cloud-account-id",
                "user": {
                    "accountId": "cloud-account-id",
                    "emailAddress": "cloud@example.com",
                    "displayName": "Cloud User",
                    "active": True,
                },
            }
        )
    )

    external_access = _project_access(gateway)

    assert external_access is not None
    assert external_access.external_user_emails == {"cloud@example.com"}
    assert external_access.external_user_group_ids == set()
    assert external_access.is_public is False


def test_dc_direct_user_holder_accepts_email_without_account_id() -> None:
    gateway = _gateway(is_cloud=False)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission(
            {
                "type": "user",
                "parameter": "dc-user",
                "user": {
                    "name": "dc-user",
                    "key": "JIRAUSER10000",
                    "emailAddress": "dc-user@example.com",
                    "displayName": "DC User",
                    "active": True,
                },
            }
        )
    )

    external_access = _project_access(gateway)

    assert external_access is not None
    assert external_access.external_user_emails == {"dc-user@example.com"}
    assert external_access.external_user_group_ids == set()
    assert external_access.is_public is False


def test_direct_group_holders_use_the_group_name() -> None:
    """Cloud sends the group id in `value` and the name in `parameter`. Data
    Center sends only `parameter`. Group sync stores names."""
    gateway = _gateway(is_cloud=False)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission(
            {
                "type": "group",
                "parameter": "cloud-group",
                "value": "ca85fac0-d974-40ca-a615-7af99c48d24f",
                "expand": "group",
            }
        ),
        _permission({"type": "group", "parameter": "dc-group"}),
        _permission(
            {
                "type": "group",
                "value": "6b2a1d4e-0000-4000-8000-000000000000",
                "group": {"name": "expanded-group"},
            }
        ),
    )

    external_access = _project_access(gateway)

    assert external_access is not None
    assert external_access.external_user_emails == set()
    assert external_access.external_user_group_ids == {
        "cloud-group",
        "dc-group",
        "expanded-group",
    }
    assert external_access.is_public is False


def test_project_role_preserves_cloud_account_id_and_group_name_paths() -> None:
    gateway = _gateway(is_cloud=True)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission({"type": "projectRole", "value": "10010"})
    )
    gateway.get_project_role.return_value = {
        "actors": [
            {"actorGroup": {"name": "jira-users"}},
            {
                "actorUser": {"accountId": "cloud-account-id"},
            },
        ]
    }
    gateway.get_user.return_value = {
        "accountType": "atlassian",
        "emailAddress": "cloud-role-user@example.com",
    }

    external_access = _project_access(gateway)

    assert external_access is not None
    assert external_access.external_user_emails == {"cloud-role-user@example.com"}
    assert external_access.external_user_group_ids == {"jira-users"}
    gateway.get_user.assert_called_once_with(user_id="cloud-account-id")


def test_project_role_dc_user_actor_uses_name_for_lookup() -> None:
    gateway = _gateway(is_cloud=False)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission({"type": "projectRole", "parameter": "10010"})
    )
    gateway.get_project_role.return_value = {
        "actors": [
            {
                "actorUser": {"name": "dc-user", "key": "JIRAUSER10000"},
            },
        ]
    }
    gateway.get_user.return_value = {
        "emailAddress": "dc-role-user@example.com",
    }

    external_access = _project_access(gateway)

    assert external_access is not None
    assert external_access.external_user_emails == {"dc-role-user@example.com"}
    assert external_access.external_user_group_ids == set()
    gateway.get_user.assert_called_once_with(user_id="dc-user")


def test_project_role_group_actor_uses_raw_actor_group_fallback() -> None:
    gateway = _gateway(is_cloud=False)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission({"type": "projectRole", "parameter": "10010"})
    )
    gateway.get_project_role.return_value = {
        "actors": [
            {"raw": {"actorGroup": {"name": "raw-dc-group"}}},
        ]
    }

    external_access = _project_access(gateway)

    assert external_access is not None
    assert external_access.external_user_emails == set()
    assert external_access.external_user_group_ids == {"raw-dc-group"}
    assert external_access.is_public is False


def test_dynamic_only_holders_remain_empty_private_access(
    caplog: LogCaptureFixture,
) -> None:
    gateway = _gateway(is_cloud=False)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission({"type": "reporter"}),
        _permission({"type": "assignee"}),
    )

    with caplog.at_level(logging.WARNING):
        external_access = _project_access(gateway)

    assert external_access is not None
    assert external_access.external_user_emails == set()
    assert external_access.external_user_group_ids == set()
    assert external_access.is_public is False
    assert all(record.levelno < logging.ERROR for record in caplog.records)


def test_project_role_dc_flat_group_actor_resolves_via_type_discriminator() -> None:
    """A DC project-role actor with `type=atlassian-group-role-actor` and the
    group identifier under `name` (no nested `actorGroup`) resolves to that
    group."""
    gateway = _gateway(is_cloud=False)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission({"type": "projectRole", "parameter": "10002"})
    )
    gateway.get_project_role.return_value = {
        "actors": [
            {
                "id": 12345,
                "displayName": "jira-administrators",
                "type": "atlassian-group-role-actor",
                "name": "jira-administrators",
            },
        ]
    }

    external_access = _project_access(gateway)

    assert external_access is not None
    assert external_access.external_user_emails == set()
    assert external_access.external_user_group_ids == {"jira-administrators"}
    assert external_access.is_public is False
    gateway.get_user.assert_not_called()


def test_project_role_dc_flat_user_actor_resolves_via_type_discriminator() -> None:
    """Jira DC user actors are also flat: `type=atlassian-user-role-actor`
    with the DC username under `name`. Lookup must go through `jira.user(id=...)`."""
    gateway = _gateway(is_cloud=False)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission({"type": "projectRole", "parameter": "10002"})
    )
    gateway.get_project_role.return_value = {
        "actors": [
            {
                "id": 67890,
                "displayName": "DC Flat User",
                "type": "atlassian-user-role-actor",
                "name": "dc-flat-user",
            },
        ]
    }
    gateway.get_user.return_value = {
        "emailAddress": "dc-flat-user@example.com",
    }

    external_access = _project_access(gateway)

    assert external_access is not None
    assert external_access.external_user_emails == {"dc-flat-user@example.com"}
    assert external_access.external_user_group_ids == set()
    assert external_access.is_public is False
    gateway.get_user.assert_called_once_with(user_id="dc-flat-user")


def test_project_role_dc_flat_mixed_actors_resolve_groups_and_users() -> None:
    """A single role on DC can mix group and user actors; both flat shapes
    should be classified correctly in one pass."""
    gateway = _gateway(is_cloud=False)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission({"type": "projectRole", "parameter": "10002"})
    )
    gateway.get_project_role.return_value = {
        "actors": [
            {
                "id": 1,
                "displayName": "jira-developers",
                "type": "atlassian-group-role-actor",
                "name": "jira-developers",
            },
            {
                "id": 2,
                "displayName": "release-team",
                "type": "atlassian-group-role-actor",
                "name": "release-team",
            },
            {
                "id": 3,
                "displayName": "DC User One",
                "type": "atlassian-user-role-actor",
                "name": "dc-user-1",
            },
        ]
    }
    gateway.get_user.return_value = {
        "emailAddress": "dc-user-1@example.com",
    }

    external_access = _project_access(gateway)

    assert external_access is not None
    assert external_access.external_user_emails == {"dc-user-1@example.com"}
    assert external_access.external_user_group_ids == {
        "jira-developers",
        "release-team",
    }
    assert external_access.is_public is False
    gateway.get_user.assert_called_once_with(user_id="dc-user-1")


def test_project_role_unknown_actor_type_is_still_unsupported(
    caplog: LogCaptureFixture,
) -> None:
    """A flat actor whose `type` doesn't match either known discriminator must
    fall through to the unsupported branch — guards against silently mis-routing
    future Atlassian actor types into groups/users."""
    gateway = _gateway(is_cloud=False)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission({"type": "projectRole", "parameter": "10002"})
    )
    gateway.get_project_role.return_value = {
        "actors": [
            {
                "id": 1,
                "displayName": "some-future-actor",
                "type": "atlassian-future-role-actor",
                "name": "future",
            },
        ]
    }

    with caplog.at_level(logging.WARNING):
        external_access = _project_access(gateway)

    assert external_access is not None
    assert external_access.external_user_emails == set()
    assert external_access.external_user_group_ids == set()
    assert any(
        "unsupported actor shape" in record.getMessage() for record in caplog.records
    )


def _issue(**fields: Any) -> dict[str, Any]:
    return {"id": "1", "key": f"{PROJECT_KEY}-1", "fields": fields}


def test_issue_field_grants_add_the_issue_users_and_groups() -> None:
    gateway = _gateway(is_cloud=True)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission({"type": "group", "parameter": "devs", "value": "g-1"}),
        _permission(
            {
                "type": "userCustomField",
                "parameter": "customfield_1",
                "value": "customfield_1",
            }
        ),
        _permission({"type": "groupCustomField", "parameter": "customfield_2"}),
        _permission({"type": "reporter"}),
    )
    project_access = get_project_permissions(gateway, PROJECT_KEY)
    assert project_access is not None
    assert project_access.user_field_ids == ["customfield_1", "reporter"]
    assert project_access.group_field_ids == ["customfield_2"]

    issue = _issue(
        customfield_1=[
            {"accountId": "a-1", "emailAddress": "picked@example.com"},
            {"accountId": "app-1", "accountType": "app"},
        ],
        customfield_2={"name": "auditors", "groupId": "g-2"},
        reporter={"accountId": "a-2", "accountType": "atlassian"},
        assignee={"accountId": "a-3", "emailAddress": "assignee@example.com"},
    )
    gateway.get_user.return_value = {
        "accountId": "a-2",
        "accountType": "atlassian",
        "emailAddress": "reporter@example.com",
    }
    cache: dict[str, str | None] = {}

    access = get_issue_permissions(gateway, project_access, issue, cache)
    get_issue_permissions(gateway, project_access, issue, cache)

    # The assignee holder is not in the scheme, so the assignee gets nothing.
    assert access.external_user_emails == {
        "picked@example.com",
        "reporter@example.com",
    }
    assert access.external_user_group_ids == {"devs", "auditors"}
    assert access.is_public is False
    # One lookup for the reporter across both issues; none for the app user.
    gateway.get_user.assert_called_once_with(user_id="a-2")


def test_issue_without_field_values_keeps_the_project_access() -> None:
    gateway = _gateway(is_cloud=True)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission({"type": "userCustomField", "parameter": "customfield_1"}),
    )
    project_access = get_project_permissions(gateway, PROJECT_KEY)
    assert project_access is not None

    access = get_issue_permissions(
        gateway, project_access, _issue(customfield_1=None), {}
    )

    assert access == ExternalAccess(
        external_user_emails=set(), external_user_group_ids=set(), is_public=False
    )


def test_public_project_ignores_issue_field_grants() -> None:
    gateway = _gateway(is_cloud=True)
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission({"type": "applicationRole"}),
        _permission({"type": "userCustomField", "parameter": "customfield_1"}),
    )
    project_access = get_project_permissions(gateway, PROJECT_KEY)
    assert project_access is not None
    assert project_access.user_field_ids == []

    access = get_issue_permissions(
        gateway,
        project_access,
        _issue(customfield_1={"emailAddress": "picked@example.com"}),
        {},
    )

    assert access.is_public is True
    assert access.external_user_emails == set()


def _reporter_grant(gateway: MagicMock) -> Any:
    gateway.get_project_permission_scheme.return_value = _project_permissions(
        _permission({"type": "user", "user": {"emailAddress": "lead@example.com"}}),
        _permission({"type": "reporter"}),
    )
    project_access = get_project_permissions(gateway, PROJECT_KEY)
    assert project_access is not None
    return project_access


def test_issue_user_jira_cannot_find_gets_no_access() -> None:
    gateway = _gateway(is_cloud=True)
    project_access = _reporter_grant(gateway)
    gateway.get_user.side_effect = JiraApiError("gone", status_code=404)
    issue = _issue(reporter={"accountId": "deleted-1"})
    cache: dict[str, str | None] = {}

    access = get_issue_permissions(gateway, project_access, issue, cache)
    get_issue_permissions(gateway, project_access, issue, cache)

    assert access.external_user_emails == {"lead@example.com"}
    gateway.get_user.assert_called_once_with(user_id="deleted-1")


def test_issue_user_lookup_errors_other_than_not_found_propagate() -> None:
    gateway = _gateway(is_cloud=True)
    project_access = _reporter_grant(gateway)
    gateway.get_user.side_effect = JiraApiError("busy", status_code=503)

    with pytest.raises(JiraApiError):
        get_issue_permissions(
            gateway, project_access, _issue(reporter={"accountId": "a-1"}), {}
        )
