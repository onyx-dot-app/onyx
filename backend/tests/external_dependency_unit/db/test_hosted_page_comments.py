"""The comments on a hosted page: who reads, writes, resolves and deletes
them, and what removes them."""

from collections.abc import Callable, Generator
from datetime import datetime, timedelta, timezone
from typing import Protocol
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import FastAPI, Response
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ee.onyx.db import hosted_page as ee_hosted_page
from onyx.background.celery.tasks.hosted_pages import tasks as page_tasks
from onyx.background.celery.tasks.hosted_pages.tasks import (
    check_for_unused_hosted_pages,
)
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db import hosted_page
from onyx.db.chat import delete_chat_artifact, delete_chat_session, save_chat_artifact
from onyx.db.enums import HostedPageRole
from onyx.db.hosted_page import add_page_comment__no_commit
from onyx.db.models import (
    ChatArtifact,
    ChatSession,
    HostedPage,
    HostedPage__UserGroup,
    HostedPageComment,
    User,
    User__UserGroup,
    UserGroup,
)
from onyx.db.users import delete_user_from_db__no_commit, finish_user_delete
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError, register_onyx_exception_handlers
from onyx.server.query_and_chat import chat_backend
from onyx.server.query_and_chat.chat_backend import (
    delete_hosted_page_as_admin,
    get_hosted_page,
    host_chat_artifact_as_page,
    remove_hosted_page_user_share,
    share_hosted_page_with_user,
    stop_hosting_chat_artifact,
)
from onyx.server.query_and_chat.models import (
    HOSTED_PAGE_COMMENT_MAX_CHARS,
    HostedPageCommentList,
    HostedPageCommentView,
    HostedPageShareRequest,
)
from onyx.server.settings.models import Settings, Tier
from onyx.tools.tool_implementations.sandbox.models import ArtifactAtPath
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

OWNER = HostedPageRole.OWNER
EDITOR = HostedPageRole.EDITOR
COMMENTER = HostedPageRole.COMMENTER
VIEWER = HostedPageRole.VIEWER

NOT_FOUND = OnyxErrorCode.NOT_FOUND.code
CONFLICT = OnyxErrorCode.CONFLICT.code
REFUSED = OnyxErrorCode.INSUFFICIENT_PERMISSIONS.code
DISABLED = OnyxErrorCode.FEATURE_DISABLED.code

Readers = dict[HostedPageRole, User]
# A request to a comment route: its method, its path and its JSON body.
Route = tuple[str, str, dict[str, str] | None]


class Api(Protocol):
    def __call__(
        self,
        user: User,
        method: str,
        path: str,
        *,
        json: dict[str, str] | None = None,
        params: dict[str, int] | None = None,
    ) -> httpx2.Response: ...


@pytest.fixture(autouse=True)
def hosted_pages_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)


@pytest.fixture
def api(db_session: Session) -> Generator[Api, None, None]:
    """Sends a request to the chat router as the user that it names. Each
    request gets a session of its own, as in a deployment."""
    app = FastAPI()
    app.include_router(chat_backend.router)
    register_onyx_exception_handlers(app)
    acting: list[User] = []
    for route in app.routes:
        if not isinstance(route, APIRoute) or "/comments" not in route.path:
            continue
        for dependency in route.dependant.dependencies:
            if dependency.name == "user":
                assert dependency.call is not None
                app.dependency_overrides[dependency.call] = lambda: acting[-1]

    def request_session() -> Generator[Session, None, None]:
        with Session(db_session.get_bind()) as session:
            yield session

    app.dependency_overrides[chat_backend.get_session] = request_session

    def send(
        user: User,
        method: str,
        path: str,
        *,
        json: dict[str, str] | None = None,
        params: dict[str, int] | None = None,
    ) -> httpx2.Response:
        acting.append(user)
        return client.request(method, path, json=json, params=params)

    with TestClient(app) as client:
        yield send


@pytest.fixture
def readers(make_test_user: MakeTestUser) -> Readers:
    """One user for each role on a page."""
    return {
        role: make_test_user(f"page_comment_{role.value.lower()}")
        for role in HostedPageRole
    }


@pytest.fixture
def stranger(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_comment_stranger")


def _publish(chat_id: UUID, name: str) -> UUID:
    """Publishes a version of the HTML file `name` of the chat."""
    artifact_id = save_chat_artifact(
        b"<h1>Report</h1>",
        name=name,
        mime_type="text/html",
        target=ArtifactAtPath(chat_session_id=chat_id, path=f"/w/{name}"),
        title="Report",
        thumbnail=None,
        preview_pdf=None,
    ).artifact_id
    assert artifact_id is not None
    return artifact_id


def _share(
    db_session: Session, page: UUID, owner: User, user: User, role: HostedPageRole
) -> None:
    share_hosted_page_with_user(
        page,
        user.id,
        HostedPageShareRequest.model_validate({"role": role}),
        user=owner,
        db_session=db_session,
    )


def _page(db_session: Session, readers: Readers, name: str = "report.html") -> UUID:
    """A hosted page of the OWNER of `readers`, in a chat of its own, shared
    with each other user of `readers` as their role."""
    owner = readers[OWNER]
    chat = ChatSession(id=uuid4(), user_id=owner.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.commit()
    page = _publish(chat.id, name)
    host_chat_artifact_as_page(page, user=owner, db_session=db_session)
    for role, user in readers.items():
        if role is not OWNER:
            _share(db_session, page, owner, user, role)
    return page


def _chat_id(db_session: Session, page: UUID) -> UUID:
    chat_id = db_session.scalar(
        select(ChatArtifact.chat_session_id).where(ChatArtifact.id == page)
    )
    assert chat_id is not None
    return chat_id


def _comments(page: UUID) -> str:
    return f"/chat/pages/{page}/comments"


def _resolved(page: UUID, comment_id: UUID) -> str:
    return f"{_comments(page)}/{comment_id}/resolved"


def _comment_routes(page: UUID, comment_id: UUID) -> list[Route]:
    """The routes that change one comment."""
    return [
        ("PUT", _resolved(page, comment_id), None),
        ("DELETE", _resolved(page, comment_id), None),
        ("DELETE", f"{_comments(page)}/{comment_id}", None),
    ]


def _every_route(page: UUID, comment_id: UUID) -> list[Route]:
    return [
        ("GET", _comments(page), None),
        ("POST", _comments(page), {"content": "Hello"}),
        *_comment_routes(page, comment_id),
    ]


def _refusal(response: httpx2.Response) -> str | None:
    """The error code of a refused request, or None for one that was served."""
    return None if response.is_success else response.json()["error_code"]


def _refusals(api: Api, user: User, routes: list[Route]) -> set[str | None]:
    return {
        _refusal(api(user, method, path, json=body)) for method, path, body in routes
    }


def _add(api: Api, page: UUID, user: User, text: str) -> HostedPageCommentView:
    response = api(user, "POST", _comments(page), json={"content": text})
    assert response.status_code == 200, response.text
    return HostedPageCommentView.model_validate(response.json())


def _listed(api: Api, page: UUID, user: User) -> list[HostedPageCommentView]:
    """Every comment on the page, the resolved ones too, as the user reads
    them, newest first."""
    listed = _list(api, page, user, include_resolved=True)
    assert listed.total_items == len(listed.items)
    return listed.items


def _list(
    api: Api, page: UUID, user: User, *, include_resolved: bool | None = None
) -> HostedPageCommentList:
    params = {"page_size": 100}
    if include_resolved is not None:
        params["include_resolved"] = include_resolved
    response = api(user, "GET", _comments(page), params=params)
    assert response.status_code == 200, response.text
    return HostedPageCommentList.model_validate(response.json())


def _stored(db_session: Session, page: UUID) -> list[str]:
    """The texts of the comment rows of the page, oldest first."""
    return list(
        db_session.scalars(
            select(HostedPageComment.content)
            .where(HostedPageComment.artifact_id == page)
            .order_by(HostedPageComment.created_at)
        )
    )


def test_every_role_reads_the_comments_newest_first(
    api: Api, db_session: Session, readers: Readers, stranger: User
) -> None:
    owner, commenter = readers[OWNER], readers[COMMENTER]
    page = _page(db_session, readers)
    first = _add(api, page, owner, "Is the March number final?")
    second = _add(api, page, commenter, "Yes, finance closed it.")

    for role, reader in readers.items():
        listed = _listed(api, page, reader)
        assert [
            (comment.id, comment.author_email, comment.content) for comment in listed
        ] == [
            (second.id, commenter.email, "Yes, finance closed it."),
            (first.id, owner.email, "Is the March number final?"),
        ]
        assert [comment.created_at for comment in listed] == [
            second.created_at,
            first.created_at,
        ]
        assert second.created_at > first.created_at
        assert all(
            comment.resolved_at is None and comment.resolved_by_email is None
            for comment in listed
        )
        # The owner may delete each comment, and an author their own.
        assert [comment.can_delete for comment in listed] == [
            role in (OWNER, COMMENTER),
            role is OWNER,
        ]

    refused = api(stranger, "GET", _comments(page))
    assert (refused.status_code, _refusal(refused)) == (404, NOT_FOUND)
    # Reading and writing comments is no open of the page.
    assert (
        db_session.scalar(
            select(HostedPage.last_opened_at).where(HostedPage.artifact_id == page)
        )
        is None
    )


def test_the_comments_list_is_read_in_pages_of_at_most_100(
    api: Api, db_session: Session, readers: Readers
) -> None:
    owner = readers[OWNER]
    page = _page(db_session, readers)
    added = [str(_add(api, page, owner, f"Note {number}").id) for number in range(5)]

    pages = [
        api(
            owner, "GET", _comments(page), params={"page_num": number, "page_size": 2}
        ).json()
        for number in range(4)
    ]

    assert [[comment["id"] for comment in listed["items"]] for listed in pages] == [
        [added[4], added[3]],
        [added[2], added[1]],
        [added[0]],
        [],
    ]
    assert {listed["total_items"] for listed in pages} == {5}
    assert api(owner, "GET", _comments(page), params={"page_size": 100}).is_success
    for out_of_bounds in ({"page_size": 101}, {"page_size": 0}, {"page_num": -1}):
        assert (
            api(owner, "GET", _comments(page), params=out_of_bounds).status_code == 422
        )


def test_the_comments_list_leaves_resolved_comments_out_unless_asked(
    api: Api, db_session: Session, readers: Readers
) -> None:
    owner, viewer = readers[OWNER], readers[VIEWER]
    page = _page(db_session, readers)
    added = [_add(api, page, owner, f"Note {number}").id for number in range(4)]
    for resolved in (added[1], added[3]):
        assert _refusal(api(owner, "PUT", _resolved(page, resolved))) is None

    for include_resolved in (None, False):
        listed = _list(api, page, viewer, include_resolved=include_resolved)
        assert [comment.id for comment in listed.items] == [added[2], added[0]]
        assert (listed.total_items, listed.resolved_items) == (2, 2)

    everything = _list(api, page, viewer, include_resolved=True)
    assert [comment.id for comment in everything.items] == added[::-1]
    assert (everything.total_items, everything.resolved_items) == (4, 2)

    # The pages of the list count the open comments only.
    second = api(
        viewer, "GET", _comments(page), params={"page_num": 1, "page_size": 1}
    ).json()
    assert [comment["id"] for comment in second["items"]] == [str(added[0])]
    assert (second["total_items"], second["resolved_items"]) == (2, 2)

    assert _refusal(api(owner, "DELETE", _resolved(page, added[1]))) is None
    reopened = _list(api, page, viewer)
    assert (reopened.total_items, reopened.resolved_items) == (3, 1)


def test_a_viewer_reads_the_comments_and_changes_none(
    api: Api, db_session: Session, readers: Readers
) -> None:
    owner, viewer = readers[OWNER], readers[VIEWER]
    page = _page(db_session, readers)
    comment = _add(api, page, owner, "Open question")

    refused = api(viewer, "POST", _comments(page), json={"content": "Me too"})
    assert (refused.status_code, _refusal(refused)) == (403, REFUSED)
    assert _refusals(api, viewer, _comment_routes(page, comment.id)) == {REFUSED}
    assert _listed(api, page, viewer) == [
        comment.model_copy(update={"can_delete": False})
    ]

    # A viewer does not reopen a resolved comment either.
    assert _refusal(api(owner, "PUT", _resolved(page, comment.id))) is None
    assert _refusal(api(viewer, "DELETE", _resolved(page, comment.id))) == REFUSED
    [resolved] = _listed(api, page, viewer)
    assert (resolved.content, resolved.resolved_by_email) == (
        "Open question",
        owner.email,
    )


@pytest.mark.parametrize("role", [COMMENTER, EDITOR, OWNER])
def test_a_commenter_an_editor_and_the_owner_write_and_resolve_comments(
    api: Api, db_session: Session, readers: Readers, role: HostedPageRole
) -> None:
    writer = readers[role]
    other = readers[EDITOR if role is COMMENTER else COMMENTER]
    page = _page(db_session, readers)

    added = _add(api, page, writer, "The chart needs a legend.")
    assert added == HostedPageCommentView(
        id=added.id,
        author_email=writer.email,
        content="The chart needs a legend.",
        created_at=added.created_at,
        resolved_at=None,
        resolved_by_email=None,
        can_delete=True,
    )
    assert _listed(api, page, writer) == [added]

    # A resolve records who resolved the comment and when.
    assert _refusal(api(writer, "PUT", _resolved(page, added.id))) is None
    [resolved] = _listed(api, page, writer)
    assert resolved.resolved_by_email == writer.email
    assert resolved.resolved_at is not None
    assert resolved.resolved_at > resolved.created_at
    assert resolved == added.model_copy(
        update={
            "resolved_at": resolved.resolved_at,
            "resolved_by_email": writer.email,
        }
    )

    # A second resolve, also by another user, keeps the first record.
    assert _refusal(api(other, "PUT", _resolved(page, added.id))) is None
    assert _listed(api, page, writer) == [resolved]

    # Any user who may resolve a comment reopens it.
    assert _refusal(api(other, "DELETE", _resolved(page, added.id))) is None
    assert _refusal(api(other, "DELETE", _resolved(page, added.id))) is None
    assert _listed(api, page, writer) == [added]

    assert _refusal(api(other, "PUT", _resolved(page, added.id))) is None
    [resolved_again] = _listed(api, page, writer)
    assert resolved_again.resolved_by_email == other.email


def test_only_the_author_and_the_owner_delete_a_comment(
    api: Api, db_session: Session, readers: Readers
) -> None:
    owner, editor = readers[OWNER], readers[EDITOR]
    commenter, viewer = readers[COMMENTER], readers[VIEWER]
    page = _page(db_session, readers)
    by_commenter = _add(api, page, commenter, "From the commenter")
    by_editor = _add(api, page, editor, "From the editor")

    def delete(user: User, comment: HostedPageCommentView) -> httpx2.Response:
        return api(user, "DELETE", f"{_comments(page)}/{comment.id}")

    for user, comment in (
        (viewer, by_commenter),
        (editor, by_commenter),
        (commenter, by_editor),
    ):
        refused = delete(user, comment)
        assert (refused.status_code, _refusal(refused)) == (403, REFUSED)
    assert _stored(db_session, page) == ["From the commenter", "From the editor"]

    assert _refusal(delete(commenter, by_commenter)) is None
    assert _stored(db_session, page) == ["From the editor"]
    assert _refusal(delete(commenter, by_commenter)) == NOT_FOUND
    assert _refusal(delete(owner, by_editor)) is None
    assert _stored(db_session, page) == []

    # An author who is a viewer now changes no comment, and still deletes
    # their own.
    own = _add(api, page, commenter, "Before the role changed")
    _share(db_session, page, owner, commenter, VIEWER)
    assert _refusal(api(commenter, "PUT", _resolved(page, own.id))) == REFUSED
    assert _refusal(delete(commenter, own)) is None
    assert _stored(db_session, page) == []


def test_a_user_with_no_share_gets_not_found_on_every_comment_route(
    api: Api, db_session: Session, readers: Readers, stranger: User
) -> None:
    owner, commenter = readers[OWNER], readers[COMMENTER]
    page = _page(db_session, readers)
    comment = _add(api, page, commenter, "From a commenter")
    routes = _every_route(page, comment.id)
    assert len(routes) == sum(
        isinstance(route, APIRoute) and "/comments" in route.path
        for route in chat_backend.router.routes
    )

    responses = [
        api(stranger, method, path, json=body) for method, path, body in routes
    ]
    assert {(response.status_code, _refusal(response)) for response in responses} == {
        (404, NOT_FOUND)
    }
    # No page reads the same as a page of another user.
    assert _refusals(api, owner, _every_route(uuid4(), comment.id)) == {NOT_FOUND}

    # A removed share ends the access at once, also to the user's own comment.
    remove_hosted_page_user_share(page, commenter.id, user=owner, db_session=db_session)
    assert _refusals(api, commenter, routes) == {NOT_FOUND}

    def set_chat_deleted(deleted: bool) -> None:
        db_session.execute(
            update(ChatSession)
            .where(ChatSession.id == _chat_id(db_session, page))
            .values(deleted=deleted)
        )
        db_session.commit()

    # Nobody reads the comments of a page whose chat is deleted.
    set_chat_deleted(True)
    assert _refusals(api, owner, routes) == {NOT_FOUND}
    set_chat_deleted(False)

    # No refused request changed the comment.
    assert _listed(api, page, owner) == [comment]


def test_a_comment_is_reached_only_through_its_own_page(
    api: Api, db_session: Session, readers: Readers
) -> None:
    owner = readers[OWNER]
    page = _page(db_session, readers)
    other_page = _page(db_session, readers, "other.html")
    comment = _add(api, other_page, owner, "On the other page")

    assert _refusals(api, owner, _comment_routes(page, comment.id)) == {NOT_FOUND}
    assert _refusals(api, owner, _comment_routes(page, uuid4())) == {NOT_FOUND}

    assert _listed(api, page, owner) == []
    assert _listed(api, other_page, owner) == [comment]


def test_every_comment_route_is_off_while_hosted_pages_are_off(
    api: Api, db_session: Session, readers: Readers, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = readers[OWNER]
    page = _page(db_session, readers)
    comment = _add(api, page, owner, "Before the switch")

    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: False)
    responses = [
        api(owner, method, path, json=body)
        for method, path, body in _every_route(page, comment.id)
    ]
    assert {(response.status_code, _refusal(response)) for response in responses} == {
        (403, DISABLED)
    }

    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)
    assert _listed(api, page, owner) == [comment]


def test_a_comment_is_plain_text_of_at_most_the_limit(
    api: Api, db_session: Session, readers: Readers
) -> None:
    owner = readers[OWNER]
    page = _page(db_session, readers)

    def add(text: str) -> httpx2.Response:
        return api(owner, "POST", _comments(page), json={"content": text})

    longest = "x" * HOSTED_PAGE_COMMENT_MAX_CHARS
    for refused in (f"{longest}y", "", " \n\t ", "\x00"):
        assert add(refused).status_code == 422
    assert _stored(db_session, page) == []

    # The limit counts the stored text: no space around it, and no character
    # that the database cannot hold.
    assert add(f"  {longest}\x00 \n").json()["content"] == longest
    # The text is stored as it was written, markup included.
    markup = '<b onclick="x()">bold</b> **bold** @owner'
    assert add(markup).json()["content"] == markup
    assert _stored(db_session, page) == [longest, markup]


def test_a_comment_on_a_page_that_is_gone_is_refused(
    db_session: Session, readers: Readers
) -> None:
    """The page went away after the route checked the user's role."""
    with pytest.raises(OnyxError) as refused:
        add_page_comment__no_commit(db_session, uuid4(), readers[OWNER], "Too late")
    assert refused.value.error_code is OnyxErrorCode.NOT_FOUND


def test_a_comment_by_a_user_who_is_gone_does_not_read_as_no_page(
    db_session: Session, readers: Readers
) -> None:
    """The author's account went away after the route checked the role."""
    page = _page(db_session, readers)
    gone = User(id=uuid4(), email="page_comment_gone@example.com")
    with pytest.raises(IntegrityError):
        add_page_comment__no_commit(db_session, page, gone, "Too late")
    db_session.rollback()


def test_a_page_has_at_most_the_limit_of_comments(
    api: Api, db_session: Session, readers: Readers, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, commenter = readers[OWNER], readers[COMMENTER]
    page = _page(db_session, readers)
    other_page = _page(db_session, readers, "other.html")
    monkeypatch.setattr(hosted_page, "HOSTED_PAGE_MAX_COMMENTS", 2)
    first = _add(api, page, owner, "One")
    _add(api, page, commenter, "Two")

    refused = api(commenter, "POST", _comments(page), json={"content": "Three"})
    assert (refused.status_code, _refusal(refused)) == (409, CONFLICT)
    assert refused.json()["detail"] == (
        "An artifact can have at most 2 comments. Delete a comment to add one."
    )
    assert _stored(db_session, page) == ["One", "Two"]

    # The limit is of one page, and a delete makes room.
    _add(api, other_page, commenter, "On the other page")
    assert _refusal(api(owner, "DELETE", f"{_comments(page)}/{first.id}")) is None
    _add(api, page, commenter, "Three")
    assert _stored(db_session, page) == ["Two", "Three"]


@pytest.fixture
def member_group(
    db_session: Session,
    make_test_user: MakeTestUser,
    enable_ee: None,  # noqa: ARG001
) -> Generator[tuple[User, UserGroup], None, None]:
    """A user and a user group with only that user in it."""
    member = make_test_user("page_comment_group_member")
    group = UserGroup(name=f"page-comments-{uuid4().hex[:8]}", is_up_to_date=True)
    db_session.add(group)
    db_session.flush()
    db_session.add(User__UserGroup(user_group_id=group.id, user_id=member.id))
    db_session.commit()
    try:
        yield member, group
    finally:
        db_session.rollback()
        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_group_id == group.id)
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id == group.id))
        db_session.commit()


def test_a_group_share_gives_its_role_on_comments_only_on_the_enterprise_tier(
    api: Api,
    db_session: Session,
    readers: Readers,
    member_group: tuple[User, UserGroup],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    member, group = member_group
    page = _page(db_session, readers)
    # By its row: a tier below Enterprise refuses the share route.
    share = HostedPage__UserGroup(
        artifact_id=page, user_group_id=group.id, role=COMMENTER
    )
    db_session.add(share)
    db_session.commit()
    monkeypatch.setattr(ee_hosted_page, "get_tier", lambda: Tier.ENTERPRISE)

    comment = _add(api, page, member, "From a member of the group")
    assert _refusal(api(member, "PUT", _resolved(page, comment.id))) is None

    # A group of viewers reads, and deletes only what its member wrote.
    share.role = VIEWER
    db_session.commit()
    assert [listed.content for listed in _listed(api, page, member)] == [
        "From a member of the group"
    ]
    refused = api(member, "POST", _comments(page), json={"content": "Me too"})
    assert (refused.status_code, _refusal(refused)) == (403, REFUSED)
    assert _refusal(api(member, "DELETE", _resolved(page, comment.id))) == REFUSED

    # The license went without the downgrade that removes the group shares.
    monkeypatch.setattr(ee_hosted_page, "get_tier", lambda: Tier.COMMUNITY)
    assert _refusals(api, member, _every_route(page, comment.id)) == {NOT_FOUND}
    assert _stored(db_session, page) == ["From a member of the group"]


def test_a_new_version_of_the_page_keeps_its_comments(
    api: Api, db_session: Session, readers: Readers
) -> None:
    owner, commenter = readers[OWNER], readers[COMMENTER]
    page = _page(db_session, readers)
    _add(api, page, commenter, "Still open")
    done = _add(api, page, owner, "Done")
    assert _refusal(api(owner, "PUT", _resolved(page, done.id))) is None
    before = _listed(api, page, commenter)
    assert [comment.content for comment in before] == ["Done", "Still open"]

    assert _publish(_chat_id(db_session, page), "report.html") == page

    assert get_hosted_page(page, Response(), user=commenter).version == 2
    assert _listed(api, page, commenter) == before


def _set_page_times(
    db_session: Session, page: UUID, *, unused_days: int, warned_days_ago: int | None
) -> None:
    """Makes the page one that nobody opened for `unused_days`, with a warning
    of `warned_days_ago` or none."""
    now = datetime.now(timezone.utc)
    db_session.execute(
        update(HostedPage)
        .where(HostedPage.artifact_id == page)
        .values(
            created_at=now - timedelta(days=unused_days),
            last_opened_at=None,
            expiry_warned_at=None
            if warned_days_ago is None
            else now - timedelta(days=warned_days_ago),
        )
    )
    db_session.commit()


def _stop_hosting(
    db_session: Session,
    page: UUID,
    owner: User,
    admin: User,  # noqa: ARG001
) -> None:
    stop_hosting_chat_artifact(page, user=owner, db_session=db_session)


def _delete_file(
    db_session: Session,  # noqa: ARG001
    page: UUID,
    owner: User,  # noqa: ARG001
    admin: User,  # noqa: ARG001
) -> None:
    assert delete_chat_artifact(page) == 1


def _delete_chat(
    db_session: Session,
    page: UUID,
    owner: User,
    admin: User,  # noqa: ARG001
) -> None:
    delete_chat_session(
        owner.id, _chat_id(db_session, page), db_session, hard_delete=True
    )


def _delete_as_admin(
    db_session: Session,  # noqa: ARG001
    page: UUID,
    owner: User,  # noqa: ARG001
    admin: User,
) -> None:
    delete_hosted_page_as_admin(page, user=admin)


def _delete_as_unused(
    db_session: Session,
    page: UUID,
    owner: User,  # noqa: ARG001
    admin: User,  # noqa: ARG001
) -> None:
    """The retention task warns the owner, and deletes the page a week later."""
    settings = Settings.model_validate({"hosted_pages_enabled": True})
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(
            page_tasks,
            "load_settings",
            lambda raise_on_error=False: settings,  # noqa: ARG005
        )
        for unused_days, warned_days_ago in ((83, None), (91, 8)):
            _set_page_times(
                db_session,
                page,
                unused_days=unused_days,
                warned_days_ago=warned_days_ago,
            )
            check_for_unused_hosted_pages.run(tenant_id=get_current_tenant_id())


def _delete_owner(
    db_session: Session,
    page: UUID,  # noqa: ARG001
    owner: User,
    admin: User,  # noqa: ARG001
) -> None:
    cleanup = delete_user_from_db__no_commit(owner, db_session)
    db_session.commit()
    finish_user_delete(cleanup)


@pytest.mark.parametrize(
    "remove",
    [
        _stop_hosting,
        _delete_file,
        _delete_chat,
        _delete_as_admin,
        _delete_as_unused,
        _delete_owner,
    ],
)
def test_each_way_a_page_goes_away_removes_its_comments(
    api: Api,
    db_session: Session,
    readers: Readers,
    make_test_user: MakeTestUser,
    remove: Callable[[Session, UUID, User, User], None],
) -> None:
    owner, commenter = readers[OWNER], readers[COMMENTER]
    other_owner = make_test_user("page_comment_other_owner")
    admin = make_test_user("page_comment_admin", is_admin=True)
    page = _page(db_session, readers)
    kept = _page(db_session, {OWNER: other_owner, COMMENTER: commenter})
    _add(api, page, owner, "From the owner")
    _add(api, page, commenter, "From a commenter")
    _add(api, kept, commenter, "On a page that stays")
    assert len(_stored(db_session, page)) == 2

    remove(db_session, page, owner, admin)

    assert _stored(db_session, page) == []
    assert (
        db_session.scalar(
            select(HostedPage.artifact_id).where(HostedPage.artifact_id == page)
        )
        is None
    )
    assert _stored(db_session, kept) == ["On a page that stays"]


def test_a_page_that_is_hosted_again_starts_with_no_comments(
    api: Api, db_session: Session, readers: Readers
) -> None:
    owner = readers[OWNER]
    page = _page(db_session, readers)
    _add(api, page, owner, "Before the stop")

    stop_hosting_chat_artifact(page, user=owner, db_session=db_session)
    host_chat_artifact_as_page(page, user=owner, db_session=db_session)

    assert _listed(api, page, owner) == []


def test_a_comment_stays_when_the_account_of_its_author_or_resolver_is_deleted(
    api: Api, db_session: Session, readers: Readers, make_test_user: MakeTestUser
) -> None:
    owner, viewer = readers[OWNER], readers[VIEWER]
    leaver = make_test_user("page_comment_leaver")
    page = _page(db_session, readers)
    _share(db_session, page, owner, leaver, COMMENTER)
    by_leaver = _add(api, page, leaver, "From a user who leaves")
    by_owner = _add(api, page, owner, "Resolved by a user who leaves")
    assert _refusal(api(leaver, "PUT", _resolved(page, by_owner.id))) is None
    [resolved, _] = _listed(api, page, owner)
    assert resolved.resolved_by_email == leaver.email

    delete_user_from_db__no_commit(leaver, db_session)
    db_session.commit()

    assert _listed(api, page, owner) == [
        resolved.model_copy(update={"resolved_by_email": None}),
        by_leaver.model_copy(update={"author_email": None}),
    ]
    # Only the owner deletes a comment that has no author.
    assert [comment.can_delete for comment in _listed(api, page, viewer)] == [
        False,
        False,
    ]
    by_leaver_path = f"{_comments(page)}/{by_leaver.id}"
    assert _refusal(api(viewer, "DELETE", by_leaver_path)) == REFUSED
    assert _refusal(api(owner, "DELETE", by_leaver_path)) is None
    assert _refusal(api(owner, "DELETE", _resolved(page, by_owner.id))) is None
    assert _stored(db_session, page) == ["Resolved by a user who leaves"]
