"""The version history of a hosted page: only the owner lists the versions,
opens an earlier one and restores one, and a restore is a publish with the
publish's checks. A share opens the page as it is now."""

from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import ClauseElement

from onyx.db.chat import append_copied_artifact_version
from onyx.db.enums import HostedPageRole
from onyx.db.hosted_page import (
    HOSTED_PAGE_MAX_BYTES,
    list_page_versions,
    restore_page_version,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.chat_backend import (
    get_hosted_page,
    list_hosted_page_versions,
    restore_hosted_page_version,
)
from onyx.server.query_and_chat.models import HostedPageRestore, HostedPageVersion
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactNotFound,
    ArtifactVersionConflict,
)

_BACKEND = "onyx.server.query_and_chat.chat_backend"
_DB = "onyx.db.hosted_page"
_PAGE_ID = uuid4()
_USER = MagicMock(id=uuid4())
_PUBLISHED_AT = datetime(2026, 12, 29, 18, tzinfo=timezone.utc)


def _sql(statement: ClauseElement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def _file(version: int, size: int = 10) -> SimpleNamespace:
    return SimpleNamespace(
        version=version,
        file_id=f"file-{version}",
        name="board.html",
        title=f"Board {version}",
        chat_id=uuid4(),
        size=size,
        mime_type="text/html",
    )


def _reader(role: HostedPageRole, version: int = 5) -> SimpleNamespace:
    return SimpleNamespace(file=_file(version), owner_id=uuid4(), role=role)


@pytest.fixture
def hosted_pages_on() -> Iterator[None]:
    with (
        patch(f"{_DB}.load_hosted_pages_enabled", return_value=True),
        patch(f"{_DB}._group_shares_apply", return_value=True),
    ):
        yield


def test_the_list_has_the_versions_that_the_page_can_show_newest_first() -> None:
    db_session = MagicMock()
    db_session.scalar.return_value = 7
    db_session.execute.return_value = [
        SimpleNamespace(version=5, created_at=_PUBLISHED_AT, email="ana@example.com"),
        SimpleNamespace(version=4, created_at=_PUBLISHED_AT, email=None),
    ]

    versions, total = list_page_versions(db_session, _PAGE_ID, 5, offset=0, limit=2)

    assert total == 7
    assert versions == [
        HostedPageVersion(
            version=5,
            created_at=_PUBLISHED_AT,
            published_by_email="ana@example.com",
            current=True,
        ),
        HostedPageVersion(
            version=4,
            created_at=_PUBLISHED_AT,
            published_by_email=None,
            current=False,
        ),
    ]
    sql = _sql(db_session.execute.call_args.args[0])
    # Only a version whose file the page route can serve.
    assert "JOIN file_record ON file_record.file_id" in sql
    assert "file_record.file_origin = " in sql
    assert "file_record.file_size IS DISTINCT FROM " in sql
    assert "chat_artifact_version.artifact_id = " in sql
    # A version of a deleted account stays in the list.
    assert 'LEFT OUTER JOIN "user" AS publisher' in sql
    assert "ORDER BY anon_1.version DESC" in sql
    assert _sql(db_session.scalar.call_args.args[0]).startswith("SELECT count(*)")


_SHARED_ROLES = [
    HostedPageRole.VIEWER,
    HostedPageRole.COMMENTER,
    HostedPageRole.EDITOR,
]


@patch(f"{_BACKEND}.list_page_versions")
@patch(f"{_BACKEND}._page_for_reader")
def test_the_owner_of_the_page_lists_its_versions(
    mock_reader: MagicMock, mock_list: MagicMock
) -> None:
    mock_reader.return_value = _reader(HostedPageRole.OWNER)
    listed = HostedPageVersion(
        version=5, created_at=_PUBLISHED_AT, published_by_email=None, current=True
    )
    mock_list.return_value = ([listed], 21)
    db_session = MagicMock()

    page = list_hosted_page_versions(
        _PAGE_ID, page_num=2, page_size=10, user=_USER, db_session=db_session
    )

    assert page.items == [listed]
    assert page.total_items == 21
    mock_list.assert_called_once_with(db_session, _PAGE_ID, 5, offset=20, limit=10)
    db_session.commit.assert_not_called()


@pytest.mark.usefixtures("hosted_pages_on")
@patch(f"{_BACKEND}.restore_page_version")
@patch(f"{_BACKEND}.list_page_versions")
@patch(f"{_BACKEND}.get_session_with_current_tenant")
@patch(f"{_BACKEND}.get_hosted_page_role", return_value=None)
def test_a_user_with_no_access_gets_the_404_of_the_page_route(
    _mock_role: MagicMock,
    _mock_session: MagicMock,
    mock_list: MagicMock,
    mock_restore: MagicMock,
) -> None:
    calls: list[Callable[[], object]] = [
        lambda: list_hosted_page_versions(
            _PAGE_ID, page_num=0, page_size=25, user=_USER, db_session=MagicMock()
        ),
        lambda: get_hosted_page(_PAGE_ID, MagicMock(), version=2, user=_USER),
        lambda: restore_hosted_page_version(
            _PAGE_ID, 2, HostedPageRestore(expected_current_version=5), user=_USER
        ),
    ]
    for call in calls:
        with pytest.raises(OnyxError) as raised:
            call()
        assert raised.value.error_code is OnyxErrorCode.NOT_FOUND
    mock_list.assert_not_called()
    mock_restore.assert_not_called()


def _page_reads() -> Iterator[MagicMock]:
    """The reads of the page route around its file, and the file store."""
    with (
        patch(f"{_BACKEND}.get_session_with_current_tenant"),
        patch(f"{_BACKEND}.fetch_user_email", return_value="ana@example.com"),
        patch(f"{_BACKEND}.get_chat_artifact_version_time", return_value=_PUBLISHED_AT),
        patch(f"{_BACKEND}.page_has_shares", return_value=False),
        patch(f"{_BACKEND}.page_requests_wait_for_owner", return_value=False),
        patch(f"{_BACKEND}.get_page_publisher_email", return_value=None),
        patch(f"{_BACKEND}.is_hosted_page_pinned", return_value=False),
        patch(f"{_BACKEND}.get_default_file_store") as file_store,
    ):
        file_store.return_value.read_file.return_value.read.return_value = b"<p>2</p>"
        yield file_store


page_reads = pytest.fixture(_page_reads)


@patch(f"{_BACKEND}.get_chat_artifact_file")
@patch(f"{_BACKEND}._page_for_reader")
def test_the_owner_opens_an_earlier_version_of_the_page(
    mock_reader: MagicMock, mock_file: MagicMock, page_reads: MagicMock
) -> None:
    mock_reader.return_value = _reader(HostedPageRole.OWNER)
    mock_file.return_value = (MagicMock(), _file(2))

    page = get_hosted_page(_PAGE_ID, MagicMock(), version=2, user=_USER)

    assert page.version == 2
    assert page.html == "<p>2</p>"
    assert page.title == "Board 2"
    assert mock_file.call_args.args[1:] == (_PAGE_ID, 2)
    page_reads.return_value.read_file.assert_called_once_with("file-2", mode="b")


@pytest.mark.parametrize("role", list(HostedPageRole))
@patch(f"{_BACKEND}.get_chat_artifact_file")
@patch(f"{_BACKEND}._page_for_reader")
def test_the_page_route_serves_the_newest_version_to_every_reader_by_default(
    mock_reader: MagicMock,
    mock_file: MagicMock,
    page_reads: MagicMock,
    role: HostedPageRole,
) -> None:
    mock_reader.return_value = _reader(role)

    page = get_hosted_page(_PAGE_ID, MagicMock(), user=_USER)

    assert page.version == 5
    assert page.role is role
    mock_file.assert_not_called()
    page_reads.return_value.read_file.assert_called_once_with("file-5", mode="b")


@pytest.mark.usefixtures("page_reads")
@patch(f"{_BACKEND}.get_chat_artifact_file", return_value=None)
@patch(f"{_BACKEND}._page_for_reader")
def test_a_version_that_the_page_does_not_keep_is_not_found(
    mock_reader: MagicMock, _mock_file: MagicMock
) -> None:
    mock_reader.return_value = _reader(HostedPageRole.OWNER)

    with pytest.raises(OnyxError) as raised:
        get_hosted_page(_PAGE_ID, MagicMock(), version=1, user=_USER)

    assert raised.value.error_code is OnyxErrorCode.NOT_FOUND


@pytest.mark.parametrize("role", _SHARED_ROLES)
@patch(f"{_BACKEND}.list_page_versions")
@patch(f"{_BACKEND}._page_for_reader")
def test_a_user_that_the_page_is_shared_with_lists_no_versions(
    mock_reader: MagicMock, mock_list: MagicMock, role: HostedPageRole
) -> None:
    mock_reader.return_value = _reader(role)

    with pytest.raises(OnyxError) as raised:
        list_hosted_page_versions(
            _PAGE_ID, page_num=0, page_size=25, user=_USER, db_session=MagicMock()
        )

    assert raised.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS
    mock_list.assert_not_called()


@pytest.mark.parametrize("role", _SHARED_ROLES)
@patch(f"{_BACKEND}.get_chat_artifact_file")
@patch(f"{_BACKEND}._page_for_reader")
def test_a_user_that_the_page_is_shared_with_opens_no_earlier_version(
    mock_reader: MagicMock,
    mock_file: MagicMock,
    page_reads: MagicMock,
    role: HostedPageRole,
) -> None:
    mock_reader.return_value = _reader(role)

    # Also the number of the current version: the parameter is the owner's.
    for version in (2, 5):
        with pytest.raises(OnyxError) as raised:
            get_hosted_page(_PAGE_ID, MagicMock(), version=version, user=_USER)
        assert raised.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS

    mock_file.assert_not_called()
    page_reads.return_value.read_file.assert_not_called()


@pytest.mark.parametrize("role", _SHARED_ROLES)
@patch(f"{_BACKEND}.send_chat_artifact_index_tasks")
@patch(f"{_BACKEND}.restore_page_version")
@patch(f"{_BACKEND}.get_session_with_current_tenant")
@patch(f"{_BACKEND}._page_for_reader")
def test_a_user_that_the_page_is_shared_with_restores_nothing(
    mock_reader: MagicMock,
    _mock_session: MagicMock,
    mock_restore: MagicMock,
    mock_index: MagicMock,
    role: HostedPageRole,
) -> None:
    mock_reader.return_value = _reader(role)

    with pytest.raises(OnyxError) as raised:
        restore_hosted_page_version(
            _PAGE_ID, 2, HostedPageRestore(expected_current_version=5), user=_USER
        )

    assert raised.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS
    mock_restore.assert_not_called()
    mock_index.assert_not_called()


@patch(f"{_BACKEND}.send_chat_artifact_index_tasks")
@patch(f"{_BACKEND}.note_page_version_published")
@patch(f"{_BACKEND}.restore_page_version", return_value=6)
@patch(f"{_BACKEND}.get_session_with_current_tenant")
@patch(f"{_BACKEND}._page_for_reader")
def test_the_owner_restores_and_the_publish_is_noted_as_any_publish(
    mock_reader: MagicMock,
    _mock_session: MagicMock,
    mock_restore: MagicMock,
    mock_note: MagicMock,
    mock_index: MagicMock,
) -> None:
    mock_reader.return_value = _reader(HostedPageRole.OWNER)
    # A lost notice is no failed restore: the version is live.
    mock_note.side_effect = RuntimeError("no database")

    restore_hosted_page_version(
        _PAGE_ID, 2, HostedPageRestore(expected_current_version=5), user=_USER
    )

    mock_restore.assert_called_once_with(_PAGE_ID, _USER.id, 2, expected_version=5)
    mock_note.assert_called_once_with(_PAGE_ID, _USER.id, 5, 6)
    mock_index.assert_called_once_with([_PAGE_ID])


@patch(f"{_DB}.append_copied_artifact_version")
@patch(f"{_DB}.get_chat_artifact_file")
@patch(f"{_DB}.get_session_with_current_tenant")
def test_a_restore_is_a_publish_by_the_user_of_the_earlier_versions_file(
    _mock_session: MagicMock,
    mock_file: MagicMock,
    mock_append: MagicMock,
) -> None:
    source = _file(2)
    mock_file.return_value = (MagicMock(), source)
    mock_append.return_value = SimpleNamespace(version=6)

    assert restore_page_version(_PAGE_ID, _USER.id, 2, expected_version=5) == 6

    assert mock_file.call_args.args[1:] == (_PAGE_ID, 2)
    kwargs = mock_append.call_args.kwargs
    assert mock_append.call_args.args == (source,)
    assert kwargs["artifact_id"] == _PAGE_ID
    assert kwargs["published_by"] == _USER.id
    # A publish that races a newer version is refused.
    assert kwargs["expected_version"] == 5
    assert kwargs["name"] == "board.html"
    assert kwargs["rename"] is False
    assert kwargs["title"] == "Board 2"
    # The save refuses a user who no longer owns the page.
    db_session = MagicMock()
    db_session.scalar.return_value = _USER.id
    kwargs["check"](db_session)
    db_session.scalar.return_value = uuid4()
    with pytest.raises(OnyxError) as raised:
        kwargs["check"](db_session)
    assert raised.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS


@pytest.mark.parametrize(
    ("version", "found", "error", "code"),
    [
        # The current version.
        (5, _file(5), None, OnyxErrorCode.INVALID_INPUT),
        # A version that the page does not keep.
        (2, None, None, OnyxErrorCode.NOT_FOUND),
        # The size limit of a publish.
        (2, _file(2, HOSTED_PAGE_MAX_BYTES + 1), None, OnyxErrorCode.INVALID_INPUT),
        (2, _file(2), ArtifactVersionConflict(7), OnyxErrorCode.CONFLICT),
        (2, _file(2), ArtifactNotFound(_PAGE_ID), OnyxErrorCode.NOT_FOUND),
    ],
)
@patch(f"{_DB}.append_copied_artifact_version")
@patch(f"{_DB}.get_chat_artifact_file")
@patch(f"{_DB}.get_session_with_current_tenant")
def test_a_restore_that_a_publish_would_refuse_is_refused(
    _mock_session: MagicMock,
    mock_file: MagicMock,
    mock_append: MagicMock,
    version: int,
    found: SimpleNamespace | None,
    error: Exception | None,
    code: OnyxErrorCode,
) -> None:
    mock_file.return_value = None if found is None else (MagicMock(), found)
    mock_append.side_effect = error

    with pytest.raises(OnyxError) as raised:
        restore_page_version(_PAGE_ID, _USER.id, version, expected_version=5)

    assert raised.value.error_code is code
    assert mock_append.called is (error is not None)


@patch("onyx.db.chat.save_chat_artifact")
@patch("onyx.db.chat.get_default_file_store")
@patch("onyx.db.chat.get_session_with_current_tenant")
def test_the_copy_of_a_version_saves_with_the_version_check_and_the_publisher(
    mock_session: MagicMock, _mock_store: MagicMock, mock_save: MagicMock
) -> None:
    db_session = mock_session.return_value.__enter__.return_value
    db_session.execute.return_value.one_or_none.return_value = None
    check = MagicMock()

    append_copied_artifact_version(
        _file(2),  # ty: ignore[invalid-argument-type]
        artifact_id=_PAGE_ID,
        name="board.html",
        rename=False,
        title=None,
        expected_version=5,
        version_reason=None,
        published_by=_USER.id,
        check=check,
    )

    assert mock_save.call_args.kwargs["expected_version"] == 5
    assert mock_save.call_args.kwargs["published_by"] == _USER.id
    assert mock_save.call_args.kwargs["check"] is check
