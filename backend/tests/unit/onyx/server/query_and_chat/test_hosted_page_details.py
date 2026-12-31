"""The details of a hosted page: only its owner changes its title, the title
goes to the newest version, and the artifact's own time of change stays."""

from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import ClauseElement

from onyx.db.chat import set_chat_artifact_title
from onyx.db.enums import HostedPageRole
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.chat_backend import edit_hosted_page_details
from onyx.server.query_and_chat.models import HostedPageDetails
from onyx.tools.tool_implementations.sandbox.models import (
    PUBLISH_FILES_MAX_TITLE_CHARS,
    ArtifactNotFound,
)

_BACKEND = "onyx.server.query_and_chat.chat_backend"
_PAGE_ID = uuid4()
_USER = MagicMock(id=uuid4())
_DETAILS = HostedPageDetails(title="Board")


def _sql(statement: ClauseElement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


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


def test_the_title_goes_to_the_newest_version_and_the_time_of_change_stays() -> None:
    db_session = MagicMock()
    db_session.scalar.return_value = 4

    set_chat_artifact_title(db_session, _PAGE_ID, "Board")

    lock, version_update, artifact_update = (
        _sql(call.args[0]) for call in db_session.execute.call_args_list
    )
    assert lock.endswith("FOR UPDATE")
    assert version_update.startswith("UPDATE chat_artifact_version SET title=")
    assert "chat_artifact_version.version = " in version_update
    assert artifact_update.startswith("UPDATE chat_artifact SET index_status=")
    assert "updated_at" not in artifact_update
    assert "created_at" not in version_update
    db_session.commit.assert_not_called()


@pytest.mark.parametrize("locked, version", [(None, 4), (SimpleNamespace(), None)])
def test_an_artifact_that_is_gone_or_has_no_version_gets_no_title(
    locked: SimpleNamespace | None, version: int | None
) -> None:
    db_session = MagicMock()
    db_session.execute.return_value.one_or_none.return_value = locked
    db_session.scalar.return_value = version

    with pytest.raises(ArtifactNotFound):
        set_chat_artifact_title(db_session, _PAGE_ID, "Board")

    db_session.execute.assert_called_once()


def test_a_title_is_trimmed_and_has_a_length_limit() -> None:
    assert HostedPageDetails(title="  Board \x00").title == "Board"
    for title in ("", "   ", "a" * (PUBLISH_FILES_MAX_TITLE_CHARS + 1)):
        with pytest.raises(ValidationError):
            HostedPageDetails(title=title)
    longest = "a" * PUBLISH_FILES_MAX_TITLE_CHARS
    assert HostedPageDetails(title=longest).title == longest


@patch(f"{_BACKEND}.send_chat_artifact_index_tasks")
@patch(f"{_BACKEND}.set_chat_artifact_title")
@patch(f"{_BACKEND}._page_for_reader")
def test_the_owner_changes_the_title(
    mock_page: MagicMock, mock_set: MagicMock, mock_index: MagicMock
) -> None:
    mock_page.return_value = SimpleNamespace(role=HostedPageRole.OWNER)
    db_session = MagicMock()

    edit_hosted_page_details(_PAGE_ID, _DETAILS, user=_USER, db_session=db_session)

    mock_set.assert_called_once_with(db_session, _PAGE_ID, "Board")
    db_session.commit.assert_called_once()
    mock_index.assert_called_once_with([_PAGE_ID])


@pytest.mark.parametrize(
    "role",
    [HostedPageRole.VIEWER, HostedPageRole.COMMENTER, HostedPageRole.EDITOR],
)
@patch(f"{_BACKEND}.send_chat_artifact_index_tasks")
@patch(f"{_BACKEND}.set_chat_artifact_title")
@patch(f"{_BACKEND}._page_for_reader")
def test_a_user_with_a_share_cannot_change_the_title(
    mock_page: MagicMock,
    mock_set: MagicMock,
    mock_index: MagicMock,
    role: HostedPageRole,
) -> None:
    mock_page.return_value = SimpleNamespace(role=role)
    db_session = MagicMock()

    with pytest.raises(OnyxError) as raised:
        edit_hosted_page_details(_PAGE_ID, _DETAILS, user=_USER, db_session=db_session)

    assert raised.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS
    mock_set.assert_not_called()
    mock_index.assert_not_called()
    db_session.commit.assert_not_called()


@patch(f"{_BACKEND}.send_chat_artifact_index_tasks")
@patch(f"{_BACKEND}.set_chat_artifact_title")
@patch(f"{_BACKEND}._page_for_reader")
def test_a_page_whose_file_went_away_is_not_found(
    mock_page: MagicMock, mock_set: MagicMock, mock_index: MagicMock
) -> None:
    mock_page.return_value = SimpleNamespace(role=HostedPageRole.OWNER)
    mock_set.side_effect = ArtifactNotFound(_PAGE_ID)
    db_session = MagicMock()

    with pytest.raises(OnyxError) as raised:
        edit_hosted_page_details(_PAGE_ID, _DETAILS, user=_USER, db_session=db_session)

    assert raised.value.error_code is OnyxErrorCode.NOT_FOUND
    mock_index.assert_not_called()
    db_session.commit.assert_not_called()


@pytest.mark.usefixtures("hosted_pages_on")
@patch(f"{_BACKEND}.set_chat_artifact_title")
@patch(f"{_BACKEND}.get_hosted_page_role", return_value=None)
def test_a_user_with_no_access_gets_the_404_of_the_page_route_for_details(
    _mock_role: MagicMock, mock_set: MagicMock
) -> None:
    db_session = MagicMock()

    with pytest.raises(OnyxError) as raised:
        edit_hosted_page_details(_PAGE_ID, _DETAILS, user=_USER, db_session=db_session)

    assert raised.value.error_code is OnyxErrorCode.NOT_FOUND
    mock_set.assert_not_called()


@pytest.mark.usefixtures("hosted_pages_off")
@patch(f"{_BACKEND}.set_chat_artifact_title")
@patch(f"{_BACKEND}.get_hosted_page_role", return_value=None)
def test_the_details_route_is_off_while_hosted_pages_are_off(
    _mock_role: MagicMock, mock_set: MagicMock
) -> None:
    db_session = MagicMock()

    with pytest.raises(OnyxError) as raised:
        edit_hosted_page_details(_PAGE_ID, _DETAILS, user=_USER, db_session=db_session)

    assert raised.value.error_code is OnyxErrorCode.FEATURE_DISABLED
    mock_set.assert_not_called()
