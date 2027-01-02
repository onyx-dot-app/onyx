"""A pin of a hosted page: only a user who can open the page pins it, the
sidebar list leaves out pages the user cannot open now, and every pin route
follows the hosted pages setting."""

from collections.abc import Iterator
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import ClauseElement

from onyx.db.enums import HostedPageRole
from onyx.db.hosted_page import (
    list_pinned_hosted_pages,
    pin_hosted_page__no_commit,
    unpin_hosted_page__no_commit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.chat_backend import (
    list_pinned_pages,
    pin_hosted_page,
    unpin_hosted_page,
)
from onyx.server.query_and_chat.models import PinnedHostedPage

_BACKEND = "onyx.server.query_and_chat.chat_backend"
_PAGE_ID = uuid4()
_USER = MagicMock(id=uuid4())
_PINNED_AT = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def _sql(statement: ClauseElement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def _executed(db_session: MagicMock) -> ClauseElement:
    return db_session.execute.call_args.args[0]


@pytest.fixture
def hosted_pages_on() -> Iterator[None]:
    with (
        patch("onyx.db.hosted_page.load_hosted_pages_enabled", return_value=True),
        patch("onyx.db.hosted_page._group_shares_apply", return_value=True),
    ):
        yield


@pytest.fixture
def hosted_pages_off() -> Iterator[None]:
    with patch("onyx.db.hosted_page.load_hosted_pages_enabled", return_value=False):
        yield


@pytest.mark.usefixtures("hosted_pages_on")
def test_the_list_has_the_users_pins_of_pages_they_can_open() -> None:
    db_session = MagicMock()
    db_session.execute.return_value = [
        SimpleNamespace(
            id=_PAGE_ID, name="board.html", title="Board", pinned_at=_PINNED_AT
        ),
    ]

    pages = list_pinned_hosted_pages(db_session, _USER.id, opens_every_page=False)

    assert pages == [
        PinnedHostedPage(
            artifact_id=_PAGE_ID,
            name="board.html",
            title="Board",
            pinned_at=_PINNED_AT,
        )
    ]
    sql = _sql(_executed(db_session))
    assert "user__pinned_hosted_page.created_at AS pinned_at" in sql
    assert "JOIN user__pinned_hosted_page" in sql
    assert "user__pinned_hosted_page.user_id = " in sql
    # The page's owner, or a share of the user or of a group of the user.
    assert "chat_artifact.user_id = " in sql
    assert "FROM hosted_page__user" in sql
    assert "FROM hosted_page__user_group JOIN user__user_group" in sql
    assert "chat_session.deleted IS false" in sql
    assert sql.endswith(
        "ORDER BY user__pinned_hosted_page.created_at, chat_artifact.id"
    )


@pytest.mark.usefixtures("hosted_pages_on")
def test_the_list_of_a_user_who_opens_every_page_has_each_pin() -> None:
    db_session = MagicMock()
    db_session.execute.return_value = []

    list_pinned_hosted_pages(db_session, _USER.id, opens_every_page=True)

    sql = _sql(_executed(db_session))
    assert "user__pinned_hosted_page.user_id = " in sql
    assert "FROM hosted_page__user" not in sql
    assert "chat_session.deleted IS false" in sql


def test_a_second_pin_changes_nothing() -> None:
    db_session = MagicMock()

    pin_hosted_page__no_commit(db_session, _PAGE_ID, _USER.id)

    sql = _sql(_executed(db_session))
    assert sql.startswith("INSERT INTO user__pinned_hosted_page")
    assert "ON CONFLICT DO NOTHING" in sql
    db_session.commit.assert_not_called()


def test_an_unpin_removes_only_the_users_own_pin() -> None:
    db_session = MagicMock()

    unpin_hosted_page__no_commit(db_session, _PAGE_ID, _USER.id)

    sql = _sql(_executed(db_session))
    assert sql.startswith("DELETE FROM user__pinned_hosted_page")
    assert "user__pinned_hosted_page.user_id = " in sql
    assert "user__pinned_hosted_page.artifact_id = " in sql


@pytest.mark.usefixtures("hosted_pages_on")
@patch(f"{_BACKEND}.pin_hosted_page__no_commit")
@patch(f"{_BACKEND}.get_chat_artifact_file")
@patch(f"{_BACKEND}.get_hosted_page_role")
def test_a_user_who_can_open_the_page_pins_it(
    mock_role: MagicMock, mock_file: MagicMock, mock_pin: MagicMock
) -> None:
    mock_role.return_value = HostedPageRole.VIEWER
    mock_file.return_value = (
        SimpleNamespace(user_id=uuid4()),
        MagicMock(),
    )
    db_session = MagicMock()

    with patch(f"{_BACKEND}.HostedPageForReader"):
        pin_hosted_page(_PAGE_ID, user=_USER, db_session=db_session)

    mock_pin.assert_called_once_with(db_session, _PAGE_ID, _USER.id)
    db_session.commit.assert_called_once()


@pytest.mark.usefixtures("hosted_pages_on")
@patch(f"{_BACKEND}.pin_hosted_page__no_commit")
@patch(f"{_BACKEND}.get_hosted_page_role", return_value=None)
def test_a_user_with_no_access_gets_the_404_of_the_page_route(
    _mock_role: MagicMock, mock_pin: MagicMock
) -> None:
    db_session = MagicMock()

    with pytest.raises(OnyxError) as raised:
        pin_hosted_page(_PAGE_ID, user=_USER, db_session=db_session)

    assert raised.value.error_code is OnyxErrorCode.NOT_FOUND
    mock_pin.assert_not_called()
    db_session.commit.assert_not_called()


@pytest.mark.usefixtures("hosted_pages_off")
@patch(f"{_BACKEND}.list_pinned_hosted_pages")
@patch(f"{_BACKEND}.unpin_hosted_page__no_commit")
@patch(f"{_BACKEND}.pin_hosted_page__no_commit")
@patch(f"{_BACKEND}.get_hosted_page_role", return_value=None)
def test_every_pin_route_is_off_while_hosted_pages_are_off(
    _mock_role: MagicMock,
    mock_pin: MagicMock,
    mock_unpin: MagicMock,
    mock_list: MagicMock,
) -> None:
    db_session = MagicMock()
    for call in (
        lambda: pin_hosted_page(_PAGE_ID, user=_USER, db_session=db_session),
        lambda: unpin_hosted_page(_PAGE_ID, user=_USER, db_session=db_session),
        lambda: list_pinned_pages(user=_USER, db_session=db_session),
    ):
        with pytest.raises(OnyxError) as raised:
            call()
        assert raised.value.error_code is OnyxErrorCode.FEATURE_DISABLED
    mock_pin.assert_not_called()
    mock_unpin.assert_not_called()
    mock_list.assert_not_called()
    db_session.commit.assert_not_called()


@pytest.mark.usefixtures("hosted_pages_on")
@patch(f"{_BACKEND}.unpin_hosted_page__no_commit")
@patch(f"{_BACKEND}.get_hosted_page_role", return_value=None)
def test_a_user_who_lost_access_still_unpins(
    _mock_role: MagicMock, mock_unpin: MagicMock
) -> None:
    db_session = MagicMock()

    unpin_hosted_page(_PAGE_ID, user=_USER, db_session=db_session)

    mock_unpin.assert_called_once_with(db_session, _PAGE_ID, _USER.id)
    db_session.commit.assert_called_once()
