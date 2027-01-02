"""A duplicate of a hosted page: the caller owns and publishes the copy, it
takes the file and nothing else of the page, its data requests are approved
only for the user who approved them, and the route follows the access check
of the page route and the hosted pages setting."""

from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import ClauseElement

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.enums import HostedPageRole
from onyx.db.hosted_page import HOSTED_PAGE_MAX_BYTES, duplicate_page_for_user
from onyx.db.hosted_page_request import copy_page_requests_to_page__no_commit
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.sandbox.models import SESSION_WORKSPACE_ROOT
from onyx.server.query_and_chat.chat_backend import duplicate_hosted_page
from onyx.server.query_and_chat.models import HostedPageCopy
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    PublishedFile,
    PublishedFileView,
)

_BACKEND = "onyx.server.query_and_chat.chat_backend"
_DB = "onyx.db.hosted_page"
_PAGE_ID = uuid4()
_COPY_ID = uuid4()
_COPY_CHAT_ID = uuid4()
_OWNER_ID = uuid4()
_CALLER = MagicMock(id=uuid4())
_HTML = b"<!DOCTYPE html><h1>Board</h1>"
_PATH = f"{SESSION_WORKSPACE_ROOT}/{uuid4()}/pages/board.html"
_COPY_PATH = f"{SESSION_WORKSPACE_ROOT}/{_COPY_CHAT_ID}/pages/board.html"


def _source(title: str | None = "Board", size: int = len(_HTML)) -> PublishedFileView:
    return PublishedFileView(
        file_id="source-file",
        artifact_id=_PAGE_ID,
        version=4,
        chat_id=uuid4(),
        name="board.html",
        title=title,
        path=_PATH,
        size=size,
        mime_type="text/html",
    )


def _saved_copy() -> PublishedFile:
    return PublishedFile(
        file_id="copy-file",
        artifact_id=_COPY_ID,
        version=1,
        chat_id=_COPY_CHAT_ID,
        name="board.html",
        title="Board (copy)",
        path=_COPY_PATH,
        size=len(_HTML),
        mime_type="text/html",
    )


def _sql(statement: ClauseElement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


@pytest.fixture
def db() -> Iterator[SimpleNamespace]:
    """The functions that the duplicate calls, in place of the database."""
    with (
        patch(f"{_DB}.get_session_with_current_tenant") as session,
        patch(f"{_DB}.create_chat_session__no_commit") as chat,
        patch(f"{_DB}.save_chat_artifact", return_value=_saved_copy()) as save,
        patch(f"{_DB}.host_own_chat_artifact__no_commit") as host,
        patch(f"{_DB}.copy_page_requests_to_page__no_commit") as requests,
        patch(f"{_DB}.delete_chat_session", return_value=[_COPY_ID]) as delete_chat,
        patch(f"{_DB}.delete_chat_artifacts_from_index") as delete_index,
    ):
        chat.return_value = SimpleNamespace(id=_COPY_CHAT_ID)
        yield SimpleNamespace(
            session=session.return_value.__enter__.return_value,
            chat=chat,
            save=save,
            host=host,
            requests=requests,
            delete_chat=delete_chat,
            delete_index=delete_index,
        )


def test_the_caller_owns_and_publishes_the_copy(db: SimpleNamespace) -> None:
    copy_id = duplicate_page_for_user(_source(), _HTML, b"jpeg", _CALLER.id)

    assert copy_id == _COPY_ID
    db.chat.assert_called_once_with(
        db.session,
        description="Board (copy)",
        user_id=_CALLER.id,
        persona_id=DEFAULT_PERSONA_ID,
    )
    # The bytes go to a new file record of the caller's chat, as version 1 of
    # a new artifact: the copy shares no file with the page.
    db.save.assert_called_once_with(
        _HTML,
        name="board.html",
        mime_type="text/html",
        title="Board (copy)",
        thumbnail=b"jpeg",
        preview_pdf=None,
        target=ArtifactAtPath(chat_session_id=_COPY_CHAT_ID, path=_COPY_PATH),
        published_by=_CALLER.id,
    )
    # The hosting passes the checks of any page that a user hosts.
    db.host.assert_called_once_with(
        db.session, _COPY_ID, _CALLER.id, chat_id=_COPY_CHAT_ID
    )
    db.delete_chat.assert_not_called()


def test_the_copy_takes_only_the_file_and_the_request_list(
    db: SimpleNamespace,
) -> None:
    duplicate_page_for_user(_source(), _HTML, None, _CALLER.id)

    db.requests.assert_called_once_with(
        db.session,
        from_artifact_id=_PAGE_ID,
        from_version=4,
        to_artifact_id=_COPY_ID,
        to_version=1,
        owner_id=_CALLER.id,
    )
    # No statement of its own: no share, comment, pin, saved value or
    # automation link of the page is read or written.
    db.session.execute.assert_not_called()
    db.session.add.assert_not_called()


def test_a_page_without_a_title_gives_its_file_name_to_the_copy(
    db: SimpleNamespace,
) -> None:
    duplicate_page_for_user(_source(title=None), _HTML, None, _CALLER.id)

    assert db.save.call_args.kwargs["title"] == "board.html (copy)"
    assert db.save.call_args.kwargs["name"] == "board.html"


@pytest.mark.parametrize("failing", ["save", "host", "requests"])
def test_a_failure_deletes_the_new_chat_with_what_it_has(
    db: SimpleNamespace, failing: str
) -> None:
    steps: dict[str, MagicMock] = {
        "save": db.save,
        "host": db.host,
        "requests": db.requests,
    }
    steps[failing].side_effect = RuntimeError("down")

    with pytest.raises(RuntimeError, match="down"):
        duplicate_page_for_user(_source(), _HTML, None, _CALLER.id)

    db.delete_chat.assert_called_once_with(
        _CALLER.id, _COPY_CHAT_ID, db.session, hard_delete=True
    )
    db.delete_index.assert_called_once_with([_COPY_ID])


def test_only_the_user_who_approved_a_request_keeps_it_approved() -> None:
    db_session = MagicMock()

    copy_page_requests_to_page__no_commit(
        db_session,
        from_artifact_id=_PAGE_ID,
        from_version=4,
        to_artifact_id=_COPY_ID,
        to_version=1,
        owner_id=_CALLER.id,
    )

    statement = db_session.execute.call_args.args[0]
    sql = _sql(statement)
    assert sql.startswith(
        "INSERT INTO hosted_page_request (artifact_id, version, owner_id, name, "
        "integration_action_id, arguments, definition_hash, connection_id, "
        "connection_enabled_at) SELECT"
    )
    # The owner of the copy, or nobody: never the owner that the page has.
    assert (
        "CASE WHEN (hosted_page_request.owner_id = %(owner_id_1)s::UUID) "
        "THEN %(param_3)s::UUID END" in sql
    )
    assert "hosted_page_request.owner_id," not in sql
    params = statement.compile(dialect=postgresql.dialect()).params
    assert params["owner_id_1"] == _CALLER.id
    assert params["param_3"] == _CALLER.id
    assert params["param_1"] == _COPY_ID
    assert params["param_2"] == 1
    assert sql.endswith(
        "WHERE hosted_page_request.artifact_id = %(artifact_id_1)s::UUID "
        "AND hosted_page_request.version = %(version_1)s"
    )
    assert params["artifact_id_1"] == _PAGE_ID
    assert params["version_1"] == 4
    db_session.commit.assert_not_called()


@pytest.fixture
def hosted_pages_on() -> Iterator[None]:
    with patch("onyx.db.hosted_page.load_hosted_pages_enabled", return_value=True):
        yield


@pytest.fixture
def hosted_pages_off() -> Iterator[None]:
    with patch("onyx.db.hosted_page.load_hosted_pages_enabled", return_value=False):
        yield


@pytest.fixture
def route() -> Iterator[SimpleNamespace]:
    with (
        patch(f"{_BACKEND}.get_session_with_current_tenant"),
        patch(f"{_BACKEND}.get_default_file_store") as file_store,
        patch(f"{_BACKEND}.duplicate_page_for_user", return_value=_COPY_ID) as copy,
        patch(f"{_BACKEND}.send_chat_artifact_index_tasks") as index,
    ):
        read = file_store.return_value.read_file
        read.return_value.read.return_value = _HTML
        yield SimpleNamespace(copy=copy, index=index, read=read)


@pytest.mark.usefixtures("hosted_pages_on")
@pytest.mark.parametrize("role", list(HostedPageRole))
@patch(f"{_BACKEND}.get_chat_artifact_file")
@patch(f"{_BACKEND}.get_hosted_page_role")
def test_every_user_who_can_open_the_page_gets_their_own_copy(
    mock_role: MagicMock,
    mock_file: MagicMock,
    route: SimpleNamespace,
    role: HostedPageRole,
) -> None:
    source = _source()
    mock_role.return_value = role
    mock_file.return_value = (SimpleNamespace(user_id=_OWNER_ID), source)

    copy = duplicate_hosted_page(_PAGE_ID, user=_CALLER)

    assert copy == HostedPageCopy(artifact_id=_COPY_ID)
    route.read.assert_called_once_with("source-file", mode="b")
    # The caller owns the copy, whoever owns the page.
    route.copy.assert_called_once_with(source, _HTML, None, _CALLER.id)
    route.index.assert_called_once_with([_COPY_ID])


@pytest.mark.usefixtures("hosted_pages_on")
@patch(f"{_BACKEND}.get_hosted_page_role", return_value=None)
def test_a_user_with_no_access_gets_the_404_of_the_page_route(
    _mock_role: MagicMock, route: SimpleNamespace
) -> None:
    with pytest.raises(OnyxError) as raised:
        duplicate_hosted_page(_PAGE_ID, user=_CALLER)

    assert raised.value.error_code is OnyxErrorCode.NOT_FOUND
    route.read.assert_not_called()
    route.copy.assert_not_called()


@pytest.mark.usefixtures("hosted_pages_off")
@patch(f"{_BACKEND}.get_hosted_page_role", return_value=None)
def test_the_route_is_off_while_hosted_pages_are_off(
    _mock_role: MagicMock, route: SimpleNamespace
) -> None:
    with pytest.raises(OnyxError) as raised:
        duplicate_hosted_page(_PAGE_ID, user=_CALLER)

    assert raised.value.error_code is OnyxErrorCode.FEATURE_DISABLED
    route.read.assert_not_called()
    route.copy.assert_not_called()


@pytest.mark.usefixtures("hosted_pages_on")
@patch(f"{_BACKEND}.get_chat_artifact_file")
@patch(f"{_BACKEND}.get_hosted_page_role", return_value=HostedPageRole.VIEWER)
def test_a_version_over_the_size_limit_of_a_page_gets_no_copy(
    _mock_role: MagicMock, mock_file: MagicMock, route: SimpleNamespace
) -> None:
    mock_file.return_value = (
        SimpleNamespace(user_id=_OWNER_ID),
        _source(size=HOSTED_PAGE_MAX_BYTES + 1),
    )

    with pytest.raises(OnyxError) as raised:
        duplicate_hosted_page(_PAGE_ID, user=_CALLER)

    assert raised.value.error_code is OnyxErrorCode.INVALID_INPUT
    route.read.assert_not_called()
    route.copy.assert_not_called()


@pytest.mark.usefixtures("hosted_pages_on")
@patch(f"{_BACKEND}.get_chat_artifact_file")
@patch(f"{_BACKEND}.get_hosted_page_role", return_value=HostedPageRole.VIEWER)
def test_a_thumbnail_that_fails_to_read_is_left_out(
    _mock_role: MagicMock, mock_file: MagicMock, route: SimpleNamespace
) -> None:
    source = _source().model_copy(update={"thumbnail_file_id": "thumb"})
    mock_file.return_value = (SimpleNamespace(user_id=_OWNER_ID), source)
    html = MagicMock()
    html.read.return_value = _HTML
    route.read.side_effect = [html, RuntimeError("gone")]

    duplicate_hosted_page(_PAGE_ID, user=_CALLER)

    route.copy.assert_called_once_with(source, _HTML, None, _CALLER.id)
