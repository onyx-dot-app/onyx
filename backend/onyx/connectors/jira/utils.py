import os
from typing import Any
from urllib.parse import urlparse

from onyx.connectors.models import BasicExpertInfo
from onyx.utils.logger import setup_logger

logger = setup_logger()


PROJECT_URL_PAT = "projects"
JIRA_SERVER_API_VERSION = os.environ.get("JIRA_SERVER_API_VERSION") or "2"
JIRA_CLOUD_API_VERSION = os.environ.get("JIRA_CLOUD_API_VERSION") or "3"

BROWSE_PROJECTS_PERMISSION = "BROWSE_PROJECTS"
HOLDER_TYPE_ANYONE = "anyone"
HOLDER_TYPE_APPLICATION_ROLE = "applicationRole"
HOLDER_TYPE_USER = "user"
HOLDER_TYPE_PROJECT_ROLE = "projectRole"
HOLDER_TYPE_GROUP = "group"

HOLDER_TYPE_REPORTER = "reporter"
HOLDER_TYPE_ASSIGNEE = "assignee"
HOLDER_TYPE_USER_CUSTOM_FIELD = "userCustomField"
HOLDER_TYPE_GROUP_CUSTOM_FIELD = "groupCustomField"

SUPPORTED_STATIC_HOLDER_TYPES = {
    HOLDER_TYPE_ANYONE,
    HOLDER_TYPE_APPLICATION_ROLE,
    HOLDER_TYPE_USER,
    HOLDER_TYPE_PROJECT_ROLE,
    HOLDER_TYPE_GROUP,
}

# Grants that Jira evaluates per issue: the users or groups in a field of each
# issue can browse that issue.
ISSUE_FIELD_HOLDER_TYPES = {
    HOLDER_TYPE_REPORTER,
    HOLDER_TYPE_ASSIGNEE,
    HOLDER_TYPE_USER_CUSTOM_FIELD,
    HOLDER_TYPE_GROUP_CUSTOM_FIELD,
}

MAPPABLE_HOLDER_TYPES = SUPPORTED_STATIC_HOLDER_TYPES | ISSUE_FIELD_HOLDER_TYPES

# Jira DC/Server returns project-role actors flat with this `type` discriminator;
# Jira Cloud v3 instead wraps them in nested `actorGroup` / `actorUser` objects.
ATLASSIAN_GROUP_ROLE_ACTOR_TYPE = "atlassian-group-role-actor"
ATLASSIAN_USER_ROLE_ACTOR_TYPE = "atlassian-user-role-actor"


def best_effort_basic_expert_info(obj: Any) -> BasicExpertInfo | None:
    display_name = None
    email = None

    try:
        if hasattr(obj, "displayName"):
            display_name = obj.displayName
        else:
            display_name = obj.get("displayName")

        if hasattr(obj, "emailAddress"):
            email = obj.emailAddress
        else:
            email = obj.get("emailAddress")

    except Exception:
        return None

    if not email and not display_name:
        return None

    return BasicExpertInfo(display_name=display_name, email=email)


def get_issue_field(issue: dict[str, Any], field: str) -> Any:
    """A field of a raw issue, or None when the issue does not have it."""
    fields: Any = issue.get("fields")
    if not isinstance(fields, dict):
        return None
    return fields.get(field)


def get_named_field(issue: dict[str, Any], field: str) -> str | None:
    """The ``name`` of an object field of a raw issue (priority, status, ...)."""
    value: Any = get_issue_field(issue, field)
    if isinstance(value, dict):
        name: Any = value.get("name")
        return name if isinstance(name, str) else None
    return None


def extract_text_from_adf(adf: dict | None) -> str:
    """Extracts plain text from Atlassian Document Format:
    https://developer.atlassian.com/cloud/jira/platform/apis/document/structure/
    """
    texts: list[str] = []

    def _extract(node: dict) -> None:
        if node.get("type") == "text":
            text = node.get("text", "")
            if text:
                texts.append(text)
        for child in node.get("content", []):
            _extract(child)

    if adf is not None:
        _extract(adf)
    return " ".join(texts)


def rich_text(value: Any) -> str:
    """Plain text of a Jira rich-text value: a string on REST v2, Atlassian
    Document Format on REST v3."""
    if isinstance(value, str):
        return value
    return extract_text_from_adf(value if isinstance(value, dict) else None)


def issue_field_text(value: Any) -> str:
    """Plain text of an arbitrary Jira issue field value, for indexing.

    Custom fields arrive in many shapes: rich text (string or ADF), plain
    scalars, option objects (``{"value": ...}``), named objects
    (``{"name": ...}``), users (``{"displayName": ...}``), and lists of any
    of those (multi-select, labels, checkboxes). Anything unrecognized
    renders as empty text rather than a repr, so a field the connector does
    not understand never pollutes the indexed document.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return ", ".join(
            text for item in value if (text := issue_field_text(item))
        )
    if isinstance(value, dict):
        # Atlassian Document Format carries a top-level "type": "doc".
        if value.get("type") == "doc":
            return extract_text_from_adf(value)
        for key in ("value", "name", "displayName"):
            if key in value:
                # Cascading selects nest the child option under "child";
                # index both levels, e.g. "Hardware, Laptop".
                child_text = issue_field_text(value.get("child"))
                parts = [issue_field_text(value[key]), child_text]
                return ", ".join(part for part in parts if part)
        return issue_field_text(value.get("child"))


def build_jira_url(jira_base_url: str, issue_key: str) -> str:
    """
    Get the url used to access an issue in the UI.
    """
    return f"{jira_base_url}/browse/{issue_key}"


def extract_jira_project(url: str) -> tuple[str, str]:
    parsed_url = urlparse(url)
    jira_base = parsed_url.scheme + "://" + parsed_url.netloc

    split_path = parsed_url.path.split("/")
    if PROJECT_URL_PAT in split_path:
        project_pos = split_path.index(PROJECT_URL_PAT)
        if len(split_path) > project_pos + 1:
            jira_project = split_path[project_pos + 1]
        else:
            raise ValueError("No project name found in the URL")
    else:
        raise ValueError("'projects' not found in the URL")

    return jira_base, jira_project


def get_comment_strs(
    issue: dict[str, Any], comment_email_blacklist: tuple[str, ...] = ()
) -> list[str]:
    comment_field: dict[str, Any] = get_issue_field(issue, "comment") or {}
    comment_strs: list[str] = []
    for comment in comment_field.get("comments", []):
        try:
            author: dict[str, Any] = comment.get("author") or {}
            if author.get("emailAddress") in comment_email_blacklist:
                continue  # Skip adding comment if author's email is in blacklist

            comment_strs.append(rich_text(comment.get("body")))
        except Exception as e:
            logger.error("Failed to process comment due to an error: %s", e)
            continue

    return comment_strs
