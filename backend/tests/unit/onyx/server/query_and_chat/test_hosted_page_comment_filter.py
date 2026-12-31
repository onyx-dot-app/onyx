"""The comments list of a hosted page leaves the resolved comments out
unless the request asks for them, and always says how many are resolved."""

from datetime import datetime, timezone
from inspect import signature
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import ClauseElement

from onyx.db.enums import HostedPageRole
from onyx.db.hosted_page import list_page_comments
from onyx.server.query_and_chat.chat_backend import list_hosted_page_comments
from onyx.server.query_and_chat.models import (
    HostedPageCommentList,
    HostedPageCommentView,
)

_BACKEND = "onyx.server.query_and_chat.chat_backend"
_PAGE_ID = uuid4()
_USER = MagicMock(id=uuid4())
_TOTAL = 5
_RESOLVED = 2


def _sql(statement: ClauseElement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def _list(include_resolved: bool) -> tuple[HostedPageCommentList, str, str]:
    """The list as the reader gets it, the SQL of the count and the SQL of
    the rows."""
    comment = SimpleNamespace(
        id=uuid4(),
        author_user_id=_USER.id,
        author_email="ana@example.com",
        content="Is the March number final?",
        created_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        resolved_at=None,
        resolved_by_email=None,
    )
    db_session = MagicMock()
    db_session.execute.side_effect = [
        MagicMock(one=MagicMock(return_value=(_TOTAL, _RESOLVED))),
        [comment],
    ]

    listed = list_page_comments(
        db_session,
        _PAGE_ID,
        _USER.id,
        HostedPageRole.COMMENTER,
        include_resolved=include_resolved,
        offset=0,
        limit=25,
    )

    counted, rows = (call.args[0] for call in db_session.execute.call_args_list)
    return listed, _sql(counted), _sql(rows)


def test_the_list_leaves_the_resolved_comments_out_and_counts_them() -> None:
    listed, counted, rows = _list(include_resolved=False)

    assert "hosted_page_comment.resolved_at IS NULL" in rows
    assert listed.total_items == _TOTAL - _RESOLVED
    assert listed.resolved_items == _RESOLVED
    assert [(comment.content, comment.can_delete) for comment in listed.items] == [
        ("Is the March number final?", True)
    ]
    # One read counts every comment and the resolved ones, whatever is listed.
    assert "count(*)" in counted
    assert "count(hosted_page_comment.resolved_at)" in counted
    assert "IS NULL" not in counted


def test_the_list_has_the_resolved_comments_on_request() -> None:
    listed, counted, rows = _list(include_resolved=True)

    assert "IS NULL" not in rows
    assert "IS NULL" not in counted
    assert listed.total_items == _TOTAL
    assert listed.resolved_items == _RESOLVED


@pytest.mark.parametrize("include_resolved", [False, True])
def test_the_route_passes_the_filter_and_returns_the_count(
    include_resolved: bool,
) -> None:
    db_session = MagicMock()
    comments = HostedPageCommentList(
        items=[
            HostedPageCommentView(
                id=uuid4(),
                author_email=None,
                content="Done",
                created_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
                resolved_at=None,
                resolved_by_email=None,
                can_delete=False,
            )
        ],
        total_items=1,
        resolved_items=4,
    )
    reader = MagicMock(role=HostedPageRole.VIEWER)
    with (
        patch(f"{_BACKEND}._page_for_reader", return_value=reader),
        patch(f"{_BACKEND}.list_page_comments", return_value=comments) as listing,
    ):
        listed = list_hosted_page_comments(
            _PAGE_ID,
            page_num=2,
            page_size=10,
            include_resolved=include_resolved,
            user=_USER,
            db_session=db_session,
        )

    assert listed == comments
    listing.assert_called_once_with(
        db_session,
        _PAGE_ID,
        _USER.id,
        HostedPageRole.VIEWER,
        include_resolved=include_resolved,
        offset=20,
        limit=10,
    )


def test_the_route_leaves_the_resolved_comments_out_by_default() -> None:
    parameter = signature(list_hosted_page_comments).parameters["include_resolved"]
    assert parameter.annotation is bool
    assert parameter.default is False
