"""The servicedeskapi helpers: offset paging, comment text with the author
blacklist, and attachment lines."""

from unittest.mock import MagicMock

from onyx.connectors.jsm.models import JsmAttachmentPage, JsmCommentPage
from onyx.connectors.jsm.utils import (
    format_attachment_lines,
    get_all_request_attachments,
    get_all_request_comments,
    get_jsm_comment_strs,
)


def _comment_page(comments: list[dict], is_last_page: bool) -> JsmCommentPage:
    return JsmCommentPage(comments=comments, is_last_page=is_last_page)


def _attachment_page(attachments: list[dict], is_last_page: bool) -> JsmAttachmentPage:
    return JsmAttachmentPage(attachments=attachments, is_last_page=is_last_page)


def test_get_all_request_comments_pages_by_returned_count() -> None:
    """Each offset advances by the number of comments the previous page
    returned, not the page limit."""
    fetch = MagicMock(
        side_effect=[
            _comment_page([{"id": "1"}, {"id": "2"}], is_last_page=False),
            _comment_page([{"id": "3"}], is_last_page=True),
        ]
    )

    comments = get_all_request_comments(fetch_page=fetch, request_key="IT-1")

    assert [comment["id"] for comment in comments] == ["1", "2", "3"]
    assert [call.kwargs["start"] for call in fetch.call_args_list] == [0, 2]
    assert all(call.kwargs["request_key"] == "IT-1" for call in fetch.call_args_list)


def test_get_all_request_attachments_pages_by_returned_count() -> None:
    fetch = MagicMock(
        side_effect=[
            _attachment_page([{"id": "1"}, {"id": "2"}], is_last_page=False),
            _attachment_page([{"id": "3"}], is_last_page=True),
        ]
    )

    attachments = get_all_request_attachments(fetch_page=fetch, request_key="IT-1")

    assert [attachment["id"] for attachment in attachments] == ["1", "2", "3"]
    assert [call.kwargs["start"] for call in fetch.call_args_list] == [0, 2]


def test_get_jsm_comment_strs_reads_both_body_formats() -> None:
    """A string body on Server / Data Center, Atlassian Document Format on
    Cloud."""
    comments = [
        {"id": "1", "body": "Plain note"},
        {
            "id": "2",
            "body": {
                "type": "doc",
                "version": 1,
                "content": [
                    {
                        "type": "paragraph",
                        "content": [{"type": "text", "text": "ADF note"}],
                    }
                ],
            },
        },
    ]

    assert get_jsm_comment_strs(comments) == ["Plain note", "ADF note"]


def test_get_jsm_comment_strs_honors_the_email_blacklist() -> None:
    """The blacklist matches the author's email under either field name."""
    comments = [
        {
            "id": "1",
            "body": "kept",
            "author": {"emailAddress": "agent@example.com"},
        },
        {
            "id": "2",
            "body": "dropped by emailAddress",
            "author": {"emailAddress": "bot@example.com"},
        },
        {
            "id": "3",
            "body": "dropped by email",
            "author": {"email": "bot@example.com"},
        },
        {"id": "4", "body": "no author"},
    ]

    strs = get_jsm_comment_strs(comments, ("bot@example.com",))

    assert strs == ["kept", "no author"]


def test_get_jsm_comment_strs_survives_a_broken_comment() -> None:
    comments: list = [
        "not a dict",
        {"id": "1", "body": "kept"},
    ]

    assert get_jsm_comment_strs(comments) == ["kept"]


def test_format_attachment_lines() -> None:
    attachments = [
        {"id": "1", "filename": "shot.png"},
        {"id": "2", "title": "legacy-name.pdf"},
        {"id": "3", "filename": ""},
        {"id": "4"},
    ]

    assert format_attachment_lines(attachments) == [
        "Attachment: shot.png",
        "Attachment: legacy-name.pdf",
    ]
