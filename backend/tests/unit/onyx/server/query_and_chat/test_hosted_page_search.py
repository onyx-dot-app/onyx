"""The search of a user's hosted pages: the user's own pages and the pages
shared with the user, of chats that are not deleted, by a part of the title
or the file name in any case."""

from collections.abc import Iterator
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import ClauseElement

from onyx.db.hosted_page import search_hosted_pages, select_searched_hosted_pages
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.chat_backend import search_hosted_pages_of_user
from onyx.server.query_and_chat.models import HostedPageSearchResult

_BACKEND = "onyx.server.query_and_chat.chat_backend"
_USER = MagicMock(id=uuid4())
_PUBLISHED_AT = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _sql(statement: ClauseElement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def _params(statement: ClauseElement) -> list[object]:
    return list(statement.compile(dialect=postgresql.dialect()).params.values())


@pytest.fixture
def hosted_pages_on() -> Iterator[None]:
    with patch("onyx.db.hosted_page.load_hosted_pages_enabled", return_value=True):
        yield


@pytest.fixture
def hosted_pages_off() -> Iterator[None]:
    with patch("onyx.db.hosted_page.load_hosted_pages_enabled", return_value=False):
        yield


@pytest.mark.parametrize("query", [None, "", "   "])
def test_no_query_finds_every_own_page_of_a_chat_that_is_not_deleted(
    query: str | None,
) -> None:
    statement = select_searched_hosted_pages(_USER.id, query)

    sql = _sql(statement)
    assert "JOIN hosted_page ON hosted_page.artifact_id = chat_artifact.id" in sql
    assert "chat_session.deleted IS false" in sql
    assert "chat_artifact.user_id = " in sql
    assert _USER.id in _params(statement)
    assert "ILIKE" not in sql


def test_the_search_also_finds_the_pages_that_are_shared_with_the_user() -> None:
    with patch("onyx.db.hosted_page._group_shares_apply", return_value=True):
        sql = _sql(select_searched_hosted_pages(_USER.id, None))

    assert "chat_artifact.user_id = " in sql
    assert "hosted_page__user.user_id = " in sql
    assert "user__user_group.user_id = " in sql
    assert "WHERE false" not in sql


def test_a_group_share_that_does_not_apply_finds_nothing() -> None:
    with patch("onyx.db.hosted_page._group_shares_apply", return_value=False):
        sql = _sql(select_searched_hosted_pages(_USER.id, None))

    assert "WHERE false" in sql


def test_a_query_matches_a_part_of_the_title_or_the_file_name_in_any_case() -> None:
    statement = select_searched_hosted_pages(_USER.id, "  50%_Plan ")

    sql = _sql(statement)
    assert "chat_artifact.user_id = " in sql
    assert "newest.title ILIKE " in sql
    assert " OR newest.name ILIKE " in sql
    assert sql.count(" ESCAPE '") == 2
    assert _params(statement).count("%50\\%\\_Plan%") == 2


@pytest.mark.parametrize("total, has_more", [(3, False), (4, True)])
def test_a_page_of_the_search_has_the_title_or_the_file_name_and_says_if_more_come(
    total: int, has_more: bool
) -> None:
    titled, untitled = uuid4(), uuid4()
    db_session = MagicMock()
    db_session.scalar.return_value = total
    db_session.execute.return_value.all.return_value = [
        SimpleNamespace(
            id=titled, title="Board", name="board.html", published_at=_PUBLISHED_AT
        ),
        SimpleNamespace(
            id=untitled, title=None, name="plan.html", published_at=_PUBLISHED_AT
        ),
    ]

    pages, more = search_hosted_pages(
        db_session, _USER.id, query="a", offset=1, limit=2
    )

    assert pages == [
        HostedPageSearchResult(
            artifact_id=titled,
            title="Board",
            name="board.html",
            published_at=_PUBLISHED_AT,
        ),
        HostedPageSearchResult(
            artifact_id=untitled,
            title="plan.html",
            name="plan.html",
            published_at=_PUBLISHED_AT,
        ),
    ]
    assert more is has_more
    listed = _sql(db_session.execute.call_args.args[0])
    assert "ORDER BY chat_artifact.updated_at DESC" in listed
    assert "ILIKE" in listed


@pytest.mark.usefixtures("hosted_pages_on")
def test_the_route_searches_the_pages_of_its_caller() -> None:
    db_session = MagicMock()
    page = HostedPageSearchResult(
        artifact_id=uuid4(), title="Board", name="b.html", published_at=_PUBLISHED_AT
    )

    with patch(f"{_BACKEND}.search_hosted_pages", return_value=([page], True)) as find:
        response = search_hosted_pages_of_user(
            query="board", page=3, page_size=20, user=_USER, db_session=db_session
        )

    find.assert_called_once_with(
        db_session, _USER.id, query="board", offset=40, limit=20
    )
    assert response.pages == [page]
    assert response.has_more is True
    db_session.commit.assert_not_called()


@pytest.mark.usefixtures("hosted_pages_off")
def test_the_route_searches_nothing_while_hosted_pages_are_off() -> None:
    with (
        patch(f"{_BACKEND}.search_hosted_pages") as find,
        pytest.raises(OnyxError) as raised,
    ):
        search_hosted_pages_of_user(
            query=None, page=1, page_size=10, user=_USER, db_session=MagicMock()
        )

    assert raised.value.error_code is OnyxErrorCode.FEATURE_DISABLED
    find.assert_not_called()
