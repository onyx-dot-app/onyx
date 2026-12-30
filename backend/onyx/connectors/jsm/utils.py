"""Helpers for building a JSM document from a request.

A JSM request is a Jira issue, so the field helpers and the issue URL live in
``onyx.connectors.jira.utils``. This module holds the servicedeskapi pieces
the Jira connector does not have: request comments (which include the
internal comments the Jira issue view hides) and attachment metadata.
"""

from collections.abc import Callable
from typing import Any

from onyx.connectors.jira.utils import rich_text
from onyx.connectors.jsm.models import JsmCommentPage
from onyx.utils.logger import setup_logger

logger = setup_logger()


def get_all_request_comments(
    fetch_page: Callable[..., JsmCommentPage], request_key: str
) -> list[dict[str, Any]]:
    """Every comment of a request. Each offset advances by the number of
    comments the previous page returned, not the page limit."""
    comments: list[dict[str, Any]] = []
    start = 0
    while True:
        page: JsmCommentPage = fetch_page(request_key=request_key, start=start)
        comments.extend(page.comments)
        if page.is_last_page:
            break
        start += len(page.comments)
    return comments


def get_all_request_attachments(
    fetch_page: Callable[..., Any], request_key: str
) -> list[dict[str, Any]]:
    """Every attachment of a request, same paging rule as comments."""
    attachments: list[dict[str, Any]] = []
    start = 0
    while True:
        page = fetch_page(request_key=request_key, start=start)
        attachments.extend(page.attachments)
        if page.is_last_page:
            break
        start += len(page.attachments)
    return attachments


def get_jsm_comment_strs(
    comments: list[dict[str, Any]], comment_email_blacklist: tuple[str, ...] = ()
) -> list[str]:
    """The plain text of each comment, skipping the blacklisted authors.

    A comment body is Atlassian Document Format on Cloud and a string on
    Server / Data Center, so it goes through ``rich_text``.
    """
    comment_strs: list[str] = []
    for comment in comments:
        try:
            author: Any = comment.get("author") or {}
            email = author.get("emailAddress") or author.get("email")
            if email in comment_email_blacklist:
                continue
            comment_strs.append(rich_text(comment.get("body")))
        except Exception as e:
            logger.error("Failed to process comment due to an error: %s", e)
            continue
    return comment_strs


def format_attachment_lines(attachments: list[dict[str, Any]]) -> list[str]:
    """Each attachment as one line of text, so the ticket carries the names
    of its files without fetching them."""
    lines: list[str] = []
    for attachment in attachments:
        filename: Any = attachment.get("filename") or attachment.get("title")
        if isinstance(filename, str) and filename:
            lines.append(f"Attachment: {filename}")
    return lines
