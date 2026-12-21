"""GET /library/files/{id}/feed: the owner check, a delete, the `after` and
`limit` rules, the response shape, and that a poll records no view."""

from collections.abc import Callable, Generator
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from onyx.auth.users import current_user
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import LibraryChangeStatus
from onyx.db.library_changes import DEFAULT_FEED_LIMIT, MAX_FEED_LIMIT, NewFileChange
from onyx.db.library_delete import purge_items
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.models import LibraryView, User
from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.library.collab.formats.base import CappedChanges, ChangeKind, UnitChange
from onyx.server.features.library import api as library_api
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.library_coedit_helpers import (
    CoeditFile,
    coedit_file,
    save_for_user,
    save_version,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

_PURPOSE = "Fix the summary"

Poll = Callable[..., Response]


@pytest.fixture
def file(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[CoeditFile, None, None]:
    with coedit_file(db_session, make_test_user("library_feed_owner")) as created:
        yield created


@pytest.fixture
def poll(db_session: Session) -> Generator[Poll, None, None]:
    """Call a Library file route as a user: `poll(user, "<file id>/feed", after=1)`."""
    app = FastAPI()
    app.include_router(library_api.router)
    register_onyx_exception_handlers(app)

    def request_session() -> Generator[Session, None, None]:
        with Session(db_session.get_bind()) as session:
            yield session

    app.dependency_overrides[get_session] = request_session
    with TestClient(app) as client:

        def call(
            user: User, path: str, *, method: str = "GET", **params: str | int
        ) -> Response:
            app.dependency_overrides[current_user] = lambda: user
            return client.request(method, f"/library/files/{path}", params=params)

        yield call


def _save_for_owner(file: CoeditFile, content: bytes, expected_version: int) -> None:
    """A version by Onyx for the owner, with a change row that names the chat."""
    save_for_user(
        file,
        content,
        file.owner,
        expected_version=expected_version,
        chat_session_id=file.chat_id,
        change=NewFileChange(
            base_version=expected_version,
            merged_over_version=None,
            status=LibraryChangeStatus.SAVED,
            format_name="markdown",
            purpose=_PURPOSE,
            changes=CappedChanges(
                changes=(
                    UnitChange(
                        kind=ChangeKind.CHANGED,
                        key="block:2",
                        label="Paragraph 2",
                        before="old text",
                        after="new text",
                    ),
                ),
                total=40,
            ),
        ),
    )


def _views(db_session: Session, file: CoeditFile) -> int:
    count = db_session.scalar(
        select(func.count())
        .select_from(LibraryView)
        .where(LibraryView.file_id == file.file_id)
    )
    db_session.rollback()
    return count or 0


def test_the_owner_polls_the_feed_and_no_view_is_recorded(
    db_session: Session, file: CoeditFile, poll: Poll
) -> None:
    reader = file.owner
    _save_for_owner(file, b"version 2", expected_version=1)
    assert save_version(file, b"version 3") == 3
    feed_path = f"{file.file_id}/feed"

    # Without `after`: the newest version only.
    newest_only = poll(reader, feed_path)
    assert newest_only.status_code == 200
    assert newest_only.headers["cache-control"] == "private, no-store"
    assert newest_only.headers["vary"] == "Cookie"
    body = newest_only.json()
    assert (body["newest_version"], body["skipped"]) == (3, 0)
    assert [entry["version"] for entry in body["entries"]] == [3]

    # In the middle: the versions after it, oldest first.
    body = poll(reader, feed_path, after=1).json()
    assert set(body) == {"newest_version", "skipped", "entries"}
    assert (body["newest_version"], body["skipped"]) == (3, 0)
    by_onyx, by_owner = body["entries"]
    owner = {"id": str(file.owner.id), "email": file.owner.email, "name": None}
    versions = {
        version["version"]: version
        for version in poll(reader, f"{file.file_id}/versions").json()
    }
    assert by_onyx == {
        "version": 2,
        "file_id": versions[2]["file_id"],
        "size": len(b"version 2"),
        "created_at": versions[2]["created_at"],
        "made_by_onyx": True,
        "created_by": None,
        "on_behalf_of": owner,
        "restored_from_version": None,
        "change": {
            "status": "SAVED",
            "base_version": 1,
            "merged_over_version": None,
            "format_name": "markdown",
            "purpose": _PURPOSE,
            "changes": [
                {
                    "kind": "changed",
                    "key": "block:2",
                    "label": "Paragraph 2",
                    "before": "old text",
                    "after": "new text",
                    "anchor": None,
                }
            ],
            "changes_total": 40,
        },
    }
    assert by_owner == {
        "version": 3,
        "file_id": versions[3]["file_id"],
        "size": len(b"version 3"),
        "created_at": versions[3]["created_at"],
        "made_by_onyx": False,
        "created_by": owner,
        "on_behalf_of": None,
        "restored_from_version": None,
        "change": None,
    }
    # The feed does not name the chat of the save.
    assert str(file.chat_id) not in poll(reader, feed_path, after=0).text

    # Up to date, and ahead of the newest version: a small answer.
    for after in (3, 9):
        assert poll(reader, feed_path, after=after).json() == {
            "newest_version": 3,
            "skipped": 0,
            "entries": [],
        }

    # The limit keeps the newest versions and counts the rest.
    body = poll(reader, feed_path, after=0, limit=1).json()
    assert [entry["version"] for entry in body["entries"]] == [3]
    assert (body["newest_version"], body["skipped"]) == (3, 2)
    assert poll(reader, feed_path, after=0, limit=MAX_FEED_LIMIT).json()["skipped"] == 0
    assert DEFAULT_FEED_LIMIT <= MAX_FEED_LIMIT

    assert _views(db_session, file) == 0
    # The file read records no view either; the view route does, so the
    # counts above can fail.
    assert poll(reader, str(file.file_id)).status_code == 200
    assert _views(db_session, file) == 0
    assert poll(reader, f"{file.file_id}/view", method="POST").status_code == 204
    assert _views(db_session, file) == 1


def test_another_user_and_an_unknown_file_answer_as_the_versions_route(
    make_test_user: MakeTestUser, file: CoeditFile, poll: Poll
) -> None:
    member = make_test_user("library_feed_other")

    # Another user cannot tell the file from one that does not exist.
    hidden = poll(member, f"{file.file_id}/feed")
    unknown = poll(member, f"{uuid4()}/feed")
    assert hidden.status_code == unknown.status_code == 404
    assert hidden.json() == unknown.json()
    assert hidden.json() == poll(member, f"{file.file_id}/versions").json()


def test_a_deleted_file_is_not_found(file: CoeditFile, poll: Poll) -> None:
    purge_items([LibraryItemRef(kind=ItemKind.FILE, id=file.file_id)])

    assert poll(file.owner, f"{file.file_id}/feed").status_code == 404
    assert poll(file.owner, f"{file.file_id}/versions").status_code == 404


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": MAX_FEED_LIMIT + 1},
        {"limit": "many"},
        {"after": -1},
        # More than the version column holds.
        {"after": 2**31},
        {"after": "x"},
    ],
)
def test_a_bad_after_or_limit_is_a_422(
    file: CoeditFile, poll: Poll, params: dict[str, str | int]
) -> None:
    assert poll(file.owner, f"{file.file_id}/feed", **params).status_code == 422
