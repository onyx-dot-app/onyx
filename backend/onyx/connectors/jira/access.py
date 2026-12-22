"""
Permissioning / AccessControl logic for JIRA Projects + Issues.
"""

from collections.abc import Callable
from typing import Any, cast

from onyx.access.models import ExternalAccess
from onyx.connectors.jira.models import JiraProjectAccess
from onyx.connectors.jira.source_operations import JiraSourceOperations
from onyx.utils.variable_functionality import (
    fetch_versioned_implementation,
    global_version,
)

_PAGE_ACCESS_MODULE = "onyx.external_permissions.jira.page_access"


def get_project_permissions(
    source_operations: JiraSourceOperations,
    jira_project: str,
) -> JiraProjectAccess | None:
    """
    Fetch the project-level permissions / access-control.
    This functionality requires Enterprise Edition.

    Args:
        source_operations: The Jira gateway.
        jira_project: The JIRA project string.

    Returns:
        The project's access. None if EE is not enabled or no restrictions found.
    """

    if not global_version.is_ee_version():
        return None

    ee_get_project_permissions = cast(
        Callable[
            [JiraSourceOperations, str],
            JiraProjectAccess | None,
        ],
        fetch_versioned_implementation(_PAGE_ACCESS_MODULE, "get_project_permissions"),
    )

    return ee_get_project_permissions(source_operations, jira_project)


def get_issue_permissions(
    source_operations: JiraSourceOperations,
    project_access: JiraProjectAccess,
    issue: dict[str, Any],
    user_email_cache: dict[str, str | None],
) -> ExternalAccess | None:
    """The access of one issue: the project's access plus the users and groups
    in the issue fields that the project's scheme grants Browse Projects to.
    None if EE is not enabled."""
    if not global_version.is_ee_version():
        return None

    ee_get_issue_permissions = cast(
        Callable[
            [
                JiraSourceOperations,
                JiraProjectAccess,
                dict[str, Any],
                dict[str, str | None],
            ],
            ExternalAccess,
        ],
        fetch_versioned_implementation(_PAGE_ACCESS_MODULE, "get_issue_permissions"),
    )

    return ee_get_issue_permissions(
        source_operations, project_access, issue, user_email_cache
    )
