"""Helpers for reading Jira / Jira Service Management REST API responses."""

from __future__ import annotations

import logging
from typing import Any

from onyx.connectors.models import BasicExpertInfo

logger = logging.getLogger(__name__)

JSM_CLOUD_SERVICE_MANAGER_API_VERSION = "3.0"
JSM_SERVER_SERVICE_MANAGER_API_VERSION = "1.0"
JSM_CLOUD_JIRA_API_VERSION = "3"
JSM_SERVER_JIRA_API_VERSION = "2"


def _attr_or_get(obj: Any, name: str) -> Any:
    if hasattr(obj, name):
        return getattr(obj, name)  # ods: ignore[getattr] dynamic SDK-object attribute
    return obj.get(name) if isinstance(obj, dict) else None


def best_effort_basic_expert_info(obj: Any) -> BasicExpertInfo | None:
    """Best-effort person info from a Jira user or a JSM request participant.

    Handles both the issue reporter/assignee shape (displayName/emailAddress
    on Cloud, name/username on Server) and the Service Management request
    participant shape (name/email).
    """
    display_name = None
    email = None

    try:
        display_name = (
            _attr_or_get(obj, "displayName")
            or _attr_or_get(obj, "display_name")
            or _attr_or_get(obj, "name")
        )
        email = _attr_or_get(obj, "emailAddress") or _attr_or_get(obj, "email")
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
    """The name of an object field of a raw issue (status, priority, ...)."""
    value = get_issue_field(issue, field)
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


def build_jira_url(jira_base_url: str, issue_key: str) -> str:
    """The URL used to access a request in the Jira UI."""
    return f"{jira_base_url}/browse/{issue_key}"


def get_comment_strs_from_list(
    comments: list[dict[str, Any]],
    comment_email_blacklist: tuple[str, ...] = (),
) -> list[str]:
    """Comment bodies, minus the blacklisted authors.

    comment_email_blacklist is matched case-insensitively.
    """
    blacklisted = {e.lower() for e in comment_email_blacklist}
    comment_strs: list[str] = []
    for comment in comments:
        try:
            author: dict[str, Any] = comment.get("author") or {}
            author_email = str(author.get("emailAddress") or author.get("email") or "")
            if author_email.lower() in blacklisted:
                continue  # Skip adding comment if author's email is in blacklist

            comment_strs.append(rich_text(comment.get("body")))
        except Exception as e:
            logger.error("Failed to process comment due to an error: %s", e)
            continue

    return comment_strs


def get_comment_strs(
    issue: dict[str, Any], comment_email_blacklist: tuple[str, ...] = ()
) -> list[str]:
    """Comment bodies of a raw issue, minus the blacklisted authors."""
    comment_field: dict[str, Any] = get_issue_field(issue, "comment") or {}
    return get_comment_strs_from_list(
        comment_field.get("comments", []), comment_email_blacklist
    )
