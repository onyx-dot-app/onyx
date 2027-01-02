"""The shares of a hosted page: who manages them, who they let open the page,
and what removes them."""

from collections.abc import Callable, Generator
from datetime import datetime
from uuid import UUID, uuid4

import pytest
from fastapi import Response
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ee.onyx.db import hosted_page as ee_hosted_page
from ee.onyx.db.community_downgrade import remove_custom_user_groups__no_commit
from ee.onyx.db.user_group import delete_user_group, prepare_user_group_for_deletion
from onyx.configs.constants import DEFAULT_PERSONA_ID, NotificationType
from onyx.db import hosted_page
from onyx.db.access import user_can_read_chat_session
from onyx.db.chat import delete_chat_artifact, save_chat_artifact
from onyx.db.enums import ChatSessionSharedStatus, HostedPageRole
from onyx.db.hosted_page import (
    get_hosted_page_role,
    notify_page_owner__no_commit,
    set_page_group_share__no_commit,
    user_can_edit_hosted_page,
)
from onyx.db.models import (
    ChatArtifact,
    ChatSession,
    HostedPage,
    HostedPage__User,
    HostedPage__UserGroup,
    Notification,
    User,
    User__UserGroup,
    UserGroup,
)
from onyx.db.user_group import assert_not_shared_with_default_group
from onyx.db.users import (
    DEFAULT_BASIC_GROUP_NAME,
    delete_user_from_db,
    fetch_default_group,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.chat_backend import (
    delete_hosted_page_as_admin,
    get_chat_artifact,
    get_hosted_page,
    get_hosted_page_state,
    host_chat_artifact_as_page,
    list_hosted_page_shares,
    list_hosted_pages_as_admin,
    list_pinned_pages,
    list_shared_hosted_pages,
    pin_hosted_page,
    record_hosted_page_open,
    remove_hosted_page_group_share,
    remove_hosted_page_group_share_as_admin,
    remove_hosted_page_user_share,
    remove_hosted_page_user_share_as_admin,
    share_hosted_page_with_group,
    share_hosted_page_with_user,
    stop_hosting_chat_artifact,
)
from onyx.server.query_and_chat.models import (
    HostedPageGroupShare,
    HostedPageShareRequest,
    HostedPageShares,
    HostedPageUserShare,
    HostedPageView,
    SharedHostedPage,
)
from onyx.server.settings.models import Tier
from onyx.tools.tool_implementations.sandbox.models import ArtifactAtPath
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.utils.audit import events_for

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

MakeGroup = Callable[..., UserGroup]


@pytest.fixture(autouse=True)
def hosted_pages_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)


@pytest.fixture
def enterprise(
    enable_ee: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ee_hosted_page, "get_tier", lambda: Tier.ENTERPRISE)


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_share_owner")


@pytest.fixture
def viewer(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_share_viewer")


@pytest.fixture
def stranger(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_share_stranger")


@pytest.fixture
def make_group(db_session: Session) -> Generator[MakeGroup, None, None]:
    created: list[int] = []

    def make(*members: User) -> UserGroup:
        group = UserGroup(name=f"page-share-{uuid4().hex[:8]}", is_up_to_date=True)
        db_session.add(group)
        db_session.flush()
        db_session.add_all(
            User__UserGroup(user_group_id=group.id, user_id=member.id)
            for member in members
        )
        db_session.commit()
        created.append(group.id)
        return group

    yield make
    db_session.rollback()
    db_session.execute(
        delete(User__UserGroup).where(User__UserGroup.user_group_id.in_(created))
    )
    db_session.execute(delete(UserGroup).where(UserGroup.id.in_(created)))
    db_session.commit()


def _page(db_session: Session, owner: User, name: str = "report.html") -> UUID:
    """A hosted page of `owner`, in a chat of its own."""
    chat = ChatSession(id=uuid4(), user_id=owner.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.commit()
    artifact_id = save_chat_artifact(
        b"<h1>Report</h1>",
        name=name,
        mime_type="text/html",
        target=ArtifactAtPath(chat_session_id=chat.id, path=f"/w/{name}"),
        title="Report",
        thumbnail=None,
        preview_pdf=None,
    ).artifact_id
    assert artifact_id is not None
    host_chat_artifact_as_page(artifact_id, user=owner, db_session=db_session)
    return artifact_id


def _chat(db_session: Session, page: UUID) -> ChatSession:
    return db_session.scalars(
        select(ChatSession)
        .join(ChatArtifact, ChatArtifact.chat_session_id == ChatSession.id)
        .where(ChatArtifact.id == page)
    ).one()


def _code(call: Callable[[], object]) -> OnyxErrorCode | None:
    try:
        call()
    except OnyxError as error:
        return error.error_code
    return None


def _share(
    db_session: Session,
    page: UUID,
    owner: User,
    user_id: UUID,
    role: HostedPageRole = HostedPageRole.VIEWER,
) -> OnyxErrorCode | None:
    return _code(
        lambda: share_hosted_page_with_user(
            page,
            user_id,
            HostedPageShareRequest.model_validate({"role": role}),
            user=owner,
            db_session=db_session,
        )
    )


def _share_with_group(
    db_session: Session,
    page: UUID,
    owner: User,
    group_id: int,
    role: HostedPageRole = HostedPageRole.VIEWER,
) -> OnyxErrorCode | None:
    return _code(
        lambda: share_hosted_page_with_group(
            page,
            group_id,
            HostedPageShareRequest.model_validate({"role": role}),
            user=owner,
            db_session=db_session,
        )
    )


def _open(page: UUID, user: User) -> HostedPageView | OnyxErrorCode:
    try:
        return get_hosted_page(page, Response(), user=user)
    except OnyxError as error:
        return error.error_code


def _report_open(db_session: Session, page: UUID, user: User) -> OnyxErrorCode | None:
    return _code(
        lambda: record_hosted_page_open(page, user=user, db_session=db_session)
    )


def _role(db_session: Session, page: UUID, user: User) -> HostedPageRole | None:
    db_session.expire_all()
    return get_hosted_page_role(db_session, page, user)


def _user_shares(db_session: Session, page: UUID) -> dict[UUID, HostedPageRole]:
    return dict(
        db_session.execute(
            select(HostedPage__User.user_id, HostedPage__User.role).where(
                HostedPage__User.artifact_id == page
            )
        )
        .tuples()
        .all()
    )


def _group_shares(db_session: Session, page: UUID) -> dict[int, HostedPageRole]:
    return dict(
        db_session.execute(
            select(
                HostedPage__UserGroup.user_group_id, HostedPage__UserGroup.role
            ).where(HostedPage__UserGroup.artifact_id == page)
        )
        .tuples()
        .all()
    )


def test_only_the_owner_manages_the_shares_of_a_page(
    db_session: Session,
    owner: User,
    viewer: User,
    stranger: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _page(db_session, owner)

    def shares(user: User) -> list[tuple[str, HostedPageRole]] | OnyxErrorCode:
        try:
            listed = list_hosted_page_shares(page, user=user, db_session=db_session)
        except OnyxError as error:
            return error.error_code
        assert listed.groups == []
        return [(share.email, share.role) for share in listed.users]

    def remove(user: User, shared_with: User) -> OnyxErrorCode | None:
        return _code(
            lambda: remove_hosted_page_user_share(
                page, shared_with.id, user=user, db_session=db_session
            )
        )

    assert shares(owner) == []
    assert _share(db_session, page, owner, owner.id) is OnyxErrorCode.INVALID_INPUT
    assert _share(db_session, page, owner, uuid4()) is OnyxErrorCode.NOT_FOUND
    assert _share(db_session, page, owner, viewer.id) is None
    assert shares(owner) == [(viewer.email, HostedPageRole.VIEWER)]

    # A second share of the same user changes the role of the first.
    assert _share(db_session, page, owner, viewer.id, HostedPageRole.EDITOR) is None
    assert shares(owner) == [(viewer.email, HostedPageRole.EDITOR)]

    # A user that the page is shared with manages nothing, also as an editor.
    refused = OnyxErrorCode.INSUFFICIENT_PERMISSIONS
    assert shares(viewer) is refused
    assert _share(db_session, page, viewer, stranger.id) is refused
    assert remove(viewer, viewer) is refused
    assert (
        _code(
            lambda: stop_hosting_chat_artifact(page, user=viewer, db_session=db_session)
        )
        is OnyxErrorCode.NOT_FOUND
    )
    assert (
        _code(lambda: get_hosted_page_state(page, user=viewer, db_session=db_session))
        is OnyxErrorCode.NOT_FOUND
    )
    assert shares(stranger) is OnyxErrorCode.NOT_FOUND
    assert _share(db_session, page, stranger, stranger.id) is OnyxErrorCode.NOT_FOUND
    assert remove(stranger, viewer) is OnyxErrorCode.NOT_FOUND
    assert _user_shares(db_session, page) == {viewer.id: HostedPageRole.EDITOR}

    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: False)
    disabled = OnyxErrorCode.FEATURE_DISABLED
    assert shares(owner) is disabled
    assert _share(db_session, page, owner, stranger.id) is disabled
    assert remove(owner, viewer) is disabled
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)

    assert remove(owner, viewer) is None
    assert remove(owner, viewer) is None
    assert shares(owner) == []


def test_a_shared_user_opens_the_page_until_the_share_is_removed(
    db_session: Session,
    owner: User,
    viewer: User,
    stranger: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _page(db_session, owner)

    def last_open() -> datetime | None:
        db_session.expire_all()
        row = db_session.get(HostedPage, page)
        assert row is not None
        return row.last_opened_at

    # A page starts private, and a page of another user reads as no page.
    assert _open(page, viewer) is OnyxErrorCode.NOT_FOUND
    assert _open(uuid4(), viewer) is OnyxErrorCode.NOT_FOUND
    assert _report_open(db_session, page, viewer) is OnyxErrorCode.NOT_FOUND
    assert last_open() is None
    private = _open(page, owner)
    assert isinstance(private, HostedPageView) and not private.has_shares

    assert _share(db_session, page, owner, viewer.id, HostedPageRole.COMMENTER) is None
    response = Response()
    shared = get_hosted_page(page, response, user=viewer)
    assert (shared.name, shared.title, shared.version, shared.html) == (
        "report.html",
        "Report",
        1,
        "<h1>Report</h1>",
    )
    assert (shared.owner_email, shared.role) == (
        owner.email,
        HostedPageRole.COMMENTER,
    )
    assert response.headers["Cache-Control"] == "private, no-store"
    own = _open(page, owner)
    assert isinstance(own, HostedPageView)
    assert (own.owner_email, own.role) == (owner.email, HostedPageRole.OWNER)
    assert _open(page, stranger) is OnyxErrorCode.NOT_FOUND
    # Only the owner learns the chat of the page: its id opens a chat that is
    # shared by link.
    chat = _chat(db_session, page)
    assert own.chat_id == chat.id
    assert shared.chat_id is None
    assert own.has_shares and shared.has_shares

    # An open by a shared user keeps the page from the delete of unused
    # pages. The warning of that delete goes to the owner only.
    assert _report_open(db_session, page, viewer) is None
    assert last_open() is not None
    assert notify_page_owner__no_commit(db_session, page)
    db_session.commit()
    assert list(
        db_session.scalars(
            select(Notification.user_id).where(
                Notification.notif_type == NotificationType.HOSTED_PAGE_EXPIRING,
                Notification.additional_data["artifact_id"].astext == str(page),
            )
        )
    ) == [owner.id]

    # The share of the page is no share of its chat or of its file.
    assert not user_can_read_chat_session(db_session, chat.id, viewer.id)
    assert (
        _code(lambda: get_chat_artifact(page, None, user=viewer, db_session=db_session))
        is OnyxErrorCode.NOT_FOUND
    )

    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: False)
    assert _open(page, viewer) is OnyxErrorCode.FEATURE_DISABLED
    assert _report_open(db_session, page, viewer) is OnyxErrorCode.FEATURE_DISABLED
    assert _role(db_session, page, viewer) is None
    assert _role(db_session, page, owner) is None
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)

    remove_hosted_page_user_share(page, viewer.id, user=owner, db_session=db_session)
    assert _open(page, viewer) is OnyxErrorCode.NOT_FOUND
    assert _report_open(db_session, page, viewer) is OnyxErrorCode.NOT_FOUND
    assert _role(db_session, page, viewer) is None
    assert _role(db_session, page, owner) is HostedPageRole.OWNER
    unshared = _open(page, owner)
    assert isinstance(unshared, HostedPageView) and not unshared.has_shares


def test_a_share_of_the_chat_is_no_share_of_the_page(
    db_session: Session, owner: User, viewer: User, stranger: User
) -> None:
    page = _page(db_session, owner)
    assert _share(db_session, page, owner, viewer.id) is None
    chat = _chat(db_session, page)
    chat.shared_status = ChatSessionSharedStatus.PUBLIC
    db_session.commit()

    assert user_can_read_chat_session(db_session, chat.id, stranger.id)
    assert _open(page, stranger) is OnyxErrorCode.NOT_FOUND
    assert _role(db_session, page, stranger) is None

    # Nobody opens the page of a deleted chat.
    chat.deleted = True
    db_session.commit()
    assert _open(page, viewer) is OnyxErrorCode.NOT_FOUND
    assert _role(db_session, page, viewer) is None
    assert _role(db_session, page, owner) is None
    chat.deleted = False
    db_session.commit()
    assert _role(db_session, page, viewer) is HostedPageRole.VIEWER

    # A stop of the hosting removes the shares, so a page that is hosted
    # again starts private.
    stop_hosting_chat_artifact(page, user=owner, db_session=db_session)
    assert _role(db_session, page, viewer) is None
    assert _role(db_session, page, owner) is None
    host_chat_artifact_as_page(page, user=owner, db_session=db_session)
    assert _user_shares(db_session, page) == {}
    assert _open(page, viewer) is OnyxErrorCode.NOT_FOUND


@pytest.mark.usefixtures("enterprise")
def test_the_highest_role_wins_across_a_user_share_and_group_shares(
    db_session: Session,
    owner: User,
    viewer: User,
    stranger: User,
    make_group: MakeGroup,
) -> None:
    page = _page(db_session, owner)
    commenters = make_group(viewer, owner)
    editors = make_group(viewer, owner)

    def share_with(group: UserGroup, role: HostedPageRole) -> None:
        assert _share_with_group(db_session, page, owner, group.id, role) is None

    def remove(group: UserGroup) -> None:
        remove_hosted_page_group_share(
            page, group.id, user=owner, db_session=db_session
        )

    assert _share(db_session, page, owner, viewer.id) is None
    assert _role(db_session, page, viewer) is HostedPageRole.VIEWER
    share_with(commenters, HostedPageRole.COMMENTER)
    assert _role(db_session, page, viewer) is HostedPageRole.COMMENTER
    share_with(editors, HostedPageRole.EDITOR)
    assert _role(db_session, page, viewer) is HostedPageRole.EDITOR
    opened = _open(page, viewer)
    assert isinstance(opened, HostedPageView) and opened.role is HostedPageRole.EDITOR
    # The owner stays the owner in a group that the page is shared with.
    assert _role(db_session, page, owner) is HostedPageRole.OWNER
    assert _role(db_session, page, stranger) is None

    # The list has the groups by name and never their members.
    group_shares = [
        HostedPageGroupShare(
            group_id=commenters.id, name=commenters.name, role=HostedPageRole.COMMENTER
        ),
        HostedPageGroupShare(
            group_id=editors.id, name=editors.name, role=HostedPageRole.EDITOR
        ),
    ]
    group_shares.sort(key=lambda share: share.name)
    assert list_hosted_page_shares(
        page, user=owner, db_session=db_session
    ) == HostedPageShares(
        users=[
            HostedPageUserShare(
                user_id=viewer.id, email=viewer.email, role=HostedPageRole.VIEWER
            )
        ],
        groups=group_shares,
    )

    # A second share of the same group changes the role of the first.
    share_with(editors, HostedPageRole.VIEWER)
    assert _role(db_session, page, viewer) is HostedPageRole.COMMENTER
    remove(commenters)
    assert _role(db_session, page, viewer) is HostedPageRole.VIEWER
    assert _share(db_session, page, owner, viewer.id, HostedPageRole.EDITOR) is None
    assert _role(db_session, page, viewer) is HostedPageRole.EDITOR
    remove_hosted_page_user_share(page, viewer.id, user=owner, db_session=db_session)

    # A share of a group alone lets its members open the page.
    assert _role(db_session, page, viewer) is HostedPageRole.VIEWER
    assert _report_open(db_session, page, viewer) is None
    remove(editors)
    remove(editors)
    assert _open(page, viewer) is OnyxErrorCode.NOT_FOUND

    # A default group has every user, so no page is shared with one. A page
    # cannot be public, so its refusal does not say to make it so.
    everyone = fetch_default_group(db_session, DEFAULT_BASIC_GROUP_NAME)
    with pytest.raises(OnyxError) as refused:
        share_hosted_page_with_group(
            page,
            everyone.id,
            HostedPageShareRequest.model_validate({"role": HostedPageRole.VIEWER}),
            user=owner,
            db_session=db_session,
        )
    assert refused.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert refused.value.detail == (
        f"Cannot share with the default system group(s): {everyone.name}."
    )
    with pytest.raises(OnyxError) as other_resources:
        assert_not_shared_with_default_group(db_session, [everyone.id])
    assert other_resources.value.detail.endswith("Make the resource public instead.")
    assert _group_shares(db_session, page) == {}


@pytest.mark.usefixtures("enterprise")
def test_a_user_who_leaves_a_group_loses_the_page_of_its_share(
    db_session: Session, owner: User, viewer: User, make_group: MakeGroup
) -> None:
    page = _page(db_session, owner)
    group = make_group(viewer, owner)
    assert _share_with_group(db_session, page, owner, group.id) is None
    assert isinstance(_open(page, viewer), HostedPageView)
    assert _report_open(db_session, page, viewer) is None

    db_session.execute(
        delete(User__UserGroup).where(
            User__UserGroup.user_group_id == group.id,
            User__UserGroup.user_id == viewer.id,
        )
    )
    db_session.commit()

    assert _open(page, viewer) is OnyxErrorCode.NOT_FOUND
    assert _report_open(db_session, page, viewer) is OnyxErrorCode.NOT_FOUND
    assert _role(db_session, page, viewer) is None
    # The share stays for the members who are left.
    assert _group_shares(db_session, page) == {group.id: HostedPageRole.VIEWER}


@pytest.mark.usefixtures("enterprise")
def test_a_group_share_gives_no_role_below_the_enterprise_tier(
    db_session: Session,
    owner: User,
    viewer: User,
    make_group: MakeGroup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _page(db_session, owner)
    group = make_group(viewer, owner)
    assert _share_with_group(db_session, page, owner, group.id) is None
    assert _role(db_session, page, viewer) is HostedPageRole.VIEWER

    # The license went without the downgrade that removes the group shares.
    monkeypatch.setattr(ee_hosted_page, "get_tier", lambda: Tier.COMMUNITY)

    assert _role(db_session, page, viewer) is None
    assert _open(page, viewer) is OnyxErrorCode.NOT_FOUND
    assert _all_shared_pages(db_session, viewer) == []


@pytest.mark.usefixtures("enterprise")
def test_an_owner_shares_a_page_only_with_a_group_that_they_can_pick(
    db_session: Session,
    owner: User,
    stranger: User,
    make_test_user: MakeTestUser,
    make_group: MakeGroup,
) -> None:
    page = _page(db_session, owner)
    others = make_group(stranger)

    # A group of other users reads as no group, so its name stays unknown.
    assert (
        _share_with_group(db_session, page, owner, others.id) is OnyxErrorCode.NOT_FOUND
    )
    assert _share_with_group(db_session, page, owner, -1) is OnyxErrorCode.NOT_FOUND
    assert (
        _share_with_group(db_session, page, stranger, others.id)
        is OnyxErrorCode.NOT_FOUND
    )
    assert _group_shares(db_session, page) == {}

    db_session.add(User__UserGroup(user_group_id=others.id, user_id=owner.id))
    db_session.commit()
    assert _share_with_group(db_session, page, owner, others.id) is None
    assert _group_shares(db_session, page) == {others.id: HostedPageRole.VIEWER}

    # An admin picks from every group.
    admin = make_test_user("page_share_admin_owner", is_admin=True)
    admins_page = _page(db_session, admin)
    assert _share_with_group(db_session, admins_page, admin, others.id) is None
    assert _role(db_session, admins_page, stranger) is HostedPageRole.VIEWER


@pytest.mark.usefixtures("community_edition")
def test_community_refuses_a_group_share(
    db_session: Session, owner: User, viewer: User, make_group: MakeGroup
) -> None:
    page = _page(db_session, owner)
    group = make_group(viewer, owner)

    assert (
        _share_with_group(db_session, page, owner, group.id)
        is OnyxErrorCode.FEATURE_NOT_AVAILABLE
    )
    with pytest.raises(OnyxError) as refused:
        set_page_group_share__no_commit(
            db_session, page, group.id, HostedPageRole.VIEWER, owner
        )
    assert refused.value.error_code is OnyxErrorCode.FEATURE_NOT_AVAILABLE
    assert _group_shares(db_session, page) == {}
    assert _role(db_session, page, viewer) is None
    # A share with a user needs no plan.
    assert _share(db_session, page, owner, viewer.id) is None
    assert _role(db_session, page, viewer) is HostedPageRole.VIEWER


@pytest.mark.usefixtures("enable_ee")
def test_a_deployment_below_the_enterprise_tier_refuses_a_group_share(
    db_session: Session,
    owner: User,
    viewer: User,
    make_group: MakeGroup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ee_hosted_page, "get_tier", lambda: Tier.COMMUNITY)
    page = _page(db_session, owner)
    group = make_group(viewer, owner)

    assert (
        _share_with_group(db_session, page, owner, group.id)
        is OnyxErrorCode.FEATURE_NOT_AVAILABLE
    )
    assert _group_shares(db_session, page) == {}


@pytest.mark.usefixtures("enterprise")
def test_a_downgrade_removes_the_group_shares_and_widens_nothing(
    db_session: Session,
    owner: User,
    viewer: User,
    stranger: User,
    make_test_user: MakeTestUser,
    make_group: MakeGroup,
) -> None:
    member = make_test_user("page_share_member")
    page = _page(db_session, owner)
    group = make_group(member, owner)
    assert _share(db_session, page, owner, viewer.id, HostedPageRole.COMMENTER) is None
    assert (
        _share_with_group(db_session, page, owner, group.id, HostedPageRole.EDITOR)
        is None
    )
    assert _role(db_session, page, member) is HostedPageRole.EDITOR

    try:
        remove_custom_user_groups__no_commit(db_session)

        assert _group_shares(db_session, page) == {}
        # No member of the group gets a share of their own, and nobody else
        # gets the page.
        assert _user_shares(db_session, page) == {viewer.id: HostedPageRole.COMMENTER}
        assert _role(db_session, page, member) is None
        assert _role(db_session, page, stranger) is None
        assert _role(db_session, page, viewer) is HostedPageRole.COMMENTER
        assert _role(db_session, page, owner) is HostedPageRole.OWNER
    finally:
        db_session.rollback()


@pytest.mark.usefixtures("enterprise")
def test_a_delete_of_the_page_the_user_or_the_group_removes_the_shares(
    db_session: Session,
    owner: User,
    stranger: User,
    make_test_user: MakeTestUser,
    make_group: MakeGroup,
) -> None:
    leaver = make_test_user("page_share_leaver")
    kept = _page(db_session, owner, "kept.html")
    deleted = _page(db_session, owner, "deleted.html")
    group = make_group(stranger, owner)
    for page in (kept, deleted):
        assert _share(db_session, page, owner, leaver.id) is None
        assert _share(db_session, page, owner, stranger.id) is None
        assert _share_with_group(db_session, page, owner, group.id) is None

    delete_user_from_db(leaver, db_session)
    assert _user_shares(db_session, kept) == {stranger.id: HostedPageRole.VIEWER}

    prepare_user_group_for_deletion(db_session, group.id)
    delete_user_group(db_session, group)
    assert _group_shares(db_session, kept) == {}
    assert _user_shares(db_session, kept) == {stranger.id: HostedPageRole.VIEWER}

    assert delete_chat_artifact(deleted) == 1
    assert _user_shares(db_session, deleted) == {}
    assert _group_shares(db_session, deleted) == {}
    assert _user_shares(db_session, kept) == {stranger.id: HostedPageRole.VIEWER}


def _all_shared_pages(db_session: Session, user: User) -> list[SharedHostedPage]:
    """Every page of the user's shared pages list, read in pages of two."""
    pages: list[SharedHostedPage] = []
    while True:
        result = list_shared_hosted_pages(
            page_num=len(pages) // 2, page_size=2, user=user, db_session=db_session
        )
        pages.extend(result.items)
        if len(result.items) < 2:
            assert result.total_items == len(pages)
            return pages


@pytest.mark.usefixtures("enterprise")
def test_the_shared_pages_list_has_each_page_with_the_highest_role(
    db_session: Session,
    owner: User,
    viewer: User,
    stranger: User,
    make_group: MakeGroup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = make_group(viewer, owner)
    strangers = make_group(viewer, stranger)
    both = _page(db_session, owner, "both.html")
    private = _page(db_session, owner, "private.html")
    by_user = _page(db_session, owner, "by_user.html")
    by_group = _page(db_session, stranger, "by_group.html")
    own = _page(db_session, viewer, "own.html")
    gone = _page(db_session, owner, "gone.html")
    stopped = _page(db_session, owner, "stopped.html")
    assert _share(db_session, both, owner, viewer.id) is None
    assert (
        _share_with_group(db_session, both, owner, group.id, HostedPageRole.EDITOR)
        is None
    )
    assert (
        _share(db_session, by_user, owner, viewer.id, HostedPageRole.COMMENTER) is None
    )
    assert _share_with_group(db_session, by_group, stranger, strangers.id) is None
    # The user's own page is no shared page, also in a group of the user.
    assert _share_with_group(db_session, own, viewer, group.id) is None
    assert _share(db_session, gone, owner, viewer.id) is None
    assert _share(db_session, stopped, owner, viewer.id) is None
    stop_hosting_chat_artifact(stopped, user=owner, db_session=db_session)
    _chat(db_session, gone).deleted = True
    db_session.commit()

    listed = _all_shared_pages(db_session, viewer)

    # Latest change first: the pages were made in the reverse of this order.
    assert [
        (page.artifact_id, page.name, page.title, page.owner_email, page.role)
        for page in listed
    ] == [
        (by_group, "by_group.html", "Report", stranger.email, HostedPageRole.VIEWER),
        (by_user, "by_user.html", "Report", owner.email, HostedPageRole.COMMENTER),
        (both, "both.html", "Report", owner.email, HostedPageRole.EDITOR),
    ]
    assert listed[2].updated_at == db_session.scalar(
        select(ChatArtifact.updated_at).where(ChatArtifact.id == both)
    )
    assert private not in {page.artifact_id for page in listed}
    # A member of the group gets the page of another member, and their own
    # pages are no shared pages.
    assert [page.artifact_id for page in _all_shared_pages(db_session, owner)] == [own]

    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: False)
    assert (
        _code(
            lambda: list_shared_hosted_pages(
                page_num=0, page_size=25, user=viewer, db_session=db_session
            )
        )
        is OnyxErrorCode.FEATURE_DISABLED
    )


def test_a_full_admin_reads_every_page_as_a_viewer(
    db_session: Session,
    owner: User,
    viewer: User,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = make_test_user("page_reading_admin", is_admin=True)
    page = _page(db_session, owner)
    assert _open(page, viewer) is OnyxErrorCode.NOT_FOUND

    opened = _open(page, admin)
    assert isinstance(opened, HostedPageView)
    assert (opened.role, opened.owner_email, opened.chat_id) == (
        HostedPageRole.VIEWER,
        owner.email,
        None,
    )
    # The admin's look at the page is no use of it.
    assert _report_open(db_session, page, admin) is None
    db_session.expire_all()
    assert db_session.get_one(HostedPage, page).last_opened_at is None
    assert opened.admin_read and not opened.has_shares
    # The admin right reads the page. It is no role of the page.
    assert _role(db_session, page, admin) is None
    assert not user_can_edit_hosted_page(db_session, page, admin)

    # The admin's pin of the page shows, and a user's pin of a page that the
    # user cannot open does not.
    pin_hosted_page(page, user=admin, db_session=db_session)
    hosted_page.pin_hosted_page__no_commit(db_session, page, viewer.id)
    db_session.commit()
    assert [
        pin.artifact_id for pin in list_pinned_pages(user=admin, db_session=db_session)
    ] == [page]
    assert list_pinned_pages(user=viewer, db_session=db_session) == []

    # A share of the admin's own comes first.
    assert _share(db_session, page, owner, admin.id, HostedPageRole.EDITOR) is None
    shared = _open(page, admin)
    assert isinstance(shared, HostedPageView)
    assert (shared.role, shared.admin_read) == (HostedPageRole.EDITOR, False)

    # No admin read of an unknown id, and none while published artifacts are off.
    assert _open(uuid4(), admin) is OnyxErrorCode.NOT_FOUND
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: False)
    assert _open(page, admin) is OnyxErrorCode.FEATURE_DISABLED


@pytest.mark.usefixtures("audit_stream")
def test_an_admins_read_of_another_users_page_is_an_audit_event(
    db_session: Session,
    owner: User,
    make_test_user: MakeTestUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    admin = make_test_user("page_audited_admin", is_admin=True)
    page = _page(db_session, owner)

    assert isinstance(_open(page, owner), HostedPageView)
    assert isinstance(_open(page, admin), HostedPageView)
    # An open page reads itself again: one event stands for its reads.
    assert isinstance(_open(page, admin), HostedPageView)

    [event] = events_for(caplog, "hosted_page.admin_open")
    assert (event["outcome"], event["resource_id"]) == ("success", str(page))
    assert event["extra"] == {"name": "Report", "owner_email": owner.email}


@pytest.mark.usefixtures("enterprise")
def test_an_admin_sees_the_shares_of_a_page_and_removes_one(
    db_session: Session,
    owner: User,
    viewer: User,
    stranger: User,
    make_test_user: MakeTestUser,
    make_group: MakeGroup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = make_test_user("page_share_admin", is_admin=True)
    page = _page(db_session, owner)
    plain = _page(db_session, owner, "plain.html")
    group = make_group(stranger, owner)
    assert _share(db_session, page, owner, viewer.id, HostedPageRole.EDITOR) is None
    assert _share_with_group(db_session, page, owner, group.id) is None

    def listed_shares(artifact_id: UUID) -> HostedPageShares:
        pages = list_hosted_pages_as_admin(
            page_num=0, page_size=100, _=admin, db_session=db_session
        ).items
        [entry] = [entry for entry in pages if entry.artifact_id == artifact_id]
        return entry.shares

    def remove_user(artifact_id: UUID, user: User) -> OnyxErrorCode | None:
        return _code(
            lambda: remove_hosted_page_user_share_as_admin(
                artifact_id, user.id, user=admin, db_session=db_session
            )
        )

    def remove_group(artifact_id: UUID) -> OnyxErrorCode | None:
        return _code(
            lambda: remove_hosted_page_group_share_as_admin(
                artifact_id, group.id, user=admin, db_session=db_session
            )
        )

    # The setting does not gate the admin: they clean up while it is off.
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: False)
    assert listed_shares(page) == HostedPageShares(
        users=[
            HostedPageUserShare(
                user_id=viewer.id, email=viewer.email, role=HostedPageRole.EDITOR
            )
        ],
        groups=[
            HostedPageGroupShare(
                group_id=group.id, name=group.name, role=HostedPageRole.VIEWER
            )
        ],
    )
    assert listed_shares(plain) == HostedPageShares(users=[], groups=[])
    assert remove_user(page, stranger) is OnyxErrorCode.NOT_FOUND
    assert remove_user(plain, viewer) is OnyxErrorCode.NOT_FOUND
    assert remove_user(uuid4(), viewer) is OnyxErrorCode.NOT_FOUND
    assert remove_group(plain) is OnyxErrorCode.NOT_FOUND
    assert remove_user(page, viewer) is None
    assert remove_user(page, viewer) is OnyxErrorCode.NOT_FOUND
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)

    assert _open(page, viewer) is OnyxErrorCode.NOT_FOUND
    assert _role(db_session, page, stranger) is HostedPageRole.VIEWER
    assert remove_group(page) is None
    assert remove_group(page) is OnyxErrorCode.NOT_FOUND
    assert _open(page, stranger) is OnyxErrorCode.NOT_FOUND
    assert listed_shares(page) == HostedPageShares(users=[], groups=[])

    # A delete of the page by the admin takes its shares with it.
    assert _share(db_session, page, owner, viewer.id) is None
    delete_hosted_page_as_admin(page, user=admin)
    assert _user_shares(db_session, page) == {}
