"""Creates the Jira test project for issue-level Browse Projects grants.

The project ``OIG`` on the CI site uses its own permission scheme. The scheme
grants Browse Projects to the CI account, Reporter, Assignee, a user picker
field and a group picker field. Each issue puts different people in those
fields. The script finds objects by name and creates only the missing ones, so
it is safe to run again. It changes no other project or scheme.

Run from ``backend/`` (the CI account must be a Jira administrator):

    uv run --frozen python -m tests.daily.connectors.jira.issue_grant_fixture
"""

from typing import Any

import requests

from tests.utils.aws_secrets import get_secrets
from tests.utils.secret_names import TestSecret

SITE = "https://danswerai.atlassian.net"
PROJECT_KEY = "OIG"
USER_FIELD_NAME = "Onyx CI viewers"
GROUP_FIELD_NAME = "Onyx CI viewer groups"
SCHEME_NAME = "Onyx CI issue-level grants"

# The people each issue grants access to through its fields.
FIELD_USER_EMAIL = "pablo@onyx.app"
FIELD_GROUP_NAME = "Yuhong Only No Chris Allowed"
ASSIGNEE_EMAIL = "hagen@danswer.ai"

# Summary -> what the issue puts in its grant fields.
ISSUE_USER_FIELD = "Visible through the user field"
ISSUE_GROUP_FIELD = "Visible through the group field"
ISSUE_ASSIGNEE = "Visible to the assignee"
ISSUE_NO_GRANT = "Visible only through the project grant"

_API = f"{SITE}/rest/api/3"
_USER_PICKER = "com.atlassian.jira.plugin.system.customfieldtypes:multiuserpicker"
_USER_SEARCHER = (
    "com.atlassian.jira.plugin.system.customfieldtypes:userpickergroupsearcher"
)
_GROUP_PICKER = "com.atlassian.jira.plugin.system.customfieldtypes:multigrouppicker"
_GROUP_SEARCHER = (
    "com.atlassian.jira.plugin.system.customfieldtypes:grouppickersearcher"
)
_PROJECT_TEMPLATE = "com.pyxis.greenhopper.jira:gh-simplified-kanban-classic"


class _Jira:
    def __init__(self) -> None:
        secrets = get_secrets([TestSecret.JIRA_USER_EMAIL, TestSecret.JIRA_API_TOKEN])
        self.session = requests.Session()
        self.session.auth = (
            secrets[TestSecret.JIRA_USER_EMAIL],
            secrets[TestSecret.JIRA_API_TOKEN].strip(),
        )

    def call(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self.session.request(method, _API + path, timeout=60, **kwargs)
        if not response.ok:
            raise RuntimeError(
                f"{method} {path} -> {response.status_code}: {response.text[:500]}"
            )
        return response.json() if response.content else None


def _account_id(jira: _Jira, email: str) -> str:
    users = jira.call("GET", "/user/search", params={"query": email})
    matches = [user for user in users if user.get("emailAddress") == email]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one Jira user with email {email}")
    return matches[0]["accountId"]


def _field_id(jira: _Jira, name: str, field_type: str, searcher: str) -> str:
    # `GET /field` can serve a stale list; the field search is current.
    found = jira.call("GET", "/field/search", params={"query": name, "type": "custom"})
    matches = [field["id"] for field in found["values"] if field["name"] == name]
    if len(matches) > 1:
        raise RuntimeError(f"More than one Jira field is named {name}: {matches}")
    if matches:
        return matches[0]
    created = jira.call(
        "POST",
        "/field",
        json={"name": name, "type": field_type, "searcherKey": searcher},
    )
    print(f"Created field {name}: {created['id']}")
    return created["id"]


def _ensure_global_context(jira: _Jira, field_id: str) -> None:
    contexts = jira.call("GET", f"/field/{field_id}/context")
    if contexts.get("values"):
        return
    jira.call(
        "POST",
        f"/field/{field_id}/context",
        json={"name": "Default", "projectIds": [], "issueTypeIds": []},
    )
    print(f"Created a global context for {field_id}")


def _scheme_id(
    jira: _Jira,
    ci_account_id: str,
    assignee_account_id: str,
    user_field_id: str,
    group_field_id: str,
) -> int:
    for scheme in jira.call("GET", "/permissionscheme")["permissionSchemes"]:
        if scheme["name"] == SCHEME_NAME:
            return scheme["id"]
    ci_account = {"type": "user", "parameter": ci_account_id}
    permissions = [
        {"permission": "BROWSE_PROJECTS", "holder": ci_account},
        {"permission": "BROWSE_PROJECTS", "holder": {"type": "reporter"}},
        {"permission": "BROWSE_PROJECTS", "holder": {"type": "assignee"}},
        {
            "permission": "BROWSE_PROJECTS",
            "holder": {"type": "userCustomField", "parameter": user_field_id},
        },
        {
            "permission": "BROWSE_PROJECTS",
            "holder": {"type": "groupCustomField", "parameter": group_field_id},
        },
        {
            "permission": "ASSIGNABLE_USER",
            "holder": {"type": "user", "parameter": assignee_account_id},
        },
    ] + [
        {"permission": permission, "holder": ci_account}
        for permission in (
            "ADMINISTER_PROJECTS",
            "CREATE_ISSUES",
            "EDIT_ISSUES",
            "ASSIGN_ISSUES",
            "SCHEDULE_ISSUES",
            "TRANSITION_ISSUES",
            "RESOLVE_ISSUES",
            "CLOSE_ISSUES",
            "ADD_COMMENTS",
        )
    ]
    created = jira.call(
        "POST",
        "/permissionscheme",
        json={
            "name": SCHEME_NAME,
            "description": "Onyx CI: issue-level Browse Projects grants. "
            "Used by tests/daily/connectors/jira.",
            "permissions": permissions,
        },
    )
    print(f"Created permission scheme {created['id']}")
    return created["id"]


def _project_id(jira: _Jira, ci_account_id: str, scheme_id: int) -> str:
    projects = jira.call("GET", "/project/search", params={"keys": PROJECT_KEY})
    if projects["values"]:
        project_id = projects["values"][0]["id"]
    else:
        created = jira.call(
            "POST",
            "/project",
            json={
                "key": PROJECT_KEY,
                "name": "Onyx CI issue grants",
                "projectTypeKey": "software",
                "projectTemplateKey": _PROJECT_TEMPLATE,
                "leadAccountId": ci_account_id,
                "assigneeType": "UNASSIGNED",
            },
        )
        project_id = str(created["id"])
        print(f"Created project {PROJECT_KEY}: {project_id}")
    current = jira.call("GET", f"/project/{PROJECT_KEY}/permissionscheme")
    if current["id"] != scheme_id:
        jira.call(
            "PUT", f"/project/{PROJECT_KEY}/permissionscheme", json={"id": scheme_id}
        )
        print(f"Assigned permission scheme {scheme_id} to {PROJECT_KEY}")
    return project_id


def _add_fields_to_screens(jira: _Jira, project_id: str, field_ids: list[str]) -> None:
    """Puts the fields on every screen the project's issue types use, so the
    API can set them."""
    type_schemes = jira.call(
        "GET", "/issuetypescreenscheme/project", params={"projectId": project_id}
    )["values"]
    screen_ids: set[int] = set()
    for type_scheme in type_schemes:
        mappings = jira.call(
            "GET",
            "/issuetypescreenscheme/mapping",
            params={
                "issueTypeScreenSchemeId": type_scheme["issueTypeScreenScheme"]["id"]
            },
        )["values"]
        for mapping in mappings:
            screen_schemes = jira.call(
                "GET", "/screenscheme", params={"id": mapping["screenSchemeId"]}
            )["values"]
            for screen_scheme in screen_schemes:
                screen_ids.update(screen_scheme["screens"].values())
    for screen_id in sorted(screen_ids):
        tab_id = jira.call("GET", f"/screens/{screen_id}/tabs")[0]["id"]
        present = {
            field["id"]
            for field in jira.call("GET", f"/screens/{screen_id}/tabs/{tab_id}/fields")
        }
        for field_id in field_ids:
            if field_id not in present:
                jira.call(
                    "POST",
                    f"/screens/{screen_id}/tabs/{tab_id}/fields",
                    json={"fieldId": field_id},
                )
                print(f"Added {field_id} to screen {screen_id}")


def _ensure_issue(jira: _Jira, summary: str, fields: dict[str, Any]) -> str:
    found = jira.call(
        "GET",
        "/search/jql",
        params={
            "jql": f'project = "{PROJECT_KEY}" AND summary ~ "\\"{summary}\\""',
            "fields": "summary",
        },
    )["issues"]
    exact = [issue for issue in found if issue["fields"]["summary"] == summary]
    if exact:
        key = exact[0]["key"]
        jira.call("PUT", f"/issue/{key}", json={"fields": fields})
        return key
    created = jira.call(
        "POST",
        "/issue",
        json={
            "fields": {
                "project": {"key": PROJECT_KEY},
                "summary": summary,
                "issuetype": {"name": "Task"},
                **fields,
            }
        },
    )
    print(f"Created issue {created['key']}: {summary}")
    return created["key"]


def main() -> None:
    jira = _Jira()
    ci_account_id = jira.call("GET", "/myself")["accountId"]
    field_user_id = _account_id(jira, FIELD_USER_EMAIL)
    assignee_id = _account_id(jira, ASSIGNEE_EMAIL)
    user_field_id = _field_id(jira, USER_FIELD_NAME, _USER_PICKER, _USER_SEARCHER)
    group_field_id = _field_id(jira, GROUP_FIELD_NAME, _GROUP_PICKER, _GROUP_SEARCHER)
    for field_id in (user_field_id, group_field_id):
        _ensure_global_context(jira, field_id)
    scheme_id = _scheme_id(
        jira, ci_account_id, assignee_id, user_field_id, group_field_id
    )
    project_id = _project_id(jira, ci_account_id, scheme_id)
    _add_fields_to_screens(jira, project_id, [user_field_id, group_field_id])

    empty: dict[str, Any] = {user_field_id: None, group_field_id: None}
    issues = {
        ISSUE_USER_FIELD: {
            **empty,
            user_field_id: [{"accountId": field_user_id}],
            "assignee": None,
        },
        ISSUE_GROUP_FIELD: {
            **empty,
            group_field_id: [{"name": FIELD_GROUP_NAME}],
            "assignee": None,
        },
        ISSUE_ASSIGNEE: {**empty, "assignee": {"accountId": assignee_id}},
        ISSUE_NO_GRANT: {**empty, "assignee": None},
    }
    for summary, fields in issues.items():
        key = _ensure_issue(jira, summary, fields)
        print(f"{key}: {summary}")


if __name__ == "__main__":
    main()
